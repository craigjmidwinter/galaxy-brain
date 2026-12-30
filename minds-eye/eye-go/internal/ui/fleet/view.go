package fleet

import (
	"math"
	"slices"
	"sort"
	"strconv"
	"strings"
	"unicode/utf8"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// CompactUnder is the height under which the view draws the compact form, a line or more per host
// (decision: RO-01, spike screen 6).
const CompactUnder = 12

// projectFrom is the width from which the project column is drawn. The filter reads it at any width.
const projectFrom = 100

const (
	// noIndexLine is for `eye-go fleet`; noIndexNote says the same to a reader of the list.
	noIndexLine = "fleet: partial (no /api/sessions-index)"
	noIndexNote = "note: ended sessions may not be listed"
	readOnly    = "read-only build"
)

// Actions are the row verbs that leave the view. The two-up (RO-04) and session detail (RO-13)
// supply them; key is the row's "host/session", for messages.
type Actions interface {
	Focus(c shell.Ctx, t stemd.Target, key string)
	Watch(c shell.Ctx, t stemd.Target, key string)
	Detail(c shell.Ctx, t stemd.Target, key string)
}

// notYet is what the verbs do until a story supplies Actions.
type notYet struct{}

func (notYet) Focus(c shell.Ctx, _ stemd.Target, key string) {
	c.Flash("focus " + key + ": the two-up is not in this build yet")
}
func (notYet) Watch(c shell.Ctx, _ stemd.Target, key string) {
	c.Flash("watch " + key + ": the mirror is not in this build yet")
}
func (notYet) Detail(c shell.Ctx, _ stemd.Target, key string) {
	c.Flash("detail " + key + ": not in this build yet")
}

// Options make a View.
type Options struct {
	Actions Actions       // nil: the verbs say what is missing
	Painter table.Painter // nil: the default skin
	Host    string        // show this host only (`:host <name>`), sanitised
}

// View is the fleet view: a shell.View and shell.Tabular.
type View struct {
	acts    Actions
	paint   table.Painter
	only    string
	data    Data
	loaded  bool
	why     string      // why the last read failed
	hidden  []table.Row // what the defaults keep out
	away    bool        // the keyboard is elsewhere
	rows    []session
	byKey   map[string]session
	tab     *table.Table
	all     bool
	flat    bool
	offset  int
	osOf    map[string]string // host -> OS, when not Linux
	noWayIn map[string]string // host -> why the eye cannot mirror it
	cut     map[string]bool   // the hosts stemd could not read -> its bearer is withheld
	live    map[string]bool   // the hosts with a live row in the list

	// Whether any row has had a value in these columns since the view opened.
	hasCtx, hasProject bool
}

var columns = []table.Column{
	{Title: "state", Letter: 'S', Width: 14, Match: true, Less: stateLess},
	{Title: "session", Letter: 'N', Min: 16, Flex: 2, Match: true},
	{Title: "host", Letter: 'H', Width: 12, Host: true, Match: true},
	{Title: "asks", Letter: 'K', Width: 5},
	{Title: "ctx", Letter: 'C', Width: 5, Less: ctxLess},
	{Title: "age", Letter: 'A', Width: 5, Less: ageLess},
	{Title: "project", Letter: 'P', Min: 10, Flex: 1, Match: true},
}

const (
	colState = iota
	colSession
	colHost
	colAsks
	colCtx
	colAge
	colProject
)

// stateRank puts "needs you" first under shift+S.
func stateRank(s string) int {
	for i, p := range []string{stateNeedsYou, stateWedged, stateLimit, "◐", "● working", "● waiting", stateUnknown, stateSnoozed, stateNotRead, stateNotLive} {
		if strings.HasPrefix(s, p) {
			return i
		}
	}
	return math.MaxInt
}

func stateLess(a, b string) bool { return stateRank(a) < stateRank(b) }

// amount reads "212k", "9", "45s", "3h"; "-" is after everything.
func amount(s string, units map[byte]float64) float64 {
	if s == "" || s == "-" {
		return math.Inf(1)
	}
	mult := 1.0
	if m, ok := units[s[len(s)-1]]; ok {
		s, mult = s[:len(s)-1], m
	}
	n, err := strconv.ParseFloat(s, 64)
	if err != nil {
		return math.Inf(1)
	}
	return n * mult
}

func ctxLess(a, b string) bool {
	u := map[byte]float64{'k': 1000}
	return amount(a, u) < amount(b, u)
}

// ctxLastLess is ctxLess with "-" (not served) after every number in both directions: the table
// sorts descending by calling Less(b, a), so desc says which way it is asked (LEAD-AMENDMENTS,
// RO-01: shift+C sorts with "-" last).
func ctxLastLess(desc func() bool) func(a, b string) bool {
	u := map[byte]float64{'k': 1000}
	return func(a, b string) bool {
		x, y := amount(a, u), amount(b, u)
		if mx, my := math.IsInf(x, 1), math.IsInf(y, 1); mx != my {
			return mx == desc()
		}
		return x < y
	}
}

func ageLess(a, b string) bool {
	u := map[byte]float64{'s': 1, 'm': 60, 'h': 3600, 'd': 86400}
	return amount(a, u) < amount(b, u)
}

// New makes an empty view; it fills from Data messages.
func New(o Options) *View {
	v := &View{acts: o.Actions, paint: o.Painter, only: o.Host}
	if v.acts == nil {
		v.acts = notYet{}
	}
	if v.paint == nil {
		v.paint = shell.DefaultSkin()
	}
	v.tab = v.newTable()
	return v
}

func (v *View) newTable() *table.Table {
	cols := append([]table.Column(nil), columns...)
	cols[colCtx].Less = ctxLastLess(func() bool { _, desc := v.tab.SortState(); return desc })
	t, err := table.New(cols)
	if err != nil {
		panic(err) // the columns are constants
	}
	return t
}

// Init does nothing: the data arrives by message.
func (v *View) Init() {}

// Title and Crumb name the view.
func (v *View) Title() string { return v.Crumb() }

// Crumb is "fleet", or "host <name>".
func (v *View) Crumb() string {
	if v.only != "" {
		return "host " + v.only
	}
	return "fleet"
}

// Table is the live table the shell sorts, filters and moves in.
func (v *View) Table() *table.Table { return v.tab }

// Count is shell.Counter. A fleet that was read in part has no count, nor has an unreachable host
// with no row of its own.
func (v *View) Count() (string, int, bool) {
	d := v.data
	ok := d.Fleet != nil && d.Federation != nil && (d.Index != nil || d.NoIndex)
	if _, no := v.noWayIn[v.only]; v.only != "" && no && v.tab.Total() == 0 {
		ok = false
	}
	return "sessions", v.tab.Passing(v.hidden), ok
}

// Update takes Data and shell.ReadMsg; other messages are ignored.
func (v *View) Update(msg any) {
	if m, ok := msg.(shell.ReadMsg); ok {
		v.why = m.Fleet
		return
	}
	d, ok := msg.(Data)
	if !ok {
		return
	}
	v.data.merge(d)
	v.loaded = true
	v.osOf = map[string]string{}
	v.noWayIn, v.cut = unreachable(v.data.Federation)
	if f := v.data.Federation; f != nil {
		for _, r := range f.Runners {
			if os := sanitize.Name(r.OS); os != "" && os != "linux" {
				v.osOf[sanitize.Name(r.Runner)] = os
			}
		}
	}
	v.refill()
}

// refill puts the rows the toggles allow into the table.
func (v *View) refill() {
	v.rows = v.rows[:0]
	v.byKey = map[string]session{}
	v.hidden = nil
	v.live = map[string]bool{}
	var rows []table.Row
	for _, s := range build(v.data) {
		if _, ok := s.ctx.Get(); ok {
			v.hasCtx = true
		}
		v.hasProject = v.hasProject || s.project != ""
		if v.only != "" && s.host != v.only {
			continue
		}
		if !s.visible(v.all) {
			v.hidden = append(v.hidden, table.Row{Key: s.key, Cells: s.cells()})
			continue
		}
		v.rows = append(v.rows, s)
		v.live[s.host] = v.live[s.host] || s.live
		v.byKey[s.key] = s
		rows = append(rows, table.Row{Key: s.key, Cells: s.cells()})
	}
	v.tab.SetRows(rows)
}

func (s session) cells() []string {
	asks, ctx, age := "-", "-", "-"
	if s.asks > 0 {
		asks = strconv.Itoa(s.asks)
	}
	if n, ok := s.ctx.Get(); ok {
		ctx = strconv.Itoa(n)
		if n >= 1000 {
			ctx = strconv.Itoa(n/1000) + "k"
		}
	}
	if a, ok := s.age.Get(); ok {
		age = span(a)
	}
	return []string{s.state, s.name, s.host, asks, ctx, age, s.project}
}

// Selected is the server's name of the row under the cursor.
func (v *View) Selected() (stemd.Target, string, bool) {
	r, ok := v.tab.Selected()
	if !ok {
		return stemd.Target{}, "", false
	}
	return v.byKey[r.Key].target, r.Key, true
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

var _ shell.HelpNoter = (*View)(nil)

// HelpNotes are the lines `?` adds under the list's keys.
func (v *View) HelpNotes() []string { return Marks() }

// Keys are decision 11's fleet row verbs, then the view's toggles.
func (v *View) Keys() []shell.Key {
	keys := []shell.Key{
		{Chord: "enter", Label: "focus", Help: "show in the left panel", Do: v.verb(v.acts.Focus)},
		{Chord: "w", Label: "watch", Help: "show in the right panel", Do: v.verb(v.acts.Watch)},
		{Chord: "d", Label: "detail", Do: v.verb(v.acts.Detail)},
		{Chord: "l", Label: "transcript", Needs: "not built yet"},
		{Chord: "s", Label: "send", Needs: readOnly},
		{Chord: "t", Label: "attach", Needs: readOnly},
		{Chord: "a", Label: "hidden", Help: "ended and snoozed on/off", Do: func(shell.Ctx) { v.all = !v.all; v.refill() }},
		{Chord: "g", Label: "group", Help: "group by host, or flat", Do: func(shell.Ctx) { v.toggleGroup() }},
	}
	if ReadOnlyBuild {
		// The header drew `<s> send` in a build that has no send at all (LEAD-AMENDMENTS, RO-90).
		keys = slices.DeleteFunc(keys, func(k shell.Key) bool { return k.Chord == "s" })
	}
	return keys
}

// ReadOnlyBuild is set by the readonly build of eye-go (cmd/eye-go/readonly.go): the `s` row verb,
// which no read-only build can ever do, is not listed, so the header has no `<s> send` chip.
var ReadOnlyBuild bool

// toggleGroup flips grouped and flat. A sorted table is drawn flat, so there `g` drops the sort and
// groups again; the table cannot unsort, so it is made anew.
func (v *View) toggleGroup() {
	if letter, _ := v.tab.SortState(); letter == 0 {
		v.flat = !v.flat
		return
	}
	old := v.tab
	sel, ok := old.Selected()
	v.tab = v.newTable()
	v.tab.SetFavourites(old.Favourites())
	v.tab.SetFilter(old.Filter())
	v.tab.SetRows(nil)
	v.refill()
	for i, h := range old.Favourites() {
		if h == old.Host() && i < 9 {
			_ = v.tab.PickHost(i + 1)
		}
	}
	if ok {
		v.tab.Select(sel.Key)
	}
	v.flat = false
}

func (v *View) grouped() bool {
	letter, _ := v.tab.SortState()
	return !v.flat && letter == 0
}

// missing are the hosts whose sessions are not in the list because stemd could not read them.
func (v *View) missing() []string {
	one := v.only
	if one == "" {
		one = v.tab.Host()
	}
	return missingHosts(v.cut, v.live, one)
}

// missingLine names hosts, with the reasons where they fit.
func (v *View) missingLine(hosts []string, w int) string {
	return v.paint.Paint("warning", missingText(hosts, v.noWayIn, w))
}

// View draws the table, or under CompactUnder rows the compact form.
func (v *View) View(w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	var top, foot []string
	if v.data.NoIndex && h > 2 {
		foot = []string{v.paint.Paint(table.RoleDim, table.Truncate(noIndexNote, w))}
	}
	if hosts := v.missing(); len(hosts) > 0 && h-len(foot) > 2 {
		top = append(top, v.missingLine(hosts, w))
	}
	// The note is the last line of the space, away from the rows.
	draw := func(lines []string) string {
		for len(foot) > 0 && len(lines) < h-len(foot) {
			lines = append(lines, "")
		}
		return strings.Join(append(lines, foot...), "\n")
	}
	if h < CompactUnder {
		if v.machines() > h-len(top)-len(foot) {
			foot = nil // a machine's line comes before the note
		}
		return draw(append(top, v.compact(w, h-len(top)-len(foot))...))
	}
	head, lines, at, cur := v.lines(w, v.grouped(), true)
	top = append(top, head)
	body := h - len(top) - len(foot)
	v.offset = window(v.offset, cur, len(lines), body)
	// Keep the selected row's host line in sight when the row is at the top.
	if v.grouped() && v.offset == cur && cur > 0 && body > 1 {
		v.offset--
	}
	end := min(v.offset+max(body, 0), len(lines))
	var up, down offSpace
	for n, r := range v.tab.Visible() {
		switch {
		case at[n] < v.offset:
			up.add(r.Cells[colState])
		case at[n] >= end:
			down.add(r.Cells[colState])
		}
	}
	if up.rows+down.rows > 0 {
		top[len(top)-1] = v.headLine(w, v.grouped(), up, down)
	}
	return draw(append(top, lines[v.offset:end]...))
}

// empty is what the list says when it shows no session.
func (v *View) empty(w, h int) []string {
	e := NoSessions(!v.loaded, v.why, v.hidden)
	unread := (v.only != "" || v.tab.Host() != "") && len(v.missing()) > 0
	if unread && v.tab.Total() > 0 && !v.tab.Filter().Active() { // a host picked with a digit
		e.What = NoneKnown
	}
	if v.only != "" {
		if unread {
			e.None = "no running session known"
		}
		e.None, e.Hint = e.None+" on "+v.only, "esc: back"
	}
	if v.away {
		h = min(h, 1) // the keys would act elsewhere
	}
	return v.tab.EmptyLines(e, w, h, v.paint)
}

// SetAway says that the keyboard is on another panel: an empty list then names no keys.
func (v *View) SetAway(away bool) { v.away = away }

// window scrolls as little as needed to keep line cur among n lines in a space of h.
func window(offset, cur, n, h int) int {
	if h <= 0 {
		return 0
	}
	offset = min(offset, cur)
	offset = max(offset, cur-h+1)
	return max(min(offset, n-h), 0)
}

// blank says that no row has had a value in column i since the view opened: it is left out. One value
// brings it back for good, so that it does not come and go. ASKS is not one: "-" there means none.
func (v *View) blank(i int) bool {
	return v.loaded && (i == colCtx && !v.hasCtx || i == colProject && !v.hasProject)
}

// drawn are the columns shown and their widths. The one the list is sorted by is always shown.
func (v *View) drawn(w int, grouped bool) (cols, widths []int) {
	letter, _ := v.tab.SortState()
	used, flex := 0, 0
	for i, c := range columns {
		if i == colHost && grouped {
			continue
		}
		if letter != c.Letter && (v.blank(i) || i == colProject && w < projectFrom) {
			continue
		}
		cols = append(cols, i)
		wd := c.Width
		if wd == 0 {
			wd = c.Min
			flex += c.Flex
		}
		widths = append(widths, wd)
		used += wd + 1
	}
	spare := w - used + 1
	if grouped {
		spare -= 2
	}
	// No room for all: the context is left out whole, so that the age is not cut.
	if n := slices.Index(cols, colCtx); spare < 0 && n >= 0 && letter != columns[colCtx].Letter {
		cols, widths = slices.Delete(cols, n, n+1), slices.Delete(widths, n, n+1)
		spare += columns[colCtx].Width + 1
	}
	// Spare width goes to the flexible columns, up to a readable limit.
	if spare > 0 && flex > 0 {
		for n, i := range cols {
			if columns[i].Width == 0 {
				widths[n] += min(spare*columns[i].Flex/flex, 24)
			}
		}
	}
	return cols, widths
}

func (v *View) heading(i int) string {
	c := columns[i]
	s := strings.ToUpper(c.Title)
	if !strings.ContainsRune(s, c.Letter) {
		s += "[" + string(c.Letter) + "]"
	}
	if letter, desc := v.tab.SortState(); letter == c.Letter {
		if desc {
			return s + "↓"
		}
		return s + "↑"
	}
	return s
}

// offSpace counts the sessions of the list that are above, or below, the lines drawn.
type offSpace struct{ rows, needs, stuck int }

func (o *offSpace) add(state string) {
	o.rows++
	switch {
	case strings.HasPrefix(state, "!"):
		o.needs++
	case strings.HasPrefix(state, "✕"):
		o.stuck++
	}
}

// text is the count behind its arrow, "" for none: form 0 is in words, 1 has a state's mark for its
// words, 2 is shorter, and 3 leaves the state to the colour.
func (o offSpace) text(arrow string, form int) string {
	if o.rows == 0 {
		return ""
	}
	s := arrow + " " + strconv.Itoa(o.rows) + " more"
	if form >= 2 {
		s = arrow + strconv.Itoa(o.rows)
	}
	switch {
	case o.needs+o.stuck == 0 || form == 3:
		return s
	case form > 0 && o.needs > 0:
		return s + " !"
	case form > 0:
		return s + " ✕"
	case o.needs == 1:
		return s + ", 1 needs you"
	case o.needs > 1:
		return s + ", " + strconv.Itoa(o.needs) + " need you"
	}
	return s + ", " + strconv.Itoa(o.stuck) + " wedged"
}

// moreMark says how many sessions are out of sight, in the longest form that fits room cells, and the
// role to paint it in; "" when none is or no form fits.
func moreMark(up, down offSpace, room int) (text, role string) {
	role = table.RoleDim
	switch {
	case up.needs+down.needs > 0:
		role = "warning"
	case up.stuck+down.stuck > 0:
		role = "error"
	}
	for form, sep := range []string{" · ", " · ", " ", " "} {
		a, b := up.text("↑", form), down.text("↓", form)
		if a != "" && b != "" {
			a += sep
		}
		if text = a + b; table.Width(text) <= room {
			return text, role
		}
	}
	return "", role
}

// headLine draws the headings. The sessions out of sight are counted in the blank part of the session
// column's, so that the count takes no line and no column.
func (v *View) headLine(w int, grouped bool, up, down offSpace) string {
	cols, widths := v.drawn(w, grouped)
	indent := ""
	if grouped {
		indent = "  "
	}
	cells, plain := make([]string, len(cols)), make([]string, len(cols))
	letter, _ := v.tab.SortState()
	more, moreRole := "", ""
	for n, i := range cols {
		role := table.RoleHeader
		if columns[i].Letter == letter {
			role = table.RoleSorted
		}
		title := v.heading(i)
		plain[n] = table.Pad(title, widths[n])
		cells[n] = v.paint.Paint(role, plain[n])
		if i != colSession {
			continue
		}
		room := widths[n] - table.Width(title) - 2
		if more, moreRole = moreMark(up, down, room); more != "" {
			mark := table.Pad(more, room)
			plain[n] = title + "  " + mark
			cells[n] = v.paint.Paint(role, title+"  ") + v.paint.Paint(moreRole, mark)
		}
	}
	head := indent + strings.Join(cells, " ")
	if table.Width(head) > w {
		text := table.Truncate(indent+strings.Join(plain, " "), w)
		if a, b, ok := strings.Cut(text, more); ok && more != "" { // the count keeps its colour
			return v.paint.Paint(table.RoleHeader, a) + v.paint.Paint(moreRole, more) + v.paint.Paint(table.RoleHeader, b)
		}
		head = v.paint.Paint(table.RoleHeader, text)
	}
	return head
}

// lines draws the heading and every row (with the host lines when grouped), and returns the line each
// row is on and the line of the selected row.
func (v *View) lines(w int, grouped, selection bool) (head string, lines []string, at []int, cur int) {
	cols, widths := v.drawn(w, grouped)
	indent := ""
	if grouped {
		indent = "  "
	}
	head = v.headLine(w, grouped, offSpace{}, offSpace{})

	rows := v.tab.Visible()
	if len(rows) == 0 {
		if selection {
			return head, v.empty(w, 2), nil, 0
		}
		msg := "no sessions" // `eye-go fleet` prints it: no keys there
		if v.tab.Filter().Active() || v.tab.Host() != "" {
			msg = "no rows match"
		}
		return head, []string{v.paint.Paint(table.RoleDim, table.Truncate(msg, w))}, nil, 0
	}
	host := "\x00"
	for n, r := range rows {
		s := v.byKey[r.Key]
		if grouped && s.host != host {
			host = s.host
			lines = append(lines, v.hostLine(host, w))
		}
		at = append(at, len(lines))
		parts := make([]string, len(cols))
		for c, i := range cols {
			text := r.Cells[i]
			if i == colSession {
				if s.untracked {
					text += " untracked"
				}
				if _, no := v.noWayIn[s.host]; no {
					text += " (no access)"
				}
			}
			parts[c] = table.Pad(text, widths[c])
		}
		line := strings.TrimRight(table.Truncate(indent+strings.Join(parts, " "), w), " ")
		selected := selection && n == v.tab.Cursor()
		switch {
		case selected:
			cur = len(lines)
			line = v.paint.Paint(table.RoleSelection, table.Pad(line, w))
		case dimmed(s.state):
			// Snoozed, limit-paused or not live: the whole row is dim (spike screen 1).
			line = v.paint.Paint(table.RoleDim, line)
		case strings.HasPrefix(s.state, "!"):
			// It waits for him: the only state that colours its whole row.
			line = v.paint.Paint("warning", line)
		default:
			// The state column is first: paint its cell in its state's role.
			if rest, ok := strings.CutPrefix(line, indent+s.state); ok {
				line = indent + v.paintState(s.state) + rest
			}
		}
		lines = append(lines, line)
	}
	return head, lines, at, cur
}

// dimmed is a state the spike draws dim, row and all: not running for him now, or not known to be. A
// session that runs in an unknown state is not dim.
func dimmed(state string) bool {
	return strings.HasPrefix(state, "⏸") || strings.HasPrefix(state, "○") || strings.HasPrefix(state, stateNotRead)
}

// paintState colours a state as spike screen 1 does: needs you in the warning role, wedged in the
// error role, and the glyph of a live session in the ok role, or the warning role when it has an ask.
func (v *View) paintState(state string) string { return paintState(v.paint, state) }

func paintState(p table.Painter, state string) string {
	switch {
	case strings.HasPrefix(state, "!"):
		return p.Paint("warning", state)
	case strings.HasPrefix(state, "✕"):
		return p.Paint("error", state)
	case strings.HasPrefix(state, "●"):
		return p.Paint("ok", "●") + strings.TrimPrefix(state, "●")
	case strings.HasPrefix(state, "◐"):
		return p.Paint("warning", "◐") + strings.TrimPrefix(state, "◐")
	case dimmed(state):
		return p.Paint(table.RoleDim, state)
	}
	return state
}

// paintGlyph colours a compact item's glyph only, as spike screen 6 does.
func (v *View) paintGlyph(g, rest string) string {
	if g == "✕" {
		return v.paint.Paint("error", g) + rest
	}
	return v.paintState(g) + rest
}

// compactItem is a session in the compact form, as spike screen 6 draws it: its glyph and name, and
// then the wedged time, the open asks or the context figure, whichever comes first.
func compactItem(cells []string) string {
	state := cells[colState]
	glyph, size := utf8.DecodeRuneInString(state)
	item := string(glyph) + " " + cells[colSession]
	asks, _ := strconv.Atoi(cells[colAsks])
	switch {
	case glyph == '✕':
		return item + state[size:]
	case dimmed(state) || glyph == '!':
		return item
	case asks == 1:
		return item + " 1 ask"
	case asks > 1:
		return item + " " + cells[colAsks] + " asks"
	case cells[colCtx] != "-" && cells[colCtx] != "":
		return item + " " + cells[colCtx]
	}
	return item
}

// urgency ranks a row for a place on the compact line: 0 needs him, 1 is wedged or has asks open, 2
// is any other.
func urgency(cells []string) int {
	asks, _ := strconv.Atoi(cells[colAsks])
	switch {
	case strings.HasPrefix(cells[colState], "!"):
		return 0
	case asks > 0 || strings.HasPrefix(cells[colState], "✕"):
		return 1
	}
	return 2
}

// paintItem colours a compact item (whole, or cut short) like its row's state.
func (v *View) paintItem(state, text string) string {
	switch {
	case dimmed(state):
		return v.paint.Paint(table.RoleDim, text)
	case strings.HasPrefix(state, "!"):
		return v.paint.Paint("warning", text)
	}
	for _, g := range []string{"●", "◐", "✕"} {
		if rest, ok := strings.CutPrefix(text, g); ok {
			return v.paintGlyph(g, rest)
		}
	}
	return text
}

func (v *View) hostName(host string) string {
	if host == "" {
		host = "this host"
	}
	if os := v.osOf[host]; os != "" {
		host += " (" + os + ")"
	}
	return host
}

// hostLine is a machine's heading: bold in the terminal's own colour, so that it is read on any palette
// and without colour. Why the eye has no access follows as plain text.
func (v *View) hostLine(host string, w int) string {
	name := table.Truncate(v.hostName(host), w)
	line := v.paint.Paint(table.RoleHeader, name)
	if why, no := v.noWayIn[host]; no {
		line += table.Truncate("  no access: "+why, w-table.Width(name))
	}
	return line
}

// machines is how many machines have a session in the list.
func (v *View) machines() int {
	seen := map[string]bool{}
	for _, r := range v.tab.Visible() {
		seen[v.byKey[r.Key].host] = true
	}
	return len(seen)
}

// compactHost is one host of the compact form.
type compactHost struct {
	host        string
	list        []int // its rows, the urgent first
	order       []int // list's indices in the table's order
	items       []string
	urgent, sel int
	need, n     int // the lines that would hold every item, and the lines it has
}

// compact is a line per host with its sessions inline, each as compactItem draws it, in the table's
// order, which the arrow keys follow. A host whose sessions do not fit goes on under its first line
// while the space has lines to spare. What still does not fit is counted as "+N": those that need him
// are the last to be left out. With more machines than lines the list scrolls, and the sessions of the
// machines out of sight are counted at the right end of a line.
func (v *View) compact(w, h int) []string {
	if h <= 0 {
		return nil
	}
	rows := v.tab.Visible()
	if len(rows) == 0 {
		return v.empty(w, h)
	}
	byHost := map[string][]int{}
	var hosts []string
	for n, r := range rows {
		host := v.byKey[r.Key].host
		if byHost[host] == nil {
			hosts = append(hosts, host)
		}
		byHost[host] = append(byHost[host], n)
	}
	label := 0
	for _, host := range hosts {
		label = max(label, table.Width(v.hostName(host)))
	}
	label = min(label, max(w/3, 8))
	room := w - label - 2

	cur := 0
	all := make([]compactHost, len(hosts))
	for i, host := range hosts {
		// Places go by urgency; what got one is then drawn in the table's order.
		var ranks [3][]int
		for _, n := range byHost[host] {
			u := urgency(rows[n].Cells)
			ranks[u] = append(ranks[u], n)
		}
		c := compactHost{host: host, list: slices.Concat(ranks[0], ranks[1], ranks[2]),
			urgent: len(ranks[0]) + len(ranks[1]), sel: -1, n: 1}
		for k, n := range c.list {
			c.items = append(c.items, compactItem(rows[n].Cells))
			c.order = append(c.order, k)
			if n == v.tab.Cursor() {
				c.sel, cur = k, i
			}
		}
		slices.SortFunc(c.order, func(a, b int) int { return c.list[a] - c.list[b] })
		c.need = min(linesFor(c.items, c.order, 0, room), len(c.items))
		all[i] = c
	}
	// The lines to spare, one each in turn.
	spare := h - len(all)
	for given := true; given && spare > 0; {
		given = false
		for i := range all {
			if spare > 0 && all[i].n < all[i].need {
				all[i].n++
				spare--
				given = true
			}
		}
	}

	// The count is on the last line, or on the first when the last has the cursor.
	markAt, mark, role := -1, "", ""
	if len(all) > h {
		off := window(0, cur, len(all), h)
		var up, down offSpace
		for i, c := range all {
			for _, n := range c.list {
				switch {
				case i < off:
					up.add(rows[n].Cells[colState])
				case i >= off+h:
					down.add(rows[n].Cells[colState])
				}
			}
		}
		if markAt = off + h - 1; markAt == cur {
			markAt = off
		}
		mark, role = moreMark(up, down, room/2)
	}

	var lines []string
	for m, c := range all {
		fit, marked := room, m == markAt && mark != ""
		if marked {
			fit -= table.Width(mark) + 2
		}
		shown := fitItems(c.items, c.order, c.urgent, c.sel, fit, c.n)
		var parts []string
		var widths []int
		hidden := 0
		for _, i := range c.order {
			text := shown[i]
			if text == "" {
				hidden++
				continue
			}
			widths = append(widths, table.Width(text))
			if i == c.sel {
				text = v.paint.Paint(table.RoleSelection, text)
			} else {
				text = v.paintItem(rows[c.list[i]].Cells[colState], text)
			}
			parts = append(parts, text)
		}
		if hidden > 0 {
			more := table.Truncate("+"+strconv.Itoa(hidden), max(fit, 0))
			widths = append(widths, table.Width(more))
			// The cursor's session is not shown: the count carries the cursor.
			if c.sel >= 0 && shown[c.sel] == "" {
				more = v.paint.Paint(table.RoleSelection, more)
			}
			parts = append(parts, more)
		}
		at := wrapAt(widths, fit)
		line := v.paint.Paint(table.RoleHeader, table.Pad(v.hostName(c.host), label)) + "  "
		for k, text := range parts {
			switch {
			case k > 0 && at[k] != at[k-1]:
				lines = append(lines, line)
				line = strings.Repeat(" ", label+2)
			case k > 0:
				line += "  "
			}
			line += text
		}
		if marked {
			gap := w - table.Width(line) - table.Width(mark)
			line += strings.Repeat(" ", max(gap, 2)) + v.paint.Paint(role, mark)
		}
		lines = append(lines, line)
	}
	// Only a list with no line to spare scrolls, and there each host has one line.
	off := window(0, cur, len(lines), h)
	return lines[off:min(off+h, len(lines))]
}

// wrapAt says on which line each item goes, laid in order on lines of room cells, two cells apart.
func wrapAt(widths []int, room int) []int {
	at := make([]int, len(widths))
	line, used := 0, 0
	for i, w := range widths {
		switch {
		case i == 0:
			used = w
		case used+2+w > room:
			line, used = line+1, w
		default:
			used += 2 + w
		}
		at[i] = line
	}
	return at
}

// linesFor is how many lines of room cells hold items, drawn in order ("" is left out), and then a
// count of more cells, if any. An item wider than a line fits in none.
func linesFor(items []string, order []int, more, room int) int {
	var widths []int
	for _, i := range order {
		w := table.Width(items[i])
		if w > room {
			return math.MaxInt
		}
		if w > 0 {
			widths = append(widths, w)
		}
	}
	if more > 0 {
		widths = append(widths, more)
	}
	if len(widths) == 0 {
		return 0
	}
	return wrapAt(widths, room)[len(widths)-1] + 1
}

// fitItems picks what n lines of room cells show of items, the first urgent of which need him; order
// is how they are drawn. It returns the text to draw for each, "" for one that is left out. Names are
// whole, unless not even one fits. An urgent item is never left out while another kind is shown; while
// every urgent one fits, the selected one (sel, or -1) is kept ahead of the rest.
func fitItems(items []string, order []int, urgent, sel, room, n int) []string {
	if linesFor(items, order, 0, room) <= n {
		return items
	}
	more := len("+" + strconv.Itoa(len(items)-1))
	shown := make([]string, len(items))
	some := false
	add := func(i int) bool {
		if shown[i] != "" {
			return true
		}
		shown[i] = items[i]
		if linesFor(shown, order, more, room) > n {
			shown[i] = ""
			return false
		}
		some = true
		return true
	}
	if sel >= 0 && sel < urgent {
		add(sel)
	}
	i := 0
	for i < urgent && add(i) {
		i++
	}
	if i == urgent {
		if sel >= urgent {
			add(sel)
		}
		for i < len(items) && add(i) {
			i++
		}
	}
	if budget := room - 2 - more; !some && budget > 0 {
		first := 0
		if sel >= 0 && (sel < urgent || urgent == 0) {
			first = sel
		}
		shown[first] = table.Truncate(items[first], budget)
	}
	return shown
}

// hosts are the hosts in d, sanitised and sorted: what `:host` accepts.
func hosts(d Data) []string {
	seen := map[string]bool{}
	for _, s := range build(d) {
		seen[s.host] = true
	}
	if d.Federation != nil {
		for _, r := range d.Federation.Runners {
			seen[sanitize.Name(r.Runner)] = true
		}
	}
	var out []string
	for h := range seen {
		if h != "" {
			out = append(out, h)
		}
	}
	sort.Strings(out)
	return out
}
