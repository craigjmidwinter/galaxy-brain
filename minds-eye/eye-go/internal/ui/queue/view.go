package queue

import (
	"errors"
	"math"
	"strconv"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

var columns = []table.Column{
	{Title: "state", Letter: 'S', Width: 8, Match: true},
	{Title: "target", Letter: 'T', Min: 16, Flex: 2, Match: true},
	{Title: "host", Letter: 'H', Width: 11, Host: true, Match: true},
	{Title: "age", Letter: 'A', Width: 5, Less: ageLess},
	{Title: "source", Letter: 'O', Width: 10},
	{Title: "reason", Letter: 'R', Min: 16, Flex: 3},
}

// ageLess orders "45s", "3m", "2h", "1d"; "-" is after everything.
func ageLess(a, b string) bool {
	seconds := func(s string) float64 {
		if len(s) < 2 {
			return math.Inf(1)
		}
		unit := map[byte]float64{'s': 1, 'm': 60, 'h': 3600, 'd': 86400}[s[len(s)-1]]
		n, err := strconv.Atoi(s[:len(s)-1])
		if err != nil {
			return math.Inf(1)
		}
		return float64(n) * unit
	}
	return seconds(a) < seconds(b)
}

// Actions are the row verbs that leave the view. The two-up (RO-04) supplies them; key is the
// row's "session (id)", for messages.
type Actions interface {
	Focus(c shell.Ctx, t stemd.Target, key string)
	Watch(c shell.Ctx, t stemd.Target, key string)
}

// notYet is what the verbs do until a story supplies Actions.
type notYet struct{}

func (notYet) Focus(c shell.Ctx, _ stemd.Target, key string) {
	c.Flash("focus " + key + ": the two-up is not in this build yet")
}
func (notYet) Watch(c shell.Ctx, _ stemd.Target, key string) {
	c.Flash("watch " + key + ": the mirror is not in this build yet")
}

// Options make a View.
type Options struct {
	Actions Actions       // nil: the verbs say what is missing
	Painter table.Painter // nil: the default skin
}

// View is the queue view: a shell.View and shell.Tabular.
type View struct {
	acts   Actions
	paint  table.Painter
	tab    *table.Table
	queue  stemd.Queue
	self   stemd.Name
	byKey  map[string]item
	loaded bool
	why    string // why the last read failed

	unserved bool // the door does not have /api/queue
}

// New makes an empty view; it fills from Data messages.
func New(o Options) *View {
	t, err := table.New(columns)
	if err != nil {
		panic(err) // the columns are constants
	}
	t.SetStateRole(stateRole)
	v := &View{acts: o.Actions, paint: o.Painter, tab: t}
	if v.acts == nil {
		v.acts = notYet{}
	}
	if v.paint == nil {
		v.paint = shell.DefaultSkin()
	}
	return v
}

// Init does nothing: the data arrives by message.
func (v *View) Init() {}

// Title names the view.
func (v *View) Title() string { return "queue" }

// Crumb names the view in the breadcrumbs.
func (v *View) Crumb() string { return "queue" }

// Table is the live table the shell sorts, filters and moves in.
func (v *View) Table() *table.Table { return v.tab }

// Count is shell.Counter.
func (v *View) Count() (string, int, bool) { return "messages", 0, v.loaded }

// Update takes Data and shell.ReadMsg; other messages are ignored.
func (v *View) Update(msg any) {
	if m, ok := msg.(shell.ReadMsg); ok {
		v.why = m.Queue
		return
	}
	d, ok := msg.(Data)
	if !ok {
		return
	}
	if d.Self != "" {
		v.self = d.Self
	}
	v.unserved = d.Unserved
	if d.Queue != nil {
		v.queue = withoutText(*d.Queue)
		v.loaded = true
	}
	v.byKey = map[string]item{}
	var rows []table.Row
	for _, x := range build(v.queue, v.self) {
		v.byKey[x.key] = x
		rows = append(rows, table.Row{Key: x.key, Cells: x.cells()})
	}
	v.tab.SetRows(rows)
}

// View draws the table.
func (v *View) View(w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	if v.unserved {
		return v.paint.Paint(table.RoleDim, table.Truncate("queue: not served by this door", w))
	}
	v.tab.SetEmpty(table.Empty{What: "messages", Unread: !v.loaded, Why: v.why,
		None: "no messages waiting or refused", Hint: "one appears here when a send is held up"})
	return v.tab.Render(w, h, v.paint)
}

func (v *View) verb(do func(shell.Ctx, item)) func(shell.Ctx) {
	return func(c shell.Ctx) {
		row, ok := v.tab.Selected()
		if !ok {
			c.Flash("nothing selected")
			return
		}
		do(c, v.byKey[row.Key])
	}
}

func (v *View) toSession(do func(shell.Ctx, stemd.Target, string)) func(shell.Ctx) {
	return v.verb(func(c shell.Ctx, x item) {
		if x.session == "" {
			c.Flash(x.key + ": the item names no session")
			return
		}
		do(c, x.to, x.session+" ("+x.key+")")
	})
}

// Keys are decision 11's queue row verbs.
func (v *View) Keys() []shell.Key {
	return []shell.Key{
		{Chord: "enter", Label: "focus", Help: "show its session in the left panel", Do: v.toSession(v.acts.Focus)},
		{Chord: "w", Label: "watch", Help: "show its session in the right panel", Do: v.toSession(v.acts.Watch)},
		{Chord: "d", Label: "detail", Do: v.verb(func(c shell.Ctx, x item) { c.Push(&detail{v: v, key: x.key, last: x}) })},
	}
}

// detail is one queued item's fields, read from the list under it, which takes the data. It never
// holds the text.
type detail struct {
	v      *View
	key    string
	last   item // as last listed
	scroll shell.Scroll
}

const goneLine = "no longer in the queue · last known values below"

// current is the row as listed now, or as last listed and false.
func (d *detail) current() (item, bool) {
	now, ok := d.v.byKey[d.key]
	if ok {
		d.last = now
	}
	return d.last, ok
}

func (x item) fields() [][2]string {
	return [][2]string{
		{"id", dash(x.id)}, {"state", x.state}, {"session", dash(x.session)}, {"target", dash(x.target)},
		{"host", x.host}, {"age", x.age}, {"source", dash(x.source)}, {"reason", dash(x.why)},
		{"tries", strconv.Itoa(x.tries)}, {"harness", dash(x.harness)}, {"collapse", dash(x.collapse)},
		{"text", "not shown"},
	}
}

func (d *detail) Init()             {}
func (d *detail) Update(any)        {}
func (d *detail) Keys() []shell.Key { return d.scroll.Keys() }
func (d *detail) Title() string     { return d.Crumb() }
func (d *detail) Crumb() string     { return "queued " + d.key }

const labelCells = 10

// View draws one field per line, wrapping a long value under itself.
func (d *detail) View(w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	row, listed := d.current()
	var lines []string
	if !listed {
		lines = append(lines, d.v.paint.Paint("warning", table.Truncate(goneLine, w)))
	}
	for _, f := range row.fields() {
		label := f[0]
		for _, part := range wrap(f[1], max(w-labelCells, 1)) {
			lines = append(lines, table.Truncate(table.Pad(label, labelCells)+part, w))
			label = ""
		}
	}
	return d.scroll.View(lines, w, h, d.v.paint)
}

// wrap cuts s into pieces of at most w cells.
func wrap(s string, w int) []string {
	var out []string
	start, used := 0, 0
	for i, r := range s {
		rw := table.Width(string(r))
		if used+rw > w && i > start {
			out = append(out, s[start:i])
			start, used = i, 0
		}
		used += rw
	}
	return append(out, s[start:])
}

// The `:queue` view is made after the data arrived, so the last of it is kept. Both are touched
// by the UI's goroutine only.
var (
	// DefaultActions are given to the views `:` makes. The two-up sets them.
	DefaultActions Actions
	latest         *Data
)

// Seed records d as the latest data. The loader's caller sends d to the shell too.
func Seed(d Data) {
	if latest == nil {
		latest = &Data{}
	}
	latest.Unserved = d.Unserved
	if d.Self != "" {
		latest.Self = d.Self
	}
	if d.Queue != nil {
		q := withoutText(*d.Queue)
		latest.Queue = &q
	}
}

// Register adds `:queue` to r.
func Register(r *shell.Registry) {
	r.RegisterEnv("queue", nil, func(env shell.Env, arg string) (shell.View, error) {
		if arg != "" {
			return nil, errors.New("takes no argument")
		}
		o := Options{Actions: DefaultActions, Painter: env.Painter}
		v := New(o)
		if latest != nil {
			v.Update(*latest)
		}
		return v, nil
	})
}

func init() { Register(shell.DefaultRegistry()) }
