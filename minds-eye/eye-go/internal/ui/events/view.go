package events

import (
	"errors"
	"strings"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// Actions are the row verbs that leave the view (the two-up, RO-04, supplies them). key names the
// session and the line, for messages.
type Actions interface {
	Focus(c shell.Ctx, t stemd.Target, key string)
	Watch(c shell.Ctx, t stemd.Target, key string)
}

type notYet struct{}

func (notYet) Focus(c shell.Ctx, _ stemd.Target, key string) {
	c.Flash("focus " + key + ": the two-up is not in this build yet")
}
func (notYet) Watch(c shell.Ctx, _ stemd.Target, key string) {
	c.Flash("watch " + key + ": the mirror is not in this build yet")
}

// Options make a View.
type Options struct {
	Actions  Actions        // nil: the verbs say what is missing
	Painter  table.Painter  // nil: the default skin
	Location *time.Location // nil: the local zone
}

var columns = []table.Column{
	{Title: "time", Letter: 'A', Width: 8, Match: true},
	{Title: "state", Letter: 'S', Width: 13, Match: true},
	{Title: "session", Letter: 'N', Width: 16, Match: true},
	{Title: "host", Letter: 'H', Width: 9, Host: true, Match: true},
	{Title: "source", Letter: 'O', Width: 7, Match: true},
	{Title: "msg", Letter: 'M', Min: 10, Flex: 1, Match: true},
}

const (
	colTime = iota
	colState
	colSession
	colHost
	colSource
	colMsg
)

// wideFrom is the width from which the session, host and source columns grow.
const wideFrom = 120

// View is the events view: a shell.View and shell.Tabular.
type View struct {
	acts   Actions
	paint  table.Painter
	loc    *time.Location
	log    log
	tab    *table.Table
	follow bool
	seen   string // the filter and host pick last looked at
	offset int
	since  time.Time // the stream is down since then
	closed string

	unserved bool // closed because the door has no events: a fact, not a fault
}

func newTable() *table.Table {
	t, err := table.New(columns)
	if err != nil {
		panic(err) // the columns are constants
	}
	return t
}

// New makes an empty view; it fills from Data messages.
func New(o Options) *View {
	v := &View{acts: o.Actions, paint: o.Painter, loc: o.Location, tab: newTable(), follow: true}
	if v.acts == nil {
		v.acts = notYet{}
	}
	if v.paint == nil {
		v.paint = shell.DefaultSkin()
	}
	if v.loc == nil {
		v.loc = time.Local
	}
	v.log.reset()
	return v
}

// Init does nothing: the data arrives by message.
func (v *View) Init() {}

// Title names the view.
func (v *View) Title() string { return "events" }

// Crumb names the view.
func (v *View) Crumb() string { return "events" }

// Table is the live table the shell sorts, filters and moves in.
func (v *View) Table() *table.Table { return v.tab }

// sync brings follow up to date with what the shell did to the table: moving off the newest line
// pauses, moving back to it follows. A new filter or host pick does not pause.
func (v *View) sync() {
	now := v.tab.Filter().Text() + "\x00" + v.tab.Host()
	letter, _ := v.tab.SortState()
	switch {
	case letter != 0:
		v.follow = false
	case now != v.seen:
		if v.follow {
			v.tab.Move(v.tab.Len())
		}
	default:
		v.follow = v.tab.Len() == 0 || v.tab.Cursor() == v.tab.Len()-1
	}
	v.seen = now
}

// Count is shell.Counter: the bus lines kept are the last ones, not all there were.
func (v *View) Count() (string, int, bool) { return "latest events", 0, v.tab.Total() > 0 }

// Update takes Data; other messages are ignored.
func (v *View) Update(msg any) {
	d, ok := msg.(Data)
	if !ok {
		return
	}
	v.sync()
	if d.Replace {
		v.log.reset()
	}
	for _, e := range d.Events {
		switch e.Kind {
		case stemd.EventReconnecting:
			v.since = e.Since
		case stemd.EventClosed:
			v.closed = "stream closed"
			v.unserved = stemd.NotServed(e.Err)
			if errors.Is(e.Err, stemd.ErrNoEventStream) {
				v.closed = noEventsLead
			} else if e.Err != nil {
				v.closed += ": " + sanitize.Line(e.Err.Error())
			}
		default:
			v.since = time.Time{}
			v.log.add(e, v.loc)
		}
	}
	v.log.trim()
	v.tab.SetRows(v.log.rows)
	if v.follow {
		v.tab.Move(v.tab.Len())
	}
}

// resume is `G`: the arrival order again, at the newest line.
func (v *View) resume() {
	if letter, _ := v.tab.SortState(); letter != 0 { // a table cannot unsort, so it is made anew
		old := v.tab
		v.tab = newTable()
		v.tab.SetFavourites(old.Favourites())
		v.tab.SetFilter(old.Filter())
		v.tab.SetRows(v.log.rows)
		for i, h := range old.Favourites() {
			if h == old.Host() && i < 9 {
				_ = v.tab.PickHost(i + 1)
			}
		}
	}
	v.tab.Move(v.tab.Len())
	v.follow = true
}

// selected is the line under the cursor.
func (v *View) selected() (table.Row, entry, bool) {
	r, ok := v.tab.Selected()
	if !ok {
		return r, entry{}, false
	}
	return r, v.log.byKey[r.Key], true
}

func (v *View) verb(do func(shell.Ctx, stemd.Target, string)) func(shell.Ctx) {
	return func(c shell.Ctx) {
		r, e, ok := v.selected()
		switch {
		case !ok:
			c.Flash("no line selected")
		case e.target.Session == "":
			c.Flash("line " + r.Key + " names no session")
		default:
			do(c, e.target, r.Cells[colSession]+" (line "+r.Key+")")
		}
	}
}

// Keys are decision 11's events row verbs, then follow. `s`, `l` and `t` do not apply to a line.
func (v *View) Keys() []shell.Key {
	return []shell.Key{
		{Chord: "enter", Label: "focus", Help: "show its session in the left panel", Do: v.verb(v.acts.Focus)},
		{Chord: "w", Label: "watch", Help: "show its session in the right panel", Do: v.verb(v.acts.Watch)},
		{Chord: "d", Label: "line", Help: "the whole line", Do: func(c shell.Ctx) {
			r, e, ok := v.selected()
			if !ok {
				c.Flash("no line selected")
				return
			}
			c.Push(newLineView(r.Key, e, v.paint))
		}},
		{Chord: "shift+G", Label: "follow", Help: "follow the newest line", Do: func(shell.Ctx) { v.resume() }},
	}
}

func (v *View) widths(w int) []int {
	ws := make([]int, len(columns))
	used := 0
	for i, c := range columns[:colMsg] {
		ws[i] = c.Width
		if w >= wideFrom {
			switch i {
			case colSession:
				ws[i] = 24
			case colHost:
				ws[i] = 12
			case colSource:
				ws[i] = 10
			}
		}
		used += ws[i] + 1
	}
	ws[colMsg] = max(w-used, columns[colMsg].Min)
	return ws
}

func (v *View) head(w int, ws []int) string {
	letter, desc := v.tab.SortState()
	cells := make([]string, len(columns))
	plain := make([]string, len(columns))
	for i, c := range columns {
		s := strings.ToUpper(c.Title)
		if !strings.ContainsRune(s, c.Letter) {
			s += "[" + string(c.Letter) + "]"
		}
		role := table.RoleHeader
		if c.Letter == letter {
			role = table.RoleSorted
			if desc {
				s += "↓"
			} else {
				s += "↑"
			}
		}
		if i == colMsg {
			plain[i] = s
		} else {
			plain[i] = table.Pad(s, ws[i])
		}
		cells[i] = v.paint.Paint(role, plain[i])
	}
	if text := strings.Join(plain, " "); table.Width(text) > w {
		return v.paint.Paint(table.RoleHeader, table.Truncate(text, w))
	}
	return strings.Join(cells, " ")
}

func (v *View) line(r table.Row, w int, ws []int) string {
	parts := make([]string, len(columns))
	for i := range columns {
		text := r.Cells[i]
		if i == colTime && len(text) == len(stamp) {
			text = text[len(stamp)-len("15:04:05"):]
		}
		parts[i] = table.Pad(text, ws[i])
	}
	return strings.TrimRight(table.Truncate(strings.Join(parts, " "), w), " ")
}

// View draws the notices, the heading and the lines that fit around the cursor.
func (v *View) View(w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	v.sync()
	var top []string
	notice := func(role, text string) { top = append(top, v.paint.Paint(role, table.Truncate(text, w))) }
	if v.closed != "" {
		role := "error"
		if v.unserved {
			role = "dim"
		}
		notice(role, v.closed)
	} else if !v.since.IsZero() {
		notice("warning", "reconnecting since "+v.since.In(v.loc).Format("15:04:05")+" · retries by itself")
	}
	letter, _ := v.tab.SortState()
	switch {
	case letter != 0:
		notice("warning", "sorted · G to follow")
		if len(v.log.resyncs) > 0 { // a sorted table has no place for the markers
			notice(table.RoleDim, resyncText)
		}
	case !v.follow:
		notice("warning", "paused · G to follow")
	}
	ws := v.widths(w)
	top = append(top, v.head(w, ws))
	body := h - len(top)
	if body <= 0 {
		return strings.Join(top[:h], "\n")
	}

	// The body is the rows with the resync markers between them: a filter never hides a marker.
	rows := v.tab.Visible()
	marks := v.log.resyncs
	if letter != 0 {
		marks = nil
	}
	items := make([]int, 0, len(rows)+len(marks)) // a row's index, or -1 for a marker
	cur, m := 0, 0
	for i, r := range rows {
		for seq := v.log.byKey[r.Key].seq; m < len(marks) && marks[m] < seq; m++ {
			items = append(items, -1)
		}
		if i == v.tab.Cursor() {
			cur = len(items)
		}
		items = append(items, i)
	}
	for ; m < len(marks); m++ {
		items = append(items, -1)
	}
	if len(items) == 0 {
		// While the stream is down, the notice above is the reason.
		if v.tab.Total() > 0 || (v.closed == "" && v.since.IsZero()) {
			top = append(top, v.tab.EmptyLines(table.Empty{What: "events", None: "no events yet",
				Hint: "new ones appear here by themselves"}, w, body, v.paint)...)
		}
		return strings.Join(top, "\n")
	}
	if v.follow {
		v.offset = len(items) - body
	} else {
		v.offset = max(min(v.offset, cur), cur-body+1)
	}
	v.offset = max(min(v.offset, len(items)-body), 0)
	for _, i := range items[v.offset:min(v.offset+body, len(items))] {
		if i < 0 {
			notice(table.RoleDim, resyncText)
			continue
		}
		text := v.line(rows[i], w, ws)
		if i == v.tab.Cursor() {
			text = v.paint.Paint(table.RoleSelection, table.Pad(text, w))
		}
		top = append(top, text)
	}
	return strings.Join(top, "\n")
}
