package main

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func init() { roomPoll, settle = 10*time.Millisecond, 50*time.Millisecond }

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
