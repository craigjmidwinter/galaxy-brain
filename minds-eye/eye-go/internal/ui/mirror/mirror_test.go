package mirror

import (
	"context"
	"encoding/base64"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"
	"unicode/utf8"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/vt"
)

var local = stemd.Target{Session: "demo-build"}

// ctx records what a key asks of the shell.
type ctx struct{ flashes []string }

func (c *ctx) Push(shell.View) {}
func (c *ctx) Pop()            {}
func (c *ctx) Jump(string)     {}
func (c *ctx) Flash(m string)  { c.flashes = append(c.flashes, m) }
func (c *ctx) last() string {
	if len(c.flashes) == 0 {
		return ""
	}
	return c.flashes[len(c.flashes)-1]
}

// clock is an injected clock.
type clock struct {
	mu  sync.Mutex
	now time.Time
}

func (c *clock) Now() time.Time { c.mu.Lock(); defer c.mu.Unlock(); return c.now }
func (c *clock) Add(d time.Duration) {
	c.mu.Lock()
	c.now = c.now.Add(d)
	c.mu.Unlock()
}

func streamHealth(f *fakestemd.Fake) {
	f.Set("/api/health", fakestemd.Row{"ok": true, "eye_contract": 1, "features": []string{"screen-stream"},
		"door": "unix", "conductor": true, "writes": false})
}

func client(t *testing.T, f *fakestemd.Fake) *stemd.Client {
	t.Helper()
	c := stemd.New(stemd.NewFake(f), stemd.Options{
		Backoff:     []time.Duration{300 * time.Millisecond},
		PollLocal:   20 * time.Millisecond,
		PollRemote:  40 * time.Millisecond,
		ReadTimeout: 3 * time.Second,
		Watchdog:    5 * time.Second,
	})
	t.Cleanup(c.Close)
	return c
}

// rig is a mirror and its runner over the fake, with the messages the runner sends.
type rig struct {
	f   *fakestemd.Fake
	c   *stemd.Client
	m   *Model
	r   *Runner
	msg chan any
	clk *clock
	ctx context.Context
}

func newRig(t *testing.T, stream bool, target stemd.Target, ro RunnerOptions) *rig {
	t.Helper()
	f := fakestemd.New(fakestemd.Options{})
	if stream {
		streamHealth(f)
	}
	g := &rig{f: f, c: client(t, f), msg: make(chan any, 256), clk: &clock{now: time.Now()}}
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	g.ctx = ctx
	if ro.Now == nil {
		ro.Now = g.clk.Now
	}
	g.r = NewRunner(ctx, g.c, target, func(m any) { g.msg <- m }, ro)
	t.Cleanup(g.r.Close)
	g.m = New(Options{Target: target, Now: g.clk.Now, WorkSide: "fleet", Fetch: g.r.Fetch,
		PollLocal: 20 * time.Millisecond, PollRemote: 40 * time.Millisecond})
	return g
}

// next takes the runner's next message without applying it.
func (g *rig) next(t *testing.T, what string) any {
	t.Helper()
	select {
	case m := <-g.msg:
		return m
	case <-time.After(10 * time.Second):
		t.Fatalf("no message (%s) within 10 s", what)
	}
	return nil
}

// until applies messages, one Update each, until ok holds.
func (g *rig) until(t *testing.T, what string, ok func(m *Model) bool) {
	t.Helper()
	for !ok(g.m) {
		g.m.Update(g.next(t, what))
	}
}

var sgrRE = regexp.MustCompile("\x1b\\[[0-9;]*m")

func stripSGR(s string) string { return sgrRE.ReplaceAllString(s, "") }

func title(m *Model) string { return m.BorderTitle() }

func waitFor(t *testing.T, what string, ok func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !ok() {
		if time.Now().After(deadline) {
			t.Fatalf("%s: not within 5 s", what)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func TestFrameWithinOneUpdate(t *testing.T) {
	g := newRig(t, true, local, RunnerOptions{})
	g.r.Show()
	if strings.Contains(g.m.Render(80, 10), "esc to interrupt") {
		t.Fatal("a screen before any frame")
	}
	g.m.Update(g.next(t, "the first frame"))
	out := stripSGR(g.m.Render(80, 10))
	if !strings.Contains(out, "esc to interrupt") || g.m.State() != Live {
		t.Fatalf("one update did not draw the frame (state %v):\n%s", g.m.State(), out)
	}
}

func TestFourStates(t *testing.T) {
	// live: the stream route.
	g := newRig(t, true, local, RunnerOptions{})
	g.r.Show()
	g.until(t, "live", func(m *Model) bool { return m.State() == Live })
	if got := title(g.m); got != "◉ watching demo-build · live" {
		t.Errorf("live title %q", got)
	}
	// reconnecting: the stream is cut.
	g.f.CutStreams()
	g.until(t, "reconnecting", func(m *Model) bool { return m.State() == Reconnecting })
	if got := title(g.m); !strings.HasPrefix(got, "◉ watching demo-build · reconnecting ") {
		t.Errorf("reconnecting title %q", got)
	}
	g.until(t, "live again", func(m *Model) bool { return m.State() == Live })
	// gone: the session ends; the last frame stays, dimmed, with the time.
	g.f.Drop("demo-build")
	g.until(t, "gone", func(m *Model) bool { return m.State() == Gone })
	want := "◉ watching demo-build · gone " + g.clk.Now().Format("15:04:05")
	if got := title(g.m); got != want {
		t.Errorf("gone title %q, want %q", got, want)
	}
	if out := stripSGR(g.m.Render(80, 10)); !strings.Contains(out, "esc to interrupt") {
		t.Errorf("gone dropped the last frame:\n%s", out)
	}
	if !allDim(g.m.Render(80, 10), "esc to interrupt") {
		t.Error("the gone frame is not dimmed")
	}

	// polled: no stream route in health.
	p := newRig(t, false, local, RunnerOptions{})
	p.r.Show()
	p.until(t, "polled", func(m *Model) bool { return m.State() == Polled })
	if got := title(p.m); got != "◉ watching demo-build · polled 0.02s" {
		t.Errorf("polled title %q", got)
	}
	for _, r := range p.f.Requests() {
		if strings.HasSuffix(r.Path, "/stream") {
			t.Errorf("a polled mirror asked for %s", r.Path)
		}
	}
	// The production intervals read as decision 6 writes them.
	m := New(Options{Target: stemd.Target{Host: "greenhouse", Session: "x"}})
	m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: m.Target(), Polled: true, Remote: true}})
	if got := m.StateLabel(); got != "polled 1s" {
		t.Errorf("remote polled %q", got)
	}
	w := New(Options{Target: local, Side: Work})
	w.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: local}})
	if got := w.BorderTitle(); got != "demo-build (read-only build) · live" {
		t.Errorf("work-side title %q", got)
	}
}

// allDim reports that every cell of every line holding s is dim.
func allDim(frame, s string) bool {
	for _, l := range strings.Split(frame, "\n") {
		if !strings.Contains(stripSGR(l), s) {
			continue
		}
		g := vt.ParseSGR(l, 0)
		inner := false
		for x := 1; x < g.Cols()-1; x++ {
			c := g.At(x, 0)
			if c.Text != " " && c.Text != "" && c.Style.Attrs&vt.Dim == 0 {
				return false
			}
			inner = true
		}
		return inner
	}
	return false
}

func TestDroppedStreamCountsAndNeverShowsTheOldTitle(t *testing.T) {
	g := newRig(t, true, local, RunnerOptions{})
	g.r.Show()
	g.until(t, "live", func(m *Model) bool { return m.State() == Live })
	g.f.CutStreams()
	g.until(t, "reconnecting", func(m *Model) bool { return m.State() == Reconnecting })
	var ages []string
	for i := 0; i < 3; i++ {
		tl := title(g.m)
		if strings.Contains(tl, "live") {
			t.Fatalf("reconnecting title says live: %q", tl)
		}
		if !allDim(g.m.Render(80, 10), "esc to interrupt") {
			t.Error("the content is not dimmed while reconnecting")
		}
		ages = append(ages, strings.TrimPrefix(tl, "◉ watching demo-build · reconnecting "))
		g.clk.Add(6 * time.Second)
	}
	if strings.Join(ages, " ") != "0s 6s 12s" {
		t.Errorf("ages %q do not grow with the clock", ages)
	}
	// A repeated reconnecting frame does not restart the age.
	since := g.m.since
	g.m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameReconnecting, Target: local, Since: time.Now()}})
	if g.m.since != since {
		t.Error("a second reconnecting frame reset the age")
	}
}

func TestHiddenMirrorHoldsNoSubscription(t *testing.T) {
	var mu sync.Mutex
	var pending []func()
	after := func(d time.Duration, f func()) func() bool {
		mu.Lock()
		defer mu.Unlock()
		pending = append(pending, f)
		return func() bool { return true }
	}
	fire := func() {
		mu.Lock()
		fs := pending
		pending = nil
		mu.Unlock()
		for _, f := range fs {
			f()
		}
	}
	g := newRig(t, true, local, RunnerOptions{AfterFunc: after})
	subs := func() int { return g.f.ScreenSubscribers("demo-build") }
	g.r.Show()
	g.until(t, "live", func(m *Model) bool { return m.State() == Live })
	waitFor(t, "one subscriber", func() bool { return subs() == 1 })

	g.r.Hide()
	g.clk.Add(9 * time.Second)
	fire()
	time.Sleep(100 * time.Millisecond)
	if n := subs(); n != 1 || !g.r.Subscribed() {
		t.Fatalf("hidden 9 s: %d subscribers, want 1", n)
	}
	g.clk.Add(1500 * time.Millisecond)
	fire()
	waitFor(t, "no subscriber after 10 s hidden", func() bool { return subs() == 0 })
	if g.r.Subscribed() {
		t.Error("the runner says it is still subscribed")
	}
	g.until(t, "not live while unsubscribed", func(m *Model) bool { return m.State() == Reconnecting })

	g.f.SetScreen("demo-build", "fresh screen", 80, 24)
	g.r.Show()
	g.until(t, "a fresh frame", func(m *Model) bool {
		return m.State() == Live && strings.Contains(stripSGR(m.Render(80, 10)), "fresh screen")
	})
	waitFor(t, "one subscriber again", func() bool { return subs() == 1 })

	// Shown again within the window: the subscription is kept.
	g.r.Hide()
	g.clk.Add(5 * time.Second)
	g.r.Show()
	g.clk.Add(10 * time.Second)
	fire()
	time.Sleep(100 * time.Millisecond)
	if subs() != 1 {
		t.Error("a mirror shown again lost its subscription")
	}
}

func TestPrintableKeyOnWatchSideGoesNowhere(t *testing.T) {
	g := newRig(t, true, local, RunnerOptions{})
	var fetched []int
	var copied []string
	m := New(Options{Target: local, Side: Watch, WorkSide: "fleet", Now: g.clk.Now,
		Fetch:     func(_ stemd.Target, n int) { fetched = append(fetched, n) },
		Clipboard: func(s string) { copied = append(copied, s) }})
	m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: local, Text: "a screen", Cols: 80}})
	own := map[string]bool{}
	for _, k := range m.Keys() {
		own[k.Chord] = true
	}
	var chords []string
	for r := ' ' + 1; r <= '~'; r++ {
		c := string(r)
		if r >= 'A' && r <= 'Z' {
			c = "shift+" + c
		}
		chords = append(chords, c)
	}
	chords = append(chords, "space", "é", "東")
	before, frame := m.Version(), m.Render(80, 10)
	for _, c := range chords {
		if own[c] {
			continue
		}
		var x ctx
		res := m.Press(c, &x)
		if res.Handled || !res.MoveFocus || res.Status != "the mirror is read-only: focus moved to fleet" || len(x.flashes) != 0 {
			t.Errorf("%s on the watch side: %+v %q", c, res, x.flashes)
		}
	}
	if m.Version() != before || m.Render(80, 10) != frame || len(fetched) != 0 || len(copied) != 0 {
		t.Error("a refused key changed the mirror or reached its hooks")
	}
	// The work side refuses too, without moving focus.
	m.SetSide(Work)
	if res := m.Press("a", &ctx{}); res.Handled || res.MoveFocus || res.Status == "" {
		t.Errorf("work side: %+v", res)
	}
	// Not printable: not the mirror's to refuse.
	if res := m.Press("ctrl+x", &ctx{}); res != (KeyResult{}) {
		t.Errorf("ctrl+x: %+v", res)
	}

	// Through a shell, with the mirror pushed over the fake: nothing but GETs ever leave.
	reg := shell.NewRegistry()
	reg.Register("root", nil, func(string) (shell.View, error) { return rootView{}, nil })
	reg.Register("mirror", nil, func(string) (shell.View, error) {
		g.r.Show()
		g.m.SetSide(Watch)
		return g.m, nil
	})
	s, err := shell.New(shell.Options{Registry: reg, Root: "root"})
	if err != nil {
		t.Fatal(err)
	}
	s.Jump("mirror")
	g.until(t, "live", func(m *Model) bool { return m.State() == Live })
	for _, c := range chords {
		if c != ":" && c != "/" && c != "?" { // the shell's own
			s.Key(c)
		}
	}
	if n := g.f.NonGET(); len(n) != 0 {
		t.Errorf("requests other than GET: %+v", n)
	}
	g.f.AssertOnlyGET(t)
}

type rootView struct{}

func (rootView) Init()                {}
func (rootView) Update(any)           {}
func (rootView) View(int, int) string { return "" }
func (rootView) Keys() []shell.Key    { return nil }
func (rootView) Title() string        { return "root" }
func (rootView) Crumb() string        { return "root" }

func TestSameFrameDoesNotRedraw(t *testing.T) {
	m := New(Options{Target: local})
	f := stemd.Frame{Kind: stemd.FrameScreen, Target: local, Text: "x", Cols: 10}
	m.Update(FrameMsg{Frame: f})
	v, p := m.Version(), m.parses
	m.Update(FrameMsg{Frame: f})
	if m.Version() != v || m.parses != p {
		t.Error("an identical frame was parsed again")
	}
	m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: local, Text: "y", Cols: 10}})
	if m.Version() == v || m.parses != p+1 {
		t.Error("a new frame was not drawn")
	}
	// Another target's frame is not this mirror's.
	m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: stemd.Target{Session: "other"}, Text: "z"}})
	if strings.Contains(stripSGR(m.Render(20, 5)), "z") {
		t.Error("drew another session's frame")
	}
}

func TestCursorIsADimBlockAndPanMarks(t *testing.T) {
	m := New(Options{Target: local})
	text := "short\n" + strings.Repeat("abcdefghij", 5)
	m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: local, Text: stemd.Text(text), Cols: 50,
		Cursor: stemd.Some(stemd.Cursor{X: 2, Y: 0, Visible: true})}})
	out := strings.Split(m.Render(22, 5), "\n")
	// Row 2 of the box is the first screen row ("short"), after the border and the header line.
	g := vt.ParseSGR(out[2], 0)
	if c := g.At(3, 0); c.Text != "o" || c.Style != cursorStyle {
		t.Errorf("cursor cell %+v, want a dim reverse block on %q", c, "o")
	}
	if got := stripSGR(out[3]); got != "│abcdefghijabcdefghi›│" {
		t.Errorf("cropped row %q", got)
	}
	var x ctx
	m.Press("l", &x)
	if got := stripSGR(strings.Split(m.Render(22, 5), "\n")[3]); got != "│‹jabcdefghijabcdefg›│" {
		t.Errorf("panned row %q", got)
	}
	for range 4 {
		m.Press("l", &x)
	}
	if x.last() != "mirror: nothing more to the right" {
		t.Errorf("pan past the end: %q", x.flashes)
	}
	for range 5 {
		m.Press("h", &x)
	}
	if x.last() != "mirror: at the left edge" {
		t.Errorf("pan past the start: %q", x.flashes)
	}
}

func TestBottomAnchored(t *testing.T) {
	m := New(Options{Target: local})
	var lines []string
	for i := 0; i < 30; i++ {
		lines = append(lines, "line "+string(rune('A'+i%26)))
	}
	lines[29] = "footer"
	m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: local, Text: stemd.Text(strings.Join(lines, "\n")), Cols: 20}})
	out := strings.Split(stripSGR(m.Render(20, 8)), "\n")
	if out[6] != "│footer            │" || out[2] != "│line Z            │" {
		t.Errorf("not bottom-anchored:\n%s", strings.Join(out, "\n"))
	}
}

func TestScrollbackLocalAndRemote(t *testing.T) {
	g := newRig(t, true, local, RunnerOptions{})
	var lines []string
	for i := 0; i < 100; i++ {
		lines = append(lines, "row "+itoa(i))
	}
	g.f.SetScreen("demo-build", strings.Join(lines, "\n"), 40, 100)
	g.r.Show()
	g.until(t, "live", func(m *Model) bool { return m.State() == Live })
	g.m.Render(40, 13) // ten screen rows
	var x ctx
	g.m.Press("pgup", &x)
	g.until(t, "the scrollback", func(m *Model) bool { return m.sb != nil })
	asked := ""
	for _, r := range g.f.Requests() {
		if r.Path == "/api/screen/demo-build" {
			asked = r.Query
		}
	}
	if asked != "lines=20" {
		t.Errorf("PgUp asked %q, want lines=20 (rows*2)", asked)
	}
	out := stripSGR(g.m.Render(40, 13))
	if !strings.Contains(out, "scrollback (PgDn to return to live)") || !strings.Contains(out, "row 89") || strings.Contains(out, "row 99") {
		t.Errorf("page up:\n%s", out)
	}
	g.m.Press("pgdown", &x)
	out = stripSGR(g.m.Render(40, 13))
	if strings.Contains(out, "scrollback") || !strings.Contains(out, "row 99") {
		t.Errorf("page down to live:\n%s", out)
	}
	g.m.Press("pgdown", &x)
	if x.last() != "mirror: already live" {
		t.Errorf("pgdown when live: %q", x.flashes)
	}

	// A remote session: no scrollback, and no request for one.
	r := New(Options{Target: stemd.Target{Host: "greenhouse", Session: "demo-installer"}, Fetch: func(stemd.Target, int) { t.Error("fetched a remote scrollback") }})
	var y ctx
	r.Press("pgup", &y)
	if y.last() != "scrollback: no scrollback for a remote session" {
		t.Errorf("remote pgup: %q", y.flashes)
	}
}

func itoa(i int) string {
	if i < 10 {
		return string(rune('0' + i))
	}
	return itoa(i/10) + string(rune('0'+i%10))
}

func TestSearchHighlightsCells(t *testing.T) {
	var fetched []int
	m := New(Options{Target: local, Fetch: func(_ stemd.Target, n int) { fetched = append(fetched, n) }})
	m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: local, Text: "alpha beta\ngamma", Cols: 20}})
	m.Render(20, 8) // five screen rows
	m.SetFilter(table.ParseFilter("a"))
	if len(fetched) != 1 || fetched[0] != 5*SearchPages {
		t.Fatalf("search fetched %v, want one fetch of %d lines", fetched, 5*SearchPages)
	}
	m.Update(ScrollbackMsg{Target: local, Lines: fetched[0], Screen: stemd.Screen{Text: "old line\nalpha beta\ngamma", Cols: 20}})
	if len(m.matches) != 5 {
		t.Fatalf("%d matches, want 5: %+v", len(m.matches), m.matches)
	}
	var x ctx
	m.Press("n", &x)
	if x.last() != "match 2 of 5" {
		t.Errorf("n: %q", x.flashes)
	}
	m.Press("shift+N", &x)
	m.Press("shift+N", &x)
	if x.last() != "match 5 of 5" {
		t.Errorf("N wraps: %q", x.flashes)
	}
	out := strings.Split(m.Render(20, 8), "\n")
	var row string
	for _, l := range out {
		if strings.Contains(stripSGR(l), "gamma") {
			row = l
		}
	}
	g := vt.ParseSGR(row, 0)
	if c := g.At(5, 0); c.Text != "a" || c.Style != currentMatch {
		t.Errorf("the current match %+v", c)
	}
	if c := g.At(3, 0); c.Text != "m" || c.Style.Attrs&vt.Reverse != 0 {
		t.Errorf("a cell that does not match is highlighted: %+v", c)
	}
	if !strings.Contains(stripSGR(strings.Join(out, "\n")), "old line") {
		t.Error("the search does not show the fetched scrollback")
	}
	m.SetFilter(table.ParseFilter(""))
	if len(m.matches) != 0 || strings.Contains(stripSGR(m.Render(20, 8)), "old line") {
		t.Error("clearing the search does not return to live")
	}
	m.SetFilter(table.ParseFilter("("))
	m.Update(ScrollbackMsg{Target: local, Lines: m.sbAsked, Screen: stemd.Screen{Text: "f(x)", Cols: 20}})
	if len(m.matches) != 1 || m.matches[0].x0 != 1 {
		t.Errorf("a literal search: %+v", m.matches)
	}
}

func TestCopyIsOSC52OfTheVisibleText(t *testing.T) {
	var got []string
	m := New(Options{Target: local, Clipboard: func(s string) { got = append(got, s) }})
	m.Update(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameScreen, Target: local, Cols: 30,
		Text: "\x1b[31mred\x1b[0m text\n\x1b]0;title\x07after an OSC\nthird"}})
	m.Render(20, 6) // three screen rows of 18 cells
	var x ctx
	m.Press("y", &x)
	if len(got) != 1 || !strings.HasPrefix(got[0], "\x1b]52;c;") || !strings.HasSuffix(got[0], "\x07") {
		t.Fatalf("clipboard %q", got)
	}
	raw, err := base64.StdEncoding.DecodeString(strings.TrimSuffix(strings.TrimPrefix(got[0], "\x1b]52;c;"), "\x07"))
	if err != nil {
		t.Fatal(err)
	}
	if string(raw) != "red text\nafter an OSC\nthird" {
		t.Errorf("copied %q", raw)
	}
	if x.last() != "copied 3 lines" {
		t.Errorf("flash %q", x.flashes)
	}

	seq, cut := OSC52(strings.Repeat("é", 100<<10))
	payload := strings.TrimSuffix(strings.TrimPrefix(seq, "\x1b]52;c;"), "\x07")
	if !cut || len(payload) > MaxOSC52 {
		t.Errorf("cap: cut %v, %d bytes", cut, len(payload))
	}
	dec, _ := base64.StdEncoding.DecodeString(payload)
	if !utf8.Valid(dec) {
		t.Error("the cut split a rune")
	}
	seq, _ = OSC52("a\x1bb\x07c")
	dec, _ = base64.StdEncoding.DecodeString(strings.TrimSuffix(strings.TrimPrefix(seq, "\x1b]52;c;"), "\x07"))
	if string(dec) != "a?b?c" {
		t.Errorf("controls in the payload: %q", dec)
	}
}

func TestHeaderLine(t *testing.T) {
	now := time.Date(2026, 12, 23, 14, 0, 0, 0, time.UTC)
	m := New(Options{Target: local, Now: func() time.Time { return now }})
	m.Update(HeaderMsg{Target: local, Header: Header{Host: "fab\x1bric", Project: "p", Harness: "claude", Class: "dialog", Active: now.Add(-3 * time.Hour)}})
	l := m.headerLine(60)
	if got := stripSGR(l); got != "fab?ric · p · claude · ! needs you (dialog) · 3h" {
		t.Errorf("header %q", got)
	}
	m.Update(HeaderMsg{Target: local, Header: Header{Class: "\x1b[31mevil"}})
	if got := stripSGR(m.headerLine(60)); got != "local · ? unknown" {
		t.Errorf("header %q", got)
	}
}

// lateSource is a stream that gives one screen.
type lateSource struct{ Source }

func (lateSource) ScreenStream(_ context.Context, t stemd.Target) <-chan stemd.Frame {
	ch := make(chan stemd.Frame, 1)
	ch <- stemd.Frame{Kind: stemd.FrameScreen, Target: t, Cols: 10, Rows: 1, Text: "old"}
	return ch
}

// RO-91b F5: a frame of a stopped subscription that arrives late does not set Live.
func TestRunnerLateFrameIsDropped(t *testing.T) {
	now := time.Unix(1000, 0)
	var expire func()
	msgs := make(chan any, 4)
	target := stemd.Target{Session: "a"}
	r := NewRunner(context.Background(), lateSource{}, target, func(m any) { msgs <- m }, RunnerOptions{
		Now:       func() time.Time { return now },
		AfterFunc: func(_ time.Duration, f func()) func() bool { expire = f; return func() bool { return true } },
	})
	m := New(Options{Target: target})
	r.Show()
	late := <-msgs // held back, as a send still on its way
	r.Hide()
	now = now.Add(HideAfter)
	expire()
	m.Update(<-msgs)
	m.Update(late)
	if m.State() != Reconnecting {
		t.Fatalf("state %v after a late frame", m.State())
	}
	r.Show()
	m.Update(<-msgs)
	if m.State() != Live {
		t.Fatalf("state %v after the new subscription's frame", m.State())
	}
	r.Close()
}
