package vt

import (
	"strings"
	"unicode"
	"unicode/utf8"

	// The same measure as internal/sanitize.
	"github.com/charmbracelet/x/ansi"
)

// maxCellBytes bounds one cell's text: combining marks take no columns, so without it a hostile
// pane could make one cell arbitrarily long.
const maxCellBytes = 32

// ParseSGR reads pane text into a grid cols wide (at most MaxCols; with cols <= 0, as wide as
// the longest line). Nothing is reflowed: a line longer than the grid is cut, and a wide cluster
// that would straddle the edge becomes a blank. A final newline ends the last line.
//
// It keeps printable text, "\n" and ESC [ params m (the 16 colours, 256, true colour, bold, dim,
// italic, underline, reverse and their resets). A tab becomes one space, as sanitize.Line has it.
// Every other control, format character and escape sequence is dropped, and each byte that is
// not valid UTF-8 becomes "?". A control string (OSC, DCS, ...) that is never terminated ends at
// the newline, so one stray introducer costs its line and not the screen.
//
// ParseSGR takes any string type, so a caller passes stemd.Text without converting it first.
func ParseSGR[S ~string](text S, cols int) Grid {
	p := parser{cols: cols}
	if cols <= 0 || cols > MaxCols {
		p.cols = MaxCols
	}
	p.parse(string(text))
	g := Grid{cols: p.cols, rows: p.rows}
	if cols <= 0 {
		g.cols = 0
		for _, r := range g.rows {
			g.cols = max(g.cols, len(r))
		}
	}
	return g
}

type parser struct {
	cols  int
	rows  [][]Cell
	row   []Cell
	full  bool // the rest of this line is off the grid
	dirty bool // the line has had input since the last newline
	style Style
	run   strings.Builder // printable text waiting to be cut into cells, all in style
}

func (p *parser) parse(s string) {
	for i := 0; i < len(s); {
		r, size := utf8.DecodeRuneInString(s[i:])
		if r != '\n' {
			p.dirty = true
		}
		switch {
		case r == utf8.RuneError && size == 1:
			p.run.WriteByte('?')
		case r == '\n':
			p.newline()
		case r == '\t':
			p.run.WriteByte(' ')
		case r == 0x1b:
			i = p.escape(s, i+size)
			continue
		case r == 0x9b: // the one-rune CSI: consumed, and never honoured
			i, _, _ = csi(s, i+size)
			continue
		case r == 0x90 || r == 0x98 || r == 0x9d || r == 0x9e || r == 0x9f:
			i = controlString(s, i+size)
			continue
		case unicode.In(r, unicode.Cc, unicode.Cf, unicode.Zl, unicode.Zp):
		default:
			p.run.WriteString(s[i : i+size])
		}
		i += size
	}
	if p.dirty {
		p.newline()
	}
}

// escape consumes the sequence whose ESC ends before i and returns where text resumes.
func (p *parser) escape(s string, i int) int {
	if i >= len(s) {
		return i
	}
	switch c := s[i]; {
	case c == '[':
		end, params, sgr := csi(s, i+1)
		if sgr {
			p.flush()
			p.style = apply(p.style, params)
		}
		return end
	case c == ']' || c == 'P' || c == 'X' || c == '^' || c == '_':
		return controlString(s, i+1)
	}
	// ESC, any intermediates (0x20-0x2F), one final byte (0x30-0x7E).
	for i < len(s) && s[i] >= 0x20 && s[i] <= 0x2f {
		i++
	}
	if i < len(s) && s[i] >= 0x30 && s[i] <= 0x7e {
		i++
	}
	return i
}

// csi consumes the body of a control sequence starting at i. It reports where text resumes and,
// for a plain SGR sequence, its parameters. A newline, an ESC or a non-ASCII byte abandons the
// sequence and is read again as itself; other controls inside it are skipped.
func csi(s string, i int) (end int, params string, sgr bool) {
	var b []byte
	intermediate := false
	for ; i < len(s); i++ {
		switch c := s[i]; {
		case c == '\n' || c == 0x1b || c >= 0x80:
			return i, "", false
		case c == 0x18 || c == 0x1a: // CAN, SUB
			return i + 1, "", false
		case c < 0x20 || c == 0x7f:
		case c < 0x30:
			intermediate = true
		case c < 0x40:
			b = append(b, c)
		default:
			private := len(b) > 0 && b[0] >= '<'
			if c != 'm' || intermediate || private {
				return i + 1, "", false
			}
			return i + 1, string(b), true
		}
	}
	return i, "", false
}

// controlString consumes the body of an OSC, DCS, SOS, PM or APC string starting at i, up to and
// including BEL or ST. CAN, SUB, another ESC or a newline also end it.
func controlString(s string, i int) int {
	for i < len(s) {
		switch s[i] {
		case 0x07, 0x18, 0x1a:
			return i + 1
		case '\n':
			return i
		case 0x1b:
			if i+1 < len(s) && s[i+1] == '\\' {
				return i + 2
			}
			return i
		case 0xc2: // U+009C, the one-rune ST
			if i+1 < len(s) && s[i+1] == 0x9c {
				return i + 2
			}
		}
		i++
	}
	return i
}

// flush cuts the pending text into cells.
func (p *parser) flush() {
	s := p.run.String()
	p.run.Reset()
	for s != "" {
		cluster, _ := ansi.FirstGraphemeCluster(s, ansi.GraphemeWidth)
		if cluster == "" {
			return
		}
		s = s[len(cluster):]
		p.put(cluster)
	}
}

func (p *parser) put(cluster string) {
	if p.full {
		return
	}
	cluster = cut(cluster)
	w := ansi.StringWidth(cluster)

	// A mark with no column of its own joins the cell before it, as do two clusters that the
	// terminal would read as one (two regional indicators that an SGR had held apart).
	last := len(p.row) - 1
	if last >= 0 && p.row[last].Width == 0 {
		last--
	}
	if last >= 0 {
		prev := p.row[last]
		if w == 0 || (prev.Style == p.style && joins(prev.Text, cluster)) {
			merged := prev.Text + cluster
			mw := ansi.StringWidth(merged)
			if len(merged) <= maxCellBytes && mw >= 1 && mw <= 2 && last+mw <= p.cols {
				prev.Text, prev.Width = merged, mw
				p.row = append(p.row[:last], prev)
				if mw == 2 {
					p.row = append(p.row, Cell{Style: prev.Style})
				}
				return
			}
			if w == 0 {
				return
			}
		}
	}
	if w == 0 {
		return
	}
	if w > 2 {
		cluster, w = "?", 1
	}
	if len(p.row)+w > p.cols {
		if len(p.row) < p.cols {
			p.row = append(p.row, blank(p.style))
		}
		p.full = true
		return
	}
	p.row = append(p.row, Cell{Text: cluster, Width: w, Style: p.style})
	if w == 2 {
		p.row = append(p.row, Cell{Style: p.style})
	}
}

// joins reports whether b continues a's grapheme cluster once they are written side by side.
func joins(a, b string) bool {
	if a[0] < utf8.RuneSelf && b[0] < utf8.RuneSelf {
		return false
	}
	first, _ := ansi.FirstGraphemeCluster(a+b, ansi.GraphemeWidth)
	return len(first) > len(a)
}

// cut shortens a cluster to maxCellBytes at a rune boundary.
func cut(s string) string {
	if len(s) <= maxCellBytes {
		return s
	}
	n := maxCellBytes
	for n > 0 && !utf8.RuneStart(s[n]) {
		n--
	}
	return s[:n]
}

func (p *parser) newline() {
	p.flush()
	p.rows = append(p.rows, p.row)
	p.row, p.full, p.dirty = nil, false, false
	if len(p.rows) >= 2*MaxRows {
		p.rows = append([][]Cell(nil), p.rows[len(p.rows)-MaxRows:]...)
	}
	if len(p.rows) > MaxRows {
		p.rows = p.rows[len(p.rows)-MaxRows:]
	}
}

// apply returns st after the SGR parameters params. An unknown code is ignored; a colour code
// with bad or missing values ends the sequence, since what follows cannot be read.
func apply(st Style, params string) Style {
	groups := strings.Split(params, ";")
	for i := 0; i < len(groups); i++ {
		sub := strings.Split(groups[i], ":")
		switch n := number(sub[0]); {
		case n == 0:
			st = Style{}
		case n == 1:
			st.Attrs |= Bold
		case n == 2:
			st.Attrs |= Dim
		case n == 3:
			st.Attrs |= Italic
		case n == 4 && len(sub) > 1 && number(sub[1]) == 0:
			st.Attrs &^= Underline
		case n == 4 || n == 21:
			st.Attrs |= Underline
		case n == 7:
			st.Attrs |= Reverse
		case n == 22:
			st.Attrs &^= Bold | Dim
		case n == 23:
			st.Attrs &^= Italic
		case n == 24:
			st.Attrs &^= Underline
		case n == 27:
			st.Attrs &^= Reverse
		case n >= 30 && n <= 37:
			st.FG = basic(n - 30)
		case n >= 90 && n <= 97:
			st.FG = basic(n - 90 + 8)
		case n >= 40 && n <= 47:
			st.BG = basic(n - 40)
		case n >= 100 && n <= 107:
			st.BG = basic(n - 100 + 8)
		case n == 39:
			st.FG = Color{}
		case n == 49:
			st.BG = Color{}
		case n == 38 || n == 48 || n == 58:
			var args []string
			colon := len(sub) > 1
			if colon {
				args = sub[1:]
				// 38:2:<colour space>:r:g:b
				if len(args) >= 5 && number(args[0]) == 2 {
					args = []string{args[0], args[2], args[3], args[4]}
				}
			} else {
				args = groups[i+1:]
			}
			c, used, ok := extended(args)
			if !ok {
				return st
			}
			if !colon {
				i += used
			}
			switch n {
			case 38:
				st.FG = c
			case 48:
				st.BG = c
			} // 58, the underline colour, is read and not kept
		}
	}
	return st
}

func basic(i int) Color { return Color{Kind: ColorBasic, Index: uint8(i)} }

// extended reads 5;n or 2;r;g;b and says how many parameters it took.
func extended(args []string) (Color, int, bool) {
	var v [4]int
	n := 0
	if len(args) > 0 {
		switch number(args[0]) {
		case 5:
			n = 2
		case 2:
			n = 4
		}
	}
	if n == 0 || len(args) < n {
		return Color{}, 0, false
	}
	for i := 1; i < n; i++ {
		if v[i] = number(args[i]); v[i] > 255 {
			return Color{}, 0, false
		}
	}
	if n == 2 {
		return Color{Kind: ColorIndexed, Index: uint8(v[1])}, n, true
	}
	return Color{Kind: ColorRGB, R: uint8(v[1]), G: uint8(v[2]), B: uint8(v[3])}, n, true
}

// number reads a parameter. Empty is 0; anything else that is not a small number is -1 or a
// value too large to match a code.
func number(s string) int {
	n := 0
	for i := 0; i < len(s); i++ {
		if s[i] < '0' || s[i] > '9' {
			return -1
		}
		n = min(n*10+int(s[i]-'0'), 100000)
	}
	return n
}
