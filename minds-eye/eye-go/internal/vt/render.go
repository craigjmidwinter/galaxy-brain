package vt

import (
	"strconv"
	"strings"

	"github.com/charmbracelet/x/ansi"
)

// The edge markers. A terminal told to draw ambiguous runes wide gets the ASCII pair, so a
// marker is always one column.
var (
	moreRight = marker("›", ">")
	moreLeft  = marker("‹", "<")
)

func marker(s, fallback string) Cell {
	if ansi.StringWidth(s) != 1 {
		s = fallback
	}
	return Cell{Text: s, Width: 1, Style: Style{Attrs: Dim}}
}

// MaxPan is the largest panX that still has something new to show in a crop w columns wide.
func (g Grid) MaxPan(w int) int {
	end := 0
	for y := range g.rows {
		end = max(end, g.end(y))
	}
	return max(end-w, 0)
}

// Render draws the grid into exactly h lines of exactly w columns, panned panX columns right.
// Nothing is reflowed. A row with something visible right of the crop has "›" in its last
// column; when panned, a row with something visible left of the crop has "‹" in its first.
//
// A grid taller than h shows the h rows that end at its last visible row, so a pane's prompt
// stays on screen. A caller that scrolls takes its rows with Crop first.
//
// Each line holds only text and SGR, and ends reset if it set any style.
func (g Grid) Render(w, h, panX int) []string {
	w, h = clamp(w, 0, MaxCols), clamp(h, 0, MaxRows)
	panX = clamp(panX, 0, MaxCols)

	last := len(g.rows)
	for last > 0 && g.end(last-1) == 0 {
		last--
	}
	top := max(last-h, 0)

	lines := make([]string, h)
	for j := range lines {
		y := top + j
		row := g.span(panX, y, w)
		if w > 0 {
			if panX > 0 && g.visibleBefore(y, panX) {
				mark(row, 0, moreLeft)
			}
			if g.end(y) > panX+w {
				mark(row, w-1, moreRight)
			}
		}
		lines[j] = line(row)
	}
	return lines
}

// visibleBefore reports whether row y shows anything that starts left of column x.
func (g Grid) visibleBefore(y, x int) bool {
	for i := 0; i < x; i++ {
		if g.At(i, y).visible() {
			return true
		}
	}
	return false
}

// mark puts m at column x, blanking the other half of a wide cluster it lands on.
func mark(row []Cell, x int, m Cell) {
	switch {
	case row[x].Width == 2 && x+1 < len(row):
		row[x+1] = blank(row[x].Style)
	case row[x].Width == 0 && x > 0:
		row[x-1] = blank(row[x-1].Style)
	}
	row[x] = m
}

func line(row []Cell) string {
	var b strings.Builder
	var cur Style
	for _, c := range row {
		if c.Width == 0 {
			continue
		}
		if c.Style != cur {
			cur = c.Style
			writeSGR(&b, cur)
		}
		b.WriteString(c.Text)
	}
	if cur != (Style{}) {
		writeSGR(&b, Style{})
	}
	return b.String()
}

// writeSGR writes the sequence that sets exactly s, whatever was set before.
func writeSGR(b *strings.Builder, s Style) {
	b.WriteString("\x1b[0")
	for _, a := range []struct {
		attr Attr
		code string
	}{{Bold, ";1"}, {Dim, ";2"}, {Italic, ";3"}, {Underline, ";4"}, {Reverse, ";7"}} {
		if s.Attrs&a.attr != 0 {
			b.WriteString(a.code)
		}
	}
	writeColor(b, s.FG, 30)
	writeColor(b, s.BG, 40)
	b.WriteByte('m')
}

// writeColor writes c as the foreground (base 30) or background (base 40).
func writeColor(b *strings.Builder, c Color, base int) {
	num := func(n int) {
		b.WriteByte(';')
		b.WriteString(strconv.Itoa(n))
	}
	switch c.Kind {
	case ColorBasic:
		if c.Index < 8 {
			num(base + int(c.Index))
		} else {
			num(base + 60 + int(c.Index) - 8)
		}
	case ColorIndexed:
		num(base + 8)
		num(5)
		num(int(c.Index))
	case ColorRGB:
		num(base + 8)
		num(2)
		num(int(c.R))
		num(int(c.G))
		num(int(c.B))
	}
}
