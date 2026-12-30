package detail

import (
	"strconv"
	"strings"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/events"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/queue"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// Actions are the row verbs that leave the view (the two-up supplies them).
type Actions interface {
	Focus(c shell.Ctx, t stemd.Target, key string)
	Watch(c shell.Ctx, t stemd.Target, key string)
}

type notYet struct{}

func (notYet) Focus(c shell.Ctx, _ stemd.Target, key string) {
	c.Flash("focus " + key + ": the two-up is not in this build yet")
}
func (notYet) Watch(c shell.Ctx, _ stemd.Target, key string) {
	c.Flash("watch " + key + ": the two-up is not in this build yet")
}

// Options make a View.
type Options struct {
	Actions  Actions        // nil: the verbs say what is missing
	Painter  table.Painter  // nil: the default skin
	Location *time.Location // nil: the local zone
	Now      func() time.Time
	// Fetch and Clipboard are the mirror's (mirror.Options): scrollback and `y`.
	Fetch     func(t stemd.Target, lines int)
	Clipboard func(seq string)
}

// View is the detail of one session: a shell.View. It holds no subscription: the wiring runs a
// mirror.Runner for Target while the view is on top, and the frames arrive through Update.
type View struct {
	target stemd.Target
	acts   Actions
	paint  table.Painter
	loc    *time.Location
	mirror *mirror.Model

	fleet  fleet.Data
	queue  queue.Data
	why    string // why the queue was not read
	bus    string // why there can be no event lines, "" when there can
	lines  []busLine
	dialog *DialogMsg

	info    []string
	whyAt   int // info[whyAt:whyEnd] say why it is stuck: wrapped at the spaces
	whyEnd  int
	missing string
	offset  int
	last    int // the furthest offset at the size last drawn
}

// New makes an empty view of t. Open also loads what Seed recorded.
func New(t stemd.Target, o Options) *View {
	v := &View{target: t, acts: o.Actions, paint: o.Painter, loc: o.Location, bus: "not read yet"}
	if v.acts == nil {
		v.acts = notYet{}
	}
	if v.paint == nil {
		v.paint = shell.DefaultSkin()
	}
	if v.loc == nil {
		v.loc = time.Local
	}
	v.mirror = mirror.New(mirror.Options{Target: t, Side: mirror.Watch, Painter: v.paint, Now: o.Now,
		Fetch: o.Fetch, Clipboard: o.Clipboard})
	v.build()
	return v
}

// Target is the session shown.
func (v *View) Target() stemd.Target { return v.target }

func (v *View) name() string {
	s := sanitize.Name(v.target.Session)
	if v.target.Host != "" {
		s += "@" + sanitize.Name(v.target.Host)
	}
	return s
}

func (v *View) Init()         {}
func (v *View) Title() string { return "detail " + v.name() }
func (v *View) Crumb() string { return v.name() }

// Update takes fleet.Data, queue.Data, shell.ReadMsg, events.Data, DialogMsg and the mirror's messages.
func (v *View) Update(msg any) {
	switch m := msg.(type) {
	case fleet.Data:
		mergeFleet(&v.fleet, m)
	case queue.Data:
		mergeQueue(&v.queue, m)
	case shell.ReadMsg:
		v.why = m.Queue
	case events.Data:
		v.addEvents(m)
	case DialogMsg:
		if m.Target != v.target {
			return
		}
		v.dialog = &m
	default:
		v.mirror.Update(msg)
		return
	}
	v.build()
}

// Keys are the row verbs of decision 11 on this one session, the info's scroll and the mirror's.
func (v *View) Keys() []shell.Key {
	verb := func(f func(shell.Ctx, stemd.Target, string)) func(shell.Ctx) {
		return func(c shell.Ctx) { f(c, v.target, v.name()) }
	}
	scroll := func(d int) func(shell.Ctx) {
		return func(c shell.Ctx) {
			next := max(min(v.offset+d, v.last), 0)
			if next == v.offset {
				if d < 0 {
					c.Flash("detail: at the top")
				} else {
					c.Flash("detail: at the end")
				}
			}
			v.offset = next
		}
	}
	keys := []shell.Key{
		{Chord: "enter", Label: "focus", Help: "show in the left panel", Do: verb(v.acts.Focus)},
		{Chord: "w", Label: "watch", Help: "show in the right panel", Do: verb(v.acts.Watch)},
		{Chord: "s", Label: "send", Needs: "read-only build"},
		{Chord: "l", Label: "transcript", Needs: "not built yet"},
		{Chord: "t", Label: "attach", Needs: "read-only build"},
		{Chord: "up", Label: "scroll up", Do: scroll(-1)},
		{Chord: "down", Label: "scroll down", Do: scroll(1)},
	}
	// The mirror's keys; its pan right is `l`, the transcript verb here, so the arrows pan too.
	for _, k := range v.mirror.Keys() {
		switch k.Chord {
		case "h":
			keys = append(keys, k)
			k.Chord = "left"
			keys = append(keys, k)
		case "l":
			k.Chord = "right"
			keys = append(keys, k)
		case "pgup", "pgdown", "y":
			keys = append(keys, k)
		}
	}
	return keys
}

// View draws the mirror's header line, the record and the mirror in the rest. The record takes at
// most half; up and down scroll it.
func (v *View) View(w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	avail := h - 1
	info := v.wrapped(w)
	rows := min(len(info), max(avail-max(avail/2, 6), min(avail, 3)))
	boxH := avail - rows
	v.last = max(len(info)-rows, 0)
	v.offset = min(v.offset, v.last)

	body := v.mirror.Body(max(w-2, 0), max(boxH-1, 1))
	out := []string{body[0]}
	for i := v.offset; i < v.offset+rows; i++ {
		out = append(out, table.Truncate(info[i], w))
	}
	if more := len(info) - v.offset - rows; more > 0 && rows > 1 {
		out[len(out)-1] = v.paint.Paint("dim", table.Truncate("… "+strconv.Itoa(more+1)+" more lines", w))
	}
	if boxH >= 3 {
		box := mirror.DrawBox(v.paint, v.mirror.BorderTitle(), body[1:], w, boxH, "pane.watch")
		out = append(out, strings.Split(box, "\n")...)
	}
	return strings.Join(out[:min(len(out), h)], "\n")
}

// wrapped is the record with its reasons in as many lines as they take at width w. What follows a
// reason's first line is indented, so that no text of a session starts a line.
func (v *View) wrapped(w int) []string {
	out := append([]string(nil), v.info[:v.whyAt]...)
	for _, l := range v.info[v.whyAt:v.whyEnd] {
		for i, part := range wrap(l, max(w-2, 1)) {
			if i > 0 {
				part = "  " + part
			}
			out = append(out, part)
		}
	}
	out = append(out, v.info[v.whyEnd:]...)
	if v.missing != "" {
		out = append(out, wrap(v.missing, w)...)
	}
	return out
}

// wrap cuts the list at its commas into lines of at most w cells.
func wrap(s string, w int) []string {
	var out []string
	line := ""
	for _, word := range strings.Fields(s) {
		switch {
		case line == "":
			line = word
		case table.Width(line)+1+table.Width(word) <= w:
			line += " " + word
		default:
			out, line = append(out, table.Truncate(line, w)), word
		}
	}
	return append(out, table.Truncate(line, w))
}
