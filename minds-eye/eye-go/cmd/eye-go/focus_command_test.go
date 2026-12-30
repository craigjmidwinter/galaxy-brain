package main

// RO-18: `:focus` and `:help` through the real wiring.

import (
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/twoup"
)

func typeLine(s *shell.Shell, line string) {
	s.Key(":")
	for _, r := range line {
		if r == ' ' {
			s.Key("space")
		} else {
			s.Key(string(r))
		}
	}
}

func workTarget(t *testing.T) stemd.Target {
	t.Helper()
	tg, _ := home.Occupant(twoup.Work).Target()
	return tg
}

func TestFocusCommand(t *testing.T) {
	f := fakestemd.Demo()
	m := uiOver(t, f, state.TwoUp{})
	for _, c := range []struct {
		from, line string
		want       stemd.Target
	}{
		{"", "focus brainstem", stemd.Target{Session: "brainstem"}},
		{"runners", "focus bosun@fabric", stemd.Target{Session: "bosun"}},
		{"fleet", "focus demo-game@greenhouse", stemd.Target{Session: "demo-game", Host: "greenhouse"}},
	} {
		if c.from != "" {
			m.s.Jump(c.from)
		}
		typeLine(m.s, c.line)
		m.s.Key("enter")
		if got := workTarget(t); got != c.want || m.s.Top() != home || len(m.s.Stack()) != 1 {
			t.Fatalf("%s: work %v, %d views, %q", c.line, got, len(m.s.Stack()), m.s.Message())
		}
		if home.Focused() != twoup.Work || home.Unarmed() {
			t.Fatalf("%s: focus %v, unarmed %v", c.line, home.Focused(), home.Unarmed())
		}
	}
	before := workTarget(t)
	for line, want := range map[string]string{
		"focus nobody": "focus: no session nobody",
		"focus":        "focus: name a session",
		"focus x@":     `focus: bad host in "x@"`,
	} {
		m.s.Jump("runners")
		m.s.Jump(line)
		if m.s.Message() != want || workTarget(t) != before || len(m.s.Stack()) != 2 {
			t.Errorf("%q: %q, work %v, %d views", line, m.s.Message(), workTarget(t), len(m.s.Stack()))
		}
		m.s.Key("esc")
	}
	for typed, want := range map[string]string{"focus brain": "focus brainstem", "focus demo-g": "focus demo-game@greenhouse"} {
		typeLine(m.s, typed)
		m.s.Key("tab")
		if m.s.Input() != want {
			t.Errorf("tab on %q: %q, %q", typed, m.s.Input(), m.s.Message())
		}
		m.s.Key("esc")
	}
	f.AssertOnlyGET(t)
}

// `:watch`, and an ask's `w` through it, put the session on the watch side of the real two-up.
func TestWatchFromTheUI(t *testing.T) {
	f := fakestemd.Demo()
	m := uiOver(t, f, state.TwoUp{})
	watched := func() stemd.Target {
		tg, _ := home.Occupant(twoup.Watch).Target()
		return tg
	}
	daisy := stemd.Target{Session: "daisy"}
	for _, c := range []struct {
		line string
		want stemd.Target
	}{
		{"watch daisy@fabric", daisy},
		{"watch demo-game", stemd.Target{Session: "demo-game", Host: "greenhouse"}}, // on one machine only
	} {
		m.s.Jump("runners")
		m.s.Jump(c.line)
		if got := watched(); got != c.want || len(m.s.Stack()) != 1 {
			t.Fatalf("%s: watching %v, %d views, %q", c.line, got, len(m.s.Stack()), m.s.Message())
		}
	}
	v := asksView(t, m)
	if !v.Table().Select("20261222-9d30f4") {
		t.Fatal("no ask of daisy's")
	}
	m.s.Key("w")
	if got := watched(); got != daisy || len(m.s.Stack()) != 1 {
		t.Fatalf("w on the ask: watching %v, %d views, %q", got, len(m.s.Stack()), m.s.Message())
	}
	m.s.Jump("runners")
	m.s.Jump("watch nobody")
	if m.s.Message() != "watch: no session nobody" || watched() != daisy || len(m.s.Stack()) != 2 {
		t.Fatalf("nobody: %q, watching %v, %d views", m.s.Message(), watched(), len(m.s.Stack()))
	}
	f.AssertOnlyGET(t)
}

func TestHelpCommand(t *testing.T) {
	m := uiOver(t, fakestemd.Demo(), state.TwoUp{})
	m.s.Key("?")
	want := screenOf(m.s, 160, 48)
	m.s.Key("esc")
	m.s.Jump("help")
	if got := screenOf(m.s, 160, 48); got != want || len(m.s.Stack()) != 2 {
		t.Fatalf(":help is not ?:\n%s", got)
	}
	m.s.Jump("help")
	if len(m.s.Stack()) != 2 {
		t.Fatal(":help on the help pushed another")
	}
}

// `?` draws one line for the watch-side mirror's printable keys and one for the picker's, and the
// row verbs' chords keep lines of their own.
func TestPrintableHelpGroups(t *testing.T) {
	m := uiOver(t, fakestemd.Demo(), state.TwoUp{Watching: state.Target{Session: "brainstem"}})
	check := func(where, label string, own ...string) {
		t.Helper()
		m.s.Key("?")
		f := screenOf(m.s, 160, 300)
		m.s.Key("esc")
		if n := strings.Count(f, "printable keys  "+label); n != 1 {
			t.Errorf("%s: %d group lines:\n%s", where, n, f)
		}
		for _, chord := range own {
			if !strings.Contains(f, "\n  "+chord+"  ") {
				t.Errorf("%s: %s has no line of its own:\n%s", where, chord, f)
			}
		}
		if strings.Contains(f, "\n  b  ") {
			t.Errorf("%s: b is listed alone:\n%s", where, f)
		}
	}
	m.s.Key("tab")
	check("watch mirror", twoup.ReadOnlyLabel, "s", "d", "t")
	m.s.Key("w")
	check("picker", "filter", "w", "d", "s", "l", "t")
}
