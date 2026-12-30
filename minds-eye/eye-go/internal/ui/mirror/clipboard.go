package mirror

import (
	"encoding/base64"
	"strings"
	"unicode/utf8"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
)

// MaxOSC52 caps the OSC 52 payload: the base64 text, 100 KiB.
const MaxOSC52 = 100 << 10

// OSC52 is the one escape the eye writes that is not drawing: it asks the terminal to put text on
// the clipboard. Each line of text passes sanitize.Line first, so no control reaches the payload;
// the payload is the base64 of that, cut on a rune boundary so it is at most MaxOSC52 bytes. cut
// reports that text was left out. RO-16's preview keeps this function as it is.
func OSC52(text string) (seq string, cut bool) {
	lines := strings.Split(text, "\n")
	for i, l := range lines {
		lines[i] = sanitize.Line(l)
	}
	clean := strings.Join(lines, "\n")
	limit := MaxOSC52 / 4 * 3
	if len(clean) > limit {
		clean, cut = clean[:limit], true
		for len(clean) > 0 && !utf8.ValidString(clean) {
			clean = clean[:len(clean)-1]
		}
	}
	return "\x1b]52;c;" + base64.StdEncoding.EncodeToString([]byte(clean)) + "\x07", cut
}
