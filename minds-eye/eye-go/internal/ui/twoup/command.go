package twoup

// What `:focus` and `:watch` (cmd/eye-go) ask of the two-up (RO-18).

import (
	"errors"
	"slices"
	"strconv"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// named is the session a typed target means. This machine's name as a host means this machine. A name
// with no host (typed, or an ask that came without one) means a running session: this machine's, or
// else the only other machine's that has one. others is how many more machines run one of that name.
// Once every list that would have it has been read, a session that none has is an error.
func (v *View) named(t stemd.Target) (_ stemd.Target, others int, _ error) {
	if t.Host != "" && t.Host == self(v.data) {
		t.Host = ""
	}
	if !v.loaded {
		return t, 0, nil
	}
	if t.Host == "" {
		var live []stemd.Target
		for _, r := range v.rows {
			if r.Live && r.Target.Session == t.Session && !slices.Contains(live, r.Target) {
				live = append(live, r.Target)
			}
		}
		switch {
		case slices.Contains(live, t):
			return t, len(live) - 1, nil
		case len(live) == 1:
			return live[0], 0, nil
		case len(live) > 1:
			return t, 0, errors.New(keyName(t) + " is on " + strconv.Itoa(len(live)) + " machines: add @host")
		}
	}
	if _, found := lookup(v.data, t); !found {
		if why := unread(v.data, t); why != "" {
			return t, 0, errors.New(why)
		}
		return t, 0, errors.New("no session " + keyName(t))
	}
	return t, 0, nil
}

// unread says why t, which no list has, may exist all the same; "" when it does not.
func unread(d fleet.Data, t stemd.Target) string {
	const later = "sessions not all read yet: try again"
	switch {
	case (d.Index == nil && !d.NoIndex) || d.Fleet == nil || d.Federation == nil:
		if t.Host != "" && told(d, t) {
			return ""
		}
		return later
	case t.Host != "":
		if told(d, t) {
			return ""
		}
		return sanitize.Name(t.Host) + " was not read: :runners says why"
	}
	// A name with no host may be another machine's. One that never lets the eye in is not waited for.
	for _, r := range d.Federation.Runners {
		if r.Runner != self(d) && !bool(r.Reachable) && r.Bearer != "withheld" {
			return "not found, but " + sanitize.Name(r.Runner) + " was not read"
		}
	}
	return ""
}

func (v *View) act(c shell.Ctx, t stemd.Target, do func(shell.Ctx, stemd.Target, string)) error {
	t, others, err := v.named(t)
	if err != nil {
		return err
	}
	key := keyName(t)
	if r, ok := v.row(t); ok {
		key = r.Key
	}
	if others > 0 { // it may not be the one meant; what do says replaces this
		c.Flash("this is " + key + "; " + strconv.Itoa(others) + " more elsewhere: add @host")
	}
	do(c, t, key)
	return nil
}

// FocusSession is Focus for a target typed by name.
func (v *View) FocusSession(c shell.Ctx, t stemd.Target) error { return v.act(c, t, v.Focus) }

// WatchSession is Watch for a target typed by name.
func (v *View) WatchSession(c shell.Ctx, t stemd.Target) error {
	to, others, _ := v.named(t) // act says the error
	if err := v.act(c, t, v.Watch); err != nil {
		return err
	}
	// What Watch says of a hidden panel took the place of act's own hint: say both.
	if s := v.hiddenWatch(); s != "" && others > 0 && v.watches(to) {
		c.Flash(s + "; " + strconv.Itoa(others) + " more elsewhere: add @host")
	}
	return nil
}

func (v *View) watches(t stemd.Target) bool {
	cur, ok := v.sides[Watch].Target()
	return ok && cur == t
}

// Sessions are the fleet's sessions as `:focus` names them, sorted: "name" or "name@host".
func (v *View) Sessions() []string {
	var out []string
	for _, r := range v.rows {
		if name := keyName(r.Target); !slices.Contains(out, name) {
			out = append(out, name)
		}
	}
	slices.Sort(out)
	return out
}
