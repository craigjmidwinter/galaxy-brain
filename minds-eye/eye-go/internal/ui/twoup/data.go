package twoup

import (
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
)

// merge lays a newer fleet message over what is held, as the fleet view does.
func merge(d *fleet.Data, n fleet.Data) {
	if n.Index != nil {
		d.Index, d.NoIndex = n.Index, false
	} else if n.NoIndex {
		d.Index, d.NoIndex = nil, true
	}
	if n.Fleet != nil {
		d.Fleet = n.Fleet
	}
	if n.Federation != nil {
		d.Federation = n.Federation
	}
	if n.Asks != nil {
		d.Asks = n.Asks
	}
	if n.Now > 0 {
		d.Now = n.Now
	}
}

func self(d fleet.Data) stemd.Name {
	if d.Index != nil && d.Index.Self != "" {
		return d.Index.Self
	}
	if d.Federation != nil {
		return d.Federation.Self
	}
	return ""
}

func unix(sec float64) time.Time {
	if sec <= 0 {
		return time.Time{}
	}
	return time.Unix(0, int64(sec*1e9))
}

// lookup finds t in the fleet data and makes its mirror header (decision 6). found is false when
// no read has it: the session no longer exists.
func lookup(d fleet.Data, t stemd.Target) (h mirror.Header, found bool) {
	me := self(d)
	local := t.Host == "" || t.Host == me
	h.Host = t.Host
	if local {
		h.Host = me
	}
	if d.Index != nil {
		for _, e := range d.Index.Sessions {
			runner := e.Runner
			if runner == "" {
				runner = me
			}
			if e.Name != t.Session || (local && runner != me) || (!local && runner != t.Host) {
				continue
			}
			found = true
			h.Project, h.Harness = e.Project, e.Harness
			if e.Pane != "" {
				h.Class = e.Pane
			}
			h.Active = unix(e.TS)
		}
	}
	if local {
		if r, ok := fleet.Window(d.Fleet, t.Session); ok {
			found = true
			h.Class = r.Pane
			if r.Harness != "" {
				h.Harness = r.Harness
			}
			if r.LastTurn > 0 {
				h.Active = unix(r.LastTurn)
			}
		}
	}
	if !local && d.Federation != nil {
		for _, r := range d.Federation.Runners {
			if r.Runner != t.Host {
				continue
			}
			for _, s := range r.Sessions {
				if s.Session == t.Session {
					found = true
					if s.Harness != "" {
						h.Harness = s.Harness
					}
					if s.TS > 0 {
						h.Active = unix(s.TS)
					}
				}
			}
		}
	}
	return h, found
}

// told is fleet.Told: the picker and the detail page go by the same rule.
func told(d fleet.Data, t stemd.Target) bool { return fleet.Told(d, t) }

// headerOf is lookup with the state the list shows for t: a panel and the list never differ.
func (v *View) headerOf(t stemd.Target) (mirror.Header, bool) {
	h, found := lookup(v.data, t)
	if r, ok := v.row(t); ok && r.State() != "" {
		h.State = r.State()
	}
	return h, found
}

// conductor is the Conductor's session: the fleet row whose role is conductor.
func conductor(d fleet.Data) (stemd.Target, bool) {
	if d.Fleet != nil {
		for _, r := range d.Fleet.Agents {
			if r.CCRole == "conductor" {
				return stemd.Target{Session: r.Session}, true
			}
		}
	}
	return stemd.Target{}, false
}
