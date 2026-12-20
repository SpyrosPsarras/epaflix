package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func init() {
	roomPoll, settle, killSettle = 10*time.Millisecond, 50*time.Millisecond, 100*time.Millisecond
}

// fakeGPU frees `frees[victim]` MiB once that victim is unloaded.
type fakeGPU struct {
	mu       sync.Mutex
	free     int
	frees    map[string]int
	unloaded []string
	readErr  error
	slow     time.Duration // each read takes this long, or until the context ends
	onUnload func()
	// slowAfterUnload makes every read after the first unload stall.
	slowAfterUnload bool
}

func (g *fakeGPU) gpu(urls map[string]string) GPU {
	return GPU{
		Free: func(ctx context.Context) (int, error) {
			g.mu.Lock()
			slow := g.slow
			g.mu.Unlock()
			if slow > 0 {
				select {
				case <-ctx.Done():
					return 0, ctx.Err()
				case <-time.After(slow):
				}
			}
			g.mu.Lock()
			defer g.mu.Unlock()
			return g.free, g.readErr
		},
		Unload: func(ctx context.Context, url string) error {
			if ctx.Err() != nil {
				return ctx.Err() // an expired context must not reach a victim
			}
			if g.onUnload != nil {
				g.onUnload()
			}
			g.mu.Lock()
			defer g.mu.Unlock()
			if g.slowAfterUnload {
				g.slow = time.Hour
			}
			for name, u := range urls {
				if u == url {
					g.unloaded = append(g.unloaded, name)
					g.free += g.frees[name]
				}
			}
			return nil
		},
	}
}

var roomApps = map[string]App{
	"jellyfin": {Weight: 1, NeedMiB: 300},
	"immich":   {Weight: 2, NeedMiB: 2942, MaxWaitSeconds: 1},
	"strata":   {Weight: 3, UnloadURL: "u-strata"},
	"whisper":  {Weight: 4, UnloadURL: "u-whisper"},
}

func roomArbiter(name string, g *fakeGPU) *Arbiter {
	a := &Arbiter{Name: name, Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Metrics: &Metrics{},
		GPU: g.gpu(map[string]string{"strata": "u-strata", "whisper": "u-whisper"})}
	a.SetApps(roomApps)
	return a
}

func TestMakeRoom(t *testing.T) {
	ctx := context.Background()
	busy := map[string]bool{"strata": true, "whisper": true}

	g := &fakeGPU{free: 1100, frees: map[string]int{"whisper": 900, "strata": 6600}}
	roomArbiter("immich", g).MakeRoom(ctx, busy, time.Second)
	if strings.Join(g.unloaded, ",") != "whisper,strata" {
		t.Errorf("immich short of 2,942 MiB unloaded %v, want whisper then strata", g.unloaded)
	}

	g = &fakeGPU{free: 1100, frees: map[string]int{"whisper": 2000, "strata": 6600}}
	roomArbiter("immich", g).MakeRoom(ctx, busy, time.Second)
	if strings.Join(g.unloaded, ",") != "whisper" {
		t.Errorf("unloading whisper was enough, but %v were unloaded", g.unloaded)
	}

	g = &fakeGPU{free: 5000, frees: map[string]int{"strata": 6600}}
	roomArbiter("immich", g).MakeRoom(ctx, busy, time.Second)
	if len(g.unloaded) != 0 {
		t.Errorf("enough free, yet %v unloaded", g.unloaded)
	}

	g = &fakeGPU{free: 100, frees: map[string]int{"strata": 6600}}
	roomArbiter("immich", g).MakeRoom(ctx, map[string]bool{"immich": true, "strata": true}, time.Second)
	if len(g.unloaded) != 0 {
		t.Errorf("immich's own Lease was fresh (models loaded), yet %v unloaded", g.unloaded)
	}

	g = &fakeGPU{free: 100, frees: map[string]int{"strata": 6600}}
	roomArbiter("strata", g).MakeRoom(ctx, map[string]bool{"whisper": true}, time.Second)
	if len(g.unloaded) != 0 {
		t.Errorf("strata has no need_mib, yet %v unloaded", g.unloaded)
	}

	g = &fakeGPU{readErr: errors.New("exporter down")}
	roomArbiter("immich", g).MakeRoom(ctx, busy, time.Second)
	if len(g.unloaded) != 0 {
		t.Errorf("unreadable VRAM must go ahead without unloading, got %v", g.unloaded)
	}

	g = &fakeGPU{free: 100, frees: map[string]int{"whisper": 0, "strata": 0}}
	start := time.Now()
	roomArbiter("immich", g).MakeRoom(ctx, busy, time.Second)
	if d := time.Since(start); d > 500*time.Millisecond || strings.Join(g.unloaded, ",") != "whisper,strata" {
		t.Errorf("nothing freed: took %s and unloaded %v; want each victim tried once, settle apart", d, g.unloaded)
	}

	g = &fakeGPU{slow: 3 * time.Second}
	start = time.Now()
	roomArbiter("immich", g).MakeRoom(ctx, busy, time.Second)
	if d := time.Since(start); d > 1500*time.Millisecond {
		t.Errorf("a slow VRAM read took %s; the budget must cover it", d)
	}

	g = &fakeGPU{free: 100, frees: map[string]int{"strata": 6600}}
	a := roomArbiter("jellyfin", g)
	a.MakeRoom(ctx, map[string]bool{"immich": true, "strata": true}, time.Second)
	if strings.Join(g.unloaded, ",") != "whisper,strata" {
		t.Errorf("jellyfin never unloads immich (no unload_url) and must reach strata after whisper: %v", g.unloaded)
	}
	rec := httptest.NewRecorder()
	a.Metrics.ServeHTTP(rec, nil)
	if !strings.Contains(rec.Body.String(), `gpu_arbiter_evictions_total{by="jellyfin",victim="strata",result="ok"} 1`) {
		t.Errorf("metrics:\n%s", rec.Body.String())
	}
}

func TestParseFree(t *testing.T) {
	got, err := parseFree(strings.NewReader("# HELP x\nnvidia_smi_memory_used_bytes{uuid=\"a\"} 1e9\nnvidia_smi_memory_free_bytes{uuid=\"a\"} 3.85908736e+09\n"))
	if err != nil || got != 3680 {
		t.Errorf("free %d MiB, %v; want 3680", got, err)
	}
	if _, err := parseFree(strings.NewReader("nothing\n")); err == nil {
		t.Error("no free metric must be an error")
	}
}

func TestProxyMakesRoom(t *testing.T) {
	g := &fakeGPU{free: 1000, frees: map[string]int{"strata": 6600}}
	a := roomArbiter("immich", g)
	a.Leases = &fakeLeases{fresh: map[string]bool{"strata": true}}
	a.SetApps(map[string]App{"immich": {Weight: 2, NeedMiB: 2942, Paths: []string{"/predict"}}, "strata": {Weight: 3, UnloadURL: "u-strata"}})
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, "ok") }))
	defer up.Close()
	u, _ := url.Parse(up.URL)
	p := httptest.NewServer(a.Proxy(u))
	defer p.Close()
	if body := get(t, p.URL+"/predict"); body != "ok" || strings.Join(g.unloaded, ",") != "strata" {
		t.Errorf("predict %q, unloaded %v; want strata unloaded first", body, g.unloaded)
	}
}

func TestProxyOneBudget(t *testing.T) {
	g := &fakeGPU{slow: 3 * time.Second}
	a := roomArbiter("immich", g)
	f := &fakeLeases{fresh: map[string]bool{"jellyfin": true, "strata": true}}
	a.Leases = f
	a.SetApps(map[string]App{"jellyfin": {Weight: 1}, "immich": {Weight: 2, NeedMiB: 2942, MaxWaitSeconds: 1, Paths: []string{"/predict"}},
		"strata": {Weight: 3, UnloadURL: "u-strata"}})
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, "ok") }))
	defer up.Close()
	u, _ := url.Parse(up.URL)
	p := httptest.NewServer(a.Proxy(u))
	defer p.Close()
	start := time.Now()
	get(t, p.URL+"/predict")
	if d := time.Since(start); d > 1500*time.Millisecond {
		t.Errorf("waiting and making room took %s together, want about immich's 1 s max wait", d)
	}
}

func TestWatchRenewsBeforeMakingRoom(t *testing.T) {
	jf := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.WriteString(w, `[{"NowPlayingItem": {}, "TranscodingInfo": {"IsVideoDirect": false, "VideoCodec": "h264"}}]`)
	}))
	defer jf.Close()
	f := &fakeLeases{fresh: map[string]bool{"strata": true}}
	g := &fakeGPU{free: 100, frees: map[string]int{"strata": 6600}}
	renewedFirst := false
	g.onUnload = func() { renewedFirst = slices.Contains(f.renewals(), "jellyfin") }
	a := roomArbiter("jellyfin", g)
	a.Leases = f
	if !a.WatchOnce(context.Background(), jf.Client(), jf.URL, "k", false) {
		t.Fatal("a transcode is busy")
	}
	if strings.Join(g.unloaded, ",") != "whisper,strata" || !renewedFirst {
		t.Errorf("unloaded %v, renewed before unloading: %v", g.unloaded, renewedFirst)
	}
}

func TestSlowReadAfterUnloadStillReachesNextVictim(t *testing.T) {
	g := &fakeGPU{free: 1100, frees: map[string]int{"whisper": 900, "strata": 6600}}
	g.slowAfterUnload = true
	start := time.Now()
	roomArbiter("immich", g).MakeRoom(context.Background(), map[string]bool{"strata": true, "whisper": true}, 2*time.Second)
	if strings.Join(g.unloaded, ",") != "whisper,strata" {
		t.Errorf("a stalled read after whisper must not use up the budget: unloaded %v after %s", g.unloaded, time.Since(start))
	}
}

// slowLeases answers the first read (Wait's) at once and stalls every later one.
type slowLeases struct {
	fakeLeases
	reads atomic.Int32
}

func (s *slowLeases) Fresh(ctx context.Context) (map[string]bool, error) {
	if s.reads.Add(1) == 1 {
		return map[string]bool{}, nil
	}
	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-time.After(time.Hour):
	}
	return nil, nil
}

func TestProxyLeaseReadInsideBudget(t *testing.T) {
	a := roomArbiter("immich", &fakeGPU{free: 100})
	a.Leases = &slowLeases{}
	a.SetApps(map[string]App{"immich": {Weight: 2, NeedMiB: 2942, MaxWaitSeconds: 1, Paths: []string{"/predict"}}})
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, "ok") }))
	defer up.Close()
	u, _ := url.Parse(up.URL)
	p := httptest.NewServer(a.Proxy(u))
	defer p.Close()
	start := time.Now()
	get(t, p.URL+"/predict")
	if d := time.Since(start); d > 1500*time.Millisecond {
		t.Errorf("a stalled Lease read made the request wait %s, want about the 1 s max wait", d)
	}
}

func TestProxyRenewsBeforeMakingRoom(t *testing.T) {
	f := &fakeLeases{fresh: map[string]bool{"strata": true}}
	g := &fakeGPU{free: 100, frees: map[string]int{"strata": 6600}}
	renewedFirst := false
	g.onUnload = func() { renewedFirst = slices.Contains(f.renewals(), "immich") }
	a := roomArbiter("immich", g)
	a.Leases = f
	a.SetApps(map[string]App{"immich": {Weight: 2, NeedMiB: 2942, Paths: []string{"/predict"}}, "strata": {Weight: 3, UnloadURL: "u-strata"}})
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, "ok") }))
	defer up.Close()
	u, _ := url.Parse(up.URL)
	p := httptest.NewServer(a.Proxy(u))
	defer p.Close()
	get(t, p.URL+"/predict")
	if strings.Join(g.unloaded, ",") != "strata" || !renewedFirst {
		t.Errorf("unloaded %v, immich renewed before unloading: %v", g.unloaded, renewedFirst)
	}
}

// renewingLeases reports an app fresh once it has renewed, like the API server.
type renewingLeases struct{ fakeLeases }

func (l *renewingLeases) Fresh(context.Context) (map[string]bool, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	m := map[string]bool{}
	for k, v := range l.fresh {
		m[k] = v
	}
	for _, r := range l.renewed {
		m[r] = true
	}
	return m, nil
}

func TestConcurrentRequestsWaitForMakingRoom(t *testing.T) {
	l := &renewingLeases{fakeLeases{fresh: map[string]bool{"strata": true}}}
	g := &fakeGPU{free: 100, frees: map[string]int{"strata": 6600}}
	release := make(chan struct{})
	g.onUnload = func() { <-release } // the first request's unload blocks until released
	a := roomArbiter("immich", g)
	a.Leases = l
	a.SetApps(map[string]App{"immich": {Weight: 2, NeedMiB: 2942, Paths: []string{"/predict"}}, "strata": {Weight: 3, UnloadURL: "u-strata"}})
	var mu sync.Mutex
	var reachedAt []int // free MiB when each request reached the app
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		g.mu.Lock()
		f := g.free
		g.mu.Unlock()
		mu.Lock()
		reachedAt = append(reachedAt, f)
		mu.Unlock()
		io.WriteString(w, "ok")
	}))
	defer up.Close()
	u, _ := url.Parse(up.URL)
	p := httptest.NewServer(a.Proxy(u))
	defer p.Close()
	var wg sync.WaitGroup
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func() { defer wg.Done(); get(t, p.URL+"/predict") }()
		time.Sleep(50 * time.Millisecond) // the second arrives while the first is unloading
	}
	time.Sleep(100 * time.Millisecond)
	close(release)
	wg.Wait()
	if len(reachedAt) != 2 || reachedAt[0] < 2942 || reachedAt[1] < 2942 {
		t.Errorf("free MiB when each request reached immich: %v; both must wait for the room", reachedAt)
	}
}

func TestMakeRoomAlsoUnloadsAppsWithoutAFreshLease(t *testing.T) {
	// Strata loaded by its startup probe: it holds 6,600 MiB, but its Lease is stale.
	g := &fakeGPU{free: 3, frees: map[string]int{"strata": 6600}}
	roomArbiter("immich", g).MakeRoom(context.Background(), map[string]bool{}, time.Second)
	if strings.Join(g.unloaded, ",") != "whisper,strata" {
		t.Errorf("unloaded %v, want whisper then strata even with stale Leases", g.unloaded)
	}
}

func TestMakeRoomKillsWhenUnloadIsNotEnough(t *testing.T) {
	for _, tc := range []struct {
		name      string
		unloadErr error
	}{{"unload answered 409", errors.New("unload answered 409")}, {"unload answered but nothing freed", nil}} {
		t.Run(tc.name, func(t *testing.T) {
			var kills []string
			free := 3
			var mu sync.Mutex
			a := &Arbiter{Name: "immich", Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Metrics: &Metrics{},
				GPU: GPU{
					Free:   func(context.Context) (int, error) { mu.Lock(); defer mu.Unlock(); return free, nil },
					Unload: func(context.Context, string) error { return tc.unloadErr },
					Kill: func(_ context.Context, ns, sel string) (int, error) {
						mu.Lock()
						defer mu.Unlock()
						kills = append(kills, ns+"/"+sel)
						free = 7700
						return 1, nil
					},
				}}
			a.SetApps(map[string]App{"immich": {Weight: 2, NeedMiB: 2942},
				"strata": {Weight: 3, UnloadURL: "u-strata", KillNamespace: "ai", KillSelector: "app=llama-server"}})
			a.MakeRoom(context.Background(), map[string]bool{}, 2*time.Second)
			if strings.Join(kills, ",") != "ai/app=llama-server" {
				t.Errorf("kills %v, want ai/app=llama-server once", kills)
			}
			rec := httptest.NewRecorder()
			a.Metrics.ServeHTTP(rec, nil)
			if !strings.Contains(rec.Body.String(), `victim="strata",result="killed"} 1`) {
				t.Errorf("metrics:\n%s", rec.Body.String())
			}
		})
	}
}

func TestMakeRoomNoKillWithoutSelectorOrWhenUnloadWorked(t *testing.T) {
	killed := false
	g := &fakeGPU{free: 100, frees: map[string]int{"strata": 6600}}
	a := roomArbiter("immich", g)
	gpu := a.GPU
	gpu.Kill = func(context.Context, string, string) (int, error) { killed = true; return 1, nil }
	a.GPU = gpu
	a.SetApps(map[string]App{"immich": {Weight: 2, NeedMiB: 2942},
		"strata": {Weight: 3, UnloadURL: "u-strata", KillNamespace: "ai", KillSelector: "app=llama-server"}})
	a.MakeRoom(context.Background(), map[string]bool{}, time.Second)
	if killed {
		t.Error("the unload freed enough, yet the pod was killed")
	}
	g = &fakeGPU{free: 100, frees: map[string]int{"strata": 0}}
	a = roomArbiter("immich", g)
	gpu = a.GPU
	gpu.Kill = func(context.Context, string, string) (int, error) { killed = true; return 1, nil }
	a.GPU = gpu
	a.SetApps(map[string]App{"immich": {Weight: 2, NeedMiB: 2942}, "strata": {Weight: 3, UnloadURL: "u-strata"}})
	a.MakeRoom(context.Background(), map[string]bool{}, time.Second)
	if killed {
		t.Error("strata has no kill selector, yet a pod was killed")
	}
}

func TestParseSelector(t *testing.T) {
	if m, err := parseSelector("app=llama-server,tier=gpu"); err != nil || m["app"] != "llama-server" || m["tier"] != "gpu" {
		t.Errorf("parse: %v %v", m, err)
	}
	for _, bad := range []string{"", "app", "app!=x", "app in (a,b)", "!app", "app==x", "=x", "app=", "app=x,", "app=a,app=b"} {
		if _, err := parseSelector(bad); err == nil {
			t.Errorf("%q must be refused", bad)
		}
	}
}

func TestKubeKillDeletesOnlyMatchingPods(t *testing.T) {
	var deleted []string
	var listQuery string
	api := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == "GET" && r.URL.Path == "/api/v1/namespaces/ai/pods":
			listQuery = r.URL.Query().Get("labelSelector")
			// The API also returns a pod that doesn't match, as a buggy or tampered answer would.
			io.WriteString(w, `{"items": [
				{"metadata": {"name": "llama-server-abc", "uid": "u1", "resourceVersion": "7", "labels": {"app": "llama-server"}}},
				{"metadata": {"name": "llama-server-changed", "uid": "u2", "resourceVersion": "8", "labels": {"app": "llama-server"}}},
				{"metadata": {"name": "open-webui-xyz", "uid": "u3", "resourceVersion": "9", "labels": {"app": "open-webui"}}},
				{"metadata": {"name": "nolabels", "uid": "u4", "resourceVersion": "1"}}]}`)
		case r.Method == "DELETE" && strings.HasPrefix(r.URL.Path, "/api/v1/namespaces/ai/pods/"):
			name := strings.TrimPrefix(r.URL.Path, "/api/v1/namespaces/ai/pods/")
			var opts struct {
				GracePeriodSeconds int               `json:"gracePeriodSeconds"`
				Preconditions      map[string]string `json:"preconditions"`
			}
			json.NewDecoder(r.Body).Decode(&opts)
			current := map[string][2]string{"llama-server-abc": {"u1", "7"}, "llama-server-changed": {"u2", "99"}}[name]
			if opts.GracePeriodSeconds != 5 || opts.Preconditions["uid"] != current[0] || opts.Preconditions["resourceVersion"] != current[1] {
				w.WriteHeader(409) // the pod changed since the list: the API server refuses the delete
				return
			}
			deleted = append(deleted, name)
			w.WriteHeader(200)
		default:
			w.WriteHeader(404)
		}
	}))
	defer api.Close()
	tok := filepath.Join(t.TempDir(), "token")
	os.WriteFile(tok, []byte("tok"), 0o600)
	k := &kube{base: api.URL, ns: "gpu-arbiter", holder: "x", token: tok, c: api.Client()}
	n, err := k.Kill(context.Background(), "ai", "app=llama-server")
	if err == nil || n != 1 || strings.Join(deleted, ",") != "llama-server-abc" || listQuery != "app=llama-server" {
		t.Errorf("killed %d %v (%v), list query %q; want only llama-server-abc, and an error for the changed pod", n, deleted, err, listQuery)
	}
	deleted = nil
	listQuery = ""
	for _, bad := range []string{"app!=x", "app=llama-server,app=open-webui"} {
		if _, err := k.Kill(context.Background(), "ai", bad); err == nil || len(deleted) != 0 || listQuery != "" {
			t.Errorf("%q must be refused before any call: %v %v %q", bad, err, deleted, listQuery)
		}
	}
}

func TestMakeRoomCountsWhatKillReturns(t *testing.T) {
	for _, tc := range []struct {
		name   string
		n      int
		err    error
		result string
	}{
		{"nothing deleted", 0, nil, "error"},
		{"one deleted, then a failure", 1, errors.New("409"), "killed"},
		{"failed outright", 0, errors.New("403"), "error"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			a := &Arbiter{Name: "immich", Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Metrics: &Metrics{},
				GPU: GPU{
					Free:   func(context.Context) (int, error) { return 3, nil },
					Unload: func(context.Context, string) error { return errors.New("409") },
					Kill:   func(context.Context, string, string) (int, error) { return tc.n, tc.err },
				}}
			a.SetApps(map[string]App{"immich": {Weight: 2, NeedMiB: 2942},
				"strata": {Weight: 3, UnloadURL: "u", KillNamespace: "ai", KillSelector: "app=llama-server"}})
			a.MakeRoom(context.Background(), map[string]bool{}, time.Second)
			rec := httptest.NewRecorder()
			a.Metrics.ServeHTTP(rec, nil)
			if want := `victim="strata",result="` + tc.result + `"} 1`; !strings.Contains(rec.Body.String(), want) {
				t.Errorf("want %s in:\n%s", want, rec.Body.String())
			}
		})
	}
}
