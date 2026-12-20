package main

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"net/http"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// GPU reads free VRAM and asks apps to unload. Both are replaced in tests.
type GPU struct {
	Free   func(ctx context.Context) (int, error) // MiB
	Unload func(ctx context.Context, url string) error
	// Kill deletes the pods matching a label selector in a namespace, and returns how many.
	Kill func(ctx context.Context, namespace, selector string) (int, error)
}

var (
	roomPoll = time.Second
	// settle is how long freed memory may take to show after an unload answered, before the next victim.
	settle = 5 * time.Second
	// killSettle is how long a killed pod's memory may take to show: its grace period, then the process exit.
	killSettle = 10 * time.Second
)

// MakeRoom frees VRAM for a.Name before it loads, when its own Lease was stale (so its
// models are unloaded) and the card has less free than its need_mib. It unloads
// lower-weight apps, lowest weight first, until enough is free or budget has passed,
// reading VRAM included. Unreadable VRAM goes ahead (fail open).
func (a *Arbiter) MakeRoom(ctx context.Context, fresh map[string]bool, budget time.Duration) {
	apps := a.config()
	me, ok := apps[a.Name]
	if !ok || me.NeedMiB == 0 || a.GPU.Free == nil || fresh[a.Name] {
		return
	}
	ctx, cancel := context.WithTimeout(ctx, budget)
	defer cancel()
	free, err := a.GPU.Free(ctx)
	if err != nil {
		a.Log.Warn("free VRAM unreadable, going ahead", "err", err.Error())
		return
	}
	if free >= me.NeedMiB {
		return
	}
	var victims []string
	for name, app := range apps {
		// Not only fresh ones: an app can hold memory without its Lease, such as a model a
		// startup probe loaded. Unloading an app that holds nothing is harmless.
		if app.Weight > me.Weight && app.UnloadURL != "" {
			victims = append(victims, name)
		}
	}
	sort.Slice(victims, func(i, j int) bool { return apps[victims[i]].Weight > apps[victims[j]].Weight })
	for _, v := range victims {
		if ctx.Err() != nil {
			break
		}
		before := free
		a.Log.Info("evicting", "victim", v, "free_mib", before, "need_mib", me.NeedMiB)
		result := "ok"
		if err := a.GPU.Unload(ctx, apps[v].UnloadURL); err != nil {
			result = "error"
			a.Log.Warn("unload failed", "victim", v, "err", err.Error())
		}
		// Give this victim's memory up to settle to show, reads included, then move on to the next one.
		free = a.waitFree(ctx, settle, me.NeedMiB, free)
		// Still short (an answer kept it busy past its unload wait, or it ignored the unload): kill its pod.
		if k := apps[v]; free < me.NeedMiB && k.KillSelector != "" && a.GPU.Kill != nil && ctx.Err() == nil {
			n, err := a.GPU.Kill(ctx, k.KillNamespace, k.KillSelector)
			if err != nil {
				a.Log.Warn("kill failed", "victim", v, "pods_killed", n, "err", err.Error())
			}
			if n > 0 { // a partial failure still killed n pods: count them and wait for their memory
				result = "killed"
				a.Log.Warn("killed", "victim", v, "pods", n, "namespace", k.KillNamespace, "selector", k.KillSelector)
				free = a.waitFree(ctx, killSettle, me.NeedMiB, free)
			} else if err == nil {
				a.Log.Warn("kill found no pod", "victim", v, "namespace", k.KillNamespace, "selector", k.KillSelector)
			}
		}
		a.Metrics.Inc(fmt.Sprintf(`gpu_arbiter_evictions_total{by=%q,victim=%q,result=%q}`, a.Name, v, result))
		a.Log.Info("evicted", "victim", v, "result", result, "free_mib_before", before, "free_mib_after", free)
		if free >= me.NeedMiB {
			return
		}
	}
	a.Log.Warn("not enough VRAM free, going ahead", "free_mib", free, "need_mib", me.NeedMiB, "victims", victims)
}

// waitFree polls free VRAM for up to d (reads included) until need is free, and returns the last reading.
func (a *Arbiter) waitFree(ctx context.Context, d time.Duration, need, free int) int {
	sctx, cancel := context.WithTimeout(ctx, d)
	defer cancel()
	for free < need && sctx.Err() == nil {
		select {
		case <-sctx.Done():
		case <-time.After(roomPoll):
		}
		if f, err := a.GPU.Free(sctx); err == nil {
			free = f
		}
	}
	return free
}

// exporterFree reads nvidia_smi_memory_free_bytes from nvidia_gpu_exporter, which runs nvidia-smi on every scrape.
func exporterFree(c *http.Client, url string) func(context.Context) (int, error) {
	return func(ctx context.Context) (int, error) {
		req, err := http.NewRequestWithContext(ctx, "GET", url, nil)
		if err != nil {
			return 0, err
		}
		resp, err := c.Do(req)
		if err != nil {
			return 0, err
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return 0, fmt.Errorf("gpu metrics answered %d", resp.StatusCode)
		}
		return parseFree(resp.Body)
	}
}

func parseFree(r io.Reader) (int, error) {
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 64*1024), 1024*1024)
	for sc.Scan() {
		line := sc.Text()
		if !strings.HasPrefix(line, "nvidia_smi_memory_free_bytes") {
			continue
		}
		f, err := strconv.ParseFloat(line[strings.LastIndexByte(line, ' ')+1:], 64)
		if err != nil {
			return 0, err
		}
		return int(f / (1 << 20)), nil
	}
	return 0, fmt.Errorf("no nvidia_smi_memory_free_bytes in the gpu metrics")
}

// postUnload asks an app to free its GPU memory (Strata: POST /unload, JSON).
func postUnload(c *http.Client) func(context.Context, string) error {
	return func(ctx context.Context, url string) error {
		req, err := http.NewRequestWithContext(ctx, "POST", url, strings.NewReader("{}"))
		if err != nil {
			return err
		}
		req.Header.Set("Content-Type", "application/json")
		resp, err := c.Do(req)
		if err != nil {
			return err
		}
		resp.Body.Close()
		if resp.StatusCode >= 300 {
			return fmt.Errorf("unload answered %d", resp.StatusCode)
		}
		return nil
	}
}

// Metrics is a tiny Prometheus text exposition of counters.
type Metrics struct {
	mu sync.Mutex
	c  map[string]float64
}

func (m *Metrics) Inc(series string) { m.Add(series, 1) }

func (m *Metrics) Add(series string, v float64) {
	if m == nil {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.c == nil {
		m.c = map[string]float64{}
	}
	m.c[series] += v
}

func (m *Metrics) ServeHTTP(w http.ResponseWriter, _ *http.Request) {
	m.mu.Lock()
	defer m.mu.Unlock()
	keys := make([]string, 0, len(m.c))
	for k := range m.c {
		keys = append(keys, k)
	}
	slices.Sort(keys)
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	fmt.Fprintln(w, "# TYPE gpu_arbiter_evictions_total counter")
	fmt.Fprintln(w, "# TYPE gpu_arbiter_waits_total counter")
	fmt.Fprintln(w, "# TYPE gpu_arbiter_wait_seconds_total counter")
	for _, k := range keys {
		fmt.Fprintf(w, "%s %g\n", k, m.c[k])
	}
}
