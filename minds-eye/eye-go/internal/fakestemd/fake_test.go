package fakestemd

import (
	"bufio"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

func serve(t *testing.T, f *Fake) *httptest.Server {
	t.Helper()
	s := httptest.NewServer(f)
	t.Cleanup(func() { f.CutStreams(); s.Close() })
	return s
}

func do(t *testing.T, s *httptest.Server, method, path string, header ...string) (int, map[string]any) {
	t.Helper()
	req, err := http.NewRequest(method, s.URL+path, nil)
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i+1 < len(header); i += 2 {
		req.Header.Set(header[i], header[i+1])
	}
	res, err := s.Client().Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	var body map[string]any
	if method != http.MethodHead {
		if err := json.NewDecoder(res.Body).Decode(&body); err != nil {
			t.Fatalf("%s %s: %v", method, path, err)
		}
	}
	return res.StatusCode, body
}

func get(t *testing.T, s *httptest.Server, path string, header ...string) (int, map[string]any) {
	t.Helper()
	return do(t, s, http.MethodGet, path, header...)
}

type sse struct{ event, id, data, comment string }

// stream opens an SSE route and returns its frames; the channel closes when
// the server ends the stream.
func stream(t *testing.T, s *httptest.Server, path, lastID string) <-chan sse {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	req, _ := http.NewRequestWithContext(ctx, http.MethodGet, s.URL+path, nil)
	if lastID != "" {
		req.Header.Set("Last-Event-ID", lastID)
	}
	res, err := s.Client().Do(req)
	if err != nil {
		t.Fatal(err)
	}
	if res.StatusCode != 200 || res.Header.Get("Content-Type") != "text/event-stream" {
		t.Fatalf("%s: %d %s", path, res.StatusCode, res.Header.Get("Content-Type"))
	}
	out := make(chan sse, 64)
	go func() {
		defer close(out)
		defer res.Body.Close()
		var cur sse
		sc := bufio.NewScanner(res.Body)
		for sc.Scan() {
			line := sc.Text()
			switch {
			case line == "":
				out <- cur
				cur = sse{}
			case strings.HasPrefix(line, ":"):
				cur.comment = strings.TrimSpace(line[1:])
			default:
				k, v, _ := strings.Cut(line, ": ")
				switch k {
				case "event":
					cur.event = v
				case "id":
					cur.id = v
				case "data":
					cur.data = v
				}
			}
		}
	}()
	return out
}

// next returns the next frame that is not a comment.
func next(t *testing.T, ch <-chan sse) sse {
	t.Helper()
	for {
		select {
		case f, ok := <-ch:
			if !ok {
				t.Fatal("stream closed")
			}
			if f.comment == "" {
				return f
			}
		case <-time.After(3 * time.Second):
			t.Fatal("no frame in 3 s")
		}
	}
}

func closed(t *testing.T, ch <-chan sse) {
	t.Helper()
	for {
		select {
		case _, ok := <-ch:
			if !ok {
				return
			}
		case <-time.After(3 * time.Second):
			t.Fatal("stream still open after 3 s")
		}
	}
}

var readRoutes = []string{"/api/health", "/api/fleet", "/api/federation", "/api/sessions-index", "/api/focus",
	"/api/asks", "/api/board", "/api/requests", "/api/decided", "/api/queue", "/api/bus",
	"/api/dialog/demo-review", "/api/screen/demo-build"}

func TestFixturesServeEveryReadRoute(t *testing.T) {
	f := New(Options{})
	s := serve(t, f)
	for _, p := range append([]string{"/api/screen/demo-installer%40greenhouse"}, readRoutes...) {
		if code, body := get(t, s, p); code != 200 || len(body) == 0 {
			t.Errorf("%s: %d %v", p, code, body)
		}
	}
	if d := next(t, stream(t, s, "/api/screen/demo-build/stream", "")); d.event != "frame" || d.id == "" {
		t.Errorf("stream: %+v", d)
	}
	if d := next(t, stream(t, s, "/events", "0")); !strings.Contains(d.data, "demo-build") {
		t.Errorf("events: %+v", d)
	}
	f.AssertOnlyGET(t)
}

// The demo is what --demo and the views' goldens draw: a change to its routes or
// counts is deliberate.
func TestDemoLoads(t *testing.T) {
	f := Demo()
	s := serve(t, f)
	list := func(path, key string) []any {
		t.Helper()
		code, body := get(t, s, path)
		l, ok := body[key].([]any)
		if code != 200 || !ok {
			t.Fatalf("%s: %d %v", path, code, body)
		}
		return l
	}
	field := func(row any, k string) string { v, _ := row.(map[string]any)[k].(string); return v }

	for _, p := range []string{"/api/health", "/api/focus", "/api/bus", "/api/dialog/brainstem",
		"/api/screen/brainstem"} {
		if code, body := get(t, s, p); code != 200 || len(body) == 0 {
			t.Errorf("%s: %d %v", p, code, body)
		}
	}
	for _, c := range []struct {
		path, key string
		n         int
	}{
		{"/api/fleet", "agents", 5}, {"/api/federation", "runners", 3}, {"/api/sessions-index", "sessions", 12},
		{"/api/sessions-index", "records", 12}, {"/api/asks", "asks", 3}, {"/api/requests", "requests", 3},
		{"/api/board", "board", 0}, {"/api/decided", "decided", 2}, {"/api/queue", "queue", 1},
		{"/api/queue", "refused", 0},
	} {
		if n := len(list(c.path, c.key)); n != c.n {
			t.Errorf("%s %s: %d, want %d", c.path, c.key, n, c.n)
		}
	}

	perHost := map[string]int{}
	for _, row := range list("/api/sessions-index", "sessions") {
		host, name := field(row, "runner"), field(row, "name")
		perHost[host]++
		if host != DemoHosts[0] {
			name += "%40" + host
		}
		if code, _ := get(t, s, "/api/screen/"+name); code != 200 {
			t.Errorf("no screen for %s: %d", name, code)
		}
	}
	want := map[string]int{"fabric": 5, "maple": 3, "laptop": 1, "greenhouse": 3}
	if !reflect.DeepEqual(perHost, want) {
		t.Errorf("sessions per host: %v", perHost)
	}
	for _, r := range list("/api/federation", "runners") {
		h := field(r, "runner")
		if n := len(r.(map[string]any)["sessions"].([]any)); n != want[h] {
			t.Errorf("runner %s: %d sessions", h, n)
		}
		if h == "greenhouse" && field(r, "os") != "windows" {
			t.Errorf("greenhouse os: %v", field(r, "os"))
		}
	}
	if _, fo := get(t, s, "/api/focus"); fo["source"] != "stem-focus" || fo["session"] != "brainstem" {
		t.Errorf("focus: %v", fo)
	}
	if _, scr := get(t, s, "/api/screen/brainstem"); !strings.Contains(field(scr, "text"), "\x1b[32m") {
		t.Error("mirror has no SGR colour")
	}
	if d := next(t, stream(t, s, "/api/screen/brainstem/stream", "")); d.event != "frame" {
		t.Errorf("stream: %+v", d)
	}
	ev := stream(t, s, "/events", "0")
	for _, name := range []string{"conductor", "brainstem", "bosun"} {
		if d := next(t, ev); !strings.Contains(d.data, `"session":"`+name+`"`) {
			t.Errorf("bus line for %s: %+v", name, d)
		}
	}
	f.AssertOnlyGET(t)
}

func TestEventsResumeFromOffset(t *testing.T) {
	f := Demo()
	s := serve(t, f)
	a := f.PushBus(`{"n":1}`)
	b := f.PushBus(Row{"n": 2})
	if b != a+int64(len(`{"n":2}`))+1 {
		t.Fatalf("offsets %d %d", a, b)
	}
	ch := stream(t, s, "/events", strconv.FormatInt(a, 10))
	if d := next(t, ch); d.event != "" || d.id != strconv.FormatInt(b, 10) || d.data != `{"n":2}` {
		t.Fatalf("resume: %+v", d)
	}
	c := f.PushBus(`{"n":3}`)
	if d := next(t, ch); d.id != strconv.FormatInt(c, 10) {
		t.Fatalf("live: %+v", d)
	}
	// With no Last-Event-ID the stream starts at the end.
	fresh := stream(t, s, "/events", "")
	for i := 0; f.EventSubscribers() < 2 && i < 300; i++ {
		time.Sleep(10 * time.Millisecond)
	}
	f.PushBus(`{"n":4}`)
	if d := next(t, fresh); d.data != `{"n":4}` {
		t.Fatalf("fresh: %+v", d)
	}
	f.CutStreams()
	closed(t, ch)
}

func TestEventsResync(t *testing.T) {
	f := New(Options{ReplayMax: 20})
	s := serve(t, f)
	var end int64
	for i := 0; i < 10; i++ {
		end = f.PushBus(`{"n":` + strconv.Itoa(i) + `}`) // 8 bytes a line
	}
	for _, asked := range []int64{0, end + 500} {
		ch := stream(t, s, "/events", strconv.FormatInt(asked, 10))
		d := next(t, ch)
		var got struct{ Asked, From int64 }
		if d.event != "resync" || json.Unmarshal([]byte(d.data), &got) != nil || got.Asked != asked || got.From != end-16 {
			t.Fatalf("resync for %d: %+v", asked, d)
		}
		if d := next(t, ch); d.data != `{"n":8}` {
			t.Fatalf("after resync: %+v", d)
		}
	}
}

// stuckWriter is a client that stops reading: the second write blocks.
type stuckWriter struct {
	mu      sync.Mutex
	writes  int
	stuck   chan struct{}
	release chan struct{}
}

func (w *stuckWriter) Header() http.Header { return http.Header{} }
func (w *stuckWriter) WriteHeader(int)     {}
func (w *stuckWriter) Write(p []byte) (int, error) {
	w.mu.Lock()
	w.writes++
	n := w.writes
	w.mu.Unlock()
	if n == 2 {
		close(w.stuck)
		<-w.release
	}
	return len(p), nil
}

func TestSlowSubscriberIsDropped(t *testing.T) {
	f := New(Options{MaxBehind: 100})
	w := &stuckWriter{stuck: make(chan struct{}), release: make(chan struct{})}
	req := httptest.NewRequest(http.MethodGet, "/events", nil)
	done := make(chan struct{})
	go func() { f.ServeHTTP(w, req); close(done) }()
	for i := 0; f.EventSubscribers() == 0; i++ {
		if i > 300 {
			t.Fatal("no subscriber")
		}
		time.Sleep(10 * time.Millisecond)
	}
	f.PushBus(`{"n":0}`)
	<-w.stuck
	for i := 0; i < 20; i++ {
		f.PushBus(`{"n":1}`)
	}
	if n := f.EventSubscribers(); n != 0 {
		t.Fatalf("subscribers after falling behind: %d", n)
	}
	close(w.release)
	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatal("handler did not return")
	}
	if w.writes != 2 {
		t.Errorf("writes after drop: %d", w.writes)
	}
}

const testToken = "eye1.test-laptop.AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"

func TestBearerAndScope(t *testing.T) {
	f := Demo()
	s := serve(t, f)
	f.RequireBearer(testToken, ScopeRead)
	refused := 0
	for _, h := range [][]string{nil, {"Authorization", "Bearer wrong"}, {"Authorization", testToken}} {
		for _, p := range []string{"/api/fleet", "/api/health", "/events"} {
			refused++
			if code, body := get(t, s, p, h...); code != 401 || body["error"] != "unauthorized" || len(body) != 1 {
				t.Errorf("%s %v: %d %v", p, h, code, body)
			}
		}
	}
	if got := f.Unauthorized(); len(got) != refused || got[0].Path != "/api/fleet" || got[0].At.IsZero() {
		t.Errorf("recorded 401s: %d of %d", len(got), refused)
	}
	auth := []string{"Authorization", "Bearer " + testToken}
	code, h := get(t, s, "/api/health", auth...)
	if code != 200 || h["door"] != true || h["conductor"] != true || h["device"] != "test-laptop" {
		t.Errorf("door health: %d %v", code, h)
	}
	for _, p := range []string{"/api/press", "/api/pane/demo-build", "/"} {
		if code, body := get(t, s, p, auth...); code != 404 || len(body) != 1 {
			t.Errorf("%s: %d %v", p, code, body)
		}
	}
	f.AssertOnlyGET(t)
	if code, _ := do(t, s, http.MethodPost, "/api/send", auth...); code != 404 {
		t.Errorf("POST /api/send with eye-read: %d", code)
	}
	f.RequireBearer(testToken, "other-scope")
	if code, _ := get(t, s, "/api/fleet", auth...); code != 404 {
		t.Errorf("no read scope: %d", code)
	}
}

func TestDoorWithNoRecordRefusesEverything(t *testing.T) {
	f := Demo()
	s := serve(t, f)
	if _, h := get(t, s, "/api/health"); h["door"] != "unix" || h["writes"] != false {
		t.Errorf("unix health: %v", h)
	}
	f.RequireBearer("")
	for _, h := range [][]string{nil, {"Authorization", "Bearer "}, {"Authorization", "Bearer " + testToken}} {
		if code, _ := get(t, s, "/api/health", h...); code != 401 {
			t.Errorf("%v: %d", h, code)
		}
	}
	if n := len(f.Unauthorized()); n != 3 {
		t.Errorf("recorded 401s: %d", n)
	}
}

func TestLegacy(t *testing.T) {
	f := Demo()
	f.Legacy()
	s := serve(t, f)
	code, h := get(t, s, "/api/health")
	if _, has := h["eye_contract"]; code != 200 || has || h["ok"] != true {
		t.Errorf("health: %d %v", code, h)
	}
	for _, x := range []string{"brainstem", "nobody"} {
		code, body := get(t, s, "/api/screen/"+x+"/stream")
		if code != 200 || body["session"] != x+"/stream" || body["error"] != "no such session" {
			t.Errorf("stream of %s: %d %v", x, code, body)
		}
	}
	f.SetScreen("brainstem/stream", "literal", 80, 1)
	if code, body := get(t, s, "/api/screen/brainstem/stream"); code != 200 || body["text"] != "literal" {
		t.Errorf("session named with /stream: %d %v", code, body)
	}
	if n := f.ScreenSubscribers("brainstem"); n != 0 {
		t.Errorf("subscribers: %d", n)
	}
}

type spy struct{ errors int }

func (s *spy) Helper()               {}
func (s *spy) Errorf(string, ...any) { s.errors++ }

func TestRecordsEveryRequestAndCatchesWrites(t *testing.T) {
	f := Demo()
	s := serve(t, f)
	get(t, s, "/api/screen/brainstem?lines=2")
	var ok spy
	f.AssertOnlyGET(&ok)
	if ok.errors != 0 {
		t.Fatal("GET reported")
	}
	for _, m := range []string{"POST", "PUT", "DELETE", "HEAD"} {
		do(t, s, m, "/api/press")
	}
	var bad spy
	f.AssertOnlyGET(&bad)
	reqs := f.Requests()
	if bad.errors != 4 || len(reqs) != 5 || reqs[0].Query != "lines=2" || reqs[1].Method != "POST" {
		t.Fatalf("errors %d requests %+v", bad.errors, reqs)
	}
}

func TestScreenStreamGoneAndBack(t *testing.T) {
	f := Demo()
	s := serve(t, f)
	ch := stream(t, s, "/api/screen/brainstem/stream", "")
	if d := next(t, ch); d.event != "frame" || !strings.Contains(d.data, "Thinking") {
		t.Fatalf("first: %+v", d)
	}
	if n := f.ScreenSubscribers("brainstem"); n != 1 {
		t.Fatalf("subscribers: %d", n)
	}
	f.SetScreen("brainstem", "changed", 80, 1)
	if d := next(t, ch); !strings.Contains(d.data, "changed") {
		t.Fatalf("changed: %+v", d)
	}
	f.Drop("brainstem")
	if d := next(t, ch); d.event != "gone" || !strings.Contains(d.data, "no-such-session") {
		t.Fatalf("gone: %+v", d)
	}
	if code, body := get(t, s, "/api/screen/brainstem"); code != 404 || body["code"] != "no-such-session" {
		t.Errorf("screen after drop: %d %v", code, body)
	}
	_, fleet := get(t, s, "/api/fleet")
	for _, a := range fleet["agents"].([]any) {
		if a.(map[string]any)["session"] == "brainstem" {
			t.Error("fleet row survived Drop")
		}
	}
	f.SetScreen("brainstem", "back", 80, 1)
	if d := next(t, ch); d.event != "frame" || !strings.Contains(d.data, "back") {
		t.Fatalf("back: %+v", d)
	}
}

func TestFailLatencyKeepaliveAndSetters(t *testing.T) {
	f := Demo()
	s := serve(t, f)
	f.Fail("/api/screen/", 403, "withheld")
	if code, body := get(t, s, "/api/screen/brainstem/stream"); code != 403 || body["code"] != "withheld" {
		t.Errorf("prefix fail: %d %v", code, body)
	}
	f.Fail("/api/screen/", 0, "")
	f.Fail("/api/fleet", 429, "rate-limited")
	if code, body := get(t, s, "/api/fleet"); code != 429 || body["retry_after"] != 1.0 {
		t.Errorf("429: %d %v", code, body)
	}
	f.Fail("/api/fleet", 0, "")
	f.SetFleet([]Row{{"session": "only"}})
	if _, body := get(t, s, "/api/fleet"); len(body["agents"].([]any)) != 1 {
		t.Errorf("SetFleet: %v", body)
	}
	if _, body := get(t, s, "/api/decided?limit=1"); len(body["decided"].([]any)) != 1 {
		t.Errorf("decided: %v", body)
	}
	f.Set("/api/health", Row{"conductor": false})
	if _, body := get(t, s, "/api/health"); body["conductor"] != false {
		t.Errorf("health override: %v", body)
	}
	f.Latency(50 * time.Millisecond)
	start := time.Now()
	get(t, s, "/api/bus")
	if time.Since(start) < 50*time.Millisecond {
		t.Error("no latency")
	}

	quick := serve(t, New(Options{Keepalive: 20 * time.Millisecond}))
	res, err := quick.Client().Get(quick.URL + "/events")
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	buf := make([]byte, len(": open\n\n: keepalive\n\n"))
	if _, err := io.ReadFull(res.Body, buf); err != nil || string(buf) != ": open\n\n: keepalive\n\n" {
		t.Errorf("keepalive: %q %v", buf, err)
	}
}
