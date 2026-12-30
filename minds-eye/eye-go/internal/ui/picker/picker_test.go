package picker_test

import (
	"context"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/navtest"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/picker"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/twoup"
)

var sgr = regexp.MustCompile("\x1b\\[[0-9;]*m")

var (
	cond      = stemd.Target{Session: "conductor"}
	brainstem = stemd.Target{Session: "brainstem"}
	docs      = stemd.Target{Session: "bosun"}
	gone      = stemd.Target{Session: "demo-gone"}
	installer = stemd.Target{Host: "greenhouse", Session: "demo-game"}
)

// sessionName is a session of fakestemd.Demo (the spike's fleet) in a row of the picker.
var sessionName = regexp.MustCompile(`\b(conductor|brainstem|daisy|bosun|kit-loop|gb-lanes-lead|demo-mesh|gb-branch-lead|eye-dev|demo-game|demo-docs|katra-n1)\b`)

func demo(t testing.TB) fleet.Data {
	t.Helper()
	c := stemd.New(stemd.NewFake(fakestemd.Demo()), stemd.Options{})
	defer c.Close()
	d, err := fleet.Load(context.Background(), c)
	if err != nil {
		t.Fatal(err)
	}
	return d
}

type rig struct {
	t *testing.T
	v *twoup.View
	s *shell.Shell
	d fleet.Data
}

// open is a two-up with the Conductor focused on the work side (spike screen 7).
func open(t *testing.T, favourites []string, list ...stemd.Target) *rig {
	t.Helper()
	d := demo(t)
	now := func() time.Time { return time.Unix(int64(d.Now), 0).UTC() }
	v := twoup.New(twoup.Options{Now: now, Favourites: favourites})
	reg := shell.NewRegistry()
	twoup.Register(reg, func() *twoup.View { return v })
	s, err := shell.New(shell.Options{Registry: reg, Now: now})
	if err != nil {
		t.Fatal(err)
	}
	s.Resize(160, 48)
	r := &rig{t: t, v: v, s: s, d: d}
	s.Handle(d)
	v.SetWatchList(list)
	v.Focus(s, cond, "fabric/conductor")
	r.frame()
	return r
}

func (r *rig) frame() string {
	w, h := r.s.Size()
	return sgr.ReplaceAllString(r.s.Render(w, h), "")
}

func (r *rig) keys(chords ...string) {
	for _, c := range chords {
		r.s.Key(c)
		r.frame()
	}
}

func (r *rig) picker() *picker.View {
	r.t.Helper()
	p, ok := r.s.Top().(*picker.View)
	if !ok {
		r.t.Fatalf("the top view is %T, not the picker", r.s.Top())
	}
	return p
}

func (r *rig) watching() stemd.Target {
	t, _ := r.v.Occupant(twoup.Watch).Target()
	return t
}

// sessions are the demo session names on the picker's side of the screen, in order.
func (r *rig) sessions() []string {
	var out []string
	for _, l := range strings.Split(r.frame(), "\n") {
		parts := strings.Split(l, "│")
		if len(parts) < 4 {
			continue
		}
		if m := sessionName.FindString(parts[len(parts)-2]); m != "" {
			out = append(out, m)
		}
	}
	return out
}

// selectName moves the cursor to the row of a session.
func (r *rig) selectName(name string) {
	r.t.Helper()
	p := r.picker()
	r.keys("home")
	for range 30 {
		if got, _, _ := p.Selected(); string(got.Session) == name {
			return
		}
		r.keys("down")
	}
	r.t.Fatalf("no row for %q", name)
}

func TestListAboveTheOthersInSavedOrder(t *testing.T) {
	r := open(t, nil, installer, docs)
	r.keys("w")
	got := r.sessions()
	if len(got) < 4 || got[0] != "demo-game" || got[1] != "bosun" {
		t.Fatalf("rows %v", got)
	}
	if n := strings.Count(r.frame(), "★"); n != 2 {
		t.Fatalf("%d rows marked, want 2", n)
	}
	for _, name := range got[2:] {
		if name == "demo-game" || name == "bosun" {
			t.Fatalf("a watched session is listed twice: %v", got)
		}
	}
}

func TestFilterWithAndWithoutTheSlash(t *testing.T) {
	r := open(t, nil)
	r.keys("w")
	all := len(r.sessions())
	// Typing filters at once; a, w and d are text once something is typed.
	r.keys("k", "a", "t", "r")
	typed := r.sessions()
	if !slices.Equal(typed, []string{"katra-n1"}) {
		t.Fatalf("typed: %v", typed)
	}
	r.keys("backspace", "backspace", "backspace", "backspace")
	if n := len(r.sessions()); n != all {
		t.Fatalf("erased: %d rows, want %d", n, all)
	}
	r.keys("/", "k", "a", "t", "r", "enter")
	if got := r.sessions(); !slices.Equal(got, typed) {
		t.Fatalf("with /: %v", got)
	}
	r.keys("esc")
	if n := len(r.sessions()); n != all {
		t.Fatalf("esc on a / filter: %d rows, want %d", n, all)
	}
	r.keys("/", "!", "k", "a", "t", "r", "enter")
	if got := r.sessions(); len(got) != all-1 || slices.Contains(got, "katra-n1") {
		t.Fatalf("/!katr: %v", got)
	}
}

func TestTheVerbLettersTypeInAFilter(t *testing.T) {
	r := open(t, nil)
	r.keys("w", "e", "w", "a", "d")
	if got := r.picker().Filter(); got != "ewad" {
		t.Fatalf("filter %q", got)
	}
}

func TestMatchesAreBold(t *testing.T) {
	r := open(t, nil)
	r.keys("w", "b", "r", "a")
	w, h := r.s.Size()
	if out := r.s.Render(w, h); !strings.Contains(out, "\x1b[1mbra\x1b[0m") {
		t.Fatal("no bold match")
	}
}

func TestAll(t *testing.T) {
	r := open(t, nil)
	r.keys("w")
	before := len(r.sessions())
	r.keys("a")
	if !strings.Contains(r.frame(), "all sessions") || len(r.sessions()) < before {
		t.Fatalf("a: %d rows, was %d", len(r.sessions()), before)
	}
}

func TestAddAndRemove(t *testing.T) {
	r := open(t, nil, installer)
	r.keys("w")
	r.selectName("bosun")
	r.keys("+")
	if got := r.v.WatchList(); !slices.Equal(got, []stemd.Target{installer, docs}) {
		t.Fatalf("after +: %v", got)
	}
	if got := r.sessions(); got[1] != "bosun" {
		t.Fatalf("rows %v", got)
	}
	r.selectName("demo-game")
	r.keys("+")
	if got := r.v.WatchList(); !slices.Equal(got, []stemd.Target{docs}) {
		t.Fatalf("after + again: %v", got)
	}
}

func TestTheListHoldsNine(t *testing.T) {
	var list []stemd.Target
	for i := range picker.MaxWatch {
		list = append(list, stemd.Target{Session: stemd.Name("demo-old" + strconv.Itoa(i))})
	}
	r := open(t, nil, list...)
	r.keys("w")
	r.selectName("bosun")
	r.keys("+")
	if got := r.v.WatchList(); !slices.Equal(got, list) || !strings.Contains(r.s.Message(), "full") {
		t.Fatalf("a tenth: %d entries, %q", len(got), r.s.Message())
	}
}

func TestEnterAndWWatchAndEscKeeps(t *testing.T) {
	for _, key := range []string{"enter", "w"} {
		r := open(t, nil)
		r.keys("w")
		r.selectName("bosun")
		r.keys(key)
		if len(r.s.Stack()) != 1 || r.watching() != docs {
			t.Fatalf("%s: stack %d, watching %v", key, len(r.s.Stack()), r.watching())
		}
		r.keys("w")
		r.selectName("katra-n1")
		r.keys("esc")
		if len(r.s.Stack()) != 1 || r.watching() != docs {
			t.Fatalf("esc: stack %d, watching %v", len(r.s.Stack()), r.watching())
		}
	}
}

func TestTheWorkSideIsRefused(t *testing.T) {
	r := open(t, nil, cond)
	r.keys("w")
	if !strings.Contains(r.frame(), "in other panel") {
		t.Fatalf("not marked:\n%s", r.frame())
	}
	r.selectName("conductor")
	r.keys("enter")
	if r.picker(); r.s.Message() != "fabric/conductor is in the other panel" || r.watching() != (stemd.Target{}) {
		t.Fatalf("%q, watching %v", r.s.Message(), r.watching())
	}
}

func TestADigitNeverSelectsAWatchEntry(t *testing.T) {
	for _, favourites := range [][]string{nil, {"greenhouse"}} {
		r := open(t, favourites, docs, installer)
		r.keys("w")
		for d := range 10 {
			r.keys(strconv.Itoa(d))
			r.picker()
			if r.watching() != (stemd.Target{}) {
				t.Fatalf("%d watches %v", d, r.watching())
			}
		}
		if favourites != nil {
			r.keys("1")
			if got := r.sessions(); !slices.Equal(got, []string{"demo-game", "demo-docs", "katra-n1"}) {
				t.Fatalf("host 1: %v", got)
			}
		}
	}
}

func TestCyclingSkipsADeadEntry(t *testing.T) {
	r := open(t, nil, docs, gone, installer)
	for i, step := range []struct {
		want stemd.Target
		msg  string
	}{{docs, ""}, {installer, "skipped demo-gone (not running)"}, {docs, ""}, {installer, ""}} {
		r.keys("]")
		if r.watching() != step.want || r.s.Message() != step.msg {
			t.Fatalf("step %d: watching %v, %q", i, r.watching(), r.s.Message())
		}
	}
	r.keys("[")
	if r.watching() != docs || r.s.Message() != "" {
		t.Fatalf("[: watching %v, %q", r.watching(), r.s.Message())
	}
	r.v.SetWatchList([]stemd.Target{docs, gone})
	r.keys("]")
	if r.watching() != docs || r.s.Message() != "no other watched session is running" {
		t.Fatalf("only dead others: watching %v, %q", r.watching(), r.s.Message())
	}
}

func TestA9Picker(t *testing.T) {
	d := demo(t)
	reg := shell.NewRegistry()
	reg.Register("pick", nil, func(string) (shell.View, error) {
		list := []stemd.Target{docs}
		var work stemd.Target
		return picker.New(picker.Options{
			Data:    func() fleet.Data { return d },
			Work:    func() (stemd.Target, bool) { return work, false },
			List:    func() []stemd.Target { return slices.Clone(list) },
			SetList: func(l []stemd.Target) { list = l },
			Watch:   func(c shell.Ctx, _ stemd.Target, key string) { c.Flash("watch " + key) },
			Draw: func(w, h int, title string, body func(w, h int) []string) string {
				return mirror.DrawBox(shell.DefaultSkin(), title, body(w-2, h-2), w, h, "accent")
			},
		}), nil
	})
	navtest.Run(t, navtest.Subject{Name: "pick", Registry: reg, Setup: []any{d}})
}

// TestGoldenScreen7 is spike screen 7: the Conductor on the work side, brainstem watched, the
// watch list brainstem, bosun and greenhouse/demo-game, and the picker open with "bra" typed.
func TestGoldenScreen7(t *testing.T) {
	r := open(t, nil, brainstem, docs, installer)
	r.v.Watch(r.s, brainstem, "fabric/brainstem")
	r.s.Handle(shell.ContextMsg{Host: "fabric", Stemd: "fabric", Healthy: true, Asks: 3})
	r.s.Handle(shell.StatusMsg{Conn: "stemd fabric ✓", Counts: "12 sessions · 3 asks"})
	c := stemd.New(stemd.NewFake(fakestemd.Demo()), stemd.Options{})
	defer c.Close()
	for _, tg := range []stemd.Target{cond, brainstem} {
		sc, err := c.Screen(context.Background(), tg, 0)
		if err != nil {
			t.Fatal(err)
		}
		r.s.Handle(mirror.FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: tg, Cols: sc.Cols, Rows: sc.Rows, Text: sc.Text}})
	}
	r.keys("w", "b", "r", "a")
	for _, size := range []golden.Size{{W: golden.WideW, H: golden.WideH}, {W: golden.MediumW, H: golden.MediumH}} {
		golden.Assert(t, "screen7_"+size.String(), golden.Frame(r.s, size.W, size.H))
	}
}

// TestA3Screen7Fallbacks is screen 7 where it does not apply (RO-90, A3): the picker is drawn side
// by side; under 100 columns the two-up is stacked and under 60 tabs (decision 3), the picker still
// in the watch side's place with its filter, and the keys (the crumb says pick).
func TestA3Screen7Fallbacks(t *testing.T) {
	r := open(t, nil, brainstem, docs, installer)
	r.v.Watch(r.s, brainstem, "fabric/brainstem")
	r.keys("w", "b", "r", "a")
	for _, c := range []struct {
		size  golden.Size
		boxes int
	}{{golden.Size{W: golden.SmallW, H: golden.SmallH}, 2}, {golden.Size{W: golden.TinyW, H: golden.TinyH}, 1}} {
		frame := golden.Frame(r.s, c.size.W, c.size.H)[:c.size.H]
		var titles []string
		for _, l := range frame {
			if strings.HasPrefix(l, "┌─ ") || strings.HasPrefix(l, "┌► ") {
				titles = append(titles, l)
			}
		}
		plain := strings.Join(frame, "\n")
		if len(titles) != c.boxes || !strings.HasPrefix(titles[len(titles)-1], "┌► pick a session to watch") ||
			!strings.Contains(plain, "filter: bra") || !strings.Contains(plain, "home > pick") {
			t.Errorf("screen7 at %s: %d boxes %q:\n%s", c.size, len(titles), titles, plain)
		}
		if c.boxes == 2 && !strings.HasPrefix(titles[0], "┌─ conductor") {
			t.Errorf("screen7 at %s: not stacked with the work side on top:\n%s", c.size, plain)
		}
		t.Logf("A3 screen7 %s: fallback %s", c.size, map[int]string{2: "stack", 1: "tabs"}[c.boxes])
	}
}

// The box says what typing does now, and it, the prompt line and esc share one text.
func TestTheBoxSaysWhatTypingDoes(t *testing.T) {
	r := open(t, nil)
	has := func(want string) {
		t.Helper()
		if f := r.frame(); !strings.Contains(f, want) {
			t.Fatalf("no %q:\n%s", want, f)
		}
	}
	r.keys("w")
	has("filter: none  / to type a name")
	r.keys("/")
	has("filter: ▏  type a name")
	r.keys("d", "a", "i")
	has("filter: dai▏")
	has("/dai█")
	r.keys("enter", "esc") // esc clears, the picker stays
	r.picker()
	has("filter: none")
	r.keys("k", "a", "t") // without the slash
	has("filter: kat▏  enter picks · esc clears")
	has("/kat")
	r.keys("esc")
	r.picker()
	has("filter: none")
	r.keys("esc")
	if len(r.s.Stack()) != 1 {
		t.Fatal("esc on an empty filter did not close the picker")
	}
}

func TestOneChipForWatch(t *testing.T) {
	r := open(t, nil)
	r.keys("w")
	head := strings.Join(strings.Split(r.frame(), "\n")[:3], "\n")
	if !strings.Contains(head, "<enter> right panel") || strings.Contains(head, "<w>") || !strings.Contains(head, "<?> more") {
		t.Fatal(head)
	}
}

// Rows that do not fit are counted on the filter line.
func TestThePickerSaysMoreRows(t *testing.T) {
	r := open(t, nil, brainstem, docs, installer)
	r.keys("w")
	first := func(h int) string { return sgr.ReplaceAllString(r.picker().Body(78, h)[0], "") }
	for _, c := range []struct {
		keys []string
		want string
	}{
		{[]string{"home"}, "  ↓ 9 more"},
		{[]string{"down", "down", "down", "down"}, "↑ 2 · ↓ 7 more"},
		{[]string{"end"}, "  ↑ 8 more"},
	} {
		r.keys(c.keys...)
		if got := first(6); !strings.HasSuffix(got, c.want) {
			t.Errorf("%v: %q, want the end %q", c.keys, got, c.want)
		}
	}
	if got := first(20); strings.Contains(got, "more") {
		t.Errorf("all rows drawn: %q", got)
	}
}

func TestOnlyRealHostsHaveChips(t *testing.T) {
	head := func(r *rig) string { return strings.Join(strings.Split(r.frame(), "\n")[:3], "\n") }
	r := open(t, nil)
	r.keys("w")
	if h := head(r); strings.Contains(h, "<0>") || strings.Contains(h, "<1>") || strings.Contains(h, "<3>") {
		t.Errorf("no favourites:\n%s", h)
	}
	r.keys("3")
	if r.s.Message() != "no favourite host 3" {
		t.Errorf("3 says %q", r.s.Message())
	}
	r = open(t, []string{"greenhouse"})
	r.keys("w")
	if h := head(r); !strings.Contains(h, "<0> all hosts") || !strings.Contains(h, "<1> greenhouse") || strings.Contains(h, "<2>") {
		t.Errorf("one favourite:\n%s", h)
	}
}

func TestOtherPanelMarkFits(t *testing.T) {
	r := open(t, nil, cond)
	r.keys("w")
	for _, w := range []int{47, 56, 78} { // inside the box at 100, 58 and 80 columns
		if got := sgr.ReplaceAllString(r.picker().Body(w, 10)[2], ""); !strings.Contains(got, "conductor  in other panel") {
			t.Errorf("%d: %q", w, got)
		}
	}
}

// cutOff is open with maple not read, and the picker up.
func cutOff(t *testing.T, bearer stemd.Name, favourites ...string) *rig {
	t.Helper()
	r, d := open(t, favourites), demo(t)
	for i := range d.Federation.Runners {
		if m := &d.Federation.Runners[i]; m.Runner == "maple" {
			m.Reachable, m.Error, m.Bearer = false, "connection refused", bearer
			for j := range m.Sessions {
				m.Sessions[j].Live = false
			}
		}
	}
	r.s.Handle(d)
	r.keys("w")
	return r
}

func (r *rig) body(w, h int) []string {
	return strings.Split(sgr.ReplaceAllString(strings.Join(r.picker().Body(w, h), "\n"), ""), "\n")
}

const mapleUnread = "sessions not read from maple (connection refused)"

func TestPickerNamesAnUnreadMachine(t *testing.T) {
	r := cutOff(t, "pin")
	for _, c := range []struct {
		w, h int
		want string
	}{{77, 40, mapleUnread}, {78, 6, mapleUnread}, {56, 14, mapleUnread}, {47, 22, "sessions not read from maple"}} {
		if l := r.body(c.w, c.h); l[1] != c.want || !strings.HasPrefix(l[2], "  STATE") {
			t.Errorf("%dx%d: %q", c.w, c.h, l)
		}
	}
	if l := r.body(78, 6); len(l) != 6 || !strings.HasSuffix(l[0], "↓ 6 more") {
		t.Errorf("four rows: %q", l)
	}
	if l := r.body(78, 5); !strings.HasPrefix(l[1], "  STATE") {
		t.Errorf("three rows are for sessions: %q", l)
	}
	r.s.Handle(demo(t))
	if strings.Contains(r.frame(), "not read from") {
		t.Error("still there after maple came back")
	}
}

func TestPickerNoMatchNamesTheUnreadMachine(t *testing.T) {
	r := cutOff(t, "pin")
	r.keys("m", "e", "s", "h")
	if l := r.body(78, 6); l[1] != mapleUnread || l[3] != "  no sessions match /mesh" || l[4] != "  esc: clear filter · then a: 1 hidden" {
		t.Errorf("%q", l)
	}
	if l := r.body(78, 4); l[1] != mapleUnread || l[3] != "  no sessions match /mesh" {
		t.Errorf("two rows: %q", l)
	}
}

func TestPickerPickedHostUnread(t *testing.T) {
	for _, bearer := range []stemd.Name{"pin", "withheld"} {
		r := cutOff(t, bearer, "maple", "fabric")
		if got := strings.Contains(r.frame(), "not read from"); got != (bearer == "pin") {
			t.Errorf("%s, every host: %v", bearer, got)
		}
		r.keys("1")
		if l := r.body(78, 6); l[1] != mapleUnread || l[3] != "  no running session known on maple" || l[4] != "  0: all hosts · then a: 3 hidden" {
			t.Errorf("%s, maple: %q", bearer, l)
		}
		r.keys("2")
		if strings.Contains(r.frame(), "not read from") {
			t.Errorf("%s: fabric picked", bearer)
		}
	}
}

func TestHelpSaysWatchList(t *testing.T) {
	r := open(t, nil)
	r.keys("w", "?")
	got := r.s.Top().View(200, 200)
	for _, want := range []string{"  +          watch list: add or remove", "  enter      show in the right panel", "marks: ● working or waiting"} {
		if !strings.Contains(got, want) {
			t.Errorf("no %q:\n%s", want, got)
		}
	}
}

func TestPickerChipsSayWhat(t *testing.T) {
	r := open(t, nil)
	r.keys("w")
	if f := r.frame(); !strings.Contains(f, "<+> watch list") || !strings.Contains(f, "<a> hidden") {
		t.Error(f)
	}
}

// A watch-list entry is called not live only when every list that would have it was read.
func TestPickerDoesNotGuessAState(t *testing.T) {
	far := stemd.Target{Host: "maple", Session: "demo-far"}
	mesh := stemd.Target{Host: "maple", Session: "demo-mesh"}
	r := cutOff(t, "pin")
	r.v.SetWatchList([]stemd.Target{gone, far, mesh})
	want := func(name, state string) {
		t.Helper()
		for _, l := range r.body(78, 40) {
			if strings.Contains(l, " "+name+" ") {
				if !strings.HasPrefix(l, "★ "+state) {
					t.Errorf("%s: %q, want %q", name, l, state)
				}
				return
			}
		}
		t.Errorf("no row %s", name)
	}
	r.s.Handle(fleet.Data{}) // nothing new: the picker reads the list again
	want("demo-gone", "○ not live")
	want("demo-far", "? not read")
	want("demo-mesh", "? not read")
	r.s.Handle(demo(t))
	want("demo-far", "○ not live")
	want("demo-mesh", "✕ wedged")
	r = cutOff(t, "pin")
	r.v.SetWatchList([]stemd.Target{gone, far})
	r.s.Handle(fleet.Data{})
	r.selectName("demo-far")
	r.keys("+")
	if got := r.v.WatchList(); !slices.Equal(got, []stemd.Target{gone}) {
		t.Errorf("not removed: %v", got)
	}
}
