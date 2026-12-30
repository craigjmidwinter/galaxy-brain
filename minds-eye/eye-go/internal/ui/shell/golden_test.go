package shell

// EC-06's golden frames, compared cell for cell by internal/golden (text and style).

import (
	"fmt"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
)

// goldenShell is the fixed scene: the fleet over the two-up, sorted by
// state, with the favourite hosts on, the filter line showing a regex.
func goldenShell(t *testing.T) *Shell {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "fleet")
	press(s, "shift+S", "down")
	press(s, "/")
	typeText(s, "a")
	press(s, "enter")
	return s
}

func TestGoldenFrames(t *testing.T) {
	for _, sz := range [][2]int{{160, 48}, {100, 30}, {80, 24}, {58, 20}} {
		s := goldenShell(t)
		w, h := sz[0], sz[1]
		golden.Assert(t, fmt.Sprintf("shell_%dx%d", w, h), golden.Frame(s, w, h))
		ansi16Only(t, s.Render(w, h))
	}
}

func TestGoldenKeysView(t *testing.T) {
	s := goldenShell(t)
	press(s, "?")
	golden.Assert(t, "keys_100x48", golden.Frame(s, 100, 48))
}
