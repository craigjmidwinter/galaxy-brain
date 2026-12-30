// Package events is the eye's events view (EPIC-read-only RO-12): the live bus tail. It shows what
// the bus carries and nothing else; it never fetches a send's text. Follow reads the stream and
// posts Data; Update stores it and View draws. Nothing in View or Update touches the network.
package events

import (
	"encoding/json"
	"sort"
	"strconv"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

const (
	// MaxLines bounds what is held; the oldest line goes first.
	MaxLines = 5000
	// maxRaw bounds one line as kept for `d`; msgRunes one msg as a cell.
	maxRaw   = 64 << 10
	msgRunes = 1000

	resyncText = "(stream resynced: lines may be missing)"
	stamp      = "2006-01-02 15:04:05" // the time cell; the table draws the clock part
)

// entry is what is kept of one line besides its cells.
type entry struct {
	seq    uint64
	raw    stemd.Text
	cut    bool
	target stemd.Target
}

// log is the bounded list of lines, in the stream's order.
type log struct {
	rows    []table.Row
	byKey   map[string]entry
	resyncs []uint64 // each marker's place: it is drawn before the first row with a later seq
	seq     uint64
}

func (l *log) reset() { l.rows, l.resyncs, l.byKey = nil, nil, map[string]entry{} }

func clip(s string, n int) string {
	i := 0
	for at := range s {
		if i == n {
			return s[:at]
		}
		i++
	}
	return s
}

func dash(s string) string {
	if s == "" {
		return "-"
	}
	return s
}

// add takes one line or resync; other events are not rows.
func (l *log) add(e stemd.BusEvent, loc *time.Location) {
	if l.byKey == nil {
		l.reset()
	}
	l.seq++
	switch e.Kind {
	case stemd.EventResync:
		l.resyncs = append(l.resyncs, l.seq)
		return
	case stemd.EventLine:
	default:
		return
	}
	// A line mirrored from another node carries that node's name in "origin".
	var extra struct {
		Origin stemd.Name `json:"origin"`
	}
	_ = json.Unmarshal([]byte(e.Raw), &extra)
	when := "-"
	if e.TS > 0 {
		when = time.Unix(int64(e.TS), 0).In(loc).Format(stamp)
	}
	key := "#" + strconv.FormatInt(e.ID, 10)
	if _, dup := l.byKey[key]; dup || e.ID == 0 { // a rewritten bus repeats offsets
		key += "." + strconv.FormatUint(l.seq, 10)
	}
	ent := entry{seq: l.seq, raw: e.Raw, target: stemd.Target{Host: extra.Origin, Session: e.Session}}
	if len(ent.raw) > maxRaw {
		ent.raw, ent.cut = ent.raw[:maxRaw], true
	}
	l.byKey[key] = ent
	l.rows = append(l.rows, table.Row{Key: key, Cells: []string{
		when,
		dash(sanitize.Name(e.State)),
		dash(sanitize.Name(e.Session)),
		dash(sanitize.Name(extra.Origin)),
		dash(sanitize.Name(e.Source)),
		clip(sanitize.Line(e.Msg), msgRunes),
	}})
}

// trim drops the oldest lines past MaxLines, and markers older than what is left.
func (l *log) trim() {
	if n := len(l.rows) - MaxLines; n > 0 {
		for _, r := range l.rows[:n] {
			delete(l.byKey, r.Key)
		}
		l.rows = append(l.rows[:0:0], l.rows[n:]...)
	}
	if len(l.rows) == 0 {
		if n := len(l.resyncs); n > 1 {
			l.resyncs = l.resyncs[n-1:]
		}
		return
	}
	first := l.byKey[l.rows[0].Key].seq
	i := sort.Search(len(l.resyncs), func(i int) bool { return l.resyncs[i] >= first })
	// The newest marker before the oldest line still says that lines before it are missing.
	if i > 0 {
		i--
	}
	l.resyncs = l.resyncs[i:]
}
