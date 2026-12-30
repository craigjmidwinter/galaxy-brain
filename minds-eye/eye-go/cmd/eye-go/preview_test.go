//go:build preview

package main

import (
	"bytes"
	"context"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/detail"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// pinFake serves the live pin's shapes as RO-16 part 1 captured them from a scratch stemd
// (internal/stemd/testdata/legacy7431/SOURCE), and logs every request that reaches it.
type pinFake struct {
	t      *testing.T
	health string
	asks   string

	mu  sync.Mutex
	log []string
}

func (f *pinFake) fixture(name string) []byte {
	b, err := os.ReadFile(filepath.Join("..", "..", "internal", "stemd", "testdata", "legacy7431", name))
	if err != nil {
		f.t.Errorf("fixture %s: %v", name, err)
	}
	return b
}

func (f *pinFake) requests() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.log...)
}

func (f *pinFake) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	f.log = append(f.log, r.Method+" "+r.URL.RequestURI())
	f.mu.Unlock()
	if r.Method != http.MethodGet {
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	reply := func(status int, body []byte) {
		w.Header().Set("Content-Type", "application/json; charset=utf-8")
		w.WriteHeader(status)
		_, _ = w.Write(body)
	}
	p := r.URL.EscapedPath()
	switch p {
	case "/api/health":
		reply(200, f.fixture(f.health))
	case "/api/fleet":
		reply(200, f.fixture("fleet.json"))
	case "/api/federation":
		reply(200, f.fixture("federation.json"))
	case "/api/asks":
		reply(200, f.fixture(f.asks))
	case "/api/board":
		reply(200, f.fixture("board.json"))
	case "/events":
		w.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
		w.WriteHeader(200)
		_, _ = w.Write(f.fixture("events.sse"))
		_ = http.NewResponseController(w).Flush()
		<-r.Context().Done()
	default:
		if x, ok := strings.CutPrefix(p, "/api/screen/"); ok {
			// The live pin reads the whole rest as a session name (S7).
			if x == "alpha" || x == "beta" {
				reply(200, f.fixture("screen-alpha.json"))
			} else {
				reply(404, f.fixture("screen-nosuch.json"))
			}
			return
		}
		reply(404, f.fixture("sessions-index.json"))
	}
}

// usePinFake makes openPreview open a preview client whose dials reach f in-process.
func usePinFake(t *testing.T, f *pinFake) {
	t.Helper()
	old := openPreview
	openPreview = func(ctx context.Context) (*stemd.Client, stemd.Health, error) {
		c := stemd.New(stemd.NewLegacy7431Fake(f), stemd.Options{PollLocal: 50 * time.Millisecond, PollRemote: 50 * time.Millisecond})
		h, err := stemd.Legacy7431Check(ctx, c)
		if err != nil {
			c.Close()
			return nil, h, err
		}
		return c, h, nil
	}
	t.Cleanup(func() { openPreview = old })
}

// bothShapes runs a test over main's captured shapes and the live pin's (SC-00): the preview must
// not depend on health.lan_suppressed or on asks lacking overview_origin.
func bothShapes(t *testing.T, run func(t *testing.T, f *pinFake)) {
	for _, c := range []struct{ name, health, asks string }{
		{"main-shaped", "health.json", "asks.json"},
		{"pin-shaped", "health-pin.json", "asks-pin.json"},
	} {
		t.Run(c.name, func(t *testing.T) { run(t, &pinFake{t: t, health: c.health, asks: c.asks}) })
	}
}

var sgrRE = regexp.MustCompile("\x1b\\[[0-9;?]*[A-Za-z]")

// TestPreviewFirstFrame is the preview's start with no config.json: the first frame has the
// two-up with the pin's sessions, the banner, and the notes; the exit is clean.
func TestPreviewFirstFrame(t *testing.T) {
	bothShapes(t, func(t *testing.T, f *pinFake) {
		isolate(t)
		usePinFake(t, f)
		var out, errb bytes.Buffer
		if code := run([]string{"--exit-after-first-frame"}, &out, &errb); code != exitOK {
			t.Fatalf("exit %d, stderr %q", code, errb.String())
		}
		frame := sgrRE.ReplaceAllString(out.String(), "")
		for _, want := range []string{"stemd preview: not gated", "alpha", "beta", "2 sessions"} {
			if !strings.Contains(frame, want) {
				t.Errorf("no %q in the first frame:\n%s", want, frame)
			}
		}
		if _, err := os.Stat(filepath.Join(os.Getenv("HOME"), ".config", "eye", "config.json")); err == nil {
			t.Error("the preview wrote a config.json")
		}
		checkLog(t, f.requests(), "/api/health", "/api/fleet", "/api/asks")
	})
}

// No test dials the real 127.0.0.1:7431: one that wants the preview's client uses usePinFake.
func init() {
	openPreview = func(context.Context) (*stemd.Client, stemd.Health, error) {
		return nil, stemd.Health{}, errors.New("test: no live pin here")
	}
}

// TestPreviewWatch: `eye-go watch <session>` reads the live pin in the preview build: the mirror
// of alpha, the banner, `:q`; GET only.
func TestPreviewWatch(t *testing.T) {
	bothShapes(t, func(t *testing.T, f *pinFake) {
		isolate(t)
		usePinFake(t, f)
		src, header, done, ok := watchClient()
		if !ok {
			t.Fatal("watchClient: no client in the preview")
		}
		defer done()
		in, keys := io.Pipe()
		defer keys.Close()
		out, exit := &lockedBuffer{}, make(chan int, 1)
		go func() {
			exit <- watchUI(src, header, stemd.Target{Session: "alpha"}, out, io.Discard, tea.WithInput(in))
		}()
		waitFor(t, out, "preview: not gated")
		waitFor(t, out, "hello")
		io.WriteString(keys, ":q\r")
		select {
		case code := <-exit:
			if code != exitOK {
				t.Fatalf("exit %d", code)
			}
		case <-time.After(5 * time.Second):
			t.Fatal(":q did not quit")
		}
		checkLog(t, f.requests(), "/api/health", "/api/screen/alpha")
	})
}

// TestPreviewBanner: the status line carries what is missing and every note of the transport.
func TestPreviewBanner(t *testing.T) {
	c := stemd.NewLegacy7431Client(stemd.Options{})
	defer c.Close()
	b := previewBanner(c)
	for _, want := range append([]string{"preview: not gated", previewMissing, previewEvents},
		stemd.Legacy7431Notes(c.Transport())...) {
		if !strings.Contains(b, want) {
			t.Errorf("banner %q lacks %q", b, want)
		}
	}
	for _, want := range []string{"no focus following", "navigation not gated"} {
		if !strings.Contains(previewMissing, want) {
			t.Errorf("missing list lacks %q", want)
		}
	}
}

// TestPreviewRefusesARunner: a live pin whose health says it is a runner exits 3.
func TestPreviewRefusesARunner(t *testing.T) {
	isolate(t)
	usePinFake(t, &pinFake{t: t, health: "health-runner.json", asks: "asks.json"})
	var out, errb bytes.Buffer
	if code := run(nil, &out, &errb); code != exitNoStemd {
		t.Fatalf("exit %d, want %d; stderr %q", code, exitNoStemd, errb.String())
	}
}

// TestPreviewFleetVerb: `eye-go fleet` reads the live pin in the preview build, with no config.
func TestPreviewFleetVerb(t *testing.T) {
	bothShapes(t, func(t *testing.T, f *pinFake) {
		isolate(t)
		usePinFake(t, f)
		var out, errb bytes.Buffer
		if code := run([]string{"fleet"}, &out, &errb); code != exitOK {
			t.Fatalf("exit %d, stderr %q", code, errb.String())
		}
		if !strings.Contains(out.String(), "alpha") {
			t.Errorf("fleet: %s", out.String())
		}
		checkLog(t, f.requests(), "/api/fleet")
	})
}

// TestPreviewBosunsTestUI is Bosun's test (Q7) across the UI: the whole shell, wired as the
// preview runs it (newUI, the read loop, events.Follow over the live pin's bus, the two-up's and
// the detail view's mirrors), driven with navtest-style keys through every view: the two-up,
// fleet, asks, runners, queue, events, detail and help. The fake's request log holds only GET,
// and no path names a write or ends in /stream.
func TestPreviewBosunsTestUI(t *testing.T) {
	bothShapes(t, func(t *testing.T, f *pinFake) {
		isolate(t)
		usePinFake(t, f)
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		c, h, err := openPreview(ctx)
		if err != nil {
			t.Fatal(err)
		}
		defer c.Close()

		msgs := make(chan any, 4096)
		send := func(m any) {
			select {
			case msgs <- m:
			case <-ctx.Done():
			}
		}
		store := &memoryStore{s: state.Default()}
		store.s.TwoUp.Watching = state.Target{Session: "alpha"}
		store.s.TwoUp.Watch = []state.Target{{Session: "alpha"}, {Session: "beta"}}
		hist := &shell.MemoryHistory{}
		statusBanner = previewBanner(c)
		m, err := newUI(ctx, c, uiOptions{context: previewContext(h), store: store, history: hist, bus: liveBus{c}}, send)
		if err != nil {
			t.Fatal(err)
		}
		defer m.close()
		m.s.Resize(160, 48)
		m.start(liveBus{c})

		pump := func(d time.Duration) {
			end := time.After(d)
			for {
				select {
				case msg := <-msgs:
					m.Update(msg)
				case <-end:
					return
				}
			}
		}
		press := func(chords ...shell.Chord) {
			for _, ch := range chords {
				m.s.Key(ch)
				m.syncDetail()
				if m.s.Quit() {
					t.Fatalf("%q quit the eye", ch)
				}
				pump(5 * time.Millisecond)
			}
		}
		command := func(line string) {
			press(":")
			for _, r := range line {
				switch {
				case r == ' ':
					press("space")
				case r >= 'A' && r <= 'Z':
					press(shell.Chord("shift+" + string(r)))
				default:
					press(shell.Chord(string(r)))
				}
			}
			press("enter")
		}
		frame := func() string { return sgrRE.ReplaceAllString(m.s.Render(160, 48), "") }
		// Every printable key a view may bind (the write verbs among them: a, r, s, n, o, e, i,
		// p, t, u), then the movement keys; never q. A prompt opened by a key is left with esc.
		var keys []shell.Chord
		for _, r := range "abcdefghijklmnoprstuvwxyz0123456789[]<>=|.,-" {
			keys = append(keys, shell.Chord(string(r)))
		}
		keys = append(keys, "shift+G", "shift+S", "shift+N", "shift+C", "space", "tab", "enter", "up", "down",
			"left", "right", "pgup", "pgdown", "home", "end", "ctrl+d", "ctrl+u")
		drive := func(view string) {
			for _, k := range keys {
				press(k)
				if m.s.Mode() != shell.ModeNormal {
					press("esc")
				}
			}
			pump(100 * time.Millisecond)
			t.Logf("%s, after the keys (stack %d):\n%s", view, len(m.s.Stack()), frame())
		}
		pump(300 * time.Millisecond)
		m.Update(read(ctx, c))
		home0 := frame()
		wants := []string{"stemd preview: not gated", "alpha", "beta", previewStemd + ": " + previewMissing}
		if headerMark != "" {
			wants = append(wants, headerMark+" · ") // the readonly build's RO, beside the banner
		}
		for _, want := range wants {
			if !strings.Contains(home0, want) {
				t.Errorf("no %q in the two-up:\n%s", want, home0)
			}
		}

		drive("twoup")
		for _, view := range []string{"fleet", "asks", "runners", "queue", "events", "detail alpha", "detail beta"} {
			command(view)
			pump(200 * time.Millisecond)
			top := frame()
			switch view {
			case "events":
				if !strings.Contains(top, "capture line one") {
					t.Errorf(":events does not show the bus line:\n%s", top)
				}
			case "asks":
				if !strings.Contains(top, "20261223-0a1b2c") && !strings.Contains(top, "0a1b2c") {
					t.Logf(":asks frame:\n%s", top)
				}
			case "detail alpha":
				if _, ok := m.s.Top().(*detail.View); !ok || m.detail == nil || m.detail.Target().Session != "alpha" {
					t.Errorf(":detail alpha: no mirror runner for the detail view (top %T)", m.s.Top())
				}
			}
			drive(view)
			for i := 0; i < 8 && len(m.s.Stack()) > 1; i++ {
				press("esc")
			}
			for len(m.s.Stack()) > 1 {
				m.s.Pop()
				m.syncDetail()
			}
		}
		press("?")
		press("esc")
		m.Update(read(ctx, c))
		pump(300 * time.Millisecond)
		if m.detail != nil {
			t.Error("the detail view's mirror outlived the view")
		}
		cancel()

		checkLog(t, f.requests(), "/api/health", "/api/fleet", "/api/federation", "/api/asks", "/api/board",
			"/api/screen/alpha", "/events")
	})
}

// checkLog is Bosun's assertion on a request log: GET only, no path that names a write, no
// /stream path; and each of want was requested (so the log is not vacuous).
func checkLog(t *testing.T, log []string, want ...string) {
	t.Helper()
	seen := map[string]bool{}
	for _, r := range log {
		method, uri, _ := strings.Cut(r, " ")
		path, _, _ := strings.Cut(uri, "?")
		if method != http.MethodGet {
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
	for _, p := range want {
		if !seen[p] {
			t.Errorf("expected a GET %s in the log", p)
		}
	}
	t.Logf("request log: %d requests, GET only; paths %d distinct", len(log), len(seen))
}
