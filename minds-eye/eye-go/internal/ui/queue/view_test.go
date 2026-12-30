package queue

import (
	"context"
	"encoding/json"
	"os"
	"regexp"
	"slices"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/navtest"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

var sgr = regexp.MustCompile("\x1b\\[[0-9;]*m")

func fixture(t testing.TB) Data {
	t.Helper()
	b, err := os.ReadFile("testdata/queue.json")
	if err != nil {
		t.Fatal(err)
	}
	var q stemd.Queue
	if err := json.Unmarshal(b, &q); err != nil {
		t.Fatal(err)
	}
	return Data{Queue: &q, Self: "fabric"}
}

type home struct{}

func (home) Init()                {}
func (home) Update(any)           {}
func (home) View(int, int) string { return "" }
func (home) Keys() []shell.Key    { return nil }
func (home) Title() string        { return "twoup" }
func (home) Crumb() string        { return "twoup" }

// launch is a shell with `:queue` on top, loaded with d.
func launch(t testing.TB, d Data) (*shell.Shell, *View) {
	t.Helper()
	latest = nil
	reg := shell.NewRegistry()
	reg.Register("twoup", nil, func(string) (shell.View, error) { return home{}, nil })
	Register(reg)
	s, err := shell.New(shell.Options{Registry: reg})
	if err != nil {
		t.Fatal(err)
	}
	s.Resize(160, 48)
	s.Jump("queue")
	s.Handle(d)
	return s, s.Top().(*View)
}

func screen(s *shell.Shell) string { w, h := s.Size(); return sgr.ReplaceAllString(s.Render(w, h), "") }

func TestRows(t *testing.T) {
	_, v := launch(t, fixture(t))
	want := [][]string{
		{"queued", "demo-docs:0", "fabric", "42s", "stem-send", "pane is busy"},
		{"stuck", "demo-build:0", "fabric", "16m", "ask-wake", "a dialog is open"},
		{"queued", "demo-review:1", "fabric", "5s", "operator", "-"},
		{"refused", "demo-tests", "fabric", "-", "stem-send", "no pane for this session"},
		{"refused", "demo-bench", "fabric", "-", "bridge", "envelope refused: unknown verb"},
	}
	rows := v.tab.Visible()
	if len(rows) != len(want) {
		t.Fatalf("%d rows", len(rows))
	}
	for i, r := range rows {
		if !slices.Equal(r.Cells, want[i]) {
			t.Errorf("row %d: %q, want %q", i, r.Cells, want[i])
		}
	}
}

type spy struct{ calls []string }

func (s *spy) note(verb string, t stemd.Target) {
	s.calls = append(s.calls, verb+" "+string(t.Host)+"|"+string(t.Session))
}
func (s *spy) Focus(_ shell.Ctx, t stemd.Target, _ string) { s.note("focus", t) }
func (s *spy) Watch(_ shell.Ctx, t stemd.Target, _ string) { s.note("watch", t) }

func TestRowVerbs(t *testing.T) {
	a := &spy{}
	DefaultActions = a
	defer func() { DefaultActions = nil }()
	s, v := launch(t, fixture(t))
	s.Key("enter")
	v.tab.Select("demo-msg-0")
	s.Key("w")
	if want := []string{"focus |demo-docs", "watch |demo-tests"}; !slices.Equal(a.calls, want) {
		t.Errorf("%q, want %q", a.calls, want)
	}
	s.Key("d")
	f := screen(s)
	for _, want := range []string{"queued demo-msg-0", "no pane for this session", "stem-send", "not shown"} {
		if !strings.Contains(f, want) {
			t.Errorf("d shows no %q:\n%s", want, f)
		}
	}
}

func TestUnsetHooksSayWhy(t *testing.T) {
	s, _ := launch(t, fixture(t))
	for _, chord := range []string{"enter", "w"} {
		s.Key(chord)
		if !strings.Contains(s.Message(), "not in this build yet") || !strings.Contains(s.Message(), "demo-msg-1") {
			t.Errorf("%s: %q", chord, s.Message())
		}
	}
}

func TestTextIsNeverShown(t *testing.T) {
	s, v := launch(t, fixture(t))
	Seed(fixture(t))
	// stemd.QueueItem has no text field (EC-04c, tested in internal/stemd); here only the drawn frames are checked.
	for _, r := range v.tab.Visible() {
		v.tab.Select(r.Key)
		if f := screen(s); strings.Contains(f, "SECRET") {
			t.Fatal(f)
		}
		s.Key("d")
		if f := screen(s); strings.Contains(f, "SECRET") {
			t.Fatal(f)
		}
		s.Key("esc")
	}
}

func TestHostile(t *testing.T) {
	d := fixture(t)
	d.Queue.Queue[0].Target = "bad\x1b[2J‮x"
	d.Queue.Queue[0].Why = "why\x1b]0;t\x07"
	s, _ := launch(t, d)
	check := func() {
		w, h := s.Size()
		if raw := s.Render(w, h); strings.Contains(raw, "‮") || strings.Contains(raw, "\x1b[2J") || strings.Contains(raw, "\x1b]") {
			t.Errorf("not sanitised: %q", raw)
		}
	}
	check()
	s.Key("d")
	check()
}

func TestLoadEmptyAndSorts(t *testing.T) {
	c := stemd.New(stemd.NewFake(fakestemd.Demo()), stemd.Options{})
	t.Cleanup(c.Close)
	d, err := Load(context.Background(), c)
	if err != nil || d.Queue == nil || len(d.Queue.Queue) != 1 || d.Self == "" {
		t.Fatalf("%+v, %v", d, err)
	}
	if v := New(Options{}); !strings.Contains(v.View(80, 10), "waiting for stemd") {
		t.Errorf("unloaded: %q", v.View(80, 10))
	}
	s, v := launch(t, fixture(t))
	s.Key("shift+A")
	var ages []string
	for _, r := range v.tab.Visible() {
		ages = append(ages, r.Cells[3])
	}
	if want := []string{"5s", "42s", "16m", "-", "-"}; !slices.Equal(ages, want) {
		t.Errorf("shift+A: %q", ages)
	}
	s.Jump("queue x")
	if !strings.Contains(s.Message(), "takes no argument") {
		t.Errorf("%q", s.Message())
	}
}

func TestGolden(t *testing.T) {
	d := fixture(t)
	for _, size := range []golden.Size{golden.Sizes[0], golden.Sizes[2]} {
		s, _ := launch(t, d)
		golden.Assert(t, "queue_"+size.String(), golden.Frame(s, size.W, size.H))
	}
}

func TestA9Queue(t *testing.T) {
	d := fixture(t)
	latest = nil
	with := func(mutate func([]stemd.QueueItem) []stemd.QueueItem) Data {
		q := *d.Queue
		q.Queue = mutate(slices.Clone(q.Queue))
		return Data{Queue: &q, Self: d.Self}
	}
	navtest.Run(t, navtest.Subject{
		Name: "queue", Setup: []any{d},
		Churn: [][]any{
			{with(func(m []stemd.QueueItem) []stemd.QueueItem {
				return append([]stemd.QueueItem{{ID: "aaa-new", Session: "a"}, {ID: "bbb-new", Session: "b"}}, m...)
			})},
			{d},
			{with(func(m []stemd.QueueItem) []stemd.QueueItem { slices.Reverse(m); return m })},
		},
	})
}

// What does not fit is reachable, and the view says there is more.
func TestDetailScrolls(t *testing.T) {
	s, _ := launch(t, fixture(t))
	s.Resize(58, 10)
	s.Key("d")
	if f := screen(s); !strings.Contains(f, " more lines") || strings.Contains(f, "not shown") {
		t.Fatalf("no sign of more:\n%s", f)
	}
	for range 20 {
		s.Key("down")
		screen(s)
	}
	if f := screen(s); !strings.Contains(f, "not shown") || strings.Contains(f, " more lines") {
		t.Fatalf("the end is out of reach:\n%s", f)
	}
}

// An open detail follows the data, and says so when its item has left the queue.
func TestDetailFollows(t *testing.T) {
	d := fixture(t)
	s, _ := launch(t, d)
	s.Resize(58, 20)
	s.Key("d") // demo-msg-1
	want := func(step string, in ...string) {
		t.Helper()
		f := screen(s)
		for _, w := range in {
			if !strings.Contains(f, w) {
				t.Fatalf("%s: no %q:\n%s", step, w, f)
			}
		}
	}
	want("opened", "42s", "pane is busy")
	q := *d.Queue
	q.Queue = slices.Clone(q.Queue)
	q.Queue[0].Waiting, q.Queue[0].Why = 50, "a dialog is open"
	s.Handle(Data{Queue: &q}) // with no Self: the host is kept
	want("later", "50s", "a dialog is open", "fabric")
	refused := q
	refused.Queue = slices.Clone(q.Queue[1:])
	refused.Refused = append(slices.Clone(q.Refused), q.Queue[0])
	s.Handle(Data{Queue: &refused})
	want("refused", "state     refused")
	left := refused
	left.Refused = q.Refused
	s.Handle(Data{Queue: &left})
	want("gone", "no longer in the queue", "demo-docs")
}

func TestCount(t *testing.T) {
	s, _ := launch(t, fixture(t))
	if l := strings.Split(screen(s), "\n")[3]; !strings.Contains(l, " > queue  5 messages ─") {
		t.Errorf("%q", l)
	}
	s, _ = launch(t, Data{})
	if l := strings.Split(screen(s), "\n")[3]; !strings.Contains(l, " > queue ─") {
		t.Errorf("unread: %q", l)
	}
}

func TestStateIsColoured(t *testing.T) {
	s, _ := launch(t, fixture(t))
	f, p := s.Render(160, 48), shell.DefaultSkin()
	for _, want := range []string{
		p.Paint("warning", "stuck") + "    demo-build:0",
		p.Paint("error", "refused") + "  demo-tests",
		"\nqueued   demo-review:1",
	} {
		if !strings.Contains(f, want) {
			t.Errorf("no %q in:\n%q", want, f)
		}
	}
}

func TestRowsOutOfSightAreCounted(t *testing.T) {
	_, v := launch(t, fixture(t))
	for w, want := range map[int]string{58: "TARGET  ↓ 3 more HOST", 80: "REASON  ↓ 3 more "} {
		if f := sgr.ReplaceAllString(v.View(w, 3), ""); !strings.Contains(f, want) {
			t.Errorf("%d: no %q:\n%s", w, want, f)
		}
	}
}
