package twoup

import (
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/layout"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// RO-06: narrow terminals. Headline, Screen and HelpNotes are the parts of the screen that are
// the shell's to draw: the shell asks the top view for them through optional interfaces.
var (
	_ shell.Headliner = (*View)(nil)
	_ shell.Screener  = (*View)(nil)
	_ shell.HelpNoter = (*View)(nil)
)

// The smallest terminal the eye draws in, and what it says in a smaller one.
const (
	MinWidth  = 40
	MinHeight = 10
	TooSmall  = "eye needs 40x10"
)

// The state glyphs the tab bar adds to the fleet's.
const (
	needsYouMark = "!"
	goneMark     = "○"
)

// labelMin is the least width of a tab's label before "tab flips" is given up for it.
const labelMin = 8

func tooSmall(w, h int) bool { return w < MinWidth || h < MinHeight }

// tooSmallText is the longest form that fits w by h.
func tooSmallText(w, h int) string {
	for _, s := range []string{
		"make this window larger: " + TooSmall,
		"make this window larger\n" + TooSmall,
		"make it larger:\n" + TooSmall,
		TooSmall,
		"need 40x10",
	} {
		lines := strings.Split(s, "\n")
		if len(lines) <= h && !slices.ContainsFunc(lines, func(l string) bool { return table.Width(l) > w }) {
			return s
		}
	}
	return table.Truncate("40x10", w)
}

// Screen is the whole screen of a terminal of w by h that is too small for the eye; ok is false
// in any other. No side is drawn then, so the mirrors are hidden.
func (v *View) Screen(w, h int) (string, bool) {
	// The shell asks this of the root on every frame, under a pushed view too: the panels' names must
	// follow a resize there.
	v.termW, v.termH, v.top = w, h, BodyTop(h)
	if !tooSmall(w, h) {
		return "", false
	}
	v.blank()
	return tooSmallText(w, h), true
}

// HelpNotes are the lines `?` adds under the two-up's keys: the rule for the layout, and the state
// marks, which the list, the tab bar and every panel's header line draw.
func (v *View) HelpNotes() []string {
	return append([]string{"< 100 cols: stacked · < 60 cols or < 20 rows: tabs"}, fleet.Marks()...)
}

// Headline is the header's first line in tabs, the tab bar, for a terminal of w by h: both sides
// with their state glyphs, the focused one reversed. Under shell.SmallHeight the header is this
// line alone, so it ends with `? keys`. ok is false outside tabs.
//
//eye:draws
func (v *View) Headline(w, h int) (string, bool) {
	if line, ok := v.warning(w, h); ok {
		return line, true
	}
	if tooSmall(w, h) || layout.Split(w, h, v.input()).Mode != layout.ModeTabs {
		return "", false
	}
	label := func(p Place) (name, glyph string) {
		t, ok := v.sides[p].Target()
		if !ok {
			if p == Work {
				return listName, ""
			}
			return "nothing", ""
		}
		if r, found := v.row(t); found {
			if g, n := utf8.DecodeRuneInString(r.State()); n > 0 {
				glyph = " " + string(g)
			}
			return tabName(t), glyph
		}
		if ms, ok := v.sides[p].(*mirrorSide); told(v.data, t) || (ok && ms.missing) {
			return tabName(t), " " + goneMark
		}
		return tabName(t), ""
	}
	work, wg := label(Work)
	watch, rg := label(Watch)

	const head, sep, flips = "◉ eye [", " │ ◉ ", " │ tab flips"
	right, tail := "", flips
	if h < shell.SmallHeight {
		right = "? keys"
	}
	room := func() int {
		n := w - table.Width(head+"]"+wg+sep+rg+tail)
		if right != "" {
			n -= table.Width(right) + 1
		}
		return max(n, 0)
	}
	if room() < min(table.Width(work), labelMin)+min(table.Width(watch), labelMin) {
		tail = ""
	}
	// Each label has half; what one does not need the other may use.
	n := room()
	nw := min(table.Width(work), max(n/2, n-table.Width(watch)))
	work = table.Truncate(work, nw)
	watch = table.Truncate(watch, n-table.Width(work))
	if v.o.Typing != nil && v.o.Typing() { // both keys belong to the prompt now
		tail, right = "", ""
	}

	tab := func(p Place, s string) string {
		if p == v.focus {
			return v.paint.Paint("selection", s)
		}
		return s
	}
	a, b := head+work+"]"+wg, "◉ "+watch+rg
	line := tab(Work, a) + " │ " + tab(Watch, b) + tail
	if right != "" {
		gap := w - table.Width(a+" │ "+b+tail) - table.Width(right)
		line += strings.Repeat(" ", max(gap, 1)) + v.paint.Paint("key", "?") + " keys"
	}
	return line, true
}

// tabName is keyName for the drawing code: through sanitize.
func tabName(t stemd.Target) string {
	name := sanitize.Name(t.Session)
	if t.Host != "" {
		name += "@" + sanitize.Name(t.Host)
	}
	return name
}

// row is t's fleet row. A target that names this machine is the same as one with no host.
func (v *View) row(t stemd.Target) (fleet.PickRow, bool) {
	if t.Host != "" && t.Host == self(v.data) {
		t.Host = ""
	}
	for _, r := range v.rows {
		if r.Target == t {
			return r, true
		}
	}
	return fleet.PickRow{}, false
}

// hiddenAsk is the line for a side r does not draw (tabs, zoom) whose session asked something
// itself or needs you (a dialog), "" when there is none. An ask that only shares the session's
// project is not its own.
func (v *View) hiddenAsk(r layout.Rects) string {
	for p, rc := range []layout.Rect{r.Left, r.Right} {
		t, ok := v.sides[p].Target()
		if !ok || !rc.Empty() {
			continue
		}
		row, found := v.row(t)
		if (found && strings.HasPrefix(row.State(), needsYouMark)) || v.asked(t) {
			return tabName(t) + ": ◐ asked you something"
		}
	}
	return ""
}

// needsElsewhere names the sessions that need him and are nowhere on the screen: on neither side, not
// the held switch's, and not in the list, which marks them, or filtered out of it. The picker lists
// them itself.
func (v *View) needsElsewhere(r layout.Rects) string {
	if _, picking := v.sides[Watch].(pickerSide); picking {
		return ""
	}
	seen := map[string]bool{} // the rows' keys
	saw := func(t stemd.Target, ok bool) {
		if row, found := v.row(t); ok && found {
			seen[row.Key] = true
		}
	}
	saw(v.sides[Work].Target())
	saw(v.sides[Watch].Target())
	if h := v.fs.held; h != nil && !h.offer { // an offer's line does not say that it waits for him
		saw(h.t, true)
	}
	back := " · f: the list"
	if v.listShown() {
		tab := v.fleet.Table()
		switch {
		case r.Left.Empty(): // zoomed or tabbed away: f is not bound then
			back = " · tab: the list"
		default:
			for _, row := range tab.Visible() {
				seen[row.Key] = true
			}
			switch {
			case v.focus != Work: // the key goes to the other panel
				back = ""
			case tab.Filter().Active():
				back = " · esc: clear filter"
			case tab.Host() != "":
				back = " · 0: all hosts"
			}
		}
	}
	if v.o.Typing != nil && v.o.Typing() { // the key goes to the prompt
		back = ""
	}
	first, more := "", 0
	for _, row := range v.rows {
		switch {
		case !row.Shown || seen[row.Key] || !strings.HasPrefix(row.State(), needsYouMark):
		case first == "":
			first = tabName(row.Target)
		default:
			more++
		}
	}
	switch {
	case first == "":
		return ""
	case more > 0:
		return "! " + first + " and " + strconv.Itoa(more) + " more need you" + back
	}
	return "! " + first + " needs you" + back
}

// asked reports an open request that names t as its asker. stemd serves session and host from
// M-02; until then no request matches. A request snoozed until later does not count: the operator has
// deferred it (lead's ruling on RO-06b).
func (v *View) asked(t stemd.Target) bool {
	me := self(v.data)
	now := v.o.Now().Unix()
	if t.Host == me {
		t.Host = ""
	}
	for _, q := range v.requests {
		session, ok := q.Session.Get()
		if !ok || session != t.Session {
			continue
		}
		if until, ok := q.SnoozedUntil.Get(); ok && until > now {
			continue
		}
		host, _ := q.Host.Get()
		if host == me {
			host = ""
		}
		if host == t.Host {
			return true
		}
	}
	return false
}
