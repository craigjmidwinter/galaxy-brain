// Package fleet is the eye's fleet view (EPIC-read-only RO-01, decisions 8 to 11, with
// LEAD-AMENDMENTS-r2.3). It takes its data from messages: Load fetches, Update stores, View draws.
// Nothing in View or Update touches the network. Every string from stemd passes internal/sanitize
// when the rows are built, so the table, the text output and the JSON hold only clean strings.
package fleet

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"sort"
	"strconv"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// Source is what Load reads; *stemd.Client is one.
type Source interface {
	Fleet(ctx context.Context) (stemd.Fleet, error)
	Federation(ctx context.Context) (stemd.Federation, error)
	SessionsIndex(ctx context.Context) (stemd.SessionsIndex, error)
	Asks(ctx context.Context) (stemd.Asks, error)
}

// Data is the message the view takes. A nil part was not read this time and the view keeps what it
// had; NoIndex says stemd does not serve /api/sessions-index (before SC-05).
type Data struct {
	Index      *stemd.SessionsIndex
	NoIndex    bool
	Fleet      *stemd.Fleet
	Federation *stemd.Federation
	Asks       *stemd.Asks
	// Now is the time the ages are counted to, in Unix seconds.
	Now float64
}

// Load reads the four routes once. The error is the first one that was not "no such route"; the
// parts that were read are in Data either way. A refusal (stemd.IsRefusal) stops at once.
func Load(ctx context.Context, src Source) (Data, error) {
	var d Data
	var first error
	keep := func(err error) bool {
		if err != nil && first == nil {
			first = err
		}
		return err == nil
	}
	f, err := src.Fleet(ctx)
	if stemd.IsRefusal(err) {
		return d, err
	}
	if keep(err) {
		d.Fleet = &f
	}
	ix, err := src.SessionsIndex(ctx)
	var se *stemd.StatusError
	switch {
	case errors.As(err, &se) && se.Status == http.StatusNotFound:
		d.NoIndex = true
	case keep(err):
		d.Index = &ix
	}
	if fed, err := src.Federation(ctx); keep(err) {
		d.Federation = &fed
	}
	if a, err := src.Asks(ctx); keep(err) {
		d.Asks = &a
	}
	switch {
	case d.Index != nil && d.Index.At > 0:
		d.Now = d.Index.At
	case d.Federation != nil && d.Federation.At > 0:
		d.Now = d.Federation.At
	default:
		d.Now = float64(time.Now().Unix())
	}
	return d, first
}

// merge lays a newer message over what is held.
func (d *Data) merge(n Data) {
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

// The state column's words (decision 10) with their glyphs.
const (
	stateNeedsYou = "! needs you"
	stateWedged   = "✕ wedged"
	stateLimit    = "⏸ limit"
	stateSnoozed  = "⏸ snoozed"
	stateNotRead  = "? not read"
	stateNotLive  = "○ not live"
	stateUnknown  = "? unknown"
)

// Marks say what the glyphs of the state column mean, for `?` wherever they are drawn. `?` cuts a
// note and does not wrap it, so each fits 58 cells; an indented line would read as a key.
func Marks() []string {
	return []string{
		"marks: ● working or waiting · ◐ open asks · ! needs you",
		"✕ stuck or dead · ⏸ limit, snoozed · ○ ended · ? unknown",
	}
}

// session is one row of the view model. Every string in it is sanitised; target keeps the server's
// own names, for the row verbs only.
type session struct {
	key, id, name, host, project, kind string
	state                              string
	asks                               int
	ctx                                stemd.Opt[int]
	age                                stemd.Opt[float64] // seconds
	live, untracked, pinned            bool
	snoozed, viewer                    bool
	target                             stemd.Target
}

type id struct{ host, name stemd.Name }

type merged struct {
	indexed, inFleet, inFed bool
	entry                   stemd.IndexEntry
	row                     stemd.FleetRow
	remote                  stemd.RemoteSession
}

// paneRank orders the windows of one session: the one that needs him most speaks for it.
func paneRank(p stemd.Name) int {
	switch p {
	case "dialog":
		return 0
	case "stalled", "dead", "never-started":
		return 1
	case "working":
		return 2
	case "prompt-idle":
		return 3
	}
	return 4
}

// Window is the row that speaks for a session of this machine: of several windows, the one the list
// shows.
func Window(f *stemd.Fleet, session stemd.Name) (row stemd.FleetRow, found bool) {
	if f == nil {
		return row, false
	}
	for _, r := range f.Agents {
		if r.Session == session && (!found || paneRank(r.Pane) < paneRank(row.Pane)) {
			row, found = r, true
		}
	}
	return row, found
}

func self(d Data) stemd.Name {
	if d.Index != nil && d.Index.Self != "" {
		return d.Index.Self
	}
	if d.Federation != nil {
		return d.Federation.Self
	}
	return ""
}

// build makes the view model: decision 8's table from the index, enriched, plus the union rule.
func build(d Data) []session {
	me := self(d)
	all := map[id]*merged{}
	var order []id
	at := func(k id) *merged {
		m, ok := all[k]
		if !ok {
			m = &merged{}
			all[k] = m
			order = append(order, k)
		}
		return m
	}
	snoozed := map[stemd.Name]bool{}
	if d.Index != nil {
		for _, e := range d.Index.Sessions {
			host := e.Runner
			if host == "" {
				host = me
			}
			m := at(id{host, e.Name})
			m.indexed, m.entry = true, e
		}
		for _, p := range d.Index.Snoozed {
			snoozed[p] = true
		}
	}
	if d.Fleet != nil {
		for _, r := range d.Fleet.Agents {
			m := at(id{me, r.Session})
			if !m.inFleet || paneRank(r.Pane) < paneRank(m.row.Pane) {
				m.inFleet, m.row = true, r
			}
		}
	}
	if d.Federation != nil {
		for _, r := range d.Federation.Runners {
			if r.Runner == me && me != "" {
				continue
			}
			for _, s := range r.Sessions {
				m := at(id{r.Runner, s.Session})
				m.inFed, m.remote = true, s
			}
		}
	}
	openAsks := func(name, project stemd.Name) int {
		if d.Asks == nil {
			return 0
		}
		n := 0
		for _, a := range d.Asks.Asks {
			if a.State == "ask-resolved" {
				continue
			}
			if (project != "" && a.Project == project) || (name != "" && (a.Project == name || a.By == name)) {
				n++
			}
		}
		return n
	}

	out := make([]session, 0, len(order))
	keys := map[string]int{}
	for _, k := range order {
		m := all[k]
		untracked := d.Index != nil && !m.indexed
		// The multiplexer's word for "live": a pane that is not dead, or the runner's own flag.
		if untracked && !(m.inFleet && m.row.Pane != "dead") && !(m.inFed && bool(m.remote.Live)) {
			continue
		}
		s := session{
			name: sanitize.Name(k.name), host: sanitize.Name(k.host), untracked: untracked,
			target: stemd.Target{Host: k.host, Session: k.name},
		}
		if k.host == me {
			s.target.Host = ""
		}
		s.key = s.host + "/" + s.name
		if keys[s.key]++; keys[s.key] > 1 {
			s.key += "#" + strconv.Itoa(keys[s.key])
		}
		s.id = s.key
		if m.indexed {
			if m.entry.ID != "" {
				s.id = sanitize.Name(m.entry.ID)
			}
			s.project, s.kind = sanitize.Name(m.entry.Project), sanitize.Name(m.entry.Kind)
		} else if m.inFed {
			s.kind = sanitize.Name(m.remote.Kind)
		}
		switch {
		case m.inFleet:
			s.live = true
		case m.inFed:
			s.live = bool(m.remote.Live)
		default:
			s.live = m.entry.Live == "live"
		}
		var pane, hook stemd.Name
		var ts, quiet float64
		switch {
		case m.inFleet:
			pane, hook, ts, quiet = m.row.Pane, m.row.CCState, m.row.LastTurn, m.row.QuietFor
			s.pinned, s.viewer, s.ctx = bool(m.row.Pinned), bool(m.row.Viewer), m.row.CtxTokens
			if until, ok := m.row.Snoozed.Get(); ok && until > d.Now {
				s.snoozed = true
			}
		case m.inFed:
			hook, ts = m.remote.State, m.remote.TS
			if m.indexed {
				// A runner's session has no /api/fleet row; the index serves its pane class
				// (SC-05), so a stalled one reads wedged as a local one does.
				pane = m.entry.Pane
			}
			if m.remote.By == "adapter" {
				// stemd's sweep read the pane itself: its word is a pane class, not an event.
				pane = m.remote.State
			}
		default:
			hook = m.entry.State
		}
		if ts <= 0 {
			ts = m.entry.TS
		}
		if ts <= 0 {
			ts = m.remote.TS
		}
		if ts > 0 {
			s.age = stemd.Some(max(d.Now-ts, 0))
		}
		if m.entry.Project != "" && snoozed[m.entry.Project] {
			s.snoozed = true
		}
		s.asks = openAsks(k.name, m.entry.Project)
		if quiet <= 0 {
			quiet = s.age.V
		}
		s.state = stateOf(s, pane, hook, quiet)
		if !s.live && k.host != me && mayRun(d.Federation, k.host, m.remote) {
			s.state = stateNotRead
		}
		out = append(out, s)
	}
	// Default order: host, then the pinned group, then name.
	sort.SliceStable(out, func(i, j int) bool {
		a, b := out[i], out[j]
		if a.host != b.host {
			return a.host < b.host
		}
		if a.pinned != b.pinned {
			return a.pinned
		}
		return a.name < b.name
	})
	return out
}

func stateOf(s session, pane, hook stemd.Name, quiet float64) string {
	limit := func(n stemd.Name) bool { return n == "limit" || n == "limit-paused" }
	glyph := "●"
	if s.asks > 0 {
		glyph = "◐"
	}
	switch {
	case !s.live:
		return stateNotLive
	case pane == "dialog":
		return stateNeedsYou
	case limit(pane) || limit(hook):
		return stateLimit
	case s.snoozed:
		return stateSnoozed
	case pane == "stalled" || pane == "dead" || pane == "never-started":
		return stateWedged + " " + span(quiet)
	case pane == "" && hook == "needs_me": // no pane class is served for this row
		return stateNeedsYou
	case pane == "working" || (pane == "" && (hook == "working" || hook == "delegate")):
		return glyph + " working" // delegate: a turn that runs has started a subagent
	case pane == "prompt-idle" || pane == "idle" || (pane == "" && (hook == "idle" || hook == "done")):
		return glyph + " waiting" // idle: the sweep's word for prompt-idle
	}
	if s.asks > 0 {
		return glyph + " unknown" // the mark is the ask's
	}
	return stateUnknown
}

// span writes a duration in seconds in its largest unit.
func span(sec float64) string {
	n := int(sec)
	switch {
	case n < 60:
		return fmt.Sprintf("%ds", n)
	case n < 3600:
		return fmt.Sprintf("%dm", n/60)
	case n < 86400:
		return fmt.Sprintf("%dh", n/3600)
	}
	return fmt.Sprintf("%dd", n/86400)
}

// visible applies decision 9's defaults: live agents, snoozed hidden, until all.
func (s session) visible(all bool) bool { return all || (s.live && !s.snoozed && !s.viewer) }
