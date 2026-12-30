package main

import (
	"bytes"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"
)

// isolate points the config lookup at an empty temporary home.
func isolate(t *testing.T) string {
	t.Helper()
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	t.Setenv("APPDATA", filepath.Join(home, "AppData", "Roaming"))
	return home
}

func TestVersionLine(t *testing.T) {
	isolate(t)
	var out, errb bytes.Buffer
	if code := run([]string{"--version"}, &out, &errb); code != exitOK {
		t.Fatalf("exit %d, stderr %q", code, errb.String())
	}
	want := regexp.MustCompile(`^eye-go \S+ \S+ ` + runtime.GOOS + `/` + runtime.GOARCH + `( tags: \S+)?\n$`)
	if !want.MatchString(out.String()) {
		t.Fatalf("version line %q does not match %s", out.String(), want)
	}
}

func TestNoConfigRefuses(t *testing.T) {
	if startPreview != nil {
		t.Skip("the preview build starts the preview instead (preview_test.go)")
	}
	home := isolate(t)
	// A socket path that exists is not a reason to use it (decision 4).
	if err := os.MkdirAll(filepath.Join(home, ".cockpit"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(home, ".cockpit", "stemd-eye.sock"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	var out, errb bytes.Buffer
	if code := run(nil, &out, &errb); code != exitNoStemd {
		t.Fatalf("exit %d, want %d", code, exitNoStemd)
	}
	if got := strings.TrimSpace(errb.String()); got != noStemd {
		t.Fatalf("stderr %q, want %q", got, noStemd)
	}
	if out.Len() != 0 {
		t.Fatalf("stdout should be empty, got %q", out.String())
	}
}

func TestConfigPresentStillRefuses(t *testing.T) {
	if startPreview != nil {
		t.Skip("the preview build starts the preview instead (preview_test.go)")
	}
	isolate(t)
	path, err := configPath()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(`{"transport":"unix"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	var out, errb bytes.Buffer
	if code := run(nil, &out, &errb); code != exitNoStemd {
		t.Fatalf("exit %d, want %d", code, exitNoStemd)
	}
	if !strings.Contains(errb.String(), "no stemd client yet") {
		t.Fatalf("stderr %q", errb.String())
	}
}

func TestUnknownCommand(t *testing.T) {
	isolate(t)
	var out, errb bytes.Buffer
	if code := run([]string{"frobnicate"}, &out, &errb); code != exitUsage {
		t.Fatalf("exit %d, want %d", code, exitUsage)
	}
}

// TestDemoFirstFrame is the startup check's run: the two-up drawn, with the demo's data, in the
// first frame, and a clean exit. The demo starts as spike screen 5: the Conductor on the work side
// and brainstem watched; the demo's focus line (brainstem) is older than the state, so it is offered.
func TestDemoFirstFrame(t *testing.T) {
	isolate(t)
	var out, errb bytes.Buffer
	if code := run([]string{"--demo", "--exit-after-first-frame"}, &out, &errb); code != exitOK {
		t.Fatalf("exit %d, stderr %q", code, errb.String())
	}
	frame := regexp.MustCompile("\x1b\\[[0-9;?]*[A-Za-z]").ReplaceAllString(out.String(), "")
	for _, want := range []string{"demo data", "conductor (read-only build)", "◉ watching brainstem",
		"shift+F: show brainstem (fleet's focus) in the TOP panel",
		// RO-90: each side's screen is read before the first frame, so the boxes hold panes.
		"demo-mesh has been wedged 14m", "should the hourly cap be per runner or global?"} {
		if !strings.Contains(frame, want) {
			t.Fatalf("no %q in the first frame:\n%s", want, frame)
		}
	}
	if strings.Contains(frame, "waiting for the first screen") {
		t.Fatalf("a box waits for its first screen:\n%s", frame)
	}
	if _, err := os.Stat(filepath.Join(os.Getenv("HOME"), ".config", "eye", "state.json")); err == nil {
		t.Fatal("the demo wrote a state file")
	}
}

func TestFirstFrameNeedsDemo(t *testing.T) {
	if startPreview != nil {
		t.Skip("the preview build starts the preview instead (preview_test.go)")
	}
	isolate(t)
	var out, errb bytes.Buffer
	if code := run([]string{"--exit-after-first-frame"}, &out, &errb); code != exitUsage {
		t.Fatalf("exit %d, want %d", code, exitUsage)
	}
}
