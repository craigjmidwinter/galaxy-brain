package main

import (
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/twoup"
)

// In the builds with a banner a message is readable while the stemd does not answer, and no message
// hides the banner (RO-20).
func TestLongMessageKeepsTheBanner(t *testing.T) {
	banner := statusBanner
	t.Cleanup(func() { statusBanner = banner })
	statusBanner = tunnelNotes
	m := uiOver(t, fakestemd.Demo(), state.TwoUp{})
	hung := status{conn: "stemd fabric not answering", bad: true}
	const msg = "unknown command: fl (did you mean fleet?)"
	for _, c := range []struct {
		msg  string
		w    int
		want string
	}{
		{msg, 58, "read-only  │  " + msg},
		{msg, 80, "read-only  │  " + msg},
		{msg, 160, "read-only  │  stemd fabric not answering  │  " + msg},
		{strings.Repeat("x", 200), 58, "read-only  │  xxx"},
	} {
		m.s.Flash(c.msg)
		hung.show(m.s)
		lines := strings.Split(screenOf(m.s, c.w, 24), "\n")
		if got := lines[len(lines)-1]; !strings.HasPrefix(got, c.want) {
			t.Errorf("%d: %q, want %q", c.w, got, c.want)
		}
	}
}

// esc on a held focus switch never reaches the shell, and still takes the message away.
func TestEscOnAHeldSwitchClearsTheMessage(t *testing.T) {
	m := uiOver(t, fakestemd.Demo(), state.TwoUp{})
	m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{'j'}}) // he is busy: the switch is held
	m.s.Handle(twoup.FocusMsg{Focus: stemd.Focus{Session: "brainstem", Source: "stem-focus"}})
	if _, held := home.Held(); !held {
		t.Fatal("no switch is held")
	}
	m.s.Flash("a message")
	m.Update(tea.KeyMsg{Type: tea.KeyEsc})
	if _, held := home.Held(); held || m.s.Message() != "" {
		t.Errorf("after esc: held %v, message %q", held, m.s.Message())
	}
}

// Through the door the status line says read-only once, at every width, and still with a message.
func TestTunnelLineSaysReadOnlyOnce(t *testing.T) {
	banner := statusBanner
	t.Cleanup(func() { statusBanner = banner })
	statusBanner = tunnelNotes
	m := uiOver(t, fakestemd.Demo(), state.TwoUp{})
	m.base.Stemd = tunnelStemd
	m.round()
	last := func(w int) string {
		lines := strings.Split(screenOf(m.s, w, 24), "\n")
		return strings.TrimRight(lines[len(lines)-1], " ")
	}
	const counts = "stemd door (read-only) ✓  │  12 sessions · 3 asks · "
	for _, w := range []int{58, 80, 100, 160} {
		got := last(w)
		if !strings.HasPrefix(got, counts) || strings.Count(got, "read-only") != 1 {
			t.Errorf("%d: %q", w, got)
		}
		if w >= 80 && got != counts+tunnelNotes {
			t.Errorf("%d: %q, want the whole banner", w, got)
		}
	}
	m.s.Flash("a message")
	m.status.show(m.s)
	for _, w := range []int{58, 80, 100, 160} {
		if got := last(w); !strings.HasPrefix(got, "read-only  │  ") || !strings.HasSuffix(got, "a message") {
			t.Errorf("%d with a message: %q", w, got)
		}
	}
}
