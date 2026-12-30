package fleet

import (
	"slices"
	"strconv"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// PickRow is a fleet row for a list outside this view (RO-05's watch picker).
type PickRow struct {
	Key    string
	Target stemd.Target // the server's names, for the verbs only
	Live   bool
	Shown  bool     // by the fleet's defaults (decision 9)
	Cells  []string // sanitised, in Columns' order
}

// State is the row's state cell, "" for a row without cells.
func (r PickRow) State() string {
	if len(r.Cells) <= colState {
		return ""
	}
	return r.Cells[colState]
}

// Rows are every row of d in the fleet's default order.
func Rows(d Data) []PickRow {
	var out []PickRow
	for _, s := range build(d) {
		out = append(out, PickRow{Key: s.key, Target: s.target, Live: s.live, Shown: s.visible(false), Cells: s.cells()})
	}
	return out
}

// Columns are the fleet table's columns.
func Columns() []table.Column { return append([]table.Column(nil), columns...) }

// PaintState colours a state cell, padded or not, as the fleet's table does (spike screen 1).
func PaintState(p table.Painter, cell string) string {
	t := strings.TrimRight(cell, " ")
	return paintState(p, t) + cell[len(t):]
}

// NotLive is the state cell of a session that is not running.
const NotLive = stateNotLive

// NotRead is the state cell of a session that may be running: nothing that would know was read.
const NotRead = stateNotRead

// Unknown is the state cell of a session that runs, or may, and whose state no read tells.
const Unknown = stateUnknown

// notReached reports whether stemd could not read the machine host.
func notReached(f *stemd.Federation, host stemd.Name) bool {
	if f == nil {
		return false
	}
	for _, r := range f.Runners {
		if r.Runner == host && !bool(r.Reachable) {
			return true
		}
	}
	return false
}

// mayRun reports whether r, another machine's session that is not known to be live, may be running:
// its machine was not read, or only the bus has told of it. It is not when it last said that it ended.
func mayRun(f *stemd.Federation, host stemd.Name, r stemd.RemoteSession) bool {
	if r.State == "session-ended" || r.State == "session-refused" {
		return false
	}
	return r.Source == "bus" || notReached(f, host)
}

// Told reports whether every read that would list t has come in: only then is a session that no list
// has gone. A stemd with no sessions index lists without it. Another machine must have answered
// stemd too; one that stemd does not know has no sessions.
func Told(d Data, t stemd.Target) bool {
	if d.Index == nil && !d.NoIndex {
		return false
	}
	if t.Host == "" || t.Host == self(d) {
		return d.Fleet != nil
	}
	return d.Federation != nil && !notReached(d.Federation, t.Host)
}

// NoSessions is what a list of sessions says when it is empty. hidden are the rows its defaults keep
// out.
func NoSessions(unread bool, why string, hidden []table.Row) table.Empty {
	e := table.Empty{What: "sessions", Unread: unread, Why: why, Hidden: hidden,
		None: "no sessions", Hint: "one appears here when it starts"}
	if len(hidden) > 0 {
		e.None = "only sessions hidden by default (ended, snoozed)"
	}
	return e
}

// NoneKnown is what an empty list calls the sessions of a picked host that was not read.
const NoneKnown = "running session known"

// unreachable are the hosts the eye cannot mirror, with why, and those stemd could not read -> its
// bearer is withheld.
func unreachable(f *stemd.Federation) (noWayIn map[string]string, cut map[string]bool) {
	noWayIn, cut = map[string]string{}, map[string]bool{}
	if f == nil {
		return noWayIn, cut
	}
	for _, r := range f.Runners {
		if r.Runner == f.Self || (bool(r.Reachable) && r.Bearer != "none") {
			continue
		}
		host, why := sanitize.Name(r.Runner), sanitize.Line(r.Error)
		if why == "" {
			why = "no bearer grant"
		}
		noWayIn[host] = why
		if !bool(r.Reachable) {
			cut[host] = r.Bearer == "withheld"
		}
	}
	return noWayIn, cut
}

// missingHosts are the hosts whose sessions are not in a list because stemd could not read them. While
// one host is shown, only that one counts. A host whose bearer is withheld (paused or never granted)
// is no news in the whole list: :runners has it.
func missingHosts(cut, live map[string]bool, one string) []string {
	var out []string
	for h, withheld := range cut {
		if !live[h] && (h == one || (one == "" && !withheld)) {
			out = append(out, h)
		}
	}
	slices.Sort(out)
	return out
}

// missingText names hosts, with the reasons where they fit.
func missingText(hosts []string, noWayIn map[string]string, w int) string {
	const from, see = "sessions not read from ", " · :runners says why"
	why := make([]string, len(hosts))
	for i, h := range hosts {
		why[i] = h + " (" + noWayIn[h] + ")"
	}
	n := strconv.Itoa(len(hosts)) + " machines"
	if len(hosts) == 1 {
		n = "1 machine"
	}
	names, text := strings.Join(hosts, ", "), ""
	for _, text = range []string{
		from + strings.Join(why, ", "),
		from + names + see,
		from + n + see,
		from + names,
		from + n,
	} {
		if table.Width(text) <= w {
			break
		}
	}
	return table.Truncate(text, w)
}

// UnreadLine is the fleet's line about machines not read, for a list outside it; "" when there is
// none. live are the hosts with a live row in that list, one the picked host.
func UnreadLine(f *stemd.Federation, live map[string]bool, one string, w int) string {
	noWayIn, cut := unreachable(f)
	hosts := missingHosts(cut, live, one)
	if len(hosts) == 0 {
		return ""
	}
	return missingText(hosts, noWayIn, w)
}
