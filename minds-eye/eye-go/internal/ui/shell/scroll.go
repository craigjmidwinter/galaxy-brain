package shell

import (
	"fmt"
	"slices"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// Scroll is the scrolling of a view that is only lines: the view keeps one, adds its Keys to its
// own and draws through View.
type Scroll struct {
	offset int
	last   int // the furthest offset at the size last drawn
	page   int
}

// Keys are the scroll keys. At an end they say so.
func (s *Scroll) Keys() []Key {
	move := func(c Ctx, d int) {
		next := max(min(s.offset+d, s.last), 0)
		if next == s.offset {
			if d < 0 {
				c.Flash("already at the top")
			} else {
				c.Flash("already at the end")
			}
		}
		s.offset = next
	}
	return []Key{
		{Chord: "up", Label: "scroll up", Do: func(c Ctx) { move(c, -1) }},
		{Chord: "down", Label: "scroll down", Do: func(c Ctx) { move(c, 1) }},
		{Chord: "pgup", Label: "page up", Hint: -1, Do: func(c Ctx) { move(c, -max(s.page, 1)) }},
		{Chord: "pgdown", Label: "page down", Hint: -1, Do: func(c Ctx) { move(c, max(s.page, 1)) }},
	}
}

// View draws the h lines at the offset; each line must already fit w. While more are below, the
// last row says how many, the one it covers included.
func (s *Scroll) View(lines []string, w, h int, p table.Painter) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	if p == nil {
		p = table.Plain{}
	}
	s.last = max(len(lines)-h, 0)
	s.offset = min(s.offset, s.last)
	s.page = max(h-2, 1)
	out := slices.Clone(lines[s.offset:min(s.offset+h, len(lines))])
	if below := len(lines) - s.offset - h; below > 0 && h > 1 {
		out[h-1] = p.Paint(table.RoleDim, table.Truncate(fmt.Sprintf("… %d more lines · ↓ scrolls", below+1), w))
	}
	return strings.Join(out, "\n")
}
