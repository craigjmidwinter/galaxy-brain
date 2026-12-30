package twoup

import (
	"context"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/layout"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/navtest"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

var sgr = regexp.MustCompile("\x1b\\[[0-9;]*m")

func plain(s string) string { return sgr.ReplaceAllString(s, "") }

var (
	demoOnce sync.Once
	demoData fleet.Data
	demoErr  error
)

// demo is the fleet data of fakestemd.Demo, read once through the real client.
func demo(t testing.TB) fleet.Data {
	t.Helper()
	demoOnce.Do(func() {
		c := stemd.New(stemd.NewFake(fakestemd.Demo()), stemd.Options{})
		defer c.Close()
		demoData, demoErr = fleet.Load(context.Background(), c)
	})
	if demoErr != nil {
		t.Fatal(demoErr)
	}
	return demoData
}

// timers is a debounce timer fired by hand.
type timers struct {
	mu    sync.Mutex
	armed []func()
	live  []bool
}

func (f *timers) after(_ time.Duration, fn func()) func() bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	i := len(f.armed)
	f.armed = append(f.armed, fn)
	f.live = append(f.live, true)
	return func() bool {
		f.mu.Lock()
		defer f.mu.Unlock()
		was := f.live[i]
		f.live[i] = false
		return was
	}
}

// fire runs the timers still armed and reports how many.
func (f *timers) fire() int {
	f.mu.Lock()
	var run []func()
	for i, fn := range f.armed {
		if f.live[i] {
			f.live[i] = false
			run = append(run, fn)
		}
	}
	f.mu.Unlock()
	for _, fn := range run {
		fn()
	}
	return len(run)
}

// sub records what the two-up asks of a subscription.
type sub struct {
	t                    stemd.Target
	shows, hides, closes int
}

func (s *sub) Show()                   { s.shows++ }
func (s *sub) Hide()                   { s.hides++ }
func (s *sub) Close()                  { s.closes++ }
func (s *sub) Fetch(stemd.Target, int) {}
func (s *sub) closed() bool            { return s.closes > 0 }

type rig struct {
	t     *testing.T
	v     *View
	s     *shell.Shell
	subs  []*sub
	clock *timers
}

var at = time.Date(2026, 12, 23, 14, 3, 7, 0, time.UTC)

// open is a shell with a two-up at the root, made with o, with `:fleet` registered so that the
// verbs used from it reach the two-up.
func open(t *testing.T, o Options) *rig {
	t.Helper()
	r := &rig{t: t, clock: &timers{}}
	if o.Now == nil {
		o.Now = func() time.Time { return at }
	}
	if o.AfterFunc == nil {
		o.AfterFunc = r.clock.after
	}
	o.Subscribe = func(tg stemd.Target) Sub {
		s := &sub{t: tg}
		r.subs = append(r.subs, s)
		return s
	}
	r.v = New(o)
	reg := shell.NewRegistry()
	Register(reg, func() *View { return r.v })
	fleet.Register(reg)
	fleet.DefaultActions = r.v
	t.Cleanup(func() { fleet.DefaultActions = nil })
	s, err := shell.New(shell.Options{Registry: reg, Now: func() time.Time { return at }})
	if err != nil {
		t.Fatal(err)
	}
	s.Resize(160, 48)
	r.s = s
	return r
}

func (r *rig) load() *rig {
	d := demo(r.t)
	fleet.Seed(d)
	r.s.Handle(d)
	r.frame()
	return r
}

func (r *rig) frame() string {
	w, h := r.s.Size()
	return plain(r.s.Render(w, h))
}

func (r *rig) keys(chords ...string) {
	for _, c := range chords {
		r.s.Key(c)
	}
}

// selectRow puts the fleet's cursor on the row of key.
func (r *rig) selectRow(key string) {
	r.t.Helper()
	if !r.v.Fleet().Table().Select(key) {
		r.t.Fatalf("no fleet row %q", key)
	}
}

func target(p Place, v *View) stemd.Target {
	t, _ := v.Occupant(p).Target()
	return t
}

func local(name string) stemd.Target { return stemd.Target{Session: stemd.Name(name)} }

func TestEnterFocusesTheRow(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("fabric/brainstem")
	r.keys("enter")
	if got := target(Work, r.v); got != local("brainstem") {
		t.Fatalf("work side %v", got)
	}
	if r.v.Focused() != Work {
		t.Fatal("focus is not on the work side")
	}
	if f := r.frame(); !strings.Contains(f, "brainstem (read-only build)") {
		t.Fatalf("no work-side title:\n%s", f)
	}
}

func TestWOnARowWatches(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("maple/gb-lanes-lead")
	r.keys("w")
	want := stemd.Target{Host: "maple", Session: "gb-lanes-lead"}
	if got := target(Watch, r.v); got != want {
		t.Fatalf("watch side %v", got)
	}
	if f := r.frame(); !strings.Contains(f, "◉ watching gb-lanes-lead@maple") {
		t.Fatalf("no watch title:\n%s", f)
	}
	if r.v.Focused() != Work {
		t.Fatal("watching moved the focus")
	}
}

func TestWOnAMirrorOpensThePicker(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("fabric/brainstem")
	r.keys("enter", "w")
	if n := len(r.s.Stack()); n != 2 || r.s.Top().Crumb() != "pick" {
		t.Fatalf("w on a focused mirror: stack of %d, top %q", n, r.s.Top().Crumb())
	}
	if f := r.frame(); !strings.Contains(f, "pick a session to watch") {
		t.Fatalf("no picker on screen:\n%s", f)
	}
}

func TestConductorAndBack(t *testing.T) {
	r := open(t, Options{}).load()
	r.keys("c")
	if got := target(Work, r.v); got != local("conductor") {
		t.Fatalf("c: work side %v", got)
	}
	r.keys("c")
	if _, ok := r.v.Occupant(Work).(fleetSide); !ok {
		t.Fatalf("c again: work side is %T, want the fleet", r.v.Occupant(Work))
	}
	// From a focused mirror, c and c come back to it.
	r.selectRow("fabric/brainstem")
	r.keys("enter", "c", "c")
	if got := target(Work, r.v); got != local("brainstem") {
		t.Fatalf("c, c from a mirror: %v", got)
	}
	if len(r.subs) == 0 || !r.subs[len(r.subs)-2].closed() {
		t.Fatal("the Conductor's mirror was not closed when it left")
	}
}

func TestConductorRefusedInsideIt(t *testing.T) {
	r := open(t, Options{Inside: "conductor"}).load()
	r.keys("c")
	if _, ok := r.v.Occupant(Work).(fleetSide); !ok {
		t.Fatal("c inside the Conductor's session changed the work side")
	}
	if got := r.s.Message(); got != "conductor: this is the session you are in" {
		t.Fatalf("message %q", got)
	}
}

func TestSwap(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("fabric/bosun")
	r.keys("w", "x")
	if _, ok := r.v.Occupant(Work).(fleetSide); !ok || target(Watch, r.v) != local("bosun") {
		t.Fatal("x moved the fleet list")
	}
	if !strings.Contains(r.s.Message(), "stays in the left panel") {
		t.Fatalf("x with the fleet: %q", r.s.Message())
	}
	r.selectRow("fabric/brainstem")
	r.keys("enter", "x")
	if target(Work, r.v) != local("bosun") || target(Watch, r.v) != local("brainstem") {
		t.Fatalf("x did not swap: work %v, watch %v", target(Work, r.v), target(Watch, r.v))
	}
	f := r.frame()
	if !strings.Contains(f, "bosun (read-only build)") || !strings.Contains(f, "◉ watching brainstem") {
		t.Fatalf("titles after the swap:\n%s", f)
	}
	// Nothing watched: no swap.
	r2 := open(t, Options{}).load()
	r2.selectRow("fabric/brainstem")
	r2.keys("enter", "x")
	if target(Work, r2.v) != local("brainstem") || r2.s.Message() != "x: nothing is watched" {
		t.Fatalf("x with nothing watched: %q", r2.s.Message())
	}
}

func TestZoom(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("fabric/brainstem")
	r.keys("w")
	ws := r.subs[len(r.subs)-1]
	r.keys("z")
	f := r.frame()
	if !r.v.Zoomed() || strings.Contains(f, "◉ watching") {
		t.Fatalf("z: the watch side is still drawn:\n%s", f)
	}
	if !r.v.rects.Right.Empty() || r.v.rects.Left.W != 160 {
		t.Fatalf("zoomed rects %+v", r.v.rects)
	}
	if ws.hides == 0 {
		t.Fatal("the zoomed-away mirror was not hidden")
	}
	r.keys("z")
	if f := r.frame(); r.v.Zoomed() || !strings.Contains(f, "◉ watching") {
		t.Fatalf("z again did not unzoom:\n%s", f)
	}
}

func TestResizeClampAndEven(t *testing.T) {
	r := open(t, Options{}).load()
	for i := 0; i < 60; i++ {
		r.keys("<")
	}
	r.frame()
	if r.v.rects.Left.W != layout.MinColumns {
		t.Fatalf("left side %d columns at the clamp, want %d", r.v.rects.Left.W, layout.MinColumns)
	}
	if r.s.Message() != "the divider is at its limit" {
		t.Fatalf("at the clamp: %q", r.s.Message())
	}
	r.keys(">")
	r.frame()
	if r.v.rects.Left.W != layout.MinColumns+layout.Step {
		t.Fatalf("> from the clamp: %d", r.v.rects.Left.W)
	}
	r.keys("=")
	if r.v.Ratio().Side != 0.5 {
		t.Fatalf("= gives %v", r.v.Ratio())
	}
	r.keys("=")
	if r.s.Message() != "already even" {
		t.Fatalf("= twice: %q", r.s.Message())
	}
}

func TestOrientation(t *testing.T) {
	r := open(t, Options{}).load()
	r.keys("|")
	r.frame()
	if r.v.Orientation() != state.OrientStack || r.v.rects.Mode != layout.ModeStack {
		t.Fatalf("| gives %s, mode %s", r.v.Orientation(), r.v.rects.Mode)
	}
	r.keys("|")
	r.frame()
	if r.v.rects.Mode != layout.ModeSide {
		t.Fatalf("| twice gives mode %s", r.v.rects.Mode)
	}
}

func TestTabAndTheReadOnlyMirror(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("fabric/brainstem")
	r.keys("w", "tab")
	if r.v.Focused() != Watch {
		t.Fatal("tab did not move the focus")
	}
	listed := false
	for _, k := range r.v.Keys() {
		if k.Chord == "q" {
			listed = k.Label == ReadOnlyLabel && k.Needs == ""
		}
	}
	if !listed {
		t.Fatal("q is not listed on a watch-side mirror")
	}
	r.keys("q")
	if r.v.Focused() != Work {
		t.Fatal("a printable key on the watch side did not move the focus")
	}
	if got := r.s.Message(); got != "the mirror is read-only: focus moved to list" {
		t.Fatalf("status %q", got)
	}
	if r.v.Fleet().Table().Filter().Active() || len(r.s.Stack()) != 1 {
		t.Fatal("the key reached something")
	}
	// tab back and forth.
	r.keys("tab", "tab")
	if r.v.Focused() != Work {
		t.Fatal("tab twice")
	}
}

func TestCycleTheWatchList(t *testing.T) {
	r := open(t, Options{}).load()
	r.keys("]")
	if !strings.Contains(r.s.Message(), "watch list is empty") {
		t.Fatalf("] with no list: %q", r.s.Message())
	}
	a, b := local("brainstem"), stemd.Target{Host: "greenhouse", Session: "demo-game"}
	r.v.SetWatchList([]stemd.Target{a, b})
	for i, step := range []struct {
		key  string
		want stemd.Target
	}{{"]", a}, {"]", b}, {"]", a}, {"[", b}, {"alt+]", a}, {"alt+[", b}} {
		r.keys(step.key)
		if got := target(Watch, r.v); got != step.want {
			t.Fatalf("step %d (%s): watching %v, want %v", i, step.key, got, step.want)
		}
	}
}

func TestPanAndClipboardOnAMirror(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("fabric/brainstem")
	r.keys("enter", "y")
	if got := r.s.Message(); got != "clipboard: not in this build yet" {
		t.Fatalf("y: %q", got)
	}
	r.keys("h")
	if got := r.s.Message(); got != "mirror: at the left edge" {
		t.Fatalf("h: %q", got)
	}
}

func TestMouse(t *testing.T) {
	r := open(t, Options{Store: state.Open(filepath.Join(t.TempDir(), "state.json"))}).load()
	rc := r.v.rects
	r.s.Handle(Mouse{X: rc.Right.X + 3, Y: rc.Right.Y + 3, Kind: MousePress})
	if r.v.Focused() != Watch {
		t.Fatal("a click on the right side did not focus it")
	}
	r.s.Handle(Mouse{X: rc.Left.X + 3, Y: rc.Left.Y + 3, Kind: MousePress})
	if r.v.Focused() != Work {
		t.Fatal("a click on the left side did not focus it")
	}
	r.s.Handle(Mouse{X: rc.Divider.X, Y: rc.Divider.Y + 1, Kind: MousePress})
	r.s.Handle(Mouse{X: 60, Y: 10, Kind: MouseMotion})
	r.s.Handle(Mouse{X: 60, Y: 10, Kind: MouseRelease})
	r.frame()
	if r.v.rects.Left.W != 60 {
		t.Fatalf("dragged to column 60: left side %d wide", r.v.rects.Left.W)
	}
	r.s.Handle(Mouse{X: 2, Y: 10, Kind: MouseMotion}) // not dragging any more
	r.frame()
	if r.v.rects.Left.W != 60 {
		t.Fatal("motion after the release moved the divider")
	}
	if r.clock.fire() != 1 {
		t.Fatal("the drag was not saved once")
	}
}

func TestStateRoundTrip(t *testing.T) {
	path := filepath.Join(t.TempDir(), "state.json")
	r := open(t, Options{Store: state.Open(path)}).load()
	list := []stemd.Target{local("bosun"), {Host: "maple", Session: "gb-lanes-lead"}}
	r.v.SetWatchList(list)
	r.selectRow("fabric/brainstem")
	r.keys("enter", "]", "|", ">", ">")
	if s, _ := state.Open(path).Load(); s.TwoUp.Work.Session != "" {
		t.Fatal("saved before the debounce ran")
	}
	if n := r.clock.fire(); n != 1 {
		t.Fatalf("%d saves armed, want the last one only", n)
	}
	s, problems := state.Open(path).Load()
	if len(problems) > 0 {
		t.Fatal(problems)
	}
	if s.TwoUp.Work.Session != "brainstem" || s.TwoUp.Watching.Session != "bosun" || len(s.TwoUp.Watch) != 2 ||
		s.TwoUp.Orientation != state.OrientStack || !s.TwoUp.Work.At.Equal(at) {
		t.Fatalf("saved %+v", s.TwoUp)
	}

	back := open(t, Options{Store: state.Open(path)}).load()
	if target(Work, back.v) != local("brainstem") || target(Watch, back.v) != local("bosun") {
		t.Fatalf("restored work %v, watch %v", target(Work, back.v), target(Watch, back.v))
	}
	if back.v.Orientation() != state.OrientStack || back.v.Ratio() != r.v.Ratio() {
		t.Fatalf("restored %s %v, saved %s %v", back.v.Orientation(), back.v.Ratio(), r.v.Orientation(), r.v.Ratio())
	}
	if got := back.v.WatchList(); len(got) != 2 || got[0] != list[0] || got[1] != list[1] {
		t.Fatalf("restored watch list %v", got)
	}
}

func TestRestoredMissingTarget(t *testing.T) {
	path := filepath.Join(t.TempDir(), "state.json")
	err := state.Open(path).Update(func(s *state.State) {
		s.TwoUp.Watching = state.Target{Session: "demo-retired"}
	})
	if err != nil {
		t.Fatal(err)
	}
	r := open(t, Options{Store: state.Open(path)}).load()
	ms, ok := r.v.Occupant(Watch).(*mirrorSide)
	if !ok || ms.m.State() != mirror.Gone {
		t.Fatalf("watch side %T, want a gone mirror", r.v.Occupant(Watch))
	}
	f := r.frame()
	for _, want := range []string{"◉ watching demo-retired · gone 14:03:07", "demo-retired is gone", "w: watch another session"} {
		if !strings.Contains(f, want) {
			t.Fatalf("no %q in:\n%s", want, f)
		}
	}
}

func TestSubscriptionsFollowTheSides(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("fabric/brainstem")
	r.keys("w")
	first := r.subs[0]
	r.frame()
	if first.shows == 0 {
		t.Fatal("a drawn mirror was not shown")
	}
	r.selectRow("fabric/bosun")
	r.keys("w")
	if !first.closed() {
		t.Fatal("the replaced mirror's subscription is still open")
	}
}

func TestA9TwoUp(t *testing.T) {
	d := demo(t)
	reg := shell.NewRegistry()
	Register(reg, func() *View { return New(Options{Now: func() time.Time { return at }}) })
	navtest.Run(t, navtest.Subject{Name: OldName, Aliases: []string{Name}, Registry: reg, Setup: []any{d}})
}

func TestDetailVerb(t *testing.T) {
	var got stemd.Target
	r := open(t, Options{Detail: func(_ shell.Ctx, tg stemd.Target, _ string) { got = tg }}).load()
	r.selectRow("fabric/bosun")
	r.keys("d")
	if got != local("bosun") {
		t.Fatalf("d gave %v", got)
	}
}

// A panel says the list's word for every session, with the sessions index and, as through the door,
// without it; and it follows the next read.
func TestPanelStateIsTheListsWord(t *testing.T) {
	r := open(t, Options{}).load()
	door := demo(t)
	door.Index, door.NoIndex = nil, true
	for name, d := range map[string]fleet.Data{"index": demo(t), "door": door} {
		r.s.Handle(d)
		for _, row := range fleet.Rows(d) {
			got := plain(r.v.newMirror(row.Target, Watch, row.Key).m.Body(100, 2)[0])
			if want := " · claude · " + row.State(); !strings.Contains(got, want) {
				t.Errorf("%s: %s: %q, want %q", name, row.Key, got, want)
			}
		}
	}
	r.v.put(Watch, r.v.newMirror(local("brainstem"), Watch, ""))
	r.s.Handle(classed(demo(t), map[stemd.Name]stemd.Name{"brainstem": "stalled"}))
	if f := r.frame(); !strings.Contains(f, "claude · ✕ wedged 2s") {
		t.Errorf("after a read:\n%s", f)
	}
}

// The panel's age and "(dialog)" are those of the window the list shows.
func TestPanelSpeaksForTheListsWindow(t *testing.T) {
	d := demo(t)
	fl := *d.Fleet
	fl.Agents = append(append([]stemd.FleetRow(nil), fl.Agents...),
		stemd.FleetRow{Session: "brainstem", Window: "@99", Pane: "dialog", LastTurn: d.Now - 90})
	d.Fleet = &fl
	r := open(t, Options{Now: func() time.Time { return unix(d.Now) }})
	r.s.Handle(d)
	got := plain(r.v.newMirror(local("brainstem"), Watch, "").m.Body(100, 2)[0])
	if !strings.Contains(got, "! needs you (dialog) · 1m") {
		t.Errorf("%q", got)
	}
}
