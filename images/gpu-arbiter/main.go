// gpu-arbiter lets GPU work of a lower weight wait while work of a higher weight
// (a lower number) is active on the one shared GPU. Each app holds a Kubernetes
// Lease while it uses the GPU; see README.md.
//
//	gpu-arbiter proxy     in front of an app: holds its Lease, makes GPU requests wait
//	gpu-arbiter jellyfin  holds Jellyfin's Lease while a session transcodes video
package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// App is one app's entry in the shared config, the ConfigMap gpu-arbiter (key apps.json)
// in the lease namespace. A lower Weight never waits for a higher one.
type App struct {
	Weight         int      `json:"weight"`
	HoldSeconds    int      `json:"hold_seconds"`     // the Lease stays fresh this long after the last use
	MaxWaitSeconds int      `json:"max_wait_seconds"` // 0: wait as long as it takes
	Paths          []string `json:"paths"`            // request path prefixes that use the GPU (proxy mode)
	NeedMiB        int      `json:"need_mib"`         // VRAM it needs to load from cold; 0: never makes room
	UnloadURL      string   `json:"unload_url"`       // POST frees its VRAM when a higher-weight app needs it
	// When the unload doesn't free enough, the pods matching KillSelector (key=value pairs only)
	// in KillNamespace are deleted.
	KillNamespace string `json:"kill_namespace"`
	KillSelector  string `json:"kill_selector"`
}

// Leases reads and renews the apps' Leases.
type Leases interface {
	Fresh(ctx context.Context) (map[string]bool, error)
	Renew(ctx context.Context, app string, hold int) error
}

const leasePrefix = "gpu-"

var poll = 2 * time.Second

// Arbiter decides when one app may use the GPU.
type Arbiter struct {
	Name    string
	Leases  Leases
	Log     *slog.Logger
	GPU     GPU
	Metrics *Metrics
	renewMu sync.Mutex
	apps    atomic.Pointer[map[string]App] // nil until the config is read: nothing waits (fail open)
}

// SetApps replaces the config.
func (a *Arbiter) SetApps(m map[string]App) { a.apps.Store(&m) }

func (a *Arbiter) config() map[string]App {
	if m := a.apps.Load(); m != nil {
		return *m
	}
	return nil
}

// busyAbove lists the fresh apps with a higher weight (a lower number) than a.Name.
func (a *Arbiter) busyAbove(fresh map[string]bool) []string {
	apps := a.config()
	me, mine := apps[a.Name]
	var out []string
	for name, ok := range fresh {
		if app, known := apps[name]; mine && ok && known && name != a.Name && app.Weight < me.Weight {
			out = append(out, name)
		}
	}
	return out
}

// Wait returns once no higher-weight app is active, the app's max wait has passed,
// or the Leases can't be read (fail open: the GPU is shared without the arbiter then).
// It returns why it stopped waiting.
func (a *Arbiter) Wait(ctx context.Context) string {
	start := time.Now()
	max := time.Duration(a.config()[a.Name].MaxWaitSeconds) * time.Second
	logged := false
	for {
		fresh, err := a.Leases.Fresh(ctx)
		if err != nil && ctx.Err() != nil {
			return "cancelled"
		}
		if err != nil {
			a.Log.Warn("leases unreadable, going ahead", "err", err.Error(), "waited_s", since(start))
			return "api_error"
		}
		busy := a.busyAbove(fresh)
		switch {
		case len(busy) == 0:
			if logged {
				a.Log.Info("going ahead", "waited_s", since(start))
			}
			return "clear"
		case max > 0 && time.Since(start) >= max:
			a.Log.Warn("max wait reached, going ahead", "busy", busy, "waited_s", since(start))
			return "max_wait"
		case !logged:
			a.Log.Info("waiting", "busy", busy)
			logged = true
		}
		select {
		case <-ctx.Done():
			return "cancelled"
		case <-time.After(poll):
		}
	}
}

// renew renews the app's Lease, one call at a time: parallel requests renewing at once
// would read the same version and all but one fail with a conflict.
func (a *Arbiter) renew(ctx context.Context) {
	a.renewMu.Lock()
	defer a.renewMu.Unlock()
	if err := a.Leases.Renew(ctx, a.Name, a.config()[a.Name].HoldSeconds); err != nil {
		a.Log.Warn("lease renew failed", "err", err.Error())
	}
}

func since(t time.Time) float64 { return float64(time.Since(t).Milliseconds()) / 1000 }

// Proxy forwards every request to the app. A request to a GPU path first waits
// for higher-weight apps, and the app's Lease is renewed while one is in flight.
func (a *Arbiter) Proxy(upstream *url.URL) http.Handler {
	rp := httputil.NewSingleHostReverseProxy(upstream)
	rp.FlushInterval = -1 // stream token by token
	rp.ErrorLog = slog.NewLogLogger(a.Log.Handler(), slog.LevelWarn)
	var inFlight atomic.Int64
	prep := make(chan struct{}, 1) // one request at a time reads the Leases, renews and makes room
	go func() {
		for range time.Tick(10 * time.Second) {
			if inFlight.Load() > 0 {
				a.renew(context.Background())
			}
		}
	}()
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !a.usesGPU(r.URL.Path) {
			rp.ServeHTTP(w, r)
			return
		}
		start := time.Now()
		max := time.Duration(a.config()[a.Name].MaxWaitSeconds) * time.Second
		why := a.Wait(r.Context())
		if why == "cancelled" {
			return
		}
		if why != "clear" || time.Since(start) > time.Second {
			a.Metrics.Inc(fmt.Sprintf(`gpu_arbiter_waits_total{app=%q,reason=%q}`, a.Name, why))
			a.Metrics.Add(fmt.Sprintf(`gpu_arbiter_wait_seconds_total{app=%q}`, a.Name), time.Since(start).Seconds())
		}
		// One deadline for waiting and making room, reads included: max_wait_seconds from the start, or 30 s from now.
		deadline := time.Now().Add(30 * time.Second)
		if max > 0 {
			deadline = start.Add(max)
		}
		ctx, cancel := context.WithDeadline(r.Context(), deadline)
		defer cancel()
		// A request arriving while another makes room waits for it, then sees its own Lease fresh.
		held := false
		select {
		case prep <- struct{}{}:
			held = true
		case <-ctx.Done():
		}
		var fresh map[string]bool // read before renewing: a stale own Lease means its models are unloaded
		if ctx.Err() == nil {
			if f, err := a.Leases.Fresh(ctx); err == nil {
				fresh = f
			}
		}
		// Hold the Lease before making room, so lower-weight work can't load into the freed memory meanwhile.
		inFlight.Add(1)
		a.renew(r.Context())
		if fresh != nil {
			a.MakeRoom(ctx, fresh, time.Until(deadline))
		}
		if held {
			<-prep // only the preparation is one at a time, not the GPU work
		}
		defer func() {
			inFlight.Add(-1)
			a.renew(context.Background()) // fresh for hold_seconds after the last use
		}()
		rp.ServeHTTP(w, r)
	})
}

func (a *Arbiter) usesGPU(path string) bool {
	for _, p := range a.config()[a.Name].Paths {
		if strings.HasPrefix(path, p) {
			return true
		}
	}
	return false
}

// Session is the part of Jellyfin's /Sessions answer the watcher reads.
type Session struct {
	NowPlayingItem  *struct{} `json:"NowPlayingItem"`
	TranscodingInfo *struct {
		IsVideoDirect bool   `json:"IsVideoDirect"`
		VideoCodec    string `json:"VideoCodec"` // empty for audio, which Jellyfin also reports as not video-direct
	} `json:"TranscodingInfo"`
}

// transcoding reports whether any session converts video, the only Jellyfin work on the GPU.
func transcoding(sessions []Session) bool {
	for _, s := range sessions {
		if t := s.TranscodingInfo; s.NowPlayingItem != nil && t != nil && !t.IsVideoDirect && t.VideoCodec != "" {
			return true
		}
	}
	return false
}

func jellyfinSessions(ctx context.Context, c *http.Client, base, key string) ([]Session, error) {
	req, err := http.NewRequestWithContext(ctx, "GET", strings.TrimRight(base, "/")+"/Sessions?activeWithinSeconds=60", nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", `MediaBrowser Token="`+key+`"`)
	resp, err := c.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("jellyfin answered %d", resp.StatusCode)
	}
	var out []Session
	return out, json.NewDecoder(resp.Body).Decode(&out)
}

// WatchOnce checks Jellyfin once and renews its Lease when it transcodes. A failed
// check also renews it (fail closed), so Jellyfin is never slowed by a broken check.
func (a *Arbiter) WatchOnce(ctx context.Context, c *http.Client, base, key string, was bool) bool {
	s, err := jellyfinSessions(ctx, c, base, key)
	busy := err != nil || transcoding(s)
	if err != nil {
		a.Log.Warn("jellyfin check failed, holding the lease", "err", err.Error())
	} else if busy != was {
		a.Log.Info("jellyfin transcoding", "busy", busy)
	}
	if !busy {
		return false
	}
	// Read the Leases before renewing (a stale own Lease means a cold start), but renew before
	// making room, so lower-weight work sees Jellyfin as busy at once.
	fresh, ferr := a.Leases.Fresh(ctx)
	a.renew(ctx)
	if err == nil && !was && ferr == nil {
		a.MakeRoom(ctx, fresh, 30*time.Second)
	}
	return true
}

// kube talks to the API server with the pod's service account.
type kube struct {
	base, ns, holder, token string
	c                       *http.Client
}

const saDir = "/var/run/secrets/kubernetes.io/serviceaccount"

func inCluster(ns, holder string) (*kube, error) {
	ca, err := os.ReadFile(saDir + "/ca.crt")
	if err != nil {
		return nil, err
	}
	pool := x509.NewCertPool()
	pool.AppendCertsFromPEM(ca)
	return &kube{
		base: "https://" + os.Getenv("KUBERNETES_SERVICE_HOST") + ":" + os.Getenv("KUBERNETES_SERVICE_PORT"),
		ns:   ns, holder: holder, token: saDir + "/token",
		c: &http.Client{Timeout: 5 * time.Second, Transport: &http.Transport{TLSClientConfig: &tls.Config{RootCAs: pool}}},
	}, nil
}

func (k *kube) do(ctx context.Context, method, path string, body any, out any) (int, error) {
	var rd io.Reader
	if body != nil {
		b, _ := json.Marshal(body)
		rd = strings.NewReader(string(b))
	}
	req, err := http.NewRequestWithContext(ctx, method, k.base+path, rd)
	if err != nil {
		return 0, err
	}
	tok, err := os.ReadFile(k.token) // re-read: projected tokens rotate
	if err != nil {
		return 0, err
	}
	req.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(tok)))
	req.Header.Set("Content-Type", "application/json")
	resp, err := k.c.Do(req)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		return resp.StatusCode, fmt.Errorf("%s %s: %d", method, path, resp.StatusCode)
	}
	if out != nil {
		return resp.StatusCode, json.NewDecoder(resp.Body).Decode(out)
	}
	return resp.StatusCode, nil
}

type lease struct {
	APIVersion string         `json:"apiVersion"`
	Kind       string         `json:"kind"`
	Metadata   map[string]any `json:"metadata"`
	Spec       struct {
		HolderIdentity       string `json:"holderIdentity,omitempty"`
		LeaseDurationSeconds int    `json:"leaseDurationSeconds,omitempty"`
		RenewTime            string `json:"renewTime,omitempty"`
	} `json:"spec"`
}

const microTime = "2006-01-02T15:04:05.000000Z07:00"

func (k *kube) leases() string {
	return "/apis/coordination.k8s.io/v1/namespaces/" + k.ns + "/leases"
}

func (k *kube) Fresh(ctx context.Context) (map[string]bool, error) {
	var list struct{ Items []lease }
	if _, err := k.do(ctx, "GET", k.leases(), nil, &list); err != nil {
		return nil, err
	}
	return freshOf(list.Items, time.Now()), nil
}

func freshOf(items []lease, now time.Time) map[string]bool {
	out := map[string]bool{}
	for _, l := range items {
		name, _ := l.Metadata["name"].(string)
		if !strings.HasPrefix(name, leasePrefix) {
			continue
		}
		t, err := time.Parse(time.RFC3339Nano, l.Spec.RenewTime)
		out[strings.TrimPrefix(name, leasePrefix)] = err == nil && now.Before(t.Add(time.Duration(l.Spec.LeaseDurationSeconds)*time.Second))
	}
	return out
}

// Config reads the shared config from the ConfigMap gpu-arbiter in the lease namespace.
func (k *kube) Config(ctx context.Context) (map[string]App, error) {
	var cm struct{ Data map[string]string }
	if _, err := k.do(ctx, "GET", "/api/v1/namespaces/"+k.ns+"/configmaps/gpu-arbiter", nil, &cm); err != nil {
		return nil, err
	}
	var apps map[string]App
	if err := json.Unmarshal([]byte(cm.Data["apps.json"]), &apps); err != nil {
		return nil, fmt.Errorf("apps.json: %w", err)
	}
	return apps, nil
}

// refresh reads the config every minute, so a weight change in git applies without restarts.
func (a *Arbiter) refresh(ctx context.Context, read func(context.Context) (map[string]App, error)) {
	var last string
	for {
		apps, err := read(ctx)
		switch {
		case err != nil:
			a.Log.Warn("config unreadable, keeping the last one", "err", err.Error())
		default:
			b, _ := json.Marshal(apps)
			if string(b) != last {
				a.SetApps(apps)
				last = string(b)
				_, known := apps[a.Name]
				a.Log.Info("config", "weight", apps[a.Name].Weight, "known", known)
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(time.Minute):
		}
	}
}

// parseSelector accepts only "key=value" pairs joined by commas, so a kill can never
// widen to set-based or negative selectors.
func parseSelector(s string) (map[string]string, error) {
	out := map[string]string{}
	for _, part := range strings.Split(s, ",") {
		k, v, ok := strings.Cut(part, "=")
		if !ok || k == "" || v == "" || strings.ContainsAny(k+v, "!=() ") {
			return nil, fmt.Errorf("kill selector %q: only key=value pairs", s)
		}
		if _, dup := out[k]; dup {
			return nil, fmt.Errorf("kill selector %q: %s twice", s, k)
		}
		out[k] = v
	}
	return out, nil
}

// Kill deletes the pods in namespace whose labels match every pair of selector, with a
// 5 s grace period. Pods the API returns that don't match are never deleted, and each
// delete is bound to the UID and version that was checked, so a pod changed or replaced
// in between is refused by the API server.
func (k *kube) Kill(ctx context.Context, namespace, selector string) (int, error) {
	want, err := parseSelector(selector)
	if err != nil {
		return 0, err
	}
	var list struct {
		Items []struct {
			Metadata struct {
				Name            string            `json:"name"`
				UID             string            `json:"uid"`
				ResourceVersion string            `json:"resourceVersion"`
				Labels          map[string]string `json:"labels"`
			} `json:"metadata"`
		} `json:"items"`
	}
	base := "/api/v1/namespaces/" + url.PathEscape(namespace) + "/pods"
	if _, err := k.do(ctx, "GET", base+"?labelSelector="+url.QueryEscape(selector), nil, &list); err != nil {
		return 0, err
	}
	n := 0
	for _, p := range list.Items {
		match := true
		for key, v := range want {
			match = match && p.Metadata.Labels[key] == v
		}
		if !match {
			continue
		}
		opts := map[string]any{"apiVersion": "v1", "kind": "DeleteOptions", "gracePeriodSeconds": 5,
			"preconditions": map[string]string{"uid": p.Metadata.UID, "resourceVersion": p.Metadata.ResourceVersion}}
		if _, err := k.do(ctx, "DELETE", base+"/"+url.PathEscape(p.Metadata.Name), opts, nil); err != nil {
			return n, err
		}
		n++
	}
	return n, nil
}

func (k *kube) Renew(ctx context.Context, app string, hold int) error {
	var l lease
	code, err := k.do(ctx, "GET", k.leases()+"/"+leasePrefix+app, nil, &l)
	method, path := "PUT", k.leases()+"/"+leasePrefix+app
	if code == http.StatusNotFound {
		l = lease{APIVersion: "coordination.k8s.io/v1", Kind: "Lease",
			Metadata: map[string]any{"name": leasePrefix + app, "labels": map[string]string{"app.kubernetes.io/part-of": "gpu-arbiter"}}}
		method, path = "POST", k.leases()
	} else if err != nil {
		return err
	}
	l.Spec.HolderIdentity, l.Spec.LeaseDurationSeconds = k.holder, hold
	l.Spec.RenewTime = time.Now().UTC().Format(microTime)
	_, err = k.do(ctx, method, path, l, nil)
	return err
}

func main() {
	log := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	if err := run(log); err != nil {
		log.Error("exit", "err", err.Error())
		os.Exit(1)
	}
}

func run(log *slog.Logger) error {
	if len(os.Args) != 2 || (os.Args[1] != "proxy" && os.Args[1] != "jellyfin") {
		return errors.New("usage: gpu-arbiter proxy|jellyfin")
	}
	name := os.Getenv("APP")
	if name == "" {
		return errors.New("APP is empty")
	}
	k, err := inCluster(env("LEASE_NAMESPACE", "gpu-arbiter"), env("HOSTNAME", name))
	if err != nil {
		return err
	}
	hc := &http.Client{Timeout: 60 * time.Second}
	a := &Arbiter{Name: name, Leases: k, Log: log.With("app", name), Metrics: &Metrics{},
		GPU: GPU{Free: exporterFree(hc, env("GPU_METRICS_URL", "http://nvidia-gpu-exporter.observability.svc.cluster.local:9835/metrics")), Unload: postUnload(hc), Kill: k.Kill}}
	go func() {
		ms := &http.Server{Addr: env("METRICS_LISTEN", ":9102"), Handler: a.Metrics, ReadHeaderTimeout: 10 * time.Second}
		a.Log.Warn("metrics server stopped", "err", ms.ListenAndServe().Error())
	}()
	a.Log.Info("start", "mode", os.Args[1])
	go a.refresh(context.Background(), k.Config)

	if os.Args[1] == "jellyfin" {
		key := os.Getenv("JELLYFIN_API_KEY")
		if key == "" {
			return errors.New("JELLYFIN_API_KEY is empty")
		}
		c := &http.Client{Timeout: 5 * time.Second}
		busy := false
		for {
			busy = a.WatchOnce(context.Background(), c, env("JELLYFIN_URL", "http://jellyfin.servarr.svc.cluster.local:8096"), key, busy)
			time.Sleep(10 * time.Second)
		}
	}
	up, err := url.Parse(os.Getenv("UPSTREAM"))
	if err != nil || up.Host == "" {
		return fmt.Errorf("UPSTREAM %q is not a URL", os.Getenv("UPSTREAM"))
	}
	srv := &http.Server{Addr: env("LISTEN", ":8080"), Handler: a.Proxy(up), ReadHeaderTimeout: 10 * time.Second,
		ErrorLog: slog.NewLogLogger(a.Log.Handler(), slog.LevelWarn)}
	return srv.ListenAndServe()
}

func env(k, def string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return def
}
