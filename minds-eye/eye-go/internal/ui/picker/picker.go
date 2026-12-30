// Package picker is the watch picker (EPIC-read-only RO-05, spike screen 7): a filter line, the
// watch list in its saved order and beneath it the other sessions, drawn on the two-up's watch
// side. It is a view pushed over the two-up, so `esc` pops it and the current watch is kept.
//
// The rows are the fleet's (fleet.Rows) in a table.Table, which does the filter, the host pick
// and the cursor. The package does not import the two-up; Options is all it asks of it.
//
// While the filter is empty, `a`, `w`, `d` and the digits are verbs; once it has text they are
// text, so that a name holding them can be typed. `+` is always the watch-list verb. A leading
// `/` (the shell's filter line) takes any text. While there is text, `esc` clears it first.
package picker

import (
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// MaxWatch is the watch list's length limit.
const MaxWatch = 9

// Title is the box's border title; Crumb is the breadcrumb.
const (
	Title = "pick a session to watch"
	Crumb = "pick"
)

const (
	onWork     = "in other panel"
	filterRole = table.RoleHeader // bold: matched text
)

// The fleet's columns, by index.
const (
	colState = iota
	colSession
	colHost
	colAsks
	colCtx
	colAge
	colProject
)

// Options are what the picker asks of the two-up. All funcs but Detail are needed.
type Options struct {
	Painter    table.Painter // nil: the default skin
	Favourites []string      // the favourite hosts, for the digits
	Data       func() fleet.Data
	Work       func() (stemd.Target, bool) // the session on the work side
	List       func() []stemd.Target       // the watch list, in order
	SetList    func([]stemd.Target)        // saves it
	Watch      func(c shell.Ctx, t stemd.Target, key string)
	Detail     func(c shell.Ctx, t stemd.Target, key string)
	// Draw draws the two-up with this title and body on the watch side.
	Draw func(w, h int, title string, body func(w, h int) []string) string
}

// View is the picker: a shell.View and shell.Filterable.
type View struct {
	o     Options
	paint table.Painter
	tab   *table.Table
	rows  map[string]fleet.PickRow
	inWL  map[string]bool // keys of the watch list's rows
	text  string          // the filter, as typed
	all   bool
	page  int
	slash bool // the shell's `/` line is open

	why    string      // why the fleet was not read
	unread bool        // it never was
	hidden []table.Row // what the defaults keep out

	fed  *stemd.Federation
	live map[string]bool // the hosts with a live row in the list
}

// New makes a picker over what o holds.
func New(o Options) *View {
	v := &View{o: o, paint: o.Painter, page: 10}
	if v.paint == nil {
		v.paint = shell.DefaultSkin()
	}
	t, err := table.New(fleet.Columns())
	if err != nil {
		panic(err) // the columns are constants
	}
	v.tab = t
	v.tab.SetFavourites(o.Favourites)
	v.refill()
	return v
}

// refill puts the watch list, then the other sessions, into the table.
func (v *View) refill() {
	d := v.o.Data()
	fr := fleet.Rows(d)
	at := map[stemd.Target]int{}
	for i, r := range fr {
		if _, dup := at[r.Target]; !dup {
			at[r.Target] = i
		}
	}
	v.rows, v.inWL = map[string]fleet.PickRow{}, map[string]bool{}
	v.unread, v.hidden = d.Fleet == nil && d.Index == nil && d.Federation == nil, nil
	v.fed, v.live = d.Federation, map[string]bool{}
	var rows []table.Row
	add := func(r fleet.PickRow) {
		v.live[r.Cells[colHost]] = v.live[r.Cells[colHost]] || r.Live
		v.rows[r.Key] = r
		rows = append(rows, table.Row{Key: r.Key, Cells: r.Cells})
	}
	listed := map[stemd.Target]bool{}
	for _, t := range v.o.List() {
		r, ok := fleet.PickRow{}, false
		if i, found := at[t]; found {
			r, ok = fr[i], true
		}
		if !ok { // no list has it: listed all the same, so that it can be removed
			name, host, state := sanitize.Name(t.Session), sanitize.Name(t.Host), fleet.NotRead
			if fleet.Told(d, t) {
				state = fleet.NotLive
			}
			r = fleet.PickRow{Key: host + "/" + name, Target: t,
				Cells: []string{state, name, host, "-", "-", "-", ""}}
		}
		listed[t] = true
		v.inWL[r.Key] = true
		add(r)
	}
	for _, r := range fr {
		switch {
		case listed[r.Target] || v.inWL[r.Key]:
		case v.all || r.Shown:
			add(r)
		default:
			v.hidden = append(v.hidden, table.Row{Key: r.Key, Cells: r.Cells})
		}
	}
	v.tab.SetRows(rows)
}

// Init does nothing.
func (v *View) Init() {}

// Title and Crumb name the view.
func (v *View) Title() string { return Crumb }

// Crumb is the breadcrumb.
func (v *View) Crumb() string { return Crumb }

// Update rebuilds the rows on fleet data. The two-up, below on the stack, has merged it.
func (v *View) Update(msg any) {
	switch m := msg.(type) {
	case fleet.Data:
		v.refill()
	case shell.ReadMsg:
		v.why = m.Fleet
	}
}

// SetFilter is `/` (shell.Filterable).
func (v *View) SetFilter(f table.Filter) {
	v.text = f.Text()
	v.tab.SetFilter(f)
}

// Filter is the filter's text.
func (v *View) Filter() string { return v.text }

// FilterText is shell.FilterTexter: the box, the prompt line and esc share one text.
func (v *View) FilterText() string { return v.text }

// FilterOpen is shell.FilterWatcher.
func (v *View) FilterOpen(open bool) { v.slash = open }

// Selected is the row under the cursor.
func (v *View) Selected() (stemd.Target, string, bool) {
	r, ok := v.tab.Selected()
	if !ok {
		return stemd.Target{}, "", false
	}
	return v.rows[r.Key].Target, r.Key, true
}

func (v *View) setText(text string) { v.SetFilter(table.ParseFilter(text)) }

// Footer is the prompt line while the picker is open (the two-up's panel line).
func (v *View) Footer(int) string {
	return "choose with ↑↓ or / and a name · enter puts it in this panel · esc: back"
}

var _ shell.HelpNoter = (*View)(nil)

// HelpNotes are the lines `?` adds under the picker's keys: its rows are the session list's.
func (v *View) HelpNotes() []string { return fleet.Marks() }

// Keys are the row verbs, the cursor, and every printable chord, which types into the filter.
func (v *View) Keys() []shell.Key {
	keys := []shell.Key{
		{Chord: "enter", Label: "watch", Help: "show in the right panel", Do: v.verb(v.watch)},
		{Chord: "+", Label: "watch list", Help: "watch list: add or remove", Do: v.verb(v.toggle)},
	}
	used := map[shell.Chord]bool{"+": true}
	for _, c := range shell.Globals {
		used[c] = true
	}
	add := func(k shell.Key) {
		used[k.Chord] = true
		keys = append(keys, k)
	}
	if v.text == "" {
		add(shell.Key{Chord: "a", Label: "hidden", Help: "ended and snoozed on/off", Do: func(shell.Ctx) { v.all = !v.all; v.refill() }})
		add(shell.Key{Chord: "w", Label: "watch", Help: "show in the right panel", Hint: -1, Do: v.verb(v.watch)})
		add(shell.Key{Chord: "d", Label: "detail", Do: v.verb(v.detail)})
	}
	move := func(chord, label, edge string, d int) {
		add(shell.Key{Chord: chord, Label: label, Do: func(c shell.Ctx) {
			before := v.tab.Cursor()
			v.tab.Move(d)
			if v.tab.Cursor() == before {
				c.Flash("picker: " + edge)
			}
		}})
	}
	move("up", "up", "first row", -1)
	move("down", "down", "last row", 1)
	move("pgup", "page up", "first row", -v.page)
	move("pgdown", "page down", "last row", v.page)
	move("home", "first row", "first row", -v.tab.Len()-1)
	move("end", "last row", "last row", v.tab.Len()+1)
	add(shell.Key{Chord: "backspace", Label: "erase", Do: func(c shell.Ctx) {
		if v.text == "" {
			c.Flash("the filter is empty")
			return
		}
		_, n := utf8.DecodeLastRuneInString(v.text)
		v.setText(v.text[:len(v.text)-n])
	}})
	if v.text == "" {
		f := v.tab.Favourites()
		for d := 0; d <= 9; d++ {
			label, hint := "all hosts", 0
			if d > 0 {
				label = "host " + strconv.Itoa(d)
				if d <= len(f) {
					label = table.Clean(f[d-1])
				}
			}
			if len(f) == 0 || d > len(f) {
				hint = -1 // it picks nothing: a line in ?, no chip
			}
			add(shell.Key{Chord: strconv.Itoa(d), Label: label, Hint: hint, Do: func(c shell.Ctx) {
				if d == 0 && v.tab.Host() == "" {
					c.Flash("picker: every host is shown")
					return
				}
				if err := v.tab.PickHost(d); err != nil {
					c.Flash(err.Error())
				}
			}})
		}
	}
	typing := func(chord shell.Chord, text string) {
		if !used[chord] {
			// The typing keys are one `?` line. A row verb's chord keeps its own (navtest N7).
			group := "printable keys"
			switch chord {
			case "w", "s", "d", "l", "t":
				group = ""
			}
			add(shell.Key{Chord: chord, Label: "filter", Group: group, Hint: -1, Do: func(shell.Ctx) { v.setText(v.text + text) }})
		}
	}
	typing("space", " ")
	for r := '!'; r <= '~'; r++ {
		if r >= 'A' && r <= 'Z' {
			typing("shift+"+string(r), string(r))
		} else {
			typing(string(r), string(r))
		}
	}
	return keys
}

func (v *View) verb(do func(shell.Ctx, stemd.Target, string)) func(shell.Ctx) {
	return func(c shell.Ctx) {
		t, key, ok := v.Selected()
		if !ok {
			c.Flash("no session selected")
			return
		}
		do(c, t, key)
	}
}

// watch is `enter` and `w`. The work side's session is refused.
func (v *View) watch(c shell.Ctx, t stemd.Target, key string) {
	if cur, ok := v.o.Work(); ok && cur == t {
		c.Flash(key + " is in the other panel")
		return
	}
	v.o.Watch(c, t, key)
}

func (v *View) detail(c shell.Ctx, t stemd.Target, key string) {
	if v.o.Detail == nil {
		c.Flash("detail " + key + ": not in this build yet")
		return
	}
	v.o.Detail(c, t, key)
}

// toggle is `+`: the row joins the end of the watch list, or leaves it.
func (v *View) toggle(c shell.Ctx, t stemd.Target, key string) {
	list := v.o.List()
	if i := slices.Index(list, t); i >= 0 {
		v.o.SetList(slices.Delete(list, i, i+1))
		c.Flash("removed " + key + " from the watch list")
	} else if len(list) >= MaxWatch {
		c.Flash("the watch list is full (" + strconv.Itoa(MaxWatch) + "): + on a ★ row removes it")
		return
	} else {
		v.o.SetList(append(list, t))
		c.Flash("added " + key + " to the watch list")
	}
	v.refill()
}

// View is the two-up with the picker on its watch side.
func (v *View) View(w, h int) string { return v.o.Draw(w, h, Title, v.Body) }

// matcher finds the filter's text in a cell, as table.ParseFilter reads it. An inverted filter
// marks nothing.
func matcher(text string) *regexp.Regexp {
	if text == "" || strings.HasPrefix(text, "!") {
		return nil
	}
	re, err := regexp.Compile("(?i)" + text)
	if err != nil {
		re = regexp.MustCompile("(?i)" + regexp.QuoteMeta(text))
	}
	return re
}

func (v *View) mark(s string, re *regexp.Regexp) string {
	if re == nil {
		return s
	}
	// Only the cell's text is matched, not its padding.
	body := strings.TrimRight(s, " ")
	var b strings.Builder
	last := 0
	for _, m := range re.FindAllStringIndex(body, -1) {
		if m[0] == m[1] {
			continue
		}
		b.WriteString(body[last:m[0]])
		b.WriteString(v.paint.Paint(filterRole, body[m[0]:m[1]]))
		last = m[1]
	}
	b.WriteString(s[last:])
	return b.String()
}

type column struct {
	i, w int
}

// columnsFor picks the columns that fit w cells after the two of the ★: session takes the rest.
func columnsFor(w int) []column {
	cols := []column{{colState, 13}, {colSession, 0}, {colHost, 11}}
	if w >= 68 {
		cols = append(cols, column{colAsks, 4}, column{colCtx, 4}, column{colAge, 4})
	}
	if w >= 90 {
		cols = append(cols, column{colProject, 16})
	}
	used := 2 + len(cols) - 1
	for _, c := range cols {
		used += c.w
	}
	cols[1].w = max(min(w-used, 40), 8)
	return cols
}

// line is one row, w cells at most.
func (v *View) line(r table.Row, cols []column, w int, selected bool, re *regexp.Regexp) string {
	star := "  "
	if v.inWL[r.Key] {
		star = "★ "
	}
	cur, on := v.o.Work()
	on = on && cur == v.rows[r.Key].Target
	plain, marked := star, star
	for n, c := range cols {
		text := r.Cells[c.i]
		if c.i == colSession && on {
			// The mark stays whole: in the session column, or else in place of what follows it.
			if table.Width(text)+2+table.Width(onWork) > c.w {
				text = table.Truncate(text, max(w-table.Width(plain)-1-table.Width(onWork)-2, 4))
				plain += " " + text + "  " + onWork
				marked += " " + v.mark(text, re) + "  " + v.paint.Paint(table.RoleDim, onWork)
				break
			}
			cell := table.Pad(text+"  "+onWork, c.w)
			plain += " " + cell
			marked += " " + strings.Replace(v.mark(cell, re), onWork, v.paint.Paint(table.RoleDim, onWork), 1)
			continue
		}
		cell := table.Pad(text, c.w)
		if n > 0 {
			plain += " "
			marked += " "
		}
		plain += cell
		switch {
		case c.i == colState && (re == nil || !re.MatchString(cell)):
			cell = fleet.PaintState(v.paint, cell) // its glyph coloured, as spike screen 7 draws it
		case c.i == colState || c.i == colSession || c.i == colHost || c.i == colProject:
			cell = v.mark(cell, re)
		}
		marked += cell
	}
	if selected {
		return v.paint.Paint(table.RoleSelection, table.Pad(plain, w))
	}
	if table.Width(plain) > w {
		return table.Truncate(plain, w)
	}
	return marked
}

// hiddenRows says how many rows are above and below those drawn, "" when all are.
func hiddenRows(up, down int) string {
	switch {
	case up > 0 && down > 0:
		return "↑ " + strconv.Itoa(up) + " · ↓ " + strconv.Itoa(down) + " more"
	case up > 0:
		return "↑ " + strconv.Itoa(up) + " more"
	case down > 0:
		return "↓ " + strconv.Itoa(down) + " more"
	}
	return ""
}

// Body draws the picker inside its box.
func (v *View) Body(w, h int) []string {
	if w <= 0 || h <= 0 {
		return nil
	}
	input := "filter: " + table.Clean(v.text) + "▏"
	if v.text == "" && !v.slash {
		input = "filter: none"
	}
	var notes []string // what hides rows comes first: the end is what a narrow box cuts
	if host := v.tab.Host(); host != "" {
		notes = append(notes, "host "+table.Clean(host))
	}
	if v.all {
		notes = append(notes, "all sessions")
	}
	switch {
	case v.text != "" && !v.slash: // the prompt line shows the filter now, not the footer
		notes = append(notes, "enter picks · esc clears")
	case v.text != "":
	case v.slash:
		notes = append(notes, "type a name")
	default: // some letters are verbs here, so the way in is /
		notes = append(notes, "/ to type a name")
	}
	if len(notes) > 0 {
		input += "  " + strings.Join(notes, " · ")
	}
	cols := columnsFor(w)
	head := "  "
	for n, c := range cols {
		if n > 0 {
			head += " "
		}
		head += table.Pad(strings.ToUpper(fleet.Columns()[c.i].Title), c.w)
	}

	var lines []string
	cur := 0
	re := matcher(v.text)
	rows := v.tab.Visible()
	at := make([]int, len(rows)) // each row's line
	for n, r := range rows {
		if n > 0 && v.inWL[rows[n-1].Key] && !v.inWL[r.Key] {
			lines = append(lines, v.paint.Paint(table.RoleDim, table.Truncate("  other sessions", w)))
		}
		if n == v.tab.Cursor() {
			cur = len(lines)
		}
		at[n] = len(lines)
		lines = append(lines, v.line(r, cols, w, n == v.tab.Cursor(), re))
	}
	missing, need := fleet.UnreadLine(v.fed, v.live, v.tab.Host(), w), min(len(lines), 3)
	if len(lines) == 0 {
		need = 1
		e := fleet.NoSessions(v.unread, v.why, v.hidden)
		if missing != "" && v.tab.Host() != "" && v.tab.Total() > 0 && !v.tab.Filter().Active() {
			e.What = fleet.NoneKnown
		}
		for _, l := range v.tab.EmptyLines(e, max(w-2, 0), 2, v.paint) {
			lines = append(lines, "  "+l)
		}
	}
	const top = 2 // the filter line and the headings
	room := max(h-top, 0)
	if room <= need { // few rows: they matter more than the line
		missing = ""
	}
	if missing != "" {
		room--
	}
	v.page = max(room-1, 1)
	off := max(min(cur-room+1, len(lines)-room), 0)
	up, down := 0, 0
	for _, y := range at {
		if y < off {
			up++
		} else if y >= off+room {
			down++
		}
	}
	filter := table.Truncate(input, w)
	if mark := hiddenRows(up, down); mark != "" {
		if left := w - table.Width(mark); left >= 22 {
			filter = table.Pad(table.Truncate(input, left-2), left) + v.paint.Paint(table.RoleDim, mark)
		}
	}
	out := []string{filter}
	if missing != "" {
		out = append(out, v.paint.Paint("warning", missing))
	}
	out = append(out, v.paint.Paint(table.RoleHeader, table.Truncate(strings.TrimRight(head, " "), w)))
	out = append(out, lines[off:min(off+room, len(lines))]...)
	return out[:min(len(out), h)]
}
