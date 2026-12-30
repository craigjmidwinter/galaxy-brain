// Package mirror is the read-only mirror of one session (EPIC-read-only RO-02, decisions 5 and 6).
//
// A Model holds the last screen of its target as a vt.Grid and draws it at the source's width,
// bottom-anchored and cropped with pan, inside a box whose title says one of the four states:
// `live`, `polled 1s`, `reconnecting 12s` or `gone`. It never holds a subscription: a Runner
// (runner.go) follows ScreenStream and hands the frames in as FrameMsg, so a hidden mirror can
// let go of its stream.
//
// The mirror is never typeable (decision 5). Its keys are its Keys() table; any other printable
// key pressed on a watch-side mirror is refused by Press, which asks the two-up to move focus to
// the work side and forwards nothing.
//
// Pane text reaches the terminal only through vt.ParseSGR; every other string from stemd passes
// sanitize. The one escape the mirror makes that is not drawing is OSC 52 (clipboard.go).
package mirror

import (
	"fmt"
	"strings"
	"sync/atomic"
	"time"
	"unicode/utf8"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/vt"
)

// Side is where a mirror sits in the two-up.
type Side int

const (
	// Watch is the watch side: "◉ watching <session>".
	Watch Side = iota
	// Work is the work side: "<session> (read-only build)".
	Work
)

// State is what the border title says about the screen (decision 6).
type State int

const (
	Connecting   State = iota // no frame yet
	Live                      // a streamed screen
	Polled                    // a polled screen (remote, or no stream route)
	Reconnecting              // not live since Since: the content is dimmed and the age counts
	Gone                      // the session ended: the last frame stays, dimmed, with the time
	Closed                    // the client refused this stemd; nothing more will come
)

// SearchPages is how many pages of scrollback a search fetches for a local session.
const SearchPages = 20

// maxMatches bounds the highlighted matches of one search.
const maxMatches = 10000

// Header is the mirror's header line, from fleet data (decision 6). Every field but State is
// untrusted.
type Header struct {
	Host, Project, Harness stemd.Name
	// State is the session's state cell in the fleet list, mark and word ("● waiting"), already
	// clean: the panel says what the list says. "" when the list has no row for it.
	State string
	// Class is the pane class: working, prompt-idle, dialog, dead, stalled, never-started or
	// unknown (API.md:186-188). It is drawn only where it adds to State.
	Class stemd.Name
	// Active is when the session last did something; zero is unknown.
	Active time.Time
}

// FrameMsg carries one stemd.Frame to the mirror of its target.
type FrameMsg struct {
	Frame stemd.Frame
	// A Runner tags its frames with the subscription's generation: once the Runner has moved on,
	// a frame still on its way is dropped. Untagged (cur nil) frames are always taken.
	gen uint64
	cur *atomic.Uint64
}

func (m FrameMsg) stale() bool { return m.cur != nil && m.cur.Load() != m.gen }

// ScrollbackMsg answers a Fetch: Screen(Target, Lines).
type ScrollbackMsg struct {
	Target stemd.Target
	Lines  int
	Screen stemd.Screen
	Err    error
}

// HeaderMsg sets the header line of the mirror of Target.
type HeaderMsg struct {
	Target stemd.Target
	Header Header
}

// Options configures a Model.
type Options struct {
	Target stemd.Target
	Side   Side
	// WorkSide names the work side in the status line of decision 5 ("fleet", a session).
	WorkSide string
	Now      func() time.Time
	Painter  table.Painter // nil: shell.DefaultSkin()
	// PollLocal and PollRemote are the client's polling intervals, for the `polled` title
	// (default 500 ms and 1 s, the client's own defaults).
	PollLocal, PollRemote time.Duration
	// Fetch asks for Screen(t, lines); the answer comes back as a ScrollbackMsg. Runner.Fetch is
	// one. Nil: no scrollback.
	Fetch func(t stemd.Target, lines int)
	// Clipboard receives the OSC 52 sequence `y` makes; the wiring writes it to the terminal.
	// Nil: `y` says there is no clipboard.
	Clipboard func(seq string)
}

// Model is one mirror. It is not safe for concurrent use: messages arrive through Update.
type Model struct {
	o       Options
	paint   table.Painter
	header  Header
	hasHead bool

	state  State
	since  time.Time // Reconnecting: when the screen stopped being live
	goneAt time.Time
	closed string // Closed: the client's reason, in its own words
	remote bool

	grid    vt.Grid
	text    stemd.Text
	cols    int
	cursor  stemd.Opt[stemd.Cursor]
	frames  bool // a screen has arrived
	version uint64
	parses  int

	panX   int
	offset int // rows above the bottom; > 0 is scrollback
	rows   int // the content rows of the last render
	lastW  int // the box width of the last render

	sb        *vt.Grid
	sbAsked   int
	sbLoading bool
	sbEnd     bool
	note      string // a lasting line in the header (a failed fetch)

	search  table.Filter
	matches []match
	cur     int
}

type match struct{ y, x0, x1 int }

// New makes a mirror of o.Target.
func New(o Options) *Model {
	if o.Now == nil {
		o.Now = time.Now
	}
	if o.PollLocal <= 0 {
		o.PollLocal = 500 * time.Millisecond
	}
	if o.PollRemote <= 0 {
		o.PollRemote = time.Second
	}
	if o.WorkSide == "" {
		o.WorkSide = "the work side"
	}
	m := &Model{o: o, paint: o.Painter, rows: 22, lastW: 80, remote: o.Target.Host != ""}
	if m.paint == nil {
		m.paint = shell.DefaultSkin()
	}
	return m
}

// Target is the session mirrored.
func (m *Model) Target() stemd.Target { return m.o.Target }

// Side is where the mirror sits.
func (m *Model) Side() Side { return m.o.Side }

// SetSide moves the mirror to the other side of the two-up (RO-04's swap).
func (m *Model) SetSide(s Side) { m.o.Side = s }

// SetWorkSide names the work side for decision 5's status line.
func (m *Model) SetWorkSide(name string) { m.o.WorkSide = name }

// State is the mirror's state.
func (m *Model) State() State { return m.state }

// Version changes whenever what the mirror draws from its frames changes; a frame identical to
// the last one leaves it alone, so the caller redraws only on a change.
func (m *Model) Version() uint64 { return m.version }

// Remote reports a session on a runner: no scrollback.
func (m *Model) Remote() bool { return m.remote }

// SetHeader sets the header line.
func (m *Model) SetHeader(h Header) { m.header, m.hasHead = h, true }

// Init does nothing: the Runner starts the subscription.
func (m *Model) Init() {}

// Update takes FrameMsg, ScrollbackMsg and HeaderMsg for this target and ignores the rest.
func (m *Model) Update(msg any) {
	switch msg := msg.(type) {
	case FrameMsg:
		if msg.Frame.Target == m.o.Target && !msg.stale() {
			m.frame(msg.Frame)
		}
	case ScrollbackMsg:
		if msg.Target == m.o.Target {
			m.scrollback(msg)
		}
	case HeaderMsg:
		if msg.Target == m.o.Target {
			m.SetHeader(msg.Header)
		}
	}
}

func (m *Model) frame(f stemd.Frame) {
	was := m.state
	switch f.Kind {
	case stemd.FrameScreen:
		m.state = Live
		if f.Polled {
			m.state = Polled
		}
		m.remote = f.Remote || m.o.Target.Host != ""
		if !m.frames || f.Text != m.text || f.Cols != m.cols || f.Cursor != m.cursor {
			m.grid = vt.ParseSGR(f.Text, f.Cols)
			m.text, m.cols, m.cursor, m.frames = f.Text, f.Cols, f.Cursor, true
			m.parses++
			m.version++
			if m.sb == nil {
				m.research()
			}
		}
	case stemd.FrameReconnecting:
		if m.state != Reconnecting {
			m.since = m.o.Now() // the mirror's clock, so the age it shows is its own
		}
		m.state = Reconnecting
	case stemd.FrameGone:
		if m.state != Gone {
			m.goneAt = m.o.Now()
		}
		m.state = Gone
	case stemd.FrameClosed:
		m.state = Closed
		m.closed = "refused"
		if f.Err != nil {
			m.closed = f.Err.Error()
		}
	}
	if m.state != was {
		m.version++
	}
}

func (m *Model) scrollback(msg ScrollbackMsg) {
	if msg.Lines != m.sbAsked {
		return // an answer to an older question
	}
	m.sbLoading = false
	if msg.Err != nil {
		m.note = "scrollback failed: " + msg.Err.Error()
		return
	}
	m.note = ""
	g := vt.ParseSGR(msg.Screen.Text, msg.Screen.Cols)
	m.sb = &g
	m.sbEnd = g.Rows() < msg.Lines
	m.clampOffset()
	m.research()
	m.version++
}

// fetch asks for lines of scrollback once.
func (m *Model) fetch(lines int) bool {
	if m.o.Fetch == nil || m.remote {
		return false
	}
	if m.sbLoading && m.sbAsked >= lines {
		return true
	}
	if m.sb != nil && (m.sbAsked >= lines || m.sbEnd) {
		return true
	}
	m.sbAsked, m.sbLoading = lines, true
	m.o.Fetch(m.o.Target, lines)
	return true
}

// content is the grid drawn: the fetched scrollback while scrolled or searching, else the screen.
func (m *Model) content() vt.Grid {
	if m.sb != nil && (m.offset > 0 || m.search.Active()) {
		return *m.sb
	}
	return m.grid
}

// last is one past the last row worth showing: the last visible row, or the cursor's.
func (m *Model) last(g vt.Grid, live bool) int {
	n := g.Rows()
	for n > 0 && rowEnd(g, n-1) == 0 {
		n--
	}
	if c, ok := m.cursor.Get(); live && ok && c.Visible && c.Y >= 0 && c.Y < vt.MaxRows {
		n = max(n, c.Y+1)
	}
	return n
}

// liveView reports that the screen, not the fetched scrollback, is drawn.
func (m *Model) liveView() bool { return m.sb == nil || (m.offset == 0 && !m.search.Active()) }

func (m *Model) maxOffset() int {
	return max(m.last(m.content(), m.liveView())-m.rows, 0)
}

func (m *Model) clampOffset() {
	if m.offset > m.maxOffset() && !m.sbLoading {
		m.offset = m.maxOffset()
	}
	m.offset = max(m.offset, 0)
}

// Keys are the mirror's keys: pan, scrollback, search, copy (RO-02). The two-up adds its own.
func (m *Model) Keys() []shell.Key {
	keys := []shell.Key{
		{Chord: "h", Label: "pan left", Do: func(c shell.Ctx) { m.pan(c, -8) }},
		{Chord: "l", Label: "pan right", Do: func(c shell.Ctx) { m.pan(c, 8) }},
		{Chord: "pgup", Label: "scrollback", Do: m.pageUp},
		{Chord: "pgdown", Label: "toward live", Do: m.pageDown},
		{Chord: "n", Label: "next match", Do: func(c shell.Ctx) { m.step(c, 1) }},
		{Chord: "shift+N", Label: "previous match", Do: func(c shell.Ctx) { m.step(c, -1) }},
		{Chord: "y", Label: "copy", Do: m.copy},
	}
	if m.remote {
		keys[2].Do, keys[2].Needs = nil, "no scrollback for a remote session"
	}
	return keys
}

func (m *Model) pan(c shell.Ctx, d int) {
	most := m.content().MaxPan(m.width())
	next := min(max(m.panX+d, 0), most)
	if next == m.panX {
		if d < 0 {
			c.Flash("mirror: at the left edge")
		} else {
			c.Flash("mirror: nothing more to the right")
		}
		return
	}
	m.panX = next
}

func (m *Model) pageUp(c shell.Ctx) {
	if m.remote {
		c.Flash("no scrollback for a remote session")
		return
	}
	if m.o.Fetch == nil {
		c.Flash("mirror: no scrollback here")
		return
	}
	if m.sb != nil && m.sbEnd && m.offset >= m.maxOffset() {
		c.Flash("mirror: top of the scrollback")
		return
	}
	m.offset += m.rows
	m.fetch(m.offset + m.rows)
	m.clampOffset()
}

func (m *Model) pageDown(c shell.Ctx) {
	if m.offset == 0 {
		c.Flash("mirror: already live")
		return
	}
	m.offset = max(m.offset-m.rows, 0)
	if m.offset == 0 && !m.search.Active() {
		m.sb, m.sbAsked, m.sbLoading, m.sbEnd = nil, 0, false, false
	}
}

// SetFilter is the `/` search over the fetched scrollback (shell.Filterable). A search on a local
// session fetches SearchPages pages first.
func (m *Model) SetFilter(f table.Filter) {
	m.search, m.cur = f, 0
	if !f.Active() {
		m.matches = nil
		if m.offset == 0 {
			m.sb, m.sbAsked, m.sbLoading, m.sbEnd = nil, 0, false, false
		}
		return
	}
	m.fetch(m.rows * SearchPages)
	m.research()
}

// Search is the `/` search in force.
func (m *Model) Search() table.Filter { return m.search }

// research finds the search's matches, cell by cell, in the grid a search reads.
func (m *Model) research() {
	m.matches = nil
	if !m.search.Active() || m.search.Inverse() {
		return
	}
	find := finder(m.search)
	g := m.content()
	for y := 0; y < g.Rows() && len(m.matches) < maxMatches; y++ {
		text, cols := rowText(g, y)
		for _, r := range find(text) {
			if r[1] <= r[0] {
				continue
			}
			end := cols[r[1]-1]
			x1 := end + max(g.At(end, y).Width, 1)
			m.matches = append(m.matches, match{y: y, x0: cols[r[0]], x1: x1})
			if len(m.matches) == maxMatches {
				break
			}
		}
	}
	if m.cur >= len(m.matches) {
		m.cur = 0
	}
}

func (m *Model) step(c shell.Ctx, d int) {
	if !m.search.Active() {
		c.Flash("mirror: no search (press / first)")
		return
	}
	if len(m.matches) == 0 {
		c.Flash("mirror: no matches")
		return
	}
	n := len(m.matches)
	m.cur = ((m.cur+d)%n + n) % n
	mt := m.matches[m.cur]
	g := m.content()
	last := m.last(g, m.liveView())
	bottom := last - m.offset
	if mt.y < bottom-m.rows || mt.y >= bottom {
		m.offset = min(max(last-(mt.y+1+m.rows/2), 0), max(last-m.rows, 0))
	}
	w := m.width()
	if mt.x0 < m.panX || mt.x1 > m.panX+w {
		m.panX = min(max(mt.x0-w/4, 0), g.MaxPan(w))
	}
	c.Flash(fmt.Sprintf("match %d of %d", m.cur+1, n))
}

func (m *Model) copy(c shell.Ctx) {
	text := strings.Join(m.visibleText(), "\n")
	if m.o.Clipboard == nil {
		c.Flash("mirror: no clipboard here")
		return
	}
	seq, cut := OSC52(text)
	m.o.Clipboard(seq)
	msg := fmt.Sprintf("copied %d lines", strings.Count(text, "\n")+1)
	if cut {
		msg += " (cut at 100 KiB)"
	}
	c.Flash(msg)
}

// KeyResult is what Press did with a key.
type KeyResult struct {
	// Handled: the key is one of the mirror's and it ran.
	Handled bool
	// MoveFocus: decision 5. A printable key on a watch-side mirror moves focus to the work side;
	// the key itself goes nowhere.
	MoveFocus bool
	// Status is the line for the status bar, if any.
	Status string
}

// Press handles a key the two-up routes to this mirror: one of Keys() runs; any other printable
// key is refused and never forwarded, and on the watch side it asks for focus to move.
func (m *Model) Press(c shell.Chord, ctx shell.Ctx) KeyResult {
	for _, k := range m.Keys() {
		if k.Chord != c {
			continue
		}
		if k.Needs != "" {
			ctx.Flash(k.Label + ": " + k.Needs)
			return KeyResult{Handled: true}
		}
		k.Do(ctx)
		return KeyResult{Handled: true}
	}
	if !Printable(c) {
		return KeyResult{}
	}
	if m.o.Side == Watch {
		return KeyResult{MoveFocus: true, Status: "the mirror is read-only: focus moved to " + table.Clean(m.o.WorkSide)}
	}
	return KeyResult{Status: "the mirror is read-only"}
}

// Printable reports a chord that would type text: one rune, shift+X, or space.
func Printable(c shell.Chord) bool {
	switch {
	case c == "space":
		return true
	case utf8.RuneCountInString(c) == 1:
		r, _ := utf8.DecodeRuneInString(c)
		return r >= ' ' && r != 0x7f
	case strings.HasPrefix(c, "shift+") && utf8.RuneCountInString(c) == len("shift+")+1:
		return true
	}
	return false
}

// Title is the view's title.
func (m *Model) Title() string { return "mirror " + sanitize.Name(m.o.Target.Session) }

// Crumb is the breadcrumb.
func (m *Model) Crumb() string { return sanitize.Name(m.o.Target.Session) }

// width is the content width of the box the mirror last drew at.
func (m *Model) width() int { return max(m.lastW-2, 1) }
