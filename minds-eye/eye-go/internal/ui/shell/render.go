package shell

import (
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
	"github.com/charmbracelet/x/ansi"
)

// SmallHeight is the height under which the header's key chips collapse to
// `? keys` (decision 7, EC-06).
const SmallHeight = 24

// bigHeaderRows is the header's height on a terminal of SmallHeight or more.
const bigHeaderRows = 3

// headerLeft is the width of the header's context, left of the chips.
const headerLeft = 29

// Render draws the whole screen in w x h cells, top to bottom: the header
// (context left, the view's keys right), the breadcrumb line, the view, the
// prompt line, the status line. The prompt line has the command or the filter;
// with neither, a Footer view's words, which keys fill home's panels, or on a small
// terminal the key hints.
func (s *Shell) Render(w, h int) string {
	top := s.Top()
	if sc, ok := top.(Screener); ok {
		if screen, ok := sc.Screen(w, h); ok {
			return fitScreen(screen, w, h)
		}
	}
	// The root's Screener is asked even under a pushed view (`?`): it is how
	// a terminal too small for the eye says so.
	if sc, ok := s.stack[0].view.(Screener); ok && len(s.stack) > 1 {
		if screen, ok := sc.Screen(w, h); ok {
			return fitScreen(screen, w, h)
		}
	}
	if w < 20 || h < 6 {
		return table.Truncate("eye: terminal too small", w)
	}
	if k, ok := top.(*keysView); ok {
		rows := bigHeaderRows
		if h < SmallHeight {
			rows = 1
		}
		k.View(w, h-rows-3) // its pages decide its keys, which the header shows
	}
	var lines []string
	lines = append(lines, s.header(w, h)...)
	headed := false // the view drew over the header's first line
	if hl, ok := top.(Headliner); ok {
		if line, ok := hl.Headline(w, h); ok {
			lines[0], headed = fitLine(line, w), true
		}
	}
	crumbAt := len(lines)
	lines = append(lines, "") // the breadcrumbs, drawn last
	body := h - len(lines) - 2
	out := strings.Split(top.View(w, body), "\n")
	for i := 0; i < body; i++ {
		if i < len(out) {
			lines = append(lines, out[i])
		} else {
			lines = append(lines, "")
		}
	}
	prompt := s.promptLine(w)
	if prompt == "" && h < SmallHeight {
		prompt = s.hintLine(w)
	} else if prompt == "" {
		prompt = s.panelLine(w)
	}
	lines[crumbAt] = s.crumbLine(w, s.unseen(w, h, prompt, headed))
	lines = append(lines, prompt, s.statusLine(w))
	return strings.Join(lines, "\n")
}

// sgr matches a style sequence, the only escape a view's line may carry.
var sgr = regexp.MustCompile("\x1b\\[[0-9;]*m")

// fitLine makes a view's header or screen line safe to draw in w cells: SGR
// styles stay, every other control becomes '?', the line is cut to w and an
// open style is reset.
func fitLine(line string, w int) string {
	var b strings.Builder
	last, done := "", 0
	for _, m := range sgr.FindAllStringIndex(line, -1) {
		b.WriteString(table.Clean(line[done:m[0]]))
		last, done = line[m[0]:m[1]], m[1]
		b.WriteString(last)
	}
	b.WriteString(table.Clean(line[done:]))
	out := b.String()
	if table.Width(out) > w {
		out = ansi.Truncate(out, max(w, 0), "…")
	}
	if last != "" && last != "\x1b[0m" && last != "\x1b[m" {
		out += "\x1b[0m"
	}
	return out
}

// fitScreen is fitLine for each line of a whole screen, at most h of them.
func fitScreen(screen string, w, h int) string {
	lines := strings.Split(screen, "\n")
	if len(lines) > h {
		lines = lines[:max(h, 0)]
	}
	for i, l := range lines {
		lines[i] = fitLine(l, w)
	}
	return strings.Join(lines, "\n")
}

// chip is one key hint.
type chip struct {
	key, label string
}

func (c chip) width() int { return table.Width("<"+c.key+"> ") + table.Width(c.label) }

// chipLabel is what a chip says of its key: for enter and w, where they fill one of home's panels,
// that panel by the name it has now, and else the Label.
func (s *Shell) chipLabel(k Key) string {
	n, ok := s.stack[0].view.(PanelNamer)
	if !ok || (k.Chord != "enter" && k.Chord != "w") {
		return k.Label
	}
	work, watch := n.PanelNames()
	switch {
	case strings.HasSuffix(k.Help, "left panel"):
		return work + " panel"
	case strings.HasSuffix(k.Help, "right panel"):
		return watch + " panel"
	}
	return k.Label
}

// ordered is keys by Hint, stable: 1 first, those without one last.
func ordered(keys []Key) []Key {
	rank := func(k Key) int {
		if k.Hint <= 0 {
			return 1000
		}
		return k.Hint
	}
	out := slices.Clone(keys)
	slices.SortStableFunc(out, func(a, b Key) int { return rank(a) - rank(b) })
	return out
}

// typingChips are the hints while the keyboard types in the prompt line: what its keys do there, and
// nothing of the view's. Tab has one when the prompt line says what it takes.
func (s *Shell) typingChips() []chip {
	if s.mode == ModeFilter {
		if len(s.input) == 0 {
			return []chip{{key: "esc", label: "cancel"}}
		}
		return []chip{{key: "enter", label: "keep filter"}, {key: "esc", label: "clear filter"}}
	}
	var chips []chip
	if strings.TrimSpace(string(s.input)) != "" {
		chips = append(chips, chip{key: "enter", label: "run"})
	}
	if s.following() != "" || s.completion().best != "" {
		chips = append(chips, chip{key: "tab", label: "complete"})
	}
	chips = append(chips, chip{key: "esc", label: "cancel"})
	if s.histPos > 0 {
		chips = append(chips, chip{key: "up", label: "earlier command"})
	}
	if s.histPos < len(s.history) {
		chips = append(chips, chip{key: "down", label: "later command"})
	}
	return chips
}

// chips are the header's hints, what a newcomer needs first at the front: the
// view's first keys, the way back, the filter, the commands, then the rest.
// A key that does nothing in this build has none: `?` lists it with the reason.
// last always has a place, after as many of the others as fit. While he types there is no last.
func (s *Shell) chips() (chips []chip, last chip) {
	if s.mode != ModeNormal {
		return s.typingChips(), chip{}
	}
	top := s.Top()
	var live []chip
	last = chip{key: "?", label: "keys"}
	for _, k := range ordered(top.Keys()) {
		switch {
		case k.Group != "": // `?` names the group
		case k.Hint < 0 || k.Needs != "":
			last.label = "more"
		default:
			live = append(live, chip{key: k.Chord, label: s.chipLabel(k)})
		}
	}
	n := min(3, len(live))
	chips = append(chips, live[:n]...)
	if _, ok := top.(*keysView); ok {
		last = chip{key: "esc", label: "close"}
	} else if s.stack[len(s.stack)-1].filterText() != "" {
		chips = append(chips, chip{key: "esc", label: "clear filter"})
	} else if len(s.stack) > 1 {
		chips = append(chips, chip{key: "esc", label: "back"})
	}
	if filterable(top) {
		chips = append(chips, chip{key: "/", label: "filter"})
	}
	chips = append(chips, chip{key: ":", label: "cmd"})
	chips = append(chips, live[n:]...)
	if t := tableOf(top); t != nil && t.HostDigits() && len(t.Favourites()) > 0 {
		for i, h := range t.Favourites() {
			if i >= 9 {
				break
			}
			chips = append(chips, chip{key: strconv.Itoa(i + 1), label: table.Clean(h)})
		}
		chips = append(chips, chip{key: "0", label: "all hosts"}) // last: it only undoes the others
	}
	return chips, last
}

// chipGap is the space between two columns of chips.
const chipGap = 2

// chipColumns is the width of each column of chips, bigHeaderRows to a
// column, and of all of them with their gaps.
func chipColumns(chips []chip) (widths []int, total int) {
	for i, c := range chips {
		if i%bigHeaderRows == 0 {
			widths = append(widths, 0)
		}
		n := len(widths) - 1
		widths[n] = max(widths[n], c.width())
	}
	for i, n := range widths {
		if i > 0 {
			total += chipGap
		}
		total += n
	}
	return widths, total
}

// giveWay takes away the chip that is missed least: the last one, but the way back only when it is
// alone.
func giveWay(chips []chip) []chip {
	i := len(chips) - 1
	if i > 0 && chips[i].key == "esc" {
		i--
	}
	return slices.Delete(chips, i, i+1)
}

// fitChips is the chips that fit in w cells, last among them, and their
// columns' widths.
func (s *Shell) fitChips(w int) ([]chip, []int) {
	chips, last := s.chips()
	for {
		all := slices.Clone(chips)
		if last.key != "" {
			all = append(all, last)
		}
		widths, total := chipColumns(all)
		if total <= w {
			return all, widths
		}
		if len(chips) == 0 {
			return nil, nil
		}
		chips = giveWay(chips)
		if last.key == "?" {
			last.label = "more"
		}
	}
}

// hintLine is the header's hints as one line, for a terminal whose header has
// no room for them.
func (s *Shell) hintLine(w int) string {
	chips, _ := s.chips()
	for len(chips) > 0 {
		plain, line := "", ""
		for i, c := range chips {
			key, label, sep := table.Clean(c.key), table.Clean(c.label), ""
			if i > 0 {
				sep = " · "
			}
			plain += sep + key + " " + label
			line += sep + s.skin.Paint("key", key) + " " + label
		}
		if table.Width(plain) <= w {
			return line
		}
		chips = giveWay(chips)
	}
	return ""
}

func (s *Shell) paintChip(c chip, w int) string {
	return s.skin.Paint("key", "<"+c.key+">") + " " + c.label + strings.Repeat(" ", max(w-c.width(), 0))
}

func (s *Shell) health() string {
	stemd := table.Clean(s.ctx.Stemd)
	if stemd == "" {
		return s.skin.Paint("dim", "none")
	}
	if s.ctx.Healthy && s.old == "" {
		return stemd + " " + s.skin.Paint("ok", "✓")
	}
	return stemd + " " + s.skin.Paint("error", "✗")
}

func (s *Shell) header(w, h int) []string {
	host := table.Clean(s.ctx.Host)
	if host == "" {
		host = "?"
	}
	if h < SmallHeight {
		asks := fmt.Sprintf("%d asks", s.ctx.Asks)
		if s.ctx.AsksUnread {
			asks = "asks ?" // as wide as "0 asks"
		}
		left := s.skin.Paint("accent", host) + " · stemd " + s.health() + " · " + asks
		right := s.skin.Paint("key", "?") + " keys"
		if s.mode != ModeNormal { // ? is a character typed
			right = s.hintLine(w - table.Width(left) - 2)
		}
		gap := w - table.Width(left) - table.Width(right)
		if gap < 1 {
			return []string{left}
		}
		return []string{left + strings.Repeat(" ", gap) + right}
	}
	asks := strconv.Itoa(s.ctx.Asks)
	if s.ctx.AsksUnread {
		asks = "not read yet"
	}
	ctx := []string{
		s.skin.Paint("dim", "host  ") + s.skin.Paint("accent", table.Truncate(host, 22)),
		s.skin.Paint("dim", "stemd ") + s.health(),
		s.skin.Paint("dim", "asks  ") + asks,
	}
	_, ok := s.reg.lookup("asks")
	onAsks := slices.ContainsFunc(s.stack, func(f frame) bool { return f.view.Crumb() == "asks" })
	if ok && s.ctx.Asks > 0 && !onAsks {
		ctx[2] += "  " + s.skin.Paint("dim", "type ") + s.skin.Paint("key", ":asks")
	}
	chips, widths := s.fitChips(w - headerLeft)
	lines := make([]string, bigHeaderRows)
	for r := range lines {
		line := ctx[r]
		line += strings.Repeat(" ", max(headerLeft-table.Width(line), 0))
		for c, cw := range widths {
			i := c*bigHeaderRows + r
			if i >= len(chips) {
				break
			}
			if c > 0 {
				line += strings.Repeat(" ", chipGap)
			}
			line += s.paintChip(chips[i], cw)
		}
		lines[r] = line
	}
	return lines
}

// unseen is the filter and command keys that neither the header nor the prompt line shows now, on a
// small terminal most often. headed: the first chip of each column is covered.
func (s *Shell) unseen(w, h int, prompt string, headed bool) []string {
	if s.mode != ModeNormal {
		return nil
	}
	seen := ansi.Strip(prompt)
	if h >= SmallHeight {
		seen = ""
		shown, _ := s.fitChips(w - headerLeft)
		for i, c := range shown {
			if !headed || i%bigHeaderRows != 0 {
				seen += c.key + " " + c.label + "\n"
			}
		}
	}
	filtered := s.stack[len(s.stack)-1].filterText() != ""
	var out []string
	chips, _ := s.chips()
	for _, c := range chips {
		text := c.key + " " + c.label
		if (c.key == ":" || c.key == "/" && !filtered) && !strings.Contains(seen, text) {
			out = append(out, text)
		}
	}
	return out
}

// rowCounts says how many rows the list on top shows, the fullest wording first, and whether a
// filter or a picked host narrows it. Every wording names the rows the view's defaults hide.
func (s *Shell) rowCounts() (texts []string, narrowed bool) {
	c, ok := s.Top().(Counter)
	t := tableOf(s.Top())
	if !ok || t == nil {
		return nil, false
	}
	what, hidden, read := c.Count()
	if !read {
		return nil, false
	}
	if t.Total() == 1 {
		what = strings.TrimSuffix(what, "s")
	}
	n := strconv.Itoa(t.Total())
	if narrowed = t.Filter().Active() || t.Host() != ""; narrowed {
		n = strconv.Itoa(t.Len()) + " of " + n
	}
	more := ""
	if hidden > 0 {
		more = strconv.Itoa(hidden) + " hidden"
		if s.mode == ModeNormal { // else a is a letter typed
			more = "a: " + more
		}
		more = " · " + more
	}
	return []string{n + " " + what + more, n + more}, narrowed
}

// crumbLine is the breadcrumbs, a list's count and, at the right, how old the data is when it is
// old, or else as many of hints as fit, the last ones first. On a list a rule fills the rest: it is
// the list's top edge. The count gives way to what is at the right, and the rule to both.
func (s *Shell) crumbLine(w int, hints []string) string {
	right, role, room := "", "key", w
	if s.old != "" {
		old := table.Clean(s.old)
		room = max(w-table.Width(old)-2, min(12, w/2))
		right, role = table.Truncate(old, w-room-2), "warning"
	}
	line := s.crumbs(room)
	if s.old == "" {
		for ; len(hints) > 0; hints = hints[1:] {
			text := strings.Join(hints, " · ")
			if w-table.Width(line)-table.Width(text) >= 2 {
				right = text
				break
			}
		}
	}
	free, end := w-table.Width(line), ""
	if right != "" {
		free -= table.Width(right) + 2
		end = " "
	}
	texts, narrowed := s.rowCounts()
	for _, text := range texts {
		if table.Width(text)+2 <= free {
			if narrowed {
				text = s.skin.Paint("prompt", text)
			}
			line += "  " + text
			break
		}
	}
	gap := max(w-table.Width(line)-table.Width(right), 0)
	rule := gap - 1 - len(end)
	if _, list := s.Top().(Counter); list && rule >= 3 {
		line += " " + s.skin.Paint("dim", strings.Repeat("─", rule)) + end
	} else if right != "" {
		line += strings.Repeat(" ", gap)
	}
	if right == "" {
		return line
	}
	return line + s.skin.Paint(role, right)
}

// crumbs is the stack, root first: the way back dim, the view shown now in the crumb style.
func (s *Shell) crumbs(w int) string {
	parts := make([]string, len(s.stack))
	for i, f := range s.stack {
		parts[i] = table.Clean(f.view.Crumb())
	}
	here := parts[len(parts)-1]
	back := parts[:len(parts)-1]
	lead := ""
	for _, p := range back {
		lead += p + " > "
	}
	for table.Width(lead)+table.Width(here) > w && len(back) > 0 {
		back = back[1:]
		lead = "… > "
		for _, p := range back {
			lead += p + " > "
		}
	}
	here = s.skin.Paint("crumb", table.Truncate(here, w-table.Width(lead)))
	if lead == "" {
		return here
	}
	return s.skin.Paint("dim", lead) + here
}

func (s *Shell) promptLine(w int) string {
	top := s.stack[len(s.stack)-1]
	switch s.mode {
	case ModeCommand:
		in, m := string(s.input), s.completion()
		line := s.skin.Paint("prompt", ":") + table.Truncate(in, w-2) + s.skin.Paint("prompt", "█")
		room := w - 2 - table.Width(in)
		if m.best != "" && room > 0 && !s.skin.noColor { // without colour it would look typed
			ahead := table.Truncate(m.best[len(m.word):], room)
			line += s.skin.Paint("dim", ahead)
			room -= table.Width(ahead)
		}
		if tail := s.promptTail(m); tail != "" && room > 5 {
			line += "  " + s.skin.Paint("dim", table.Truncate(tail, room-2))
		}
		return line
	case ModeFilter:
		return s.filterLine("/"+string(s.input)+"█", w)
	}
	if text := top.filterText(); text != "" {
		return s.filterLine("/"+text, w)
	}
	if line := s.hostLine(w); line != "" {
		return line
	}
	if f, ok := top.view.(Footer); ok {
		return table.KeyLine(s.skin, table.Truncate(table.Clean(f.Footer(w)), w))
	}
	return ""
}

// promptTail follows the ':' line: what tab takes and what else fits, or what may be typed.
func (s *Shell) promptTail(m completion) string {
	const named = "space, then a name"
	e, ok := s.reg.lookup(m.word)
	takesName := ok && m.lead == "" && e.complete != nil
	if to := s.following(); to != "" {
		text := "tab: " + strings.TrimPrefix(to, m.lead)
		if takesName {
			text += " · " + named
		}
		return text
	}
	if m.best == "" {
		if takesName {
			return named
		}
		return strings.Join(m.names, "  ")
	}
	text := "tab: " + m.best
	others := slices.DeleteFunc(slices.Clone(m.names), func(n string) bool { return n == m.best })
	if len(others) > 0 {
		text += " · also " + strings.Join(others, "  ")
	}
	return text
}

// filterLine is the filter, how many of a table's rows it leaves, and how it is read. Where they
// do not all fit, the reading goes before the count.
func (s *Shell) filterLine(text string, w int) string {
	top := s.stack[len(s.stack)-1]
	if t := tableOf(top.view); t != nil && t.Host() != "" {
		text += "  on host " + table.Clean(t.Host())
	}
	reading := table.ParseFilter(top.filterText()).Reading()
	if reading != "" {
		reading = "(" + reading + ")"
	}
	count := ""
	if t := tableOf(top.view); t != nil && t.Filter().Active() && t.Total() > 0 {
		count = fmt.Sprintf("%d of %d", t.Len(), t.Total())
		if reading != "" {
			right := table.Width(count) + 1 + table.Width(reading)
			if table.Width(text)+2+right > w && right > w/2 {
				reading = ""
			} else {
				count += " "
			}
		}
	}
	right := table.Width(count) + table.Width(reading)
	hint := "  esc clears"
	if s.mode != ModeNormal || table.Width(text)+table.Width(hint)+2+right > w {
		hint = ""
	}
	left := table.Truncate(text, w-right-2)
	gap := max(w-table.Width(left)-table.Width(hint)-right, 1)
	return s.skin.Paint("prompt", left) + s.skin.Paint("dim", hint) + strings.Repeat(" ", gap) + count + s.skin.Paint("dim", reading)
}

// hostLine says that a host digit hides rows, how many are left and how to get them back: "" when
// every host is shown.
func (s *Shell) hostLine(w int) string {
	t := tableOf(s.stack[len(s.stack)-1].view)
	if t == nil || t.Host() == "" {
		return ""
	}
	back := " · 0 shows all hosts"
	count := fmt.Sprintf(" · %d of %d", t.Len(), t.Total())
	room := w - table.Width(count) - table.Width(back)
	if room < 12 {
		return s.skin.Paint("prompt", table.Truncate("0: all hosts"+count, w))
	}
	return s.skin.Paint("prompt", table.Truncate("only host "+table.Clean(t.Host()), room)) + count + s.skin.Paint("dim", back)
}

// panelLine says which keys of a view over home fill which panel, in home's own words. "" when none
// does, or when the list has no row to choose.
func (s *Shell) panelLine(w int) string {
	n, ok := s.stack[0].view.(PanelNamer)
	if !ok || len(s.stack) < 2 {
		return ""
	}
	top, then := s.Top(), ""
	if t := tableOf(top); t != nil {
		if t.Len() == 0 {
			return ""
		}
		then = "↑↓ then "
	}
	work, watch := n.PanelNames()
	line := ""
	for _, p := range [][2]string{{"left panel", work}, {"right panel", watch}} {
		for _, k := range top.Keys() {
			if k.Needs != "" || !strings.HasSuffix(k.Help, p[0]) {
				continue
			}
			next := strings.ToUpper(p[1]) + " panel: " + then + k.Chord
			if line != "" {
				next = line + " · " + next
			}
			if table.Width(next) <= w {
				line = next
			}
			break
		}
	}
	return table.KeyLine(s.skin, line)
}

// statusLine is the connection and the counts. A message goes after as much of them as leaves it
// whole, or else has the line to itself, but for a pinned connection: it lasts FlashFor or until the
// next key.
func (s *Shell) statusLine(w int) string {
	const sep = "  │  "
	conn, counts, msg := table.Clean(s.conn), table.Clean(s.counts), s.Message()
	full := conn
	if counts != "" {
		full += sep + counts
	}
	if msg == "" {
		return s.skin.Paint("status", table.Truncate(full, w))
	}
	for _, left := range []string{full, conn} {
		if left != "" && table.Width(left+sep+msg) <= w {
			return s.skin.Paint("status", left) + sep + s.skin.Paint("message", msg)
		}
	}
	if !s.pinned {
		return s.skin.Paint("message", table.Truncate(msg, w))
	}
	line := s.skin.Paint("status", table.Truncate(conn, w))
	if room := w - table.Width(conn+sep); room > 3 {
		line += sep + s.skin.Paint("message", table.Truncate(msg, room))
	}
	return line
}

// keysView is `?`: exactly the keys the view under it handles, drawn from
// its key table, the table's keys and the globals. What does not fit in one
// column goes in several, and then on further pages.
type keysView struct {
	of, root    View
	page, pages int // page counts from 0; pages is what the last View made
}

func newKeysView(v, root View) *keysView { return &keysView{of: v, root: root} }

// words is what `?` says a key does.
func (k *keysView) words(key Key) string {
	if key.Help == "" {
		return key.Label
	}
	n, ok := k.root.(PanelNamer)
	if !ok {
		return key.Help
	}
	work, watch := n.PanelNames()
	return strings.NewReplacer("left panel", work+" panel", "right panel", watch+" panel").Replace(key.Help)
}

func (k *keysView) Init()         {}
func (k *keysView) Update(any)    {}
func (k *keysView) Title() string { return "keys" }
func (k *keysView) Crumb() string { return "keys" }

// Keys turn the page, when there is more than one.
func (k *keysView) Keys() []Key {
	if k.pages < 2 {
		return nil
	}
	next := func(c Ctx) { k.turn(c, 1) }
	prev := func(c Ctx) { k.turn(c, -1) }
	keys := []Key{
		{Chord: "down", Label: "next page", Do: next},
		{Chord: "up", Label: "page before", Do: prev},
	}
	for _, c := range []Chord{"pgdown", "space", "j"} {
		keys = append(keys, Key{Chord: c, Label: "next page", Group: "paging", Do: next})
	}
	for _, c := range []Chord{"pgup", "k"} {
		keys = append(keys, Key{Chord: c, Label: "page before", Group: "paging", Do: prev})
	}
	return keys
}

func (k *keysView) turn(c Ctx, d int) {
	switch n := k.page + d; {
	case n < 0:
		c.Flash("help: this is the first page")
	case n >= k.pages:
		c.Flash("help: this is the last page")
	default:
		k.page = n
	}
}

// Footer says how to leave: `?` may have opened by itself.
func (k *keysView) Footer(int) string {
	if k.pages > 1 {
		return fmt.Sprintf("page %d of %d · ↓ ↑ turn the page · esc closes help", k.page+1, k.pages)
	}
	return "esc closes this help · ? opens it again"
}

// text is the help's lines before they are laid out: the view's own words,
// the keys by section, and the notes that stay on every page.
func (k *keysView) text() (lead, keys, notes []string) {
	section := func(title string, list []Key) {
		if len(list) == 0 {
			return
		}
		if len(keys) > 0 {
			keys = append(keys, "")
		}
		keys = append(keys, strings.ToUpper(title))
		drawn := map[string]bool{}
		for _, key := range list {
			chord := table.Pad(key.Chord, 10)
			if key.Group != "" {
				if drawn[key.Group] {
					continue
				}
				drawn[key.Group] = true
				g := table.Clean(key.Group)
				chord = table.Pad(g, max(10, table.Width(g)+1))
			}
			l := "  " + chord + " " + k.words(key)
			if key.Needs != "" {
				l += " (" + key.Needs + ")"
			}
			keys = append(keys, l)
		}
	}
	title := table.Clean(k.of.Title())
	section(title, ordered(k.of.Keys()))
	if t := tableOf(k.of); t != nil {
		section("table", tableKeys(t))
	}
	section("global", globalKeys(filterable(k.of)))
	if hl, ok := k.of.(HelpLeader); ok {
		for _, l := range hl.HelpLead() {
			lead = append(lead, table.Clean(l))
		}
		lead = append(lead, "")
	}
	if hn, ok := k.of.(HelpNoter); ok {
		for _, n := range hn.HelpNotes() {
			notes = append(notes, table.Clean(n))
		}
	}
	return lead, keys, notes
}

func (k *keysView) View(w, h int) string {
	lead, keys, notes := k.text()
	for i, n := range notes {
		notes[i] = table.Truncate(n, w)
	}
	room := max(h-len(notes), 2)
	pages := [][]string{append(wrapAll(lead, w), wrapAll(keys, w)...)}
	if len(pages[0]) > room {
		pages = paginate(lead, keys, w, room)
	} else if len(pages[0]) < room {
		pages[0] = append(pages[0], "")
	}
	k.pages = len(pages)
	k.page = min(k.page, k.pages-1)
	lines := append(slices.Clone(pages[k.page]), notes...)
	if len(lines) > h {
		lines = lines[:max(h, 0)]
	}
	return strings.Join(lines, "\n")
}

// helpColumn is the narrowest a column of keys gets while there are several.
const helpColumn = 38

// helpGap is the space between two columns of `?`.
const helpGap = 2

// paginate lays the help out in pages of at most room lines: the lead across
// the page, the keys in as many columns as fit under it and on.
func paginate(lead, keys []string, w, room int) [][]string {
	longest := 0
	for _, l := range keys {
		longest = max(longest, table.Width(l))
	}
	colW := min(longest, max((w-helpGap)/2, helpColumn))
	cols := max((w+helpGap)/(colW+helpGap), 1)
	if cols == 1 {
		colW = w
	}
	var pages [][]string
	page := wrapAll(lead, w)
	for len(page) > room {
		pages = append(pages, slices.Clone(page[:room]))
		page = page[room:]
	}
	rest := wrapAll(keys, colW)
	for len(rest) > 0 {
		rows := room - len(page)
		if rows < 4 && len(page) > 0 {
			pages = append(pages, page)
			page, rows = nil, room
		}
		block, left := fill(rest, rows, cols)
		for r := 1; r < rows && len(left) == 0; r++ { // the last page: columns of even height
			if b, l := fill(rest, r, cols); len(l) == 0 {
				block = b
				break
			}
		}
		pages = append(pages, append(slices.Clone(page), beside(block, colW)...))
		page, rest = nil, left
	}
	return pages
}

// fill puts lines in at most cols columns of at most rows lines. No column
// starts with a blank line or ends with a heading. rest is what is left.
func fill(lines []string, rows, cols int) (block [][]string, rest []string) {
	for range cols {
		for len(lines) > 0 && lines[0] == "" {
			lines = lines[1:]
		}
		n := min(rows, len(lines))
		if n == 0 {
			break
		}
		if n > 1 && n < len(lines) && lines[n-1] != "" && lines[n-1][0] != ' ' {
			n--
		}
		block, lines = append(block, lines[:n]), lines[n:]
	}
	return block, lines
}

// beside draws columns of width w next to each other.
func beside(block [][]string, w int) []string {
	rows := 0
	for _, col := range block {
		rows = max(rows, len(col))
	}
	out := make([]string, rows)
	for r := range out {
		line := ""
		for c, col := range block {
			if c > 0 {
				line += strings.Repeat(" ", helpGap)
			}
			cell := ""
			if r < len(col) {
				cell = col[r]
			}
			line += table.Pad(cell, w)
		}
		out[r] = strings.TrimRight(line, " ")
	}
	return out
}

func wrapAll(lines []string, w int) []string {
	var out []string
	for _, l := range lines {
		out = append(out, wrapHang(l, w)...)
	}
	return out
}

// wrapHang breaks a help line at spaces to fit w cells, each further line
// under the text of the first. A word too long for w is cut.
func wrapHang(l string, w int) []string {
	if table.Width(l) <= w {
		return []string{l}
	}
	indent := textColumn(l)
	if indent > w/2 {
		indent = min(4, w/2)
	}
	var out []string
	for table.Width(l) > w {
		cut, used := -1, 0
		for i, r := range l {
			if used > w {
				break
			}
			if r == ' ' && i > indent {
				cut = i
			}
			used += table.Width(string(r))
		}
		if cut < 0 {
			return append(out, table.Truncate(l, w))
		}
		out = append(out, strings.TrimRight(l[:cut], " "))
		l = strings.Repeat(" ", indent) + strings.TrimLeft(l[cut:], " ")
	}
	return append(out, l)
}

// textColumn is where a help line's text starts: after the first gap of two
// spaces or more that follows its chord, or else after its own indent.
func textColumn(l string) int {
	text := strings.TrimLeft(l, " ")
	indent := len(l) - len(text)
	gap := strings.Index(text, "  ")
	if gap < 0 {
		return indent
	}
	after := strings.TrimLeft(text[gap:], " ")
	return table.Width(l[:len(l)-len(after)])
}
