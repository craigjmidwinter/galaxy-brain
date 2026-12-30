package mirror

import (
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/navtest"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// TestA9Mirror runs the A9 harness on a mirror pushed as a view. It registers `:mirror` in its
// own registry only: the commands that reach a mirror in the eye (`:watch`, the two-up) are
// RO-04's and RO-11's.
func TestA9Mirror(t *testing.T) {
	now := time.Date(2026, 12, 23, 14, 0, 0, 0, time.UTC)
	reg := shell.NewRegistry()
	reg.Register("mirror", nil, func(arg string) (shell.View, error) {
		if arg == "" {
			return nil, errNoSession
		}
		return New(Options{Target: stemd.Target{Session: stemd.Name(arg)}, Now: func() time.Time { return now },
			Fetch:     func(stemd.Target, int) {},
			Clipboard: func(string) {}}), nil
	}, func(arg string) []string {
		if strings.HasPrefix("demo-build", arg) {
			return []string{"demo-build"}
		}
		return nil
	})
	target := stemd.Target{Session: "demo-build"}
	var rows []string
	for i := 0; i < 12; i++ {
		rows = append(rows, "\x1b[32mline\x1b[0m "+itoa(i)+" "+strings.Repeat("wide ", 20))
	}
	navtest.Run(t, navtest.Subject{
		Name:     "mirror",
		Arg:      "demo-build",
		Registry: reg,
		Setup: []any{
			HeaderMsg{Target: target, Header: Header{Host: "fabric", Project: "galaxy-brain", Harness: "claude", State: "● working", Class: "working"}},
			FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: target, Cols: 120, Rows: 12,
				Text: stemd.Text(strings.Join(rows, "\n"))}},
		},
	})
}

type errString string

func (e errString) Error() string { return string(e) }

const errNoSession = errString("mirror: name a session")
