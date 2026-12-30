package twoup

import (
	"fmt"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// The panel line is true from every place the keyboard can be: each case presses the keys the line
// names and looks at what the panel then holds.
func TestFooterKeysDoWhatTheySay(t *testing.T) {
	line := func(r *rig, want string) {
		t.Helper()
		if got := r.v.Footer(100); !strings.Contains(got, want) {
			t.Fatalf("footer %q, want %q", got, want)
		}
		if !strings.Contains(r.frame(), want) {
			t.Fatalf("not on the screen: %q\n%s", want, r.frame())
		}
	}
	r := open(t, Options{}).load()
	r.s.Resize(160, 48)
	_ = r.frame()

	line(r, "RIGHT panel: ↑↓ then w")
	r.selectRow("fabric/brainstem")
	r.keys("w")
	if target(Watch, r.v) != local("brainstem") {
		t.Fatalf("w on the list: %v", target(Watch, r.v))
	}
	line(r, "LEFT panel: ↑↓ then enter")
	r.selectRow("fabric/conductor")
	r.keys("enter")
	if target(Work, r.v) != local("conductor") {
		t.Fatalf("enter on the list: %v", target(Work, r.v))
	}
	line(r, "LEFT panel: f, ↑↓, enter")
	line(r, "RIGHT panel: w, then enter")
	before := target(Watch, r.v)
	r.keys("w", "down", "enter")
	if target(Watch, r.v) == before {
		t.Fatalf("the picker did not change the right panel: %v, %q", before, r.s.Message())
	}
	r.keys("f")
	if !r.v.listShown() {
		t.Fatal("f did not bring the list back")
	}
	r.keys("tab")
	line(r, "LEFT panel: tab, ↑↓, enter")
}

// The empty panel's tip works from both panels.
func TestEmptyPanelTip(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(160, 48)
	if f := r.frame(); !strings.Contains(f, "Tip: w puts the highlighted row here") {
		t.Fatalf("no tip:\n%s", f)
	}
	r.keys("tab", "w", "enter")
	if _, ok := r.v.sides[Watch].Target(); !ok {
		t.Fatalf("w, enter from the empty panel filled nothing: %q", r.s.Message())
	}
}

func TestFooterFits(t *testing.T) {
	r := open(t, Options{}).load()
	for _, w := range []int{40, 58, 80, 100, 160} {
		if got := r.v.Footer(w); table.Width(got) > w || !strings.Contains(got, "panel") {
			t.Errorf("%d: %q (%d cells)", w, got, table.Width(got))
		}
	}
}

// `?` starts with how to switch panels.
func TestHelpStartsWithPanels(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(80, 24)
	r.keys("?")
	first, _, _ := strings.Cut(r.s.Top().View(80, 18), "\n")
	if first != "HOW TO SWITCH PANELS" {
		t.Fatalf("first line %q", first)
	}
	for _, l := range r.v.HelpLead() {
		if table.Width(l) > 80 {
			t.Errorf("%d cells: %q", table.Width(l), l)
		}
	}
}

// The words follow the layout and the sides: no `x` that would only refuse, no "left" when stacked.
func TestPanelWordsAreTrue(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(160, 48)
	f := r.frame()
	if strings.Contains(r.v.Footer(200), "x swap") || strings.Contains(f, "<x>") {
		t.Errorf("x is offered with the list on the left:\n%s", f)
	}
	if !strings.Contains(strings.Join(r.v.HelpLead(), "\n"), "  left panel    in") {
		t.Errorf("side by side:\n%s", strings.Join(r.v.HelpLead(), "\n"))
	}
	r.s.Resize(80, 24)
	f = r.frame()
	for _, want := range []string{"<enter>", "<w>", "<tab>", "<?> more"} {
		if !strings.Contains(f, want) {
			t.Errorf("no %s at 80x24:\n%s", want, f)
		}
	}
	lead := strings.Join(r.v.HelpLead(), "\n")
	if !strings.Contains(lead, "  top panel     in") || !strings.Contains(lead, "  bottom panel  in") || strings.Contains(lead, "right panel") {
		t.Errorf("stacked:\n%s", lead)
	}
	two := screen8(t)
	two.s.Resize(160, 48)
	two.frame()
	if !strings.Contains(two.v.Footer(200), "x swap") {
		t.Errorf("two sessions and no x: %q", two.v.Footer(200))
	}
}

// The first view is "home" on the screen; its older names still go there.
func TestHomeIsCalledHome(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(80, 24)
	line := func(n int) string { return strings.TrimSpace(strings.Split(r.frame(), "\n")[n]) }
	if line(3) != "home" {
		t.Fatalf("crumb %q", line(3))
	}
	for _, name := range []string{Name, OldName, Alias} {
		r.s.Jump("fleet")
		if !strings.HasPrefix(line(3), "home > fleet  12 sessions ") {
			t.Fatalf("crumb %q", line(3))
		}
		r.s.Jump(name)
		if len(r.s.Stack()) != 1 {
			t.Fatalf(":%s left %d views", name, len(r.s.Stack()))
		}
	}
	r.keys(":")
	if p := line(22); !strings.Contains(p, "home") || strings.Contains(p, "twoup") {
		t.Fatalf("palette %q", p)
	}
	r.keys("t")
	if p := line(22); strings.Contains(p, "twoup") {
		t.Fatalf("the old name is offered: %q", p)
	}
}

// Home's panel line takes the hints' place on a small terminal: / and : move to the breadcrumb line.
func TestSmallHomeStillShowsFilterAndCommands(t *testing.T) {
	r := open(t, Options{}).load()
	for _, c := range []struct {
		w, h, line int
		want       string
	}{
		{58, 20, 1, "/ filter · : cmd"},
		{57, 24, 3, "/ filter · : cmd"},
		{80, 24, 3, "home"},
	} {
		r.s.Resize(c.w, c.h)
		got := strings.TrimRight(strings.Split(r.frame(), "\n")[c.line], " ")
		if !strings.HasPrefix(got, "home") || !strings.HasSuffix(got, c.want) {
			t.Errorf("%dx%d: %q, want the end %q", c.w, c.h, got, c.want)
		}
	}
}

// Each side keeps its own filter: esc on the right one does not clear or hide the list's.
func TestFilterBelongsToItsSide(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(160, 48)
	r.selectRow("fabric/brainstem")
	r.keys("w", "/", "b", "r", "a", "i", "n", "enter")
	if f := r.frame(); !strings.Contains(f, "session list /brain · ") {
		t.Fatalf("the title does not say it is filtered:\n%s", f)
	} else if !strings.Contains(f, "<esc> clear filter") {
		t.Fatalf("nothing says what esc does:\n%s", f)
	}
	all := r.v.Fleet().Table().Total()
	r.keys("tab")
	if got := r.v.FilterText(); got != "" {
		t.Fatalf("the right side took the list's filter %q", got)
	}
	if f := r.frame(); strings.Contains(f, "clear filter") {
		t.Fatalf("esc does not clear the other side's filter:\n%s", f)
	}
	r.keys("esc")
	if f := r.frame(); !strings.Contains(f, "session list /brain · ") {
		t.Fatalf("unfocused, the list is filtered with no sign:\n%s", f)
	}
	r.keys("tab", "esc")
	if n := r.v.Fleet().Table().Len(); r.v.FilterText() != "" || n != all {
		t.Fatalf("esc on the list: filter %q, %d of %d rows", r.v.FilterText(), n, all)
	}
}

// A host digit hides rows too, and the title says so whichever side has the keyboard.
func TestTitleSaysThePickedHost(t *testing.T) {
	r := open(t, Options{Favourites: []string{"maple"}}).load()
	r.s.Resize(160, 48)
	r.keys("1")
	tab := r.v.Fleet().Table()
	want := fmt.Sprintf("session list on maple · %d of %d", tab.Len(), tab.Total())
	if f := r.frame(); tab.Len() == tab.Total() || !strings.Contains(f, want) {
		t.Fatalf("no %q:\n%s", want, f)
	}
	r.keys("tab")
	if f := r.frame(); !strings.Contains(f, want) {
		t.Fatalf("unfocused, no %q:\n%s", want, f)
	}
	r.keys("tab", "0")
	if f := r.frame(); strings.Contains(f, "session list on ") {
		t.Fatalf("0 left the host in the title:\n%s", f)
	}
}

// The empty panel has nothing to filter, so `/` is neither offered nor opened there.
func TestNoFilterOnTheEmptyPanel(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(160, 48)
	if f := r.frame(); !strings.Contains(f, "</> filter") {
		t.Fatalf("the list offers no filter:\n%s", f)
	}
	r.keys("tab")
	if f := r.frame(); strings.Contains(f, "</> filter") {
		t.Fatalf("the empty panel offers a filter:\n%s", f)
	}
	r.keys("/", "z")
	if r.s.Input() != "" {
		t.Fatalf("/ opened on the empty panel: %q", r.s.Input())
	}
}

func TestTheListHasOneName(t *testing.T) {
	r := open(t, Options{}).load()
	if f := r.frame(); !strings.Contains(f, "┌► session list ─") || strings.Contains(f, " fleet ─") {
		t.Errorf("title:\n%s", f)
	}
	if bar, _ := r.v.Headline(58, 20); !strings.Contains(plain(bar), "[session list] │ ◉ nothing") {
		t.Errorf("tab bar %q", plain(bar))
	}
	r.keys("home", "up")
	if got := r.s.Message(); got != "session list: first row" {
		t.Errorf("%q", got)
	}
}

func TestMessagesNameThePanel(t *testing.T) {
	r := open(t, Options{}).load()
	for _, c := range []struct {
		w, h int
		name string
	}{{58, 20, "first"}, {80, 24, "top"}, {160, 48, "left"}} {
		r.s.Resize(c.w, c.h)
		r.frame()
		r.keys("x")
		if got := r.s.Message(); got != "x: the session list stays in the "+c.name+" panel" {
			t.Errorf("%d: %q", c.w, got)
		}
	}
	r.selectRow("fabric/brainstem")
	r.keys("enter")
	r.v.Watch(r.s, local("brainstem"), "fabric/brainstem")
	if got := r.s.Message(); got != "fabric/brainstem is in the left panel" {
		t.Errorf("%q", got)
	}
}

// `?` says which panel a key fills, by the name the panel has as they lie now. So do the chips.
func TestHelpSaysWhichPanel(t *testing.T) {
	r := open(t, Options{}).load()
	for _, c := range []struct {
		w, h        int
		work, watch string
	}{{58, 20, "first", "second"}, {80, 24, "top", "bottom"}, {160, 48, "left", "right"}} {
		r.s.Resize(c.w, c.h)
		for _, view := range []string{Name, "fleet"} {
			r.s.Jump(Name)
			r.frame()
			r.s.Jump(view)
			if f := r.frame(); c.h >= 24 && (!strings.Contains(f, "<enter> "+c.work+" panel") || !strings.Contains(f, "<w> "+c.watch+" panel")) {
				t.Errorf("%d %s: the chips do not name the panels:\n%s", c.w, view, f)
			}
			r.keys("?")
			got := r.s.Top().View(200, 200)
			for _, want := range []string{"  enter      show in the " + c.work + " panel", "  w          show in the " + c.watch + " panel"} {
				if !strings.Contains(got, want) {
					t.Errorf("%d %s: no %q:\n%s", c.w, view, want, got)
				}
			}
			r.keys("esc")
		}
	}
}

func TestSmallWindowSaysWhatToDo(t *testing.T) {
	for _, c := range []struct {
		w, h int
		want string
	}{
		{40, 9, "make this window larger: eye needs 40x10"},
		{23, 2, "make this window larger\neye needs 40x10"},
		{18, 5, "make it larger:\neye needs 40x10"},
		{30, 1, "eye needs 40x10"},
		{12, 5, "need 40x10"},
		{8, 3, "40x10"},
		{4, 1, "40x…"},
	} {
		if got := tooSmallText(c.w, c.h); got != c.want {
			t.Errorf("%dx%d: %q", c.w, c.h, got)
		}
	}
}

// Home is not drawn under a list, and `?` there names the panels as they lie now all the same.
func TestHelpNamesPanelsAfterAResize(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(160, 48)
	r.frame()
	r.s.Jump("fleet")
	r.s.Resize(80, 24)
	r.frame()
	r.keys("?")
	if got := r.s.Top().View(200, 200); !strings.Contains(got, "  enter      show in the top panel") {
		t.Error(got)
	}
	r.s.Resize(160, 48)
	r.frame()
	if got := r.s.Top().View(200, 200); !strings.Contains(got, "  enter      show in the left panel") {
		t.Errorf("? open while it grew:\n%s", got)
	}
}

func TestListsNameThePanels(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Jump("fleet")
	for _, c := range []struct {
		w, h int
		want string
	}{
		{58, 24, "FIRST panel: ↑↓ then enter · SECOND panel: ↑↓ then w"},
		{80, 24, "TOP panel: ↑↓ then enter · BOTTOM panel: ↑↓ then w"},
		{160, 48, "LEFT panel: ↑↓ then enter · RIGHT panel: ↑↓ then w"},
	} {
		r.s.Resize(c.w, c.h)
		if got := strings.Split(r.frame(), "\n")[c.h-2]; got != c.want {
			t.Errorf("%dx%d: %q", c.w, c.h, got)
		}
	}
}

// Home's `?` explains the state marks where home draws them: in the list, on a panel's header line and
// in the tab bar.
func TestHomeHelpExplainsTheMarks(t *testing.T) {
	const marks = "marks: ● working or waiting"
	r := open(t, Options{}).load()
	r.keys("?")
	if f := r.frame(); !strings.Contains(f, marks) || !strings.Contains(f, "< 100 cols: stacked") || strings.Contains(f, "page 1 of") {
		t.Errorf("the list:\n%s", f)
	}
	r = screen8(t)
	r.keys("?")
	if f := r.frame(); !strings.Contains(f, marks) {
		t.Errorf("two sessions side by side draw marks too:\n%s", f)
	}
	r.s.Resize(58, 20)
	if f := r.frame(); !strings.Contains(f, marks) {
		t.Errorf("the tab bar:\n%s", f)
	}
}

// `]` has a chip only while there is a watch list; the key and its `?` line are always there.
func TestNextWatchedChipNeedsAWatchList(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(160, 48)
	chip := func(want bool) {
		t.Helper()
		for range 2 { // a refresh changes nothing
			if f := r.frame(); strings.Contains(f, "<]> next watched") != want {
				t.Fatalf("chip shown: %v\n%s", !want, f)
			}
			r.load()
		}
	}
	chip(false)
	r.keys("?")
	if f := r.frame(); !strings.Contains(f, "next watched") {
		t.Fatalf("not in ?:\n%s", f)
	}
	r.keys("esc", "]")
	if !strings.Contains(r.s.Message(), "watch list is empty") {
		t.Fatalf("] says %q", r.s.Message())
	}
	r.v.SetWatchList([]stemd.Target{local("brainstem")})
	chip(true)
	r.v.SetWatchList(nil)
	chip(false)
}

// The chips take the panels' new names in the first frame after a change, and tab keeps w's.
func TestChipsFollowThePanels(t *testing.T) {
	r := open(t, Options{}).load()
	want := func(step string, chips ...string) {
		t.Helper()
		f := r.frame()
		for _, c := range chips {
			if !strings.Contains(f, c) {
				t.Errorf("%s: no %q:\n%s", step, c, f)
			}
		}
	}
	r.s.Resize(160, 48)
	want("list", "<enter> left panel", "<w> right panel")
	r.keys("tab")
	want("other panel", "<w> right panel")
	r.keys("tab", "|")
	want("stacked", "<enter> top panel", "<w> bottom panel")
	r.keys("|")
	r.s.Resize(80, 24)
	want("smaller", "<enter> top panel", "<w> bottom panel")
}

// `?` says where d, s and t do what: in the right panel they only move the keyboard, as tab does.
func TestHelpSaysWhereKeysWork(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(160, 48)
	r.selectRow("fabric/brainstem")
	r.keys("w", "tab", "?")
	got := r.s.Top().View(200, 200)
	for _, want := range []string{"d  details (in the session list)", "  d          " + ReadOnlyLabel,
		"  s          " + ReadOnlyLabel, "  t          " + ReadOnlyLabel} {
		if !strings.Contains(got, want) {
			t.Errorf("no %q:\n%s", want, got)
		}
	}
	r.keys("esc")
	for _, c := range []string{"d", "s", "t"} {
		r.keys(c)
		if r.v.Focused() != Work || len(r.s.Stack()) != 1 {
			t.Fatalf("%s is not the same as tab", c)
		}
		r.keys("tab")
	}
	r.keys("tab")
	r.selectRow("fabric/conductor")
	r.keys("enter")
	for _, k := range r.v.Keys() {
		if k.Chord == "d" || k.Chord == "s" || k.Chord == "t" {
			t.Errorf("%s is listed in the left panel's mirror", k.Chord)
		}
	}
}
