// Package vt holds a mirror as cells, not strings (EPIC-eye-core decision 9), so that cropping,
// panning and the edge markers never split a wide rune or an SGR run.
//
// ParseSGR is the only way pane text becomes drawable (decision 8): it keeps printable text and
// SGR, and drops every other escape sequence and control. Cell widths use the measure sanitize,
// lipgloss v1 and Bubble Tea v1 use (github.com/charmbracelet/x/ansi).
//
// The package is pure.
package vt

// MaxCols and MaxRows bound what a hostile or broken server can make a grid hold. A wider line
// is cut; of a longer text the last MaxRows rows are kept.
const (
	MaxCols = 1000
	MaxRows = 10000
)

// ColorKind says how the source wrote a colour, so it is written back the same way.
type ColorKind uint8

// The colour kinds. The zero value is the terminal's default colour.
const (
	ColorDefault ColorKind = iota
	ColorBasic             // one of the 16, written as 30-37, 90-97 (40-47, 100-107)
	ColorIndexed           // 38;5;n or 48;5;n
	ColorRGB               // 38;2;r;g;b or 48;2;r;g;b
)

// Color is a foreground or background colour.
type Color struct {
	Kind    ColorKind
	Index   uint8 // ColorBasic (0-15) and ColorIndexed
	R, G, B uint8 // ColorRGB
}

// Attr is a set of attribute flags.
type Attr uint8

// The attributes a cell can carry.
const (
	Bold Attr = 1 << iota
	Dim
	Italic
	Underline
	Reverse
)

// Style is how a cell is drawn. The zero value is the terminal's default.
type Style struct {
	FG, BG Color
	Attrs  Attr
}

// Cell is one terminal column. Text is one grapheme cluster (a rune, with any combining marks).
// A wide cluster has Width 2 and is followed by a cell of Width 0 and no Text.
type Cell struct {
	Text  string
	Width int
	Style Style
}

func blank(s Style) Cell { return Cell{Text: " ", Width: 1, Style: s} }

// visible reports whether the cell shows anything on an empty screen.
func (c Cell) visible() bool {
	if c.Width == 0 {
		return false // its leading cell answers
	}
	return c.Text != " " || c.Style.BG.Kind != ColorDefault || c.Style.Attrs&(Reverse|Underline) != 0
}

// Grid is a rectangle of cells. The zero value is empty. A Grid is not changed after it is made.
type Grid struct {
	cols int
	rows [][]Cell // each at most cols long; the rest of a row is blank
}

// Cols is the grid's width.
func (g Grid) Cols() int { return g.cols }

// Rows is the grid's height.
func (g Grid) Rows() int { return len(g.rows) }

// At returns the cell at column x, row y; outside what was written it is a default blank.
func (g Grid) At(x, y int) Cell {
	if y < 0 || y >= len(g.rows) || x < 0 || x >= len(g.rows[y]) {
		return blank(Style{})
	}
	return g.rows[y][x]
}

// Crop returns the w by h rectangle whose top left is (x, y). What lies outside the grid is
// blank. A wide cluster cut by either edge becomes a blank in its own style.
func (g Grid) Crop(x, y, w, h int) Grid {
	w, h = clamp(w, 0, MaxCols), clamp(h, 0, MaxRows)
	out := Grid{cols: w, rows: make([][]Cell, h)}
	for j := range out.rows {
		out.rows[j] = g.span(x, y+j, w)
	}
	return out
}

// span is w cells of row y starting at column x, with no half of a wide cluster.
func (g Grid) span(x, y, w int) []Cell {
	row := make([]Cell, w)
	for i := range row {
		row[i] = g.At(x+i, y)
	}
	if w == 0 {
		return row
	}
	if row[0].Width == 0 {
		row[0] = blank(row[0].Style)
	}
	if row[w-1].Width == 2 {
		row[w-1] = blank(row[w-1].Style)
	}
	return row
}

// end is one past the last visible column of row y.
func (g Grid) end(y int) int {
	if y < 0 || y >= len(g.rows) {
		return 0
	}
	row := g.rows[y]
	for x := len(row) - 1; x >= 0; x-- {
		if row[x].visible() {
			return x + row[x].Width
		}
	}
	return 0
}

func clamp(v, lo, hi int) int { return min(max(v, lo), hi) }
