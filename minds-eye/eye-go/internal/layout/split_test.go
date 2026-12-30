package layout

import (
	"fmt"
	"math"
	"testing"
)

// wantMode restates decision 3 with its own numbers, so a changed constant fails the table.
func wantMode(w, h int, orientation string) Mode {
	if w < 60 || h < 20 {
		return ModeTabs
	}
	if w < 100 {
		return ModeStack
	}
	if orientation == "stack" {
		return ModeStack
	}
	return ModeSide
}

// tiles checks that the non-empty parts lie inside area, do not overlap and add up to it.
func tiles(area Rect, parts ...Rect) error {
	sum := 0
	for i, p := range parts {
		if p == (Rect{}) {
			continue
		}
		if p.Empty() || p.X < area.X || p.Y < area.Y || p.X+p.W > area.X+area.W || p.Y+p.H > area.Y+area.H {
			return fmt.Errorf("part %d %+v is not inside %+v", i, p, area)
		}
		sum += p.W * p.H
		for _, q := range parts[:i] {
			if p.X < q.X+q.W && q.X < p.X+p.W && p.Y < q.Y+q.H && q.Y < p.Y+p.H {
				return fmt.Errorf("%+v overlaps %+v", p, q)
			}
		}
	}
	if sum != area.W*area.H {
		return fmt.Errorf("parts cover %d cells of %d", sum, area.W*area.H)
	}
	return nil
}

// check verifies one layout of a terminal against the rules.
func check(w, h int, in Input) error {
	r := Split(w, h, in)
	if want := wantMode(w, h, in.Orientation); r.Mode != want {
		return fmt.Errorf("mode %s, want %s", r.Mode, want)
	}
	top := in.Top
	if r.Mode == ModeTabs {
		if r.TabBar != (Rect{0, 0, w, 1}) {
			return fmt.Errorf("tab bar %+v", r.TabBar)
		}
		top = max(top, 1)
	} else if r.TabBar != (Rect{}) {
		return fmt.Errorf("tab bar outside tabs: %+v", r.TabBar)
	}
	area := Rect{0, top, w, h - top - in.Bottom}
	if err := tiles(area, r.Left, r.Divider, r.Right); err != nil {
		return err
	}
	focused, other := r.Left, r.Right
	if in.Focus == Right {
		focused, other = r.Right, r.Left
	}
	if r.Mode == ModeTabs || in.Zoom {
		if focused != area || other != (Rect{}) || r.Divider != (Rect{}) {
			return fmt.Errorf("one side should fill the area: %+v", r)
		}
		return nil
	}
	switch r.Mode {
	case ModeSide:
		if r.Left.W < 30 || r.Right.W < 30 || r.Divider.W != 1 || r.Divider.H != area.H ||
			r.Divider.X != r.Left.W || r.Left.H != area.H || r.Right.H != area.H {
			return fmt.Errorf("bad side layout: %+v", r)
		}
	case ModeStack:
		if r.Left.H < 6 || r.Right.H < 6 || r.Divider.H != 1 || r.Divider.W != w ||
			r.Divider.Y != area.Y+r.Left.H || r.Left.W != w || r.Right.W != w {
			return fmt.Errorf("bad stack layout: %+v", r)
		}
	}
	return nil
}

func TestSplitTable(t *testing.T) {
	ratios := []float64{0.1, 0.5, 0.9}
	chrome := [][2]int{{0, 0}, {2, 1}}
	for w := 40; w <= 200; w++ {
		for h := 10; h <= 60; h++ {
			for _, q := range ratios {
				for _, o := range []string{"side", "stack"} {
					for _, c := range chrome {
						in := Input{Orientation: o, Ratio: Ratio{q, q}, Top: c[0], Bottom: c[1]}
						for _, v := range []struct {
							zoom  bool
							focus Side
						}{{false, Left}, {false, Right}, {true, Left}, {true, Right}} {
							in.Zoom, in.Focus = v.zoom, v.focus
							if err := check(w, h, in); err != nil {
								t.Fatalf("%dx%d %+v: %v", w, h, in, err)
							}
						}
						in.Zoom = false
						if err := checkResize(w, h, in); err != nil {
							t.Fatalf("%dx%d %+v: %v", w, h, in, err)
						}
					}
				}
			}
		}
	}
}

// checkResize steps the divider both ways: two cells each time, stopping at the clamp, and only
// the ratio of the mode on screen changes.
func checkResize(w, h int, in Input) error {
	size := func(in Input) (n, shared, least int) {
		r := Split(w, h, in)
		if r.Mode == ModeStack {
			return r.Left.H, r.Left.H + r.Right.H, 6
		}
		return r.Left.W, r.Left.W + r.Right.W, 30
	}
	mode := wantMode(w, h, in.Orientation)
	for _, steps := range []int{-1, 1} {
		got := Resize(w, h, in, steps)
		if mode == ModeTabs {
			if got != in.Ratio || Even(w, h, in) != in.Ratio {
				return fmt.Errorf("tabs changed the ratios: %+v", got)
			}
			continue
		}
		if mode == ModeSide && got.Stack != in.Ratio.Stack || mode == ModeStack && got.Side != in.Ratio.Side {
			return fmt.Errorf("resize %d changed the other orientation: %+v", steps, got)
		}
		before, shared, least := size(in)
		next := in
		next.Ratio = got
		after, _, _ := size(next)
		if want := min(max(before+2*steps, least), shared-least); after != want {
			return fmt.Errorf("resize %d: %d cells became %d, want %d", steps, before, after, want)
		}
	}
	if mode != ModeTabs {
		in.Ratio = Even(w, h, in)
		if n, shared, _ := size(in); n != (shared+1)/2 {
			return fmt.Errorf("even split gives %d of %d", n, shared)
		}
	}
	return nil
}

// The boundary sizes named in A3.
func TestSplitBoundaries(t *testing.T) {
	half := Ratio{0.5, 0.5}
	for _, c := range []struct {
		w, h                 int
		want                 Mode
		left, divider, right Rect
		tabBar               Rect
	}{
		{160, 48, ModeSide, Rect{0, 0, 80, 48}, Rect{80, 0, 1, 48}, Rect{81, 0, 79, 48}, Rect{}},
		{100, 30, ModeSide, Rect{0, 0, 50, 30}, Rect{50, 0, 1, 30}, Rect{51, 0, 49, 30}, Rect{}},
		{99, 30, ModeStack, Rect{0, 0, 99, 15}, Rect{0, 15, 99, 1}, Rect{0, 16, 99, 14}, Rect{}},
		{80, 24, ModeStack, Rect{0, 0, 80, 12}, Rect{0, 12, 80, 1}, Rect{0, 13, 80, 11}, Rect{}},
		{60, 20, ModeStack, Rect{0, 0, 60, 10}, Rect{0, 10, 60, 1}, Rect{0, 11, 60, 9}, Rect{}},
		{58, 20, ModeTabs, Rect{0, 1, 58, 19}, Rect{}, Rect{}, Rect{0, 0, 58, 1}},
		{59, 20, ModeTabs, Rect{0, 1, 59, 19}, Rect{}, Rect{}, Rect{0, 0, 59, 1}},
		{60, 19, ModeTabs, Rect{0, 1, 60, 18}, Rect{}, Rect{}, Rect{0, 0, 60, 1}},
	} {
		got := Split(c.w, c.h, Input{Orientation: "side", Ratio: half})
		want := Rects{Mode: c.want, Left: c.left, Divider: c.divider, Right: c.right, TabBar: c.tabBar}
		if got != want {
			t.Errorf("%dx%d:\n got %+v\nwant %+v", c.w, c.h, got, want)
		}
	}
}

// A forced mode leaves the input alone, so widening the terminal returns to the choice.
func TestForcedModeReturns(t *testing.T) {
	in := Input{Orientation: "side", Ratio: Ratio{0.6, 0.4}}
	for _, c := range []struct {
		w    int
		want Mode
	}{{160, ModeSide}, {80, ModeStack}, {50, ModeTabs}, {160, ModeSide}} {
		if got := Split(c.w, 40, in).Mode; got != c.want {
			t.Errorf("width %d: %s, want %s", c.w, got, c.want)
		}
	}
}

func TestBadRatioAndOrientation(t *testing.T) {
	want := Split(160, 48, Input{Orientation: "side", Ratio: Ratio{0.5, 0.5}})
	for _, q := range []float64{0, 1, -3, 7, math.NaN(), math.Inf(1)} {
		if got := Split(160, 48, Input{Ratio: Ratio{q, q}}); got != want {
			t.Errorf("ratio %v: %+v", q, got)
		}
	}
}

// Sizes no terminal should give must not produce negative rectangles.
func TestDegenerateSizes(t *testing.T) {
	for _, s := range [][2]int{{0, 0}, {1, 1}, {-5, -5}, {200, 20}} {
		for _, o := range []string{"side", "stack"} {
			in := Input{Orientation: o, Top: 12, Bottom: 8}
			r := Split(s[0], s[1], in)
			for _, p := range []Rect{r.Left, r.Right, r.Divider, r.TabBar} {
				if p != (Rect{}) && (p.W <= 0 || p.H <= 0) {
					t.Errorf("%v %s: %+v", s, o, r)
				}
			}
			Resize(s[0], s[1], in, 1)
			Drag(s[0], s[1], in, 3, 3)
		}
	}
}

func TestHitTestEveryCell(t *testing.T) {
	for _, s := range [][2]int{{160, 48}, {100, 30}, {80, 24}, {58, 20}} {
		for _, zoom := range []bool{false, true} {
			r := Split(s[0], s[1], Input{Orientation: "side", Zoom: zoom, Focus: Right, Top: 2, Bottom: 1})
			count := map[Hit]int{}
			for y := -1; y <= s[1]; y++ {
				for x := -1; x <= s[0]; x++ {
					count[r.HitTest(x, y)]++
				}
			}
			for hit, p := range map[Hit]Rect{HitLeft: r.Left, HitRight: r.Right, HitDivider: r.Divider} {
				if count[hit] != p.W*p.H {
					t.Errorf("%v zoom=%v: %d cells are %s, want %d", s, zoom, count[hit], hit, p.W*p.H)
				}
			}
		}
	}
	r := Split(160, 48, Input{Orientation: "side"})
	for _, c := range []struct {
		x, y int
		want string
	}{{0, 0, "left"}, {79, 47, "left"}, {80, 10, "divider"}, {81, 0, "right"}, {160, 0, "none"}, {0, 48, "none"}} {
		if got := r.HitTest(c.x, c.y).String(); got != c.want {
			t.Errorf("HitTest(%d,%d) = %s, want %s", c.x, c.y, got, c.want)
		}
	}
}

func TestDrag(t *testing.T) {
	in := Input{Orientation: "side", Ratio: Ratio{0.5, 0.5}}
	for _, c := range []struct{ x, want int }{{40, 40}, {0, 30}, {500, 129}} {
		next := in
		next.Ratio = Drag(160, 48, in, c.x, 5)
		if got := Split(160, 48, next).Divider.X; got != c.want || next.Ratio.Stack != 0.5 {
			t.Errorf("drag to x=%d: divider %d, want %d (%+v)", c.x, got, c.want, next.Ratio)
		}
	}
	in.Top = 2
	next := in
	next.Ratio = Drag(80, 24, in, 5, 15)
	if got := Split(80, 24, next).Divider.Y; got != 15 || next.Ratio.Side != 0.5 {
		t.Errorf("drag to y=15: divider %d (%+v)", got, next.Ratio)
	}
	in.Zoom = true
	if got := Drag(160, 48, in, 40, 5); got != in.Ratio {
		t.Errorf("zoomed drag changed the ratios: %+v", got)
	}
}
