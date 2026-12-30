// Package layout is the geometry of the two-up view (EPIC-read-only decision 3). Everything in it
// is a pure function of the size and the input: nothing is drawn and nothing is remembered.
package layout

import "math"

// Mode is how the two sides are arranged.
type Mode string

// The three modes. ModeSide and ModeStack are also the saved orientation strings.
const (
	ModeSide  Mode = "side"  // left and right
	ModeStack Mode = "stack" // top and bottom
	ModeTabs  Mode = "tabs"  // one side at a time under a one-line tab bar
)

// Limits of decision 3, in cells.
const (
	TabsUnderWidth  = 60  // narrower is tabs
	TabsUnderHeight = 20  // lower is tabs
	SideFromWidth   = 100 // narrower is stacked, whatever the saved orientation says
	MinColumns      = 30  // least width of a side in ModeSide
	MinRows         = 6   // least height of a side in ModeStack
	Step            = 2   // cells the divider moves per resize key
)

// Side names one of the two sides. Left is the work side (the top one when stacked) and is the
// zero value; Right is the watch side (the bottom one).
type Side int

// The two sides.
const (
	Left Side = iota
	Right
)

// Ratio is the share of the left (top) side for each orientation, strictly between 0 and 1.
// Anything else, including the zero value, reads as an even split.
type Ratio struct{ Side, Stack float64 }

// Input is what Split needs from the saved state and the running view.
type Input struct {
	Orientation string // the operator's choice, "side" or "stack"; anything else reads as "side"
	Ratio       Ratio
	Zoom        bool // the focused side takes the whole area; not saved
	Focus       Side // the side with the keyboard: the one zoomed, or shown in tabs

	// Top and Bottom are rows of the terminal that belong to the caller's header and status line.
	// The mode is always chosen from the whole terminal size; the sides get the rows between.
	Top, Bottom int
}

// Rect is a block of cells, with X and Y counted from the terminal's top left corner.
type Rect struct{ X, Y, W, H int }

// Empty reports whether the rectangle holds no cell.
func (r Rect) Empty() bool { return r.W <= 0 || r.H <= 0 }

// Contains reports whether the cell at x, y is inside the rectangle.
func (r Rect) Contains(x, y int) bool {
	return !r.Empty() && x >= r.X && x < r.X+r.W && y >= r.Y && y < r.Y+r.H
}

// Rects is one layout. A part that is not shown is the zero Rect.
type Rects struct {
	Mode    Mode
	Left    Rect // the work side
	Right   Rect // the watch side
	Divider Rect // one column in ModeSide, one row in ModeStack
	TabBar  Rect // ModeTabs only: the terminal's first row
}

// Split lays out a terminal of w by h cells.
//
// In side and stack mode Left, Divider and Right tile the area between Top and Bottom exactly.
// Zoomed, the focused side is that whole area and the other two are empty; Mode does not change.
// In tabs mode TabBar is row 0, which is the header's first line when Top is at least 1, and the
// focused side takes the rows from max(Top, 1) down to Bottom.
func Split(w, h int, in Input) Rects {
	r := Rects{Mode: modeFor(w, h, in.Orientation)}
	top := max(in.Top, 0)
	if r.Mode == ModeTabs {
		r.TabBar = rect(0, 0, w, min(h, 1))
		top = max(top, 1)
	}
	area := rect(0, top, w, h-top-max(in.Bottom, 0))

	if r.Mode == ModeTabs || in.Zoom {
		if in.Focus == Right {
			r.Right = area
		} else {
			r.Left = area
		}
		return r
	}

	if r.Mode == ModeSide {
		n := first(area.W-1, MinColumns, in.Ratio.Side)
		r.Left = rect(area.X, area.Y, n, area.H)
		r.Divider = rect(area.X+n, area.Y, 1, area.H)
		r.Right = rect(area.X+n+1, area.Y, area.W-n-1, area.H)
		return r
	}
	n := first(area.H-1, MinRows, in.Ratio.Stack)
	r.Left = rect(area.X, area.Y, area.W, n)
	r.Divider = rect(area.X, area.Y+n, area.W, min(area.H-n, 1))
	r.Right = rect(area.X, area.Y+n+1, area.W, area.H-n-1)
	return r
}

func modeFor(w, h int, orientation string) Mode {
	switch {
	case w < TabsUnderWidth || h < TabsUnderHeight:
		return ModeTabs
	case w < SideFromWidth || orientation == string(ModeStack):
		return ModeStack
	}
	return ModeSide
}

// rect returns the zero Rect in place of one without cells.
func rect(x, y, w, h int) Rect {
	if w <= 0 || h <= 0 {
		return Rect{}
	}
	return Rect{x, y, w, h}
}

// first is the size of the left (top) side out of the cells the two sides share.
func first(shared, least int, ratio float64) int {
	if !(ratio > 0 && ratio < 1) { // also catches NaN
		ratio = 0.5
	}
	return clamp(int(math.Round(ratio*float64(shared))), shared, least)
}

// clamp keeps both sides at least `least` cells. Where the area is too small for that (only if
// Top and Bottom eat most of the terminal) the cells are shared evenly.
func clamp(n, shared, least int) int {
	if shared < 2*least {
		return max(shared/2, 0)
	}
	return min(max(n, least), shared-least)
}

// Resize moves the divider by steps of Step cells and returns the ratios to save: negative steps
// move it left or up (`<`), positive right or down (`>`). Only the ratio of the mode on screen
// changes, so a forced stack never touches the side ratio. In tabs, or zoomed, there is no
// divider and the ratios come back unchanged.
func Resize(w, h int, in Input, steps int) Ratio {
	r := Split(w, h, in)
	if r.Divider.Empty() {
		return in.Ratio
	}
	n := r.Left.W
	if r.Mode == ModeStack {
		n = r.Left.H
	}
	return moveTo(r, in.Ratio, n+steps*Step)
}

// Drag puts the divider under the mouse at x, y, within the clamps, and returns the ratios to
// save. It follows x side by side and y stacked. Like Resize it does nothing without a divider.
func Drag(w, h int, in Input, x, y int) Ratio {
	r := Split(w, h, in)
	switch {
	case r.Divider.Empty():
		return in.Ratio
	case r.Mode == ModeStack:
		return moveTo(r, in.Ratio, y-r.Left.Y)
	}
	return moveTo(r, in.Ratio, x-r.Left.X)
}

// moveTo returns ratio with the on-screen orientation set so that Split gives the left (top) side
// n cells, after clamping.
func moveTo(r Rects, ratio Ratio, n int) Ratio {
	shared, least, p := r.Left.W+r.Right.W, MinColumns, &ratio.Side
	if r.Mode == ModeStack {
		shared, least, p = r.Left.H+r.Right.H, MinRows, &ratio.Stack
	}
	if shared >= 2*least {
		*p = float64(clamp(n, shared, least)) / float64(shared)
	}
	return ratio
}

// Even returns the ratios with the on-screen orientation at 50/50 (`=`). In tabs they come back
// unchanged.
func Even(w, h int, in Input) Ratio {
	ratio := in.Ratio
	switch modeFor(w, h, in.Orientation) {
	case ModeSide:
		ratio.Side = 0.5
	case ModeStack:
		ratio.Stack = 0.5
	}
	return ratio
}

// Hit is what a terminal cell belongs to.
type Hit int

// The answers of HitTest. HitLeft is the work side (the top one when stacked).
const (
	HitNone Hit = iota
	HitLeft
	HitRight
	HitDivider
)

func (h Hit) String() string {
	switch h {
	case HitLeft:
		return "left"
	case HitRight:
		return "right"
	case HitDivider:
		return "divider"
	}
	return "none"
}

// HitTest says what the cell at x, y belongs to. The tab bar, the caller's header and status rows
// and cells off the terminal are HitNone.
func (r Rects) HitTest(x, y int) Hit {
	switch {
	case r.Left.Contains(x, y):
		return HitLeft
	case r.Right.Contains(x, y):
		return HitRight
	case r.Divider.Contains(x, y):
		return HitDivider
	}
	return HitNone
}
