package detail

import (
	"errors"
	"fmt"
	"slices"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/events"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/queue"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// A detail view is made after the data arrived, so the last of it is kept. All of it is touched by
// the UI's goroutine only.
var (
	// Defaults are the options of the views Show and `:detail` make. The wiring sets them.
	Defaults Options
	latest   seeded
)

type seeded struct {
	fleet  fleet.Data
	queue  queue.Data
	events []stemd.BusEvent
	bus    bool // the bus has said something
}

// Seed records a data message (fleet.Data, queue.Data or events.Data) for the views made later.
// The caller sends the message to the shell too. Other messages are ignored.
func Seed(msg any) {
	switch m := msg.(type) {
	case fleet.Data:
		mergeFleet(&latest.fleet, m)
	case queue.Data:
		mergeQueue(&latest.queue, m)
	case events.Data:
		latest.bus = true
		if m.Replace {
			latest.events = nil
		}
		latest.events = append(latest.events, m.Events...)
		if n := len(latest.events) - events.MaxLines; n > 0 {
			latest.events = append(latest.events[:0:0], latest.events[n:]...)
		}
	}
}

// Open makes the detail view of t, loaded with what Seed has recorded.
func Open(t stemd.Target, o Options) *View {
	v := New(t, o)
	v.Update(latest.fleet)
	v.Update(latest.queue)
	if latest.bus {
		v.Update(events.Data{Events: latest.events, Replace: true})
	}
	return v
}

// Show is the row verb `d`: it has the signature of fleet.Actions.Detail.
func Show(c shell.Ctx, t stemd.Target, _ string) { c.Push(Open(t, painted(shell.PainterOf(c)))) }

// painted is Defaults with the shell's painter, when there is one.
func painted(p table.Painter) Options {
	o := Defaults
	if p != nil {
		o.Painter = p
	}
	return o
}

// known lists the sessions of the seeded data as `:detail` names them: "name" or "name@host".
func known() []string {
	d := latest.fleet
	self := selfOf(d)
	var out []string
	add := func(name, host stemd.Name) {
		s := sanitize.Name(name)
		if host != "" && host != self {
			s += "@" + sanitize.Name(host)
		}
		if !slices.Contains(out, s) {
			out = append(out, s)
		}
	}
	if d.Index != nil {
		for _, e := range d.Index.Sessions {
			add(e.Name, e.Runner)
		}
	}
	if d.Fleet != nil {
		for _, r := range d.Fleet.Agents {
			add(r.Session, "")
		}
	}
	if d.Federation != nil {
		for _, r := range d.Federation.Runners {
			for _, s := range r.Sessions {
				add(s.Session, r.Runner)
			}
		}
	}
	slices.Sort(out)
	return out
}

// named is the session that `:detail` calls arg. This machine's own sessions are listed without its
// name, and are found with it too.
func named(arg string) (stemd.Target, error) {
	if all := known(); len(all) > 0 && !slices.Contains(all, arg) {
		own, ok := strings.CutSuffix(arg, "@"+sanitize.Name(selfOf(latest.fleet)))
		if !ok || !slices.Contains(all, own) {
			return stemd.Target{}, fmt.Errorf("no session %q", arg)
		}
		arg = own
	}
	if i := strings.LastIndexByte(arg, '@'); i > 0 {
		return stemd.Target{Session: stemd.Name(arg[:i]), Host: stemd.Name(arg[i+1:])}, nil
	}
	return stemd.Target{Session: stemd.Name(arg)}, nil
}

// Register adds `:detail <session[@host]>` to r.
func Register(r *shell.Registry) {
	r.RegisterEnv("detail", nil, func(env shell.Env, arg string) (shell.View, error) {
		if arg == "" {
			return nil, errors.New("name a session")
		}
		t, err := named(arg)
		if err != nil {
			return nil, err
		}
		return Open(t, painted(env.Painter)), nil
	}, func(string) []string { return known() })
}

func init() { Register(shell.DefaultRegistry()) }
