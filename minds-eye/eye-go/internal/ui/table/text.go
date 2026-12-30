package table

import (
	"strings"

	"github.com/charmbracelet/lipgloss"
)

// Width is the number of terminal cells s takes. SGR sequences count for
// nothing.
func Width(s string) int { return lipgloss.Width(s) }

// runeWidth is the cell width of one rune (0 for combining marks).
func runeWidth(r rune) int { return lipgloss.Width(string(r)) }

// Clean replaces C0 and C1 controls and DEL with '?'. It is a last line of
// defence for anything drawn as plain text; the real sanitiser is
// internal/sanitize (EC-03), which every string from stemd passes first.
func Clean(s string) string {
	return strings.Map(func(r rune) rune {
		if r < 0x20 || r == 0x7f || (r >= 0x80 && r <= 0x9f) {
			return '?'
		}
		return r
	}, s)
}

// Truncate cuts plain text s to at most w cells, ending in '…' when it cut.
// A wide rune is never split.
func Truncate(s string, w int) string {
	if w <= 0 {
		return ""
	}
	if Width(s) <= w {
		return s
	}
	var b strings.Builder
	used := 0
	for _, r := range s {
		rw := runeWidth(r)
		if used+rw > w-1 {
			break
		}
		b.WriteRune(r)
		used += rw
	}
	b.WriteRune('…')
	return b.String()
}

// Pad truncates plain text s to w cells and fills the rest with spaces.
func Pad(s string, w int) string {
	s = Truncate(s, w)
	if n := w - Width(s); n > 0 {
		s += strings.Repeat(" ", n)
	}
	return s
}

// PadLeft is Pad, right-aligned.
func PadLeft(s string, w int) string {
	s = Truncate(s, w)
	if n := w - Width(s); n > 0 {
		s = strings.Repeat(" ", n) + s
	}
	return s
}
