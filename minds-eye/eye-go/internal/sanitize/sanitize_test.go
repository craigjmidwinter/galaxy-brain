package sanitize

import (
	"strings"
	"testing"
	"unicode/utf8"

	"github.com/charmbracelet/x/ansi"
)

func TestLine(t *testing.T) {
	cases := []struct{ name, in, want string }{
		{"empty", "", ""},
		{"plain", "brainstem: ok é 界 🙂", "brainstem: ok é 界 🙂"},
		{"tab", "a\tb", "a b"},
		{"esc sequence", "\x1b[31mred\x1b[0m", "?[31mred?[0m"},
		{"osc", "\x1b]0;title\x07", "?]0;title?"},
		{"c0", "a\x00b\x08c\nd\re\x1ff", "a?b?c?d?e?f"},
		{"del", "a\x7fb", "a?b"},
		{"c1", "a\u0080b\u009bc\u009fd", "a?b?c?d"},
		{"bidi embeddings", "\u202a\u202b\u202c\u202d\u202e", "?????"},
		{"bidi isolates", "\u2066\u2067\u2068\u2069", "????"},
		{"bidi marks", "\u200e\u200f\u061c", "???"},
		{"zero width", "a\u200bb\u200cc\u200dd\u2060e\ufefff", "a?b?c?d?e?f"},
		{"other format", "a\u00adb\U000e0041c", "a?b?c"},
		{"line separators", "a\u2028b\u2029c", "a?b?c"},
		{"only controls", "\x1b\x00\r\n\u009b\u202e", "??????"},
		{"bad bytes", "a\xffb\xc0\xafc", "a?b??c"},
		{"truncated rune", "a\xe7\x95", "a??"},
		{"raw c1 byte", "a\x9bb", "a?b"},
		{"encoded surrogate", "a\xed\xa0\x80b", "a???b"},
		{"real replacement char", "\ufffd", "\ufffd"},
	}
	for _, c := range cases {
		if got := Line(c.in); got != c.want {
			t.Errorf("%s: Line(%q) = %q, want %q", c.name, c.in, got, c.want)
		}
	}
}

func TestName(t *testing.T) {
	a := strings.Repeat("a", NameCells)
	wide := strings.Repeat("界", NameCells/2)
	cases := []struct{ name, in, want string }{
		{"short", "eye\x1b", "eye?"},
		{"exact", a, a},
		{"long", a + "b", a},
		{"wide exact", wide, wide},
		{"wide long", wide + "界", wide},
		{"wide straddles", "a" + wide, "a" + strings.Repeat("界", NameCells/2-1)},
		{"wide after full", a + "界", a},
		{"replacements count", strings.Repeat("\x1b", 100), strings.Repeat("?", NameCells)},
	}
	for _, c := range cases {
		got := Name(c.in)
		if got != c.want {
			t.Errorf("%s: Name(%q) = %q, want %q", c.name, c.in, got, c.want)
		}
		if !utf8.ValidString(got) || ansi.StringWidth(got) > NameCells {
			t.Errorf("%s: bad result %q", c.name, got)
		}
	}
	marks := Name("a" + strings.Repeat("\u0301", 100000))
	if n := utf8.RuneCountInString(marks); n > nameRunes {
		t.Errorf("combining marks: %d runes, want at most %d", n, nameRunes)
	}
}

func TestNamedStringType(t *testing.T) {
	type text string
	if got := Line(text("a\x1bb")); got != "a?b" {
		t.Errorf("Line = %q", got)
	}
	if got := Name(text("a\x1bb")); got != "a?b" {
		t.Errorf("Name = %q", got)
	}
}
