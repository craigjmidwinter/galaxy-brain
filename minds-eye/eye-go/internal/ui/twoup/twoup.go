// Package twoup is the home view (EPIC-read-only RO-04, decisions 1, 2, 4 and 5): two bordered
// boxes, the work side and the watch side, each holding one occupant (a Side). It is the bottom
// of the shell's view stack.
//
// The work side holds the fleet list or a mirror of the focused session ("(read-only
// build)"); the watch side holds a mirror ("◉ watching") or nothing. The geometry is
// layout.Split's; the keys are decision 4's, listed in Keys() like any view's, plus the occupant's
// own. Nothing here is typeable: a printable key on a watch-side mirror moves focus to the work
// side and goes nowhere (decision 5).
//
// Orientation, ratios, the watch list and both targets persist through a Store (state.Store is
// one), debounced by SaveAfter. Data arrives as messages: fleet.Data from the wiring's loader,
// mirror.FrameMsg from the mirrors' runners.
package twoup

import (
	"errors"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/layout"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/asks"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/events"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// Name is the view's command and crumb. OldName and Alias are decision 7's names for it, which still
// work: habits and saved histories hold them.
const (
	Name    = "home"
	OldName = "twoup"
	Alias   = "2"
)

// SaveAfter is the debounce of the state writes.
const SaveAfter = 500 * time.Millisecond

// Place is one of the two sides.
type Place int

// The two places. Work is the left (top) side, Watch the right (bottom); they are layout.Left and
// layout.Right.
const (
	Work Place = iota
	Watch
)

func (p Place) other() Place { return 1 - p }

func (p Place) String() string {
	if p == Watch {
		return "watch"
	}
	return "work"
}

// Side is an occupant of one side (decision 2's table). The fleet list, a mirror and the empty
// watch side are this package's; the picker (RO-05), the send box (WR-02), the embedded terminal
// (ET-03) and the command slot (ET-06) implement it later.
type Side interface {
	// Title is the box's border title, sanitised.
	Title() string
	// Body draws inside the border: w by h, at most.
	Body(w, h int) []string
	// Keys are the occupant's keys while its side has the keyboard.
	Keys() []shell.Key
	// CanSit reports whether the occupant may sit on p.
	CanSit(p Place) bool
	// Target is the session shown, if any.
	Target() (stemd.Target, bool)
}

// Sub is a mirror's subscription; *mirror.Runner is one. The two-up shows it while its side is
// drawn, hides it while zoomed or tabbed away, and closes it when the mirror leaves.
type Sub interface {
	Show()
	Hide()
	Close()
	Fetch(t stemd.Target, lines int)
}

// Store is where the two-up keeps its state; *state.Store is one.
type Store interface {
	Load() (state.State, []string)
	Update(change func(*state.State)) error
}

// Options make a View. The zero value is a two-up that persists nothing and subscribes to
// nothing (tests feed it messages).
type Options struct {
	Painter table.Painter    // nil: shell.DefaultSkin()
	Now     func() time.Time // the mirrors' clock and the targets' times
	Store   Store            // nil: nothing is restored or saved
	// AfterFunc runs f after d and returns its stop: the save debounce's timer (default
	// time.AfterFunc). Tests inject one they fire by hand.
	AfterFunc func(d time.Duration, f func()) (stop func() bool)
	// Subscribe makes a mirror's subscription (the wiring: mirror.NewRunner). Nil: none.
	Subscribe func(t stemd.Target) Sub
	// Inside is the session the eye itself runs inside, when known: no side shows it (RO-07,
	// decision 12). Empty: Ancestor tells it from the fleet, or there is no check.
	Inside stemd.Name
	// Ancestor reports whether pid is the eye's own process or one of its ancestors: the fleet
	// row whose pane pid is one is the session the eye runs inside. Nil: it cannot be told.
	Ancestor func(pid int) bool
	// Typing reports that the shell's prompt (`:` or `/`) is open: pending input, so a focus
	// line is held (RO-07). Nil: never.
	Typing func() bool
	// Wake asks for a Tick after d, on the UI's goroutine: the end of a held switch's quiet
	// (RO-07). Nil: the caller sends Ticks (tests).
	Wake func(d time.Duration)
	// Clipboard receives a mirror's OSC 52 sequence. Nil: `y` says it is not in this build.
	Clipboard func(seq string)
	// Favourites are state.json's favourite hosts, for the fleet list's digits.
	Favourites []string
	// Detail is the fleet's `d` (the wiring: detail.Show). Nil: it says it is not in this build.
	Detail func(c shell.Ctx, t stemd.Target, key string)
}

// back is what `c` put away.
type back struct {
	fleet bool
	t     stemd.Target
	key   string
}

// View is the two-up: a shell.View and shell.Filterable.
type View struct {
	o     Options
	paint table.Painter
	fleet *fleet.View // kept while away from the work side, so its cursor and filter stay
	sides [2]Side
	focus Place
	zoom  bool

	orient    string
	ratio     layout.Ratio
	watchList []stemd.Target
	workAt    time.Time
	watchAt   time.Time
	back      *back

	data   fleet.Data
	loaded bool
	rows   []fleet.PickRow // data's rows, built on arrival: the tab bar and the ask line read them

	requests []stemd.Request // the last /api/requests read, for the ask line

	// The last render, for the keys and the mouse: the terminal's size and the rectangles in
	// the body's coordinates.
	termW, termH, top int
	rects             layout.Rects
	dragging          bool

	skipped map[stemd.Target]string // watch-list entries `]` has said it passes over, and why

	fs focusState // RO-07: the focus contract (focus.go)
	// makeWork, when set, makes the work side's occupant for a target in place of a mirror: the
	// tests' stub occupant that records keys (nothing is typeable in this epic).
	makeWork func(t stemd.Target, key string) Side

	save *saver
}

// New makes the two-up and restores what o.Store holds.
func New(o Options) *View {
	if o.Now == nil {
		o.Now = time.Now
	}
	v := &View{o: o, paint: o.Painter, orient: state.OrientSide, ratio: layout.Ratio{Side: 0.5, Stack: 0.5},
		termW: 80, termH: 24, top: BodyTop(24)}
	if v.paint == nil {
		v.paint = shell.DefaultSkin()
	}
	v.fleet = fleet.New(fleet.Options{Actions: v, Painter: v.paint})
	v.fleet.Table().SetFavourites(o.Favourites)
	v.sides[Work] = fleetSide{v.fleet}
	v.sides[Watch] = v.empty()
	if o.Store != nil {
		v.save = newSaver(o.Store, o.AfterFunc)
		s, _ := o.Store.Load() // a bad field is reported by `eye-go state --print`, not here
		v.restore(s.TwoUp)
	}
	return v
}

func (v *View) restore(t state.TwoUp) {
	if t.Orientation == state.OrientStack {
		v.orient = state.OrientStack
	}
	if t.Ratio.Side > 0 && t.Ratio.Side < 1 {
		v.ratio.Side = t.Ratio.Side
	}
	if t.Ratio.Stack > 0 && t.Ratio.Stack < 1 {
		v.ratio.Stack = t.Ratio.Stack
	}
	for _, w := range t.Watch {
		if w.Session != "" {
			v.watchList = append(v.watchList, fromState(w))
		}
	}
	if t.Work.Session != "" {
		v.sides[Work] = v.workSide(fromState(t.Work), "")
		v.workAt = t.Work.At
	}
	if t.Watching.Session != "" {
		v.sides[Watch] = v.newMirror(fromState(t.Watching), Watch, "")
		v.watchAt = t.Watching.At
	}
	v.names()
}

func fromState(t state.Target) stemd.Target {
	return stemd.Target{Host: stemd.Name(t.Host), Session: stemd.Name(t.Session)}
}

func toState(t stemd.Target, at time.Time) state.Target {
	return state.Target{Session: string(t.Session), Host: string(t.Host), At: at}
}

// keyOf is a target as the fleet keys its rows: host/session, host "" for this machine.
func keyOf(t stemd.Target) string {
	return string(t.Host) + "/" + string(t.Session)
}

// Init does nothing: data arrives by message.
func (v *View) Init() {}

// Title and Crumb name the view.
func (v *View) Title() string { return Name }

// Crumb is the breadcrumb.
func (v *View) Crumb() string { return Name }

// Focused is the place with the keyboard.
func (v *View) Focused() Place { return v.focus }

// Occupant is what sits on p.
func (v *View) Occupant(p Place) Side { return v.sides[p] }

// Zoomed reports a zoomed side.
func (v *View) Zoomed() bool { return v.zoom }

// Orientation is the saved orientation, "side" or "stack".
func (v *View) Orientation() string { return v.orient }

// Ratio is the saved divider position of each orientation.
func (v *View) Ratio() layout.Ratio { return v.ratio }

// WatchList is the watch list, in order.
func (v *View) WatchList() []stemd.Target { return append([]stemd.Target(nil), v.watchList...) }

// SetWatchList replaces the watch list (RO-05's picker edits it).
func (v *View) SetWatchList(list []stemd.Target) {
	v.watchList = append([]stemd.Target(nil), list...)
	v.changed()
	v.watchListChanged()
}

// Fleet is the fleet list the work side shows when it is not a mirror.
func (v *View) Fleet() *fleet.View { return v.fleet }

// Update takes fleet.Data (for the fleet list, the mirrors' headers and which targets still
// exist), asks.Data (for the hidden side's ask line), the mirrors' messages and Mouse.
func (v *View) Update(msg any) {
	switch m := msg.(type) {
	case fleet.Data:
		v.fleet.Update(m)
		merge(&v.data, m)
		v.loaded = true
		v.rows = fleet.Rows(v.data)
		v.refresh()
		v.ejectInside()
		v.focusDataArrived()
	case shell.ReadMsg:
		v.fleet.Update(m)
	case asks.Data:
		if m.RequestsErr == nil {
			v.requests = m.Requests.Requests
		}
	case FocusMsg:
		v.onFocus(m)
	case events.Data:
		v.onBus(m)
	case Tick:
		v.tryApply()
	case Mouse:
		v.mouse(m)
	default:
		for _, s := range v.sides {
			if ms, ok := s.(*mirrorSide); ok {
				ms.m.Update(msg)
			}
		}
	}
}

// SetFilter is `/`: the fleet list's filter, or a mirror's search (shell.Filterable).
func (v *View) SetFilter(f table.Filter) {
	switch s := v.sides[v.focus].(type) {
	case fleetSide:
		s.v.Table().SetFilter(f)
	case *mirrorSide:
		s.m.SetFilter(f)
	}
}

// FilterText is the filter of the side with the keyboard (shell.FilterTexter): each side keeps its
// own, so esc on one never leaves the other filtered unseen.
func (v *View) FilterText() string {
	switch s := v.sides[v.focus].(type) {
	case fleetSide:
		return s.v.Table().Filter().Text()
	case *mirrorSide:
		return s.m.Search().Text()
	}
	return ""
}

// CanFilter is false while the empty side has the keyboard (shell.FilterChooser).
func (v *View) CanFilter() bool {
	switch v.sides[v.focus].(type) {
	case fleetSide, *mirrorSide:
		return true
	}
	return false
}

// refresh sets each mirror's header from the fleet data and marks as gone a target that no list has,
// once every read that would list it has come in.
func (v *View) refresh() {
	for _, s := range v.sides {
		ms, ok := s.(*mirrorSide)
		if !ok {
			continue
		}
		h, found := v.headerOf(ms.m.Target())
		if found {
			ms.m.SetHeader(h)
			// Back after the fleet had dropped it: not `gone` any more, and not live until a
			// frame says so (a gone session's stream resumes by itself).
			if ms.missing && ms.m.State() == mirror.Gone {
				ms.m.Update(mirror.FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameReconnecting, Target: ms.m.Target()}})
			}
			ms.missing = false
			continue
		}
		if told(v.data, ms.m.Target()) && ms.m.State() != mirror.Gone {
			ms.m.Update(mirror.FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameGone, Target: ms.m.Target()}})
		}
		// Its own screen's read may have said so too, whatever the lists say.
		ms.missing = ms.m.State() == mirror.Gone
	}
}

// newMirror makes a mirror of t for p, with its subscription.
func (v *View) newMirror(t stemd.Target, p Place, key string) *mirrorSide {
	if key == "" {
		key = keyOf(t)
	}
	ms := &mirrorSide{key: key}
	opts := mirror.Options{Target: t, Side: mirrorPlace(p), Now: v.o.Now, Painter: v.paint, Clipboard: v.o.Clipboard}
	if v.o.Subscribe != nil {
		ms.sub = v.o.Subscribe(t)
	}
	if ms.sub != nil {
		opts.Fetch = ms.sub.Fetch
	}
	ms.m = mirror.New(opts)
	if v.loaded {
		if h, ok := v.headerOf(t); ok {
			ms.m.SetHeader(h)
		} else if told(v.data, t) {
			ms.missing = true
			ms.m.Update(mirror.FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameGone, Target: t}})
		}
	}
	return ms
}

func mirrorPlace(p Place) mirror.Side {
	if p == Watch {
		return mirror.Watch
	}
	return mirror.Work
}

// put sets the occupant of p, closing the subscription of a mirror that leaves.
func (v *View) put(p Place, s Side) {
	if old, ok := v.sides[p].(*mirrorSide); ok && old != s && old.sub != nil {
		old.sub.Close()
	}
	v.sides[p] = s
	now := v.o.Now()
	if p == Work {
		v.workAt = now
		v.fs.unarmed = false // a switch he did not make re-marks it after put (applyFocus)
	} else {
		v.watchAt = now
	}
	v.dropShown()
	v.names()
}

// names tells each mirror its place and the work side's name, for decision 5's status line.
func (v *View) names() {
	work := "list" // short: the status line shares its room with a banner
	if t, ok := v.sides[Work].Target(); ok {
		work = keyName(t)
	}
	for p, s := range v.sides {
		if ms, ok := s.(*mirrorSide); ok {
			ms.m.SetSide(mirrorPlace(Place(p)))
			ms.m.SetWorkSide(work)
		}
	}
}

// keyName is a target as the eye names it: session, or session@host, through sanitize (notices,
// `:focus` and its completions draw it).
func keyName(t stemd.Target) string { return tabName(t) }

// changed records that something persisted changed.
func (v *View) changed() {
	if v.save != nil {
		v.save.schedule(v.saved())
	}
}

// saved is the two-up's part of state.json now.
func (v *View) saved() state.TwoUp {
	t := state.TwoUp{Orientation: v.orient, Ratio: state.Ratio{Side: v.ratio.Side, Stack: v.ratio.Stack}}
	for _, w := range v.watchList {
		t.Watch = append(t.Watch, toState(w, time.Time{}))
	}
	if tg, ok := v.sides[Work].Target(); ok {
		t.Work = toState(tg, v.workAt)
	}
	if tg, ok := v.sides[Watch].Target(); ok {
		t.Watching = toState(tg, v.watchAt)
	}
	return t
}

// Flush writes a pending save now (on quit).
func (v *View) Flush() error {
	if v.save == nil {
		return nil
	}
	return v.save.flush()
}

// Close flushes and ends every subscription.
func (v *View) Close() error {
	err := v.Flush()
	for _, s := range v.sides {
		if ms, ok := s.(*mirrorSide); ok && ms.sub != nil {
			ms.sub.Close()
		}
	}
	return err
}

// Register adds `:home` (`:twoup`, `:2`) to r. view gives the two-up: the one the wiring made, since the
// home view is made once and is the root of the stack.
func Register(r *shell.Registry, view func() *View) {
	r.Register(Name, []string{OldName, Alias}, func(arg string) (shell.View, error) {
		if arg != "" {
			return nil, errors.New("takes no argument")
		}
		return view(), nil
	})
}
