package fleet

import (
	"context"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/navtest"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

var sgr = regexp.MustCompile("\x1b\\[[0-9;]*m")

func demo(t testing.TB) Data {
	t.Helper()
	c := stemd.New(stemd.NewFake(fakestemd.Demo()), stemd.Options{})
	t.Cleanup(c.Close)
	d, err := Load(context.Background(), c)
	if err != nil {
		t.Fatal(err)
	}
	return d
}

// home stands in for the two-up at the root of the stack.
type home struct{}

func (home) Init()                {}
func (home) Update(any)           {}
func (home) View(int, int) string { return "" }
func (home) Keys() []shell.Key    { return nil }
func (home) Title() string        { return "twoup" }
func (home) Crumb() string        { return "twoup" }

// launch is a shell with `:fleet` on top, loaded with d.
func launch(t testing.TB, d Data, favs ...string) (*shell.Shell, *View) {
	t.Helper()
	latest = nil
	reg := shell.NewRegistry()
	reg.Register("twoup", nil, func(string) (shell.View, error) { return home{}, nil })
	Register(reg)
	s, err := shell.New(shell.Options{Registry: reg, Favourites: favs})
	if err != nil {
		t.Fatal(err)
	}
	s.Resize(160, 48)
	s.Jump("fleet")
	s.Handle(d)
	s.Handle(shell.ContextMsg{Host: "fabric", Stemd: "fabric", Healthy: true, Asks: 3})
	s.Handle(shell.StatusMsg{Conn: "stemd fabric ✓", Counts: "12 sessions · 3 asks"})
	return s, s.Top().(*View)
}

func screen(s *shell.Shell) string { w, h := s.Size(); return sgr.ReplaceAllString(s.Render(w, h), "") }

func names(v *View) []string {
	var out []string
	for _, r := range v.tab.Visible() {
		out = append(out, r.Cells[colSession])
	}
	return out
}

func cellsOf(t *testing.T, v *View, name string) []string {
	t.Helper()
	for _, r := range v.tab.Visible() {
		if r.Cells[colSession] == name {
			return r.Cells
		}
	}
	t.Fatalf("no row %q in %v", name, names(v))
	return nil
}

// dialogged is the demo with daisy stopped on a permission dialog: the spike's demo has none.
func dialogged(t testing.TB) Data {
	d := demo(t)
	for i := range d.Fleet.Agents {
		if d.Fleet.Agents[i].Session == "daisy" {
			d.Fleet.Agents[i].Pane = "dialog"
		}
	}
	return d
}

func TestStatesAndColumns(t *testing.T) {
	_, v := launch(t, demo(t))
	for name, want := range map[string][]string{
		"conductor": {"● waiting", "2s", "82k"},
		"brainstem": {"● working", "2s", "126k"},
		"daisy":     {"◐ waiting", "2m", "56k"},
		"kit-loop":  {"● waiting", "3h", "24k"},
		"demo-docs": {"⏸ limit", "1h", "-"},
		"demo-game": {"◐ waiting", "6m", "-"},
		"demo-mesh": {"✕ wedged 14m", "14m", "-"}, // stalled in the index: a runner's row
		"eye-dev":   {"● working", "1m", "-"},
	} {
		c := cellsOf(t, v, name)
		if got := []string{c[colState], c[colAge], c[colCtx]}; !slices.Equal(got, want) {
			t.Errorf("%s: %q, want %q", name, got, want)
		}
	}
	if got := names(v)[0]; got != "conductor" {
		t.Errorf("the pinned group is not first: %v", names(v))
	}
	_, v = launch(t, dialogged(t))
	if got := cellsOf(t, v, "daisy")[colState]; got != "! needs you" {
		t.Errorf("daisy on a dialog: %q", got)
	}
}

func TestSortsAllGroupAndDigits(t *testing.T) {
	d := dialogged(t)
	d.Index.Sessions = append(d.Index.Sessions, stemd.IndexEntry{Name: "demo-old", Runner: "fabric", Live: "unconfirmed-gone", Project: "demo-lab"},
		stemd.IndexEntry{Name: "demo-nap", Runner: "maple", Live: "live", Project: "demo-sleep", State: "idle"})
	d.Index.Snoozed = []stemd.Name{"demo-sleep"}
	s, v := launch(t, d, "greenhouse", "maple")
	if slices.Contains(names(v), "demo-old") || slices.Contains(names(v), "demo-nap") {
		t.Fatalf("defaults show a dead or snoozed row: %v", names(v))
	}
	s.Key("a")
	if cellsOf(t, v, "demo-old")[colState] != "○ not live" || cellsOf(t, v, "demo-nap")[colState] != "⏸ snoozed" {
		t.Fatalf("a: %v", names(v))
	}
	s.Key("a")

	f := screen(s)
	if !strings.Contains(f, "greenhouse (windows)") || strings.Contains(f, "HOST") {
		t.Fatalf("grouped:\n%s", f)
	}
	s.Key("g")
	if f = screen(s); strings.Contains(f, "greenhouse (windows)") || !strings.Contains(f, "HOST") {
		t.Fatalf("flat:\n%s", f)
	}
	s.Key("g")

	first := map[string]string{"shift+S": "daisy", "shift+N": "bosun", "shift+C": "kit-loop", "shift+A": "conductor", "shift+H": "conductor"}
	for chord, want := range first {
		s.Key(chord)
		if got := names(v)[0]; got != want {
			t.Errorf("%s: first %q, want %q (%v)", chord, got, want, names(v))
		}
		s.Key("g") // back to the default order, grouped
		if letter, _ := v.tab.SortState(); letter != 0 || !v.grouped() {
			t.Fatalf("g after %s does not group again", chord)
		}
	}
	s.Key("shift+C")
	if c := cellsOf(t, v, names(v)[len(names(v))-1])[colCtx]; c != "-" {
		t.Errorf("shift+C ascending ends with %q, want -", c)
	}
	s.Key("g")

	s.Key("1")
	if got := names(v); !slices.Equal(got, []string{"demo-docs", "demo-game", "katra-n1"}) {
		t.Errorf("digit 1: %v", got)
	}
	s.Key("shift+N")
	s.Key("g")
	if v.tab.Host() != "greenhouse" {
		t.Errorf("g dropped the picked host")
	}
	s.Key("0")
	if len(names(v)) != 12 {
		t.Errorf("0: %v", names(v))
	}
}

func TestFilterForms(t *testing.T) {
	s, v := launch(t, demo(t))
	filter := func(text string) []string {
		s.Key("/")
		for range []rune(s.Input()) {
			s.Key("backspace")
		}
		for _, r := range text {
			s.Key(string(r))
		}
		s.Key("enter")
		return names(v)
	}
	if got := filter("^b"); !slices.Equal(got, []string{"bosun", "brainstem"}) {
		t.Errorf("regex: %v", got)
	}
	if got := filter("greenhouse"); len(got) != 3 {
		t.Errorf("host: %v", got)
	}
	if got := filter("galaxy"); !slices.Equal(got, []string{"brainstem"}) {
		t.Errorf("project: %v", got)
	}
	// brainstem's project, galaxy-brain, has a "-": the inverse drops it too.
	if got := filter("!-"); !slices.Equal(got, []string{"conductor", "bosun", "daisy"}) {
		t.Errorf("inverse: %v", got)
	}
	if got := filter("demo("); len(got) != 0 || !strings.Contains(screen(s), "no sessions match /demo(") {
		t.Errorf("literal: %v", got)
	}
}

type spy struct{ calls []string }

func (s *spy) note(verb string, t stemd.Target) {
	s.calls = append(s.calls, verb+" "+string(t.Host)+"|"+string(t.Session))
}
func (s *spy) Focus(_ shell.Ctx, t stemd.Target, _ string)  { s.note("focus", t) }
func (s *spy) Watch(_ shell.Ctx, t stemd.Target, _ string)  { s.note("watch", t) }
func (s *spy) Detail(_ shell.Ctx, t stemd.Target, _ string) { s.note("detail", t) }

func TestRowVerbs(t *testing.T) {
	a := &spy{}
	DefaultActions = a
	defer func() { DefaultActions = nil }()
	s, v := launch(t, demo(t))
	s.Key("enter")
	v.tab.Select("greenhouse/katra-n1")
	s.Key("w")
	s.Key("d")
	want := []string{"focus |conductor", "watch greenhouse|katra-n1", "detail greenhouse|katra-n1"}
	if !slices.Equal(a.calls, want) {
		t.Errorf("%q, want %q", a.calls, want)
	}
	for chord, why := range map[string]string{"s": "read-only build", "t": "read-only build", "l": "not built yet"} {
		if chord == "s" && ReadOnlyBuild {
			continue // the readonly build lists no `s` at all
		}
		s.Key(chord)
		if !strings.Contains(s.Message(), why) {
			t.Errorf("%s: %q", chord, s.Message())
		}
	}
	if len(a.calls) != 3 {
		t.Errorf("a dimmed verb acted: %q", a.calls)
	}
}

func TestSelectionFollowsItsRow(t *testing.T) {
	d := demo(t)
	s, v := launch(t, d)
	v.tab.Select("fabric/bosun")
	d.Fleet.Agents = append([]stemd.FleetRow{{Session: "aaa", Pane: "working"}}, d.Fleet.Agents...)
	s.Handle(d)
	if _, key, _ := v.Selected(); key != "fabric/bosun" {
		t.Errorf("selected %q", key)
	}
}

func TestPartialFleet(t *testing.T) {
	f := fakestemd.Demo()
	f.Fail("/api/sessions-index", 404, "not-found")
	c := stemd.New(stemd.NewFake(f), stemd.Options{})
	t.Cleanup(c.Close)
	d, err := Load(context.Background(), c)
	if err != nil || !d.NoIndex {
		t.Fatalf("NoIndex %v, err %v", d.NoIndex, err)
	}
	s, v := launch(t, d)
	if !strings.Contains(screen(s), noIndexNote) || len(names(v)) != 12 {
		t.Fatalf("%v\n%s", names(v), screen(s))
	}
	if doc := Document(d, false); doc.Source != "fleet+federation" || len(doc.Rows) != 12 || len(doc.Untracked) != 0 {
		t.Errorf("%+v", doc)
	}
}

// unindexed is the demo as a door with no sessions index and no context figures serves it.
func unindexed(t testing.TB) Data {
	d := demo(t)
	d.Index, d.NoIndex = nil, true
	for i := range d.Fleet.Agents {
		d.Fleet.Agents[i].CtxTokens = stemd.Opt[int]{}
	}
	return d
}

func TestMissingIndexIsAFootnote(t *testing.T) {
	v := New(Options{})
	v.Update(unindexed(t))
	v.tab.Select("maple/gb-lanes-lead") // the last row
	for _, c := range [][2]int{{56, 14}, {78, 7}, {48, 22}, {78, 40}, {160, 42}} {
		f := sgr.ReplaceAllString(v.View(c[0], c[1]), "")
		l := strings.Split(f, "\n")
		if len(l) != c[1] || l[len(l)-1] != noIndexNote || strings.Contains(f, "/api/") || !strings.Contains(f, "gb-lanes-lead") {
			t.Errorf("%v:\n%s", c, f)
		}
	}
	if strings.Contains(v.View(48, 2), "note:") {
		t.Error("two lines are for sessions")
	}
	if out := Text(unindexed(t), false); !strings.HasPrefix(out, noIndexLine) || !strings.Contains(out, "CTX") {
		t.Errorf("the printed table changed:\n%s", out)
	}
	v = New(Options{})
	v.Update(demo(t))
	if strings.Contains(v.View(78, 40), "note:") {
		t.Error("a note with the index read")
	}
}

func TestBlankColumnsAreLeftOut(t *testing.T) {
	v := New(Options{})
	head := func(w int) string { return strings.Split(sgr.ReplaceAllString(v.View(w, 22), ""), "\n")[0] }
	want := func(step string, w int, ctx, project bool) {
		t.Helper()
		if h := head(w); strings.Contains(h, "CTX") != ctx || strings.Contains(h, "PROJECT") != project {
			t.Errorf("%s: %q", step, h)
		}
	}
	want("before the first read", 160, true, true)
	v.Update(unindexed(t))
	want("no value", 160, false, false)
	if h := head(48); !strings.Contains(h, "AGE") {
		t.Errorf("48 cells: %q", h)
	}
	v.tab.Sort('C')
	want("sorted by it", 160, true, false)
	v.toggleGroup()
	want("grouped again", 160, false, false)
	v.Update(demo(t))
	want("values came", 160, true, true)
	v.Update(unindexed(t))
	want("and went", 160, true, true)
}

func TestUnionRule(t *testing.T) {
	d := demo(t)
	d.Fleet.Agents = append(d.Fleet.Agents,
		stemd.FleetRow{Session: "hand-live", Pane: "working"},
		stemd.FleetRow{Session: "hand-dead", Pane: "dead"})
	s, v := launch(t, d)
	if !strings.Contains(screen(s), "hand-live untracked") || slices.Contains(names(v), "hand-dead") {
		t.Fatalf("%v\n%s", names(v), screen(s))
	}
	for _, all := range []bool{false, true} {
		doc := Document(d, all)
		if len(doc.Untracked) != 1 || doc.Untracked[0].Name != "hand-live" {
			t.Errorf("all %v: untracked %+v", all, doc.Untracked)
		}
		for _, r := range doc.Rows {
			if strings.HasPrefix(r.Name, "hand-") {
				t.Errorf("all %v: %q is in rows", all, r.Name)
			}
		}
	}
}

func TestHostileName(t *testing.T) {
	d := demo(t)
	d.Fleet.Agents = append(d.Fleet.Agents, stemd.FleetRow{Session: "bad\x1b[2J‮x", Pane: "working"})
	s, v := launch(t, d)
	cellsOf(t, v, "bad?[2J?x")
	w, h := s.Size()
	for _, text := range []string{s.Render(w, h), Text(d, false), v.View(80, 8)} {
		if !strings.Contains(text, "bad?[2J?x") || strings.Contains(text, "‮") || strings.Contains(text, "\x1b[2J") {
			t.Errorf("not sanitised: %q", text)
		}
	}
}

func TestNoAccess(t *testing.T) {
	d := demo(t)
	for i := range d.Federation.Runners {
		if d.Federation.Runners[i].Runner == "maple" {
			d.Federation.Runners[i].Reachable, d.Federation.Runners[i].Error = false, "no grant for this host"
		}
	}
	s, _ := launch(t, d)
	if f := screen(s); !strings.Contains(f, "gb-lanes-lead (no access)") || !strings.Contains(f, "no access: no grant for this host") {
		t.Fatal(f)
	}
}

func TestHostCommand(t *testing.T) {
	d := demo(t)
	s, _ := launch(t, d)
	Seed(d)
	s.Jump("host maple")
	if v := s.Top().(*View); v.Crumb() != "host maple" || len(names(v)) != 3 {
		t.Fatalf("%q %v", v.Crumb(), names(v))
	}
	s.Jump("host nowhere")
	if !strings.Contains(s.Message(), "no host") {
		t.Errorf("%q", s.Message())
	}
	s.Jump("f")
	if v := s.Top().(*View); v.Crumb() != "fleet" || len(names(v)) != 12 {
		t.Errorf(":f: %q %v", v.Crumb(), names(v))
	}
}

func TestCompact(t *testing.T) {
	_, v := launch(t, demo(t))
	out := sgr.ReplaceAllString(v.View(80, CompactUnder-1), "")
	lines := strings.Split(out, "\n")
	if len(lines) != 5 || !strings.HasPrefix(lines[2], "greenhouse (windows)") || !strings.Contains(lines[2], "demo-game") {
		t.Fatalf("compact:\n%s", out)
	}
	v.tab.Select("fabric/kit-loop")
	if out = sgr.ReplaceAllString(v.View(60, 6), ""); !strings.Contains(out, "● kit-loop") {
		t.Errorf("the selected session is off the line:\n%s", out)
	}
	for _, l := range strings.Split(out, "\n") {
		if len([]rune(l)) > 60 {
			t.Errorf("too wide: %q", l)
		}
	}
}

// A session with an open ask is never what "+N" hides. Four lines are one per host: none to spare.
func TestCompactAsksFirst(t *testing.T) {
	_, v := launch(t, demo(t))
	v.tab.Select("fabric/conductor")
	out := strings.Split(sgr.ReplaceAllString(v.View(78, 4), ""), "\n")
	if !strings.Contains(out[0], "  ● conductor 82k  ● bosun 110k  ◐ daisy 1 ask  +2") {
		t.Errorf("fabric: %q", out[0])
	}
}

// A needs-you session takes the last place from one that only has an ask.
func TestCompactNeedsYouBeforeAsks(t *testing.T) {
	d := demo(t)
	d.Index.Sessions = append(d.Index.Sessions, stemd.IndexEntry{Name: "zz", Runner: "fabric", Live: "live"})
	d.Fleet.Agents = append(d.Fleet.Agents, stemd.FleetRow{Session: "zz", Pane: "dialog"})
	_, v := launch(t, d)
	out := strings.Split(sgr.ReplaceAllString(v.View(36, 4), ""), "\n") // room for one of the two
	if !strings.HasSuffix(out[0], "  ! zz  +5") {
		t.Errorf("fabric: %q", out[0])
	}
}

// A needs-you session at the end of a long host line is on the compact line, drawn where the arrow
// keys find it, and "+N" counts the rest.
func TestCompactKeepsNeedsYou(t *testing.T) {
	d := dialogged(t)
	d.Index.Sessions = append(d.Index.Sessions, stemd.IndexEntry{Name: "zz", Runner: "fabric", Live: "live"})
	d.Fleet.Agents = append(d.Fleet.Agents, stemd.FleetRow{Session: "zz", Pane: "dialog"})
	_, v := launch(t, d)
	fabric := func(w int) string {
		out := sgr.ReplaceAllString(v.View(w, 4), "")
		for _, l := range strings.Split(out, "\n") {
			if len([]rune(l)) > w {
				t.Errorf("%d: too wide: %q", w, l)
			}
		}
		return strings.Split(out, "\n")[0]
	}
	for w, want := range map[int]string{
		40:  "  ! daisy  ! zz  +4",
		80:  "  ● conductor 82k  ● bosun 110k  ! daisy  ! zz  +2",
		100: "  ● conductor 82k  ● bosun 110k  ● brainstem 126k  ! daisy  ● kit-loop 24k  ! zz",
	} {
		if got := fabric(w); !strings.HasSuffix(got, want) {
			t.Errorf("%d: %q, want the end %q", w, got, want)
		}
	}
	// The selected session is kept while every needs-you one still fits, and never in place of one.
	v.tab.Select("fabric/kit-loop")
	if got := fabric(80); !strings.HasSuffix(got, "  ! daisy  ● kit-loop 24k  ! zz  +2") {
		t.Errorf("80, kit-loop selected: %q", got)
	}
	if got := fabric(40); !strings.HasSuffix(got, "! daisy  ! zz  +4") {
		t.Errorf("40, kit-loop selected: %q", got)
	}
}

// The golden frames are typed from spike screens 1 (the sessions box) and 6 (the fleet box).
func TestGolden(t *testing.T) {
	d := demo(t)
	for _, size := range []golden.Size{golden.Sizes[0], golden.Sizes[2]} {
		s, v := launch(t, d)
		v.tab.Select("fabric/brainstem") // the spike's selected row
		frame := golden.Frame(s, size.W, size.H)
		golden.Assert(t, goldenName("fleet_"+size.String()), frame)
	}
	_, v := launch(t, d)
	v.tab.Select("fabric/brainstem")
	golden.Assert(t, "compact_80x8", golden.Frame(model{v}, 80, 8))
}

// model pads the view's body to the frame's height, as the shell does.
type model struct{ v *View }

func (m model) Render(w, h int) string {
	out := m.v.View(w, h)
	return out + strings.Repeat("\n", h-1-strings.Count(out, "\n"))
}

func TestA9Fleet(t *testing.T) {
	d := demo(t)
	latest = nil
	with := func(mutate func(a []stemd.FleetRow) []stemd.FleetRow) Data {
		c := *d.Fleet
		c.Agents = mutate(slices.Clone(c.Agents))
		n := d
		n.Fleet = &c
		return n
	}
	added := func(a []stemd.FleetRow) []stemd.FleetRow {
		return append(a, stemd.FleetRow{Session: "aaa-new", Pane: "working"}, stemd.FleetRow{Session: "bbb-new", Pane: "working"})
	}
	navtest.Run(t, navtest.Subject{
		Name: "fleet", Aliases: []string{"f", "sessions"}, Setup: []any{d},
		Churn: [][]any{
			{with(added)},
			{d},
			{with(func(a []stemd.FleetRow) []stemd.FleetRow {
				for i := range a {
					if a[i].Session == "daisy" {
						a[i].Pinned = true
					}
				}
				return a
			})},
		},
	})
}

// Neither form of the list says "no sessions" when it only does not show them.
func TestEmptyListSaysWhy(t *testing.T) {
	for _, h := range []int{8, 30} {
		if f := sgr.ReplaceAllString(New(Options{}).View(58, h), ""); !strings.Contains(f, "sessions: waiting for stemd") || strings.Contains(f, "no sessions") {
			t.Errorf("unread at height %d:\n%s", h, f)
		}
		d := demo(t)
		index := *d.Index
		index.Sessions = append(slices.Clone(index.Sessions), stemd.IndexEntry{Name: "demo-old", Runner: "fabric", Live: "unconfirmed-gone"})
		d.Index = &index
		v := New(Options{})
		v.Update(d)
		v.tab.SetFilter(table.ParseFilter("demo-old"))
		f := sgr.ReplaceAllString(v.View(58, h), "")
		for _, want := range []string{"no sessions match /demo-old", "esc: clear filter · then a: 1 hidden"} {
			if !strings.Contains(f, want) {
				t.Errorf("height %d: no %q:\n%s", h, want, f)
			}
		}
		v.SetAway(true)
		if f := sgr.ReplaceAllString(v.View(58, h), ""); strings.Contains(f, "esc:") || !strings.Contains(f, "no sessions match") {
			t.Errorf("height %d, keyboard elsewhere:\n%s", h, f)
		}
	}
}

func TestCount(t *testing.T) {
	d := demo(t)
	index := *d.Index
	index.Sessions = append(slices.Clone(index.Sessions), stemd.IndexEntry{Name: "demo-old", Runner: "fabric", Live: "unconfirmed-gone"})
	d.Index = &index
	s, _ := launch(t, d, "fabric")
	want := func(step, count string) {
		t.Helper()
		if l := strings.Split(screen(s), "\n")[3]; !strings.HasPrefix(l, "twoup > fleet  "+count+" ─") {
			t.Errorf("%s: %q, want %q", step, l, count)
		}
	}
	want("at first", "12 sessions · a: 1 hidden")
	s.Key("a")
	want("all", "13 sessions")
	s.Key("a")
	s.Key("1")
	want("one host", "5 of 12 sessions · a: 1 hidden")
	s.Key("0")
	s.Key("/")
	for _, r := range "demo-old" {
		s.Key(shell.Chord(string(r)))
	}
	s.Key("enter")
	want("a hidden row", "0 of 12 sessions · a: 1 hidden")

	v := New(Options{})
	v.Update(Data{Index: d.Index})
	if _, _, ok := v.Count(); ok {
		t.Error("a count of a fleet read in part")
	}
}

// cutOff is d with a runner unreachable, its sessions known from the bus only, as stemd serves it.
func cutOff(d Data, host stemd.Name, why stemd.Text) Data {
	for i := range d.Federation.Runners {
		if r := &d.Federation.Runners[i]; r.Runner == host {
			r.Reachable, r.Error = false, why
			for j := range r.Sessions {
				r.Sessions[j].Live = false
			}
		}
	}
	return d
}

func TestUnreadHostIsNamed(t *testing.T) {
	const one = "sessions not read from maple (connection refused)"
	s, v := launch(t, cutOff(demo(t), "maple", "connection refused"))
	for _, c := range []struct{ w, h, crumb int }{{160, 48, 3}, {100, 30, 3}, {80, 24, 3}, {58, 20, 1}} {
		s.Resize(c.w, c.h)
		l := strings.Split(screen(s), "\n")
		if !strings.Contains(l[c.crumb], "fleet  9 sessions · a: 3 hidden") || strings.TrimRight(l[c.crumb+1], " ") != one {
			t.Errorf("%dx%d:\n%s", c.w, c.h, screen(s))
		}
	}
	if l := strings.Split(sgr.ReplaceAllString(v.View(80, 8), ""), "\n"); l[0] != one || !strings.HasPrefix(l[1], "fabric") {
		t.Errorf("compact: %q", l)
	}
	if strings.Contains(v.View(80, 2), "not read") {
		t.Error("two lines are for sessions")
	}
	s.Key("a")
	if f := screen(s); len(names(v)) != 12 || !strings.Contains(f, one) {
		t.Errorf("all:\n%s", f)
	}
	s.Handle(demo(t))
	if strings.Contains(screen(s), "not read from") {
		t.Error("still there after the host came back")
	}
}

func TestUnreadHostsFit(t *testing.T) {
	v := New(Options{})
	v.Update(cutOff(cutOff(demo(t), "maple", "connection refused"), "laptop", "timed out"))
	for w, want := range map[int]string{
		80: "sessions not read from laptop (timed out), maple (connection refused)",
		58: "sessions not read from laptop, maple · :runners says why",
		54: "sessions not read from 2 machines · :runners says why",
		52: "sessions not read from laptop, maple",
		34: "sessions not read from 2 machines",
	} {
		if got := strings.Split(sgr.ReplaceAllString(v.View(w, 20), ""), "\n")[0]; got != want {
			t.Errorf("%d: %q", w, got)
		}
	}
}

func TestUnreadHostView(t *testing.T) {
	d := cutOff(demo(t), "maple", "connection refused")
	for i := range d.Federation.Runners {
		if d.Federation.Runners[i].Runner == "maple" {
			d.Federation.Runners[i].Sessions = nil
		}
	}
	d.Index.Sessions = slices.DeleteFunc(d.Index.Sessions, func(e stemd.IndexEntry) bool { return e.Runner == "maple" })
	s, _ := launch(t, d)
	Seed(d)
	s.Jump("host maple")
	f := screen(s)
	for _, want := range []string{"sessions not read from maple", "no running session known on maple", "esc: back"} {
		if !strings.Contains(f, want) {
			t.Errorf("no %q:\n%s", want, f)
		}
	}
	if strings.Contains(f, "no sessions on") {
		t.Error("it claims to know")
	}
}

// With one host picked the line is about that host only, and the empty list does not claim to know.
func TestUnreadHostPicked(t *testing.T) {
	s, _ := launch(t, cutOff(demo(t), "maple", "connection refused"), "maple", "fabric")
	s.Key("1")
	if f := screen(s); !strings.Contains(f, "sessions not read from maple") || !strings.Contains(f, "no running session known on maple") || strings.Contains(f, "no sessions on") {
		t.Errorf("maple picked:\n%s", f)
	}
	s.Key("2")
	if f := screen(s); strings.Contains(f, "not read from") {
		t.Errorf("fabric picked:\n%s", f)
	}
}

// A runner paused or never granted is not named on every screen, but its own list says so.
func TestWithheldHostIsQuiet(t *testing.T) {
	d := cutOff(demo(t), "maple", "bearer not granted")
	for i := range d.Federation.Runners {
		if d.Federation.Runners[i].Runner == "maple" {
			d.Federation.Runners[i].Bearer = "withheld"
		}
	}
	s, _ := launch(t, d)
	if f := screen(s); strings.Contains(f, "not read from") {
		t.Errorf("the whole list:\n%s", f)
	}
	Seed(d)
	s.Jump("host maple")
	if f := screen(s); !strings.Contains(f, "sessions not read from maple (bearer not granted)") {
		t.Errorf(":host maple:\n%s", f)
	}
}

// Only a session that waits for him has its whole row in colour.
func TestNeedsYouColoursTheRow(t *testing.T) {
	s, _ := launch(t, dialogged(t))
	f, p := s.Render(160, 48), shell.DefaultSkin()
	found := false
	for _, l := range strings.Split(f, "\n") {
		if strings.Contains(l, "! needs you") && strings.Contains(l, "daisy") {
			found = true
			if want := p.Paint("warning", sgr.ReplaceAllString(l, "")); l != want {
				t.Errorf("needs you: %q, want %q", l, want)
			}
		}
	}
	if !found {
		t.Errorf("no row needs you:\n%q", f)
	}
	if want := p.Paint("error", "✕ wedged 14m") + "   demo-mesh"; !strings.Contains(f, want) {
		t.Errorf("no %q in:\n%q", want, f)
	}
}

// `0` and `a` were both called "all".
func TestHiddenHasItsOwnWord(t *testing.T) {
	s, _ := launch(t, demo(t), "fabric")
	if f := screen(s); !strings.Contains(f, "<a> hidden") || !strings.Contains(f, "<0> all hosts") {
		t.Error(f)
	}
}

// `?` on the list says what every state mark means, whole at each size, on one page where it was one.
func TestHelpExplainsTheMarks(t *testing.T) {
	all := strings.Join(Marks(), "\n")
	for _, state := range []string{stateNeedsYou, stateWedged, stateLimit, stateSnoozed, stateNotLive, stateUnknown, stateNotRead, "● working", "◐ waiting"} {
		mark, _, _ := strings.Cut(state, " ")
		if !strings.Contains(all, mark+" ") {
			t.Errorf("%q is not explained", mark)
		}
	}
	s, _ := launch(t, demo(t), "fabric", "greenhouse")
	s.Key("?")
	for _, sz := range [][2]int{{58, 20}, {80, 24}, {100, 30}, {160, 48}} {
		s.Resize(sz[0], sz[1])
		f := screen(s)
		for _, l := range Marks() {
			if !strings.Contains(f, l) {
				t.Errorf("%v: no %q:\n%s", sz, l, f)
			}
		}
		if sz[0] >= 100 && strings.Contains(f, "page 1 of") {
			t.Errorf("%v: more than one page:\n%s", sz, f)
		}
	}
}

// In half of a 100-column terminal the context is left out whole and the age is not cut.
func TestContextGivesWayToTheAge(t *testing.T) {
	v := New(Options{})
	v.Update(demo(t))
	head := func(w int) string { return strings.Split(sgr.ReplaceAllString(v.View(w, 22), ""), "\n")[0] }
	f := sgr.ReplaceAllString(v.View(48, 22), "")
	if h := head(48); strings.Contains(h, "CTX") || !strings.Contains(h, "AGE") || !strings.Contains(f, "✕ wedged 14m") {
		t.Errorf("48 cells:\n%s", f)
	}
	if h := head(51); !strings.Contains(h, "CTX") || !strings.Contains(h, "AGE") {
		t.Errorf("51 cells: %q", h)
	}
	v.tab.Sort('C')
	if cols, _ := v.drawn(48, false); !slices.Contains(cols, colCtx) {
		t.Error("sorted by it, the context stays")
	}
}

// Lines to spare show the sessions that "+N" would hide.
func TestCompactUsesSpareLines(t *testing.T) {
	_, v := launch(t, demo(t))
	const maple = "maple (darwin)        ✕ demo-mesh wedged 14m  ● gb-branch-lead"
	want := []string{
		"fabric                ● conductor 82k  ● bosun 110k  ● brainstem 126k",
		"                      ◐ daisy 1 ask  ● kit-loop 24k",
		"greenhouse (windows)  ⏸ demo-docs  ◐ demo-game 2 asks  ● katra-n1",
		"laptop                ● eye-dev",
		maple,
		"                      ● gb-lanes-lead",
	}
	draw := func(h int) []string { return strings.Split(sgr.ReplaceAllString(v.View(78, h), ""), "\n") }
	if got := draw(6); !slices.Equal(got, want) {
		t.Errorf("6 lines:\n%s", strings.Join(got, "\n"))
	}
	want = append(want[:4:4], maple+"  +1") // one line to spare: the first host has it
	if got := draw(5); !slices.Equal(got, want) {
		t.Errorf("5 lines:\n%s", strings.Join(got, "\n"))
	}
}

// The legend uses the list's own words for the mark of a live session.
func TestMarksNameTheLiveStates(t *testing.T) {
	all, seen := strings.Join(Marks(), "\n"), map[string]bool{}
	for _, r := range Rows(demo(t)) {
		word, ok := strings.CutPrefix(r.Cells[colState], "● ")
		if !ok || !r.Shown {
			continue
		}
		seen[word] = true
		if !strings.Contains(all, word) {
			t.Errorf("the list says %q, the marks do not:\n%s", word, all)
		}
	}
	if !seen["working"] || !seen["waiting"] {
		t.Errorf("the demo shows only %v", seen)
	}
}

// A machine's heading is bold in the terminal's own colour, with and without colours, in both forms.
func TestMachineHeadingsAreReadable(t *testing.T) {
	d := demo(t)
	for i := range d.Federation.Runners {
		if r := &d.Federation.Runners[i]; r.Runner == "maple" {
			r.Reachable, r.Error = false, "no grant for this host"
		}
	}
	for _, p := range []shell.Skin{shell.DefaultSkin(), shell.DefaultSkin().NoColor()} {
		v := New(Options{Painter: p})
		v.Update(d)
		lines := strings.Split(v.View(80, 30), "\n")
		for _, want := range []string{
			"\x1b[1mfabric\x1b[0m",
			"\x1b[1mmaple (darwin)\x1b[0m  no access: no grant for this host",
		} {
			if !slices.Contains(lines, want) {
				t.Errorf("no %q in:\n%q", want, lines)
			}
		}
		want := "\x1b[1m" + table.Pad("fabric", 20) + "\x1b[0m  "
		if got := v.View(80, 8); !strings.HasPrefix(got, want) {
			t.Errorf("compact: %q, want the start %q", got, want)
		}
		for _, l := range strings.Split(sgr.ReplaceAllString(v.View(30, 30), ""), "\n") {
			if table.Width(l) > 30 {
				t.Errorf("too wide: %q", l)
			}
		}
	}
}

// The last known sessions of a machine that was not read are not called ended.
func TestCutOffStateIsNotGuessed(t *testing.T) {
	_, v := launch(t, cutOff(demo(t), "maple", "connection refused"))
	v.all = true
	v.refill()
	if got := cellsOf(t, v, "demo-mesh")[colState]; got != stateNotRead {
		t.Errorf("%q", got)
	}
	d := demo(t)
	d.Index, d.NoIndex = nil, true // as through the door
	for i := range d.Federation.Runners {
		if r := &d.Federation.Runners[i]; r.Runner == "maple" {
			r.Sessions = append(r.Sessions,
				stemd.RemoteSession{Session: "bus-only", Runner: "maple", State: "working", Source: "bus"},
				stemd.RemoteSession{Session: "bus-ended", Runner: "maple", State: "session-ended", Source: "bus"},
				stemd.RemoteSession{Session: "stopped", Runner: "maple", State: "working", Source: "gbd+bus"})
		}
	}
	want := map[string]string{"bus-only": stateNotRead, "bus-ended": stateNotLive, "stopped": stateNotLive}
	for _, r := range Rows(d) {
		if w, ok := want[r.Cells[colSession]]; ok && r.Cells[colState] != w {
			t.Errorf("%s: %q, want %q", r.Key, r.Cells[colState], w)
		}
		delete(want, r.Cells[colSession])
	}
	if len(want) > 0 {
		t.Errorf("no row for %v", want)
	}
	if !stateLess(stateSnoozed, stateNotRead) || !stateLess(stateNotRead, stateNotLive) || !dimmed(stateNotRead) {
		t.Error("its place or its colour")
	}
}

// A state has a word only where it is certain: a pane's class, or a turn that runs or has ended.
func TestAWordOnlyWhereItIsCertain(t *testing.T) {
	rows := []struct{ name, by, state, want string }{
		{"far-dialog", "adapter", "dialog", stateNeedsYou},
		{"far-idle", "adapter", "idle", "● waiting"},
		{"far-working", "adapter", "working", "● working"},
		{"far-unread", "adapter", "unknown", stateUnknown},
		{"far-event", "", "dialog", stateUnknown},
		{"far-delegate", "", "delegate", "● working"},
		{"far-clear", "startup", "clear", stateUnknown},
		{"far-change", "stemd", "session-state", stateUnknown},
		{"far-recovered", "sweep", "recovered", stateUnknown},
		{"far-silent", "", "", stateUnknown},
	}
	for _, index := range []bool{true, false} {
		d := demo(t)
		if !index {
			d.Index, d.NoIndex = nil, true // as through the door
		}
		want := map[string]string{}
		for i := range d.Federation.Runners {
			r := &d.Federation.Runners[i]
			if r.Runner != "maple" {
				continue
			}
			for _, c := range rows {
				want[c.name] = c.want
				r.Sessions = append(r.Sessions, stemd.RemoteSession{Session: stemd.Name(c.name), Runner: "maple",
					Live: true, By: stemd.Name(c.by), State: stemd.Name(c.state)})
				if index {
					e := stemd.IndexEntry{Name: stemd.Name(c.name), Runner: "maple", Live: "live"}
					if c.by == "adapter" {
						e.Pane = stemd.Name(c.state)
					}
					d.Index.Sessions = append(d.Index.Sessions, e)
				}
			}
		}
		for _, r := range Rows(d) {
			name := r.Cells[colSession]
			if w, ok := want[name]; ok && r.Cells[colState] != w {
				t.Errorf("index %v: %s: %q, want %q", index, name, r.Cells[colState], w)
			}
			delete(want, name)
		}
		if len(want) > 0 {
			t.Errorf("index %v: no row for %v", index, want)
		}
	}
}

// A session whose state nobody knows has no green mark, with and without colours; it is not dim, and an
// open ask keeps its mark.
func TestUnknownIsNotGreen(t *testing.T) {
	d := unindexed(t)
	for i := range d.Federation.Runners {
		ss := d.Federation.Runners[i].Sessions
		for j := range ss {
			if ss[j].Session == "gb-lanes-lead" || ss[j].Session == "demo-game" {
				ss[j].State = "clear"
			}
		}
	}
	for _, p := range []shell.Skin{shell.DefaultSkin(), shell.DefaultSkin().NoColor()} {
		v := New(Options{Painter: p})
		v.Update(d)
		if got := cellsOf(t, v, "demo-game")[colState]; got != "◐ unknown" {
			t.Errorf("with asks: %q", got)
		}
		found := false
		for _, l := range strings.Split(v.View(80, 30), "\n") {
			found = found || (strings.HasPrefix(l, "  ? unknown") && strings.Contains(l, "gb-lanes-lead") && !strings.Contains(l, "\x1b"))
		}
		if !found {
			t.Errorf("no plain row:\n%q", v.View(80, 30))
		}
		if f := sgr.ReplaceAllString(v.View(80, 8), ""); !strings.Contains(f, "? gb-lanes-lead") {
			t.Errorf("compact:\n%s", f)
		}
	}
	if !stateLess("◐ unknown", stateUnknown) || !stateLess("● waiting", stateUnknown) || !stateLess(stateUnknown, stateSnoozed) || dimmed(stateUnknown) {
		t.Error("its place or its colour")
	}
}

// A list longer than its space says how many sessions are out of sight, and whether one needs him or is
// stuck, on the heading's line.
func TestListSaysWhatIsOutOfSight(t *testing.T) {
	v := New(Options{})
	v.Update(demo(t))
	want := func(step string, w, h int, text string) {
		t.Helper()
		if f := sgr.ReplaceAllString(v.View(w, h), ""); !strings.Contains(strings.Split(f, "\n")[0], text) {
			t.Errorf("%s: no %q:\n%s", step, text, f)
		}
	}
	want("58x20's panel", 56, 14, "SESSION  ↓ 3 more ✕   ASKS")
	if f := v.View(56, 14); !strings.Contains(f, "\x1b[31m↓ 3 more ✕") {
		t.Errorf("not in the error colour:\n%q", f)
	}
	want("80x24's panel", 78, 14, "SESSION  ↓ 3 more, 1 wedged ")
	v.tab.Select("maple/gb-lanes-lead")
	want("at the end", 56, 14, "SESSION  ↑ 2 more     ASKS")
	v.tab.Select("fabric/brainstem")
	want("both ways", 56, 14, "SESSION  ↑1 ↓1 ")
	if a, b := v.View(56, 14), v.View(56, 14); a != b || !strings.Contains(a, "brainstem") {
		t.Errorf("the list moved by itself, or lost the cursor:\n%s\n%s", a, b)
	}
	for _, h := range []int{17, 30} {
		if f := v.View(78, h); strings.Contains(f, " more") {
			t.Errorf("height %d shows every row:\n%s", h, f)
		}
	}

	v = New(Options{})
	v.Update(dialogged(t)) // daisy, the fourth row, needs him
	v.tab.Select("maple/gb-lanes-lead")
	want("needs you, in words", 78, 12, "SESSION  ↑ 4 more, 1 needs you ")
	if f := v.View(56, 12); !strings.Contains(f, "\x1b[33m↑ 4 more !") {
		t.Errorf("needs you, narrow:\n%q", f)
	}
}

// In a narrow column the count goes without its mark, not the other way round, and keeps its colour.
func TestCountOutOfSightFitsANarrowColumn(t *testing.T) {
	up, down := offSpace{rows: 1}, offSpace{rows: 10, stuck: 1}
	for _, c := range []struct {
		room int
		text string
	}{
		{31, "↑ 1 more · ↓ 10 more, 1 wedged"}, {22, "↑ 1 more · ↓ 10 more ✕"}, {8, "↑1 ↓10 ✕"}, {7, "↑1 ↓10"}, {5, ""},
	} {
		if text, role := moreMark(up, down, c.room); text != c.text || role != "error" {
			t.Errorf("%d cells: %q in %q, want %q", c.room, text, role, c.text)
		}
	}
	v := New(Options{})
	v.Update(demo(t))
	v.tab.Sort('N')
	head, _, _ := strings.Cut(v.View(40, 12), "\n")
	if plain := sgr.ReplaceAllString(head, ""); table.Width(plain) > 40 || !strings.Contains(head, "m↓") {
		t.Errorf("a cut heading: %q", head)
	}
}

// More machines than lines: the sessions out of sight are counted, off the cursor's line.
func TestCompactCountsMachinesOutOfSight(t *testing.T) {
	v := New(Options{})
	v.Update(demo(t))
	draw := func(h int) []string { return strings.Split(sgr.ReplaceAllString(v.View(78, h), ""), "\n") }
	v.tab.Select("fabric/conductor")
	all := draw(4)
	if strings.Contains(strings.Join(all, "\n"), " more") {
		t.Errorf("every machine fits:\n%s", strings.Join(all, "\n"))
	}
	want := []string{all[0], all[1],
		"laptop                ● eye-dev" + strings.Repeat(" ", 29) + "↓ 3 more, 1 wedged"}
	if got := draw(3); !slices.Equal(got, want) {
		t.Errorf("3 lines:\n%s", strings.Join(got, "\n"))
	}
	if f := v.View(78, 3); !strings.Contains(f, "\x1b[31m↓ 3 more, 1 wedged") {
		t.Errorf("not in the error colour:\n%q", f)
	}
	v.tab.Select("laptop/eye-dev")
	if got := draw(2); !strings.HasPrefix(got[0], "greenhouse") || !strings.HasSuffix(got[0], "  ↑ 5 more · ↓ 3 more ✕") ||
		!strings.HasSuffix(got[1], "● eye-dev") {
		t.Errorf("both ways:\n%s", strings.Join(got, "\n"))
	}
	v.tab.Select("maple/gb-lanes-lead")
	last := draw(4)[3]
	if got := draw(3); got[2] != last || !strings.HasSuffix(got[0], "  ↑ 5 more") {
		t.Errorf("at the end:\n%s", strings.Join(got, "\n"))
	}
	v.Update(dialogged(t))
	if f := v.View(78, 3); !strings.Contains(f, "\x1b[33m↑ 5 more, 1 needs you") {
		t.Errorf("needs you:\n%q", f)
	}
}

// The note gives its line to a machine, and with any row selected each machine is drawn or counted.
func TestCompactNoteGivesWay(t *testing.T) {
	count := regexp.MustCompile(`[↑↓] (\d+) more`)
	for n := 5; n <= 8; n++ {
		fed := &stemd.Federation{Self: "me"}
		for i := 1; i <= n; i++ {
			state := stemd.Name("working")
			if i == n {
				state = "stalled"
			}
			fed.Runners = append(fed.Runners, stemd.Runner{Runner: stemd.Name("host" + strconv.Itoa(i)), Reachable: true,
				Sessions: []stemd.RemoteSession{{Session: "s", Live: true, By: "adapter", State: state}}})
		}
		v := New(Options{})
		v.Update(Data{NoIndex: true, Federation: fed, Now: 1})
		for i := 1; i <= n; i++ {
			host := "host" + strconv.Itoa(i)
			v.tab.Select(host + "/s")
			f := sgr.ReplaceAllString(v.View(78, 6), "")
			got := strings.Count(f, "host")
			for _, m := range count.FindAllStringSubmatch(f, -1) {
				k, _ := strconv.Atoi(m[1])
				got += k
			}
			if got != n || !strings.Contains(f, host) || strings.Contains(f, noIndexNote) != (n == 5) ||
				strings.Contains(f, " more") != (n > 6) || i == 1 && n > 6 && !strings.Contains(f, "more, 1 wedged") {
				t.Errorf("%d machines, %s selected: %d accounted for\n%s", n, host, got, f)
			}
		}
	}
}
