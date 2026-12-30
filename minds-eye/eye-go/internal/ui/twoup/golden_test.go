package twoup

import (
	"context"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// demoFrame is the demo's pane of target as a frame message: the spike's panes (spike/twoup.py's
// conductor and brainstem text) as fakestemd.Demo serves them, one capture 104 columns wide.
func demoFrame(t *testing.T, target stemd.Target) mirror.FrameMsg {
	t.Helper()
	c := stemd.New(stemd.NewFake(fakestemd.Demo()), stemd.Options{})
	defer c.Close()
	sc, err := c.Screen(context.Background(), target, 0)
	if err != nil {
		t.Fatal(err)
	}
	return mirror.FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: target, Cols: sc.Cols, Rows: sc.Rows,
		Text: sc.Text, Remote: target.Host != ""}}
}

// goldenRig is the two-up of spike screens 5 to 8 over the demo: the header's counts are the
// demo's (12 sessions, where the spike's status line says 14; 3 asks).
func goldenRig(t *testing.T, st state.TwoUp) *rig {
	t.Helper()
	d := demo(t)
	store := memStore{s: state.State{TwoUp: st}}
	r := open(t, Options{Store: &store, Now: func() time.Time { return unix(d.Now) }})
	r.load()
	r.s.Handle(shell.ContextMsg{Host: "fabric", Stemd: "fabric", Healthy: true, Asks: 3})
	r.s.Handle(shell.StatusMsg{Conn: "stemd fabric ✓", Counts: "12 sessions · 3 asks"})
	r.s.Handle(demoFrame(t, local("conductor")))
	r.s.Handle(demoFrame(t, local("brainstem")))
	return r
}

// memStore is a Store in memory.
type memStore struct{ s state.State }

func (m *memStore) Load() (state.State, []string) { return m.s, nil }
func (m *memStore) Update(f func(*state.State)) error {
	f(&m.s)
	return nil
}

// TestGoldenScreen5 is spike screen 5: side by side, the Conductor on the work side (a mirror in
// the read-only build, focused) and brainstem watched, live.
func TestGoldenScreen5(t *testing.T) {
	r := goldenRig(t, state.TwoUp{
		Work:     state.Target{Session: "conductor"},
		Watching: state.Target{Session: "brainstem"},
	})
	for _, size := range []golden.Size{{W: golden.WideW, H: golden.WideH}, {W: golden.MediumW, H: golden.MediumH}} {
		golden.Assert(t, "screen5_"+size.String(), golden.Frame(r.s, size.W, size.H))
	}
}

// TestGoldenScreen6 is spike screen 6: stacked, the fleet list on the work side (in its compact
// form, the side being under 12 rows) and the focused session watched below.
func TestGoldenScreen6(t *testing.T) {
	r := goldenRig(t, state.TwoUp{
		Orientation: state.OrientStack,
		Ratio:       state.Ratio{Side: 0.5, Stack: 0.25},
		Watching:    state.Target{Session: "brainstem"},
	})
	for _, size := range []golden.Size{{W: golden.WideW, H: golden.WideH}, {W: golden.MediumW, H: golden.MediumH}} {
		golden.Assert(t, goldenName("screen6_"+size.String()), golden.Frame(r.s, size.W, size.H))
	}
}
