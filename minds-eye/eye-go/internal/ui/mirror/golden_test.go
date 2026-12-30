package mirror

import (
	"context"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// spikePane is brainstem's pane as fakestemd.Demo serves it: spike/twoup.py's mirror text (and
// render.py's peek), one capture 104 columns wide and 15 rows, so a side of the two-up crops it.
func spikePane(t *testing.T) stemd.Screen {
	t.Helper()
	c := stemd.New(stemd.NewFake(fakestemd.Demo()), stemd.Options{})
	defer c.Close()
	sc, err := c.Screen(context.Background(), stemd.Target{Session: "brainstem"}, 0)
	if err != nil {
		t.Fatal(err)
	}
	return sc
}

var goldenNow = time.Date(2026, 12, 23, 14, 3, 7, 0, time.UTC)

func goldenMirror(tt *testing.T, t stemd.Target, side Side, h Header) *Model {
	sc := spikePane(tt)
	m := New(Options{Target: t, Side: side, Now: func() time.Time { return goldenNow }})
	m.SetHeader(h)
	m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: t, Cols: sc.Cols, Rows: sc.Rows,
		Text: sc.Text, Cursor: stemd.Some(stemd.Cursor{X: 2, Y: sc.Rows - 1, Visible: true})}})
	return m
}

// brainstem is the demo's header for brainstem: fabric, galaxy-brain, claude, working, 2 s ago.
var brainstem = Header{Host: "fabric", Project: "galaxy-brain", Harness: "claude", State: "● working", Class: "working", Active: goldenNow.Add(-2 * time.Second)}

// TestGoldenScreen5Right is the right box of spike screen 5 at 160x48: brainstem watched, live, 80
// by 42 (the two-up's even split under the shell's header, breadcrumbs, prompt and status lines).
func TestGoldenScreen5Right(t *testing.T) {
	m := goldenMirror(t, stemd.Target{Session: "brainstem"}, Watch, brainstem)
	golden.Assert(t, "screen5_right_80x42", golden.Frame(m, 80, 42))
}

// TestGoldenScreen8 is the box of spike screen 8 at 58x20 (tabs): brainstem on the watch side,
// shown alone, live, 58 by 16. The pane (15 rows) is taller than the box's 14: it is
// bottom-anchored, so its first line is cut and the prompt stays.
func TestGoldenScreen8(t *testing.T) {
	m := goldenMirror(t, stemd.Target{Session: "brainstem"}, Watch, brainstem)
	golden.Assert(t, "screen8_58x16", golden.Frame(m, 58, 16))
}
