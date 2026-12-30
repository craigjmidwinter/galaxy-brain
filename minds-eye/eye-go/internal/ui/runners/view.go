package runners

import (
	"errors"
	"strconv"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

var columns = []table.Column{
	{Title: "state", Letter: 'S', Width: 11, Match: true},
	{Title: "runner", Letter: 'R', Min: 12, Flex: 1, Match: true},
	{Title: "host", Letter: 'H', Width: 11, Host: true, Match: true},
	{Title: "os", Letter: 'O', Width: 7},
	{Title: "auth", Letter: 'A', Width: 12},
	{Title: "live", Letter: 'L', Width: 5},
	{Title: "error", Letter: 'E', Min: 16, Flex: 3},
}

// View is the runners view: a shell.View and shell.Tabular.
type View struct {
	paint  table.Painter
	tab    *table.Table
	byKey  map[string]runner
	loaded bool
	why    string // why the last read failed
}

// New makes an empty view; it fills from Data messages. A nil painter is the default skin.
func New(p table.Painter) *View {
	if p == nil {
		p = shell.DefaultSkin()
	}
	t, err := table.New(columns)
	if err != nil {
		panic(err) // the columns are constants
	}
	t.SetStateRole(stateRole)
	return &View{paint: p, tab: t}
}

// Init does nothing: the data arrives by message.
func (v *View) Init() {}

// Title names the view.
func (v *View) Title() string { return "runners" }

// Crumb names the view in the breadcrumbs.
func (v *View) Crumb() string { return "runners" }

// Table is the live table the shell sorts, filters and moves in.
func (v *View) Table() *table.Table { return v.tab }

// Count is shell.Counter.
func (v *View) Count() (string, int, bool) { return "runners", 0, v.loaded }

// Update takes Data and shell.ReadMsg; other messages are ignored.
func (v *View) Update(msg any) {
	if m, ok := msg.(shell.ReadMsg); ok {
		v.why = m.Runners
		return
	}
	d, ok := msg.(Data)
	if !ok || d.Federation == nil {
		return
	}
	v.loaded = true
	v.byKey = map[string]runner{}
	var rows []table.Row
	for _, r := range build(*d.Federation) {
		v.byKey[r.key] = r
		rows = append(rows, table.Row{Key: r.key, Cells: r.cells()})
	}
	v.tab.SetRows(rows)
}

// View draws the table.
func (v *View) View(w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	v.tab.SetEmpty(table.Empty{What: "runners", Unread: !v.loaded, Why: v.why,
		None: "no other machines are connected", Hint: ":fleet lists this machine's sessions"})
	return v.tab.Render(w, h, v.paint)
}

func (v *View) verb(do func(shell.Ctx, runner)) func(shell.Ctx) {
	return func(c shell.Ctx) {
		row, ok := v.tab.Selected()
		if !ok {
			c.Flash("no runner selected")
			return
		}
		do(c, v.byKey[row.Key])
	}
}

// Keys are decision 11's runner row verbs.
func (v *View) Keys() []shell.Key {
	return []shell.Key{
		{Chord: "enter", Label: "sessions", Do: v.verb(func(c shell.Ctx, r runner) { c.Jump("host " + r.name) })},
		{Chord: "d", Label: "detail", Do: v.verb(func(c shell.Ctx, r runner) { c.Push(&detail{v: v, key: r.key, last: r}) })},
	}
}

// detail is one runner's row in full, read from the list under it, which takes the data.
type detail struct {
	v      *View
	key    string
	last   runner // as last listed
	scroll shell.Scroll
}

const goneLine = "gone from stemd's list · last known values below"

// current is the row as listed now, or as last listed and false.
func (d *detail) current() (runner, bool) {
	now, ok := d.v.byKey[d.key]
	if ok {
		d.last = now
	}
	return d.last, ok
}

func (r runner) fields() [][2]string {
	return [][2]string{
		{"runner", r.name}, {"state", r.state}, {"host", dash(r.host)}, {"os", dash(r.os)},
		{"auth", dash(r.bearer)}, {"address", dash(r.addr)}, {"error", dash(r.why)},
		{"live", strconv.Itoa(len(r.sessions))}, {"sessions", dash(strings.Join(r.sessions, ", "))},
	}
}

func (d *detail) Init()             {}
func (d *detail) Update(any)        {}
func (d *detail) Keys() []shell.Key { return d.scroll.Keys() }
func (d *detail) Title() string     { return d.Crumb() }
func (d *detail) Crumb() string     { return "runner " + d.key }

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

var errArgument = errors.New("takes no argument")

// The `:runners` view is made after the data arrived, so the last of it is kept. It is touched by
// the UI's goroutine only.
var latest *Data

// Seed records d as the latest data. The loader's caller sends d to the shell too.
func Seed(d Data) {
	if d.Federation != nil {
		latest = &d
	}
}

// Register adds `:runners` to r.
func Register(r *shell.Registry) {
	r.RegisterEnv("runners", nil, func(env shell.Env, arg string) (shell.View, error) {
		if arg != "" {
			return nil, errArgument
		}
		v := New(env.Painter)
		if latest != nil {
			v.Update(*latest)
		}
		return v, nil
	})
}

func init() { Register(shell.DefaultRegistry()) }
