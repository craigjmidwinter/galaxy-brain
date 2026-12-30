package twoup

import (
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/layout"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
)

// A3 (RO-90): spike screens 5 to 8 at the four sizes. Where a screen applies at a size it is a
// golden frame typed from the spike (TestGoldenScreen5, 6, 8 here and screen 7's in
// internal/ui/picker); where it does not, the frame is asserted to have fallen back as decision 3
// says. The matrix, sixteen frames:
//
//	screen               160x48       100x30       80x24             58x20
//	5 side by side       golden       golden       fallback: stack   fallback: tabs
//	6 stacked            golden       golden       golden            fallback: tabs
//	7 picker (side)      golden       golden       fallback: stack   fallback: tabs   (internal/ui/picker)
//	8 narrow             back to side back to side golden (stack)    golden (tabs)

// TestGoldenScreen6Small is screen 6 at 80x24, where stacked is also what the width forces.
func TestGoldenScreen6Small(t *testing.T) {
	r := goldenRig(t, state.TwoUp{
		Orientation: state.OrientStack,
		Ratio:       state.Ratio{Side: 0.5, Stack: 0.25},
		Watching:    state.Target{Session: "brainstem"},
	})
	golden.Assert(t, "screen6_80x24", golden.Frame(r.s, golden.SmallW, golden.SmallH))
}

// fallback asserts the frame of r at size is drawn in mode, with the box titles of the sides drawn
// (in tabs, the focused one's and the tab bar).
func fallback(t *testing.T, name string, r *rig, size golden.Size, mode layout.Mode) {
	t.Helper()
	frame := golden.Frame(r.s, size.W, size.H)[:size.H]
	plain := strings.Join(frame, "\n")
	if got := r.v.rects.Mode; got != mode {
		t.Errorf("%s at %s: mode %s, want %s (decision 3)", name, size, got, mode)
	}
	titles := strings.Count(plain, "┌─ ") + strings.Count(plain, "┌► ")
	want := 2
	if mode == layout.ModeTabs {
		want = 1
	}
	if titles != want {
		t.Errorf("%s at %s: %d boxes, want %d:\n%s", name, size, titles, want, plain)
	}
	if mode == layout.ModeStack && !strings.Contains(plain, "┌─ conductor") && !strings.Contains(plain, "┌► conductor") {
		t.Errorf("%s at %s: no work side:\n%s", name, size, plain)
	}
	t.Logf("A3 %s %s: fallback %s", name, size, mode)
}

func TestA3Fallbacks(t *testing.T) {
	small, tiny := golden.Size{W: golden.SmallW, H: golden.SmallH}, golden.Size{W: golden.TinyW, H: golden.TinyH}
	wide, medium := golden.Size{W: golden.WideW, H: golden.WideH}, golden.Size{W: golden.MediumW, H: golden.MediumH}

	// Screen 5 is side by side: under 100 columns it is stacked, under 60 tabs.
	r := screen8(t)
	fallback(t, "screen5", r, small, layout.ModeStack)
	fallback(t, "screen5", r, tiny, layout.ModeTabs)
	if r.v.Orientation() != string(layout.ModeSide) {
		t.Errorf("screen5: a forced mode was saved: %s", r.v.Orientation())
	}

	// Screen 6 is stacked: at 58x20 tabs.
	r = goldenRig(t, state.TwoUp{
		Orientation: state.OrientStack,
		Ratio:       state.Ratio{Side: 0.5, Stack: 0.25},
		Watching:    state.Target{Session: "brainstem"},
	})
	fallback(t, "screen6", r, tiny, layout.ModeTabs)

	// Screen 8 is the narrow terminal: widened, it returns to the saved side by side.
	r = screen8(t)
	r.keys("tab")
	for _, size := range []golden.Size{tiny, wide, medium} {
		mode := layout.ModeSide
		if size == tiny {
			mode = layout.ModeTabs
		}
		fallback(t, "screen8", r, size, mode)
	}
	if r.v.Focused() != Watch {
		t.Error("screen8: widening moved the focus")
	}
}
