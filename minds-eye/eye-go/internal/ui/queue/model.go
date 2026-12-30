// Package queue is the eye's `:queue` view (EPIC-read-only RO-09, decision 11): pending sends and
// recent refusals. It takes its data from messages: Load fetches, Update stores, View draws.
//
// A queued send's text is never shown: it is blanked as the data comes in, and no code here reads
// it. Every other string from stemd passes internal/sanitize when the rows are built.
package queue

import (
	"context"
	"fmt"
	"strconv"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// Source is what Load reads; *stemd.Client is one.
type Source interface {
	Queue(ctx context.Context) (stemd.Queue, error)
	Federation(ctx context.Context) (stemd.Federation, error)
}

// Data is the message the view takes. A nil Queue or an empty Self was not read this time and the
// view keeps what it had. Self is the stemd's own host, which is where its queue is.
type Data struct {
	Queue *stemd.Queue
	Self  stemd.Name
	// Unserved: the door does not have /api/queue.
	Unserved bool
}

// Load reads the queue, and the federation for the host's name. The error is the first one; what
// was read is in Data either way.
func Load(ctx context.Context, src Source) (Data, error) {
	var d Data
	q, err := src.Queue(ctx)
	if stemd.IsRefusal(err) {
		return d, err
	}
	if err == nil {
		q = withoutText(q)
		d.Queue = &q
	}
	d.Unserved = stemd.NotServed(err)
	f, ferr := src.Federation(ctx)
	if ferr == nil {
		d.Self = f.Self
	} else if err == nil {
		err = ferr
	}
	return d, err
}

// withoutText is q unchanged: since EC-04c stemd.QueueItem has no text field, so the client never decodes a
// send's text. Kept as the single place the queue enters the view.
func withoutText(q stemd.Queue) stemd.Queue { return q }

// The state column's words.
const (
	stateQueued  = "queued"
	stateStuck   = "stuck"
	stateRefused = "refused"
)

// item is one row of the view model; every string is sanitised. to keeps the server's own name,
// for the row verbs only.
type item struct {
	key, id, session, target, host, state, age, source, why, harness, collapse string
	tries                                                                      int
	to                                                                         stemd.Target
}

// build lists the pending sends, then the refusals, each in the server's order.
func build(q stemd.Queue, self stemd.Name) []item {
	host := sanitize.Name(self)
	if host == "" {
		host = "this host"
	}
	out := make([]item, 0, len(q.Queue)+len(q.Refused))
	seen := map[string]int{}
	add := func(m stemd.QueueItem, state string) {
		x := item{
			id: sanitize.Name(m.ID), session: sanitize.Name(m.Session), target: sanitize.Name(m.Target),
			host: host, state: state, age: "-", source: sanitize.Name(m.Source), why: sanitize.Line(m.Why),
			harness: sanitize.Name(m.Harness), collapse: sanitize.Name(m.Collapse), tries: m.Tries,
			to: stemd.Target{Session: m.Session},
		}
		if x.target == "" {
			x.target = x.session
		}
		// stemd.QueueItem has no age for a refusal: 0 is "unknown" there.
		if state != stateRefused || m.Waiting > 0 {
			x.age = span(m.Waiting)
		}
		x.key = x.id
		if x.key == "" {
			x.key = x.target
		}
		if seen[x.key]++; seen[x.key] > 1 {
			x.key += "#" + strconv.Itoa(seen[x.key])
		}
		out = append(out, x)
	}
	for _, m := range q.Queue {
		state := stateQueued
		if m.Stuck {
			state = stateStuck
		}
		add(m, state)
	}
	for _, m := range q.Refused {
		add(m, stateRefused)
	}
	return out
}

// span writes a duration in seconds in its largest unit.
func span(sec float64) string {
	n := int(max(sec, 0))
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

func dash(s string) string {
	if s == "" {
		return "-"
	}
	return s
}

func (x item) cells() []string {
	return []string{x.state, dash(x.target), x.host, x.age, dash(x.source), dash(x.why)}
}

// stateRole is the skin role of a state. A stuck message may still arrive; a refused one does not.
func stateRole(state string) string {
	switch state {
	case stateStuck:
		return "warning"
	case stateRefused:
		return "error"
	}
	return ""
}
