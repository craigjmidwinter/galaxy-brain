package main

// RO-19: the user's skin.json through the real wiring.

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// A magenta ground under table headers and a white one under the focused border: grounds that
// neither the default skin nor the demo's panes use. headerOn and borderOn are those grounds in a
// golden frame's style legend.
const (
	testSkin = `{"table.header":{"bg":"magenta"},"accent":{"bg":"white"}}`
	headerOn = "bg:5"
	borderOn = "bg:7"
)

// skinned is the two-up and then `:fleet`, as frames with their colours, for a home whose
// skin.json holds skin ("" for no file). The two-up's sides are mirrors, so a table header can
// only come from the pushed view.
func skinned(t *testing.T, skin, noColor string) (twoUp, fleetView, message string) {
	t.Helper()
	isolate(t)
	t.Setenv("NO_COLOR", noColor)
	// The preview's tests leave its banner set. These are the gated build's frames.
	banner := statusBanner
	statusBanner = ""
	t.Cleanup(func() { statusBanner = banner })
	if skin != "" {
		path, err := configPath()
		if err != nil {
			t.Fatal(err)
		}
		dir := filepath.Dir(path)
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, shell.SkinFile), []byte(skin), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	m := uiAt(t, fakestemd.Demo(), state.TwoUp{
		Work:     state.Target{Session: "conductor"},
		Watching: state.Target{Session: "brainstem"},
	})
	message = m.s.Message()
	frame := func() string { return strings.Join(golden.Frame(m.s, 120, 32), "\n") }
	twoUp = frame()
	m.s.Jump("fleet")
	if len(m.s.Stack()) != 2 {
		t.Fatalf(":fleet: %d views, %q", len(m.s.Stack()), m.s.Message())
	}
	m.round()
	return twoUp, frame(), message
}

func TestSkinReachesTheViews(t *testing.T) {
	twoUp, fleetView, message := skinned(t, testSkin, "")
	if !strings.Contains(twoUp, borderOn) {
		t.Errorf("the two-up does not wear the skin:\n%q", twoUp)
	}
	if !strings.Contains(fleetView, headerOn) {
		t.Errorf(":fleet does not wear the skin:\n%q", fleetView)
	}
	if message != "" {
		t.Errorf("message %q", message)
	}
}

func TestSkinUnderNoColor(t *testing.T) {
	twoUp, fleetView, _ := skinned(t, testSkin, "1")
	for _, f := range []string{twoUp, fleetView} {
		if strings.Contains(f, headerOn) || strings.Contains(f, borderOn) {
			t.Errorf("the skin's colour under NO_COLOR:\n%q", f)
		}
	}
}

func TestSkinMissingOrMalformed(t *testing.T) {
	for name, c := range map[string]struct{ skin, warning string }{
		"missing":   {"", ""},
		"malformed": {`{"table.header":{"bg":"magenta"},`, "skin.json is malformed"},
		"one bad":   {`{"table.header":{"bg":"magenta"},"accent":"mauve"}`, "skin.json is malformed"},
	} {
		t.Run(name, func(t *testing.T) {
			twoUp, fleetView, message := skinned(t, c.skin, "")
			for _, f := range []string{twoUp, fleetView} {
				if strings.Contains(f, headerOn) || strings.Contains(f, borderOn) {
					t.Errorf("not the default skin:\n%q", f)
				}
			}
			if c.warning == "" {
				if message != "" {
					t.Errorf("message %q", message)
				}
				return
			}
			if !strings.Contains(message, c.warning) || !strings.Contains(a10SGR.ReplaceAllString(twoUp, ""), c.warning) {
				t.Errorf("message %q, frame:\n%s", message, twoUp)
			}
		})
	}
}
