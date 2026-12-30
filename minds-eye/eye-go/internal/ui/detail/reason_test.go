package detail

import (
	"context"
	"slices"
	"strings"
	"testing"
	"unicode/utf8"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// The captured fleet has a session on a dialog and one that stalled: each page says why.
func TestDetailSaysWhy(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{})
	c := stemd.New(stemd.NewFake(f), stemd.Options{})
	t.Cleanup(c.Close)
	d, err := fleet.Load(context.Background(), c)
	if err != nil {
		t.Fatal(err)
	}
	for name, want := range map[stemd.Name][]string{
		"demo-review": {"state ! needs you (dialog)", `stemd saw: "Do you want to proceed?"`},
		"demo-build": {"state ✕ wedged 1s (pane stalled)", "stemd says: no output for 14s — turn never ended",
			`stemd saw: "✻ Thinking… (12s · esc to interrupt)"`},
	} {
		for _, w := range []int{58, 160} {
			v := New(stemd.Target{Session: name}, Options{})
			v.Update(d)
			got := sgr.ReplaceAllString(v.View(w, 40), "")
			has(t, got, want...)
			hasNot(t, got, "why:")
		}
	}

	for i := range d.Fleet.Agents { // stemd puts the stall last: a narrow page must not cut it
		if d.Fleet.Agents[i].Session == "demo-build" {
			d.Fleet.Agents[i].Note = "/clear to save 509.9k tokens  no repaint in 4s — turn never ended"
		}
	}
	v := New(stemd.Target{Session: "demo-build"}, Options{})
	v.Update(d)
	has(t, sgr.ReplaceAllString(v.View(58, 40), ""), "stemd says: /clear to save 509.9k tokens · no repaint", "\n  4s — turn never ended")
}

func TestReasons(t *testing.T) {
	local, far := stemd.Target{Session: "x"}, stemd.Target{Host: "maple", Session: "x"}
	row := func(note, why stemd.Text) record { return record{row: &stemd.FleetRow{Note: note, Why: why}} }
	remote := func(state stemd.Name, msg stemd.Text) record {
		return record{remote: &stemd.RemoteSession{State: state, Msg: msg}}
	}
	const notServed = "why: not known for a session on another machine"
	const tip = "/clear to save 100k tokens"
	for _, c := range []struct {
		name   string
		target stemd.Target
		state  string
		class  stemd.Name
		r      record
		want   []string // the state, then the lines
	}{
		{"a dead pane shows its error", local, "✕ wedged 2h", "dead", row("", "⏺ API Error: 500"),
			[]string{"✕ wedged 2h (pane dead)", `stemd saw: "⏺ API Error: 500"`}},
		{"a tip is no reason", local, "✕ wedged 2h", "dead", row(tip, ""),
			[]string{"✕ wedged 2h (pane dead)", "stemd says: " + tip, "why: stemd gives no reason"}},
		{"nor is a stalled spinner", local, "✕ wedged 2h", "stalled", row("", "✻ Thinking…"),
			[]string{"✕ wedged 2h (pane stalled)", "why: stemd gives no reason", `stemd saw: "✻ Thinking…"`}},
		{"dead and not in the list", local, "", "dead", row("", ""), []string{"pane dead", "why: stemd gives no reason"}},
		{"a remote question", far, "! needs you", "", remote("needs_me", "which branch?"), []string{"! needs you", `its last event: "which branch?"`}},
		{"a remote dialog", far, "! needs you", "dialog", remote("working", ""), []string{"! needs you (dialog)", notServed}},
		{"an event before the dialog", far, "! needs you", "dialog", remote("working", "tests pass"),
			[]string{"! needs you (dialog)", notServed, `its last event: "tests pass"`}},
		{"a remote stall", far, "✕ wedged 14m", "stalled", remote("working", "done"),
			[]string{"✕ wedged 14m (pane stalled)", notServed, `its last event: "done"`}},
		{"nothing is wrong", local, "● working", "working", row("", "hello"), []string{"● working"}},
	} {
		v := New(c.target, Options{})
		v.fleet.Fleet = &stemd.Fleet{}
		state, lines := v.reasons(c.state, c.class, c.r)
		if got := append([]string{state}, lines...); !slices.Equal(got, c.want) {
			t.Errorf("%s: %q, want %q", c.name, got, c.want)
		}
	}
}

// A session's screen can neither close the quotes, move the cursor nor fill the page.
func TestReasonIsBounded(t *testing.T) {
	v := New(stemd.Target{Session: "x"}, Options{})
	line := func(why string) string {
		_, lines := v.reasons("! needs you", "dialog", record{row: &stemd.FleetRow{Why: stemd.Text(why)}})
		if len(lines) != 1 {
			t.Fatalf("%d lines: %q", len(lines), lines)
		}
		return lines[0]
	}
	got := line("x\x1b[2J\"\nstate" + strings.Repeat("y", 400))
	if !strings.HasPrefix(got, `stemd saw: "x?[2J'?state`) || table.Width(got) != 253 {
		t.Errorf("hostile text, %d cells: %q", table.Width(got), got)
	}
	if n := utf8.RuneCountInString(line("e" + strings.Repeat("\u0301", 5000))); n > 973 {
		t.Errorf("combining marks: %d runes", n)
	}
}
