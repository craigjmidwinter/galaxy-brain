// Package runners is the eye's `:runners` view (EPIC-read-only RO-09, decision 11). It takes its
// data from messages: Load fetches, Update stores, View draws. Every string from stemd passes
// internal/sanitize when the rows are built.
package runners

import (
	"context"
	"strconv"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// Source is what Load reads; *stemd.Client is one.
type Source interface {
	Federation(ctx context.Context) (stemd.Federation, error)
}

// Data is the message the view takes. A nil Federation was not read this time and the view keeps
// what it had.
type Data struct {
	Federation *stemd.Federation
}

// Load reads /api/federation once.
func Load(ctx context.Context, src Source) (Data, error) {
	f, err := src.Federation(ctx)
	if err != nil {
		return Data{}, err
	}
	return Data{Federation: &f}, nil
}

// The state column's words.
const (
	stateReachable   = "reachable"
	stateUnreachable = "unreachable"
	stateWithheld    = "withheld"
	stateObserved    = "observed"
)

// runner is one row of the view model; every string is sanitised.
type runner struct {
	key, name, host, os, state, bearer, addr, why string
	sessions                                      []string // live session names
}

// build keeps the server's order.
func build(f stemd.Federation) []runner {
	out := make([]runner, 0, len(f.Runners))
	seen := map[string]int{}
	for _, r := range f.Runners {
		x := runner{
			name: sanitize.Name(r.Runner), host: sanitize.Name(r.Host), os: sanitize.Name(r.OS),
			bearer: sanitize.Name(r.Bearer), addr: sanitize.Name(r.Addr), why: sanitize.Line(r.Error),
		}
		// A host read only by the pane adapter has `observed: true` and an empty bearer and
		// address (API.md); a configured runner always has a bearer mode.
		switch {
		case r.Bearer == "" && r.Addr == "":
			x.state = stateObserved
		case r.Bearer == "withheld":
			x.state = stateWithheld
		case !bool(r.Reachable):
			x.state = stateUnreachable
		default:
			x.state = stateReachable
		}
		for _, s := range r.Sessions {
			if s.Live {
				x.sessions = append(x.sessions, sanitize.Name(s.Session))
			}
		}
		x.key = x.name
		if seen[x.key]++; seen[x.key] > 1 {
			x.key += "#" + strconv.Itoa(seen[x.key])
		}
		out = append(out, x)
	}
	return out
}

func dash(s string) string {
	if s == "" {
		return "-"
	}
	return s
}

func (r runner) cells() []string {
	return []string{r.state, r.name, dash(r.host), dash(r.os), dash(r.bearer), strconv.Itoa(len(r.sessions)), dash(r.why)}
}

// stateRole is the skin role of a state. Observed is neither good nor bad, and a runner may be withheld
// on purpose.
func stateRole(state string) string {
	switch state {
	case stateReachable:
		return "ok"
	case stateUnreachable:
		return "error"
	}
	return ""
}
