package mirror

import (
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// The header of a session that ended says so, not what it was doing before.
func TestGoneHeaderLine(t *testing.T) {
	now := time.Date(2026, 12, 23, 14, 0, 0, 0, time.UTC)
	for _, state := range []string{"● working", "! needs you"} {
		m := New(Options{Target: local, Now: func() time.Time { return now }})
		m.SetHeader(Header{Host: "fabric", Project: "galaxy-brain", Harness: "claude", State: state, Active: now.Add(-3 * time.Second)})
		m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameGone, Target: local}})
		if got := stripSGR(m.headerLine(56)); got != "fabric · galaxy-brain · claude · ○ gone" {
			t.Errorf("%s: %q", state, got)
		}
		m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: local, Cols: 1, Rows: 1, Text: "x"}})
		if got := stripSGR(m.headerLine(56)); state == "● working" && got != "fabric · galaxy-brain · claude · ● working · 3s" {
			t.Errorf("back: %q", got)
		}
	}
}
