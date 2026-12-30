package detail

// No goldens: the tests assert the story's text over the fake's demo fleet.

import (
	"context"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/events"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/navtest"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/queue"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

var sgr = regexp.MustCompile("\x1b\\[[0-9;]*m")

func demo(t testing.TB) []any {
	t.Helper()
	c := stemd.New(stemd.NewFake(fakestemd.Demo()), stemd.Options{})
	t.Cleanup(c.Close)
	f, err := fleet.Load(context.Background(), c)
	if err != nil {
		t.Fatal(err)
	}
	// The spike's demo serves no note, no stalled local session and no dialog: bosun is given
	// the first two here, and daisy the dialog.
	agents := append([]stemd.FleetRow(nil), f.Fleet.Agents...)
	for i := range agents {
		switch agents[i].Session {
		case "bosun":
			agents[i].Pane, agents[i].Note = "stalled", "no output for 25m: turn never ended"
		case "daisy":
			agents[i].Pane = "dialog"
		}
	}
	fl := *f.Fleet
	fl.Agents = agents
	f.Fleet = &fl
	q, err := queue.Load(context.Background(), c)
	if err != nil {
		t.Fatal(err)
	}
	var lines []stemd.BusEvent
	for i := 0; i < 25; i++ {
		lines = append(lines, stemd.BusEvent{Kind: stemd.EventLine, ID: int64(i + 1), TS: f.Now,
			Session: "bosun", State: "working", Msg: stemd.Text(fmt.Sprintf("step-%02d", i))})
	}
	lines = append(lines,
		stemd.BusEvent{Kind: stemd.EventLine, ID: 90, Session: "bosun", Msg: "other-host", Raw: `{"origin":"maple"}`},
		stemd.BusEvent{Kind: stemd.EventLine, ID: 91, Session: "bosun", Msg: "bad\x1b[2Jline"})
	return []any{f, q, events.Data{Events: lines, Replace: true}}
}

func draw(t *testing.T, target stemd.Target, w, h int, more ...any) string {
	t.Helper()
	v := New(target, Options{})
	for _, m := range append(demo(t), more...) {
		v.Update(m)
	}
	return sgr.ReplaceAllString(v.View(w, h), "")
}

func has(t *testing.T, got string, want ...string) {
	t.Helper()
	for _, s := range want {
		if !strings.Contains(got, s) {
			t.Errorf("no %q in:\n%s", s, got)
		}
	}
}

func hasNot(t *testing.T, got string, not ...string) {
	t.Helper()
	for _, s := range not {
		if strings.Contains(got, s) {
			t.Errorf("%q in:\n%s", s, got)
		}
	}
}

func TestLocalSession(t *testing.T) {
	got := draw(t, stemd.Target{Session: "bosun"}, 120, 100)
	has(t, got, "fabric · bosun · claude · ✕ wedged 2s", "harness claude", "project bosun",
		"id fabric/bosun", "started ", "host fabric", "runner fabric", "context 110k", "clients 0",
		"window-size latest", "stemd says: no output for 25m: turn never ended", "open asks: none",
		"queue (1):", "2aecf7.62  queued  5s  pane busy, typed when free", "last events, newest first (20):", "step-24", "bad?[2Jline",
		"◉ watching bosun")
	hasNot(t, got, "not known:", "invented queued message", "step-05", "other-host", "no scrollback", "%")
}

func TestRemoteSession(t *testing.T) {
	target := stemd.Target{Host: "maple", Session: "gb-lanes-lead"}
	got := draw(t, target, 120, 60)
	has(t, got, "maple · ", "no scrollback", "cwd demo/gb-lanes-lead", "runner maple", "context -",
		"queue: none", "not known: clients, window-size")
	hasNot(t, got, "clients 0", "context 0", "window-size latest")
	for _, k := range New(target, Options{}).Keys() {
		if k.Chord == "pgup" && !strings.Contains(k.Needs, "no scrollback") {
			t.Errorf("pgup needs %q", k.Needs)
		}
	}
}

func TestAsksAndMirrorFrame(t *testing.T) {
	target := stemd.Target{Session: "daisy"}
	got := draw(t, target, 120, 60, frame(target, "hello from the pane"))
	has(t, got, "open asks (1):", "20261222-9d30f4  eye TUI choice", "hello from the pane", "· live")
}

func TestDialog(t *testing.T) {
	target := stemd.Target{Session: "daisy"}
	has(t, draw(t, target, 120, 60, DialogMsg{Target: target, Err: errors.New("404")}), "dialog: not on the live pin")
	has(t, draw(t, target, 120, 60, DialogMsg{Target: target,
		Dialog: stemd.Dialog{Ask: "Run it?", Options: []stemd.DialogOption{{Key: "1", Label: "Yes"}}}}), "dialog: Run it?", "1. Yes")
}

func TestSmallAndUnloaded(t *testing.T) {
	got := draw(t, stemd.Target{Session: "bosun"}, 80, 20)
	has(t, got, "more lines", "◉ watching bosun")
	if n := strings.Count(got, "\n") + 1; n > 20 {
		t.Errorf("%d lines in 20", n)
	}
	v := New(stemd.Target{Session: "x"}, Options{Location: time.UTC})
	for _, h := range []int{1, 3, 5, 9} {
		v.View(10, h)
	}
	has(t, sgr.ReplaceAllString(v.View(100, 40), ""), "record: not read yet", "queue: not read yet")
}

func frame(t stemd.Target, text string) any {
	return mirror.FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: t, Text: stemd.Text(text), Cols: 80, Rows: 1}}
}

func TestA9Detail(t *testing.T) {
	d := demo(t)
	Seed(d[0])
	// A fixed clock: the demo's ages are seconds (the Conductor's is 2s), so the real clock would
	// redraw a frame between two keys and N8 would take the change for the key's doing.
	now := time.Unix(int64(d[0].(fleet.Data).Now), 0)
	old := Defaults
	Defaults.Now = func() time.Time { return now }
	t.Cleanup(func() { Defaults = old })
	target := stemd.Target{Session: "conductor"}
	navtest.Run(t, navtest.Subject{Name: "detail", Arg: "conductor",
		Setup: append(d, frame(target, "conductor screen"))})
}

// A wedged session on another machine says so, as the fleet does.
func TestRemoteWedged(t *testing.T) {
	got := draw(t, stemd.Target{Host: "maple", Session: "demo-mesh"}, 120, 60)
	has(t, got, "state ✕ wedged 14m", "claude · ✕ wedged 14m")
}

// The queue line says why the queue was not read; a session elsewhere needs no read.
func TestUnreadQueue(t *testing.T) {
	line := func(target stemd.Target, why string) string {
		v := New(target, Options{})
		v.Update(shell.ReadMsg{Queue: why})
		return strings.Join(v.queueLines(), "\n")
	}
	bosun := stemd.Target{Session: "bosun"}
	for why, want := range map[string]string{
		"":                     "queue: not read yet",
		table.NotServed:        "queue: not available from this stemd",
		"503 store-unreadable": "queue: not read: 503 store-unreadable",
	} {
		if got := line(bosun, why); got != want {
			t.Errorf("%q: %q", why, got)
		}
	}
	if got := line(stemd.Target{Host: "maple", Session: "demo-mesh"}, ""); got != RemoteQueue {
		t.Errorf("remote: %q", got)
	}
}

// This machine's own name is not another machine.
func TestOwnHostNameIsLocal(t *testing.T) {
	got := draw(t, stemd.Target{Host: "fabric", Session: "bosun"}, 120, 100)
	has(t, got, "state ✕ wedged", "context 110k", "queue (1):", "last events, newest first (20):")
	hasNot(t, got, "no scrollback", RemoteQueue, "another machine")
}

// `:detail` finds a session of this machine with and without the machine's name.
func TestDetailNamesASession(t *testing.T) {
	Seed(demo(t)[0])
	for arg, want := range map[string]stemd.Target{
		"bosun":           {Session: "bosun"},
		"bosun@fabric":    {Session: "bosun"},
		"demo-mesh@maple": {Session: "demo-mesh", Host: "maple"},
	} {
		if got, err := named(arg); err != nil || got != want {
			t.Errorf("%s: %v %v", arg, got, err)
		}
	}
	for _, arg := range []string{"nobody", "nobody@fabric", "demo-mesh@fabric", "demo-mesh"} {
		if got, err := named(arg); err == nil {
			t.Errorf("%s: %v", arg, got)
		}
	}
}

// The page does not say "not listed" or "none" of what was not read.
func TestDetailSaysWhatWasNotRead(t *testing.T) {
	v := New(stemd.Target{Host: "maple", Session: "nobody"}, Options{})
	d := demo(t)[0].(fleet.Data)
	v.Update(d)
	has(t, strings.Join(v.info, "\n"), "record: this session is not listed", "last events: not read yet")
	fed := *d.Federation
	fed.Runners = append([]stemd.Runner(nil), fed.Runners...)
	for i := range fed.Runners {
		fed.Runners[i].Reachable = fed.Runners[i].Runner != "maple"
	}
	v.Update(fleet.Data{Federation: &fed})
	has(t, strings.Join(v.info, "\n"), "record: not read yet")

	old := latest
	latest = seeded{}
	t.Cleanup(func() { latest = old })
	line := func(want string) {
		t.Helper()
		if got := Open(stemd.Target{Session: "bosun"}, Options{}).eventLines()[0]; got != want {
			t.Errorf("%q, want %q", got, want)
		}
	}
	line("last events: not read yet")
	Seed(events.Data{Replace: true})
	line("last events: none seen yet")
	Seed(events.Data{Events: []stemd.BusEvent{{Kind: stemd.EventReconnecting}}})
	line("last events: none seen yet")
	Seed(events.Data{Events: []stemd.BusEvent{{Kind: stemd.EventClosed, Err: stemd.ErrNoEventStream}}})
	line("last events: not available from this stemd")
	Seed(events.Data{Events: []stemd.BusEvent{{Kind: stemd.EventLine, Session: "bosun", Msg: "hello"}}})
	line("last events, newest first (1):")
}

// inOrder checks that want are in got, one after the other.
func inOrder(t *testing.T, got string, want ...string) {
	t.Helper()
	rest := got
	for _, s := range want {
		_, after, ok := strings.Cut(rest, s)
		if !ok {
			t.Errorf("no %q in its place in:\n%s", s, got)
			return
		}
		rest = after
	}
}

// The page has what he needs first and the plumbing last, so that a small terminal cuts the plumbing.
func TestWhatHeNeedsComesFirst(t *testing.T) {
	inOrder(t, draw(t, stemd.Target{Session: "bosun"}, 120, 100), "state ✕ wedged", "stemd says: ",
		"open asks: none", "queue (1):", "last events, newest first (20):", "bad?[2Jline", "step-24", "step-06",
		"project bosun · harness claude", "id fabric/bosun", "context 110k")

	far := stemd.Target{Host: "maple", Session: "demo-mesh"}
	for _, size := range [][2]int{{58, 16}, {80, 18}} { // the page's part of 58x20 and 80x24
		inOrder(t, draw(t, far, size[0], size[1]), "state ✕ wedged 14m", "why: not known", "open asks: none",
			"queue: none here", "last events: ", "project demo-mesh", "more lines")
	}
	v := New(far, Options{})
	for _, m := range demo(t) {
		v.Update(m)
	}
	v.View(58, 16)
	v.offset = v.last
	inOrder(t, sgr.ReplaceAllString(v.View(58, 16), ""), "no scrollback", "not known: clients, window-size")

	inOrder(t, draw(t, stemd.Target{Host: "maple", Session: "nobody"}, 120, 60),
		"record: this session is not listed", "open asks: none", "queue: none here", "last events: ",
		"host maple", "not known: project, harness")
}

// Through the door there is no index and there are no events: the page keeps its order.
func TestPageWithoutIndexOrEvents(t *testing.T) {
	d := demo(t)[0].(fleet.Data)
	v := New(stemd.Target{Session: "bosun"}, Options{})
	v.Update(fleet.Data{NoIndex: true, Fleet: d.Fleet, Federation: d.Federation, Now: d.Now})
	v.Update(shell.ReadMsg{Queue: table.NotServed})
	v.Update(events.Data{Events: []stemd.BusEvent{{Kind: stemd.EventClosed, Err: stemd.ErrNoEventStream}}})
	inOrder(t, sgr.ReplaceAllString(v.View(80, 40), ""), "open asks: not read yet",
		"queue: not available from this stemd", "last events: not available from this stemd",
		"context 110k", "not known: project")
}
