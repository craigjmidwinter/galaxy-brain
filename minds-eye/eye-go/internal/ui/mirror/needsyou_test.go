package mirror

import (
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// A dialog's header line says needs you in the warning colour at any width it can be said in: the
// class word goes first, then the mark moves to the front of the line (RO-18).
func TestDialogNeedsYouAtEveryWidth(t *testing.T) {
	m := New(Options{Target: local})
	m.Update(HeaderMsg{Target: local, Header: Header{Host: "fabric", Project: "galaxy-brain", Harness: "claude", Class: "dialog"}})
	for w, want := range map[int]string{
		80: "fabric · galaxy-brain · claude · ! needs you (dialog)",
		46: "fabric · galaxy-brain · claude · ! needs you",
		30: "! needs you · fabric · galaxy…",
		11: "! needs you",
	} {
		line := m.Body(w, 2)[0]
		if got := stripSGR(line); got != want || table.Width(got) > w {
			t.Errorf("%d: %q, want %q", w, got, want)
		}
		painted := shell.DefaultSkin().Paint("warning", "! needs you")
		if w < 46 && line[:len(painted)-len("\x1b[0m")] != painted[:len(painted)-len("\x1b[0m")] {
			t.Errorf("%d: not in the warning colour: %q", w, line)
		}
	}
}

// The header line says the list's word; a pane class alone is never given a word of its own.
func TestHeaderSaysTheListsState(t *testing.T) {
	now := time.Date(2026, 12, 23, 14, 0, 0, 0, time.UTC)
	for _, c := range []struct {
		state string
		class stemd.Name
		want  string
	}{
		{"● waiting", "prompt-idle", "● waiting · 5m"},
		{"✕ wedged 4m", "stalled", "✕ wedged 4m"},
		{"! needs you", "", "! needs you · 5m"},
		{"○ not live", "dialog", "○ not live · 5m"},
		{"", "dead", "✕ pane dead · 5m"},
		{"", "working", "? unknown · 5m"},
	} {
		m := New(Options{Target: local, Now: func() time.Time { return now }})
		m.SetHeader(Header{Host: "fabric", State: c.state, Class: c.class, Active: now.Add(-5 * time.Minute)})
		if got := stripSGR(m.headerLine(60)); got != "fabric · "+c.want {
			t.Errorf("%q %q: %q", c.state, c.class, got)
		}
	}
}
