package twoup

import (
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/layout"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// How to put a session in either panel, in plain words: the line at the bottom, the top of `?` and
// the empty panel's tip. The operator asked for all three.
var (
	_ shell.Footer     = (*View)(nil)
	_ shell.HelpLeader = (*View)(nil)
	_ shell.PanelNamer = (*View)(nil)
)

func (v *View) empty() emptySide { return emptySide{list: v.listShown} }

func (v *View) listShown() bool {
	_, ok := v.sides[Work].(fleetSide)
	return ok
}

// panelNames are what the two panels are called as they lie now.
func (v *View) panelNames() (work, watch string) {
	switch layout.Split(v.termW, v.termH, v.input()).Mode {
	case layout.ModeStack:
		return "TOP", "BOTTOM"
	case layout.ModeTabs:
		return "FIRST", "SECOND"
	}
	return "LEFT", "RIGHT"
}

// PanelNames is panelNames in lower case, for `?` (shell.PanelNamer).
func (v *View) PanelNames() (work, watch string) {
	work, watch = v.panelNames()
	return strings.ToLower(work), strings.ToLower(watch)
}

// workPanel is what a message calls the work side: "the left panel".
func (v *View) workPanel() string {
	work, _ := v.panelNames()
	return "the " + strings.ToLower(work) + " panel"
}

// hiddenWatch is what a key that fills the watch side says while that side is not drawn (z, tabs), ""
// when it is. It asks Split, not v.rects: the picker draws both sides whatever the zoom.
func (v *View) hiddenWatch() string {
	t, ok := v.sides[Watch].Target()
	if !ok || !layout.Split(v.termW, v.termH, v.input()).Right.Empty() {
		return ""
	}
	_, watch := v.PanelNames()
	return watch + " panel: tab shows " + keyName(t) // the name last: a narrow line cuts the end
}

// Footer names the keys that work from where the keyboard is now. What does not fit in w is left
// off from the end, so the two panels stay longest.
func (v *View) Footer(w int) string {
	left, right := v.panelNames()
	onList := v.listShown() && v.focus == Work
	parts := []string{left + " panel: f, ↑↓, enter", right + " panel: w, then enter"}
	switch {
	case onList:
		parts = []string{left + " panel: ↑↓ then enter", right + " panel: ↑↓ then w"}
	case v.listShown():
		parts[0] = left + " panel: tab, ↑↓, enter"
	}
	parts = append(parts, "tab other panel", "? help")
	if v.canSwap() {
		parts = append(parts, "x swap")
	}
	if !v.oneFits() {
		parts = append(parts, "z full size", "| stack")
	}
	if onList {
		parts = append(parts, "d details")
	}
	line := parts[0]
	for _, p := range parts[1:] {
		next := line + " · " + p
		if table.Width(next) > w {
			break
		}
		line = next
	}
	return line
}

// HelpLead is the top of `?`, with the panels named as they lie now.
func (v *View) HelpLead() []string {
	names := strings.NewReplacer()
	switch layout.Split(v.termW, v.termH, v.input()).Mode {
	case layout.ModeStack:
		names = strings.NewReplacer("in the right panel", "at the bottom",
			"left panel  ", "top panel   ", "right panel ", "bottom panel")
	case layout.ModeTabs:
		names = strings.NewReplacer("in the right panel", "in the second",
			"left panel  ", "first panel ", "right panel ", "second panel")
	}
	return strings.Split(names.Replace(strings.TrimSpace(`
HOW TO SWITCH PANELS
  left panel    in the session list: ↑ ↓ to a session, then enter
                (a session there already? press f first to get the list back)
  right panel   in the session list: ↑ ↓ to a session, then w
                (from anywhere else, w opens a picker: choose one, then enter)
  tab           moves the keyboard to the other panel; the border with ► has it
  x             swaps the two sessions        z  one panel full size, z for both
  |             side by side or stacked       d  details (in the session list)
  ] and [       next and previous of your watch list, in the right panel
  esc           closes this help; ? opens it again`)), "\n")
}
