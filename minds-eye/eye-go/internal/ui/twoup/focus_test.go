package twoup

import (
	"bufio"
	"encoding/json"
	"fmt"
	"math/rand"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/events"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// typed is one key a stub occupant received.
type typed struct {
	to  stemd.Target
	key string
}

// stub is the occupant that records keys (decision 7: nothing is typeable in this epic, so the
// M5 rule is tested against it). It may sit on either side.
type stub struct {
	t       stemd.Target
	f       *frig
	pending bool
}

func (s *stub) Title() string                { return "stub " + string(s.t.Session) }
func (s *stub) Body(w, h int) []string       { return nil }
func (s *stub) Keys() []shell.Key            { return nil }
func (s *stub) CanSit(Place) bool            { return true }
func (s *stub) Target() (stemd.Target, bool) { return s.t, true }
func (s *stub) Type(c shell.Chord)           { s.f.log = append(s.f.log, typed{s.t, c}) }
func (s *stub) Pending() bool                { return s.pending }

// frig is a two-up with a clock moved by hand, stubs on the work side, and the wiring's key path.
type frig struct {
	*rig
	now   time.Time
	log   []typed
	base  fleet.Data
	class map[stemd.Name]stemd.Name
}

func openFocus(t *testing.T, o Options) *frig {
	t.Helper()
	f := &frig{now: at, class: map[stemd.Name]stemd.Name{}}
	o.Now = func() time.Time { return f.now }
	f.rig = open(t, o)
	f.v.makeWork = func(tg stemd.Target, _ string) Side { return &stub{t: tg, f: f} }
	f.base = demo(t)
	f.load()
	f.setClass(dialogSession, "dialog")
	return f
}

// data is the demo fleet with the classes f.class sets.
func (f *frig) data() fleet.Data { return classed(f.base, f.class) }

// classed is d with the pane classes of class set on its local rows.
func classed(d fleet.Data, class map[stemd.Name]stemd.Name) fleet.Data {
	fl := *d.Fleet
	fl.Agents = append([]stemd.FleetRow(nil), fl.Agents...)
	for i := range fl.Agents {
		if c, ok := class[fl.Agents[i].Session]; ok {
			fl.Agents[i].Pane = c
		}
	}
	d.Fleet = &fl
	return d
}

// dialogSession is the demo's session the focus tests put on a permission dialog: the spike's
// demo has none showing one.
const dialogSession = "daisy"

func (f *frig) setClass(session, class string) {
	f.class[stemd.Name(session)] = stemd.Name(class)
	f.s.Handle(f.data())
}

// line is a live focus line on the bus.
func (f *frig) line(session string) { f.lineFrom(session, "stem-focus") }

func (f *frig) lineFrom(session, source string) {
	f.s.Handle(events.Data{Events: []stemd.BusEvent{{Kind: stemd.EventLine, State: "focus",
		Session: stemd.Name(session), Source: stemd.Name(source), TS: float64(f.now.Unix())}}})
}

// press is a key through the wiring's path: Intercept, then the shell.
func (f *frig) press(chords ...string) {
	for _, c := range chords {
		onTop := f.s.Top() == shell.View(f.v) && f.s.Mode() == shell.ModeNormal
		if !f.v.Intercept([]shell.Chord{c}, onTop) {
			f.s.Key(c)
		}
	}
}

// wait moves the clock and delivers the Tick the wiring's Wake would.
func (f *frig) wait(d time.Duration) {
	f.now = f.now.Add(d)
	f.s.Handle(Tick{})
}

func (f *frig) work() stemd.Target { return target(Work, f.v) }

func (f *frig) heldOn() string {
	t, ok := f.v.Held()
	if !ok {
		return ""
	}
	return string(t.Session)
}

func (f *frig) mustWork(want string) {
	f.t.Helper()
	if got := f.work(); got != local(want) {
		f.t.Fatalf("work side %v, want %s", got, want)
	}
}

func (f *frig) mustFrame(want string) string {
	f.t.Helper()
	fr := f.frame()
	if !strings.Contains(fr, want) {
		f.t.Fatalf("frame lacks %q:\n%s", want, fr)
	}
	return fr
}

func TestFocusIdleFollowsWithinOneUpdate(t *testing.T) {
	f := openFocus(t, Options{})
	f.line("brainstem")
	f.mustWork("brainstem")
	if f.v.Focused() != Work || !f.v.Unarmed() {
		t.Fatalf("focused %v, unarmed %v", f.v.Focused(), f.v.Unarmed())
	}
	f.mustFrame("now typing into brainstem")
}

func TestFocusKeyOneSecondBeforeHolds(t *testing.T) {
	f := openFocus(t, Options{})
	f.press("j")
	f.now = f.now.Add(time.Second)
	f.line("brainstem")
	if f.heldOn() != "brainstem" {
		t.Fatalf("not held: work %v", f.work())
	}
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet {
		t.Fatal("a held switch moved the work side")
	}
	f.mustFrame("focus → brainstem held (press shift+F to switch, esc to dismiss)")
	// 2 s after the key: still held. 3 s: applied.
	f.wait(time.Second)
	if f.heldOn() != "brainstem" {
		t.Fatal("applied 2 s after a key")
	}
	f.wait(time.Second + time.Millisecond)
	f.mustWork("brainstem")
	if !f.v.Unarmed() {
		t.Fatal("a clock-applied switch left the side armed")
	}
}

func TestFocusHeldResetsOnEveryKey(t *testing.T) {
	f := openFocus(t, Options{})
	f.press("j")
	f.line("brainstem")
	for range 5 {
		f.wait(2 * time.Second)
		f.press("k")
	}
	if f.heldOn() != "brainstem" {
		t.Fatal("applied while keys kept coming")
	}
	f.wait(3 * time.Second)
	f.mustWork("brainstem")
}

func TestFocusWakeAsksForTheEndOfTheQuiet(t *testing.T) {
	var asked []time.Duration
	f := openFocus(t, Options{Wake: func(d time.Duration) { asked = append(asked, d) }})
	f.press("j")
	f.now = f.now.Add(time.Second)
	f.line("brainstem")
	if len(asked) != 1 || asked[0] != 2*time.Second {
		t.Fatalf("Wake asked %v, want [2s]", asked)
	}
}

func TestFocusPendingInputWaitsForF(t *testing.T) {
	f := openFocus(t, Options{})
	f.selectRow("fabric/bosun")
	f.press("enter")
	f.v.Occupant(Work).(*stub).pending = true
	f.wait(10 * time.Second)
	f.line("brainstem")
	for _, d := range []time.Duration{3 * time.Second, 30 * time.Second, 5 * time.Minute} {
		f.wait(d)
		f.mustWork("bosun")
	}
	f.mustFrame("focus → brainstem held (press shift+F to switch, esc to dismiss)")
	f.press("shift+F")
	f.mustWork("brainstem")
	if f.v.Unarmed() {
		t.Fatal("F left the side unarmed")
	}
	f.frame()
	f.press("a")
	if len(f.log) != 1 || f.log[0] != (typed{local("brainstem"), "a"}) {
		t.Fatalf("after F the first key: log %v", f.log)
	}
}

func TestFocusShellPromptIsPendingInput(t *testing.T) {
	open := true
	f := openFocus(t, Options{Typing: func() bool { return open }})
	f.line("brainstem")
	f.wait(time.Minute)
	if f.heldOn() != "brainstem" {
		t.Fatal("applied while the prompt held input")
	}
	open = false
	f.wait(time.Minute)
	if f.heldOn() != "brainstem" {
		t.Fatal("a switch held for pending input was applied by the clock")
	}
}

func TestFocusEscDismissesAndTheNextLineIsHonoured(t *testing.T) {
	f := openFocus(t, Options{})
	f.press("j")
	f.line("brainstem")
	f.press("esc")
	if f.heldOn() != "" {
		t.Fatal("esc did not dismiss")
	}
	if fr := f.frame(); strings.Contains(fr, "held") {
		t.Fatalf("held line after esc:\n%s", fr)
	}
	f.wait(time.Hour)
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet {
		t.Fatal("a dismissed switch was applied")
	}
	f.line("bosun")
	f.mustWork("bosun")
}

func TestFocusEscWithoutAHoldIsTheShells(t *testing.T) {
	f := openFocus(t, Options{})
	if f.v.Intercept([]shell.Chord{"esc"}, true) {
		t.Fatal("esc taken with nothing held")
	}
}

func TestFocusNeverMovesTheWatchSide(t *testing.T) {
	f := openFocus(t, Options{})
	f.selectRow("maple/gb-lanes-lead")
	f.press("w")
	want := stemd.Target{Host: "maple", Session: "gb-lanes-lead"}
	f.wait(10 * time.Second)
	for _, s := range []string{"brainstem", "bosun", "conductor", "daisy"} {
		f.line(s)
		f.wait(10 * time.Second)
		if got := target(Watch, f.v); got != want {
			t.Fatalf("after a focus line on %s the watch side is %v", s, got)
		}
	}
	// A local session on the watch side stays there when the work side is aimed at it too.
	g := openFocus(t, Options{})
	g.selectRow("fabric/kit-loop")
	g.press("w")
	g.wait(10 * time.Second)
	g.line("kit-loop")
	g.mustWork("kit-loop")
	if got := target(Watch, g.v); got != local("kit-loop") {
		t.Fatalf("watch side %v", got)
	}
}

func TestFocusAndWatchListTogetherSayBothOnce(t *testing.T) {
	for _, order := range []string{"watch first", "focus first"} {
		t.Run(order, func(t *testing.T) {
			f := openFocus(t, Options{})
			list := []stemd.Target{local("bosun")}
			if order == "watch first" {
				f.v.SetWatchList(list)
				f.now = f.now.Add(800 * time.Millisecond)
				f.line("brainstem")
			} else {
				f.line("brainstem")
				f.now = f.now.Add(800 * time.Millisecond)
				f.v.SetWatchList(list)
			}
			const both = "focus → brainstem and the watch list changed"
			if n := strings.Count(f.frame(), both); n != 1 {
				t.Fatalf("%q said %d times", both, n)
			}
			// Once: a second change does not repeat it, and it goes after NoteFor.
			f.v.SetWatchList(nil)
			if n := strings.Count(f.frame(), both); n != 1 {
				t.Fatalf("%q said %d times after another change", both, n)
			}
			f.wait(NoteFor)
			if strings.Contains(f.frame(), both) {
				t.Fatal("the note stayed")
			}
		})
	}
	f := openFocus(t, Options{})
	f.v.SetWatchList([]stemd.Target{local("bosun")})
	f.now = f.now.Add(1500 * time.Millisecond)
	f.line("brainstem")
	if strings.Contains(f.frame(), "watch list changed") {
		t.Fatal("changes 1.5 s apart said together")
	}
}

// startRig is a two-up whose state file's work target was chosen at stateAt.
func startRig(t *testing.T, work string, stateAt time.Time) *frig {
	t.Helper()
	st := state.State{}
	if work != "" {
		st.TwoUp.Work = state.Target{Session: work, At: stateAt}
	}
	return openFocus(t, Options{Store: &memStore{s: st}})
}

func apiFocus(t *testing.T, name string) stemd.Focus {
	t.Helper()
	b, err := os.ReadFile(filepath.Join("testdata", "focus", name))
	if err != nil {
		t.Fatal(err)
	}
	var f stemd.Focus
	if err := json.Unmarshal(b, &f); err != nil {
		t.Fatal(err)
	}
	return f
}

func TestFocusStartPrecedence(t *testing.T) {
	fx := apiFocus(t, "api-focus.json") // brainstem, stem-focus
	lineAt := unix(fx.TS)

	t.Run("state file newer: it wins and F follows", func(t *testing.T) {
		f := startRig(t, "bosun", lineAt.Add(time.Minute))
		f.s.Handle(FocusMsg{Focus: fx, Start: true})
		f.mustWork("bosun")
		f.mustFrame("shift+F: show brainstem (fleet's focus) in the ")
		f.wait(10 * time.Minute)
		f.mustWork("bosun")
		f.press("shift+F")
		f.mustWork("brainstem")
		if f.v.Unarmed() {
			t.Fatal("F left the side unarmed")
		}
	})
	t.Run("state file older: the bus wins", func(t *testing.T) {
		f := startRig(t, "bosun", lineAt.Add(-time.Minute))
		f.s.Handle(FocusMsg{Focus: fx, Start: true})
		f.mustWork("brainstem")
		if !f.v.Unarmed() {
			t.Fatal("a start-up switch he did not make is armed")
		}
	})
	t.Run("no work target: the bus wins", func(t *testing.T) {
		f := startRig(t, "", time.Time{})
		f.s.Handle(FocusMsg{Focus: fx, Start: true})
		f.mustWork("brainstem")
	})
	t.Run("no focus", func(t *testing.T) {
		f := startRig(t, "", time.Time{})
		f.s.Handle(FocusMsg{Focus: apiFocus(t, "api-focus-none.json"), Start: true})
		if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet || f.heldOn() != "" {
			t.Fatal("an empty /api/focus moved something")
		}
	})
	t.Run("before the first fleet read", func(t *testing.T) {
		f := &frig{now: at, class: map[stemd.Name]stemd.Name{}}
		f.rig = open(t, Options{Now: func() time.Time { return f.now }})
		f.v.makeWork = func(tg stemd.Target, _ string) Side { return &stub{t: tg, f: f} }
		f.base = demo(t)
		f.s.Handle(FocusMsg{Focus: fx, Start: true})
		f.load()
		f.mustWork("brainstem")
	})
}

func TestFocusBusFixture(t *testing.T) {
	f := openFocus(t, Options{})
	file, err := os.Open(filepath.Join("testdata", "focus", "bus-focus.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()
	var evs []stemd.BusEvent
	sc := bufio.NewScanner(file)
	for sc.Scan() {
		var l struct {
			TS      float64    `json:"ts"`
			Session stemd.Name `json:"session"`
			State   stemd.Name `json:"state"`
			Source  stemd.Name `json:"source"`
			Origin  stemd.Name `json:"origin"`
		}
		if err := json.Unmarshal(sc.Bytes(), &l); err != nil {
			t.Fatal(err)
		}
		evs = append(evs, stemd.BusEvent{Kind: stemd.EventLine, TS: l.TS, Session: l.Session, State: l.State,
			Source: l.Source, Origin: l.Origin,
			Raw: stemd.Text(sc.Text())})
	}
	// The backfill is history: nothing moves.
	f.s.Handle(events.Data{Events: evs, Replace: true})
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet || f.v.FocusIgnored() != 0 {
		t.Fatal("a backfilled focus line was followed")
	}
	// Live: the first is followed; the second names no session (counted); the third is from a
	// source that is not stem-focus and the fourth is mirrored from another host (both ignored).
	f.s.Handle(events.Data{Events: evs})
	f.mustWork("bosun")
	if n := f.v.FocusIgnored(); n != 1 {
		t.Fatalf("FocusIgnored %d, want 1", n)
	}
}

func TestFocusFromAMirroredHostIsSkipped(t *testing.T) {
	f := openFocus(t, Options{})
	f.s.Handle(events.Data{Events: []stemd.BusEvent{{Kind: stemd.EventLine, State: "focus", Session: "brainstem",
		Source: "stem-focus", Origin: "maple", TS: float64(f.now.Unix())}}})
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet || f.heldOn() != "" || f.v.FocusIgnored() != 0 {
		t.Fatal("a mirrored host's focus line was taken")
	}
	f.line("brainstem")
	f.mustWork("brainstem")
}

func TestFocusOnlyFromStemFocus(t *testing.T) {
	f := openFocus(t, Options{})
	f.lineFrom("brainstem", "conductor")
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet {
		t.Fatal("followed a focus line not from stem-focus")
	}
	f.lineFrom("brainstem", "eye")
	f.mustWork("brainstem")
}

func TestFocusOnTheConductorIsHonoured(t *testing.T) {
	f := openFocus(t, Options{})
	f.line("conductor")
	f.mustWork("conductor")
}

func TestFocusOff(t *testing.T) {
	f := openFocus(t, Options{})
	f.s.Handle(FocusMsg{Off: "not on the live pin"})
	f.s.Handle(FocusMsg{Off: "not on the live pin"})
	if n := strings.Count(f.frame(), "focus: not on the live pin"); n != 1 {
		t.Fatalf("said %d times", n)
	}
	f.line("brainstem")
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet {
		t.Fatal("followed focus with focus off")
	}
}

func TestFocusHeldSurvivesRedrawAndResize(t *testing.T) {
	f := openFocus(t, Options{})
	f.press("j")
	f.line("brainstem")
	for _, sz := range [][2]int{{160, 48}, {80, 24}, {50, 20}, {30, 8}, {120, 40}} {
		f.s.Resize(sz[0], sz[1])
		f.frame()
		f.frame()
		if f.heldOn() != "brainstem" {
			t.Fatalf("lost the hold at %dx%d", sz[0], sz[1])
		}
	}
	f.mustFrame("focus → brainstem held")
}

// --- M5 -------------------------------------------------------------------------------------

func TestM5FirstKeyAfterAnAutoSwitchReachesNothing(t *testing.T) {
	for _, first := range []string{"a", "enter"} {
		t.Run(first, func(t *testing.T) {
			f := openFocus(t, Options{})
			f.line("brainstem")
			fr := f.frame()
			if !strings.Contains(fr, "now typing into brainstem") {
				t.Fatalf("no flash:\n%s", fr)
			}
			f.press(first)
			if len(f.log) != 0 {
				t.Fatalf("the first key reached %v", f.log)
			}
			if f.v.Unarmed() {
				t.Fatal("the swallowed key did not arm the side")
			}
			f.frame()
			f.press(first)
			if len(f.log) != 1 || f.log[0] != (typed{local("brainstem"), first}) {
				t.Fatalf("the second key: log %v", f.log)
			}
		})
	}
}

func TestM5OwnCommandKeysAreSwallowedToo(t *testing.T) {
	f := openFocus(t, Options{})
	f.line("brainstem")
	f.frame()
	f.press("c") // would put the Conductor on the work side
	f.mustWork("brainstem")
	if f.v.Unarmed() {
		t.Fatal("not armed")
	}
}

func TestM5NothingArrivesBeforeTheFlashIsDrawn(t *testing.T) {
	f := openFocus(t, Options{})
	f.line("brainstem")
	f.press("a", "b", "enter")
	if len(f.log) != 0 || !f.v.Unarmed() {
		t.Fatalf("keys before the flash was drawn: log %v, unarmed %v", f.log, f.v.Unarmed())
	}
	f.frame()
	f.press("a")
	f.frame()
	f.press("b")
	if len(f.log) != 1 || f.log[0].key != "b" {
		t.Fatalf("log %v", f.log)
	}
}

func TestM5HisOwnSwitchArmsAtOnce(t *testing.T) {
	cases := map[string]func(f *frig) string{
		"enter": func(f *frig) string { f.selectRow("fabric/bosun"); f.press("enter"); return "bosun" },
		"c":     func(f *frig) string { f.press("c"); return "conductor" },
		"F": func(f *frig) string {
			f.press("j")
			f.line("brainstem")
			f.press("shift+F")
			return "brainstem"
		},
	}
	for name, do := range cases {
		t.Run(name, func(t *testing.T) {
			f := openFocus(t, Options{})
			want := do(f)
			f.mustWork(want)
			f.frame()
			f.press("a")
			if len(f.log) != 1 || f.log[0] != (typed{local(want), "a"}) {
				t.Fatalf("after %s the first key: log %v", name, f.log)
			}
		})
	}
}

func TestM5DialogIsNeverAppliedByTheClock(t *testing.T) {
	f := openFocus(t, Options{})
	f.line("daisy") // its class is dialog (openFocus)
	if f.heldOn() != "daisy" {
		t.Fatal("not held")
	}
	for _, d := range []time.Duration{3 * time.Second, 30 * time.Second, 5 * time.Minute} {
		f.wait(d)
		if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet {
			t.Fatalf("applied to a dialog after %v more", d)
		}
	}
	f.mustFrame("focus → daisy held: it is showing a dialog (shift+F to switch)")
	f.press("shift+F")
	f.mustWork("daisy")
	if f.v.Unarmed() {
		t.Fatal("F left the side unarmed")
	}
}

func TestM5BecomesDialogDuringTheHold(t *testing.T) {
	f := openFocus(t, Options{})
	f.press("j")
	f.line("brainstem")
	f.wait(time.Second)
	f.setClass("brainstem", "dialog")
	f.wait(5 * time.Second)
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet {
		t.Fatal("the clock applied a switch to a session that became a dialog")
	}
	f.mustFrame("held: it is showing a dialog")
	f.setClass("brainstem", "working")
	f.wait(5 * time.Minute)
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet {
		t.Fatal("the clock applied a switch it found on a dialog")
	}
	f.press("shift+F")
	f.mustWork("brainstem")
}

// --- the self-session check (decision 12) ----------------------------------------------------

func TestInsideIsRefusedWhoeverAsks(t *testing.T) {
	f := openFocus(t, Options{Inside: "brainstem"})
	f.line("brainstem")
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet {
		t.Fatal("a focus line put the eye's own session on the work side")
	}
	f.mustFrame("brainstem: " + InsideRefusal)
	f.selectRow("fabric/brainstem")
	f.press("enter")
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet {
		t.Fatal("enter put the eye's own session on the work side")
	}
	if got := f.s.Message(); got != "brainstem: "+InsideRefusal {
		t.Fatalf("enter: %q", got)
	}
	f.selectRow("fabric/brainstem")
	f.press("w")
	if _, ok := f.v.Occupant(Watch).Target(); ok {
		t.Fatal("w put the eye's own session on the watch side")
	}
}

func TestInsideFromAncestors(t *testing.T) {
	var pid int
	for _, r := range demo(t).Fleet.Agents {
		if r.Session == "bosun" {
			pid, _ = r.PanePID.Get()
		}
	}
	if pid == 0 {
		t.Fatal("the demo has no pane pid for bosun")
	}
	st := state.State{}
	st.TwoUp.Watching = state.Target{Session: "bosun", At: at}
	f := &frig{now: at, class: map[stemd.Name]stemd.Name{}}
	f.rig = open(t, Options{Store: &memStore{s: st}, Ancestor: func(p int) bool { return p == pid }})
	f.base = demo(t)
	if f.v.Inside() != "" {
		t.Fatal("inside known before the fleet was read")
	}
	f.load()
	if got := f.v.Inside(); got != "bosun" {
		t.Fatalf("Inside %q", got)
	}
	if _, ok := f.v.Occupant(Watch).Target(); ok {
		t.Fatal("the restored watch target is the eye's own session and stayed")
	}
	if !strings.Contains(f.frame(), "bosun: "+InsideRefusal) {
		t.Fatal("no refusal said")
	}
	f2 := openFocus(t, Options{Ancestor: func(int) bool { return false }})
	if f2.v.Inside() != "" {
		t.Fatal("inside with no ancestor row")
	}
}

// --- the property ----------------------------------------------------------------------------

// TestM5PropertyNoKeyReachesAnUnnamedSession: over random interleavings of focus lines, class
// changes, keys, clock moves, frames and resizes, no key is ever delivered to a session other
// than the one the last frame showed with the keyboard when the key was pressed; the watch side
// never moves on a focus line; the clock never applies a switch to a dialog.
func TestM5PropertyNoKeyReachesAnUnnamedSession(t *testing.T) {
	sessions := []string{"brainstem", "daisy", "bosun", "conductor", "kit-loop", "nosuch"}
	keys := []string{"a", "b", "enter", "space", "shift+F", "esc", "tab", "j", "f", "c", "x", "shift+Q"}
	sizes := [][2]int{{160, 48}, {80, 24}, {50, 20}}
	var delivered, swallowed, auto, refused int
	for seed := int64(1); seed <= 300; seed++ {
		rng := rand.New(rand.NewSource(seed))
		f := openFocus(t, Options{})
		type named struct {
			ok bool
			t  stemd.Target
		}
		var shown named // what the last frame showed on the side with the keyboard
		var trail []string
		fail := func(format string, a ...any) {
			t.Helper()
			t.Fatalf("seed %d: %s\nops: %s", seed, fmt.Sprintf(format, a...), strings.Join(trail, " "))
		}
		for op := 0; op < 200; op++ {
			watchBefore, _ := f.v.Occupant(Watch).Target()
			workBefore, _ := f.v.Occupant(Work).Target()
			switch k := rng.Intn(10); {
			case k < 2:
				s := sessions[rng.Intn(len(sessions))]
				src := "stem-focus"
				if rng.Intn(6) == 0 {
					src = "someone"
				}
				trail = append(trail, "line:"+s+"/"+src)
				f.lineFrom(s, src)
				if w, _ := f.v.Occupant(Watch).Target(); w != watchBefore {
					fail("a focus line moved the watch side %v -> %v", watchBefore, w)
				}
				if w, _ := f.v.Occupant(Work).Target(); w != workBefore && f.v.Unarmed() {
					auto++
				}
			case k < 3:
				s := []string{"brainstem", "bosun", "daisy"}[rng.Intn(3)]
				c := []string{"dialog", "working"}[rng.Intn(2)]
				trail = append(trail, "class:"+s+"="+c)
				f.setClass(s, c)
			case k < 6:
				c := keys[rng.Intn(len(keys))]
				trail = append(trail, "key:"+c)
				before := len(f.log)
				typing := isTyping(c) && f.v.Unarmed() && f.v.Focused() == Work
				f.press(c)
				for _, e := range f.log[before:] {
					if !shown.ok || e.to != shown.t {
						fail("key %q delivered to %v; the frame showed %+v", e.key, e.to, shown)
					}
				}
				delivered += len(f.log) - before
				if typing {
					swallowed++
					if len(f.log) != before {
						fail("key %q reached %v while the side was unarmed", c, f.log[before:])
					}
				}
			case k < 8:
				d := time.Duration(rng.Intn(6000)) * time.Millisecond
				trail = append(trail, "wait:"+d.String())
				f.wait(d)
				w, _ := f.v.Occupant(Work).Target()
				if w != workBefore {
					auto++
					if f.v.class(w) == dialogClass {
						fail("the clock applied a switch to %v, a dialog", w)
					}
				}
				if r, _ := f.v.Occupant(Watch).Target(); r != watchBefore {
					fail("the clock moved the watch side")
				}
			case k < 9:
				sz := sizes[rng.Intn(len(sizes))]
				trail = append(trail, fmt.Sprintf("frame:%dx%d", sz[0], sz[1]))
				f.s.Resize(sz[0], sz[1])
				f.frame()
				shown = named{}
				if f.s.Top() == shell.View(f.v) {
					if tg, ok := f.v.Occupant(f.v.Focused()).Target(); ok {
						shown = named{true, tg}
					}
				}
			default:
				if s, ok := f.v.Occupant(Work).(*stub); ok {
					s.pending = !s.pending
					trail = append(trail, fmt.Sprintf("pending:%v", s.pending))
				}
			}
			if strings.Contains(f.s.Message(), "not sent") {
				refused++
			}
		}
	}
	t.Logf("delivered %d, swallowed %d, auto switches %d, not-sent %d", delivered, swallowed, auto, refused)
	if delivered < 100 || swallowed < 20 || auto < 20 {
		t.Fatalf("the property ran vacuously: delivered %d, swallowed %d, auto %d", delivered, swallowed, auto)
	}
}

// RO-91b F4: the KeyMsg that arms is swallowed whole, however many chords the shell splits it into.
func TestM5ArmingKeyMsgIsSwallowedWhole(t *testing.T) {
	f := openFocus(t, Options{})
	f.line("brainstem")
	f.frame()
	msg := []shell.Chord{"a", "b", "enter"}
	f.v.Intercept(msg, true)
	for _, c := range msg {
		f.s.Key(c)
	}
	if len(f.log) != 0 || f.v.Unarmed() {
		t.Fatalf("the arming KeyMsg: log %v, unarmed %v", f.log, f.v.Unarmed())
	}
	f.frame()
	f.press("b")
	if len(f.log) != 1 || f.log[0] != (typed{local("brainstem"), "b"}) {
		t.Fatalf("the next KeyMsg: log %v", f.log)
	}
}

// RO-91b F7: the class is the newest fleet read's at the Tick. A dialog the 2 s poll has not yet
// reported is not seen: the switch applies, with the side unarmed.
func TestM5DialogAtTheTickIsBoundByTheLastRead(t *testing.T) {
	for _, read := range []bool{true, false} {
		f := openFocus(t, Options{})
		f.press("j")
		f.line("brainstem")
		if read {
			f.setClass("brainstem", "dialog")
		}
		f.wait(QuietFor)
		applied := f.work() == local("brainstem")
		if applied == read || (applied && !f.v.Unarmed()) {
			t.Fatalf("dialog read %v: applied %v, unarmed %v", read, applied, f.v.Unarmed())
		}
	}
}

// RO-91b F3: names reach notices and completions through sanitize.
func TestFocusNamesAreSanitized(t *testing.T) {
	const bad = "\u202e\u200b\u2028"
	f := openFocus(t, Options{})
	d := f.data()
	fl := *d.Fleet
	fl.Agents = append(append([]stemd.FleetRow(nil), fl.Agents...), stemd.FleetRow{Session: "a\u202eb\u200bc\u2028d", Pane: "working"})
	d.Fleet = &fl
	f.s.Handle(d)
	all := strings.Join(f.v.Sessions(), "\n")
	if !strings.Contains(all, "a?b?c?d") || strings.ContainsAny(all, bad) {
		t.Errorf("completions: %q", all)
	}
	f.v.say(keyName(stemd.Target{Session: "x\u202ey", Host: "h\u2028i"}) + ": " + InsideRefusal)
	if n := f.v.fs.note; !strings.HasPrefix(n, "x?y@h?i: ") || strings.ContainsAny(n, bad) {
		t.Errorf("notice: %q", n)
	}
}

// RO-91b F6: a target the fleet dropped and lists again is reconnecting, not gone.
func TestGoneTargetThatReturnsIsReconnecting(t *testing.T) {
	f := openFocus(t, Options{})
	f.s.Handle(f.data())
	ms := f.v.newMirror(local("brainstem"), Watch, "")
	f.v.put(Watch, ms)
	without := f.data()
	fl := *without.Fleet
	fl.Agents = nil
	for _, r := range without.Fleet.Agents {
		if r.Session != "brainstem" {
			fl.Agents = append(fl.Agents, r)
		}
	}
	without.Fleet = &fl
	without.Index, without.NoIndex = nil, true // as through the door
	f.v.data = without
	f.v.refresh()
	if ms.m.State() != mirror.Gone {
		t.Fatalf("dropped: state %v", ms.m.State())
	}
	f.s.Handle(f.data())
	if ms.m.State() != mirror.Reconnecting {
		t.Fatalf("returned: state %v", ms.m.State())
	}
}

// With the list filtered the screen says esc clears the filter, so it does, before a held switch.
func TestEscClearsTheFilterBeforeAHeldSwitch(t *testing.T) {
	f := openFocus(t, Options{})
	f.line("daisy") // a dialog: held until he says
	f.press("/", "b", "enter")
	if f.v.FilterText() != "b" || f.heldOn() != "daisy" {
		t.Fatalf("filter %q, held %q", f.v.FilterText(), f.heldOn())
	}
	f.press("esc")
	if f.v.FilterText() != "" || f.heldOn() != "daisy" {
		t.Fatalf("first esc: filter %q, held %q", f.v.FilterText(), f.heldOn())
	}
	f.press("esc")
	if f.heldOn() != "" {
		t.Fatalf("second esc: held %q", f.heldOn())
	}
}

// A name with no host means a running session, this machine's first.
func TestNamedPrefersARunningSession(t *testing.T) {
	r := open(t, Options{}).load()
	row := func(host string, live bool) fleet.PickRow {
		return fleet.PickRow{Key: host + "/twin", Target: stemd.Target{Host: stemd.Name(host), Session: "twin"}, Live: live}
	}
	twin := stemd.Target{Session: "twin"}
	far := stemd.Target{Host: "maple", Session: "twin"}
	for _, c := range []struct {
		name   string
		rows   []fleet.PickRow
		want   stemd.Target
		others int
		err    string
	}{
		{"dead here, running there", []fleet.PickRow{row("", false), row("maple", true)}, far, 0, ""},
		{"running there, dead on a third", []fleet.PickRow{row("maple", true), row("laptop", false)}, far, 0, ""},
		{"running here and there", []fleet.PickRow{row("maple", true), row("", true)}, twin, 1, ""},
		{"running on two others", []fleet.PickRow{row("maple", true), row("laptop", true)}, twin, 0, "twin is on 2 machines: add @host"},
		{"nowhere", nil, twin, 0, "no session twin"},
	} {
		r.v.rows = c.rows
		got, others, err := r.v.named(twin)
		text := ""
		if err != nil {
			text = err.Error()
		}
		if got != c.want || others != c.others || text != c.err {
			t.Errorf("%s: %v, %d others, %q", c.name, got, others, text)
		}
	}
}

// A dialog in a second window holds the switch, as the list says that the session needs him.
func TestM5DialogInAnotherWindowHolds(t *testing.T) {
	f := openFocus(t, Options{})
	fl := *f.base.Fleet
	fl.Agents = append(append([]stemd.FleetRow(nil), fl.Agents...),
		stemd.FleetRow{Session: "brainstem", Window: "@99", Pane: "dialog"})
	f.base.Fleet = &fl
	f.s.Handle(f.data())
	f.line("brainstem")
	f.wait(5 * time.Minute)
	if _, isFleet := f.v.Occupant(Work).(fleetSide); !isFleet {
		t.Fatal("the clock applied a switch to a session with a dialog in its second window")
	}
	f.mustFrame("focus → brainstem held: it is showing a dialog (shift+F to switch)")
}

// The line above the status line is yellow only when a session needs him.
func TestNoticeIsYellowOnlyForNeedsYou(t *testing.T) {
	const yellow, bold = "\x1b[33m", "\x1b[1m"
	const offer = "shift+F: show brainstem (fleet's focus) in the "
	for class, want := range map[string]string{"dialog": yellow, "prompt-idle": bold} {
		f := startRig(t, "bosun", at)
		f.setClass(dialogSession, class)
		f.s.Handle(FocusMsg{Focus: stemd.Focus{Session: "brainstem", Source: "stem-focus", TS: 1}, Start: true})
		if got := f.s.Render(160, 48); !strings.Contains(got, want+offer) {
			t.Errorf("%s: no %q:\n%q", class, want+offer, got)
		}
	}
	f := openFocus(t, Options{})
	f.line(dialogSession) // held: that session is showing a dialog
	if got := f.s.Render(160, 48); !strings.Contains(got, yellow+"focus → "+dialogSession+" held") {
		t.Errorf("held:\n%q", got)
	}
}

// A switch that waits for shift+F is not offered once he has opened that session himself.
func TestNoOfferOfWhatIsShown(t *testing.T) {
	offered := func(work state.Target) *frig {
		f := openFocus(t, Options{Store: &memStore{s: state.State{TwoUp: state.TwoUp{Work: work}}}})
		f.s.Handle(FocusMsg{Focus: stemd.Focus{Session: "brainstem", Source: "stem-focus", TS: 1}, Start: true})
		return f
	}
	gone := func(step string, f *frig) {
		t.Helper()
		if fr := f.frame(); f.heldOn() != "" || strings.Contains(fr, "shift+F: show") {
			t.Errorf("%s: held %q:\n%s", step, f.heldOn(), fr)
		}
	}
	bosun := state.Target{Session: "bosun", At: at}

	f := offered(bosun)
	f.press("c")
	f.mustWork("conductor")
	f.press("f")
	if f.heldOn() != "brainstem" {
		t.Fatal("another session, or the list, took the offer away")
	}
	f.selectRow("fabric/brainstem")
	f.press("enter")
	f.mustWork("brainstem")
	gone("enter", f)

	f = offered(bosun)
	f.v.put(Watch, f.v.newMirror(local("brainstem"), Watch, ""))
	f.press("x")
	f.mustWork("brainstem")
	gone("swap", f)

	me := self(demo(t))
	if me == "" {
		t.Fatal("the demo does not name this machine")
	}
	gone("named with this machine's host", offered(state.Target{Session: "brainstem", Host: string(me), At: at}))

	f = openFocus(t, Options{})
	f.line(dialogSession) // held: only shift+F applies it
	f.selectRow("fabric/" + dialogSession)
	f.press("enter")
	f.mustWork(dialogSession)
	gone("a dialog he opened", f)
	if f.v.Unarmed() {
		t.Error("his own switch left the side unarmed")
	}
}
