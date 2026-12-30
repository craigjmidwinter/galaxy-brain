package events

import (
	"context"
	"encoding/json"
	"fmt"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/navtest"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

var sgr = regexp.MustCompile("\x1b\\[[0-9;]*m")

var noon = float64(time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC).Unix())

// line is an invented bus line as the client delivers it.
func line(id int64, state, session, origin, source, msg string) stemd.BusEvent {
	doc := map[string]any{"ts": noon + float64(id), "session": session, "state": state, "source": source, "msg": msg}
	if origin != "" {
		doc["origin"] = origin
	}
	raw, _ := json.Marshal(doc)
	return stemd.BusEvent{Kind: stemd.EventLine, ID: id, TS: noon + float64(id), Session: stemd.Name(session),
		State: stemd.Name(state), Source: stemd.Name(source), Msg: stemd.Text(msg), Raw: stemd.Text(raw)}
}

var resync = stemd.BusEvent{Kind: stemd.EventResync}

func sample() []stemd.BusEvent {
	return []stemd.BusEvent{
		line(1, "working", "demo-build", "", "", ""),
		line(2, "send-lost", "demo-docs", "", "stemd", "the pane never took it"),
		line(3, "done", "demo-signer", "greenhouse", "hook", "built and signed"),
		line(4, "queued", "conductor", "", "stemd", "waiting for the composer"),
		line(5, "needs_me", "demo-review", "tulip-box", "", "which branch?"),
		line(6, "stalled", "demo-tests", "tulip-box", "sweep", "quiet for 20m"),
		line(7, "send-refused", "demo-odd", "greenhouse", "stemd", "dialog on the pane"),
		line(8, "idle", "demo-bench", "", "hook", "ready"),
	}
}

type home struct{}

func (home) Init()                {}
func (home) Update(any)           {}
func (home) View(int, int) string { return "" }
func (home) Keys() []shell.Key    { return nil }
func (home) Title() string        { return "twoup" }
func (home) Crumb() string        { return "twoup" }

func launch(t testing.TB, d Data) (*shell.Shell, *View) {
	t.Helper()
	latest, down = nil, nil
	reg := shell.NewRegistry()
	reg.Register("twoup", nil, func(string) (shell.View, error) { return home{}, nil })
	Register(reg)
	s, err := shell.New(shell.Options{Registry: reg})
	if err != nil {
		t.Fatal(err)
	}
	s.Resize(120, 30)
	s.Jump("events")
	s.Handle(d)
	return s, s.Top().(*View)
}

func screen(s *shell.Shell) string { w, h := s.Size(); return sgr.ReplaceAllString(s.Render(w, h), "") }

func ids(v *View) []string {
	var out []string
	for _, r := range v.tab.Visible() {
		out = append(out, r.Key)
	}
	return out
}

type padded struct{ v *View }

func (p padded) Render(w, h int) string {
	out := strings.Split(p.v.View(w, h), "\n")
	for len(out) < h {
		out = append(out, "")
	}
	return strings.Join(out, "\n")
}

func TestGolden(t *testing.T) {
	v := New(Options{Location: time.UTC})
	ev := sample()
	v.Update(Data{Events: []stemd.BusEvent{ev[0], ev[1], resync, ev[2], line(9, "done", "demo-esc", "", "hook", "a\x1b[31mred\x07")}})
	golden.Assert(t, "events_80x8", golden.Frame(padded{v}, 80, 8))
}

func TestEscapesAreQuestionMarks(t *testing.T) {
	s, _ := launch(t, Data{Events: []stemd.BusEvent{line(1, "done", "x\x1b]0;t\x07", "", "", "a\x1b[2Jb\u202ec")}})
	for _, f := range []string{screen(s), func() string { s.Key("d"); return screen(s) }()} {
		if !strings.Contains(f, "a?[2Jb?c") || strings.ContainsAny(f, "\x1b\x07\u202e") {
			t.Errorf("%q", f)
		}
	}
}

func TestBurstKeeps5000(t *testing.T) {
	for _, batch := range []int{1, 1000, 10000} {
		s, v := launch(t, Data{})
		var all []stemd.BusEvent
		for i := 1; i <= 10000; i++ {
			all = append(all, line(int64(i), "working", "demo", "", "", "n"))
		}
		if batch == 1 {
			all = all[4900:] // 5100 lines one message at a time
			s.Handle(Data{Events: line5000()})
		}
		for c := range slices.Chunk(all, batch) {
			d := Data{Events: c}
			Seed(d)
			s.Handle(d)
		}
		got := ids(v)
		if len(got) != MaxLines || len(v.log.byKey) != MaxLines || len(latest) > MaxLines || v.tab.Cursor() != MaxLines-1 {
			t.Fatalf("batch %d: %d rows, %d keys, cursor %d", batch, len(got), len(v.log.byKey), v.tab.Cursor())
		}
		if got[0] != "#5001" || got[len(got)-1] != "#10000" {
			t.Fatalf("batch %d: %s..%s", batch, got[0], got[len(got)-1])
		}
	}
}

func line5000() (out []stemd.BusEvent) {
	for i := 1; i <= 4900; i++ {
		out = append(out, line(int64(i), "working", "demo", "", "", "n"))
	}
	return out
}

func TestPauseAndFollow(t *testing.T) {
	s, v := launch(t, Data{Events: sample()})
	if strings.Contains(screen(s), "paused") || v.tab.Cursor() != 7 {
		t.Fatal(screen(s))
	}
	s.Handle(Data{Events: []stemd.BusEvent{line(10, "done", "a", "", "", "")}})
	if v.tab.Cursor() != 8 {
		t.Fatal("not following")
	}
	s.Key("up")
	s.Handle(Data{Events: []stemd.BusEvent{line(11, "done", "b", "", "", "")}})
	if r, _ := v.tab.Selected(); r.Key != "#8" || !strings.Contains(screen(s), "paused · G to follow") {
		t.Fatalf("%s\n%s", r.Key, screen(s))
	}
	s.Key("shift+G")
	s.Handle(Data{Events: []stemd.BusEvent{line(12, "done", "c", "", "", "")}})
	if r, _ := v.tab.Selected(); r.Key != "#12" || strings.Contains(screen(s), "paused") {
		t.Fatalf("%s\n%s", r.Key, screen(s))
	}
	s.Key("shift+N")
	if !strings.Contains(screen(s), "sorted · G to follow") {
		t.Fatal(screen(s))
	}
	s.Key("shift+G")
	if letter, _ := v.tab.SortState(); letter != 0 || v.tab.Cursor() != v.tab.Len()-1 {
		t.Fatal("G does not restore arrival order")
	}
}

func TestFilterOverALiveStreamKeepsResync(t *testing.T) {
	s, v := launch(t, Data{Events: sample()})
	s.Key("/")
	for _, r := range "send-(lost|refused|stuck)" {
		s.Key(string(r))
	}
	s.Key("enter")
	s.Handle(Data{Events: []stemd.BusEvent{resync, line(20, "done", "no", "", "", ""), line(21, "send-stuck", "yes", "", "", "")}})
	if got := ids(v); !slices.Equal(got, []string{"#2", "#7", "#21"}) {
		t.Fatalf("%v", got)
	}
	f := screen(s)
	if !strings.Contains(f, resyncText) || strings.Contains(f, "paused") {
		t.Fatal(f)
	}
	if strings.Index(f, resyncText) > strings.Index(f, "send-stuck") || strings.Index(f, resyncText) < strings.Index(f, "demo-odd") {
		t.Fatal("the marker is out of place:\n" + f)
	}
}

type spy struct{ calls []string }

func (s *spy) Focus(_ shell.Ctx, t stemd.Target, _ string) {
	s.calls = append(s.calls, "focus "+string(t.Host)+"|"+string(t.Session))
}
func (s *spy) Watch(_ shell.Ctx, t stemd.Target, _ string) {
	s.calls = append(s.calls, "watch "+string(t.Host)+"|"+string(t.Session))
}

func TestRowVerbs(t *testing.T) {
	a := &spy{}
	DefaultActions = a
	defer func() { DefaultActions = nil }()
	s, v := launch(t, Data{Events: sample()})
	s.Key("enter")
	v.tab.Select("#3")
	s.Key("w")
	if want := []string{"focus |demo-bench", "watch greenhouse|demo-signer"}; !slices.Equal(a.calls, want) {
		t.Errorf("%q, want %q", a.calls, want)
	}
	s.Key("d")
	if f := screen(s); !strings.Contains(f, "bus line #3") || !strings.Contains(f, "built and signed") || !strings.Contains(f, "origin") {
		t.Error(f)
	}
}

func TestStreamStatus(t *testing.T) {
	s, _ := launch(t, Data{Events: sample()})
	s.Handle(Data{Events: []stemd.BusEvent{{Kind: stemd.EventReconnecting, Since: time.Now()}}})
	if !strings.Contains(screen(s), "reconnecting since") {
		t.Fatal(screen(s))
	}
	s.Handle(Data{Events: []stemd.BusEvent{line(30, "done", "x", "", "", "")}})
	if strings.Contains(screen(s), "reconnecting") {
		t.Fatal(screen(s))
	}
}

// follow runs Follow against a fake and returns a reader of what was posted.
func follow(t *testing.T, f *fakestemd.Fake) (wait func(n int) []stemd.BusEvent) {
	t.Helper()
	c := stemd.New(stemd.NewFake(f), stemd.Options{Backoff: []time.Duration{20 * time.Millisecond}})
	ctx, cancel := context.WithCancel(context.Background())
	ch := make(chan Data, 1000)
	done := make(chan struct{})
	go func() { defer close(done); Follow(ctx, c, func(d Data) { ch <- d }) }()
	t.Cleanup(func() { cancel(); <-done; c.Close() })
	var got []stemd.BusEvent
	return func(n int) []stemd.BusEvent {
		t.Helper()
		deadline := time.After(10 * time.Second)
		for {
			count := 0
			for _, e := range got {
				if e.Kind == stemd.EventLine || e.Kind == stemd.EventResync {
					count++
				}
			}
			if count >= n {
				return got
			}
			select {
			case d := <-ch:
				if d.Replace {
					got = nil
				}
				got = append(got, d.Events...)
			case <-deadline:
				t.Fatalf("%d of %d events", count, n)
			}
		}
	}
}

func push(f *fakestemd.Fake, from, to int) (end int64) {
	for i := from; i <= to; i++ {
		end = f.PushBus(map[string]any{"ts": noon, "session": "demo", "state": "working", "msg": fmt.Sprintf("n%d", i)})
	}
	return end
}

func msgs(ev []stemd.BusEvent) (out []string) {
	for _, e := range ev {
		switch e.Kind {
		case stemd.EventLine:
			out = append(out, string(e.Msg))
		case stemd.EventResync:
			out = append(out, "resync")
		}
	}
	return out
}

func seq(from, to int) (out []string) {
	for i := from; i <= to; i++ {
		out = append(out, fmt.Sprintf("n%d", i))
	}
	return out
}

func TestBackfillThenLive(t *testing.T) {
	f := fakestemd.Demo()
	f.Set("/api/bus", fakestemd.Row{"size": push(f, 1, 300)})
	push(f, 301, 305) // arrive between the read of the end and the stream
	wait := follow(t, f)
	if got := msgs(wait(205)); !slices.Equal(got, seq(101, 305)) {
		t.Fatalf("join: %d lines, %v...%v", len(got), got[:3], got[len(got)-3:])
	}
	push(f, 306, 320)
	wait(220)
	f.CutStreams()
	push(f, 321, 330)
	if got := msgs(wait(230)); !slices.Equal(got, seq(101, 330)) {
		t.Fatalf("after a cut: %d lines", len(got))
	}
}

func TestEmptyBusThenLive(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{})
	f.Set("/api/bus", fakestemd.Row{"size": 0})
	wait := follow(t, f) // the fixtures' own 13 bus lines come first
	push(f, 1, 3)
	if got := msgs(wait(13 + 3)); !slices.Equal(got[len(got)-3:], seq(1, 3)) {
		t.Fatal(got)
	}
}

func TestResyncFromTheStream(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{ReplayMax: 2000})
	f.Set("/api/bus", fakestemd.Row{"size": push(f, 1, 100)})
	got := msgs(follow(t, f)(2))
	if got[0] != "resync" || got[len(got)-1] != "n100" {
		t.Fatalf("%v", got)
	}
}

func TestA9Events(t *testing.T) {
	// The churn replaces the log: lines appear above the middle, go from above it, and swap.
	s := sample()
	older := []stemd.BusEvent{line(101, "done", "old-a", "", "", ""), line(102, "done", "old-b", "", "", "")}
	swapped := slices.Clone(s[2:])
	swapped[0], swapped[5] = swapped[5], swapped[0]
	navtest.Run(t, navtest.Subject{
		Name:  "events",
		Setup: []any{Data{Events: s, Replace: true}},
		Churn: [][]any{
			{Data{Events: slices.Concat(older, s), Replace: true}},
			{Data{Events: s[2:], Replace: true}},
			{Data{Events: swapped, Replace: true}},
		},
	})
}

func TestCount(t *testing.T) {
	s, _ := launch(t, Data{Events: sample(), Replace: true})
	if l := strings.Split(screen(s), "\n")[3]; !strings.Contains(l, " > events  8 latest events ─") {
		t.Errorf("%q", l)
	}
	s, _ = launch(t, Data{})
	if l := strings.Split(screen(s), "\n")[3]; !strings.Contains(l, " > events ─") {
		t.Errorf("none: %q", l)
	}
}
