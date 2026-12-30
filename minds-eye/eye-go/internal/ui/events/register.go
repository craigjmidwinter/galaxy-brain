package events

import (
	"errors"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// A `:events` view is made after lines have arrived, so they are kept: a new view starts from them.
// All of it is touched by the UI's goroutine only.
var (
	// DefaultActions are given to the views `:` makes. The two-up sets them.
	DefaultActions Actions
	latest         []stemd.BusEvent
	down           *stemd.BusEvent // the stream's trouble, while it lasts
)

// Seed records d. The caller of Follow sends d to the shell too.
func Seed(d Data) {
	if d.Replace {
		latest, down = nil, nil
	}
	for _, e := range d.Events {
		if e.Kind == stemd.EventReconnecting || e.Kind == stemd.EventClosed {
			e := e
			down = &e
			continue
		}
		down = nil
		latest = append(latest, e)
	}
	if n := len(latest) - MaxLines; n > 0 {
		latest = append(latest[:0:0], latest[n:]...)
	}
}

func open(env shell.Env) *View {
	o := Options{Actions: DefaultActions, Location: time.Local, Painter: env.Painter}
	v := New(o)
	d := Data{Events: latest, Replace: true}
	if down != nil {
		d.Events = append(latest[:len(latest):len(latest)], *down)
	}
	v.Update(d)
	return v
}

// Register adds `:events` to r.
func Register(r *shell.Registry) {
	r.RegisterEnv("events", nil, func(env shell.Env, arg string) (shell.View, error) {
		if arg != "" {
			return nil, errors.New("takes no argument")
		}
		if down != nil && errors.Is(down.Err, stemd.ErrNoEventStream) {
			p := env.Painter
			if p == nil {
				p = shell.DefaultSkin()
			}
			return noEventsView{paint: p}, nil
		}
		return open(env), nil
	})
}

func init() { Register(shell.DefaultRegistry()) }
