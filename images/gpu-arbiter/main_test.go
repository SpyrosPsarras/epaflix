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

var apps = map[string]App{
	"jellyfin": {Weight: 1, HoldSeconds: 60},
	"immich":   {Weight: 2, HoldSeconds: 300, MaxWaitSeconds: 1, Paths: []string{"/predict"}},
	"strata":   {Weight: 3, HoldSeconds: 330, Paths: []string{"/v1/chat/completions"}},
	"whisper":  {Weight: 4, HoldSeconds: 60, Paths: []string{"/asr"}},
}

type fakeLeases struct {
	mu      sync.Mutex
	fresh   map[string]bool
	err     error
	renewed []string
}

func (f *fakeLeases) Fresh(context.Context) (map[string]bool, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.fresh, f.err
}

func (f *fakeLeases) Renew(_ context.Context, app string, _ int) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.renewed = append(f.renewed, app)
	return nil
}

func (f *fakeLeases) set(m map[string]bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.fresh = m
}

func (f *fakeLeases) renewals() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slices.Clone(f.renewed)
}

func arbiter(name string, l Leases) *Arbiter {
	a := &Arbiter{Name: name, Leases: l, Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	a.SetApps(apps)
	return a
}

func init() { poll = 20 * time.Millisecond }

func TestWeights(t *testing.T) {
	fresh := map[string]bool{"jellyfin": true, "immich": false, "strata": true, "whisper": true, "unknown": true}
	for name, want := range map[string][]string{
		"jellyfin": nil, // never waits
		"immich":   {"jellyfin"},
		"strata":   {"jellyfin"}, // immich's lease is stale
		"whisper":  {"jellyfin", "strata"},
	} {
		got := arbiter(name, nil).busyAbove(fresh)
		slices.Sort(got)
		if !slices.Equal(got, want) {
			t.Errorf("%s waits for %v, want %v", name, got, want)
		}
	}
}

func TestNoConfigNeverWaits(t *testing.T) {
	a := &Arbiter{Name: "whisper", Leases: &fakeLeases{fresh: map[string]bool{"jellyfin": true}}, Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	if got := a.Wait(context.Background()); got != "clear" {
		t.Errorf("before the config is read: %s, want clear (fail open)", got)
	}
	a.SetApps(map[string]App{"jellyfin": {Weight: 1}})
	if got := a.Wait(context.Background()); got != "clear" {
		t.Errorf("an app missing from the config: %s, want clear", got)
	}
}

func TestRefresh(t *testing.T) {
	a := arbiter("whisper", nil)
	ctx, cancel := context.WithCancel(context.Background())
	calls := 0
	a.refresh(ctx, func(context.Context) (map[string]App, error) {
		calls++
		cancel()
		return nil, errors.New("api down")
	})
	if calls != 1 || a.config()["whisper"].Weight != 4 {
		t.Errorf("an unreadable config must keep the last one: weight %d", a.config()["whisper"].Weight)
	}
	ctx, cancel = context.WithCancel(context.Background())
	a.refresh(ctx, func(context.Context) (map[string]App, error) {
		cancel()
		return map[string]App{"whisper": {Weight: 9}}, nil
	})
	if a.config()["whisper"].Weight != 9 {
		t.Error("a new config must replace the old one")
	}
}

func TestWait(t *testing.T) {
	ctx := context.Background()
	if got := arbiter("whisper", &fakeLeases{fresh: map[string]bool{"whisper": true}}).Wait(ctx); got != "clear" {
		t.Errorf("own lease only: %s", got)
	}
	if got := arbiter("whisper", &fakeLeases{err: errors.New("api down")}).Wait(ctx); got != "api_error" {
		t.Errorf("api down must fail open: %s", got)
	}
	start := time.Now()
	if got := arbiter("immich", &fakeLeases{fresh: map[string]bool{"jellyfin": true}}).Wait(ctx); got != "max_wait" {
		t.Errorf("immich behind jellyfin: %s", got)
	}
	if d := time.Since(start); d < time.Second || d > 2*time.Second {
		t.Errorf("immich waited %s, want about its 1 s max", d)
	}
	f := &fakeLeases{fresh: map[string]bool{"strata": true}}
	time.AfterFunc(100*time.Millisecond, func() { f.set(map[string]bool{"strata": false}) })
	if got := arbiter("whisper", f).Wait(ctx); got != "clear" {
		t.Errorf("whisper after strata goes idle: %s", got)
	}
	cctx, cancel := context.WithTimeout(ctx, 50*time.Millisecond)
	defer cancel()
	if got := arbiter("whisper", &fakeLeases{fresh: map[string]bool{"jellyfin": true}}).Wait(cctx); got != "cancelled" {
		t.Errorf("whisper with no max wait and a gone client: %s", got)
	}
	// A client gone while the Leases were read is not an API outage: nothing starts, nothing is held.
	if got := arbiter("strata", &fakeLeases{err: cctx.Err()}).Wait(cctx); got != "cancelled" {
		t.Errorf("strata cancelled during the read: %s", got)
	}
}

func TestProxy(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, "ok "+r.URL.Path) }))
	defer up.Close()
	u, _ := url.Parse(up.URL)
	f := &fakeLeases{fresh: map[string]bool{"strata": true}}
	p := httptest.NewServer(arbiter("whisper", f).Proxy(u))
	defer p.Close()

	start := time.Now()
	if body := get(t, p.URL+"/health"); body != "ok /health" || time.Since(start) > 200*time.Millisecond {
		t.Errorf("a non-GPU path must pass at once: %q after %s", body, time.Since(start))
	}
	if r := f.renewals(); len(r) != 0 {
		t.Errorf("a non-GPU path renewed %v", r)
	}
	time.AfterFunc(150*time.Millisecond, func() { f.set(map[string]bool{"strata": false}) })
	start = time.Now()
	if body := get(t, p.URL+"/asr?task=transcribe"); body != "ok /asr" {
		t.Errorf("asr answered %q", body)
	}
	if d := time.Since(start); d < 150*time.Millisecond {
		t.Errorf("asr went ahead after %s while strata was busy", d)
	}
	if r := f.renewals(); !slices.Equal(r, []string{"whisper", "whisper"}) {
		t.Errorf("renewals %v, want one before and one after the request", r)
	}
}

func get(t *testing.T, u string) string {
	t.Helper()
	resp, err := http.Get(u)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	return string(b)
}

func TestTranscoding(t *testing.T) {
	var s []Session
	json.Unmarshal([]byte(`[
		{"NowPlayingItem": {"Name": "a"}},
		{"NowPlayingItem": {"Name": "b"}, "TranscodingInfo": {"IsVideoDirect": true, "IsAudioDirect": false, "VideoCodec": "h264"}},
		{"NowPlayingItem": {"Name": "song"}, "TranscodingInfo": {"IsVideoDirect": false, "IsAudioDirect": false, "AudioCodec": "aac"}},
		{"TranscodingInfo": {"IsVideoDirect": false}}
	]`), &s)
	if transcoding(s) {
		t.Error("direct play, audio-only transmux, audio-only transcode and a stopped session use no GPU")
	}
	json.Unmarshal([]byte(`[{"NowPlayingItem": {}, "TranscodingInfo": {"IsVideoDirect": false, "VideoCodec": "h264"}}]`), &s)
	if !transcoding(s) {
		t.Error("a video transcode uses the GPU")
	}
}

func TestWatchOnce(t *testing.T) {
	status, body, auth := 200, `[]`, ""
	jf := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		auth = r.Header.Get("Authorization")
		w.WriteHeader(status)
		io.WriteString(w, body)
	}))
	defer jf.Close()
	f := &fakeLeases{}
	a := arbiter("jellyfin", f)
	if a.WatchOnce(context.Background(), jf.Client(), jf.URL, "k", false) || len(f.renewals()) != 0 {
		t.Error("idle jellyfin held its lease")
	}
	if auth != `MediaBrowser Token="k"` {
		t.Errorf("auth header %q", auth)
	}
	body = `[{"NowPlayingItem": {}, "TranscodingInfo": {"IsVideoDirect": false, "VideoCodec": "h264"}}]`
	if !a.WatchOnce(context.Background(), jf.Client(), jf.URL, "k", false) || len(f.renewals()) != 1 {
		t.Error("a transcode must renew the lease")
	}
	status = 401
	if !a.WatchOnce(context.Background(), jf.Client(), jf.URL, "k", true) || len(f.renewals()) != 2 {
		t.Error("a failed check must hold the lease (fail closed)")
	}
}

func TestKubeLeases(t *testing.T) {
	store := map[string]lease{}
	api := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer tok" {
			w.WriteHeader(401)
			return
		}
		base := "/apis/coordination.k8s.io/v1/namespaces/ns/leases"
		name := strings.TrimPrefix(strings.TrimPrefix(r.URL.Path, base), "/")
		switch {
		case r.URL.Path == "/api/v1/namespaces/ns/configmaps/gpu-arbiter":
			json.NewEncoder(w).Encode(map[string]any{"data": map[string]string{"apps.json": `{"whisper": {"weight": 4, "paths": ["/asr"]}}`}})
		case r.Method == "GET" && name == "":
			items := []lease{}
			for _, l := range store {
				items = append(items, l)
			}
			json.NewEncoder(w).Encode(map[string]any{"items": items})
		case r.Method == "GET":
			l, ok := store[name]
			if !ok {
				w.WriteHeader(404)
				return
			}
			json.NewEncoder(w).Encode(l)
		case r.Method == "POST" || r.Method == "PUT":
			var l lease
			json.NewDecoder(r.Body).Decode(&l)
			store[l.Metadata["name"].(string)] = l
			w.WriteHeader(201)
		default:
			w.WriteHeader(405)
		}
	}))
	defer api.Close()
	tok := filepath.Join(t.TempDir(), "token")
	os.WriteFile(tok, []byte("tok\n"), 0o600)
	k := &kube{base: api.URL, ns: "ns", holder: "pod-1", token: tok, c: api.Client()}
	ctx := context.Background()

	if err := k.Renew(ctx, "whisper", 60); err != nil {
		t.Fatal(err)
	}
	if err := k.Renew(ctx, "whisper", 60); err != nil { // the second renew updates
		t.Fatal(err)
	}
	if err := k.Renew(ctx, "strata", 1); err != nil {
		t.Fatal(err)
	}
	l := store["gpu-whisper"]
	if l.Spec.HolderIdentity != "pod-1" || l.Spec.LeaseDurationSeconds != 60 || l.Metadata["labels"] == nil {
		t.Errorf("lease %+v", l)
	}
	fresh, err := k.Fresh(ctx)
	if err != nil || !fresh["whisper"] || !fresh["strata"] {
		t.Errorf("fresh %v, %v", fresh, err)
	}
	later := freshOf([]lease{store["gpu-whisper"], store["gpu-strata"]}, time.Now().Add(2*time.Second))
	if !later["whisper"] || later["strata"] {
		t.Errorf("after 2 s: %v, want whisper fresh and strata stale", later)
	}
	cfg, err := k.Config(ctx)
	if err != nil || cfg["whisper"].Weight != 4 || cfg["whisper"].Paths[0] != "/asr" {
		t.Errorf("config %v, %v", cfg, err)
	}
	k.token = filepath.Join(t.TempDir(), "missing")
	if _, err := k.Fresh(ctx); err == nil {
		t.Error("no token must be an error, so the proxy fails open")
	}
}

// conflictLeases fails a renew that overlaps another, like the API server's version check.
type conflictLeases struct {
	fakeLeases
	busy      atomic.Bool
	conflicts atomic.Int32
}

func (c *conflictLeases) Renew(ctx context.Context, app string, hold int) error {
	if !c.busy.CompareAndSwap(false, true) {
		c.conflicts.Add(1)
		return errors.New("409")
	}
	defer c.busy.Store(false)
	time.Sleep(5 * time.Millisecond) // GET, then PUT
	return c.fakeLeases.Renew(ctx, app, hold)
}

func TestParallelRenewsDoNotConflict(t *testing.T) {
	c := &conflictLeases{}
	a := arbiter("whisper", c)
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() { defer wg.Done(); a.renew(context.Background()) }()
	}
	wg.Wait()
	if n := c.conflicts.Load(); n != 0 || len(c.renewals()) != 8 {
		t.Errorf("8 parallel renews: %d conflicts, %d done; want 0 and 8", n, len(c.renewals()))
	}
}
