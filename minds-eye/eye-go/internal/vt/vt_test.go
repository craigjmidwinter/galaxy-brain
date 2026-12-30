package vt

import (
	"math/rand"
	"os"
	"reflect"
	"strings"
	"testing"
	"unicode"
	"unicode/utf8"

	"github.com/charmbracelet/x/ansi"
)

const (
	red   = "\x1b[0;31m"
	reset = "\x1b[0m"
	dimR  = "\x1b[0;2m›" + reset
	dimL  = "\x1b[0;2m‹" + reset
)

func render(text string, cols, w, h, pan int) []string { return ParseSGR(text, cols).Render(w, h, pan) }

func check(t *testing.T, name string, got, want []string) {
	t.Helper()
	if !reflect.DeepEqual(got, want) {
		t.Errorf("%s:\n got %q\nwant %q", name, got, want)
	}
}

// An SGR run across a crop edge keeps its colour and is closed.
func TestRunAcrossCropEdge(t *testing.T) {
	src := "ab\x1b[31mcdefgh\x1b[0mij"
	check(t, "right edge", render(src, 20, 5, 1, 0), []string{"ab" + red + "cd" + dimR})
	check(t, "both edges", render(src, 20, 4, 1, 3), []string{"\x1b[0;2m‹" + red + "ef" + dimR})
	g := ParseSGR(src, 20).Crop(4, 0, 3, 1)
	check(t, "crop", g.Render(3, 1, 0), []string{red + "efg" + reset})
}

// A wide rune on the edge is a space, never half drawn.
func TestWideRuneOnEdge(t *testing.T) {
	g := ParseSGR("ab\x1b[31m界\x1b[0mcd", 10)
	check(t, "crop right", g.Crop(0, 0, 3, 1).Render(3, 1, 0), []string{"ab" + red + " " + reset})
	check(t, "crop left", g.Crop(3, 0, 3, 1).Render(3, 1, 0), []string{red + " " + reset + "cd"})
	check(t, "render right", g.Render(3, 1, 0), []string{"ab" + dimR})
}

func TestWideRuneAndMarkers(t *testing.T) {
	g := ParseSGR("ab界cdefg", 20)
	check(t, "right marker on second half", g.Render(4, 1, 0), []string{"ab " + dimR})
	check(t, "left marker on first half", g.Render(4, 1, 2), []string{dimL + " c" + dimR})
	check(t, "pan into second half", g.Render(4, 1, 3), []string{dimL + "cd" + dimR})
	check(t, "panned to the end", g.Render(4, 1, 5), []string{dimL + "efg"})
	if got := g.MaxPan(4); got != 5 {
		t.Errorf("MaxPan = %d, want 5", got)
	}
}

func TestSourceEdge(t *testing.T) {
	check(t, "wide straddles source width", render("abc界d", 4, 4, 1, 0), []string{"abc "})
	check(t, "cut, not reflowed", render("abcdefgh\nij", 4, 4, 2, 0), []string{"abcd", "ij  "})
	g := ParseSGR("a\nabcdef\n", 0)
	if g.Cols() != 6 || g.Rows() != 2 {
		t.Errorf("cols 0: %d by %d, want 6 by 2", g.Cols(), g.Rows())
	}
}

// OSC 8, OSC 52, cursor moves and DCS in the input produce no bytes in the output.
func TestDropped(t *testing.T) {
	cases := []struct{ name, in string }{
		{"osc 8 bel", "a\x1b]8;;http://evil/\x07b\x1b]8;;\x07c"},
		{"osc 8 st", "a\x1b]8;;http://evil/\x1b\\b\x1b]8;;\x1b\\c"},
		{"osc 52", "a\x1b]52;c;ZXZpbA==\x07bc"},
		{"c1 osc", "a\u009d52;c;ZXZpbA==\u009cbc"},
		{"title", "ab\x1b]0;title\x07c"},
		{"cursor", "a\x1b[2J\x1b[H\x1b[10;20Hb\x1b[3A\x1b[2K\x1b[s\x1b[u\x1b7\x1b8c"},
		{"private modes", "a\x1b[?1049h\x1b[?25l\x1b[>4;2mb\x1b[1 qc"},
		{"c1 csi", "a\u009b31mb\u009b2Jc"},
		{"dcs", "a\x1bP1$r0m\x1b\\b\x1bPtmux;x\x07c"},
		{"apc pm sos", "a\x1b_Ga=T;xx\x1b\\\x1b^pm\x1b\\\x1bXsos\x1b\\bc"},
		{"charset and reset", "a\x1b(0\x1bc\x1b=b\x1bMc"},
		{"controls", "a\x00\x07\x08\r\x0b\x0c\x0e\x0f\x7fb\u0085\u0080c"},
		{"format", "a\u202e\u2066\u200b\u200d\ufeffb\u2028\u00adc"},
		{"unterminated csi", "abc\x1b[31"},
		{"bare esc", "abc\x1b"},
		{"aborted string", "a\x1b]52;c;zz\x18b\x1b]0;t\x1b[0mc"},
	}
	for _, c := range cases {
		check(t, c.name, render(c.in, 10, 3, 1, 0), []string{"abc"})
		if g := ParseSGR(c.in, 0); g.Cols() != 3 || g.Rows() != 1 {
			t.Errorf("%s: %d by %d, want 3 by 1", c.name, g.Cols(), g.Rows())
		}
	}
	check(t, "unterminated osc costs one line", render("a\x1b]52;c;zz\nbc", 10, 2, 2, 0), []string{"a ", "bc"})
	check(t, "bad bytes and tab", render("a\xff\x9b\tb", 10, 5, 1, 0), []string{"a?? b"})
}

func TestSGR(t *testing.T) {
	basicC := func(i uint8) Color { return Color{Kind: ColorBasic, Index: i} }
	idx := func(i uint8) Color { return Color{Kind: ColorIndexed, Index: i} }
	rgb := Color{Kind: ColorRGB, R: 1, G: 2, B: 3}
	cases := []struct {
		params string
		want   Style
	}{
		{"1;2;3;4;7", Style{Attrs: Bold | Dim | Italic | Underline | Reverse}},
		{"1;2;3;4;7;22;23;24;27", Style{}},
		{"31;44", Style{FG: basicC(1), BG: basicC(4)}},
		{"97;100", Style{FG: basicC(15), BG: basicC(8)}},
		{"38;5;200;48;5;3;1", Style{FG: idx(200), BG: idx(3), Attrs: Bold}},
		{"38;2;1;2;3", Style{FG: rgb}},
		{"48;2;1;2;3", Style{BG: rgb}},
		{"38:2:1:2:3", Style{FG: rgb}},
		{"38:2::1:2:3;4:3", Style{FG: rgb, Attrs: Underline}},
		{"38:5:9;4;4:0", Style{FG: idx(9)}},
		{"58;5;1;3", Style{Attrs: Italic}},
		{"31;39;41;49", Style{}},
		{"1;0", Style{}},
		{"1;", Style{}},
		{"1;38;5;999;4", Style{Attrs: Bold}},
		{"1;38;2;1", Style{Attrs: Bold}},
		{"5;9;99999999999999999999;1", Style{Attrs: Bold}},
	}
	for _, c := range cases {
		g := ParseSGR("\x1b["+c.params+"mx", 1)
		if got := g.At(0, 0).Style; got != c.want {
			t.Errorf("%q: %+v, want %+v", c.params, got, c.want)
		}
		back := ParseSGR(g.Render(1, 1, 0)[0], 1)
		if got := back.At(0, 0).Style; got != c.want {
			t.Errorf("%q written back: %+v, want %+v", c.params, got, c.want)
		}
	}
	check(t, "style carries over a newline", render("\x1b[31ma\nb", 2, 1, 2, 0),
		[]string{red + "a" + reset, red + "b" + reset})
}

func TestClusters(t *testing.T) {
	g := ParseSGR("e\x1b[31m\u0301x", 5)
	if got := g.At(0, 0).Text; got != "e\u0301" {
		t.Errorf("combining mark after SGR: %q", got)
	}
	g = ParseSGR("\U0001F1FA\x1b[m\U0001F1F8z", 8)
	if got := g.At(0, 0); got.Text != "\U0001F1FA\U0001F1F8" || g.At(got.Width, 0).Text != "z" {
		t.Errorf("split flag: %+v then %+v", got, g.At(got.Width, 0))
	}
	g = ParseSGR("a"+strings.Repeat("\u0301", 100000)+"b", 5)
	if n := len(g.At(0, 0).Text); n > maxCellBytes || g.At(1, 0).Text != "b" {
		t.Errorf("mark flood: %d bytes, then %q", n, g.At(1, 0).Text)
	}
}

func TestBounds(t *testing.T) {
	g := ParseSGR(strings.Repeat("x\n", 3*MaxRows)+"end", 0)
	if g.Rows() != MaxRows || g.At(0, MaxRows-1).Text != "e" {
		t.Errorf("rows = %d, last %q", g.Rows(), g.At(0, g.Rows()-1).Text)
	}
	if got := ParseSGR(strings.Repeat("x", 5*MaxCols), 1<<30).Cols(); got != MaxCols {
		t.Errorf("cols = %d", got)
	}
	check(t, "empty", render("", 10, 3, 2, 4), []string{"   ", "   "})
	check(t, "zero size", render("abc", 10, 0, 1, 1), []string{""})
	if got := (Grid{}).Render(-1, -1, -1); len(got) != 0 {
		t.Errorf("negative size: %q", got)
	}
}

func TestTallGridShowsTheBottom(t *testing.T) {
	g := ParseSGR("1\n2\n3\n4\n\n\n", 3)
	check(t, "tail", g.Render(1, 2, 0), []string{"3", "4"})
	check(t, "scrolled with Crop", g.Crop(0, 0, 3, 2).Render(1, 2, 0), []string{"1", "2"})
}

// The mirror fixture round-trips at 52 and 104 columns: the text is the source's, cut and marked
// but never reflowed, and reading the output back gives the same cells.
func TestMirrorRoundTrip(t *testing.T) {
	raw, err := os.ReadFile("testdata/mirror.ansi")
	if err != nil {
		t.Fatal(err)
	}
	src := strings.Split(strings.TrimSuffix(string(raw), "\n"), "\n")
	g := ParseSGR(string(raw), 104)
	if g.Cols() != 104 || g.Rows() != len(src) {
		t.Fatalf("%d by %d, want 104 by %d", g.Cols(), g.Rows(), len(src))
	}
	for _, w := range []int{52, 104} {
		out := g.Render(w, len(src), 0)
		back := ParseSGR(strings.Join(out, "\n")+"\n", w)
		if back.Rows() != len(src) {
			t.Fatalf("width %d: %d rows back", w, back.Rows())
		}
		cropped := 0
		for y, line := range out {
			plain := strings.TrimRight(ansi.Strip(src[y]), " ")
			want := plain
			marked := ansi.StringWidth(plain) > w
			if marked {
				cropped++
				want = ansi.Truncate(plain, w-1, "")
				want += strings.Repeat(" ", w-1-ansi.StringWidth(want)) + "›"
			}
			want += strings.Repeat(" ", w-ansi.StringWidth(want))
			if got := ansi.Strip(line); got != want {
				t.Errorf("width %d row %d:\n got %q\nwant %q", w, y, got, want)
			}
			if got := ansi.StringWidth(line); got != w {
				t.Errorf("width %d row %d is %d wide", w, y, got)
			}
			n := w
			if marked {
				n = w - 2 // the marker, and the half of a wide rune it may have blanked
			}
			for x := 0; x < n; x++ {
				if a, b := g.At(x, y), back.At(x, y); a != b {
					t.Errorf("width %d cell %d,%d: %+v became %+v", w, x, y, a, b)
					break
				}
			}
		}
		if (w == 52 && cropped == 0) || (w == 104 && cropped != 0) {
			t.Errorf("width %d: %d rows cropped", w, cropped)
		}
	}
	t.Log("\n" + strings.Join(g.Render(52, len(src), 0), "\n"))
}

var sgrOnly = func(s string) bool {
	for {
		i := strings.IndexByte(s, 0x1b)
		if i < 0 {
			return true
		}
		s = s[i+1:]
		j := strings.IndexByte(s, 'm')
		if j < 1 || s[0] != '[' || strings.Trim(s[1:j], "0123456789;") != "" {
			return false
		}
	}
}

// Whatever arrives, every line is exactly w columns of printable text and SGR.
func TestHostileInput(t *testing.T) {
	pieces := []string{"a", " ", "界", "é", "\u0301", "\ufe0f", "\u20e3", "1", "✅", "❤", "\U0001F1FA", "👍", "\U0001F3FD",
		"ᄀ", "ᅡ", "क", "\u093f", "\u200d", "\u202e", "\x1b", "[", "]", "P", "m", ";", "3", "8", "\x07", "\\", "\n", "\r",
		"\t", "\x00", "\u009b", "\u009d", "\xff", "\xc2", "›", "─", "\x1b[31m", "\x1b[0m", "\x1b[48;5;4m"}
	rng := rand.New(rand.NewSource(5))
	for n := 0; n < 20000; n++ {
		var b strings.Builder
		for i := rng.Intn(30); i > 0; i-- {
			b.WriteString(pieces[rng.Intn(len(pieces))])
		}
		cols, w, h, pan := rng.Intn(12), rng.Intn(10), 1+rng.Intn(4), rng.Intn(6)
		g := ParseSGR(b.String(), cols)
		for _, lines := range [][]string{g.Render(w, h, pan), g.Crop(pan, 0, w, h).Render(w, h, 0)} {
			if len(lines) != h {
				t.Fatalf("%q: %d lines, want %d", b.String(), len(lines), h)
			}
			for _, l := range lines {
				bad := !utf8.ValidString(l) || !sgrOnly(l) || ansi.StringWidth(l) != w
				for _, r := range ansi.Strip(l) {
					bad = bad || unicode.In(r, unicode.Cc, unicode.Cf, unicode.Zl, unicode.Zp)
				}
				if bad {
					t.Fatalf("%q cols %d w %d pan %d: line %q is %d wide", b.String(), cols, w, pan, l, ansi.StringWidth(l))
				}
			}
		}
	}
}
