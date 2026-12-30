// Package detail is the eye's session detail view (EPIC-read-only RO-13, decisions 6, 10 and 11,
// with LEAD-AMENDMENTS-r2.3): one session's record, open asks, pending sends, last bus lines and a
// live mirror of it. It takes the messages the other views take (fleet.Data, queue.Data,
// events.Data, the mirror's) and edits nothing. A field the record does not carry is omitted and
// named once, in `not known:`, but for what no read ever carries: model, plan, autonomy, lane and
// worktree. Every string from stemd passes internal/sanitize when the lines
// are built.
package detail

import (
	"cmp"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/events"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/queue"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// LastLines is how many of the session's bus lines are shown.
const LastLines = 20

// DialogMsg answers Dialog(Target). An error is what the preview gets: the live pin's allowlist
// has no /api/dialog.
type DialogMsg struct {
	Target stemd.Target
	Dialog stemd.Dialog
	Err    error
}

// busLine is a line of this session's, with the node it was mirrored from.
type busLine struct {
	e      stemd.BusEvent
	origin stemd.Name
}

func mergeFleet(d *fleet.Data, n fleet.Data) {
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

func mergeQueue(d *queue.Data, n queue.Data) {
	if n.Queue != nil {
		d.Queue = n.Queue
	}
	if n.Self != "" {
		d.Self = n.Self
	}
}

func selfOf(d fleet.Data) stemd.Name {
	if d.Index != nil && d.Index.Self != "" {
		return d.Index.Self
	}
	if d.Federation != nil {
		return d.Federation.Self
	}
	return ""
}

func (v *View) self() stemd.Name {
	if s := selfOf(v.fleet); s != "" {
		return s
	}
	return v.queue.Self
}

// remote reports a session on another machine. This machine's own name is not one.
func (v *View) remote() bool { return v.target.Host != "" && v.target.Host != v.self() }

// RemoteQueue is the queue line of a session on another machine: its sends wait in its own host's
// stemd, which the eye does not read.
const RemoteQueue = "queue: none here (a send to another machine waits on that machine)"

// addEvents keeps the lines that name this session, on any host; build picks the host's.
func (v *View) addEvents(d events.Data) {
	if d.Replace {
		v.lines, v.bus = nil, ""
	}
	for _, e := range d.Events {
		v.bus = ""
		if errors.Is(e.Err, stemd.ErrNoEventStream) {
			v.bus = "not available from this stemd"
		}
		if e.Kind != stemd.EventLine || e.Session != v.target.Session {
			continue
		}
		var extra struct {
			Origin stemd.Name `json:"origin"`
		}
		_ = json.Unmarshal([]byte(e.Raw), &extra)
		v.lines = append(v.lines, busLine{e, extra.Origin})
	}
	if n := len(v.lines) - 4*LastLines; n > 0 {
		v.lines = append(v.lines[:0:0], v.lines[n:]...)
	}
}

// record is what the three reads say about the session.
type record struct {
	entry  *stemd.IndexEntry
	row    *stemd.FleetRow
	remote *stemd.RemoteSession
}

// paneRank orders the windows of one session as the fleet does: the one that needs him most first.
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

func (v *View) record() record {
	var r record
	d, name, host := v.fleet, v.target.Session, v.target.Host
	if host == "" {
		host = v.self()
	}
	if d.Index != nil {
		for i, e := range d.Index.Sessions {
			if e.Name == name && (e.Runner == host || (!v.remote() && e.Runner == "")) {
				r.entry = &d.Index.Sessions[i]
			}
		}
	}
	if d.Fleet != nil && !v.remote() {
		for i, row := range d.Fleet.Agents {
			if row.Session == name && (r.row == nil || paneRank(row.Pane) < paneRank(r.row.Pane)) {
				r.row = &d.Fleet.Agents[i]
			}
		}
	}
	if d.Federation != nil && v.remote() {
		for _, run := range d.Federation.Runners {
			if run.Runner != v.target.Host {
				continue
			}
			for i, s := range run.Sessions {
				if s.Session == name {
					r.remote = &run.Sessions[i]
				}
			}
		}
	}
	return r
}

// facts collects "name value" pairs; an empty value goes to the `not known` list instead.
type facts struct {
	line    []string
	missing *[]string
}

func (f *facts) add(name, value string) {
	if value == "" {
		*f.missing = append(*f.missing, name)
		return
	}
	f.line = append(f.line, name+" "+value)
}

// build makes the drawn text: the info lines, the `not known` line and the mirror's header.
func (v *View) build() {
	r := v.record()
	var info, missing []string
	f := facts{missing: &missing}
	flush := func() {
		if len(f.line) > 0 {
			info = append(info, strings.Join(f.line, " · "))
		}
		f.line = nil
	}

	var harness, project, class, cwd string
	var head mirror.Header
	var created, active float64
	var id, runner string
	if e := r.entry; e != nil {
		harness, project, id = sanitize.Name(e.Harness), sanitize.Name(e.Project), sanitize.Name(e.ID)
		runner, active = sanitize.Name(e.Runner), e.TS
		head.Harness, head.Project, head.Class = e.Harness, e.Project, e.Pane
	}
	if x := r.row; x != nil {
		if h := sanitize.Name(x.Harness); h != "" {
			harness, head.Harness = h, x.Harness
		}
		if id == "" {
			id = sanitize.Name(x.ID)
		}
		created = x.Created
		if x.LastTurn > 0 {
			active = x.LastTurn
		}
		head.Class = x.Pane
		class = sanitize.Name(x.Pane)
	}
	if s := r.remote; s != nil {
		if h := sanitize.Name(s.Harness); h != "" {
			harness, head.Harness = h, s.Harness
		}
		runner, cwd, created = sanitize.Name(s.Runner), sanitize.Line(s.Cwd), s.Created
		if s.TS > 0 {
			active = s.TS
		}
	}
	host := v.target.Host
	if host == "" {
		host = v.self()
	}
	head.Host = host
	if runner == "" && (r.entry != nil || r.row != nil) {
		runner = sanitize.Name(host)
	}
	if active > 0 {
		head.Active = time.Unix(int64(active), 0)
	}

	unlisted := r.entry == nil && r.row == nil && r.remote == nil
	switch {
	case unlisted && !fleet.Told(v.fleet, v.target):
		info = append(info, "record: not read yet")
	case unlisted:
		info = append(info, "record: this session is not listed")
	}
	state, listed := "", v.target
	if !v.remote() {
		listed.Host = "" // as the list has this machine's own sessions
	}
	for _, p := range fleet.Rows(v.fleet) { // the list's own word, so that the two never differ
		if p.Target == listed && p.Cells[0] != "" {
			state = p.Cells[0]
			break
		}
	}
	head.State = state
	v.mirror.SetHeader(head)
	state, why := v.reasons(state, head.Class, r)
	if state != "" {
		f.add("state", state)
	}
	flush()
	v.whyAt, v.whyEnd = len(info), len(info)+len(why)
	info = append(info, why...)
	info = append(info, v.dialogLines(class)...)
	info = append(info, v.askLines(r)...)
	info = append(info, v.queueLines()...)
	info = append(info, v.eventLines()...)
	// What he needs is above; what the session is made of follows.
	f.add("project", project)
	f.add("harness", harness)
	if cwd != "" {
		f.add("cwd", cwd)
	}
	flush()
	started := ""
	if created > 0 {
		started = time.Unix(int64(created), 0).In(v.loc).Format("2006-01-02 15:04")
	}
	f.add("id", id)
	f.add("started", started)
	f.add("host", sanitize.Name(host))
	f.add("runner", runner)
	flush()
	// Context is tokens or `-`, never a percentage (S6). stemd measures it only for the Conductor and
	// rotate-allowed lanes.
	ctx := "- (measured only for some sessions)"
	clients, size := "", ""
	if x := r.row; x != nil {
		if n, ok := x.CtxTokens.Get(); ok {
			ctx = tokens(n)
		}
		if n, ok := x.Clients.Get(); ok {
			clients = strconv.Itoa(n)
		}
		if s, ok := x.WindowSz.Get(); ok {
			size = sanitize.Name(s)
		}
	}
	f.add("context", ctx)
	f.add("clients", clients)
	f.add("window-size", size)
	flush()
	if v.remote() {
		info = append(info, "no scrollback from another machine, only the screen now")
	}
	v.info = info
	v.missing = ""
	if len(missing) > 0 {
		v.missing = "not known: " + strings.Join(missing, ", ")
	}
}

// tokens writes a token count as the fleet does: 212k.
func tokens(n int) string {
	if n < 1000 {
		return strconv.Itoa(n)
	}
	return strconv.Itoa((n+500)/1000) + "k"
}

func (v *View) dialogLines(class string) []string {
	m := v.dialog
	if m == nil || (class != "" && class != "dialog") {
		return nil
	}
	if m.Err != nil {
		return []string{"dialog: not on the live pin"}
	}
	out := []string{"dialog: " + sanitize.Line(m.Dialog.Ask)}
	for i, o := range m.Dialog.Options {
		key := sanitize.Name(o.Key)
		if key == "" {
			key = strconv.Itoa(i + 1)
		}
		out = append(out, "  "+key+". "+sanitize.Line(o.Label))
	}
	return out
}

// reasonCells bounds a reason; four runes a cell bounds combining marks, as sanitize.Name does.
const reasonCells = 240

func reason(s stemd.Text) string {
	r := []rune(sanitize.Line(s))
	return table.Truncate(strings.TrimSpace(string(r[:min(len(r), 4*reasonCells)])), reasonCells)
}

// reasons adds the pane's class to the state of a session that needs him or is wedged, and gives the
// lines that say why. The note is stemd's own words. What it saw on the session's screen, and what a
// remote session said, is quoted on a line of its own. A reason that was not served is said to be so:
// stemd's note is one for a stalled pane, and the screen's line for a dialog (the question) and for a
// dead or never started pane (the error, the bare shell).
func (v *View) reasons(state string, class stemd.Name, r record) (string, []string) {
	var out []string
	note := ""
	if r.row != nil {
		note = strings.ReplaceAll(reason(r.row.Note), "  ", " · ") // stemd joins its notes with two spaces
	}
	if note != "" {
		out = append(out, "stemd says: "+note)
	}
	needs := strings.HasPrefix(state, "!")
	unlisted := state == "" && class == "dead" // the list leaves out a dead pane with no index entry
	switch {
	case unlisted:
		state = "pane dead"
	case !needs && !strings.HasPrefix(state, "✕"):
		return state, out
	case class == "dialog":
		state += " (dialog)"
	case class == "stalled" || class == "dead" || class == "never-started":
		state += " (pane " + sanitize.Name(class) + ")"
	}
	label, said := "stemd saw: ", ""
	if r.row != nil {
		said = reason(r.row.Why)
	} else if r.remote != nil {
		label, said = "its last event: ", reason(r.remote.Msg)
	}
	// A remote session's last event is any event: only the one that asked for him is a reason.
	known := said != "" && (r.row != nil || (needs && r.remote.State == "needs_me"))
	if class == "stalled" {
		known = note != ""
	}
	switch {
	case known:
	case v.remote():
		out = append(out, "why: not known for a session on another machine")
	case v.fleet.Fleet == nil:
		out = append(out, "why: the fleet was not read")
	default:
		out = append(out, "why: stemd gives no reason")
	}
	if said != "" {
		out = append(out, label+`"`+strings.ReplaceAll(said, `"`, "'")+`"`)
	}
	return state, out
}

// askLines are the open asks of the session, matched as the fleet counts them.
func (v *View) askLines(r record) []string {
	if v.fleet.Asks == nil {
		return []string{"open asks: not read yet"}
	}
	var project stemd.Name
	if r.entry != nil {
		project = r.entry.Project
	}
	name := v.target.Session
	var out []string
	for _, a := range v.fleet.Asks.Asks {
		if a.State == "ask-resolved" {
			continue
		}
		if (project != "" && a.Project == project) || a.Project == name || a.By == name {
			out = append(out, "  "+sanitize.Name(a.ID)+"  "+sanitize.Line(a.Text))
		}
	}
	return section("open asks", out)
}

// queueLines are the session's pending and refused sends: identifiers only, a send's text is never
// held (EC-04c). The queue is the local stemd's own, and a send to a session on another machine is
// never in it: stemd's `remote_send` op queues nothing and types nothing here, it puts one
// `send-requested` line on the bus for the target's stemd (brainstem/bin/stemd, op "remote_send").
// So a remote session's queue is not read here, and nothing is matched as "name@host" (RO-90
// corrects RO-13's assumption).
func (v *View) queueLines() []string {
	if v.remote() {
		return []string{RemoteQueue}
	}
	q := v.queue.Queue
	switch {
	case q != nil:
	case v.why == table.NotServed:
		return []string{"queue: not available from this stemd"}
	case v.why != "":
		return []string{"queue: not read: " + sanitize.Line(v.why)}
	default:
		return []string{"queue: not read yet"}
	}
	want := v.target.Session
	var out []string
	add := func(items []stemd.QueueItem, state string) {
		for _, m := range items {
			if m.Session != want && m.Target != want {
				continue
			}
			s := state
			if state == "queued" && bool(m.Stuck) {
				s = "stuck"
			}
			line := "  " + sanitize.Name(m.ID) + "  " + s
			if m.Waiting > 0 {
				line += "  " + mirror.Age(time.Duration(m.Waiting*float64(time.Second)))
			}
			if why := sanitize.Line(m.Why); why != "" {
				line += "  " + why
			}
			out = append(out, line)
		}
	}
	add(q.Queue, "queued")
	add(q.Refused, "refused")
	return section("queue", out)
}

// eventLines are the last LastLines bus lines of this session on this host, newest first, so that
// a short page cuts the oldest.
func (v *View) eventLines() []string {
	self := v.self()
	var out []string
	for _, l := range v.lines {
		if v.remote() && l.origin != v.target.Host {
			continue
		}
		if !v.remote() && l.origin != "" && l.origin != self {
			continue
		}
		when := "-"
		if l.e.TS > 0 {
			when = time.Unix(int64(l.e.TS), 0).In(v.loc).Format("15:04:05")
		}
		out = append(out, fmt.Sprintf("  %s  %s  %s", when, sanitize.Name(l.e.State), sanitize.Line(l.e.Msg)))
	}
	if n := len(out) - LastLines; n > 0 {
		out = slices.Delete(out, 0, n)
	}
	if len(out) == 0 { // the bus may hold older ones, or be down
		return []string{"last events: " + cmp.Or(v.bus, "none seen yet")}
	}
	slices.Reverse(out)
	return section("last events, newest first", out)
}

func section(title string, rows []string) []string {
	if len(rows) == 0 {
		return []string{title + ": none"}
	}
	return append([]string{title + " (" + strconv.Itoa(len(rows)) + "):"}, rows...)
}
