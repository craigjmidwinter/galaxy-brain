package asks

import (
	"fmt"
	"strconv"
	"strings"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/opener"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// Options configure the view. The zero value is the production setting.
type Options struct {
	Now     func() time.Time
	Opener  opener.Opener
	Painter table.Painter // nil: the default skin
}

const (
	wide        = 140 // from this width the selected item is drawn on the right
	detailWidth = 56
)

// The columns, in the order of a row's cells.
const (
	colID = iota
	colKind
	colSession
	colProject
	colHost
	colSummary
	colAge
	colSnoozed
	colCount
)

// A `:asks` view is made after the data arrived, so the last of it is kept. It is touched by the
// UI's goroutine only.
var latest *Data

// Seed records d as the latest data. The loader's caller sends d to the shell too.
func Seed(d Data) { latest = &d }

func init() { shell.RegisterEnv("asks", []string{"a"}, Factory(Options{})) }

// Factory makes the view for `:asks`, which takes no argument.
func Factory(o Options) shell.EnvFactory {
	return func(env shell.Env, arg string) (shell.View, error) {
		if arg != "" {
			return nil, fmt.Errorf("takes no argument")
		}
		o := o
		o.Painter = env.Painter
		v := New(o)
		if latest != nil {
			v.Update(*latest)
		}
		return v, nil
	}
}

// View is the asks list.
type View struct {
	now    func() time.Time
	open   opener.Opener
	paint  table.Painter
	tab    *table.Table
	items  map[string]item
	closed [][3]string
	needs  string

	loaded                  bool
	noAsks, noBoard, noDone string // why a read failed

	has [colCount]bool // the columns that have had a value since the view opened
}

// New makes an empty view; a Data message fills it.
func New(o Options) *View {
	v := &View{now: o.Now, open: o.Opener, items: map[string]item{}, needs: NeedsReadOnly, paint: o.Painter}
	if v.now == nil {
		v.now = time.Now
	}
	if v.paint == nil {
		v.paint = shell.DefaultSkin()
	}
	t, err := table.New([]table.Column{
		{Title: "Id", Letter: 'I', Width: 15},
		{Title: "Kind", Letter: 'K', Width: 14},
		{Title: "Session", Letter: 'S', Min: 14, Flex: 1, Match: true},
		{Title: "Project", Letter: 'P', Min: 12, Flex: 1, Match: true},
		{Title: "Host", Letter: 'H', Width: 12, Host: true, Match: true},
		{Title: "Summary", Letter: 'M', Min: 10, Flex: 9},
		{Title: "Age", Letter: 'A', Width: 4, Less: func(a, b string) bool { return ageSeconds(a) < ageSeconds(b) }},
		{Title: "Snoozed", Letter: 'Z', Width: 8},
	})
	if err != nil {
		panic(err) // the columns are constants
	}
	t.SetHostDigits(false) // 1 to 9 answer here (PRODUCT L2)
	t.SetLeftOut(v.leftOut)
	t.SetEmpty(table.Empty{What: "open asks", Hint: "a new one appears here by itself"})
	v.tab = t
	return v
}

// leftOut says which columns a list w cells wide goes without, so that the question can be read:
// those with no room, and those in which no row has had a value.
func (v *View) leftOut(col, w int) bool {
	from := 0
	switch col {
	case colSession, colSummary, colAge:
		return false
	case colKind, colSnoozed:
		from = 80
	case colHost:
		from = 100
	case colID:
		from = 120
	case colProject:
		from = 140
	}
	return w < from || !v.has[col]
}

var _ shell.HelpNoter = (*View)(nil)

// HelpNotes are the lines `?` adds under the list's keys.
func (v *View) HelpNotes() []string {
	return []string{"Columns with no room or no value: sort by one to show it"}
}

// Table is the list (shell.Tabular).
func (v *View) Table() *table.Table { return v.tab }

// Init does nothing: data arrives as messages.
func (v *View) Init() {}

// Title names the view in `?`.
func (v *View) Title() string { return "asks" }

// Crumb names it in the breadcrumbs.
func (v *View) Crumb() string { return "asks" }

// Count is shell.Counter. The header counts asks only, so a list with board rows has another word.
func (v *View) Count() (string, int, bool) {
	what := "open asks"
	for _, it := range v.items {
		if it.pin || it.decision {
			what = "open items"
		}
	}
	return what, 0, v.loaded && v.noAsks == "" && v.noBoard == ""
}

// Update takes Data.
func (v *View) Update(msg any) {
	d, ok := msg.(Data)
	if !ok {
		return
	}
	v.loaded = true
	v.needs = d.Needs
	if v.needs == "" {
		v.needs = NeedsReadOnly
	}
	v.noAsks = failure(d.RequestsErr, d.Asks == nil || bool(d.Asks.Available))
	v.noBoard = failure(d.BoardErr, bool(d.Board.Available))
	v.noDone = failure(d.DecidErr, bool(d.Decided.Available))
	if v.noAsks != "" {
		d.Requests.Requests, d.Asks = nil, nil
	}
	if v.noBoard != "" {
		d.Board.Board = nil
	}
	now := v.now()
	v.closed = nil
	if v.noDone == "" {
		v.closed = closedLines(d, now)
	}
	v.items = map[string]item{}
	var rows []table.Row
	for _, it := range items(d) {
		v.items[it.key] = it
		id, kind, snz := it.id, it.kind, ""
		if it.pin {
			id = "board"
		}
		if it.decision {
			kind = "board decision"
		}
		if it.snoozed {
			snz = "⏸"
		}
		cells := []string{
			id, dash(kind), dash(it.session), dash(it.project), dash(it.host), it.summary(), age(now, it.opened), snz,
		}
		for i, c := range cells {
			v.has[i] = v.has[i] || c != "" && c != "-"
		}
		rows = append(rows, table.Row{Key: it.key, Cells: cells})
	}
	v.tab.SetRows(rows)
}

func dash(s string) string {
	if s == "" {
		return "-"
	}
	return s
}

func age(now, then time.Time) string {
	if then.IsZero() {
		return "-"
	}
	d := now.Sub(then)
	switch {
	case d < time.Minute:
		return strconv.Itoa(max(int(d.Seconds()), 0)) + "s"
	case d < time.Hour:
		return strconv.Itoa(int(d.Minutes())) + "m"
	case d < 48*time.Hour:
		return strconv.Itoa(int(d.Hours())) + "h"
	}
	return strconv.Itoa(int(d.Hours()/24)) + "d"
}

// ageSeconds orders the age column; "-" sorts last.
func ageSeconds(s string) int {
	units := map[byte]int{'s': 1, 'm': 60, 'h': 3600, 'd': 86400}
	if len(s) > 1 {
		if n, err := strconv.Atoi(s[:len(s)-1]); err == nil {
			return n * units[s[len(s)-1]]
		}
	}
	return 1 << 40
}

func (v *View) selected() (item, bool) {
	r, ok := v.tab.Selected()
	if !ok {
		return item{}, false
	}
	it, ok := v.items[r.Key]
	return it, ok
}

// Keys is the view's key table.
func (v *View) Keys() []shell.Key {
	it, ok := v.selected()
	detail := func(c shell.Ctx) {
		if it, ok := v.selected(); ok {
			c.Push(&detailView{v: v, key: it.key, id: it.id})
		} else {
			c.Flash("nothing selected")
		}
	}
	keys := []shell.Key{
		{Chord: "enter", Label: "detail", Hint: 1, Do: detail},
		{Chord: "d", Label: "detail", Do: detail},
	}
	return append(keys, v.itemKeys(it, ok)...)
}

// itemKeys are the keys on one item, shared with its detail view. The write keys are listed with
// why they do nothing; there are none for what the eye never answers.
func (v *View) itemKeys(it item, ok bool) []shell.Key {
	keys := []shell.Key{
		{Chord: "o", Label: "open image", Do: func(c shell.Ctx) { v.openImage(c, it, ok) }},
		{Chord: "w", Label: "watch", Help: "show its session in the right panel", Hint: 2, Do: func(c shell.Ctx) { toAsker(c, it, ok, "watch") }},
		{Chord: "s", Label: "send", Needs: v.needs},
	}
	if !ok || it.pin || it.decision {
		return keys
	}
	answer := func(chord, label string) {
		keys = append(keys, shell.Key{Chord: chord, Label: label, Needs: v.needs})
	}
	switch it.kind {
	case "choose":
		for i := range min(len(it.options), 9) {
			n := strconv.Itoa(i + 1)
			answer(n, "answer "+n)
		}
		answer("x", "free text")
	case "answer":
		answer("x", "free text")
	case "approve":
		answer("y", "approve")
		answer("n", "deny")
	case "live-control":
		answer("y", "grant")
		answer("n", "deny")
	}
	return keys
}

// toAsker runs `:focus` or `:watch` on the session that asked.
func toAsker(c shell.Ctx, it item, ok bool, verb string) {
	switch {
	case !ok && it.id != "":
		c.Flash(it.id + " is not listed now")
	case !ok:
		c.Flash("nothing selected")
	case it.pin || it.session == "":
		c.Flash(it.id + " (board): no asking session")
	default:
		target := it.session
		if it.host != "" {
			target += "@" + it.host
		}
		panel, watch := shell.PanelsOf(c)
		if verb == "watch" {
			panel = watch
		}
		c.Flash(it.session + " is in the " + panel + " panel") // what the command itself says replaces this
		c.Jump(verb + " " + target)
	}
}

func (v *View) openImage(c shell.Ctx, it item, ok bool) {
	labels, urls := it.images()
	if !ok || len(urls) == 0 {
		c.Flash(strings.TrimSpace(it.id + " no image to open"))
		return
	}
	cv := &confirmView{v: v, id: it.id}
	refused := opener.ErrNotWeb
	for i, u := range urls {
		if _, err := opener.Check(u); err == nil {
			cv.labels, cv.urls = append(cv.labels, labels[i]), append(cv.urls, u)
		} else {
			refused = err
		}
	}
	if len(cv.urls) == 0 {
		c.Flash(refused.Error())
		return
	}
	c.Push(cv)
}

// View draws the list, what was closed today, and, when wide, the selected item on the right.
func (v *View) View(w, h int) string {
	left, right := w, 0
	if w >= wide {
		right = detailWidth
		left = w - right - 3
	}
	list := v.list(left, h)
	if right == 0 {
		return strings.Join(list, "\n")
	}
	var side []string
	if it, ok := v.selected(); ok {
		side = v.detail(it, right)
	}
	if len(side) > h {
		side = append(side[:h-1], v.paint.Paint("dim", "… ↵ for the rest"))
	}
	out := make([]string, h)
	for i := range out {
		l, r := "", ""
		if i < len(list) {
			l = list[i]
		}
		if i < len(side) {
			r = side[i]
		}
		l += strings.Repeat(" ", max(left-table.Width(l), 0))
		out[i] = strings.TrimRight(l+" "+v.paint.Paint("dim", "│")+" "+r, " ")
	}
	return strings.Join(out, "\n")
}

// failRole is error for a read that failed, dim for a route the door does not have.
func failRole(why string) string {
	if why == notServed {
		return "dim"
	}
	return "error"
}

//eye:draws list
func (v *View) list(w, h int) []string {
	var top []string
	if !v.loaded {
		return []string{v.paint.Paint("dim", "waiting for stemd")}
	}
	if v.noAsks != "" {
		top = append(top, v.paint.Paint(failRole(v.noAsks), table.Truncate("asks unavailable: "+v.noAsks, w)))
	}
	if v.noBoard != "" {
		top = append(top, v.paint.Paint(failRole(v.noBoard), table.Truncate("board unavailable: "+v.noBoard, w)))
	}
	var bottom []string
	if v.noDone != "" {
		bottom = []string{"", v.paint.Paint(failRole(v.noDone), table.Truncate("closed today unavailable: "+v.noDone, w))}
	} else {
		f := v.tab.Filter()
		for _, c := range v.closed {
			if f.Match(c[0], c[1], c[2]) {
				line := table.Pad(c[0], 14) + " " + table.Pad(c[1], max(w-56, 10)) + " " + c[2]
				bottom = append(bottom, v.paint.Paint("dim", table.Truncate(line, w)))
			}
		}
		if len(bottom) > 0 {
			bottom = append([]string{"", v.paint.Paint("dim", "closed today")}, bottom...)
		}
	}
	if limit := max(h/3, 3); len(bottom) > limit {
		bottom = bottom[:limit]
	}
	// An unread list is never drawn as an empty one.
	if v.noAsks == "" || v.tab.Len() > 0 {
		if room := h - len(top) - len(bottom); room > 0 {
			top = append(top, strings.Split(v.tab.Render(w, room, v.paint), "\n")...)
		}
	}
	return append(top, bottom...)
}

// detail is the selected item in full, wrapped to w.
//
//eye:draws detail
func (v *View) detail(it item, w int) []string {
	var out []string
	add := func(s string) { out = append(out, wrap(s, w)...) }
	when := "?"
	if !it.opened.IsZero() {
		when = it.opened.UTC().Format("2006-01-02 15:04Z") + " (" + age(v.now(), it.opened) + " ago)"
	}
	if it.pin {
		add(it.id + "  board " + it.kind)
		add("pinned by " + dash(it.session) + ", " + when)
	} else {
		kind := it.kind
		if it.decision {
			kind = "board decision (" + it.kind + ")"
		}
		add(strings.TrimSpace(it.id + "  " + kind))
		from := "from " + dash(it.session) + " (" + dash(it.project) + ")"
		if it.host != "" {
			from += " on " + it.host
		}
		add(from)
		add("asked " + when)
	}
	add("")
	for _, l := range it.text {
		add(l)
	}
	if it.image != "" {
		add(imageLine(it.image))
	}
	add("")
	options := func() {
		for i, o := range it.options {
			add(strconv.Itoa(i+1) + ". " + o)
			if it.optImages[i] != "" {
				add("   " + imageLine(it.optImages[i]))
			}
		}
	}
	switch {
	case it.pin:
		add("read only: board pins are never answered")
	case it.decision:
		options()
		add("answered on the board's own surface until it becomes an ask")
	case it.bare:
		add("kind and options are not served by the live pin: answer it elsewhere")
	case it.kind == "choose":
		options()
	case it.kind == "answer":
		add("free text")
	case it.kind == "approve":
		add("approve / deny")
	case it.kind == "live-control":
		add("target: " + dash(it.target))
		add("action: " + dash(it.action))
		add("grant / deny")
	case it.kind == "enter-secret":
		add("secret: " + dash(it.secret))
		if it.secretAt != "" {
			add("sink: " + it.secretAt)
		}
		add("the value is entered at its own sink, never here")
	default:
		add("unknown kind: not answerable here")
	}
	if it.answerable() {
		add("cannot be answered here (" + v.needs + ")")
	}
	return out
}

// wrap breaks one sanitised line into lines of at most w cells, at a space when there is one.
func wrap(s string, w int) []string {
	var out []string
	for table.Width(s) > w {
		cut, space, used := 0, 0, 0
		for i, r := range s {
			rw := table.Width(string(r))
			if used+rw > w {
				break
			}
			used += rw
			cut = i + len(string(r))
			if r == ' ' {
				space = i
			}
		}
		if cut == 0 {
			break
		}
		if space > 0 && cut < len(s) && s[cut] != ' ' {
			cut = space
		}
		out = append(out, strings.TrimRight(s[:cut], " "))
		s = strings.TrimLeft(s[cut:], " ")
	}
	return append(out, s)
}

// detailView is one item, full width and scrollable.
type detailView struct {
	v      *View
	key    string
	id     string
	offset int
}

func (d *detailView) Init()         {}
func (d *detailView) Update(any)    {} // the list under it takes the data
func (d *detailView) Title() string { return "ask" }
func (d *detailView) Crumb() string { return sanitize.Name(d.id) }

func (d *detailView) Keys() []shell.Key {
	it, ok := d.v.items[d.key]
	if !ok {
		it.id = d.id // for what the keys say
	}
	up := func(shell.Ctx) { d.offset = max(d.offset-1, 0) }
	down := func(shell.Ctx) { d.offset++ }
	keys := []shell.Key{
		{Chord: "enter", Label: "focus", Help: "show its session in the left panel", Hint: 1, Do: func(c shell.Ctx) { toAsker(c, it, ok, "focus") }},
		{Chord: "up", Label: "scroll up", Do: up},
		{Chord: "k", Label: "scroll up", Hint: -1, Do: up},
		{Chord: "down", Label: "scroll down", Do: down},
		{Chord: "j", Label: "scroll down", Hint: -1, Do: down},
	}
	return append(keys, d.v.itemKeys(it, ok)...)
}

var _ shell.Footer = (*detailView)(nil)

// Footer says how to leave an item with no session to go to. For any other it is empty, and the shell
// says there which key fills which panel, as over a session's page.
func (d *detailView) Footer(int) string {
	if it, ok := d.v.items[d.key]; ok && !it.pin && it.session != "" {
		return ""
	}
	return "esc: back · ↑↓ scroll"
}

func (d *detailView) View(w, h int) string {
	it, ok := d.v.items[d.key]
	if !ok {
		what, why := "asks", d.v.noAsks
		if strings.HasPrefix(d.key, "pin:") {
			what, why = "board", d.v.noBoard
		}
		if why != "" { // not read is not closed
			return table.Truncate(what+" unavailable: "+why, w)
		}
		return d.id + " is no longer open"
	}
	all := d.v.detail(it, w)
	d.offset = max(min(d.offset, len(all)-h), 0)
	return strings.Join(all[d.offset:min(d.offset+h, len(all))], "\n")
}

// confirmView shows where a link goes before it is opened. Esc (the shell's) leaves it.
type confirmView struct {
	v      *View
	id     string
	labels []string
	urls   []string // checked by opener.Check, taken when `o` was pressed
	at     int
}

func (c *confirmView) Init()         {}
func (c *confirmView) Update(any)    {}
func (c *confirmView) Title() string { return "open" }
func (c *confirmView) Crumb() string { return "open" }

func (c *confirmView) Keys() []shell.Key {
	keys := []shell.Key{{Chord: "enter", Label: "open", Do: func(x shell.Ctx) {
		if err := c.v.open.Open(c.urls[c.at]); err != nil {
			x.Flash(sanitize.Line(err.Error()))
		} else {
			x.Flash("opening in the browser")
		}
		x.Pop()
	}}}
	if len(c.urls) > 1 {
		keys = append(keys, shell.Key{Chord: "tab", Label: "next image", Do: func(shell.Ctx) {
			c.at = (c.at + 1) % len(c.urls)
		}})
	}
	return keys
}

func (c *confirmView) View(w, h int) string {
	u, err := opener.Check(c.urls[c.at])
	if err != nil {
		return opener.ErrNotWeb.Error()
	}
	out := []string{c.id + "  " + c.labels[c.at] + " image", ""}
	out = append(out, wrap("open "+sanitize.Line(opener.Display(u))+" in the browser? ↵ open · esc", w)...)
	return strings.Join(out[:min(len(out), h)], "\n")
}
