package mirror

import (
	"strconv"
	"strings"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/vt"
)

// The styles the mirror puts on pane cells. Only attributes and the 16 colours (navtest N11).
var (
	cursorStyle  = vt.Style{Attrs: vt.Reverse | vt.Dim}
	currentMatch = vt.Style{FG: vt.Color{Kind: vt.ColorBasic, Index: 3}, Attrs: vt.Reverse | vt.Bold}
)

// View draws the mirror in a box of w by h: a pushed view, or RO-11's full-terminal mirror.
func (m *Model) View(w, h int) string { return m.Render(w, h) }

// Render is the box: the border with BorderTitle, the header line, the screen. Exactly h lines
// of exactly w cells (fewer when w or h is under the box's 3 by 3).
func (m *Model) Render(w, h int) string {
	return DrawBox(m.paint, m.BorderTitle(), m.Body(max(w-2, 0), max(h-2, 0)), w, h, m.borderRole())
}

func (m *Model) borderRole() string {
	if m.o.Side == Work {
		return "pane.work"
	}
	return "pane.watch"
}

// BorderTitle is the box title: "◉ watching <session> · <state>" on the watch side,
// "<session> (read-only build) · <state>" on the work side.
func (m *Model) BorderTitle() string {
	name := sanitize.Name(m.o.Target.Session)
	if m.o.Target.Host != "" {
		name += "@" + sanitize.Name(m.o.Target.Host)
	}
	if m.o.Side == Work {
		return name + " (read-only build) · " + m.StateLabel()
	}
	return "◉ watching " + name + " · " + m.StateLabel()
}

// StateLabel is decision 6's state: live, polled 1s, reconnecting 12s, gone 14:03:07; before the
// first frame, connecting; after a refusal, closed.
func (m *Model) StateLabel() string {
	now := m.o.Now()
	switch m.state {
	case Live:
		return "live"
	case Polled:
		every := m.o.PollLocal
		if m.remote {
			every = m.o.PollRemote
		}
		return "polled " + interval(every)
	case Reconnecting:
		return "reconnecting " + Age(now.Sub(m.since))
	case Gone:
		return "gone " + m.goneAt.In(now.Location()).Format("15:04:05")
	case Closed:
		return "closed: " + table.Truncate(sanitize.Line(m.closed), 40)
	}
	return "connecting"
}

// interval writes a polling interval: 1s, 0.5s.
func interval(d time.Duration) string {
	if d%time.Second == 0 {
		return strconv.Itoa(int(d/time.Second)) + "s"
	}
	return strconv.FormatFloat(d.Seconds(), 'f', -1, 64) + "s"
}

// Age writes a duration the way the fleet does: 42s, 4m, 3h, 2d. Negative is 0s.
func Age(d time.Duration) string {
	s := int(max(d, 0) / time.Second)
	switch {
	case s < 60:
		return strconv.Itoa(s) + "s"
	case s < 3600:
		return strconv.Itoa(s/60) + "m"
	case s < 86400:
		return strconv.Itoa(s/3600) + "h"
	}
	return strconv.Itoa(s/86400) + "d"
}

// unread is the state of a session no read has told of.
const unread = fleet.Unknown

// headerLine is decision 6's header: host · project · harness · state · age, the state in the
// list's words, and on the right what the mirror is doing (scrollback, search).
func (m *Model) headerLine(w int) string {
	host := sanitize.Name(m.o.Target.Host)
	if m.hasHead && m.header.Host != "" {
		host = sanitize.Name(m.header.Host)
	}
	if host == "" {
		host = "local"
	}
	parts := []string{host}
	state, listed := unread, false
	if m.hasHead {
		if m.header.Project != "" {
			parts = append(parts, sanitize.Name(m.header.Project))
		}
		if m.header.Harness != "" {
			parts = append(parts, sanitize.Name(m.header.Harness))
		}
		switch {
		case m.header.State != "":
			state, listed = m.header.State, true
		case m.header.Class == "dialog":
			state = needsYou
		case m.header.Class == "dead": // the list leaves out a dead pane with no index entry
			state = "✕ pane dead"
		}
	}
	left := strings.Join(parts, " · ") + " · "
	if m.state == Gone { // the state last read no longer holds
		state = "○ gone"
	}
	tail := ""
	// A wedged state has its own time: a second one beside it would differ.
	if m.hasHead && m.state != Gone && !m.header.Active.IsZero() && !strings.HasPrefix(state, "✕ wedged ") {
		tail = " · " + Age(m.o.Now().Sub(m.header.Active))
	}
	right := m.notice()
	room := w
	if right != "" {
		room = w - table.Width(right) - 2
	}
	// It waits for the operator: its own side says so, as the fleet's row does (A10 L1). The class
	// word stays where there is room; where the line has none for the mark, the mark leads.
	if state == needsYou {
		if room < table.Width(needsYou) {
			right, room = "", w
		}
		if m.header.Class == "dialog" {
			state += " (dialog)"
		}
		if table.Width(left+state+tail) > room {
			state = needsYou
		}
		if table.Width(left+state+tail) > room {
			rest := " · " + strings.TrimSuffix(left, " · ") + tail
			out := m.paint.Paint("warning", table.Truncate(needsYou, max(room, 0)))
			if n := room - table.Width(needsYou); n > 0 {
				out += m.paint.Paint("dim", table.Truncate(rest, n))
			}
			return m.rightOf(out, right, room, w)
		}
	}
	// Dim, as the spike draws a box's header line, but for the state in the list's colours.
	full := left + state + tail
	out := m.paint.Paint("dim", table.Truncate(full, max(room, 0)))
	if table.Width(full) <= room {
		word := fleet.PaintState(m.paint, state)
		if state == unread && !listed {
			word = m.paint.Paint("dim", state)
		}
		out = m.paint.Paint("dim", left) + word
		if tail != "" {
			out += m.paint.Paint("dim", tail)
		}
	}
	return m.rightOf(out, right, room, w)
}

// needsYou marks a dialog on its mirror's header line, in the fleet's words.
const needsYou = "! needs you"

// rightOf puts the header line's notice at the right of a line of w cells.
func (m *Model) rightOf(out, right string, room, w int) string {
	if right != "" && room > 0 {
		out += strings.Repeat(" ", max(w-table.Width(out)-table.Width(right), 1)) + m.paint.Paint("dim", right)
	}
	return out
}

// notice is what the header says on its right.
func (m *Model) notice() string {
	switch {
	case m.note != "":
		return table.Truncate(sanitize.Line(m.note), 48)
	case m.sbLoading:
		return "scrollback: loading"
	case m.search.Active() && m.search.Inverse():
		return "search: an inverse search finds nothing to show"
	case m.search.Active():
		if len(m.matches) == 0 {
			return "search: no matches (esc to return to live)"
		}
		return "search: " + strconv.Itoa(m.cur+1) + " of " + strconv.Itoa(len(m.matches)) + " (esc to return to live)"
	case m.offset > 0:
		return "scrollback (PgDn to return to live)"
	}
	return ""
}

// Body is the header line and the screen, w by h, without the box. The two-up draws it inside
// its own box when it does not use Render.
func (m *Model) Body(w, h int) []string {
	m.lastW = w + 2
	if h <= 0 || w <= 0 {
		m.rows = max(h-1, 1)
		return make([]string, max(h, 0))
	}
	out := []string{m.headerLine(w)}
	ch := h - 1
	m.rows = max(ch, 1)
	m.clampOffset()
	return append(out, m.screen(w, ch)...)
}

// screen draws ch rows of w cells: bottom-anchored, panned, with the edge markers, the cursor as a
// dim block, the matches, and every cell dimmed when the screen is not live.
func (m *Model) screen(w, ch int) []string {
	lines := make([]string, ch)
	if ch <= 0 {
		return lines
	}
	if !m.frames && m.sb == nil {
		msg := "waiting for the first screen"
		if m.state == Closed {
			msg = "no screen: " + sanitize.Line(m.closed)
		}
		lines[0] = m.paint.Paint("dim", table.Truncate(msg, w))
		return lines
	}
	g, top, panX, live := m.window(w, ch)
	crop := g.Crop(panX, top, w, ch)
	dim := m.state != Live && m.state != Polled

	hits := map[int][]int{} // row -> match indexes
	for i, mt := range m.matches {
		if mt.y >= top && mt.y < top+ch {
			hits[mt.y] = append(hits[mt.y], i)
		}
	}
	cur, curOK := stemd.Cursor{}, false
	if c, ok := m.cursor.Get(); ok && c.Visible && live {
		cur, curOK = c, true
	}
	for j := 0; j < ch; j++ {
		y := top + j
		row := make([]vt.Cell, w)
		for x := range row {
			row[x] = crop.At(x, j)
		}
		for _, i := range hits[y] {
			mt := m.matches[i]
			for x := max(mt.x0-panX, 0); x < min(mt.x1-panX, w); x++ {
				if i == m.cur {
					row[x].Style = currentMatch
				} else {
					row[x].Style.Attrs |= vt.Reverse
				}
			}
		}
		if curOK && cur.Y == y && cur.X-panX >= 0 && cur.X-panX < w {
			x := cur.X - panX
			if row[x].Width == 0 && x > 0 {
				x--
			}
			row[x].Style = cursorStyle
		}
		if w > 0 {
			if panX > 0 && visibleBefore(g, y, panX) {
				mark(row, 0, moreLeft)
			}
			if rowEnd(g, y) > panX+w {
				mark(row, w-1, moreRight)
			}
		}
		if dim {
			for x := range row {
				row[x].Style.Attrs |= vt.Dim
			}
		}
		lines[j] = writeRow(row)
	}
	return lines
}

// window is what the screen shows: the grid, its first row and column, and whether it is the
// live screen (not the fetched scrollback).
func (m *Model) window(w, ch int) (g vt.Grid, top, panX int, live bool) {
	g, live = m.content(), m.liveView()
	bottom := max(m.last(g, live)-m.offset, 0)
	return g, max(bottom-ch, 0), min(m.panX, max(g.MaxPan(w), 0)), live
}

// visibleText is the pane text the mirror shows, without SGR, markers or the cursor, and without
// trailing blanks.
func (m *Model) visibleText() []string {
	if !m.frames && m.sb == nil {
		return nil
	}
	w := m.width()
	g, top, panX, _ := m.window(w, m.rows)
	crop := g.Crop(panX, top, w, m.rows)
	out := make([]string, 0, m.rows)
	for y := 0; y < m.rows; y++ {
		t, _ := rowText(crop, y)
		out = append(out, strings.TrimRight(t, " "))
	}
	for len(out) > 0 && out[len(out)-1] == "" {
		out = out[:len(out)-1]
	}
	return out
}

// DrawBox draws body inside a square border of w by h whose top edge carries title, as the spike's
// boxes are drawn (spike/render.py): the border painted in role, the title bold. Every body line is
// cut or padded to w-2 cells. The two-up may draw its sides with it.
func DrawBox(p table.Painter, title string, body []string, w, h int, role string) string {
	if w < 3 || h < 3 {
		out := make([]string, max(h, 0))
		for i := range out {
			if i < len(body) {
				out[i] = cut(body[i], max(w, 0))
			}
		}
		return strings.Join(out, "\n")
	}
	iw := w - 2
	t := table.Truncate(title, max(iw-3, 0))
	top := p.Paint(role, "┌─") + p.Paint(table.RoleHeader, " "+t+" ") +
		p.Paint(role, strings.Repeat("─", max(iw-3-table.Width(t), 0))+"┐")
	if iw < 4 {
		top = p.Paint(role, "┌"+strings.Repeat("─", iw)+"┐")
	}
	lines := []string{top}
	side := p.Paint(role, "│")
	for i := 0; i < h-2; i++ {
		l := ""
		if i < len(body) {
			l = cut(body[i], iw)
		}
		if n := iw - table.Width(l); n > 0 {
			l += strings.Repeat(" ", n)
		}
		lines = append(lines, side+l+side)
	}
	lines = append(lines, p.Paint(role, "└"+strings.Repeat("─", iw)+"┘"))
	return strings.Join(lines, "\n")
}

// cut keeps a styled line within w cells by parsing it to cells; text the eye made never needs it,
// so it is a guard, not a layout.
func cut(s string, w int) string {
	if table.Width(s) <= w {
		return s
	}
	return writeRow(rowCells(vt.ParseSGR(s, 0), 0, w))
}

func rowCells(g vt.Grid, y, w int) []vt.Cell {
	c := g.Crop(0, y, w, 1)
	row := make([]vt.Cell, w)
	for x := range row {
		row[x] = c.At(x, 0)
	}
	return row
}

// The edge markers vt draws, so a mirror that overlays cells marks its edges the same way.
var (
	moreRight = vt.Cell{Text: "›", Width: 1, Style: vt.Style{Attrs: vt.Dim}}
	moreLeft  = vt.Cell{Text: "‹", Width: 1, Style: vt.Style{Attrs: vt.Dim}}
)

// visible reports a cell that shows something on an empty screen (vt's rule).
func visible(c vt.Cell) bool {
	if c.Width == 0 {
		return false
	}
	return c.Text != " " || c.Style.BG.Kind != vt.ColorDefault || c.Style.Attrs&(vt.Reverse|vt.Underline) != 0
}

// rowEnd is one past the last visible column of row y.
func rowEnd(g vt.Grid, y int) int {
	for x := g.Cols() - 1; x >= 0; x-- {
		if c := g.At(x, y); visible(c) {
			return x + c.Width
		}
	}
	return 0
}

func visibleBefore(g vt.Grid, y, x int) bool {
	for i := 0; i < x; i++ {
		if visible(g.At(i, y)) {
			return true
		}
	}
	return false
}

// mark puts c at column x, blanking the other half of a wide cluster it lands on.
func mark(row []vt.Cell, x int, c vt.Cell) {
	switch {
	case row[x].Width == 2 && x+1 < len(row):
		row[x+1] = vt.Cell{Text: " ", Width: 1, Style: row[x].Style}
	case row[x].Width == 0 && x > 0:
		row[x-1] = vt.Cell{Text: " ", Width: 1, Style: row[x-1].Style}
	}
	row[x] = c
}

// rowText is row y as text, and for each byte of it the column it starts in.
func rowText(g vt.Grid, y int) (string, []int) {
	var b strings.Builder
	var cols []int
	for x := 0; x < g.Cols(); x++ {
		c := g.At(x, y)
		if c.Width == 0 {
			continue
		}
		for range len(c.Text) {
			cols = append(cols, x)
		}
		b.WriteString(c.Text)
	}
	return b.String(), cols
}

// writeRow writes cells as text and SGR, ending with a reset if it set a style.
func writeRow(row []vt.Cell) string {
	var b strings.Builder
	var cur vt.Style
	for _, c := range row {
		if c.Width == 0 {
			continue
		}
		if c.Style != cur {
			cur = c.Style
			writeSGR(&b, cur)
		}
		b.WriteString(c.Text)
	}
	if cur != (vt.Style{}) {
		writeSGR(&b, vt.Style{})
	}
	return b.String()
}

func writeSGR(b *strings.Builder, s vt.Style) {
	b.WriteString("\x1b[0")
	for _, a := range []struct {
		attr vt.Attr
		code string
	}{{vt.Bold, ";1"}, {vt.Dim, ";2"}, {vt.Italic, ";3"}, {vt.Underline, ";4"}, {vt.Reverse, ";7"}} {
		if s.Attrs&a.attr != 0 {
			b.WriteString(a.code)
		}
	}
	writeColor(b, s.FG, 30)
	writeColor(b, s.BG, 40)
	b.WriteByte('m')
}

func writeColor(b *strings.Builder, c vt.Color, base int) {
	num := func(n int) {
		b.WriteByte(';')
		b.WriteString(strconv.Itoa(n))
	}
	switch c.Kind {
	case vt.ColorBasic:
		if c.Index < 8 {
			num(base + int(c.Index))
		} else {
			num(base + 60 + int(c.Index) - 8)
		}
	case vt.ColorIndexed:
		num(base + 8)
		num(5)
		num(int(c.Index))
	case vt.ColorRGB:
		num(base + 8)
		num(2)
		num(int(c.R))
		num(int(c.G))
		num(int(c.B))
	}
}
