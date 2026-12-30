package table

import (
	"strconv"
	"strings"
)

// NotServed, as Empty.Why: this stemd does not answer the list's route at all.
const NotServed = "not served"

// Empty is what a list says when it draws no row.
type Empty struct {
	What   string // plural; "" is "rows"
	Unread bool   // no read has come in yet
	Why    string // why the last read failed, "" when it did not
	None   string // said when there is nothing; "" is "no <What>"
	Hint   string // what to do then
	Hidden []Row  // rows the view's defaults keep out; `a` shows them
}

// SetEmpty sets what Render says when no row is drawn.
func (t *Table) SetEmpty(e Empty) { t.empty = e }

// onHost says whether the picked host lets r through; passes, whether the filter does too.
func (t *Table) onHost(r Row) bool {
	return t.host == "" || t.hostCol < 0 || cell(r, t.hostCol) == t.host
}

func (t *Table) passes(r Row) bool { return t.onHost(r) && t.filter.Match(t.matchFields(r)...) }

// EmptyLines says which kind of empty this is, and the keys out of it. It is for a table that shows
// no row: one that has rows then has a filter or a picked host.
func (t *Table) EmptyLines(e Empty, w, h int, p Painter) []string {
	if e.What == "" {
		e.What = "rows"
	}
	none := len(t.rows) == 0
	hidden := 0
	for _, r := range e.Hidden {
		if t.passes(r) || (none && t.onHost(r)) { // with no row at all the filter is cleared first
			hidden++
		}
	}
	role, first, ways := RoleDim, e.None, []string{e.Hint}
	switch {
	case none && e.Why == NotServed:
		first, ways = e.What+": not available from this stemd", []string{"esc: back"}
	case none && e.Why != "":
		role, first = "warning", e.What+" not read: "+Clean(e.Why)
		ways = []string{"trying again by itself", ":q quits"}
	case none && e.Unread:
		first, ways = e.What+": waiting for stemd", []string{":q quits"}
	case none:
		if first == "" {
			first = "no " + e.What
		}
		if hidden > 0 {
			ways = []string{"a: show " + strconv.Itoa(hidden) + " hidden"}
		}
	default:
		first, ways = "no "+e.What, nil
		// While a filter is on, a digit or a letter may be typed into it: it goes first.
		add := func(way string) {
			if len(ways) > 0 {
				way = "then " + way
			}
			ways = append(ways, way)
		}
		if t.host != "" {
			first += " on " + Clean(t.host)
		}
		if t.filter.Active() {
			first += " match /" + Clean(t.filter.Text())
			add("esc: clear filter")
		}
		if t.host != "" {
			add("0: all hosts")
		}
		if hidden > 0 {
			add("a: " + strconv.Itoa(hidden) + " hidden")
		}
	}
	// A filter left on takes the first esc, and in the picker the letters.
	if none && t.filter.Active() && (strings.HasPrefix(ways[0], "a: ") || strings.HasPrefix(ways[0], "esc: ")) {
		ways = []string{"esc: clear filter", "then " + ways[0]}
	}
	out := []string{p.Paint(role, Truncate(first, w))}
	line := strings.Join(ways, " · ")
	for len(ways) > 1 && Width(line) > w {
		ways = ways[:len(ways)-1]
		line = strings.Join(ways, " · ")
	}
	if line != "" {
		out = append(out, KeyLine(p, Truncate(line, w)))
	}
	return out[:min(len(out), max(h, 0))]
}
