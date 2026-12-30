package twoup

import (
	"slices"
	"strconv"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/layout"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/picker"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// ReadOnlyLabel is the help line of every printable key a watch-side mirror refuses (decision 5): it
// moves the keyboard to the other panel, as tab does, and goes nowhere.
const ReadOnlyLabel = "in this panel, same as tab"

// PrintableGroup is the one `?` line of the refused printable keys (shell.Key.Group).
const PrintableGroup = "printable keys"

// rowVerb reports a chord that is a row verb on a table: it keeps its own `?` line.
func rowVerb(c shell.Chord) bool {
	switch c {
	case "enter", "w", "s", "d", "l", "t":
		return true
	}
	return false
}

// printables are the chords that type text, made once: the shell drops a chord no view lists,
// so the two-up lists these while a watch-side mirror has focus, to move focus as decision 5 says.
var printables = func() []shell.Chord {
	out := []shell.Chord{"space"}
	for r := '!'; r <= '~'; r++ {
		if r >= 'A' && r <= 'Z' {
			out = append(out, "shift+"+string(r))
		} else {
			out = append(out, string(r))
		}
	}
	return out
}()

// Keys are the focused occupant's keys, decision 4's, and on a watch-side mirror the printable
// keys that move focus. They change with the focus; the shell reads them on every key.
func (v *View) Keys() []shell.Key {
	var keys []shell.Key
	occ := v.sides[v.focus]
	ms, onMirror := occ.(*mirrorSide)
	switch s := occ.(type) {
	case fleetSide:
		keys = append(keys, s.Keys()...)
	case *mirrorSide:
		for _, k := range s.Keys() {
			if k.Chord == "y" && v.o.Clipboard == nil {
				k.Do, k.Needs = func(c shell.Ctx) { c.Flash("clipboard: not in this build yet") }, ""
			}
			keys = append(keys, k)
		}
		keys = append(keys, shell.Key{Chord: "w", Label: "pick watch", Help: "pick for the right panel", Do: v.pick})
	case emptySide:
		keys = append(keys, shell.Key{Chord: "w", Label: "pick watch", Help: "pick for the right panel", Do: v.pick})
	default:
		keys = append(keys, occ.Keys()...)
	}
	keys = append(keys, v.own()...)
	if _, ok := occ.(fleetSide); ok {
		keys = append(keys, v.tableKeys()...)
	}
	if t, ok := occ.(Typer); ok {
		keys = append(keys, v.typed(t, keys)...)
	}
	if onMirror && v.focus == Watch {
		keys = append(keys, v.readOnly(ms, keys)...)
	}
	return v.hints(v.guard(keys))
}

// chipOrder is the keys the header has chips for, the ones that fill and move between the panels
// first. `?` lists every key, these on top.
var chipOrder = []shell.Chord{"enter", "w", "f", "tab", "d", "z", "x", "|", "c", "a", "g", "]", "pgup", "pgdown", "y"}

// hints orders the header's chips and leaves out those that would not help now.
func (v *View) hints(keys []shell.Key) []shell.Key {
	one := v.oneFits()
	for i := range keys {
		k := &keys[i]
		k.Hint = slices.Index(chipOrder, k.Chord) + 1
		if k.Hint == 0 || k.Label == ReadOnlyLabel || k.Label == armsLabel || (k.Chord == "x" && !v.canSwap()) ||
			(k.Chord == "]" && len(v.watchList) == 0) { // it could only say that the list is empty
			k.Hint = -1
		}
		if one && (k.Chord == "z" || k.Chord == "|") { // they could only say that one panel fits
			k.Hint = -1
		}
	}
	return keys
}

// canSwap reports whether `x` would swap the sides now.
func (v *View) canSwap() bool {
	return v.sides[Work].CanSit(Watch) && v.sides[Watch].CanSit(Work)
}

// own are decision 4's keys of the two-up itself.
func (v *View) own() []shell.Key {
	keys := []shell.Key{
		{Chord: "]", Label: "next watched", Do: func(c shell.Ctx) { v.cycle(c, 1) }},
		{Chord: "[", Label: "prev watched", Do: func(c shell.Ctx) { v.cycle(c, -1) }},
		{Chord: "alt+]", Label: "next watched", Do: func(c shell.Ctx) { v.cycle(c, 1) }},
		{Chord: "alt+[", Label: "prev watched", Do: func(c shell.Ctx) { v.cycle(c, -1) }},
		{Chord: "x", Label: "swap", Do: v.swap},
		{Chord: "|", Label: "side/stack", Do: v.flip},
		{Chord: "<", Label: "divider ←", Do: func(c shell.Ctx) { v.resize(c, -1) }},
		{Chord: ">", Label: "divider →", Do: func(c shell.Ctx) { v.resize(c, 1) }},
		{Chord: "=", Label: "even", Help: "panels of equal size", Do: v.even},
		{Chord: "z", Label: "zoom", Do: v.toggleZoom},
		{Chord: "c", Label: "conductor", Help: "Conductor in the left panel", Do: v.conductor},
		{Chord: "tab", Label: "other panel", Do: v.tab},
	}
	if _, ok := v.sides[Work].(fleetSide); !ok {
		keys = append(keys, shell.Key{Chord: "f", Label: "session list", Do: v.fleetHere})
	}
	if v.fs.held != nil {
		keys = append(keys, shell.Key{Chord: FollowChord, Label: "follow focus", Help: "show fleet's focus in the left panel", Do: v.follow})
	}
	return keys
}

// tableKeys are the cursor, sort and host keys of the fleet list. The two-up is not a
// shell.Tabular, because its table comes and goes with the focus, so it lists them itself.
func (v *View) tableKeys() []shell.Key {
	t := v.fleet.Table()
	move := func(label string, d func() int) shell.Key {
		return shell.Key{Label: label, Do: func(c shell.Ctx) {
			before, _ := t.Selected()
			t.Move(d())
			if after, _ := t.Selected(); after.Key == before.Key {
				if d() < 0 {
					c.Flash(listName + ": first row")
				} else {
					c.Flash(listName + ": last row")
				}
			}
		}}
	}
	page := func() int { return max(v.rects.Left.H-3, 1) }
	keys := []shell.Key{}
	for _, k := range []struct {
		chord, label string
		d            func() int
	}{
		{"up", "up", func() int { return -1 }},
		{"down", "down", func() int { return 1 }},
		{"k", "up", func() int { return -1 }},
		{"j", "down", func() int { return 1 }},
		{"pgup", "page up", func() int { return -page() }},
		{"pgdown", "page down", func() int { return page() }},
		{"home", "first row", func() int { return -t.Len() - 1 }},
		{"end", "last row", func() int { return t.Len() + 1 }},
	} {
		key := move(k.label, k.d)
		key.Chord = k.chord
		keys = append(keys, key)
	}
	for _, col := range t.Columns() {
		letter := col.Letter
		keys = append(keys, shell.Key{Chord: shell.SortChord(letter), Label: "sort by " + col.Title,
			Do: func(shell.Ctx) { t.Sort(letter) }})
	}
	if t.HostDigits() {
		for d := 0; d <= 9; d++ {
			label := "all hosts"
			if d > 0 {
				label = "host " + strconv.Itoa(d)
				if f := t.Favourites(); d <= len(f) {
					label = sanitize.Name(f[d-1])
				}
			}
			keys = append(keys, shell.Key{Chord: strconv.Itoa(d), Label: label, Do: func(c shell.Ctx) {
				if d == 0 && t.Host() == "" {
					c.Flash(listName + ": every host is shown")
					return
				}
				if err := t.PickHost(d); err != nil {
					c.Flash(err.Error())
				}
			}})
		}
	}
	return keys
}

// readOnly are the printable chords no other key takes, each refused by the mirror: focus moves
// to the work side and the key goes nowhere (decision 5).
func (v *View) readOnly(ms *mirrorSide, taken []shell.Key) []shell.Key {
	used := map[shell.Chord]bool{}
	for _, c := range shell.Globals {
		used[c] = true
	}
	for _, k := range taken {
		used[k.Chord] = true
	}
	var out []shell.Key
	for _, c := range printables {
		if used[c] {
			continue
		}
		group := PrintableGroup
		if rowVerb(c) {
			group = ""
		}
		out = append(out, shell.Key{Chord: c, Label: ReadOnlyLabel, Group: group, Do: func(ctx shell.Ctx) {
			r := ms.m.Press(c, ctx)
			if r.MoveFocus {
				v.setFocus(Work)
			}
			if r.Status != "" {
				ctx.Flash(r.Status)
			}
		}})
	}
	return out
}

func (v *View) setFocus(p Place) {
	v.focus = p
}

// toRoot pops back to the two-up when a verb was used from a pushed view (`:fleet`).
func toRoot(c shell.Ctx) {
	st, ok := c.(interface{ Stack() []shell.View })
	if !ok {
		return
	}
	for n := len(st.Stack()); n > 1; n-- {
		c.Pop()
	}
}

// Focus is the fleet's `enter`: the row becomes the work side, a mirror with the keyboard. It
// writes nothing (decision 7: the eye's own work side only).
func (v *View) Focus(c shell.Ctx, t stemd.Target, key string) {
	if v.isInside(t) {
		toRoot(c)
		c.Flash(keyName(t) + ": " + InsideRefusal)
		return
	}
	if cur, ok := v.sides[Work].Target(); ok && cur == t {
		v.focus = Work
		toRoot(c)
		c.Flash("already focused: " + key)
		return
	}
	v.back = nil
	v.put(Work, v.workSide(t, key))
	v.focus = Work
	v.zoom = false
	toRoot(c)
	v.changed()
}

// Watch is the fleet's `w`: the row goes on the watch side.
func (v *View) Watch(c shell.Ctx, t stemd.Target, key string) {
	toRoot(c)
	if v.isInside(t) {
		c.Flash(keyName(t) + ": " + InsideRefusal)
		return
	}
	if cur, ok := v.sides[Work].Target(); ok && cur == t {
		c.Flash(key + " is in " + v.workPanel())
		return
	}
	if cur, ok := v.sides[Watch].Target(); ok && cur == t {
		if s := v.hiddenWatch(); s != "" {
			c.Flash(s)
			return
		}
		c.Flash("already watching " + key)
		return
	}
	v.put(Watch, v.newMirror(t, Watch, key))
	v.changed()
	if s := v.hiddenWatch(); s != "" {
		c.Flash(s)
	}
}

// Detail is the fleet's `d`: session detail (RO-13), through Options.Detail.
func (v *View) Detail(c shell.Ctx, t stemd.Target, key string) {
	if v.o.Detail != nil {
		v.o.Detail(c, t, key)
		return
	}
	c.Flash("detail " + key + ": not in this build yet (RO-13)")
}

// pick is `w` on a focused mirror: the watch picker (RO-05), pushed over the two-up and drawn
// on the watch side; `esc` pops it and the current watch is kept.
func (v *View) pick(c shell.Ctx) {
	paint := shell.PainterOf(c)
	if paint == nil {
		paint = v.paint
	}
	c.Push(picker.New(picker.Options{
		Painter:    paint,
		Favourites: v.o.Favourites,
		Data:       func() fleet.Data { return v.data },
		Work:       func() (stemd.Target, bool) { return v.sides[Work].Target() },
		List:       v.WatchList,
		SetList:    v.SetWatchList,
		Watch:      v.Watch,
		Detail:     v.Detail,
		Draw:       v.drawPicker,
	}))
}

// fleetHere puts the fleet list back on the work side.
func (v *View) fleetHere(c shell.Ctx) {
	v.back = nil
	v.put(Work, fleetSide{v.fleet})
	v.focus = Work
	v.changed()
}

func (v *View) cycle(c shell.Ctx, d int) {
	n := len(v.watchList)
	if n == 0 {
		c.Flash("the watch list is empty (the picker's + adds to it)")
		return
	}
	cur, _ := v.sides[Watch].Target()
	i := -1
	for j, t := range v.watchList {
		if t == cur {
			i = j
		}
	}
	switch {
	case i < 0 && d > 0:
		i = 0
	case i < 0:
		i = n - 1
	default:
		i = ((i+d)%n + n) % n
	}
	// From i on, the first entry that is running and not on the work side; one passed over is
	// named, with why, the first time (RO-05).
	running := v.running()
	work, onWork := v.sides[Work].Target()
	var skipped []string
	unknown := false // one passed over may be running
	skip := func(t stemd.Target, why string) {
		if v.skipped[t] == why {
			return
		}
		if v.skipped == nil {
			v.skipped = map[stemd.Target]string{}
		}
		v.skipped[t] = why
		skipped = append(skipped, "skipped "+keyName(t)+" ("+why+")")
	}
	for range n {
		next := v.watchList[i]
		switch {
		case next == cur:
		case onWork && next == work:
			skip(next, "in "+v.workPanel())
		case v.isInside(next):
			skip(next, InsideRefusal)
		case !running(next) && !v.known(next):
			unknown = true
			skip(next, "state not read")
		case !running(next):
			skip(next, "not running")
		default:
			delete(v.skipped, next)
			v.put(Watch, v.newMirror(next, Watch, ""))
			v.changed()
			if s := v.hiddenWatch(); s != "" { // first, so that a narrow line keeps the key
				skipped = append([]string{s}, skipped...)
			}
			if len(skipped) > 0 {
				c.Flash(strings.Join(skipped, "; "))
			}
			return
		}
		i = ((i+d)%n + n) % n
	}
	switch {
	case len(skipped) > 0:
		c.Flash(strings.Join(skipped, "; "))
	case n == 1 && v.watchList[0] == cur:
		c.Flash("only " + keyName(cur) + " is in the watch list")
	case unknown:
		c.Flash("no other watched session is known to run")
	default:
		c.Flash("no other watched session is running")
	}
}

// known reports whether the state of t was read: by the list's own word, where the list has t.
func (v *View) known(t stemd.Target) bool {
	if r, ok := v.row(t); ok {
		return r.State() != fleet.NotRead
	}
	return told(v.data, t)
}

// running reports whether the fleet has a target live. Before the first read every one is.
func (v *View) running() func(stemd.Target) bool {
	if !v.loaded {
		return func(stemd.Target) bool { return true }
	}
	live := map[stemd.Target]bool{}
	for _, r := range fleet.Rows(v.data) {
		live[r.Target] = live[r.Target] || r.Live
	}
	return func(t stemd.Target) bool { return live[t] }
}

// swap is `x`: the occupants change sides when both may sit on the other (decision 2).
func (v *View) swap(c shell.Ctx) {
	w, r := v.sides[Work], v.sides[Watch]
	if !w.CanSit(Watch) {
		c.Flash("x: the " + listName + " stays in " + v.workPanel())
		return
	}
	if !r.CanSit(Work) {
		c.Flash("x: nothing is watched")
		return
	}
	v.sides[Work], v.sides[Watch] = r, w
	v.workAt, v.watchAt = v.watchAt, v.workAt
	v.back = nil
	v.fs.unarmed = false // he made this switch
	v.dropShown()
	v.names()
	v.changed()
}

func (v *View) flip(c shell.Ctx) {
	if v.onePanel(c) {
		return
	}
	if v.orient == state.OrientStack {
		v.orient = state.OrientSide
	} else {
		v.orient = state.OrientStack
	}
	if v.termW < layout.SideFromWidth {
		if v.orient == state.OrientSide {
			c.Flash("side by side is saved; under 100 columns the sides stay stacked")
		} else {
			c.Flash("already stacked; saved for 100 columns and wider too")
		}
	}
	v.changed()
}

func (v *View) resize(c shell.Ctx, steps int) {
	in := v.input()
	r := layout.Split(v.termW, v.termH, in)
	if r.Divider.Empty() {
		c.Flash("no divider to move while one side is shown")
		return
	}
	next := layout.Resize(v.termW, v.termH, in, steps)
	if next == v.ratio {
		c.Flash("the divider is at its limit")
		return
	}
	v.ratio = next
	v.changed()
}

func (v *View) even(c shell.Ctx) {
	if v.onePanel(c) {
		return
	}
	next := layout.Even(v.termW, v.termH, v.input())
	if next == v.ratio {
		c.Flash("already even")
		return
	}
	v.ratio = next
	v.changed()
}

func (v *View) toggleZoom(c shell.Ctx) {
	if v.onePanel(c) {
		return
	}
	v.zoom = !v.zoom
}

// onePanelText is what a key that arranges two panels says in a terminal with room for one.
const onePanelText = "one panel fits here: tab shows the other"

// oneFits reports a terminal with room for one panel (tabs).
func (v *View) oneFits() bool {
	return layout.Split(v.termW, v.termH, v.input()).Mode == layout.ModeTabs
}

// onePanel is oneFits for a key that arranges two panels, and says so: the key changes nothing.
func (v *View) onePanel(c shell.Ctx) bool {
	if !v.oneFits() {
		return false
	}
	c.Flash(onePanelText)
	return true
}

func (v *View) tab(shell.Ctx) { v.focus = v.focus.other() }

// conductor is `c`: the Conductor on the work side; pressed again, what was there before
// (decision 12). Refused for the session the eye runs inside.
func (v *View) conductor(c shell.Ctx) {
	ct, ok := conductor(v.data)
	if !ok {
		c.Flash("c: no Conductor in the fleet")
		return
	}
	if cur, on := v.sides[Work].Target(); on && cur == ct {
		if v.back == nil {
			v.focus = Work
			c.Flash("the Conductor is in " + v.workPanel())
			return
		}
		b := v.back
		v.back = nil
		if b.fleet {
			v.put(Work, fleetSide{v.fleet})
		} else {
			v.put(Work, v.workSide(b.t, b.key))
		}
		v.focus = Work
		v.changed()
		return
	}
	if v.isInside(ct) {
		c.Flash(keyName(ct) + ": " + InsideRefusal)
		return
	}
	switch s := v.sides[Work].(type) {
	case fleetSide:
		v.back = &back{fleet: true}
	case *mirrorSide:
		v.back = &back{t: s.m.Target(), key: s.key}
	default:
		v.back = nil
	}
	v.put(Work, v.workSide(ct, ""))
	v.focus = Work
	v.zoom = false
	v.changed()
}
