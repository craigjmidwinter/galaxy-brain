package shell

import (
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

func TestParseSkinNullIsUnset(t *testing.T) {
	def := DefaultSkin()
	for _, c := range []struct{ body, role string }{
		{`{"accent": null}`, "accent"},
		{`{"key": null}`, "key"},
		{`{"accent": {"fg": null}}`, "accent"},
		{`{"accent": {"bg": null}}`, "accent"},
		{`{"key": {"fg": null, "bg": null, "bold": null, "reverse": null}}`, "key"},
	} {
		skin, err := ParseSkin([]byte(c.body))
		if err != nil {
			t.Fatalf("%s: %v", c.body, err)
		}
		if got, want := skin.Style(c.role), def.Style(c.role); got != want {
			t.Errorf("%s: %+v, want %+v", c.body, got, want)
		}
	}
}

func TestParseSkinPartialRole(t *testing.T) {
	for _, c := range []struct {
		body, role string
		want       Style
	}{
		{`{"accent": {"bold": true}}`, "accent", Style{Fg: 6, Bg: Default, Bold: true}},
		{`{"key": {"bg": "red"}}`, "key", Style{Fg: 4, Bg: 1, Bold: true}},
		{`{"key": {"bold": false}}`, "key", Style{Fg: 4, Bg: Default}},
		{`{"selection": {"fg": "green"}}`, "selection", Style{Fg: 2, Bg: Default, Reverse: true}},
		{`{"dim": {}}`, "dim", Style{Fg: 8, Bg: Default}},
		{`{"key": {"fg": "default", "bg": 0, "bold": false, "reverse": true}}`, "key", Style{Fg: Default, Bg: 0, Reverse: true}},
		// A bare colour is still the whole style.
		{`{"key": "red"}`, "key", Style{Fg: 1, Bg: Default}},
	} {
		skin, err := ParseSkin([]byte(c.body))
		if err != nil {
			t.Fatalf("%s: %v", c.body, err)
		}
		if got := skin.Style(c.role); got != c.want {
			t.Errorf("%s: %+v, want %+v", c.body, got, c.want)
		}
	}
}

func TestParseSkinTrailingData(t *testing.T) {
	const obj = `{"accent": "red"}`
	for _, tail := range []string{`x`, `}`, `]`, `,`, ` {}`, ` null`, "\n" + obj, ` // note`, "\x00"} {
		skin, err := ParseSkin([]byte(obj + tail))
		if err == nil {
			t.Errorf("trailing %q accepted", tail)
		}
		if skin.Style("accent") != DefaultSkin().Style("accent") {
			t.Errorf("trailing %q: not the default skin", tail)
		}
	}
	if _, err := ParseSkin([]byte(" " + obj + " \t\r\n")); err != nil {
		t.Errorf("trailing whitespace: %v", err)
	}
}

// What the eye answers and what he typed have the terminal's own text colour, readable on any palette.
func TestRepliesHaveTheTextColour(t *testing.T) {
	const bold, msg = "\x1b[1m", "unknown command: fl (did you mean fleet?)"
	s := newWorld(t).shell(t)
	typeCmd(s, "fl")
	for _, w := range []int{58, 80, 160} {
		if got := s.statusLine(w); !strings.HasSuffix(got, bold+msg+"\x1b[0m") {
			t.Errorf("%d: %q", w, got)
		}
	}
	s.Handle(StatusMsg{Conn: "preview", Pinned: true})
	if got := s.statusLine(40); !strings.HasSuffix(got, bold+table.Truncate(msg, 28)+"\x1b[0m") {
		t.Errorf("pinned: %q", got)
	}
	s = newWorld(t).shell(t)
	typeCmd(s, "fleet")
	press(s, "1")
	if got := s.promptLine(80); !strings.HasPrefix(got, bold+"only host fabric\x1b[0m") {
		t.Errorf("host: %q", got)
	}
}
