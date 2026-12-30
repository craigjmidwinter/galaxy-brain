package twoup

import (
	"fmt"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// listName is what the screen calls the fleet list.
const listName = "session list"

// fleetSide is the fleet list (RO-01). It sits on the work side only.
type fleetSide struct{ v *fleet.View }

func (f fleetSide) Keys() []shell.Key            { return f.v.Keys() }
func (f fleetSide) CanSit(p Place) bool          { return p == Work }
func (f fleetSide) Target() (stemd.Target, bool) { return stemd.Target{}, false }

// Title says when rows are filtered out, also while the other side has the keyboard.
func (f fleetSide) Title() string {
	t := f.v.Table()
	title := listName
	if t.Host() != "" {
		title += " on " + table.Clean(t.Host())
	}
	if t.Filter().Active() {
		title += " /" + table.Clean(t.Filter().Text())
	}
	if title == listName {
		return title
	}
	return fmt.Sprintf("%s · %d of %d", title, t.Len(), t.Total())
}

func (f fleetSide) Body(w, h int) []string {
	if w <= 0 || h <= 0 {
		return nil
	}
	return strings.Split(f.v.View(w, h), "\n")
}

// mirrorSide is a mirror of one session (RO-02). It may sit on either side.
type mirrorSide struct {
	m   *mirror.Model
	sub Sub
	key string // the fleet row's key it was chosen from, for messages
	// missing: the fleet no longer has the target (a restored target that ended). The mirror
	// shows gone and the box says how to choose another, never an empty box.
	missing bool
}

func (s *mirrorSide) Title() string                { return s.m.BorderTitle() }
func (s *mirrorSide) Keys() []shell.Key            { return s.m.Keys() }
func (s *mirrorSide) CanSit(Place) bool            { return true }
func (s *mirrorSide) Target() (stemd.Target, bool) { return s.m.Target(), true }

// GoneLine follows a session's name on the line a mirror shows when the fleet no longer has it, and
// in the flash of a held focus switch to it. `eye-go watch` (RO-11) finds the line by it.
const GoneLine = " is gone: the fleet no longer has it"

func (s *mirrorSide) Body(w, h int) []string {
	body := s.m.Body(w, h)
	if !s.missing || len(body) < 2 {
		return body
	}
	name := sanitize.Name(s.m.Target().Session)
	hint := "w: watch another session"
	if s.m.Side() == mirror.Work {
		hint = "f: the session list, to choose another"
	}
	lines := []string{"", "  " + name + GoneLine, "  " + hint}
	for i := 1; i < len(body); i++ {
		body[i] = ""
		if i-1 < len(lines) {
			body[i] = table.Truncate(lines[i-1], w)
		}
	}
	return body
}

// pickerSide is the watch picker's box (RO-05); the picker view has the keys.
type pickerSide struct {
	title string
	body  func(w, h int) []string
}

func (p pickerSide) Title() string              { return p.title }
func (p pickerSide) Body(w, h int) []string     { return p.body(w, h) }
func (pickerSide) Keys() []shell.Key            { return nil }
func (pickerSide) CanSit(p Place) bool          { return p == Watch }
func (pickerSide) Target() (stemd.Target, bool) { return stemd.Target{}, false }

// emptySide is the watch side with nothing watched. list: the session list is on the work side.
type emptySide struct{ list func() bool }

func (emptySide) Title() string                { return "◉ watching nothing" }
func (emptySide) Keys() []shell.Key            { return nil }
func (emptySide) CanSit(p Place) bool          { return p == Watch }
func (emptySide) Target() (stemd.Target, bool) { return stemd.Target{}, false }
func (e emptySide) Body(w, h int) []string {
	tip := "  Tip: w picks a session to put here"
	if e.list != nil && e.list() {
		tip = "  Tip: w puts the highlighted row here"
	}
	lines := []string{"", "  nothing is watched", tip}
	for i := range lines {
		lines[i] = table.Truncate(lines[i], w)
	}
	if len(lines) > h {
		lines = lines[:max(h, 0)]
	}
	return lines
}
