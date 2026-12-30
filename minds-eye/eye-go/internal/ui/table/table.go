// Package table is the sortable, filterable, live-updating table every list
// in the eye uses (EPIC-eye-core decision 7, story EC-06). It is pure: rows
// in, text out. It knows nothing of keys; the shell maps keys to its methods.
package table

import (
	"fmt"
	"slices"
	"sort"
	"strconv"
	"strings"
	"unicode"
)

// Column describes one column. Every column has a sort letter (an upper-case
// A to Z, pressed with shift), and a table whose columns do not all have one
// cannot be made.
type Column struct {
	Title  string
	Letter rune // the sort letter, 'A'..'Z'
	Width  int  // fixed width in cells, when > 0
	Min    int  // minimum width when not fixed
	Flex   int  // share of the spare width when not fixed
	Host   bool // the host column: the favourite-host digits filter on it
	Match  bool // the `/` filter reads this column (session, host, project, state)
	// Less orders two cells; nil means a case-insensitive comparison that
	// reads a leading number as a number ("9m" < "10m").
	Less func(a, b string) bool
}

// Row is one row. Key is its identity: the selection follows it.
type Row struct {
	Key   string
	Cells []string
}

// Painter colours text by role. The shell's skin is one; Plain is another.
type Painter interface {
	Paint(role, text string) string
}

// Plain paints nothing.
type Plain struct{}

// Paint returns text unchanged.
func (Plain) Paint(_, text string) string { return text }

// Roles the table paints with.
const (
	RoleHeader    = "table.header"
	RoleSorted    = "table.sorted"
	RoleSelection = "selection"
	RoleDim       = "dim"
)

// Table is one live table. The zero value is not usable; call New.
type Table struct {
	cols       []Column
	rows       []Row // as given, in arrival order
	visible    []int // indices into rows, filtered and sorted
	filter     Filter
	sortCol    int // -1: arrival order
	desc       bool
	hostCol    int // -1: none
	hostDigits bool
	favourites []string
	host       string // the picked favourite, "" for all
	selKey     string
	cursor     int // index into visible
	offset     int // first visible row drawn
	empty      Empty
	stateRole  func(string) string   // the first column's role by its text; nil: none
	leftOut    func(col, w int) bool // whether a table w cells wide goes without a column; nil: none
}

// New makes a table. It fails when a column has no sort letter, a letter is
// not A to Z, two columns share one, or two columns claim the host.
func New(cols []Column) (*Table, error) {
	if len(cols) == 0 {
		return nil, fmt.Errorf("table: no columns")
	}
	seen := map[rune]string{}
	t := &Table{cols: append([]Column(nil), cols...), sortCol: -1, hostCol: -1}
	for i, c := range cols {
		if c.Letter == 0 {
			return nil, fmt.Errorf("table: column %q has no sort letter", c.Title)
		}
		if c.Letter < 'A' || c.Letter > 'Z' {
			return nil, fmt.Errorf("table: column %q: sort letter %q is not A to Z", c.Title, c.Letter)
		}
		if other, ok := seen[c.Letter]; ok {
			return nil, fmt.Errorf("table: columns %q and %q share the sort letter %c", other, c.Title, c.Letter)
		}
		seen[c.Letter] = c.Title
		if c.Host {
			if t.hostCol >= 0 {
				return nil, fmt.Errorf("table: two host columns")
			}
			t.hostCol = i
			t.hostDigits = true
		}
	}
	return t, nil
}

// Columns returns the columns.
func (t *Table) Columns() []Column { return append([]Column(nil), t.cols...) }

// SetRows replaces the rows: the live update. The selection stays on the row
// with the same key wherever it moved, and keeps its place on the screen.
func (t *Table) SetRows(rows []Row) {
	t.rows = append(t.rows[:0:0], rows...)
	t.refresh()
}

// SetStateRole colours the first column, which holds the state: role names the skin role of a cell's
// text, "" for none. The selected row keeps the selection's style alone.
func (t *Table) SetStateRole(role func(state string) string) { t.stateRole = role }

// SetLeftOut says which columns a table w cells wide is drawn without. Their sort keys work and the
// filter reads them all the same. The column the table is sorted by is always drawn.
func (t *Table) SetLeftOut(out func(col, w int) bool) { t.leftOut = out }

// drawn are the columns shown in w cells.
func (t *Table) drawn(w int) []int {
	var cols []int
	for i := range t.cols {
		if i == t.sortCol || t.leftOut == nil || !t.leftOut(i, w) {
			cols = append(cols, i)
		}
	}
	return cols
}

// Len is the number of rows shown after the filter and the host pick.
func (t *Table) Len() int { return len(t.visible) }

// Passing is how many of rows the filter and the picked host let through, or the host alone while the
// table has no row at all: EmptyLines counts so too.
func (t *Table) Passing(rows []Row) int {
	n := 0
	for _, r := range rows {
		if t.passes(r) || (len(t.rows) == 0 && t.onHost(r)) {
			n++
		}
	}
	return n
}

// Total is how many rows there are, the filtered-out ones included.
func (t *Table) Total() int { return len(t.rows) }

// Visible returns the rows shown, in order.
func (t *Table) Visible() []Row {
	out := make([]Row, len(t.visible))
	for i, ri := range t.visible {
		out[i] = t.rows[ri]
	}
	return out
}

// SetFilter applies the `/` filter.
func (t *Table) SetFilter(f Filter) {
	t.filter = f
	t.refresh()
}

// Filter returns the filter in force.
func (t *Table) Filter() Filter { return t.filter }

// Sort sorts by the column with this letter, toggling the direction when it
// already sorts by it. It reports false when no column has the letter.
func (t *Table) Sort(letter rune) bool {
	for i, c := range t.cols {
		if c.Letter == letter {
			if t.sortCol == i {
				t.desc = !t.desc
			} else {
				t.sortCol, t.desc = i, false
			}
			t.refresh()
			return true
		}
	}
	return false
}

// SortState returns the sort letter (0 for arrival order) and direction.
func (t *Table) SortState() (letter rune, desc bool) {
	if t.sortCol < 0 {
		return 0, false
	}
	return t.cols[t.sortCol].Letter, t.desc
}

// HostDigits reports whether 0 to 9 pick favourite hosts on this table.
func (t *Table) HostDigits() bool { return t.hostDigits }

// SetHostDigits switches the digits off (as `:asks` does) or back on. They
// can be on only when a column is the host column.
func (t *Table) SetHostDigits(on bool) {
	t.hostDigits = on && t.hostCol >= 0
	if !t.hostDigits && t.host != "" {
		t.host = ""
		t.refresh()
	}
}

// SetFavourites sets the favourite hosts, from state.json hosts.favourites.
func (t *Table) SetFavourites(hosts []string) {
	t.favourites = append([]string(nil), hosts...)
}

// Favourites returns the favourite hosts.
func (t *Table) Favourites() []string { return append([]string(nil), t.favourites...) }

// PickHost applies digit d: 0 shows every host, 1 to 9 the favourite.
func (t *Table) PickHost(d int) error {
	if !t.hostDigits {
		return fmt.Errorf("this table has no host digits")
	}
	switch {
	case d == 0:
		t.host = ""
	case d >= 1 && d <= 9 && d <= len(t.favourites):
		t.host = t.favourites[d-1]
	default:
		return fmt.Errorf("no favourite host %d", d)
	}
	t.refresh()
	return nil
}

// Host is the picked favourite host, "" for all.
func (t *Table) Host() string { return t.host }

// Selected returns the row under the cursor.
func (t *Table) Selected() (Row, bool) {
	if len(t.visible) == 0 {
		return Row{}, false
	}
	return t.rows[t.visible[t.cursor]], true
}

// Select moves the cursor to the row with this key, if it is shown.
func (t *Table) Select(key string) bool {
	for i, ri := range t.visible {
		if t.rows[ri].Key == key {
			t.cursor, t.selKey = i, key
			return true
		}
	}
	return false
}

// Move moves the cursor by delta rows, clamped.
func (t *Table) Move(delta int) {
	if len(t.visible) == 0 {
		return
	}
	t.cursor += delta
	if t.cursor < 0 {
		t.cursor = 0
	}
	if t.cursor >= len(t.visible) {
		t.cursor = len(t.visible) - 1
	}
	t.selKey = t.rows[t.visible[t.cursor]].Key
}

// Cursor is the cursor's index among the shown rows; Offset the first one
// drawn.
func (t *Table) Cursor() int { return t.cursor }

// Offset is the index of the first row drawn.
func (t *Table) Offset() int { return t.offset }

// refresh recomputes the shown rows and puts the cursor back on its row.
func (t *Table) refresh() {
	oldCursor := t.cursor
	t.visible = t.visible[:0]
	for i, r := range t.rows {
		if t.passes(r) {
			t.visible = append(t.visible, i)
		}
	}
	if t.sortCol >= 0 {
		col, less := t.sortCol, t.cols[t.sortCol].Less
		if less == nil {
			less = naturalLess
		}
		sort.SliceStable(t.visible, func(a, b int) bool {
			x, y := cell(t.rows[t.visible[a]], col), cell(t.rows[t.visible[b]], col)
			if t.desc {
				return less(y, x)
			}
			return less(x, y)
		})
	}
	if len(t.visible) == 0 {
		t.cursor, t.offset = 0, 0
		return
	}
	found := false
	for i, ri := range t.visible {
		if t.rows[ri].Key == t.selKey && t.selKey != "" {
			t.cursor, found = i, true
			break
		}
	}
	if !found {
		if t.cursor >= len(t.visible) {
			t.cursor = len(t.visible) - 1
		}
		if t.cursor < 0 {
			t.cursor = 0
		}
		t.selKey = t.rows[t.visible[t.cursor]].Key
	}
	// Keep the selected row where it was on the screen.
	t.offset += t.cursor - oldCursor
	if t.offset < 0 {
		t.offset = 0
	}
	if t.offset > t.cursor {
		t.offset = t.cursor
	}
}

func (t *Table) matchFields(r Row) []string {
	var out []string
	for i, c := range t.cols {
		if c.Match || c.Host {
			out = append(out, cell(r, i))
		}
	}
	if out == nil { // no column is marked: the filter reads them all
		out = append(out, r.Cells...)
	}
	return out
}

func cell(r Row, i int) string {
	if i < len(r.Cells) {
		return r.Cells[i]
	}
	return ""
}

// naturalLess compares case-insensitively, reading a leading number as a
// number.
func naturalLess(a, b string) bool {
	na, ra := leadingNumber(a)
	nb, rb := leadingNumber(b)
	if na >= 0 && nb >= 0 && na != nb {
		return na < nb
	}
	if na >= 0 && nb >= 0 {
		a, b = ra, rb
	}
	return strings.ToLower(a) < strings.ToLower(b)
}

func leadingNumber(s string) (int, string) {
	i := 0
	for i < len(s) && s[i] >= '0' && s[i] <= '9' {
		i++
	}
	if i == 0 || i > 15 {
		return -1, s
	}
	n, _ := strconv.Atoi(s[:i])
	return n, s[i:]
}

// widths lays out the columns cols in w cells, one space between them.
func (t *Table) widths(cols []int, w int) []int {
	ws := make([]int, len(cols))
	used, flex := len(cols)-1, 0
	for n, i := range cols {
		c := t.cols[i]
		if c.Width > 0 {
			ws[n] = c.Width
		} else {
			ws[n] = c.Min
			flex += c.Flex
		}
		used += ws[n]
	}
	spare := w - used
	if spare > 0 && flex > 0 {
		given := 0
		last := -1
		for n, i := range cols {
			c := t.cols[i]
			if c.Width <= 0 && c.Flex > 0 {
				add := spare * c.Flex / flex
				ws[n] += add
				given += add
				last = n
			}
		}
		ws[last] += spare - given
	}
	return ws
}

// title is the heading of column c: its title, with the sort letter shown in
// brackets when the title does not contain it, and the direction arrow when
// the table sorts by it.
func (t *Table) title(i int) string {
	c := t.cols[i]
	s := strings.ToUpper(c.Title)
	if !strings.ContainsRune(s, c.Letter) {
		s += "[" + string(c.Letter) + "]"
	}
	if i == t.sortCol {
		if t.desc {
			s += "↓"
		} else {
			s += "↑"
		}
	}
	return s
}

// scroll moves the offset so that the cursor's row is among the body rows drawn, and returns how many
// rows are then above and below them.
func (t *Table) scroll(body int) (up, down int) {
	if body <= 0 || len(t.visible) == 0 {
		return 0, 0
	}
	if t.cursor < t.offset {
		t.offset = t.cursor
	}
	if t.cursor >= t.offset+body {
		t.offset = t.cursor - body + 1
	}
	if last := len(t.visible) - body; t.offset > last {
		t.offset = last // never leave blank rows below while rows hide above
	}
	if t.offset < 0 {
		t.offset = 0
	}
	return t.offset, max(len(t.visible)-t.offset-body, 0)
}

// moreText counts the rows out of sight in at most room cells, in words or else in short: "" when
// there are none or neither fits.
func moreText(up, down, room int) string {
	for _, form := range []struct{ gap, word, sep string }{{" ", " more", " · "}, {"", "", " "}} {
		var parts []string
		if up > 0 {
			parts = append(parts, "↑"+form.gap+strconv.Itoa(up)+form.word)
		}
		if down > 0 {
			parts = append(parts, "↓"+form.gap+strconv.Itoa(down)+form.word)
		}
		if text := strings.Join(parts, form.sep); Width(text) <= room {
			return text
		}
	}
	return ""
}

// moreAt is the count of the rows out of sight and which of the columns drawn has it in its heading:
// the one with the most blank cells there, so that it takes no line and no column. -1: none.
func (t *Table) moreAt(cols, ws []int, w, up, down int) (at int, text string) {
	at, room := -1, 0
	for n, i := range cols {
		if blank := min(ws[n], w) - Width(t.title(i)) - 2; blank > room {
			at, room = n, blank
		}
		w -= ws[n] + 1
	}
	if text = moreText(up, down, room); text == "" {
		return -1, ""
	}
	return at, text
}

// Render draws the table in w x h cells: the heading, then the rows, the
// selected one painted as the selection. It scrolls to keep the cursor shown.
func (t *Table) Render(w, h int, p Painter) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	if p == nil {
		p = Plain{}
	}
	cols := t.drawn(w)
	ws := t.widths(cols, w)
	body := h - 1
	up, down := t.scroll(body)
	at, more := t.moreAt(cols, ws, w, up, down)
	lines := make([]string, 0, h)
	var head strings.Builder
	left := w
	for n, i := range cols {
		if left <= 0 {
			break
		}
		if n > 0 {
			head.WriteByte(' ')
			left--
		}
		cw := ws[n]
		if cw > left {
			cw = left
		}
		role := RoleHeader
		if i == t.sortCol {
			role = RoleSorted
		}
		if title := t.title(i) + "  "; n == at {
			head.WriteString(p.Paint(role, title))
			head.WriteString(p.Paint(RoleDim, Pad(more, cw-Width(title))))
		} else {
			head.WriteString(p.Paint(role, Pad(t.title(i), cw)))
		}
		left -= cw
	}
	lines = append(lines, head.String())
	if body <= 0 {
		return strings.Join(lines, "\n")
	}
	if len(t.visible) == 0 {
		lines = append(lines, t.EmptyLines(t.empty, w, body, p)...)
		return strings.Join(lines, "\n")
	}
	for i := t.offset; i < len(t.visible) && i < t.offset+body; i++ {
		r := t.rows[t.visible[i]]
		cells := make([]string, len(cols))
		for n, c := range cols {
			cells[n] = Pad(Clean(cell(r, c)), ws[n])
		}
		line := clip(strings.Join(cells, " "), w)
		if i == t.cursor {
			line = p.Paint(RoleSelection, Pad(line, w))
		} else if t.stateRole != nil && slices.Contains(cols, 0) {
			word := strings.TrimRight(cells[0], " ")
			// A table too narrow for the word is left plain.
			if rest, ok := strings.CutPrefix(line, word); ok {
				if role := t.stateRole(cell(r, 0)); role != "" {
					line = p.Paint(role, word) + rest
				}
			}
		}
		lines = append(lines, line)
	}
	return strings.Join(lines, "\n")
}

// clip cuts plain text to w cells without the ellipsis (the cells already
// carry their own) and trims trailing spaces.
func clip(s string, w int) string {
	if Width(s) <= w {
		return strings.TrimRightFunc(s, unicode.IsSpace)
	}
	var b strings.Builder
	used := 0
	for _, r := range s {
		rw := runeWidth(r)
		if used+rw > w {
			break
		}
		b.WriteRune(r)
		used += rw
	}
	return strings.TrimRightFunc(b.String(), unicode.IsSpace)
}
