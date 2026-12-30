package main

// The minimal data loop the views need, and the Bubble Tea program around the shell. It reads
// through uiSource, which *stemd.Client is: --demo gives it a client of the in-process fake, the
// preview (preview.go) a client of the live pin's 7431, and the gated build (EC-13) the configured
// one. Nothing here knows which.

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/url"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/asks"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/detail"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/events"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/queue"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/runners"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/twoup"
)

// uiSource is every read the views make; *stemd.Client is one.
type uiSource interface {
	fleet.Source
	asks.Source
	queue.Source
	mirror.Source
	events.Source
}

var _ uiSource = (*stemd.Client)(nil)

// Refresh is how often the loop reads the fleet, the asks, the runners and the queue.
const Refresh = 2 * time.Second

// OldAfter is how long a part may go unread before the screen says so. On a slow link it is three
// rounds, up to OldAtMost.
const (
	OldAfter  = 10 * time.Second
	OldAtMost = time.Minute
)

// clock is the wall clock; tests set it.
var clock = time.Now

// primeFor bounds the first read, made before the first frame so that the frame has data.
const primeFor = time.Second

// loaded is one round of reads. It is applied on the UI's goroutine, because the views' Seed
// functions are touched by that goroutine only.
type loaded struct {
	at         time.Time     // when the round ended
	took       time.Duration // how long it ran
	fleet      fleet.Data
	fleetOK    bool
	err        error
	asks       asks.Data
	runners    runners.Data
	runnersErr error
	queue      queue.Data
	queueErr   error
}

// read does one round. A part that failed is left out; its error is kept for the header.
func read(ctx context.Context, src uiSource) loaded {
	var l loaded
	began := clock()
	var err error
	l.fleet, err = fleet.Load(ctx, src)
	l.fleetOK = l.fleet.Fleet != nil || l.fleet.Index != nil || l.fleet.Federation != nil
	l.err = err
	l.asks = asks.Fetch(ctx, src)
	if l.err == nil && l.asks.RequestsErr != nil {
		l.err = l.asks.RequestsErr
	}
	l.runners, l.runnersErr = runners.Load(ctx, src)
	l.queue, l.queueErr = queue.Load(ctx, src)
	ended := clock()
	l.took = ended.Sub(began)
	l.at = ended.Round(0) // wall time, so that a laptop's sleep counts
	return l
}

// loop reads every Refresh until ctx ends and sends each round.
func loop(ctx context.Context, src uiSource, send func(any)) {
	t := time.NewTicker(Refresh)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			send(read(ctx, src))
		}
	}
}

// notServed is the preview transport's own answer for a route the live pin does not serve: the
// view says so itself, so it is not a fault of the stemd.
func notServed(err error) bool {
	var se *stemd.StatusError
	return errors.As(err, &se) && se.Status == 404 && se.Code == "not-on-live-pin"
}

// retries ends the words for an outage: the loop reads again by itself.
const retries = ", trying again by itself"

// outage is a read that got no answer, in words: no address and no system text. "" for any other error,
// the transport's own refusals above all, which net/http wraps as it does a failed connection.
func outage(err error) string {
	var oe *net.OpError
	var ue *url.Error
	switch {
	case errors.Is(err, context.DeadlineExceeded):
		return "no answer from stemd"
	case errors.As(err, &oe):
		return "cannot reach stemd"
	case errors.As(err, &ue) && (errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF)): // it hung up
		return "cannot reach stemd"
	}
	return ""
}

// firstHelp opens `?` the first time the eye runs on this machine, with how to switch panels at
// its top. If the state file cannot be written it opens again next time.
func firstHelp(s *shell.Shell, store twoup.Store) {
	if store == nil {
		return
	}
	if st, _ := store.Load(); st.HelpSeen {
		return
	}
	s.Help()
	_ = store.Update(func(st *state.State) { st.HelpSeen = true })
}

// optional is a route the tunnel's door does not serve and the eye can do without: its own view
// says so. Without the fleet or the federation there is nothing to show, so those stay problems.
func optional(err error) bool {
	var se *stemd.StatusError
	return stemd.NotServed(err) && errors.As(err, &se) && se.Route != "fleet" && se.Route != "federation"
}

// problems are the round's read errors, one per part, without repeats (the fleet, the runners and
// the queue all read the federation).
func problems(l loaded) []string {
	var out []string
	seen := map[string]bool{}
	told := false
	add := func(part string, err error) {
		if err == nil || notServed(err) || optional(err) {
			return
		}
		msg := outage(err)
		down := msg != ""
		switch {
		case !down:
			msg = sanitize.Line(err.Error())
		case l.fleetOK && errors.Is(err, context.DeadlineExceeded): // the list was read: not all of it is silent
			msg = "part of stemd is slow"
		}
		if seen[msg] {
			return
		}
		seen[msg] = true
		if down { // these words name stemd themselves
			part = ""
			if !told {
				msg, told = msg+retries, true
			}
		}
		out = append(out, part+msg)
	}
	add("stemd: ", l.err)
	add("runners: ", l.runnersErr)
	add("queue: ", l.queueErr)
	return out
}

// unread says in a few words why a part was not read, for its empty list; the status line has the
// whole error.
func unread(ok bool, err error) string {
	var ae *stemd.AuthError
	var se *stemd.StatusError
	var ue *url.Error
	switch {
	case ok || err == nil:
		return ""
	case notServed(err):
		return table.NotServed
	case errors.Is(err, context.DeadlineExceeded):
		return "no answer"
	case errors.As(err, &ae):
		return "refused, run eye-go pair --rotate"
	case errors.As(err, &se):
		return sanitize.Line(strings.TrimPrefix(se.Error(), "stemd: "+se.Route+": "))
	case errors.As(err, &ue):
		return "cannot reach stemd"
	}
	return strings.TrimPrefix(sanitize.Line(err.Error()), "stemd: ")
}

// statusBanner, when not empty, follows the counts on the status line: the preview's banner
// (preview.go). Empty in every gated build.
var statusBanner string

// shortBanner is all of the banner that stays while a warning shows. Only the preview build is
// called one.
func shortBanner() string {
	if statusBanner == tunnelNotes {
		return "read-only"
	}
	return "preview"
}

// status is the last round's status line. bad says conn holds read errors.
type status struct {
	conn, counts string
	bad          bool
	read         [len(partNames)]time.Time // when each part was last read, zero for never
	asks         int                       // the last good count
	took         time.Duration             // how long the last round ran
	waited       time.Duration             // since the last round, a laptop's sleep not counted
}

// partNames are the parts of a round, as fresh and status.read hold them.
var partNames = [...]string{"fleet", "asks", "runners", "queue"}

// fresh says which parts this round read. The fleet is what its rows are made of: its asks may fail.
func (l loaded) fresh() [len(partNames)]bool {
	return [...]bool{
		l.fleet.Fleet != nil && (l.fleet.Index != nil || l.fleet.NoIndex) && l.fleet.Federation != nil,
		l.asks.RequestsErr == nil && (l.asks.Asks == nil || bool(l.asks.Asks.Available)),
		l.runners.Federation != nil,
		l.queue.Queue != nil,
	}
}

// timedOut says whether a read of this round gave up waiting.
func (l loaded) timedOut() bool {
	return errors.Is(errors.Join(l.err, l.asks.RequestsErr, l.runnersErr, l.queueErr), context.DeadlineExceeded)
}

// limit is how long this stemd's parts may go unread.
func (st status) limit() time.Duration {
	return min(max(OldAfter, 3*st.took), OldAtMost)
}

// old says how long ago the oldest part was read, "" while all are fresh. A part never read is left
// out: its view says that it is waiting.
func (st status) old(now time.Time) string {
	var names []string
	var first time.Time
	known := 0
	for i, t := range st.read {
		if t.IsZero() {
			continue
		}
		known++
		if now.Sub(t) <= st.limit() {
			continue
		}
		names = append(names, partNames[i])
		if first.IsZero() || t.Before(first) {
			first = t
		}
	}
	if len(names) == 0 {
		return ""
	}
	text := "last read " + ago(now.Sub(first)) + " ago"
	if len(names) < known {
		text += ": " + strings.Join(names, ", ")
	}
	return text
}

func ago(d time.Duration) string {
	switch {
	case d < time.Minute:
		return fmt.Sprintf("%ds", int(d.Seconds()))
	case d < time.Hour:
		return fmt.Sprintf("%dm", int(d.Minutes()))
	}
	return fmt.Sprintf("%dh", int(d.Hours()))
}

// second redraws the age while no data arrives. It reads nothing.
type second struct{}

func everySecond() tea.Cmd {
	return tea.Tick(time.Second, func(time.Time) tea.Msg { return second{} })
}

// show hands the status line to the shell. In the preview a warning (the shell's message, such as
// a malformed skin or the state file's problems, or a read error) wins over the banner, which
// shrinks to shortBanner, first on the line so that nothing cuts it off (RO-20).
func (st status) show(s *shell.Shell) {
	old := st.old(clock().Round(0))
	conn, bad := st.conn, st.bad
	if old != "" && !bad && st.waited > st.limit() { // no error either: the round hangs
		conn, bad = strings.TrimSuffix(conn, " ✓")+" not answering", true
	}
	msg := shell.StatusMsg{Conn: conn, Counts: st.counts}
	switch {
	case statusBanner == "":
	case s.Message() != "" || bad:
		msg = shell.StatusMsg{Conn: shortBanner(), Pinned: true}
		if bad {
			msg.Counts = conn
		}
	case st.counts != "":
		msg.Counts += " · " + statusBanner
	default:
		msg.Counts = statusBanner
	}
	msg.Old = old
	s.Handle(msg)
}

// apply seeds the `:` views' caches and hands the round to the shell. prev is the
// round before's: what this one could not read keeps its time and the ask count.
func apply(s *shell.Shell, l loaded, base shell.ContextMsg, prev status) status {
	ctx := base
	bad := problems(l)
	got := l.fresh()
	s.Handle(shell.ReadMsg{Fleet: unread(got[0], l.err), Runners: unread(got[2], l.runnersErr), Queue: unread(got[3], l.queueErr)})
	ctx.Healthy = base.Healthy && len(bad) == 0
	if l.fleetOK {
		fleet.Seed(l.fleet)
		detail.Seed(l.fleet)
		s.Handle(l.fleet)
	}
	asks.Seed(l.asks)
	s.Handle(l.asks)
	if got[1] {
		prev.asks = l.asks.Count()
	}
	ctx.Asks = prev.asks // a failed read is not "0 asks"
	ctx.AsksUnread = !got[1] && prev.read[1].IsZero()
	if l.runners.Federation != nil {
		runners.Seed(l.runners)
		s.Handle(l.runners)
	}
	if l.queue.Queue != nil || l.queue.Self != "" {
		queue.Seed(l.queue)
		detail.Seed(l.queue)
		s.Handle(l.queue)
	}
	s.Handle(ctx)
	conn := "stemd " + sanitize.Line(base.Stemd) + " ✓"
	if len(bad) > 0 {
		conn = strings.Join(bad, " · ")
	}
	counts := ""
	if got[0] { // part of the fleet is not a count of it
		doc := fleet.Document(l.fleet, false) // the list shows its untracked sessions too
		n := len(doc.Rows) + len(doc.Untracked)
		counts = fmt.Sprintf("%d sessions · %d asks", n, ctx.Asks)
		if ctx.AsksUnread {
			counts = fmt.Sprintf("%d sessions · asks not read yet", n)
		}
	}
	for i, ok := range got {
		if ok {
			prev.read[i] = l.at
		}
	}
	took := l.took
	if got == ([len(partNames)]bool{}) || l.timedOut() { // waiting for an answer that never came is not a slow link
		took = prev.took
	}
	st := status{conn: conn, counts: counts, bad: len(bad) > 0, read: prev.read, asks: prev.asks, took: took}
	st.show(s)
	return st
}

// uiOptions say how to run the UI.
type uiOptions struct {
	context    shell.ContextMsg // the header's host and stemd names, and the stemd's first health
	store      twoup.Store      // nil: the two-up persists nothing
	history    shell.History    // nil: the history lives in memory
	favourites []string         // state.json's favourite hosts
	title      string           // the window title, "" for none
	flash      string           // shown once when the UI starts (the state file's problems)
	bus        events.Source    // what events.Follow reads; nil: the source itself
	firstOut   bool             // draw the first frame and exit (tools/eye_gate.sh's startup check)
	pollFocus  bool             // follow /api/focus by polling (the tunnel: no bus focus lines)
}

// runUI runs the shell with the two-up at its root until :q or ctrl-c.
func runUI(src uiSource, o uiOptions, stdout, stderr io.Writer) int {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	// A message sent before the program runs waits for it, so a mirror's first frame is never
	// dropped (a polled mirror sends a frame only when the screen changes).
	var p *tea.Program
	ready := make(chan struct{})
	send := func(m any) {
		select {
		case <-ready:
			p.Send(m)
		case <-ctx.Done():
		}
	}
	m, err := newUI(ctx, src, o, send)
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitFailed
	}
	defer m.close()

	opts := []tea.ProgramOption{tea.WithOutput(stdout)}
	if o.firstOut {
		opts = append(opts, tea.WithInput(nil))
	} else {
		opts = append(opts, tea.WithAltScreen(), tea.WithMouseCellMotion())
	}
	p = tea.NewProgram(m, opts...)
	close(ready)
	if !o.firstOut {
		firstHelp(m.s, o.store)
		m.start(o.bus)
		if r, ok := src.(focusReader); ok && o.pollFocus {
			go pollFocus(m.ctx, r, m.send, focusEvery)
		}
	}
	if _, err := p.Run(); err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitFailed
	}
	return exitOK
}

// newUI makes the two-up, wires the views' verbs and defaults, makes the shell and primes it with
// one round of reads. send hands a message to the UI's goroutine from any goroutine.
func newUI(ctx context.Context, src uiSource, o uiOptions, send func(any)) (*uiModel, error) {
	skin, skinWarning := loadSkin()
	o.context.Host = markHost(o.context.Host)
	m := &uiModel{ctx: ctx, src: src, send: send, base: o.context, title: o.title, firstOut: o.firstOut,
		termH: 24}
	home = twoup.New(twoup.Options{
		Painter:    skin,
		Store:      o.store,
		Favourites: o.favourites,
		Detail:     detail.Show,
		Subscribe: func(t stemd.Target) twoup.Sub {
			return mirror.NewRunner(ctx, src, t, send, mirror.RunnerOptions{})
		},
		// RO-07: the session the eye runs inside, the shell's open prompt, a held switch's clock.
		Ancestor: ancestors(),
		Typing:   func() bool { return m.s != nil && m.s.Mode() != shell.ModeNormal },
		Wake: func(d time.Duration) {
			time.AfterFunc(d, func() { send(twoup.Tick{}) })
		},
	})
	fleet.DefaultActions = home
	queue.DefaultActions = home
	events.DefaultActions = home
	detail.Defaults = detail.Options{Actions: home, Fetch: m.detailFetch}

	s, err := shell.New(shell.Options{Skin: &skin, History: o.history, Favourites: o.favourites})
	if err != nil {
		home.Close()
		return nil, err
	}
	m.s, m.inner = s, shell.NewModel(s)
	// One line for both: a second Flash would replace the first.
	if flash := strings.Trim(skinWarning+"; "+o.flash, "; "); flash != "" {
		s.Flash(flash)
	}
	prime, stop := context.WithTimeout(ctx, primeFor)
	m.status = apply(s, read(prime, src), o.context, m.status)
	if f, ok := startFocus(prime, src); ok {
		s.Handle(f)
	}
	firstScreens(prime, src, s)
	stop()
	return m, nil
}

// firstScreens gives each side's mirror its first screen before the first frame, so that the boxes
// show panes and not "waiting for the first screen" (RO-90). It reads the first frame the mirror's
// own subscription would (a stream's first event, or the first poll), within the priming bound,
// and closes that read; the side's runner subscribes as before.
func firstScreens(ctx context.Context, src mirror.Source, s *shell.Shell) {
	if home == nil {
		return
	}
	seen := map[stemd.Target]bool{}
	for _, p := range []twoup.Place{twoup.Work, twoup.Watch} {
		occ := home.Occupant(p)
		if occ == nil {
			continue
		}
		t, ok := occ.Target()
		if !ok || seen[t] {
			continue
		}
		seen[t] = true
		if f, ok := firstScreen(ctx, src, t); ok {
			s.Handle(mirror.FrameMsg{Frame: f})
		}
	}
}

// firstScreen is the first screen or gone frame of t's subscription, or false if none came in time.
func firstScreen(ctx context.Context, src mirror.Source, t stemd.Target) (stemd.Frame, bool) {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	ch := src.ScreenStream(ctx, t)
	for {
		select {
		case <-ctx.Done():
			return stemd.Frame{}, false
		case f, open := <-ch:
			switch {
			case !open:
				return stemd.Frame{}, false
			case f.Kind == stemd.FrameScreen || f.Kind == stemd.FrameGone:
				return f, true
			case f.Kind == stemd.FrameReconnecting:
				// Not a screen: the subscription shows the outage itself.
				return stemd.Frame{}, false
			}
		}
	}
}

// focusReader is the start-up read of RO-07; *stemd.Client is one.
type focusReader interface {
	Focus(ctx context.Context) (stemd.Focus, error)
}

// startFocus is the two-up's start-up focus fact: `GET /api/focus`, or, where the transport says
// the route is not on the live pin (the preview), that focus is not followed. Any other error
// gives nothing: the bus's focus lines are still followed.
func startFocus(ctx context.Context, src uiSource) (twoup.FocusMsg, bool) {
	r, ok := src.(focusReader)
	if !ok {
		return twoup.FocusMsg{}, false
	}
	f, err := r.Focus(ctx)
	switch {
	case err == nil:
		return twoup.FocusMsg{Focus: f, Start: true}, true
	case notServed(err):
		return twoup.FocusMsg{Off: "not on the live pin"}, true
	case stemd.NotServed(err):
		return twoup.FocusMsg{Off: "not served by this door"}, true
	}
	return twoup.FocusMsg{}, false
}

// uiModel wraps the shell's model with what is the wiring's: the data rounds, the bus, the
// detail view's mirror, the mouse (the two-up's, in its body's coordinates), the window title and
// the startup check.
type uiModel struct {
	inner    shell.Model
	s        *shell.Shell
	ctx      context.Context
	src      uiSource
	send     func(any)
	base     shell.ContextMsg
	title    string
	firstOut bool
	termH    int
	detail   *mirror.Runner // the mirror of the detail view on top, if one is
	status   status         // the last round's, shown again as the shell's message comes and goes
}

// start runs the read loop and follows the bus (bus nil: the source's own).
func (m *uiModel) start(bus events.Source) {
	if bus == nil {
		bus = m.src
	}
	go loop(m.ctx, m.src, m.send)
	go events.Follow(m.ctx, bus, func(d events.Data) { m.send(d) })
}

// close ends the detail view's mirror and the two-up's.
func (m *uiModel) close() {
	if m.detail != nil {
		m.detail.Close()
		m.detail = nil
	}
	if home != nil {
		home.Close()
	}
}

// syncDetail runs a mirror runner for the detail view while one is on top (detail.View holds no
// subscription), and ends it when the view leaves the top.
func (m *uiModel) syncDetail() {
	d, on := m.s.Top().(*detail.View)
	if m.detail != nil && (!on || m.detail.Target() != d.Target()) {
		m.detail.Close()
		m.detail = nil
	}
	if on && m.detail == nil && m.src != nil {
		m.detail = mirror.NewRunner(m.ctx, m.src, d.Target(), m.send, mirror.RunnerOptions{})
		m.detail.Show()
	}
}

// detailFetch is the detail view's scrollback (detail.Options.Fetch).
func (m *uiModel) detailFetch(t stemd.Target, lines int) {
	if m.detail != nil && m.detail.Target() == t {
		m.detail.Fetch(t, lines)
	}
}

func (m *uiModel) Init() tea.Cmd {
	cmds := []tea.Cmd{m.inner.Init()}
	if m.title != "" {
		cmds = append(cmds, tea.SetWindowTitle(m.title))
	}
	if m.firstOut {
		cmds = append(cmds, tea.Quit)
	} else {
		cmds = append(cmds, everySecond())
	}
	return tea.Batch(cmds...)
}

func (m *uiModel) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	next, cmd := m.update(msg)
	// Any message may set or clear the shell's message, which the preview's banner makes way for.
	m.status.show(m.s)
	return next, cmd
}

func (m *uiModel) update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case loaded:
		m.status = apply(m.s, msg, m.base, m.status)
		return m, nil
	case second:
		m.status.waited += time.Second
		return m, everySecond()
	case events.Data:
		events.Seed(msg)
		detail.Seed(msg)
	case tea.WindowSizeMsg:
		m.termH = msg.Height
	case tea.KeyMsg:
		// RO-07: every key tells the two-up he is busy; `esc` on a held focus switch dismisses
		// it and goes no further.
		if home != nil {
			onTop := m.s.Top() == home && m.s.Mode() == shell.ModeNormal && !msg.Paste
			if home.Intercept(shell.Chords(msg), onTop) {
				m.s.ClearMessage()
				return m, nil
			}
		}
	case tea.MouseMsg:
		if m.s.Top() != home || home == nil {
			return m, nil
		}
		ev := twoup.Mouse{X: msg.X, Y: msg.Y - twoup.BodyTop(m.termH)}
		switch {
		case msg.Action == tea.MouseActionPress && msg.Button == tea.MouseButtonLeft:
			ev.Kind = twoup.MousePress
		case msg.Action == tea.MouseActionMotion:
			ev.Kind = twoup.MouseMotion
		case msg.Action == tea.MouseActionRelease:
			ev.Kind = twoup.MouseRelease
		default:
			return m, nil
		}
		m.s.Handle(ev)
		return m, nil
	}
	next, cmd := m.inner.Update(msg)
	m.inner = next.(shell.Model)
	m.syncDetail()
	return m, cmd
}

func (m *uiModel) View() string { return m.inner.View() }
