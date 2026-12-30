package asks

import (
	"context"
	"errors"
	"net/http"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/opener"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/navtest"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

var testNow = time.Unix(1798027200, 0).UTC() // 2026-12-23 12:00Z

// recorder keeps the Host of every request the fake is sent.
type recorder struct {
	f     *fakestemd.Fake
	mu    sync.Mutex
	hosts []string
}

func (r *recorder) ServeHTTP(w http.ResponseWriter, q *http.Request) {
	r.mu.Lock()
	r.hosts = append(r.hosts, q.Host)
	r.mu.Unlock()
	r.f.ServeHTTP(w, q)
}

// noNet fails any request made with the default transport: the eye has no other way to fetch an
// image than a client of its own, and this package may not import one (TestNoHTTP).
type noNet struct{ t *testing.T }

func (n noNet) RoundTrip(q *http.Request) (*http.Response, error) {
	n.t.Errorf("the eye requested %s", q.URL.Host)
	return nil, http.ErrHandlerTimeout
}

func newFake() *fakestemd.Fake {
	return fakestemd.New(fakestemd.Options{Fixtures: os.DirFS("testdata/stemd")})
}

func fetch(t testing.TB, h http.Handler) Data {
	t.Helper()
	c := stemd.New(stemd.NewFake(h), stemd.Options{})
	t.Cleanup(c.Close)
	return Fetch(context.Background(), c)
}

type rig struct {
	s    *shell.Shell
	ran  [][]string
	data Data
}

func registry(o Options) *shell.Registry {
	reg := shell.NewRegistry()
	reg.RegisterEnv("asks", []string{"a"}, Factory(o))
	reg.Register("watch", nil, func(arg string) (shell.View, error) { return &stub{arg}, nil })
	reg.Register("focus", nil, func(arg string) (shell.View, error) { return &stub{"focus " + arg}, nil })
	return reg
}

type stub struct{ arg string }

func (s *stub) Init()                {}
func (s *stub) Update(any)           {}
func (s *stub) View(int, int) string { return "watching " + s.arg }
func (s *stub) Keys() []shell.Key    { return nil }
func (s *stub) Title() string        { return "watch" }
func (s *stub) Crumb() string        { return "watch" }

func newRig(t *testing.T, d Data) *rig { return newRigAt(t, d, testNow) }

// newRigAt is newRig with the clock at now.
func newRigAt(t *testing.T, d Data, now time.Time) *rig {
	t.Helper()
	r := &rig{data: d}
	o := Options{Now: func() time.Time { return now }, Opener: opener.Opener{GOOS: "linux", Run: func(n string, a ...string) error {
		r.ran = append(r.ran, append([]string{n}, a...))
		return nil
	}}}
	s, err := shell.New(shell.Options{Registry: registry(o), Root: "asks", Now: o.Now})
	if err != nil {
		t.Fatal(err)
	}
	s.Resize(160, 48)
	s.Handle(shell.ContextMsg{Host: "fabric", Stemd: "fabric", Healthy: true, Asks: Count(d.Requests)})
	s.Handle(shell.StatusMsg{Conn: "stemd fabric ✓", Counts: strconv.Itoa(Count(d.Requests)) + " asks"})
	s.Handle(d)
	r.s = s
	return r
}

func (r *rig) frame() string {
	w, h := r.s.Size()
	return strings.Join(golden.Frame(r.s, w, h)[:h], "\n")
}

func (r *rig) view() *View { return r.s.Stack()[0].(*View) }

func (r *rig) sel(t *testing.T, key string) {
	t.Helper()
	if !r.view().Table().Select(key) {
		t.Fatalf("no row %q", key)
	}
}

// answerKeys are the chords of the write half listed on the selected item.
func (r *rig) answerKeys() (out []string) {
	for _, k := range r.s.Top().Keys() {
		if len(k.Chord) == 1 && strings.Contains("123456789ynxz", k.Chord) {
			out = append(out, k.Chord)
		}
	}
	return out
}

// TestGolden is spike screen 3 over fakestemd.Demo, whose asks and decided items are the spike's.
// The demo's times are relative to when it was made; they are moved to testNow.
func TestGolden(t *testing.T) {
	d := fetch(t, fakestemd.Demo())
	made, err := time.Parse(time.RFC3339, string(d.Requests.Generated))
	if err != nil {
		t.Fatal(err)
	}
	shift := testNow.Sub(made)
	for i := range d.Requests.Requests {
		q := &d.Requests.Requests[i]
		at, err := time.Parse(time.RFC3339, string(q.Opened))
		if err != nil {
			t.Fatal(err)
		}
		q.Opened = stemd.Name(at.Add(shift).UTC().Format(time.RFC3339))
	}
	for i := range d.Decided.Decided {
		x := &d.Decided.Decided[i]
		x.AskedAt += shift.Seconds()
		x.DecidedAt += shift.Seconds()
	}
	r := newRig(t, d)
	golden.Assert(t, "asks-160x48", golden.Frame(r.s, 160, 48))
}

func TestOrderAndMarks(t *testing.T) {
	r := newRig(t, fetch(t, newFake()))
	var keys, ids []string
	for _, row := range r.view().Table().Visible() {
		keys = append(keys, row.Key)
		ids = append(ids, row.Cells[0])
	}
	want := []string{"ask-choose", "dec-1", "pin:pin-todo", "pin:pin-alert", "ask-answer", "ask-approve", "ask-live", "ask-secret"}
	if !slices.Equal(keys, want) {
		t.Fatalf("oldest first: %q", keys)
	}
	if ids[2] != "board" || ids[3] != "board" {
		t.Fatalf("pins are not marked: %q", ids)
	}
	if n := Count(r.data.Requests); n != 5 {
		t.Fatalf("count %d", n)
	}
}

func TestKindsAndKeys(t *testing.T) {
	r := newRig(t, fetch(t, newFake()))
	for _, c := range []struct {
		key  string
		says []string
		keys []string
	}{
		{"ask-choose", []string{"1. half even", "2. half up", "image: img.example.invalid", "image: cdn.example.invalid"}, []string{"1", "2", "x"}},
		{"ask-answer", []string{"free text"}, []string{"x"}},
		{"ask-approve", []string{"approve / deny"}, []string{"y", "n"}},
		{"ask-live", []string{"target: demo-server", "action: restart the service", "grant / deny"}, []string{"y", "n"}},
		{"ask-secret", []string{"secret: DEMO_API_KEY", "the value is entered at its own sink, never here"}, nil},
		{"dec-1", []string{"board decision", "answered on the board's own surface until it"}, nil},
		{"pin:pin-todo", []string{"board todo", "pinned by demo-ops", "never answered"}, nil},
	} {
		r.sel(t, c.key)
		f := r.frame()
		for _, s := range c.says {
			if !strings.Contains(f, s) {
				t.Errorf("%s: no %q in\n%s", c.key, s, f)
			}
		}
		if got := r.answerKeys(); !slices.Equal(got, c.keys) {
			t.Errorf("%s: answer keys %q, want %q", c.key, got, c.keys)
		}
		// What has answer keys says that they do nothing here.
		if got := strings.Contains(f, "cannot be answered here (read-only build)"); got != (len(c.keys) > 0) {
			t.Errorf("%s: says it cannot be answered: %v", c.key, got)
		}
	}
}

// In every build the write keys say why they do nothing, and enter-secret has no input.
func TestWriteKeysDoNothing(t *testing.T) {
	for _, needs := range []string{WriteNeeds(true, stemd.KindDoor), WriteNeeds(false, stemd.KindUnix), WriteNeeds(false, stemd.KindDoor)} {
		d := fetch(t, newFake())
		d.Needs = needs
		r := newRig(t, d)
		for _, row := range r.view().Table().Visible() {
			r.sel(t, row.Key)
			for _, k := range r.s.Top().Keys() {
				if strings.Contains("123456789ynxzs", k.Chord) && (k.Needs != needs || k.Do != nil) {
					t.Errorf("%s on %s: needs %q", k.Chord, row.Key, k.Needs)
				}
				if k.Chord == "z" {
					t.Error("z is drawn: there is no snooze in v1")
				}
			}
		}
		r.sel(t, "ask-approve")
		r.s.Key("y")
		if !strings.Contains(r.s.Message(), needs) {
			t.Errorf("y says %q", r.s.Message())
		}
		r.sel(t, "ask-secret")
		for _, c := range []shell.Chord{"x", "y", "1", "a"} {
			r.s.Key(c)
			if r.s.Mode() != shell.ModeNormal || len(r.s.Stack()) != 1 {
				t.Errorf("%s opens something on enter-secret", c)
			}
		}
	}
}

func TestEndings(t *testing.T) {
	d := fetch(t, newFake())
	r := newRig(t, d)
	f := r.frame()
	for _, s := range []string{"answered by operator: yes", "withdrawn by demo-build"} {
		if !strings.Contains(f, s) {
			t.Errorf("no %q", s)
		}
	}
	for _, s := range []string{"delete it", "rename it", "Yesterday"} {
		if strings.Contains(f, s) {
			t.Errorf("%q is drawn", s)
		}
	}
	for i := range d.Decided.Decided { // before M-02
		d.Decided.Decided[i].Outcome, d.Decided.Decided[i].By = stemd.Opt[stemd.Name]{}, stemd.Opt[stemd.Name]{}
	}
	f = newRig(t, d).frame()
	var ends int
	for _, l := range strings.Split(f, "\n") {
		if strings.HasPrefix(l, "old-") {
			ends++
			if fields := strings.Fields(strings.Split(l, "│")[0]); fields[len(fields)-1] != "closed" {
				t.Errorf("without an outcome an item is not just closed: %q", l)
			}
		}
	}
	if ends != 3 {
		t.Errorf("%d closed items:\n%s", ends, f)
	}
}

func TestUnavailable(t *testing.T) {
	f := newFake()
	f.Fail("/api/requests", 503, "store-unreadable")
	r := newRig(t, fetch(t, f))
	if s := r.frame(); !strings.Contains(s, "asks unavailable: store-unreadable") {
		t.Fatalf("not said:\n%s", s)
	}
	f.Fail("/api/board", 503, "store-unreadable")
	s := newRig(t, fetch(t, f)).frame()
	if !strings.Contains(s, "board unavailable: store-unreadable") || strings.Contains(s, "no rows") {
		t.Fatalf("an unread list is drawn as empty:\n%s", s)
	}
}

func TestLongAndHostileText(t *testing.T) {
	d := fetch(t, newFake())
	long := strings.Repeat("word ", 399) + "LAST"
	d.Requests.Requests = []stemd.Request{
		{ID: "long", Kind: "answer", Text: stemd.Text(long), Opened: "2026-12-23T11:00:00Z"},
		{ID: "osc", Kind: "answer", Text: "a\x1b]52;c;aGVsbG8=\x07b\x1b[2J", By: "x\x1b]0;t\x07", Opened: "2026-12-23T11:30:00Z"},
	}
	r := newRig(t, d)
	r.sel(t, "long")
	if f := r.frame(); strings.Contains(f, "LAST") && !strings.Contains(f, "word word") {
		t.Fatalf("not wrapped:\n%s", f)
	}
	r.s.Key("d")
	r.s.Resize(80, 24)
	for range 60 {
		r.s.Render(80, 24)
		r.s.Key("down")
	}
	if f := r.frame(); !strings.Contains(f, "LAST") {
		t.Fatalf("the end of a long ask cannot be read:\n%s", f)
	}
	r.s.Key("esc")
	r.s.Resize(160, 48)
	r.sel(t, "osc")
	raw := r.s.Render(160, 48)
	r.s.Key("enter")
	raw += r.s.Render(160, 48)
	if strings.Contains(raw, "\x1b]") || strings.Contains(raw, "\x1b[2J") || strings.Contains(raw, "\x07") {
		t.Fatalf("an escape reaches the screen: %q", raw)
	}
}

func TestRowVerbs(t *testing.T) {
	r := newRig(t, fetch(t, newFake()))
	r.sel(t, "ask-choose")
	for _, c := range []shell.Chord{"enter", "d"} {
		r.s.Key(c)
		if f := r.frame(); len(r.s.Stack()) != 2 || !strings.Contains(f, "asks > ask-choose") || !strings.Contains(f, "Which rounding rule?") {
			t.Fatalf("%s:\n%s", c, f)
		}
		r.s.Key("esc")
	}
	r.s.Key("s")
	if !strings.Contains(r.s.Message(), NeedsReadOnly) {
		t.Errorf("s says %q", r.s.Message())
	}
	r.s.Key("w")
	if f := r.frame(); !strings.Contains(f, "watching demo-build@fabric") {
		t.Fatalf("w:\n%s", f)
	}
	r.s.Key("esc")
	r.sel(t, "pin:pin-todo")
	r.s.Key("w")
	if len(r.s.Stack()) != 1 || !strings.Contains(r.s.Message(), "no asking session") {
		t.Errorf("w on a pin: %q", r.s.Message())
	}
}

func TestOpenImageAndRequestLog(t *testing.T) {
	old := http.DefaultTransport
	http.DefaultTransport = noNet{t}
	defer func() { http.DefaultTransport = old }()

	rec := &recorder{f: newFake()}
	r := newRig(t, fetch(t, rec))
	r.sel(t, "ask-choose")
	r.s.Key("o")
	if f := r.frame(); !strings.Contains(f, "open img.example.invalid/card.png in the browser? ↵ open · esc") {
		t.Fatalf("no confirmation:\n%s", f)
	}
	r.s.Key("esc")
	if len(r.ran) != 0 || len(r.s.Stack()) != 1 {
		t.Fatalf("esc opened %q", r.ran)
	}
	r.s.Key("o")
	r.s.Key("tab")
	if f := r.frame(); !strings.Contains(f, "cdn.example.invalid/even.png") {
		t.Fatalf("tab does not reach the option's image:\n%s", f)
	}
	r.s.Key("enter")
	want := [][]string{{"xdg-open", "https://cdn.example.invalid/even.png"}}
	if len(r.ran) != 1 || !slices.Equal(r.ran[0], want[0]) || len(r.s.Stack()) != 1 {
		t.Fatalf("ran %q", r.ran)
	}

	d := r.data
	d.Requests.Requests = []stemd.Request{{ID: "ask-choose", Kind: "choose", Image: stemd.Some(stemd.Text("file:///etc/passwd"))}}
	r.s.Handle(d)
	r.s.Key("o")
	if len(r.s.Stack()) != 1 || r.s.Message() != "not opening: not a web link" || len(r.ran) != 1 {
		t.Errorf("a file link: %q", r.s.Message())
	}

	if len(rec.f.Requests()) < 4 {
		t.Fatal("the fake saw too little")
	}
	rec.f.AssertOnlyGET(t)
	for _, q := range rec.f.Requests() {
		if !strings.HasPrefix(q.Path, "/api/") || strings.Contains(q.Path+q.Query, "example") {
			t.Errorf("requested %s?%s", q.Path, q.Query)
		}
	}
	for _, h := range rec.hosts {
		if h != "stemd" {
			t.Errorf("request to host %q", h)
		}
	}
}

func TestNoHTTP(t *testing.T) {
	files, err := os.ReadDir(".")
	if err != nil {
		t.Fatal(err)
	}
	for _, f := range files {
		if !strings.HasSuffix(f.Name(), ".go") || strings.HasSuffix(f.Name(), "_test.go") {
			continue
		}
		src, err := os.ReadFile(f.Name())
		if err != nil {
			t.Fatal(err)
		}
		for _, banned := range []string{`"net/http"`, `"net"`, `"os/exec"`} {
			if strings.Contains(string(src), banned) {
				t.Errorf("%s imports %s", f.Name(), banned)
			}
		}
	}
}

// What EC-04b added to stemd.Request reaches the screen from the wire: no side channel.
func TestClientFields(t *testing.T) {
	f := newFake()
	f.Set("/api/requests", fakestemd.Row{"generated": "2026-12-23T12:00:00Z", "requests": []fakestemd.Row{
		{"id": "s1", "kind": "live-control", "by": "demo-ops", "session": "demo-asker", "host": "demo-runner",
			"text": "May I?", "opened": "2026-12-23T11:00:00Z", "snoozed_until": 1798030000,
			"image": "https://img.example.invalid/a.png", "spec": fakestemd.Row{"target": "demo-server", "action": "restart"}},
		{"id": "s2", "kind": "enter-secret", "by": "demo-ops", "text": "A key.", "opened": "2026-12-23T11:30:00Z",
			"spec": fakestemd.Row{"name": "DEMO_KEY", "sink": "the vault"}},
	}})
	r := newRig(t, fetch(t, f))
	r.sel(t, "s1")
	for _, s := range []string{"⏸", "from demo-asker", "on demo-runner", "image: img.example.invalid", "target: demo-server"} {
		if frame := r.frame(); !strings.Contains(frame, s) {
			t.Errorf("no %q in\n%s", s, frame)
		}
	}
	r.s.Key("o")
	if frame := r.frame(); !strings.Contains(frame, "open img.example.invalid/a.png in the browser?") {
		t.Errorf("o:\n%s", frame)
	}
	r.s.Key("esc")
	r.sel(t, "s2")
	if frame := r.frame(); !strings.Contains(frame, "secret: DEMO_KEY") {
		t.Errorf("enter-secret:\n%s", frame)
	}
}

// A 503 names the store stemd could not read.
func TestUnavailableKind(t *testing.T) {
	f := newFake()
	r := newRig(t, fetch(t, http.HandlerFunc(func(w http.ResponseWriter, q *http.Request) {
		if q.URL.Path != "/api/requests" {
			f.ServeHTTP(w, q) // the client reads health first
			return
		}
		w.WriteHeader(http.StatusServiceUnavailable)
		_, _ = w.Write([]byte(`{"error":"x","code":"store-unreadable","kind":"asks"}`))
	})))
	if frame := r.frame(); !strings.Contains(frame, "asks unavailable: asks") {
		t.Fatalf("not said:\n%s", frame)
	}
}

// pinStemd answers as the preview does over the live pin: no /api/requests or /api/decided, and
// the adapter's fixtures for /api/asks and /api/board, which it passes through byte for byte.
// Health is the fake's: the preview's own health check is internal/stemd's and tested there.
func pinStemd(t *testing.T, asksFile string) http.Handler {
	f := newFake()
	return http.HandlerFunc(func(w http.ResponseWriter, q *http.Request) {
		if q.URL.Path == "/api/health" {
			f.ServeHTTP(w, q)
			return
		}
		name := map[string]string{"/api/asks": asksFile, "/api/board": "board.json"}[q.URL.Path]
		if name == "" {
			w.WriteHeader(http.StatusNotFound)
			_, _ = w.Write([]byte(`{"error":"not read by the preview","code":"not-on-live-pin"}`))
			return
		}
		b, err := os.ReadFile("../../stemd/testdata/legacy7431/" + name)
		if err != nil {
			t.Error(err)
		}
		_, _ = w.Write(b)
	})
}

// SC-00: main's /api/asks and the pin's (with overview_origin) draw the same rows.
func TestBothPinShapes(t *testing.T) {
	var frames []string
	for _, name := range []string{"asks.json", "asks-pin.json"} {
		d := fetch(t, pinStemd(t, name))
		if d.Count() != 2 {
			t.Fatalf("%s: count %d", name, d.Count())
		}
		r := newRig(t, d)
		var rows []string
		for _, row := range r.view().Table().Visible() {
			rows = append(rows, strings.Join(row.Cells, "|"))
		}
		if len(rows) != 2 {
			t.Fatalf("%s: rows %q", name, rows)
		}
		if got := r.answerKeys(); got != nil {
			t.Errorf("%s: answer keys without a kind: %q", name, got)
		}
		frames = append(frames, r.frame())
		t.Logf("%s rows: %q", name, rows)
	}
	if frames[0] != frames[1] {
		t.Errorf("the shapes draw differently:\n%s\n%s", frames[0], frames[1])
	}
}

// A9: PRODUCT decision 11 on :asks.
func TestA9Asks(t *testing.T) {
	ask := func(id, session, project, host string, minute int) stemd.Request {
		return stemd.Request{ID: stemd.Name(id), Kind: "choose", By: stemd.Name(session), Project: stemd.Name(project), Text: stemd.Text("question " + id),
			Options: []stemd.Text{"yes", "no"}, Opened: stemd.Name(testNow.Add(time.Duration(minute-300) * time.Minute).Format(time.RFC3339)),
			Host: stemd.Some(stemd.Name(host))}
	}
	data := func(ids []string, minutes []int) Data {
		d := Data{Board: stemd.Board{Available: true}, Decided: stemd.Decided{Available: true}}
		for i, id := range ids {
			d.Requests.Requests = append(d.Requests.Requests, ask(id, "sess-"+id, "proj-"+id, "host-"+id, minutes[i]))
		}
		return d
	}
	ids := []string{"a1", "a2", "a3", "a4", "a5"}
	navtest.Run(t, navtest.Subject{
		Name:     "asks",
		Registry: registry(Options{Now: func() time.Time { return testNow }}),
		Setup:    []any{data(ids, []int{10, 20, 30, 40, 50})},
		Churn: [][]any{
			{data(append([]string{"n1", "n2"}, ids...), []int{1, 2, 10, 20, 30, 40, 50})},
			{data(ids[1:], []int{20, 30, 40, 50})},
			{data(ids, []int{50, 40, 30, 20, 10})},
		},
	})
}

// A stemd's own 404 on /api/requests never switches the view to /api/asks: only the preview transport's local
// refusal (code not-on-live-pin) does (LEAD-AMENDMENTS, EC-04: a route is never chosen by a 404).
func TestPlain404DoesNotFallBack(t *testing.T) {
	f := newFake()
	asked := false
	d := fetch(t, http.HandlerFunc(func(w http.ResponseWriter, q *http.Request) {
		switch q.URL.Path {
		case "/api/health":
			f.ServeHTTP(w, q)
		case "/api/asks":
			asked = true
			_, _ = w.Write([]byte(`{"asks":[]}`))
		default:
			w.WriteHeader(http.StatusNotFound)
			_, _ = w.Write([]byte(`{"error":"no such route"}`))
		}
	}))
	if asked || d.Asks != nil || d.RequestsErr == nil {
		t.Fatalf("fell back on a plain 404: asked=%v asks=%v err=%v", asked, d.Asks, d.RequestsErr)
	}
}

// A view opened between two rounds shows the last one at once, not "waiting for stemd".
func TestANewViewStartsFilled(t *testing.T) {
	d := fetch(t, newFake())
	Seed(d)
	t.Cleanup(func() { latest = nil })
	s, err := shell.New(shell.Options{Registry: registry(Options{Now: func() time.Time { return testNow }}), Root: "asks"})
	if err != nil {
		t.Fatal(err)
	}
	open := New(Options{Now: func() time.Time { return testNow }})
	open.Update(d)
	if n, want := s.Top().(*View).Table().Len(), open.Table().Len(); n != want || n == 0 {
		t.Fatalf("%d rows before any message, want %d", n, want)
	}
}

// From an ask in full, enter opens the session that asked, and the screen says so on a small terminal.
func TestDetailLeadsToTheAsker(t *testing.T) {
	r := newRig(t, fetch(t, newFake()))
	r.s.Resize(58, 20)
	r.sel(t, "ask-choose")
	r.s.Key("enter")
	if f := r.frame(); !strings.Contains(f, "enter focus · w watch · up scroll up · esc back") {
		t.Fatalf("no way to the asker:\n%s", f)
	}
	r.s.Key("enter")
	if f := r.frame(); !strings.Contains(f, "watching focus demo-build@fabric") {
		t.Fatalf("enter:\n%s", f)
	}
	r.s.Key("esc")
	r.s.Key("esc")
	r.sel(t, "pin:pin-todo")
	r.s.Key("enter")
	if f := r.frame(); strings.Contains(f, "enter focus") {
		t.Fatalf("a pin has no asker:\n%s", f)
	}
}

// A failed read is not a closed ask.
func TestDetailWhileAsksAreUnread(t *testing.T) {
	d := fetch(t, newFake())
	r := newRig(t, d)
	r.sel(t, "ask-choose")
	r.s.Key("enter")
	d.RequestsErr = errors.New("timed out")
	r.s.Handle(d)
	if f := r.frame(); !strings.Contains(f, "asks unavailable") || strings.Contains(f, "no longer open") {
		t.Fatalf("unread:\n%s", f)
	}
	r.s.Key("enter")
	if r.s.Message() != "ask-choose is not listed now" {
		t.Errorf("enter: %q", r.s.Message())
	}
}

func TestCountOnTheCrumbLine(t *testing.T) {
	f := newFake()
	if s := newRig(t, fetch(t, f)).frame(); !strings.Contains(s, "asks  8 open items ─") {
		t.Errorf("no count:\n%s", s)
	}
	f.Fail("/api/board", 503, "store-unreadable")
	if s := newRig(t, fetch(t, f)).frame(); strings.Contains(s, " open asks ─") || strings.Contains(s, " open items ─") {
		t.Errorf("a count of a list read in part:\n%s", s)
	}
}

func TestHelpSaysWhoseSession(t *testing.T) {
	r := newRig(t, Data{})
	r.s.Key("?")
	if got := r.s.Top().View(100, 60); !strings.Contains(got, "  w          show its session in the right panel") {
		t.Error(got)
	}
}

// heading is the list's heading at width w, one space between the columns.
func heading(v *View, w int) string {
	head, _, _ := strings.Cut(v.tab.Render(w, 9, table.Plain{}), "\n")
	return strings.Join(strings.Fields(head), " ")
}

func TestColumnsFitTheWidth(t *testing.T) {
	v := New(Options{})
	v.Update(fetch(t, fakestemd.Demo()))
	for _, c := range []struct {
		w         int
		head, row string
	}{
		{58, "SESSION SUMMARY AGE", "Ship the new lobby to the public bu…"},
		{80, "KIND SESSION SUMMARY AGE", "Ship the new lobby to the public build to…"},
		{100, "KIND SESSION HOST SUMMARY AGE", "greenhouse   Ship the new lobby to the public build tonight?"},
		{120, "ID KIND SESSION HOST SUMMARY AGE", "20261222-4b1e07 choose"},
		{140, "ID KIND SESSION PROJECT HOST SUMMARY AGE", "build tonight?"},
	} {
		row := strings.Split(v.tab.Render(c.w, 9, table.Plain{}), "\n")[1]
		if got := heading(v, c.w); got != c.head || !strings.Contains(row, c.row) {
			t.Errorf("%d: %q\n%s", c.w, got, row)
		}
	}
	v.tab.SetFilter(table.ParseFilter("greenhouse"))
	if v.tab.Len() != 2 || heading(v, 58) != "SESSION SUMMARY AGE" {
		t.Errorf("filter on the host at 58: %d rows, %q", v.tab.Len(), heading(v, 58))
	}
}

func TestASortedColumnIsShown(t *testing.T) {
	v := New(Options{})
	v.Update(fetch(t, fakestemd.Demo()))
	for letter, want := range map[rune]string{
		'I': "ID↑ SESSION SUMMARY AGE",
		'K': "KIND↑ SESSION SUMMARY AGE",
		'P': "SESSION PROJECT↑ SUMMARY AGE",
		'H': "SESSION HOST↑ SUMMARY AGE",
		'Z': "SESSION SUMMARY AGE SNOOZED↑",
	} {
		v.tab.Sort(letter)
		if got := heading(v, 58); got != want {
			t.Errorf("%c: %q, want %q", letter, got, want)
		}
	}
}

// /api/asks serves no kind and no host: no column of dashes. A value brings the column back for good.
func TestAColumnWithNoValueIsLeftOut(t *testing.T) {
	v := New(Options{})
	bare := fetch(t, pinStemd(t, "asks.json"))
	v.Update(bare)
	if got := heading(v, 100); got != "SESSION SUMMARY AGE" {
		t.Errorf("bare asks: %q", got)
	}
	d := fetch(t, fakestemd.Demo())
	d.Requests.Requests[0].SnoozedUntil = stemd.Some(int64(1))
	v.Update(d)
	v.Update(bare)
	if got := heading(v, 100); got != "KIND SESSION HOST SUMMARY AGE SNOOZED" {
		t.Errorf("after a value: %q", got)
	}
	if got := heading(v, 58); got != "SESSION SUMMARY AGE" {
		t.Errorf("at 58: %q", got)
	}
}

func TestHelpSaysHowToSeeAColumn(t *testing.T) {
	r := newRig(t, Data{})
	r.s.Key("?")
	if got := r.s.Top().View(58, 20); !strings.Contains(got, "Columns with no room or no value: sort by one to show it") {
		t.Error(got)
	}
}

// A snooze that /api/asks serves is marked, as one of /api/requests is.
func TestABareAskIsMarkedSnoozed(t *testing.T) {
	v := New(Options{})
	v.Update(Data{Asks: &stemd.Asks{Available: true, Asks: []stemd.Ask{
		{ID: "a1", By: "bosun", Text: "Now?", SnoozedUntil: stemd.Some(int64(1798030000))},
		{ID: "a2", By: "bosun", Text: "Later?"},
	}}})
	for _, r := range v.tab.Visible() {
		want := ""
		if r.Key == "a1" {
			want = "⏸"
		}
		if got := r.Cells[colSnoozed]; got != want {
			t.Errorf("%s: %q, want %q", r.Key, got, want)
		}
	}
	if v.tab.Len() != 2 || heading(v, 80) != "SESSION SUMMARY AGE SNOOZED" {
		t.Errorf("%d rows, %q", v.tab.Len(), heading(v, 80))
	}
}

type homeStub struct{ stub }

func (*homeStub) PanelNames() (work, watch string) { return "top", "bottom" }

// Going to the asker is said with the panel's name, on the ask's page and after the key.
func TestTheMessageNamesThePanel(t *testing.T) {
	reg := registry(Options{Now: func() time.Time { return testNow }})
	reg.Register("home", nil, func(string) (shell.View, error) { return &homeStub{}, nil })
	s, err := shell.New(shell.Options{Registry: reg, Root: "home", Now: func() time.Time { return testNow }})
	if err != nil {
		t.Fatal(err)
	}
	s.Jump("asks")
	s.Handle(fetch(t, newFake()))
	if !s.Top().(*View).Table().Select("ask-choose") {
		t.Fatal("no row")
	}
	s.Key("w")
	if got := s.Message(); got != "demo-build is in the bottom panel" {
		t.Errorf("w: %q", got)
	}
	s.Key("esc")
	s.Key("enter")
	if got := golden.Frame(s, 80, 24)[22]; got != "TOP panel: enter · BOTTOM panel: w" {
		t.Errorf("the page: %q", got)
	}
	s.Key("enter")
	if got := s.Message(); got != "demo-build is in the top panel" {
		t.Errorf("enter: %q", got)
	}
}

// An ask out of sight is somebody waiting: the heading counts it at every width.
func TestAsksOutOfSightAreCounted(t *testing.T) {
	v := New(Options{})
	v.Update(fetch(t, fakestemd.Demo()))
	want := func(w int, text string) {
		t.Helper()
		head, _, _ := strings.Cut(v.tab.Render(w, 2, table.Plain{}), "\n")
		if !strings.Contains(head, text) || table.Width(head) != w {
			t.Errorf("%d: no %q in %q", w, text, head)
		}
	}
	widths := []int{58, 80, 100, 101} // 101: the list's part of 160
	for _, w := range widths {
		want(w, "SUMMARY  ↓ 2 more ")
	}
	v.tab.Move(1)
	for _, w := range widths {
		want(w, "SUMMARY  ↑ 1 more · ↓ 1 more ")
	}
	v.tab.Sort('P') // daisy's comes first, so the selected one is last
	want(58, "PROJECT↑")
	want(58, "SUMMARY  ↑ 2 more ")
}
