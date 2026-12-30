package shell

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"sort"
	"strconv"
	"strings"
)

// Color is the palette type: one of the terminal's 16 ANSI colours (0 to 15)
// or the terminal's default. There is no other value (decision 12), so the
// eye wears the terminal's palette, light or dark.
type Color int8

// Default is the terminal's default foreground or background.
const Default Color = -1

// ansiNames are the 16 colours' names in skin.json, by index.
var ansiNames = []string{
	"black", "red", "green", "yellow", "blue", "magenta", "cyan", "white",
	"bright-black", "bright-red", "bright-green", "bright-yellow",
	"bright-blue", "bright-magenta", "bright-cyan", "bright-white",
}

// ParseColor reads "default", a name ("cyan", "bright-black") or an index
// "0" to "15".
func ParseColor(s string) (Color, error) {
	s = strings.ToLower(strings.TrimSpace(s))
	if s == "default" || s == "" {
		return Default, nil
	}
	for i, n := range ansiNames {
		if n == s {
			return Color(i), nil
		}
	}
	if n, err := strconv.Atoi(s); err == nil && n >= 0 && n <= 15 {
		return Color(n), nil
	}
	return Default, fmt.Errorf("%q is not default, an ANSI colour name or 0 to 15", s)
}

// UnmarshalJSON reads a colour. null is unset: c is left as it was.
func (c *Color) UnmarshalJSON(b []byte) error {
	if string(b) == "null" {
		return nil
	}
	var n int
	if err := json.Unmarshal(b, &n); err == nil {
		v, err := ParseColor(strconv.Itoa(n))
		*c = v
		return err
	}
	var s string
	if err := json.Unmarshal(b, &s); err != nil {
		return fmt.Errorf("a colour is a name or a number: %s", b)
	}
	v, err := ParseColor(s)
	*c = v
	return err
}

// Style is what a role draws with.
type Style struct {
	Fg      Color `json:"fg"`
	Bg      Color `json:"bg"`
	Bold    bool  `json:"bold"`
	Reverse bool  `json:"reverse"`
}

// Roles are every role the eye paints with; skin.json may name only these.
var Roles = []string{
	"accent", "warning", "error", "ok", "dim", "selection",
	"header", "crumb", "key", "prompt", "message", "status",
	"table.header", "table.sorted",
	"pane.work", "pane.watch", "pane.focus",
}

// defaultStyles is the built-in skin: ANSI indices and default only. What he typed (prompt) and what
// the eye answers (message) are sentences to read: yellow is too faint on white, so they have the
// terminal's own text colour, and yellow is left to what needs attention.
func defaultStyles() map[string]Style {
	d := func(fg Color) Style { return Style{Fg: fg, Bg: Default} }
	return map[string]Style{
		"accent":       d(6),
		"warning":      d(3),
		"error":        d(1),
		"ok":           d(2),
		"dim":          d(8),
		"selection":    {Fg: Default, Bg: Default, Reverse: true},
		"header":       d(Default),
		"crumb":        {Fg: 6, Bg: Default, Bold: true},
		"key":          {Fg: 4, Bg: Default, Bold: true},
		"prompt":       {Fg: Default, Bg: Default, Bold: true},
		"message":      {Fg: Default, Bg: Default, Bold: true},
		"status":       d(Default),
		"table.header": {Fg: Default, Bg: Default, Bold: true},
		"table.sorted": {Fg: 6, Bg: Default, Bold: true},
		"pane.work":    d(6),
		"pane.watch":   d(4),
		"pane.focus":   {Fg: 3, Bg: Default, Bold: true},
	}
}

// Skin maps roles to styles. It implements table.Painter.
type Skin struct {
	styles  map[string]Style
	noColor bool
}

// DefaultSkin is the built-in skin.
func DefaultSkin() Skin { return Skin{styles: defaultStyles()} }

// NoColor returns the skin with colours off (NO_COLOR): bold and reverse
// remain, so the selection still shows.
func (s Skin) NoColor() Skin {
	s.noColor = true
	return s
}

// Style returns a role's style; an unknown role draws plain.
func (s Skin) Style(role string) Style {
	if st, ok := s.styles[role]; ok {
		return st
	}
	return Style{Fg: Default, Bg: Default}
}

// SkinFile is the skin's name in the eye's config directory.
const SkinFile = "skin.json"

// ParseSkin reads skin.json: an object from role to either a colour (the
// foreground) or {"fg", "bg", "bold", "reverse"}. Roles it does not name, and
// fields an object leaves out or sets to null, keep the default. Anything wrong
// in it, including anything but whitespace after the object, fails the whole
// file.
func ParseSkin(data []byte) (Skin, error) {
	var raw map[string]json.RawMessage
	dec := json.NewDecoder(bytes.NewReader(data))
	if err := dec.Decode(&raw); err != nil {
		return DefaultSkin(), err
	}
	if _, err := dec.Token(); err != io.EOF {
		return DefaultSkin(), errors.New("data after the JSON object")
	}
	if raw == nil {
		return DefaultSkin(), errors.New("not a JSON object")
	}
	known := map[string]bool{}
	for _, r := range Roles {
		known[r] = true
	}
	styles := defaultStyles()
	names := make([]string, 0, len(raw))
	for n := range raw {
		names = append(names, n)
	}
	sort.Strings(names)
	for _, role := range names {
		v := raw[role]
		if !known[role] {
			return DefaultSkin(), fmt.Errorf("unknown role %q", role)
		}
		if string(v) == "null" {
			continue
		}
		// An object overrides the default role field by field; a bare colour
		// is the whole style.
		st := Style{Fg: Default, Bg: Default}
		if len(v) > 0 && v[0] == '{' {
			st = styles[role]
			d := json.NewDecoder(bytes.NewReader(v))
			d.DisallowUnknownFields()
			if err := d.Decode(&st); err != nil {
				return DefaultSkin(), fmt.Errorf("role %q: %v", role, err)
			}
		} else if err := json.Unmarshal(v, &st.Fg); err != nil {
			return DefaultSkin(), fmt.Errorf("role %q: %v", role, err)
		}
		styles[role] = st
	}
	return Skin{styles: styles}, nil
}

// LoadSkin reads the skin at path. A missing file is the default, silently;
// a malformed one is the default plus the one status line that says so
// (decision 12: a malformed skin costs the skin, never the eye). noColor is
// whether NO_COLOR is set.
func LoadSkin(path string, noColor bool) (Skin, string) {
	skin, warn := DefaultSkin(), ""
	data, err := os.ReadFile(path)
	switch {
	case errors.Is(err, os.ErrNotExist):
	case err != nil:
		warn = fmt.Sprintf("%s: %v; using the default skin", SkinFile, err)
	default:
		if s, perr := ParseSkin(data); perr != nil {
			warn = fmt.Sprintf("%s is malformed (%v); using the default skin", SkinFile, perr)
		} else {
			skin = s
		}
	}
	if noColor {
		skin = skin.NoColor()
	}
	return skin, warn
}

// Paint wraps text in the role's SGR and a reset. Empty text stays empty.
func (s Skin) Paint(role, text string) string {
	if text == "" {
		return ""
	}
	st := s.Style(role)
	var codes []string
	if st.Bold {
		codes = append(codes, "1")
	}
	if st.Reverse {
		codes = append(codes, "7")
	}
	if !s.noColor {
		if st.Fg != Default {
			codes = append(codes, sgrColor(st.Fg, 30, 90))
		}
		if st.Bg != Default {
			codes = append(codes, sgrColor(st.Bg, 40, 100))
		}
	}
	if len(codes) == 0 {
		return text
	}
	return "\x1b[" + strings.Join(codes, ";") + "m" + text + "\x1b[0m"
}

func sgrColor(c Color, base, bright int) string {
	if c < 8 {
		return strconv.Itoa(base + int(c))
	}
	return strconv.Itoa(bright + int(c) - 8)
}
