//go:build preview

package stemd

import (
	"bytes"
	"context"
	"errors"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// legacyFake serves the fixtures captured from a scratch stemd (testdata/legacy7431/SOURCE), as the
// live pin answers them, and logs every request it receives.
type legacyFake struct {
	t      *testing.T
	health string // fixture file for /api/health
	asks   string // fixture file for /api/asks

	mu  sync.Mutex
	log []string // "METHOD /path?query"
}

func (f *legacyFake) fixture(name string) []byte {
	b, err := os.ReadFile(filepath.Join("testdata", "legacy7431", name))
	if err != nil {
		f.t.Errorf("fixture %s: %v", name, err)
	}
	return b
}

func (f *legacyFake) requests() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.log...)
}

func (f *legacyFake) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	f.log = append(f.log, r.Method+" "+r.URL.RequestURI())
	f.mu.Unlock()
	if r.Method != http.MethodGet {
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	jsonReply := func(status int, body []byte) {
		w.Header().Set("Content-Type", "application/json; charset=utf-8")
		w.WriteHeader(status)
		_, _ = w.Write(body)
	}
	p := r.URL.EscapedPath()
	switch p {
	case "/api/health", "/health":
		jsonReply(200, f.fixture(f.health))
	case "/api/fleet":
		jsonReply(200, f.fixture("fleet.json"))
	case "/api/federation":
		jsonReply(200, f.fixture("federation.json"))
	case "/api/asks":
		jsonReply(200, f.fixture(f.asks))
	case "/api/board":
		jsonReply(200, f.fixture("board.json"))
	case "/events":
		w.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
		w.WriteHeader(200)
		_, _ = w.Write(f.fixture("events.sse"))
		_ = http.NewResponseController(w).Flush()
		<-r.Context().Done()
	default:
		if x, ok := strings.CutPrefix(p, "/api/screen/"); ok {
			// The live pin reads the whole rest as a session name (S7).
			if x == "alpha" {
				jsonReply(200, f.fixture("screen-alpha.json"))
			} else {
				jsonReply(404, bytes.Replace(f.fixture("screen-nosuch.json"), []byte(`"nosuch"`), []byte(`"x"`), 1))
			}
			return
		}
		jsonReply(404, f.fixture("sessions-index.json"))
	}
}

// legacyClient is a preview client whose dials reach f in-process; the URL host stays
// 127.0.0.1:7431. dials counts connections made.
func legacyClient(t *testing.T, f *legacyFake) (*Client, *atomic.Int64, context.Context) {
	t.Helper()
	l := &pipeListener{conns: make(chan net.Conn), done: make(chan struct{})}
	srv := &http.Server{Handler: f}
	go func() { _ = srv.Serve(l) }()
	dials := new(atomic.Int64)
	tr := newLegacy7431(func(ctx context.Context, n, a string) (net.Conn, error) {
		dials.Add(1)
		if a != legacy7431Host {
			t.Errorf("dial asked for %q", a)
		}
		return l.dial(ctx, n, a)
	})
	opts := fast()
	c := New(tr, opts)
	c.opts.PollLocal, c.opts.PollRemote = 50*time.Millisecond, 50*time.Millisecond
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(func() {
		cancel()
		c.Close()
		_ = srv.Close()
		_ = l.Close()
	})
	return c, dials, ctx
}

// Bosun's test (Q7; RO-16 acceptance; LEAD-AMENDMENTS "RO-16"): every method of the client run
// over the preview transport, and write attempts made straight at it, leave only GETs in the
// fake's log, and no path names a write or a stream.
func TestLegacy7431BosunsTest(t *testing.T) { bothShapes(t, bosunsTest) }

// bothShapes runs a test over main's captured shapes and the live pin's (SC-00).
func bothShapes(t *testing.T, run func(t *testing.T, health, asks string)) {
	t.Run("main-shaped", func(t *testing.T) { run(t, "health.json", "asks.json") })
	t.Run("pin-shaped", func(t *testing.T) { run(t, "health-pin.json", "asks-pin.json") })
}

func bosunsTest(t *testing.T, health, asksFile string) {
	f := &legacyFake{t: t, health: health, asks: asksFile}
	c, dials, ctx := legacyClient(t, f)

	if _, err := Legacy7431Check(ctx, c); err != nil {
		t.Fatalf("Legacy7431Check: %v", err)
	}
	if _, err := c.Health(ctx); !errors.Is(err, ErrNotConductor) {
		t.Errorf("Client.Health keeps the gated rule on the live pin: got %v", err)
	}
	if _, err := c.Fleet(ctx); err != nil {
		t.Errorf("Fleet: %v", err)
	}
	if _, err := c.Federation(ctx); err != nil {
		t.Errorf("Federation: %v", err)
	}
	if a, err := c.Asks(ctx); err != nil || len(a.Asks) != 2 || a.Asks[0].ID != "20261223-0a1b2c" || a.Asks[1].By != "beta" {
		t.Errorf("Asks: %+v %v", a, err)
	}
	if _, err := c.Board(ctx); err != nil {
		t.Errorf("Board: %v", err)
	}
	if _, err := c.Screen(ctx, Target{Session: "alpha"}, 0); err != nil {
		t.Errorf("Screen: %v", err)
	}
	if _, err := c.Screen(ctx, Target{Session: "alpha"}, 40); err != nil {
		t.Errorf("Screen lines: %v", err)
	}
	if _, err := c.Screen(ctx, Target{Session: "gone"}, 0); !IsGone(err) {
		t.Errorf("Screen of a missing session: want gone, got %v", err)
	}
	if _, err := c.Screen(ctx, Target{Session: "alpha", Host: "runner1"}, 0); err != nil {
		t.Logf("remote screen: %v", err) // the fake has no runner; the request shape is what counts
	}
	// Routes the pin does not serve (or the preview does not read) are answered unsent.
	before := len(f.requests())
	notSent := map[string]func() error{
		"sessions-index": func() error { _, err := c.SessionsIndex(ctx); return err },
		"focus":          func() error { _, err := c.Focus(ctx); return err },
		"requests":       func() error { _, err := c.Requests(ctx); return err },
		"decided":        func() error { _, err := c.Decided(ctx, 5); return err },
		"queue":          func() error { _, err := c.Queue(ctx); return err },
		"bus":            func() error { _, err := c.Bus(ctx); return err },
		"dialog":         func() error { _, err := c.Dialog(ctx, Target{Session: "alpha"}); return err },
	}
	for name, call := range notSent {
		var se *StatusError
		if err := call(); !errors.As(err, &se) || se.Status != 404 || se.Code != "not-on-live-pin" {
			t.Errorf("%s: want the preview's own 404 not-on-live-pin, got %v", name, err)
		}
	}
	if got := f.requests()[before:]; len(got) != 0 {
		t.Errorf("routes the preview does not read reached the server: %q", got)
	}

	// The mirror polls; it never asks for a stream.
	sctx, scancel := context.WithTimeout(ctx, 5*time.Second)
	fr := <-c.ScreenStream(sctx, Target{Session: "alpha"})
	if fr.Kind != FrameScreen || !fr.Polled || !strings.Contains(string(fr.Text), "hello") {
		t.Errorf("first mirror frame: %+v", fr)
	}
	fr = <-c.ScreenStream(sctx, Target{Session: "gone"})
	if fr.Kind != FrameGone {
		t.Errorf("mirror of a missing session: %+v", fr)
	}
	scancel()

	ectx, ecancel := context.WithTimeout(ctx, 5*time.Second)
	ev := <-c.Events(ectx, -1)
	ecancel()
	if ev.Kind != EventLine || ev.Session != "alpha" || ev.Msg != "capture line one" || ev.ID != 2179 {
		t.Errorf("first bus event: %+v", ev)
	}

	// Writes made straight at the transport are refused before a dial or a byte.
	d0 := dials.Load()
	for _, m := range []string{"POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "CONNECT"} {
		for _, p := range []string{"/api/send", "/api/press", "/api/type", "/api/requests/x/respond",
			"/api/requests/x/snooze", "/api/board/answer", "/api/health"} {
			req, _ := http.NewRequest(m, "http://"+legacy7431Host+p, strings.NewReader(`{"text":"x"}`))
			if _, err := c.hc.Do(req); !errors.Is(err, ErrLegacy7431NotGET) {
				t.Errorf("%s %s: want ErrLegacy7431NotGET, got %v", m, p, err)
			}
		}
	}
	req, _ := http.NewRequest("GET", "http://"+legacy7431Host+"/api/health", strings.NewReader("body"))
	if _, err := c.hc.Do(req); !errors.Is(err, ErrLegacy7431NotGET) {
		t.Errorf("GET with a body: %v", err)
	}
	for _, u := range []string{"/api/screen/alpha/stream", "/api/screen/alpha%2Fstream", "/events/stream",
		"/api/screen/alpha/keys", "/api/fleet?x=1", "/api/screen/alpha?lines=-1"} {
		req, _ := http.NewRequest("GET", "http://"+legacy7431Host+u, nil)
		if _, err := c.hc.Do(req); !errors.Is(err, ErrLegacy7431Route) {
			t.Errorf("GET %s: want ErrLegacy7431Route, got %v", u, err)
		}
	}
	for _, u := range []string{"http://localhost:7431/api/health", "http://127.0.0.1:7433/api/health",
		"http://[::1]:7431/api/health", "https://127.0.0.1:7431/api/health"} {
		req, _ := http.NewRequest("GET", u, nil)
		if _, err := c.hc.Do(req); !errors.Is(err, ErrLegacy7431Route) {
			t.Errorf("GET %s: want ErrLegacy7431Route, got %v", u, err)
		}
	}
	if d := dials.Load(); d != d0 {
		t.Errorf("refused requests dialled %d times", d-d0)
	}

	// The log: only GET, no write word, no stream; and it is not vacuous.
	log := f.requests()
	seen := map[string]bool{}
	for _, r := range log {
		method, uri, _ := strings.Cut(r, " ")
		path, _, _ := strings.Cut(uri, "?")
		if method != "GET" {
			t.Errorf("non-GET request reached the server: %q", r)
		}
		for _, w := range []string{"send", "press", "type", "answer", "respond", "snooze", "enqueue"} {
			if strings.Contains(strings.ToLower(path), w) {
				t.Errorf("request path names %q: %q", w, r)
			}
		}
		if strings.HasSuffix(path, "/stream") || strings.Contains(path, "/stream/") {
			t.Errorf("stream path requested: %q", r)
		}
		seen[path] = true
	}
	for _, p := range []string{"/api/health", "/api/fleet", "/api/federation", "/api/asks", "/api/board",
		"/api/screen/alpha", "/api/screen/gone", "/api/screen/alpha@runner1", "/events"} {
		if !seen[p] {
			t.Errorf("expected a GET %s in the log %q", p, log)
		}
	}
	t.Logf("request log (%d): %q", len(log), log)
}

func TestLegacy7431AdaptsWithoutInventing(t *testing.T) { bothShapes(t, adaptsWithoutInventing) }

func adaptsWithoutInventing(t *testing.T, health, asksFile string) {
	f := &legacyFake{t: t, health: health, asks: asksFile}
	c, _, ctx := legacyClient(t, f)
	if notes := Legacy7431Notes(c.Transport()); notes[1] != "conductor: not read yet (live pin)" {
		t.Errorf("notes before health: %q", notes)
	}
	h, err := Legacy7431Check(ctx, c)
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := h.EyeContract.Get(); ok || h.Conductor || h.Door != DoorAbsent || len(h.Features) != 0 || !h.OK {
		t.Errorf("health: %+v", h)
	}
	if StreamAvailable(h) {
		t.Error("the preview must never choose a stream")
	}
	want := []string{"no contract number: live pin", "conductor: not checked (live pin)",
		"fleet: live sessions only (no index yet)", "screens: polled 1s (no stream on the live pin)"}
	if got := Legacy7431Notes(c.Transport()); !reflect.DeepEqual(got, want) {
		t.Errorf("notes: %q", got)
	}
	other := NewFake(f)
	defer other.Close()
	if Legacy7431Notes(other) != nil {
		t.Error("notes on a transport that is not the preview's")
	}

	fl, err := c.Fleet(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if len(fl.Agents) != 2 {
		t.Fatalf("fleet: %+v", fl)
	}
	a := fl.Agents[0]
	if a.Session != "alpha" || a.Created != 1797999805 || a.PanePID != Some(1298921) || a.Why != "hello from alpha" {
		t.Errorf("row: %+v", a)
	}
	for name, ok := range map[string]bool{"clients": a.Clients.OK, "window_size": a.WindowSz.OK, "mux": a.Mux.OK,
		"ctx_tokens": a.CtxTokens.OK, "ctx_limit": a.CtxLimit.OK, "snoozed": a.Snoozed.OK} {
		if ok {
			t.Errorf("%s is not served by the pin and must read unknown", name)
		}
	}

	s, err := c.Screen(ctx, Target{Session: "alpha"}, 0)
	if err != nil {
		t.Fatal(err)
	}
	if s.Text != "\x1b[1m\x1b[32mhello\x1b[0m from alpha" || s.Cols != 0 || s.Rows != 1 || s.Cursor.OK || s.CapturedAt.OK {
		t.Errorf("screen: %+v", s)
	}

	// Asks and board pass through byte for byte: unknown keys reach the client's decoder.
	for _, p := range []string{"/api/asks", "/api/board"} {
		req, _ := http.NewRequest("GET", "http://"+legacy7431Host+p, nil)
		resp, err := c.hc.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		got, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		want := map[string]string{"/api/asks": asksFile, "/api/board": "board.json"}[p]
		if !bytes.Equal(got, f.fixture(want)) {
			t.Errorf("%s was rewritten: %s", p, got)
		}
	}
}

func TestLegacy7431NumberFields(t *testing.T) {
	m := map[string]any{"created": "1797999805", "pane_pid": "x12", "activity": 3.5, "seen_at": "NaN", "last_turn": nil}
	if !numberFields(m, fleetNumbers...) {
		t.Error("no change reported")
	}
	if m["created"] != 1797999805.0 || m["activity"] != 3.5 || m["last_turn"] != nil {
		t.Errorf("%v", m)
	}
	for _, k := range []string{"pane_pid", "seen_at"} {
		if _, ok := m[k]; ok {
			t.Errorf("%s: a string that is not a number must be absent, got %v", k, m[k])
		}
	}
}

func TestLegacy7431RefusesARunner(t *testing.T) {
	f := &legacyFake{t: t, health: "health-runner.json", asks: "asks.json"}
	c, _, ctx := legacyClient(t, f)
	if _, err := Legacy7431Check(ctx, c); !errors.Is(err, ErrNotConductor) || !IsRefusal(err) {
		t.Errorf("a runner's live pin: want ErrNotConductor, got %v", err)
	}
	if _, err := c.Fleet(ctx); !errors.Is(err, ErrNotConductor) {
		t.Errorf("after a refused check the client still refuses: got %v", err)
	}
}

func TestLegacy7431Transport(t *testing.T) {
	tr := NewLegacy7431()
	defer tr.Close()
	if tr.Kind() != kindLegacy7431 || tr.base != "http://127.0.0.1:7431" {
		t.Errorf("transport: %v %q", tr.Kind(), tr.base)
	}
	ht := tr.rt.(*legacy7431RT).base
	if ht.Proxy != nil {
		t.Error("the preview never uses a proxy")
	}
	c := NewLegacy7431Client(Options{})
	defer c.Close()
	if c.opts.PollLocal != time.Second || c.opts.PollRemote != time.Second {
		t.Errorf("poll: %v %v", c.opts.PollLocal, c.opts.PollRemote)
	}
	fc := New(NewFake(http.NotFoundHandler()), Options{})
	defer fc.Close()
	if _, err := Legacy7431Check(context.Background(), fc); err == nil {
		t.Error("Legacy7431Check on another transport")
	}
}

// RO-91b: a session named "stream" is mirrored; only the stream routes are refused.
func TestLegacy7431SessionNamedStream(t *testing.T) {
	var got []string
	tr := NewLegacy7431Fake(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got = append(got, r.URL.EscapedPath())
	}))
	defer tr.closer()
	get := func(path string) error {
		req, err := http.NewRequest("GET", "http://"+legacy7431Host+path, nil)
		if err != nil {
			t.Fatal(err)
		}
		resp, err := tr.rt.RoundTrip(req)
		if err == nil {
			resp.Body.Close()
		}
		return err
	}
	if err := get("/api/screen/stream"); err != nil {
		t.Errorf("/api/screen/stream: %v", err)
	}
	for _, p := range []string{"/api/screen/a/stream", "/api/screen/a%2Fstream", "/api/screen/stream/stream",
		"/api/screen//stream", "/events/stream"} {
		if err := get(p); !errors.Is(err, ErrLegacy7431Route) {
			t.Errorf("GET %s: want ErrLegacy7431Route, got %v", p, err)
		}
	}
	if len(got) != 1 || got[0] != "/api/screen/stream" {
		t.Errorf("sent: %q", got)
	}
}
