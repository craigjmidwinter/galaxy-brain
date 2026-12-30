package twoup

// The focus contract (EPIC-read-only RO-07; decision 7 in full, decision 12's last point; review
// M5). A `focus` line from the bus re-aims the work side; it is held while the operator is busy,
// never applied by the clock to a session showing a dialog, and after any switch he did not make
// the work side is unarmed: the first printable key or Enter reaches nothing and arms it.
//
// Everything here runs on the UI's goroutine. The clock is Options.Now; the end of a hold's quiet
// arrives as a Tick, which Options.Wake asks for.

import (
	"strings"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/layout"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/events"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// The focus contract's times.
const (
	// QuietFor is how long without a key before a held switch is applied by the clock.
	QuietFor = 3 * time.Second
	// BothWithin: a focus line and a watch-list change this close say both changed, once.
	BothWithin = time.Second
	// NoteFor is how long a focus note stays on the notice line (as long as a flash).
	NoteFor = shell.FlashFor
)

// FollowChord applies a held focus switch. It is listed only while one is held.
const FollowChord = "shift+F"

// FocusSources are the bus sources a focus line is taken from: `stem-focus`, and the eye's own
// if SC-12 is ever built.
var FocusSources = []stemd.Name{"stem-focus", "eye"}

// InsideRefusal is what the eye says of a target that is the session it runs inside.
const InsideRefusal = "this is the session you are in"

// The pane class a switch is never applied to by the clock.
const dialogClass stemd.Name = "dialog"

// FocusMsg is a focus fact for the two-up.
type FocusMsg struct {
	// Focus is `GET /api/focus` (Start) or a `focus` line of the bus.
	Focus stemd.Focus
	// Start marks the start-up read, which the state file's work target may outrank.
	Start bool
	// Off, when set, says why focus is not followed (the preview: "not on the live pin"). The
	// two-up says `focus: <Off>` once and ignores every later focus fact.
	Off string
}

// Tick is the clock's turn: a held switch whose quiet has run out may now apply.
type Tick struct{}

// Typer is an occupant that takes typed keys to its session: WR-02's send box, ET-03's terminal,
// and in this epic the tests' stub. The two-up lists every printable chord and Enter that no other
// key takes and gives them to Type, except while the work side is unarmed, and except while the
// screen has not yet shown the occupant as the one with the keyboard.
type Typer interface {
	Side
	// Type delivers one key, a printable chord or "enter", to the session.
	Type(c shell.Chord)
	// Pending reports unsent input: a held switch then waits for F.
	Pending() bool
}

// hold is a focus switch not yet applied.
type hold struct {
	t stemd.Target
	// offer: the start-up line the state file outranked; only F applies it.
	offer bool
	// onlyF: the clock found input pending or a dialog; only F applies it now.
	onlyF bool
}

// drawn is the focused side as the last frame showed it.
type drawn struct {
	ok    bool
	place Place
	t     stemd.Target
	has   bool // the occupant shows a target
}

type focusState struct {
	off     bool
	lastKey time.Time
	held    *hold
	// unarmed: the work side changed by a switch he did not make; warned: the header has drawn
	// `now typing into <x>` since.
	unarmed, warned bool
	// spent: the key message now being handled armed the side; the rest of its chords reach nothing.
	spent bool
	drawn drawn

	note      string
	noteUntil time.Time

	ignored int       // focus lines naming a session the fleet does not have (eye-go doctor)
	waiting *FocusMsg // a start-up read that came before the first fleet read

	// The last focus line and watch-list change, for the line that says both changed.
	focusAt, watchAt time.Time
	focusName        string
}

// FocusIgnored is how many focus lines named a session the fleet does not have.
func (v *View) FocusIgnored() int { return v.fs.ignored }

// Held is the target of a held focus switch, if any.
func (v *View) Held() (stemd.Target, bool) {
	if v.fs.held == nil {
		return stemd.Target{}, false
	}
	return v.fs.held.t, true
}

// Unarmed reports that the work side changed by a switch the operator did not make and no key
// has armed it yet.
func (v *View) Unarmed() bool { return v.fs.unarmed }

// Inside is the session the eye runs inside, "" when it cannot be told.
func (v *View) Inside() stemd.Name {
	if v.o.Inside != "" {
		return v.o.Inside
	}
	if v.o.Ancestor == nil || v.data.Fleet == nil {
		return ""
	}
	for _, r := range v.data.Fleet.Agents {
		if pid, ok := r.PanePID.Get(); ok && pid > 1 && v.o.Ancestor(pid) {
			return r.Session
		}
	}
	return ""
}

// isInside reports that t is the session the eye runs inside (decision 12): refused on either
// side, whoever asked.
func (v *View) isInside(t stemd.Target) bool {
	in := v.Inside()
	if in == "" || t.Session != in {
		return false
	}
	return t.Host == "" || t.Host == self(v.data)
}

// ejectInside takes the session the eye runs inside off either side (a restored target, or one
// the eye learnt it is inside only from this read).
func (v *View) ejectInside() {
	for _, p := range []Place{Work, Watch} {
		t, ok := v.sides[p].Target()
		if !ok || !v.isInside(t) {
			continue
		}
		if p == Work {
			v.back = nil
			v.put(Work, fleetSide{v.fleet})
		} else {
			v.put(Watch, v.empty())
		}
		v.changed()
		v.say(keyName(t) + ": " + InsideRefusal)
	}
	if h := v.fs.held; h != nil && v.isInside(h.t) {
		v.fs.held = nil
	}
}

// workSide is the work side's occupant for t: a mirror (the tests' stub in their place).
func (v *View) workSide(t stemd.Target, key string) Side {
	if v.makeWork != nil {
		return v.makeWork(t, key)
	}
	return v.newMirror(t, Work, key)
}

// say puts a note on the notice line for NoteFor.
func (v *View) say(msg string) {
	v.fs.note = sanitize.Line(msg)
	v.fs.noteUntil = v.o.Now().Add(NoteFor)
}

// onBus takes the live `focus` lines of a bus message. The backfill (Replace) is history:
// /api/focus said where focus was at the start.
func (v *View) onBus(d events.Data) {
	if d.Replace {
		return
	}
	for _, e := range d.Events {
		// A mirrored line (it has an origin) is another host's focus, not this one's (RO-07), as
		// stemd's own focus fold rules for /api/focus.
		if e.Kind != stemd.EventLine || e.State != "focus" || e.Origin != "" {
			continue
		}
		v.onFocus(FocusMsg{Focus: stemd.Focus{Session: e.Session, TS: e.TS, Source: e.Source}})
	}
}

func fromSource(s stemd.Name) bool {
	for _, ok := range FocusSources {
		if s == ok {
			return true
		}
	}
	return false
}

// onFocus takes one focus fact.
func (v *View) onFocus(m FocusMsg) {
	if m.Off != "" {
		if !v.fs.off {
			v.say("focus: " + m.Off)
		}
		v.fs.off, v.fs.held, v.fs.waiting = true, nil, nil
		return
	}
	f := m.Focus
	if v.fs.off || f.Session == "" || !fromSource(f.Source) {
		return
	}
	if !v.loaded {
		v.fs.waiting = &m
		return
	}
	t := stemd.Target{Session: f.Session}
	if _, found := v.row(t); !found {
		v.fs.ignored++
		return
	}
	if v.isInside(t) {
		v.say(keyName(t) + ": " + InsideRefusal)
		return
	}
	if v.workShows(t) {
		v.fs.held = nil
		return
	}
	if m.Start {
		// The state file's work target wins when it is newer than the line.
		if _, ok := v.sides[Work].Target(); ok && !v.workAt.Before(unix(f.TS)) {
			v.fs.held = &hold{t: t, offer: true}
			return
		}
		v.fs.held = &hold{t: t}
		v.tryApply()
		return
	}
	now := v.o.Now()
	v.fs.focusAt, v.fs.focusName = now, keyName(t)
	v.both()
	v.fs.held = &hold{t: t}
	v.tryApply()
}

// focusDataArrived replays a start-up read that waited for the fleet, and re-tries a hold.
func (v *View) focusDataArrived() {
	if w := v.fs.waiting; w != nil {
		v.fs.waiting = nil
		v.onFocus(*w)
		return
	}
	v.tryApply()
}

// watchListChanged notes a change of the watch list, for the line that says both changed.
func (v *View) watchListChanged() {
	v.fs.watchAt = v.o.Now()
	v.both()
}

// both says once that a focus line and a watch-list change landed within BothWithin.
func (v *View) both() {
	f, w := v.fs.focusAt, v.fs.watchAt
	if f.IsZero() || w.IsZero() {
		return
	}
	if d := f.Sub(w); d > BothWithin || d < -BothWithin {
		return
	}
	v.say("focus → " + v.fs.focusName + " and the watch list changed")
	v.fs.focusAt, v.fs.watchAt = time.Time{}, time.Time{}
}

// class is t's pane class as the latest fleet read has it. It is read anew at every try, the
// Tick's included, so a dialog that a read since the hold has shown stops the switch. The newest
// data there is comes from the wiring's 2 s poll: a dialog that appeared after the last read is
// not seen, and the switch then applies (with the side unarmed, so no key reaches the dialog
// before `now typing into <x>` has been drawn). Of several windows it is the one that needs him
// most, as in the list: a dialog in any of them holds.
func (v *View) class(t stemd.Target) stemd.Name {
	h, _ := lookup(v.data, t)
	return h.Class
}

// pending reports unsent input on the work side or in the shell's prompt.
func (v *View) pending() bool {
	if t, ok := v.sides[Work].(Typer); ok && t.Pending() {
		return true
	}
	return v.o.Typing != nil && v.o.Typing()
}

// workShows reports whether the work side shows t. A target that names this machine is the same as one
// with no host.
func (v *View) workShows(t stemd.Target) bool {
	cur, ok := v.sides[Work].Target()
	me := self(v.data)
	if cur.Host == me {
		cur.Host = ""
	}
	if t.Host == me {
		t.Host = ""
	}
	return ok && cur == t
}

// dropShown drops a held switch that waits for F alone once he has put its session on the work side
// himself. One that the clock may still apply is left to tryApply.
func (v *View) dropShown() {
	if h := v.fs.held; h != nil && (h.offer || h.onlyF) && v.workShows(h.t) {
		v.fs.held = nil
	}
}

// tryApply applies a held switch if the clock may: QuietFor without a key, no input pending,
// and the target, read now, not showing a dialog. Pending input or a dialog leave it to F.
func (v *View) tryApply() {
	h := v.fs.held
	if h == nil || h.offer || h.onlyF || v.fs.off {
		return
	}
	if _, found := v.row(h.t); !found || v.isInside(h.t) {
		v.fs.held = nil
		return
	}
	if v.pending() || v.class(h.t) == dialogClass {
		h.onlyF = true
		return
	}
	if !v.fs.lastKey.IsZero() {
		if left := QuietFor - v.o.Now().Sub(v.fs.lastKey); left > 0 {
			if v.o.Wake != nil {
				v.o.Wake(left)
			}
			return
		}
	}
	v.applyFocus(h.t, false)
}

// follow is F: the held switch, applied by his own key (so the side is armed).
func (v *View) follow(c shell.Ctx) {
	h := v.fs.held
	if h == nil {
		c.Flash("no focus switch is held")
		return
	}
	v.fs.held = nil
	if _, found := v.row(h.t); !found {
		c.Flash(keyName(h.t) + GoneLine)
		return
	}
	if v.isInside(h.t) {
		c.Flash(keyName(h.t) + ": " + InsideRefusal)
		return
	}
	v.applyFocus(h.t, true)
}

// dismiss is esc on a held switch: it is dropped; the next focus line is honoured.
func (v *View) dismiss() { v.fs.held = nil }

// applyFocus puts t on the work side with the keyboard. mine: the operator's own key did it.
// The watch side is never moved.
func (v *View) applyFocus(t stemd.Target, mine bool) {
	v.fs.held = nil
	if cur, ok := v.sides[Work].Target(); !ok || cur != t {
		v.back = nil
		v.put(Work, v.workSide(t, ""))
		v.changed()
	}
	v.focus = Work
	v.zoom = false
	v.fs.unarmed = !mine
	v.fs.warned = false
}

// Intercept is the wiring's look at every key message, as the chords the shell will split it into,
// before the shell's (cmd/eye-go). It is called once per key message, which is what bounds the arming
// swallow. It notes that he pressed a key, and onTop (the two-up on top, the prompt closed) a lone
// `esc` dismisses a held switch, which the shell then does not see. A filter in force goes first: the
// screen says that esc clears it. It reports whether the key message was taken.
func (v *View) Intercept(cs []shell.Chord, onTop bool) bool {
	v.fs.spent = false
	if len(cs) == 0 {
		return false
	}
	v.noteKey()
	if onTop && len(cs) == 1 && cs[0] == "esc" && v.fs.held != nil && v.FilterText() == "" {
		v.dismiss()
		return true
	}
	return false
}

func (v *View) noteKey() { v.fs.lastKey = v.o.Now() }

// isTyping reports a chord that types: a printable one, or Enter.
func isTyping(c shell.Chord) bool {
	if c == "enter" || c == "space" {
		return true
	}
	if strings.HasPrefix(c, "shift+") && len(c) == len("shift+")+1 {
		return true
	}
	return len(c) == 1 && c[0] >= '!' && c[0] <= '~'
}

// typed are the keys a Typer on the focused side takes: every printable chord and Enter that
// nothing else listed takes.
func (v *View) typed(t Typer, taken []shell.Key) []shell.Key {
	used := map[shell.Chord]bool{}
	for _, c := range shell.Globals {
		used[c] = true
	}
	for _, k := range taken {
		used[k.Chord] = true
	}
	var out []shell.Key
	for _, c := range append([]shell.Chord{"enter"}, printables...) {
		if used[c] {
			continue
		}
		out = append(out, shell.Key{Chord: c, Label: "type", Do: func(ctx shell.Ctx) { v.deliver(t, c, ctx) }})
	}
	return out
}

// deliver hands c to t, but only if the last frame showed t as the side with the keyboard: a key
// is never sent to a session the screen did not name when he pressed it.
func (v *View) deliver(t Typer, c shell.Chord, ctx shell.Ctx) {
	tg, has := t.Target()
	d := v.fs.drawn
	if !d.ok || d.place != v.focus || v.sides[v.focus] != Side(t) || d.has != has || d.t != tg {
		ctx.Flash("not sent: the screen had not shown " + keyName(tg) + " yet")
		return
	}
	t.Type(c)
}

// guard wraps the keys: each notes that he pressed a key, and while the work side is unarmed and
// has the keyboard, every typing chord is swallowed instead (M5). The first one arms the side if
// the header has shown `now typing into <x>`; until it has, every one is swallowed. The key message
// that arms is swallowed whole: its later chords keep their labels and do nothing.
func (v *View) guard(keys []shell.Key) []shell.Key {
	swallow := v.fs.unarmed && v.focus == Work
	spent := !swallow && v.fs.spent
	out := make([]shell.Key, 0, len(keys))
	seen := map[shell.Chord]bool{}
	for _, k := range keys {
		seen[k.Chord] = true
		switch {
		case swallow && isTyping(k.Chord):
			k = v.swallowKey(k.Chord)
		case spent && isTyping(k.Chord):
			k.Do, k.Needs = func(shell.Ctx) {}, ""
		case k.Do != nil:
			do := k.Do
			k.Do = func(c shell.Ctx) {
				v.noteKey()
				do(c)
			}
		}
		out = append(out, k)
	}
	if swallow {
		reserved := map[shell.Chord]bool{}
		for _, c := range shell.Globals {
			reserved[c] = true
		}
		for _, c := range append([]shell.Chord{"enter"}, printables...) {
			if !seen[c] && !reserved[c] {
				out = append(out, v.swallowKey(c))
			}
		}
	}
	return out
}

// armsLabel is the help line of a key that only arms the work side.
const armsLabel = "arms the work side"

func (v *View) swallowKey(c shell.Chord) shell.Key {
	return shell.Key{Chord: c, Label: armsLabel, Do: func(shell.Ctx) {
		v.noteKey()
		if v.fs.warned {
			v.fs.unarmed, v.fs.spent = false, true
		}
	}}
}

// drew records the focused side as this frame shows it.
func (v *View) drew() {
	t, has := v.sides[v.focus].Target()
	v.fs.drawn = drawn{ok: true, place: v.focus, t: t, has: has}
}

// warning is the header's first line while the work side is unarmed: `now typing into <x>` in
// the warning colour.
func (v *View) warning(w, h int) (string, bool) {
	if !v.fs.unarmed || tooSmall(w, h) {
		return "", false
	}
	name := "fleet"
	if t, ok := v.sides[Work].Target(); ok {
		name = tabName(t)
	}
	v.fs.warned = true
	return v.paint.Paint("warning", table.Truncate("now typing into "+name, w)), true
}

// heldLine is what the notice line says of a held switch.
func (v *View) heldLine() string {
	h := v.fs.held
	if h == nil {
		return ""
	}
	name := tabName(h.t)
	switch {
	case h.offer:
		work, _ := v.panelNames()
		return FollowChord + ": show " + name + " (fleet's focus) in the " + work + " panel"
	case v.class(h.t) == dialogClass:
		return "focus → " + name + " held: it is showing a dialog (shift+F to switch)"
	}
	if v.FilterText() != "" { // esc clears the filter first
		return "focus → " + name + " held (press shift+F to switch)"
	}
	return "focus → " + name + " held (press shift+F to switch, esc to dismiss)"
}

// notice is the line above the status line: a held switch, a focus note, a session out of sight that
// needs him, a hidden side's ask. The first are cut last.
func (v *View) notice(r layout.Rects) string {
	var parts []string
	if s := v.heldLine(); s != "" {
		parts = append(parts, s)
	}
	if v.fs.note != "" && v.o.Now().Before(v.fs.noteUntil) {
		parts = append(parts, v.fs.note)
	}
	if s := v.needsElsewhere(r); s != "" {
		parts = append(parts, s)
	}
	if s := v.hiddenAsk(r); s != "" {
		parts = append(parts, s)
	}
	return strings.Join(parts, " · ")
}

// waits reports that notice's line tells of a session that needs him.
func (v *View) waits(r layout.Rects) bool {
	h := v.fs.held
	return (h != nil && !h.offer && v.class(h.t) == dialogClass) || v.needsElsewhere(r) != "" || v.hiddenAsk(r) != ""
}
