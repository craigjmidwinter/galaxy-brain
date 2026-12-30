package runners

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
	_ "galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet" // `:host`, where enter goes
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/navtest"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

var sgr = regexp.MustCompile("\x1b\\[[0-9;]*m")

func fixture(t testing.TB) Data {
	t.Helper()
	b, err := os.ReadFile("testdata/federation.json")
	if err != nil {
		t.Fatal(err)
	}
	var f stemd.Federation
	if err := json.Unmarshal(b, &f); err != nil {
		t.Fatal(err)
	}
	return Data{Federation: &f}
}

type home struct{}

func (home) Init()                {}
func (home) Update(any)           {}
func (home) View(int, int) string { return "" }
func (home) Keys() []shell.Key    { return nil }
func (home) Title() string        { return "twoup" }
func (home) Crumb() string        { return "twoup" }

// launch is a shell with `:runners` on top, loaded with d.
func launch(t testing.TB, d Data) (*shell.Shell, *View) {
	t.Helper()
	latest = nil
	Seed(d)
	s, err := shell.New(shell.Options{Registry: shell.DefaultRegistry(), Root: "fleet"})
	if err != nil {
		t.Fatal(err)
	}
	s.Resize(160, 48)
	s.Jump("runners")
	return s, s.Top().(*View)
}

func screen(s *shell.Shell) string { w, h := s.Size(); return sgr.ReplaceAllString(s.Render(w, h), "") }

func TestRows(t *testing.T) {
	_, v := launch(t, fixture(t))
	want := [][]string{
		{"reachable", "demo-alpha", "demo-alpha", "linux", "pin", "2", "-"},
		{"reachable", "demo-win", "demo-win", "windows", "tailnet-http", "1", "-"},
		{"withheld", "demo-held", "demo-held", "linux", "withheld", "0", "no pinned certificate for this runner: run gb peer-token accept"},
		{"unreachable", "demo-down", "demo-down", "darwin", "pin", "0", "connection refused"},
		{"observed", "demo-vm", "-", "-", "-", "1", "-"},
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

func TestWithheldShowsItsReason(t *testing.T) {
	s, v := launch(t, fixture(t))
	if f := screen(s); !strings.Contains(f, "no pinned certificate for this runner: run gb peer-token accept") {
		t.Fatal(f)
	}
	v.tab.Select("demo-held")
	s.Resize(60, 24)
	s.Key("d")
	f := screen(s)
	joined := ""
	for _, l := range strings.Split(f, "\n") {
		joined += strings.TrimPrefix(l, strings.Repeat(" ", labelCells))
	}
	if !strings.Contains(f, "runner demo-held") || !strings.Contains(joined, "run gb peer-token accept") {
		t.Fatalf("detail:\n%s", f)
	}
}

func TestRowVerbs(t *testing.T) {
	s, v := launch(t, fixture(t))
	v.tab.Select("demo-win")
	s.Key("enter")
	if got := s.Top().Crumb(); got != "host demo-win" {
		t.Fatalf("enter: %q (%q)", got, s.Message())
	}
	s.Key("esc")
	s.Key("d")
	f := screen(s)
	for _, want := range []string{"runner demo-win", "demo-win:7430", "tailnet-http", "demo-installer"} {
		if !strings.Contains(f, want) {
			t.Errorf("d shows no %q:\n%s", want, f)
		}
	}
	s.Key("esc")
	if s.Top() != shell.View(v) {
		t.Errorf("esc from detail: %q", s.Top().Crumb())
	}
}

func TestHostile(t *testing.T) {
	d := fixture(t)
	d.Federation.Runners[0].Runner = "bad\x1b[2J‮x"
	d.Federation.Runners[0].Error = "why\x1b]0;t\x07"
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

func TestLoadAndEmpty(t *testing.T) {
	c := stemd.New(stemd.NewFake(fakestemd.Demo()), stemd.Options{})
	t.Cleanup(c.Close)
	d, err := Load(context.Background(), c)
	if err != nil || d.Federation == nil || len(d.Federation.Runners) == 0 {
		t.Fatalf("%+v, %v", d, err)
	}
	v := New(nil)
	if !strings.Contains(v.View(80, 10), "waiting for stemd") {
		t.Errorf("unloaded: %q", v.View(80, 10))
	}
	s, _ := launch(t, fixture(t))
	s.Jump("runners x")
	if !strings.Contains(s.Message(), "takes no argument") {
		t.Errorf("%q", s.Message())
	}
}

func TestGolden(t *testing.T) {
	d := fixture(t)
	for _, size := range []golden.Size{golden.Sizes[0], golden.Sizes[2]} {
		s, _ := launch(t, d)
		golden.Assert(t, "runners_"+size.String(), golden.Frame(s, size.W, size.H))
	}
}

func TestA9Runners(t *testing.T) {
	d := fixture(t)
	latest = nil
	with := func(mutate func([]stemd.Runner) []stemd.Runner) Data {
		f := *d.Federation
		f.Runners = mutate(slices.Clone(f.Runners))
		return Data{Federation: &f}
	}
	navtest.Run(t, navtest.Subject{
		Name: "runners", Setup: []any{d},
		Churn: [][]any{
			{with(func(r []stemd.Runner) []stemd.Runner {
				return append([]stemd.Runner{{Runner: "aaa-new", Bearer: "pin"}, {Runner: "bbb-new", Bearer: "pin"}}, r...)
			})},
			{d},
			{with(func(r []stemd.Runner) []stemd.Runner { slices.Reverse(r); r[0], r[1] = r[1], r[0]; return r })},
		},
	})
}

// What does not fit is reachable, and the view says there is more.
func TestDetailScrolls(t *testing.T) {
	s, _ := launch(t, fixture(t))
	s.Resize(58, 10)
	s.Key("d")
	if f := screen(s); !strings.Contains(f, " more lines") || strings.Contains(f, "sessions") {
		t.Fatalf("no sign of more:\n%s", f)
	}
	for range 20 {
		s.Key("down")
		screen(s)
	}
	if f := screen(s); !strings.Contains(f, "sessions") || strings.Contains(f, " more lines") {
		t.Fatalf("the end is out of reach:\n%s", f)
	}
}

// An open detail follows the data, and says so when its runner has gone.
func TestDetailFollows(t *testing.T) {
	d := fixture(t)
	s, v := launch(t, d)
	s.Resize(58, 20)
	v.tab.Select("demo-win")
	s.Key("d")
	want := func(step string, in []string, out ...string) {
		t.Helper()
		f := screen(s)
		for _, w := range in {
			if !strings.Contains(f, w) {
				t.Fatalf("%s: no %q:\n%s", step, w, f)
			}
		}
		for _, w := range out {
			if strings.Contains(f, w) {
				t.Fatalf("%s: still %q:\n%s", step, w, f)
			}
		}
	}
	const gone = "gone from stemd's list"
	want("opened", []string{"tailnet-http", "reachable"}, gone, "unreachable")
	down := *d.Federation
	down.Runners = slices.Clone(down.Runners)
	down.Runners[1].Reachable, down.Runners[1].Error = false, "connection refused"
	s.Handle(Data{Federation: &down})
	want("down", []string{"unreachable", "connection refused"}, gone)
	left := down
	left.Runners = slices.Delete(slices.Clone(down.Runners), 1, 2)
	s.Handle(Data{Federation: &left})
	want("gone", []string{gone, "demo-win:7430"})
	s.Handle(Data{}) // not read this time
	want("still gone", []string{gone})
	s.Handle(d)
	want("back", []string{"tailnet-http"}, gone, "connection refused")
}

func TestCount(t *testing.T) {
	s, _ := launch(t, fixture(t))
	if l := strings.Split(screen(s), "\n")[3]; !strings.Contains(l, " > runners  5 runners ─") {
		t.Errorf("%q", l)
	}
	if _, _, ok := New(nil).Count(); ok {
		t.Error("a count of an unread list")
	}
}

func TestStateIsColoured(t *testing.T) {
	s, _ := launch(t, fixture(t))
	f, p := s.Render(160, 48), shell.DefaultSkin()
	for _, want := range []string{
		p.Paint("ok", "reachable") + "   demo-win",
		p.Paint("error", "unreachable") + " demo-down",
		"\nwithheld    demo-held",
		"\nobserved    demo-vm",
	} {
		if !strings.Contains(f, want) {
			t.Errorf("no %q in:\n%q", want, f)
		}
	}
}

func TestNoColourKeepsTheWord(t *testing.T) {
	v := New(shell.DefaultSkin().NoColor())
	v.Update(fixture(t))
	if f := v.View(160, 10); !strings.Contains(f, "\nunreachable demo-down") || strings.Contains(f, "\x1b[3") {
		t.Errorf("without colour:\n%q", f)
	}
}

func TestEnterChipSaysSessions(t *testing.T) {
	s, _ := launch(t, fixture(t))
	if f := screen(s); !strings.Contains(f, "<enter> sessions") {
		t.Error(f)
	}
}

func TestRowsOutOfSightAreCounted(t *testing.T) {
	_, v := launch(t, fixture(t))
	for w, want := range map[int]string{58: "AUTH  ↓3 ", 80: "ERROR  ↓ 3 more "} {
		if f := sgr.ReplaceAllString(v.View(w, 3), ""); !strings.Contains(f, want) {
			t.Errorf("%d: no %q:\n%s", w, want, f)
		}
	}
}
