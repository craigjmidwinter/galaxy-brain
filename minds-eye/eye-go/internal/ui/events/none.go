package events

import (
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

const noEventsLead = "The live event list does not work here."

// noEventsView is `:events` where the stemd is reached through a door that serves no events: why, and
// what to type instead. It has no table, so no key is offered that could do nothing.
type noEventsView struct{ paint table.Painter }

func (noEventsView) Init()             {}
func (noEventsView) Update(any)        {}
func (noEventsView) Title() string     { return "events" }
func (noEventsView) Crumb() string     { return "events" }
func (noEventsView) Keys() []shell.Key { return nil }

func (v noEventsView) View(w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	out := []string{
		v.paint.Paint("warning", table.Truncate(noEventsLead, w)),
		table.Truncate("This read-only connection carries no live events.", w),
		table.Truncate("Nothing is broken, and waiting will not bring them.", w),
		"",
	}
	for _, c := range [][2]string{
		{":sessions", "what every session is doing now"},
		{":asks", "what is waiting for an answer"},
	} {
		out = append(out, table.Truncate("  "+table.Pad(c[0], 11)+c[1], w))
	}
	return strings.Join(out[:min(len(out), h)], "\n")
}
