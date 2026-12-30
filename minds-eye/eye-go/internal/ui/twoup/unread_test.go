package twoup

import (
	"slices"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// watching is a two-up that starts with t in its second panel.
func watching(t *testing.T, tg stemd.Target) *rig {
	t.Helper()
	return open(t, Options{Store: &memStore{s: state.State{TwoUp: state.TwoUp{
		Watching: state.Target{Host: string(tg.Host), Session: string(tg.Session)},
	}}}})
}

// unreached is d as through the door, from a stemd that could not read installer's machine.
func unreached(d *fleet.Data, bearer stemd.Name) {
	d.Index, d.NoIndex = nil, true
	fed := *d.Federation
	fed.Runners = slices.Clone(fed.Runners)
	for i := range fed.Runners {
		if r := &fed.Runners[i]; r.Runner == installer.Host {
			r.Reachable, r.Bearer, r.Sessions = false, bearer, nil
		}
	}
	d.Federation = &fed
}

// A session is called gone only when every read that would list it has come in.
func TestGoneNeedsTheReadsThatListIt(t *testing.T) {
	noIndex := func(d *fleet.Data) { d.Index = nil } // not read
	door := func(d *fleet.Data) { d.Index, d.NoIndex = nil, true }
	retired := local("demo-retired")
	farRetired := stemd.Target{Host: "greenhouse", Session: "demo-retired"}
	for _, c := range []struct {
		name string
		t    stemd.Target
		cut  func(*fleet.Data)
		gone bool
	}{
		{"all read", retired, func(*fleet.Data) {}, true},
		{"all read, far", farRetired, func(*fleet.Data) {}, true},
		{"door", retired, door, true},
		{"door, far", farRetired, door, true},
		{"a machine stemd does not know", stemd.Target{Host: "nowhere", Session: "x"}, door, true},
		{"index not read", retired, noIndex, false},
		{"index not read, far", farRetired, noIndex, false},
		{"fleet not read", retired, func(d *fleet.Data) { d.Fleet = nil }, false},
		{"federation not read", installer, func(d *fleet.Data) { door(d); d.Federation = nil }, false},
		{"machine not reached", installer, func(d *fleet.Data) { unreached(d, "pin") }, false},
	} {
		d := demo(t)
		c.cut(&d)
		r := watching(t, c.t)
		r.s.Handle(d)
		ms := r.v.Occupant(Watch).(*mirrorSide)
		if got := ms.m.State() == mirror.Gone; got != c.gone || ms.missing != c.gone {
			t.Errorf("%s: gone %v, missing %v", c.name, got, ms.missing)
		}
		if f := r.frame(); strings.Contains(f, GoneLine) != c.gone {
			t.Errorf("%s:\n%s", c.name, f)
		}
		if bar, _ := r.v.Headline(58, 20); strings.Contains(plain(bar), goneMark) != c.gone {
			t.Errorf("%s: %q", c.name, plain(bar))
		}
		if r.v.newMirror(c.t, Watch, "").missing != c.gone {
			t.Errorf("%s: a new mirror differs", c.name)
		}
	}
}

// With a list unread, the session's own screen may still say that it is gone, and that it is back.
func TestGoneFromTheScreenItself(t *testing.T) {
	d, tg := demo(t), local("demo-retired")
	d.Index = nil
	r := watching(t, tg)
	r.s.Handle(d)
	r.s.Handle(mirror.FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameGone, Target: tg}})
	r.s.Handle(d)
	if f := r.frame(); !strings.Contains(f, GoneLine) {
		t.Errorf("not gone:\n%s", f)
	}
	r.s.Handle(mirror.FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: tg, Cols: 9, Rows: 1, Text: "back here"}})
	r.s.Handle(d)
	if f := r.frame(); strings.Contains(f, GoneLine) || !strings.Contains(f, "back here") {
		t.Errorf("not back:\n%s", f)
	}
}

// A typed name is not called unknown while a list that may have it is unread.
func TestNamedWaitsForTheLists(t *testing.T) {
	d := demo(t)
	d.Index, d.NoIndex, d.Federation = nil, true, nil
	r := open(t, Options{})
	r.s.Handle(d)
	for _, tg := range []stemd.Target{installer, local("demo-game")} {
		if _, _, err := r.v.named(tg); err == nil || err.Error() != "sessions not all read yet: try again" {
			t.Errorf("%v: %v", tg, err)
		}
	}
	for _, c := range []struct {
		t      stemd.Target
		bearer stemd.Name
		want   string
	}{
		{installer, "pin", "greenhouse was not read: :runners says why"},
		{local("demo-game"), "pin", "not found, but greenhouse was not read"},
		{local("demo-game"), "withheld", "no session demo-game"}, // that machine never lets the eye in
		{stemd.Target{Host: "maple", Session: "nobody"}, "pin", "no session nobody@maple"},
	} {
		d := demo(t)
		unreached(&d, c.bearer)
		r := open(t, Options{})
		r.s.Handle(d)
		if _, _, err := r.v.named(c.t); err == nil || err.Error() != c.want {
			t.Errorf("%v %s: %v, want %q", c.t, c.bearer, err, c.want)
		}
	}
}

// Where one panel fits, the keys that arrange two say so and change nothing.
func TestArrangingKeysInTabs(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(58, 20)
	r.s.Handle(shell.StatusMsg{Conn: "read-only", Pinned: true})
	r.frame()
	orient, ratio := r.v.Orientation(), r.v.Ratio()
	for _, k := range []string{"|", "=", "z"} {
		r.keys(k)
		if f := r.frame(); r.s.Message() != onePanelText || !strings.Contains(f, onePanelText) {
			t.Errorf("%s: %q:\n%s", k, r.s.Message(), f)
		}
		if r.v.Orientation() != orient || r.v.Ratio() != ratio || r.v.Zoomed() {
			t.Errorf("%s changed the panels", k)
		}
	}
	r.s.Resize(80, 24)
	r.frame()
	if r.keys("z"); !r.v.Zoomed() || r.s.Message() == onePanelText {
		t.Errorf("80x24: zoomed %v, %q", r.v.Zoomed(), r.s.Message())
	}
}

// `]` does not call a session "not running" while its machine is unread.
func TestNextWatchedDoesNotGuess(t *testing.T) {
	r := open(t, Options{})
	cut, back := demo(t), demo(t)
	unreached(&cut, "pin")
	unreached(&back, "pin")
	for i := range back.Federation.Runners { // read again, without the session
		back.Federation.Runners[i].Reachable = true
	}
	r.s.Handle(cut)
	r.frame()
	r.v.SetWatchList([]stemd.Target{installer, local("bosun")})
	next := func(want stemd.Target, msg string) {
		t.Helper()
		r.keys("]")
		if got := r.s.Message(); target(Watch, r.v) != want || got != msg {
			t.Errorf("watching %v, %q, want %v, %q", target(Watch, r.v), got, want, msg)
		}
	}
	next(local("bosun"), "skipped demo-game@greenhouse (state not read)")
	next(local("bosun"), "no other watched session is known to run")
	r.s.Handle(back)
	next(local("bosun"), "skipped demo-game@greenhouse (not running)")
	next(local("bosun"), "no other watched session is running")
	r.s.Handle(demo(t))
	next(installer, "")
}

// Where one panel fits, no chip or bottom line offers a key that arranges two; `?` still lists them.
func TestNoArrangingHintsInTabs(t *testing.T) {
	r := open(t, Options{}).load()
	r.keys("tab") // the empty panel: few keys, so z has a chip
	r.s.Resize(80, 24)
	if f := r.frame(); !strings.Contains(f, "<z> zoom") || !strings.Contains(f, "<|> side/stack") {
		t.Errorf("80x24:\n%s", f)
	}
	r.s.Resize(58, 24)
	if f := r.frame(); strings.Contains(f, "<z>") || strings.Contains(f, "<|>") {
		t.Errorf("58x24:\n%s", f)
	}
	r.keys("?")
	if f := r.s.Top().View(200, 200); !strings.Contains(f, "zoom") || !strings.Contains(f, "side/stack") {
		t.Errorf("not in ?:\n%s", f)
	}
	r.keys("esc")
	for _, c := range []struct {
		w, h int
		want bool
	}{{120, 19, false}, {160, 48, true}} {
		r.s.Resize(c.w, c.h)
		r.frame()
		f := r.v.Footer(200)
		if strings.Contains(f, "z full size") != c.want || strings.Contains(f, "| stack") != c.want {
			t.Errorf("%dx%d: %q", c.w, c.h, f)
		}
	}
}

// Under 100 columns `|` changes nothing on the screen, so it says what it saved.
func TestStackKeyAnswersWhenAlreadyStacked(t *testing.T) {
	r := open(t, Options{}).load()
	r.s.Resize(80, 24)
	r.frame()
	for _, want := range []string{
		"already stacked; saved for 100 columns and wider too",
		"side by side is saved; under 100 columns the sides stay stacked",
	} {
		if r.keys("|"); r.s.Message() != want {
			t.Errorf("%q, want %q", r.s.Message(), want)
		}
	}
	r.s.Resize(160, 48)
	r.frame()
	if r.keys("|"); r.s.Message() != "" {
		t.Errorf("160x48: %q", r.s.Message())
	}
}
