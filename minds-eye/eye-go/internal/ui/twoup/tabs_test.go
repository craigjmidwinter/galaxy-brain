package twoup

import (
	"errors"
	"regexp"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/layout"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/asks"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

var installer = stemd.Target{Host: "greenhouse", Session: "demo-game"}

// screen8 is spike screen 8's arrangement: the Conductor on the work side, brainstem watched.
func screen8(t *testing.T) *rig {
	return goldenRig(t, state.TwoUp{
		Work:     state.Target{Session: "conductor"},
		Watching: state.Target{Session: "brainstem"},
	})
}

// remoteRig watches a remote session (greenhouse's demo-game) with brainstem on the work side.
func remoteRig(t *testing.T) *rig {
	return goldenRig(t, state.TwoUp{
		Work:     state.Target{Session: "brainstem"},
		Watching: state.Target{Host: "greenhouse", Session: "demo-game"},
	})
}

// TestGoldenScreen8 is spike screen 8 (tabs, 58x20) and the stacked form at 80x24: the watch side
// shown (tab), and the hidden Conductor has asked (the spike's line; the demo's asks do not name
// the Conductor, so the test serves one as M-02 would).
func TestGoldenScreen8(t *testing.T) {
	r := screen8(t)
	r.keys("tab")
	r.s.Handle(askedBy("conductor", "fabric"))
	for _, size := range []golden.Size{{W: golden.TinyW, H: golden.TinyH}, {W: golden.SmallW, H: golden.SmallH}} {
		golden.Assert(t, "screen8_"+size.String(), golden.Frame(r.s, size.W, size.H))
	}
}

// askedBy is a read of /api/requests with one ask by session on host ("" for neither served).
func askedBy(session, host string) asks.Data {
	q := stemd.Request{ID: "demo-ask", Store: "ask", Project: "demo-game"}
	if session != "" {
		q.Session = stemd.Some(stemd.Name(session))
	}
	if host != "" {
		q.Host = stemd.Some(stemd.Name(host))
	}
	return asks.Data{Requests: stemd.Requests{Requests: []stemd.Request{q}}}
}

// The shell draws the two-up's notes under `?`.
func TestHelpShowsTheRule(t *testing.T) {
	r := screen8(t)
	r.keys("?")
	if f := r.frame(); !strings.Contains(f, "< 100 cols: stacked") {
		t.Fatalf("no rule line in ?:\n%s", f)
	}
}

// A terminal too small for the eye draws no side, so the mirrors let their streams go.
func TestTooSmallHidesMirrors(t *testing.T) {
	r := screen8(t)
	r.frame()
	if len(r.subs) != 2 {
		t.Fatalf("%d subscriptions", len(r.subs))
	}
	before := []int{r.subs[0].hides, r.subs[1].hides}
	r.s.Resize(39, 20)
	r.frame()
	for i, s := range r.subs {
		if s.hides <= before[i] {
			t.Fatalf("%v is still shown", s.t)
		}
	}
	if r.v.rects != (layout.Rects{}) {
		t.Fatalf("rects %+v", r.v.rects)
	}
}

func TestTabBar(t *testing.T) {
	r := screen8(t)
	bar, ok := r.v.Headline(58, 20)
	if !ok {
		t.Fatal("no tab bar at 58x20")
	}
	p := plain(bar)
	for _, want := range []string{"◉ eye [conductor] ● │ ◉ brainstem ●", "tab flips", "? keys"} {
		if !strings.Contains(p, want) {
			t.Fatalf("no %q in %q", want, p)
		}
	}
	for _, w := range []int{40, 50, 58, 59} {
		for _, h := range []int{10, 20, 23, 24, 40} {
			bar, ok := r.v.Headline(w, h)
			if !ok || table.Width(plain(bar)) > w {
				t.Fatalf("%dx%d: %v %q", w, h, ok, plain(bar))
			}
			if got := strings.HasSuffix(plain(bar), "? keys"); got != (h < shell.SmallHeight) {
				t.Fatalf("%dx%d: ? keys %v: %q", w, h, got, plain(bar))
			}
		}
	}
	// The active tab is reversed, and tab flips it.
	rev := regexp.MustCompile("\x1b\\[7m([^\x1b]*)")
	if m := rev.FindStringSubmatch(bar); m == nil || !strings.HasPrefix(m[1], "◉ eye [") {
		t.Fatalf("work tab not reversed: %q", bar)
	}
	r.s.Resize(58, 20)
	r.frame()
	r.keys("tab")
	bar, _ = r.v.Headline(58, 20)
	if m := rev.FindStringSubmatch(bar); m == nil || !strings.HasPrefix(m[1], "◉ brainstem") {
		t.Fatalf("watch tab not reversed: %q", bar)
	}
	if f := r.frame(); !strings.Contains(f, "◉ watching brainstem") {
		t.Fatalf("tab did not flip the side:\n%s", f)
	}
	for _, size := range [][2]int{{60, 20}, {80, 24}, {160, 48}, {39, 20}, {58, 9}} {
		if bar, ok := r.v.Headline(size[0], size[1]); ok {
			t.Fatalf("%v: a tab bar: %q", size, bar)
		}
	}
}

func TestTooSmall(t *testing.T) {
	r := screen8(t)
	for size, want := range map[[2]int]string{
		{39, 20}: "make this window larger\neye needs 40x10",
		{80, 9}:  "make this window larger: eye needs 40x10",
	} {
		if s, ok := r.v.Screen(size[0], size[1]); !ok || s != want {
			t.Fatalf("%v: %v %q", size, ok, s)
		}
		r.s.Resize(size[0], size[1])
		f := r.frame()
		if !strings.Contains(f, "eye needs 40x10") || strings.Contains(f, "┌") {
			t.Fatalf("%v:\n%s", size, f)
		}
	}
	if _, ok := r.v.Screen(40, 10); ok {
		t.Fatal("40x10 is big enough")
	}
	r.s.Resize(40, 10)
	if f := r.frame(); strings.Contains(f, "eye needs") {
		t.Fatalf("40x10:\n%s", f)
	}
}

func TestWalkTheWidth(t *testing.T) {
	for _, orient := range []string{state.OrientSide, state.OrientStack} {
		r := open(t, Options{Store: &memStore{s: state.State{TwoUp: state.TwoUp{Orientation: orient}}}}).load()
		r.selectRow("fabric/brainstem")
		r.keys("w", "tab")
		check := func(w int) {
			r.s.Resize(w, 48)
			r.frame()
			want := layout.ModeSide
			switch {
			case w < 60:
				want = layout.ModeTabs
			case w < 100 || orient == state.OrientStack:
				want = layout.ModeStack
			}
			if r.v.rects.Mode != want || r.v.Orientation() != orient || r.v.Focused() != Watch {
				t.Fatalf("%s at %d: mode %s, saved %s, focus %s", orient, w, r.v.rects.Mode, r.v.Orientation(), r.v.Focused())
			}
		}
		for w := 160; w >= 50; w-- {
			check(w)
		}
		for w := 50; w <= 160; w++ {
			check(w)
		}
	}
}

// A threshold crossed and crossed back keeps the fleet's cursor and filter.
func TestResizeKeepsThePlace(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("maple/gb-lanes-lead")
	for _, w := range []int{160, 80, 50, 160} {
		r.s.Resize(w, 30)
		r.frame()
		if _, key, _ := r.v.Fleet().Selected(); key != "maple/gb-lanes-lead" {
			t.Fatalf("at %d the cursor is on %q", w, key)
		}
	}
}

func TestHiddenSideAsk(t *testing.T) {
	const line = "demo-game@greenhouse: ◐ asked you something"
	r := remoteRig(t)
	r.s.Resize(58, 20)
	shown := func() bool { return strings.Contains(r.frame(), "asked you something") }
	// The demo's asks share the hidden session's project and name no session: not its own.
	r.s.Handle(askedBy("", ""))
	if shown() {
		t.Fatalf("a project's ask:\n%s", r.frame())
	}
	// Another session, the same name on another machine, or no host: none is the hidden one.
	for _, q := range [][2]string{{"bosun", "greenhouse"}, {"demo-game", "maple"}, {"demo-game", ""}} {
		r.s.Handle(askedBy(q[0], q[1]))
		if shown() {
			t.Fatalf("%v:\n%s", q, r.frame())
		}
	}
	// Snoozed until later: deferred, so not announced; a snooze that has passed counts again.
	snoozed := askedBy("demo-game", "greenhouse")
	snoozed.Requests.Requests[0].SnoozedUntil = stemd.Some(time.Date(2100, 1, 1, 0, 0, 0, 0, time.UTC).Unix())
	r.s.Handle(snoozed)
	if shown() {
		t.Fatalf("a snoozed ask:\n%s", r.frame())
	}
	snoozed.Requests.Requests[0].SnoozedUntil = stemd.Some(time.Date(2000, 1, 1, 0, 0, 0, 0, time.UTC).Unix())
	r.s.Handle(snoozed)
	if !shown() {
		t.Fatalf("a snooze that has passed:\n%s", r.frame())
	}
	r.s.Handle(askedBy("demo-game", "greenhouse"))
	lines := strings.Split(r.frame(), "\n")
	if lines[len(lines)-3] != line {
		t.Fatalf("no ask line above the status line:\n%s", r.frame())
	}
	// A failed read keeps what was read.
	r.s.Handle(asks.Data{RequestsErr: errors.New("down")})
	if !shown() {
		t.Fatal("a failed read cleared the line")
	}
	r.keys("tab") // the asker is shown; brainstem, hidden, has not asked
	if shown() {
		t.Fatalf("after tab:\n%s", r.frame())
	}
	r.s.Handle(askedBy("brainstem", "")) // a local session is served with no host, or this one
	if f := r.frame(); !strings.Contains(f, "brainstem: ◐ asked you something") {
		t.Fatalf("local, after tab:\n%s", f)
	}
	r.s.Handle(askedBy("brainstem", "fabric"))
	// Both sides drawn: no line. Zoom hides one again.
	r.s.Resize(160, 48)
	if shown() {
		t.Fatalf("both sides shown:\n%s", r.frame())
	}
	r.keys("z")
	if f := r.frame(); !strings.Contains(f, "brainstem: ◐ asked you something") {
		t.Fatalf("zoomed:\n%s", f)
	}
	// A dialog counts with no request, and a session without one does not.
	for name, want := range map[string]bool{"daisy": true, "bosun": false} {
		r := open(t, Options{}).load()
		r.s.Handle(classed(demo(t), map[stemd.Name]stemd.Name{dialogSession: "dialog"}))
		r.selectRow("fabric/" + name)
		r.keys("w")
		r.s.Resize(58, 20)
		if got := strings.Contains(r.frame(), name+": ◐ asked you something"); got != want {
			t.Fatalf("%s: line %v", name, got)
		}
	}
}

// N10 at all four sizes: the key hints are the header's; nothing under it is a footer of keys but
// the one plain-words line the operator asked for (help.go), which is on the prompt line.
func TestNoFooterOfKeys(t *testing.T) {
	r := screen8(t)
	chip := regexp.MustCompile(`<[^ >]+> `)
	for _, size := range golden.Sizes {
		r.s.Resize(size.W, size.H)
		lines := strings.Split(plain(r.s.Render(size.W, size.H)), "\n")
		if !strings.Contains(strings.Join(lines[:min(3, len(lines))], "\n"), "<?>") && !strings.Contains(lines[0], "? keys") {
			t.Fatalf("%s: no hints in the header:\n%s", size, lines[0])
		}
		top := BodyTop(size.H)
		for i, l := range lines[top:] {
			if top+i == len(lines)-2 {
				if !strings.Contains(l, "panel") {
					t.Fatalf("%s: no panel line: %q", size, l)
				}
				continue
			}
			if chip.MatchString(l) || strings.Contains(l, "? keys") || strings.Contains(l, "cols:") {
				t.Fatalf("%s: a footer of keys: %q", size, l)
			}
		}
	}
}

func TestCycleSkipsTheWorkSide(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("fabric/brainstem")
	r.keys("enter")
	r.v.SetWatchList([]stemd.Target{local("brainstem"), installer, local("bosun")})
	r.keys("]")
	if got := r.s.Message(); target(Watch, r.v) != installer || got != "skipped brainstem (in the left panel)" {
		t.Fatalf("watching %v, %q", target(Watch, r.v), got)
	}
	r.keys("]", "]")
	if got := r.s.Message(); target(Watch, r.v) != installer || got != "" {
		t.Fatalf("second time round: watching %v, %q", target(Watch, r.v), got)
	}
}

// With the list off the screen, a session on neither side that needs him is named.
func TestNeedsYouElsewhereIsSaid(t *testing.T) {
	with := func(names ...stemd.Name) *rig {
		r := screen8(t)
		class := map[stemd.Name]stemd.Name{}
		for _, n := range names {
			class[n] = "dialog"
		}
		r.s.Handle(classed(demo(t), class))
		return r
	}
	notice := func(r *rig) string { l := strings.Split(r.frame(), "\n"); return l[len(l)-3] }
	r := with("daisy")
	for _, sz := range golden.Sizes {
		r.s.Resize(sz.W, sz.H)
		if got := notice(r); got != "! daisy needs you · f: the list" {
			t.Errorf("%s: %q", sz, got)
		}
	}
	r.s.Resize(160, 48)
	r.keys("w")
	if f := r.frame(); strings.Contains(f, "f: the list") {
		t.Errorf("under the picker:\n%s", f)
	}
	r.keys("esc", "f")
	if f := r.frame(); strings.Contains(f, "daisy needs you") {
		t.Errorf("the list is shown:\n%s", f)
	}
	r.keys("z", "tab")
	if got := notice(r); got != "! daisy needs you · tab: the list" {
		t.Errorf("zoomed: %q", got)
	}
	if got := notice(with("bosun", "daisy")); got != "! bosun and 1 more need you · f: the list" {
		t.Errorf("two: %q", got)
	}
	if f := with("conductor").frame(); strings.Contains(f, "conductor needs you") {
		t.Errorf("a side says it itself:\n%s", f)
	}

	r = with("daisy") // the list is back, but not her row
	r.keys("f", "/")
	for _, c := range "brainstem" {
		r.keys(string(c))
	}
	r.keys("enter")
	if got := notice(r); got != "! daisy needs you · esc: clear filter" {
		t.Errorf("filtered out: %q", got)
	}
	r.keys("esc")
	if f := r.frame(); strings.Contains(f, "daisy needs you") {
		t.Errorf("the filter is cleared:\n%s", f)
	}
}

// A held switch keeps its key on a narrow line, and its session is not named twice.
func TestNeedsYouLeavesTheHeldSwitch(t *testing.T) {
	f := openFocus(t, Options{}) // daisy is on a dialog
	f.line("conductor")
	f.mustWork("conductor")
	f.s.Resize(80, 24)
	f.line("daisy")
	if fr := f.mustFrame("focus → daisy held: it is showing a dialog (shift+F to switch)"); strings.Contains(fr, "daisy needs you") {
		t.Errorf("named twice:\n%s", fr)
	}
	f.s.Resize(58, 20)
	f.press("j")
	f.line("brainstem")
	f.mustFrame("focus → brainstem held (press shift+F to switch")

	f = startRig(t, "bosun", f.now) // an offer does not say that she needs him
	f.setClass(dialogSession, "dialog")
	f.s.Handle(FocusMsg{Focus: stemd.Focus{Session: dialogSession, Source: "stem-focus", TS: 1}, Start: true})
	f.mustFrame("shift+F: show daisy (fleet's focus) in the ")
	f.mustFrame("! daisy needs you · f: the list")
}

// The chips, the panel line and `?` call the list and the panels the same.
func TestOneNameForTheListAndThePanels(t *testing.T) {
	r := screen8(t)
	r.s.Resize(80, 24)
	f := r.frame()
	for _, want := range []string{"<f> session list", "<tab> other panel", " · tab other panel"} {
		if !strings.Contains(f, want) {
			t.Errorf("no %q:\n%s", want, f)
		}
	}
	lead := strings.Join(r.v.HelpLead(), "\n")
	if !strings.Contains(lead, "in the session list") || !strings.Contains(lead, "the other panel") {
		t.Errorf("help:\n%s", lead)
	}
	r.keys("f")
	if !r.v.listShown() {
		t.Error("f did not show the session list")
	}
}

// A session that ended in the left panel names the key to the list.
func TestGoneLeftSessionNamesTheList(t *testing.T) {
	r := goldenRig(t, state.TwoUp{Work: state.Target{Session: "demo-retired"}})
	r.s.Resize(58, 20)
	if f := r.frame(); !strings.Contains(f, "f: the session list, to choose another") {
		t.Errorf("no way to the list:\n%s", f)
	}
}

// While the prompt is open the line stays, without the key that would only be typed.
func TestNeedsYouWhileTyping(t *testing.T) {
	typing := false
	f := openFocus(t, Options{Typing: func() bool { return typing }}) // daisy is on a dialog
	f.line("conductor")
	f.mustWork("conductor")
	f.mustFrame("! daisy needs you · f: the list")
	typing = true
	if fr := f.mustFrame("! daisy needs you"); strings.Contains(fr, "f: the list") {
		t.Errorf("a key that is only typed:\n%s", fr)
	}
}

// A key that fills a panel that is not drawn names the panel, the session and the key that shows it.
func TestHiddenPanelSaysWhatFilledIt(t *testing.T) {
	for _, c := range []struct {
		w, h  int
		zoom  bool
		panel string
	}{{58, 20, false, "second"}, {80, 24, true, "bottom"}, {160, 48, true, "right"}} {
		r := open(t, Options{}).load()
		r.s.Resize(c.w, c.h)
		r.frame()
		full := func() {
			if c.zoom {
				r.keys("z")
			}
		}
		says := func(step, name string) {
			t.Helper()
			f, want := r.frame(), c.panel+" panel: tab shows "+name
			if got := r.s.Message(); got != want || !strings.Contains(f, want) || strings.Contains(f, "◉ watching") {
				t.Errorf("%d %s: %q, want %q:\n%s", c.w, step, got, want, f)
			}
		}
		full()
		r.selectRow("fabric/daisy")
		r.keys("w")
		says("w", "daisy")
		r.keys("w")
		says("w again", "daisy")
		r.v.SetWatchList([]stemd.Target{local("bosun"), installer})
		r.keys("]")
		says("]", "bosun")
		r.selectRow("fabric/brainstem")
		r.keys("enter") // leaves full size
		full()
		r.keys("w", "home", "down", "enter")
		says("picker", "demo-game@greenhouse")
		r.keys("tab")
		if f := r.frame(); r.s.Message() != "" || r.v.Zoomed() != c.zoom || !strings.Contains(f, "◉ watching demo-game@greenhouse") {
			t.Errorf("%d tab: %q:\n%s", c.w, r.s.Message(), f)
		}
	}
}

// A panel on the screen needs no line; a session passed over is named after the key.
func TestShownPanelNeedsNoLine(t *testing.T) {
	r := open(t, Options{}).load()
	says := func(step, want string) {
		t.Helper()
		if got := r.s.Message(); got != want {
			t.Errorf("%s: %q, want %q", step, got, want)
		}
	}
	r.selectRow("fabric/daisy")
	r.keys("w")
	says("w", "")
	r.keys("w")
	says("w again", "already watching fabric/daisy")
	r.selectRow("fabric/brainstem")
	r.keys("enter")
	r.v.SetWatchList([]stemd.Target{local("brainstem"), local("bosun"), installer})
	r.keys("z", "]")
	says("] hidden", "right panel: tab shows bosun; skipped brainstem (in the left panel)")
	r.keys("tab", "]")
	says("] at full size right", "")
	if target(Watch, r.v) != installer || !r.v.Zoomed() {
		t.Errorf("watching %v, zoomed %v", target(Watch, r.v), r.v.Zoomed())
	}
}

// The preview's pinned label takes 12 cells of a narrow line, and the message still fits whole.
func TestHiddenPanelLineFitsBesideTheBanner(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(58, 20)
	r.s.Handle(shell.StatusMsg{Conn: "preview", Pinned: true})
	r.frame()
	r.v.SetWatchList([]stemd.Target{installer})
	r.keys("]")
	if f := r.frame(); !strings.Contains(f, "preview  │  second panel: tab shows demo-game@greenhouse") {
		t.Error(f)
	}
}

// `:watch NAME` still says that other machines run one of that name. Rows without cells do not crash it.
func TestWatchByNameKeepsTheHostHint(t *testing.T) {
	r := open(t, Options{}).load()
	twin := stemd.Target{Session: "twin"}
	r.v.rows = []fleet.PickRow{
		{Key: "fabric/twin", Target: twin, Live: true},
		{Key: "maple/twin", Target: stemd.Target{Host: "maple", Session: "twin"}, Live: true},
	}
	r.keys("z")
	if err := r.v.WatchSession(r.s, twin); err != nil {
		t.Fatal(err)
	}
	if got, want := r.s.Message(), "right panel: tab shows twin; 1 more elsewhere: add @host"; got != want {
		t.Errorf("%q, want %q", got, want)
	}
	r.frame()
	r.keys("tab", "]")
	r.frame()
}

// Under an open prompt the tab bar offers neither tab nor ?, and its names stay where they are.
func TestTabBarWhileTyping(t *testing.T) {
	typing := false
	r := open(t, Options{Typing: func() bool { return typing }}).load()
	before, _ := r.v.Headline(58, 20)
	typing = true
	after, ok := r.v.Headline(58, 20)
	b, a := plain(before), plain(after)
	if !ok || !strings.Contains(b, "tab flips") || strings.Contains(a, "tab flips") || strings.Contains(a, "? keys") || !strings.HasPrefix(b, a) {
		t.Errorf("%q, then %q", b, a)
	}
}
