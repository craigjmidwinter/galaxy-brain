// Package sanitize is the one place server text is made safe to draw (decision 8). Every string
// from stemd is untrusted: it passes Line or Name before it reaches the terminal. Pane text does
// not come here; it goes through vt.ParseSGR.
//
// The package is pure.
package sanitize

import (
	"strings"
	"unicode"
	"unicode/utf8"

	// The width measure is the one lipgloss v1 and Bubble Tea v1 lay out with, so a cut here
	// and the renderer agree on what a cell is.
	"github.com/charmbracelet/x/ansi"
)

// NameCells is the width Name cuts at.
const NameCells = 64

// nameRunes bounds Name's output: zero-width combining marks take no cells, so a cell cut alone
// would let a hostile name be arbitrarily long.
const nameRunes = 4 * NameCells

// Line returns s as one drawable line. A tab becomes a space. Every other C0 control (ESC, CR
// and LF among them), DEL, C1, every format character (category Cf: the bidi controls and the
// zero-width characters), the line and paragraph separators, and every byte that is not valid
// UTF-8 (an encoded surrogate is three such bytes) becomes "?".
//
// Line takes any string type, so a caller passes stemd.Text without converting it first.
func Line[S ~string](s S) string {
	str := string(s)
	var b strings.Builder
	b.Grow(len(str))
	for i := 0; i < len(str); {
		r, size := utf8.DecodeRuneInString(str[i:])
		i += size
		switch {
		case r == utf8.RuneError && size == 1:
			b.WriteByte('?')
		case r == '\t':
			b.WriteByte(' ')
		case unicode.In(r, unicode.Cc, unicode.Cf, unicode.Zl, unicode.Zp):
			b.WriteByte('?')
		default:
			b.WriteRune(r)
		}
	}
	return b.String()
}

// Name is Line cut to at most NameCells terminal cells. A wide character that would straddle the
// limit is left out whole, so the result can be one cell short.
func Name[S ~string](s S) string {
	line := Line(s)
	n := 0
	for i := range line {
		if n == nameRunes {
			line = line[:i]
			break
		}
		n++
	}
	return ansi.Truncate(line, NameCells, "")
}
