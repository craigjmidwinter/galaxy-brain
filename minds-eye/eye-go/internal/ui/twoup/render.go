package twoup

import (
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/layout"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// The shell's rows around a view's body: the header (three lines, one under
// shell.SmallHeight), the breadcrumb line above; the prompt and status lines below.
const (
	bigTop   = 4
	smallTop = 2
	bottom   = 2
)

// BodyTop is the terminal row where a view's body starts, for a terminal termH rows high. The
// wiring uses it to put a mouse event in the body's coordinates.
func BodyTop(termH int) int {
	if termH < shell.SmallHeight {
		return smallTop
	}
	return bigTop
}

// MouseKind is what the mouse did.
type MouseKind int

// The mouse events the two-up uses.
const (
	MousePress MouseKind = iota
	MouseMotion
	MouseRelease
)

// Mouse is a mouse event in the body's coordinates (column X, row Y from the body's top left).
// The wiring converts the terminal's events and sends them only while the two-up is on top.
type Mouse struct {
	X, Y int
	Kind MouseKind
}

// input is layout's input for the current state, in terminal rows.
func (v *View) input() layout.Input {
	return layout.Input{Orientation: v.orient, Ratio: v.ratio, Zoom: v.zoom, Focus: layout.Side(v.focus),
		Top: v.top, Bottom: bottom}
}

// View draws the two sides in w by h cells: the body the shell gives the root view. The mode is
// chosen from the whole terminal's size (decision 3), which the body's height tells.
func (v *View) View(w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	termH, top := h+bigTop+bottom, bigTop
	if termH < shell.SmallHeight {
		termH, top = h+smallTop+bottom, smallTop
	}
	v.termW, v.termH, v.top = w, termH, top
	if tooSmall(w, termH) {
		v.blank()
		s := tooSmallText(w, h)
		return s + strings.Repeat("\n", h-1-strings.Count(s, "\n"))
	}
	in := v.input()
	r := layout.Split(w, termH, in)
	// A hidden side that wants him, a held focus switch or a focus note gets one line above the
	// status line.
	ask, role := v.notice(r), "message"
	if v.waits(r) {
		role = "warning"
	}
	if ask != "" && h > 1 {
		in.Bottom++
		r = layout.Split(w, termH, in)
	} else {
		ask = ""
	}
	for _, rc := range []*layout.Rect{&r.Left, &r.Right, &r.Divider, &r.TabBar} {
		if !rc.Empty() {
			rc.Y -= top
		}
	}
	v.rects = r
	v.show(r)
	v.drew()

	canvas := make([][]string, h) // per row, the boxes' pieces left to right
	place := func(p Place, rc layout.Rect) {
		if rc.Empty() {
			return
		}
		lines := strings.Split(v.box(p, rc.W, rc.H), "\n")
		for i, l := range lines {
			if y := rc.Y + i; y >= 0 && y < h {
				canvas[y] = append(canvas[y], l)
			}
		}
	}
	place(Work, r.Left)
	if !r.Divider.Empty() && r.Mode == layout.ModeSide {
		for y := r.Divider.Y; y < r.Divider.Y+r.Divider.H && y < h; y++ {
			canvas[y] = append(canvas[y], " ")
		}
	}
	place(Watch, r.Right)
	out := make([]string, h)
	for y, parts := range canvas {
		out[y] = strings.Join(parts, "")
	}
	if ask != "" {
		out[h-1] = v.paint.Paint(role, table.Truncate(ask, w))
	}
	return strings.Join(out, "\n")
}

// blank is a render with no side drawn: nothing to hit, every mirror hidden.
func (v *View) blank() {
	v.rects = layout.Rects{}
	v.show(v.rects)
	v.fs.drawn = drawn{}
}

// drawPicker is View with the watch picker's box, focused, on the watch side; nothing changes.
func (v *View) drawPicker(w, h int, title string, body func(w, h int) []string) string {
	side, focus, zoom := v.sides[Watch], v.focus, v.zoom
	defer func() { v.sides[Watch], v.focus, v.zoom = side, focus, zoom }()
	v.sides[Watch], v.focus, v.zoom = pickerSide{title, body}, Watch, false
	return v.View(w, h)
}

// focusMark is in the top edge of the panel with the keyboard, so that this does not rest on colour.
const focusMark = "►"

// box draws the occupant of p with its border.
func (v *View) box(p Place, w, h int) string {
	s := v.sides[p]
	if f, ok := s.(fleetSide); ok {
		f.v.SetAway(p != v.focus)
	}
	out := mirror.DrawBox(v.paint, s.Title(), s.Body(max(w-2, 0), max(h-2, 0)), w, h, v.borderRole(p))
	if p == v.focus && w >= 3 && h >= 3 { // DrawBox draws no border in less
		out = strings.Replace(out, "┌─", "┌"+focusMark, 1)
	}
	return out
}

// borderRole is the role p's border is painted in: pane.focus on the focused side, else pane.work
// or pane.watch, each only where the user's skin changes it. The shell's defaults for those three
// are not the two-up's colours, so a role left at its default draws accent (focused) or dim.
func (v *View) borderRole(p Place) string {
	role, fallback := "pane.work", "dim"
	if p == Watch {
		role = "pane.watch"
	}
	if p == v.focus {
		role, fallback = "pane.focus", "accent"
	}
	if skin, ok := v.paint.(shell.Skin); ok && skin.Style(role) != shell.DefaultSkin().Style(role) {
		return role
	}
	return fallback
}

// show shows the subscriptions of the sides drawn and hides the others (a zoomed-away or
// tabbed-away side lets its stream go after mirror.HideAfter).
func (v *View) show(r layout.Rects) {
	for p, s := range v.sides {
		ms, ok := s.(*mirrorSide)
		if !ok || ms.sub == nil {
			continue
		}
		rc := r.Left
		if Place(p) == Watch {
			rc = r.Right
		}
		if rc.Empty() {
			ms.sub.Hide()
		} else {
			ms.sub.Show()
		}
	}
}

// mouse is a click (focus a side, or take the divider) and a drag of the divider.
func (v *View) mouse(m Mouse) {
	switch m.Kind {
	case MousePress:
		switch v.rects.HitTest(m.X, m.Y) {
		case layout.HitLeft:
			v.focus = Work
		case layout.HitRight:
			v.focus = Watch
		case layout.HitDivider:
			v.dragging = true
		}
	case MouseMotion:
		if !v.dragging {
			return
		}
		next := layout.Drag(v.termW, v.termH, v.input(), m.X, m.Y+v.top)
		if next != v.ratio {
			v.ratio = next
		}
	case MouseRelease:
		if v.dragging {
			v.dragging = false
			v.changed()
		}
	}
}
