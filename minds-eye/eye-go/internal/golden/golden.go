// Package golden holds the eye's golden frames (EPIC-eye-core EC-08). Import it only from tests.
//
// A frame is the screen as plain cells plus a parallel attribute map: one code per column that
// names a style in ANSI indices. Assert compares it, cell for cell, with testdata/<name>.txt
// under the calling package:
//
//	;; comment lines, only at the top; kept by -update
//	<h lines of text, trailing spaces trimmed>
//	;;; attrs
//	<h lines, one code per column; "." is the default style, trailing dots trimmed>
//	;;; styles
//	a = fg:2 bold
//
// The style fields are fg:N and bg:N (N is an ANSI index 0-15; iN is a 256-colour index, #rrggbb
// true colour) and bold, dim, italic, underline, reverse. The codes are only names: two files
// that call the same style by different letters are equal.
//
// A file with no ";;; attrs" line asserts the text alone. -update always writes the attributes.
//
// A golden file for a screen is a statement of intent: its first version is typed and reviewed,
// not generated, and its comment names every difference from the drawing it comes from.
package golden

import (
	"errors"
	"flag"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/vt"
)

var update = flag.Bool("update", false, "rewrite the golden frames in testdata/")

// The four acceptance sizes.
const (
	WideW, WideH     = 160, 48
	MediumW, MediumH = 100, 30
	SmallW, SmallH   = 80, 24
	TinyW, TinyH     = 58, 20
)

// Size is a terminal size in cells.
type Size struct{ W, H int }

// Sizes are the four acceptance sizes, largest first.
var Sizes = [4]Size{{WideW, WideH}, {MediumW, MediumH}, {SmallW, SmallH}, {TinyW, TinyH}}

func (s Size) String() string { return fmt.Sprintf("%dx%d", s.W, s.H) }

// Model is what Frame draws: h lines of at most w cells, joined by "\n", styled with SGR.
type Model interface{ Render(w, h int) string }

const (
	commentMark = ";;"
	attrsMark   = ";;; attrs"
	stylesMark  = ";;; styles"
	codes       = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
	maxRowDiffs = 5
)

// Frame renders m once at w by h and returns the body of a golden file, one element per line.
// A model that also has Resize(w, h) is resized first. A frame that is not h lines, or has a
// line wider than w, panics: it is the view that is wrong, whatever any golden file says.
func Frame(m Model, w, h int) []string {
	if r, ok := m.(interface{ Resize(w, h int) }); ok {
		r.Resize(w, h)
	}
	// The added newline ends the last line, so that an empty last line counts.
	g := vt.ParseSGR(m.Render(w, h)+"\n", 0)
	if g.Rows() != h {
		panic(fmt.Sprintf("golden: %dx%d: the frame has %d lines, want %d", w, h, g.Rows(), h))
	}
	if g.Cols() > w {
		panic(fmt.Sprintf("golden: %dx%d: the frame has a line of %d cells", w, h, g.Cols()))
	}

	text := make([]string, h)
	attrs := make([]string, h)
	var legend []string
	code := map[string]byte{}
	for y := range h {
		var t, a strings.Builder
		for x := range w {
			c := g.At(x, y)
			t.WriteString(c.Text) // empty for the second column of a wide cluster
			d := describe(c.Style)
			if d == "" {
				a.WriteByte('.')
				continue
			}
			k, ok := code[d]
			if !ok {
				if len(code) == len(codes) {
					panic("golden: more styles in one frame than there are codes")
				}
				k = codes[len(code)]
				code[d] = k
				legend = append(legend, string(k)+" = "+d)
			}
			a.WriteByte(k)
		}
		text[y] = strings.TrimRight(t.String(), " ")
		attrs[y] = strings.TrimRight(a.String(), ".")
	}
	out := append(text, attrsMark)
	out = append(out, attrs...)
	out = append(out, stylesMark)
	return append(out, legend...)
}

// describe writes a style as its legend line has it; the default style is "".
func describe(s vt.Style) string {
	var f []string
	colour := func(name string, c vt.Color) {
		switch c.Kind {
		case vt.ColorBasic:
			f = append(f, fmt.Sprintf("%s:%d", name, c.Index))
		case vt.ColorIndexed:
			f = append(f, fmt.Sprintf("%s:i%d", name, c.Index))
		case vt.ColorRGB:
			f = append(f, fmt.Sprintf("%s:#%02x%02x%02x", name, c.R, c.G, c.B))
		}
	}
	colour("fg", s.FG)
	colour("bg", s.BG)
	for _, a := range []struct {
		bit  vt.Attr
		name string
	}{{vt.Bold, "bold"}, {vt.Dim, "dim"}, {vt.Italic, "italic"}, {vt.Underline, "underline"}, {vt.Reverse, "reverse"}} {
		if s.Attrs&a.bit != 0 {
			f = append(f, a.name)
		}
	}
	return canonical(f)
}

// canonical orders a style's fields, so that a typed legend may list them in any order.
func canonical(fields []string) string {
	slices.Sort(fields)
	return strings.Join(fields, " ")
}

// Assert compares frame, from Frame, with testdata/<name>.txt. With -update it rewrites the
// file instead, keeping its leading comment.
func Assert(t testing.TB, name string, frame []string) {
	t.Helper()
	if err := check(filepath.Join("testdata", name+".txt"), frame, *update); err != nil {
		t.Error(err)
	}
}

func check(path string, frame []string, rewrite bool) error {
	data, err := os.ReadFile(path)
	if err != nil && !(rewrite && errors.Is(err, fs.ErrNotExist)) {
		return fmt.Errorf("golden: %w (type the frame, or run the test with -update to write it)", err)
	}
	var lines, comment []string
	if len(data) > 0 {
		s := strings.ReplaceAll(string(data), "\r\n", "\n")
		lines = strings.Split(strings.TrimSuffix(s, "\n"), "\n")
	}
	for len(lines) > 0 && strings.HasPrefix(lines[0], commentMark) && lines[0] != attrsMark {
		comment, lines = append(comment, lines[0]), lines[1:]
	}
	if rewrite {
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			return fmt.Errorf("golden: %w", err)
		}
		out := strings.Join(append(comment, frame...), "\n") + "\n"
		if err := os.WriteFile(path, []byte(out), 0o644); err != nil {
			return fmt.Errorf("golden: %w", err)
		}
		return nil
	}
	want, err := decode(lines)
	if err != nil {
		return fmt.Errorf("golden: %s: %w", path, err)
	}
	got, err := decode(frame)
	if err != nil {
		return fmt.Errorf("golden: the frame: %w", err)
	}
	if d := diff(want, got); d != "" {
		return fmt.Errorf("golden: %s differs%s", path, d)
	}
	return nil
}

// cell is one column of a decoded frame: its text ("" after a wide cluster) and its style.
type cell struct{ text, style string }

type decoded struct {
	rows   [][]cell
	styled bool // the attributes are part of what is asserted
}

func decode(lines []string) (decoded, error) {
	var d decoded
	text, rest := lines, []string(nil)
	if i := slices.Index(lines, attrsMark); i >= 0 {
		text, rest, d.styled = lines[:i], lines[i+1:], true
	}
	var attrs []string
	legend := map[rune]string{}
	if d.styled {
		i := slices.Index(rest, stylesMark)
		if i < 0 {
			return d, fmt.Errorf("%q with no %q", attrsMark, stylesMark)
		}
		attrs = rest[:i]
		if len(attrs) != len(text) {
			return d, fmt.Errorf("%d lines of attributes for %d lines of text", len(attrs), len(text))
		}
		for _, l := range rest[i+1:] {
			k, v, ok := strings.Cut(l, " = ")
			if !ok || len(k) != 1 || !strings.Contains(codes, k) {
				return d, fmt.Errorf("bad style line %q", l)
			}
			fields := strings.Fields(v)
			for _, f := range fields {
				if !knownField(f) {
					return d, fmt.Errorf("bad style field %q in %q", f, l)
				}
			}
			if _, dup := legend[rune(k[0])]; dup {
				return d, fmt.Errorf("style %s is defined twice", k)
			}
			legend[rune(k[0])] = canonical(fields)
		}
	}
	for y, l := range text {
		g := vt.ParseSGR(l+"\n", 0)
		row := make([]cell, g.Cols())
		for x := range row {
			row[x].text = g.At(x, 0).Text
		}
		if d.styled {
			for x, k := range []rune(attrs[y]) {
				for x >= len(row) {
					row = append(row, cell{text: " "})
				}
				if k == '.' {
					continue
				}
				s, ok := legend[k]
				if !ok {
					return d, fmt.Errorf("attribute line %d uses %q, which %q does not define", y+1, k, stylesMark)
				}
				row[x].style = s
			}
		}
		d.rows = append(d.rows, row)
	}
	return d, nil
}

func knownField(f string) bool {
	switch f {
	case "bold", "dim", "italic", "underline", "reverse":
		return true
	}
	return strings.HasPrefix(f, "fg:") || strings.HasPrefix(f, "bg:")
}

// diff describes how got differs from want, marking each differing cell; "" if it does not.
func diff(want, got decoded) string {
	if len(want.rows) != len(got.rows) {
		return fmt.Sprintf(": the file has %d lines of text, the frame %d", len(want.rows), len(got.rows))
	}
	at := func(r []cell, x int) cell {
		if x < len(r) {
			return r[x]
		}
		return cell{text: " "}
	}
	var b strings.Builder
	cells, rows := 0, 0
	for y := range want.rows {
		w, g := want.rows[y], got.rows[y]
		var marks []byte
		first := -1
		for x := range max(len(w), len(g)) {
			a, c := at(w, x), at(g, x)
			if !want.styled {
				c.style = ""
			}
			if a == c {
				marks = append(marks, ' ')
				continue
			}
			marks = append(marks, '^')
			cells++
			if first < 0 {
				first = x
			}
		}
		if first < 0 {
			continue
		}
		if rows++; rows > maxRowDiffs {
			continue
		}
		a, c := at(w, first), at(g, first)
		if !want.styled {
			c.style = ""
		}
		fmt.Fprintf(&b, "\nrow %d, first at column %d: want %s, got %s\n  want |%s|\n  got  |%s|\n        %s",
			y+1, first+1, a, c, plain(w), plain(g), strings.TrimRight(string(marks), " "))
	}
	if cells == 0 {
		return ""
	}
	if rows > maxRowDiffs {
		fmt.Fprintf(&b, "\n... and %d more rows", rows-maxRowDiffs)
	}
	return fmt.Sprintf(" in %d cell(s) on %d row(s):%s", cells, rows, b.String())
}

func (c cell) String() string {
	style := c.style
	if style == "" {
		style = "default"
	}
	return fmt.Sprintf("%q (%s)", c.text, style)
}

func plain(r []cell) string {
	var b strings.Builder
	for _, c := range r {
		b.WriteString(c.text)
	}
	return b.String()
}
