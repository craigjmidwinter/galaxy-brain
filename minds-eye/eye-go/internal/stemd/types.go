package stemd

import (
	"bytes"
	"encoding/json"
	"time"
)

// Text is a string that came from stemd: a note, an ask, a bus line, pane text. It is untrusted,
// and the sanitiser's lint (internal/sanitize/lint_test.go) follows it into every view: a view
// draws it only through sanitize.Line or vt.ParseSGR.
type Text string

// Name is a short identifier that came from stemd: a session, a host, a state, a closed code. It is
// as untrusted as Text; views draw it through sanitize.Name.
type Name string

// Opt is a value the server may leave out. Absent, null, or of the wrong shape is "unknown"
// (OK false), never the zero value: a fleet row with no clients field has unknown clients, not
// zero clients (SC decision 12).
type Opt[T any] struct {
	V  T
	OK bool
}

// Some is a known value.
func Some[T any](v T) Opt[T] { return Opt[T]{V: v, OK: true} }

// Get returns the value and whether it is known.
func (o Opt[T]) Get() (T, bool) { return o.V, o.OK }

// UnmarshalJSON never fails: a value it cannot read is unknown.
func (o *Opt[T]) UnmarshalJSON(b []byte) error {
	*o = Opt[T]{}
	if bytes.Equal(bytes.TrimSpace(b), []byte("null")) {
		return nil
	}
	var v T
	if json.Unmarshal(b, &v) != nil {
		return nil
	}
	o.V, o.OK = v, true
	return nil
}

// Flag is a boolean stemd sometimes serves as a number (pinned is false or 1).
type Flag bool

// UnmarshalJSON reads true, false, null, or a number (non-zero is true).
func (f *Flag) UnmarshalJSON(b []byte) error {
	var v any
	if json.Unmarshal(b, &v) != nil {
		*f = false
		return nil
	}
	switch x := v.(type) {
	case bool:
		*f = Flag(x)
	case float64:
		*f = x != 0
	default:
		*f = false
	}
	return nil
}

// DoorKind is health's door field: true on the eye's port door (SC-02), "unix" on the socket (SC-08).
type DoorKind int

const (
	DoorAbsent DoorKind = iota // absent, false or null: not a door
	DoorPort                   // true
	DoorUnix                   // "unix"
	DoorOther                  // anything else
)

func (d DoorKind) String() string {
	return [...]string{"absent", "port", "unix", "other"}[d]
}

// UnmarshalJSON accepts both shapes and never fails.
func (d *DoorKind) UnmarshalJSON(b []byte) error {
	switch string(bytes.TrimSpace(b)) {
	case "true":
		*d = DoorPort
	case `"unix"`:
		*d = DoorUnix
	case "false", "null":
		*d = DoorAbsent
	default:
		*d = DoorOther
	}
	return nil
}

// Health is /api/health (SC-01, SC-02, SC-08). A stemd from before eye-contract/1 serves none of
// EyeContract, Features, Door or Conductor.
type Health struct {
	OK          bool       `json:"ok"`
	EyeContract Opt[int]   `json:"eye_contract"`
	Features    []Name     `json:"features"`
	Now         float64    `json:"now"`
	Door        DoorKind   `json:"door"`
	Conductor   bool       `json:"conductor"`
	Writes      Opt[bool]  `json:"writes"`
	Device      Name       `json:"device"`
	Scopes      []Name     `json:"scopes"`
	ExpiresAt   Opt[int64] `json:"expires_at"`
}

// Mux is the multiplexer a session runs in.
type Mux struct {
	Name    Name `json:"name"`
	Version Name `json:"version"`
}

// FleetRow is one agent of /api/fleet: a session on the stemd's own host.
type FleetRow struct {
	ID        Name         `json:"id"`
	Session   Name         `json:"session"`
	Window    Name         `json:"window"`
	CCState   Name         `json:"cc_state"`
	Activity  float64      `json:"activity"`
	Pane      Name         `json:"pane"`
	Note      Text         `json:"note"`
	Why       Text         `json:"why"`
	Harness   Name         `json:"harness"`
	Viewer    Flag         `json:"viewer"`
	SeenAt    float64      `json:"seen_at"`
	PaneID    Name         `json:"pane_id"`
	PanePID   Opt[int]     `json:"pane_pid"`
	Created   float64      `json:"created"`
	QuietFor  float64      `json:"quiet_for"`
	CCRole    Name         `json:"cc_role"`
	Snoozed   Opt[float64] `json:"snoozed"`
	LastTurn  float64      `json:"last_turn"`
	Pinned    Flag         `json:"pinned"`
	Clients   Opt[int]     `json:"clients"`
	WindowSz  Opt[Name]    `json:"window_size"`
	Mux       Opt[Mux]     `json:"mux"`
	CtxTokens Opt[int]     `json:"ctx_tokens"` // measured sessions only (S6)
	CtxLimit  Opt[int]     `json:"ctx_limit"`  // not served today (S6)
}

// Fleet is /api/fleet.
type Fleet struct {
	Agents  []FleetRow `json:"agents"`
	Stale   float64    `json:"stale"`
	Surveys int        `json:"surveys"`
}

// RemoteSession is a session a runner reports in /api/federation.
type RemoteSession struct {
	Session Name    `json:"session"`
	Runner  Name    `json:"runner"`
	Live    Flag    `json:"live"`
	Harness Name    `json:"harness"`
	Cwd     Text    `json:"cwd"`
	Kind    Name    `json:"kind"`
	Created float64 `json:"created"`
	Brief   Text    `json:"brief"`
	State   Name    `json:"state"`
	By      Name    `json:"by"`
	TS      float64 `json:"ts"`
	Msg     Text    `json:"msg"`
	LastMsg Text    `json:"last_msg"`
	Source  Name    `json:"source"`
}

// Runner is one runner of /api/federation.
type Runner struct {
	Runner    Name            `json:"runner"`
	Host      Name            `json:"host"`
	OS        Name            `json:"os"`
	Reachable Flag            `json:"reachable"`
	Error     Text            `json:"error"`
	Bearer    Name            `json:"bearer"` // how stemd authenticates to the runner, not a secret
	Addr      Name            `json:"addr"`
	Observed  Flag            `json:"observed"` // a host seen on the bus with no runner record (API.md)
	Sessions  []RemoteSession `json:"sessions"`
}

// Federation is /api/federation.
type Federation struct {
	At      float64  `json:"at"`
	Self    Name     `json:"self"`
	Runners []Runner `json:"runners"`
}

// IndexEntry is one session of /api/sessions-index.
type IndexEntry struct {
	ID       Name    `json:"id"`
	Name     Name    `json:"name"`
	Runner   Name    `json:"runner"`
	State    Name    `json:"state"`
	Live     Name    `json:"live"`
	TS       float64 `json:"ts"`
	Kind     Name    `json:"kind"`
	Project  Name    `json:"project"`
	Source   Name    `json:"source"`
	Observed Name    `json:"observed"`
	Harness  Name    `json:"harness"`
	Pane     Name    `json:"pane"`
}

// Record is one shown-state record of /api/sessions-index (SC-05).
type Record struct {
	Host    Name    `json:"host"`
	Session Name    `json:"session"`
	Shown   Name    `json:"shown"`
	Since   float64 `json:"since"`
	Project Name    `json:"project"`
}

// SessionsIndex is /api/sessions-index.
type SessionsIndex struct {
	Schema       Name         `json:"schema"`
	At           float64      `json:"at"`
	ReconciledAt float64      `json:"reconciled_at"`
	Self         Name         `json:"self"`
	Sessions     []IndexEntry `json:"sessions"`
	Snoozed      []Name       `json:"snoozed"`
	Records      []Record     `json:"records"`
}

// Focus is /api/focus.
type Focus struct {
	Session Name    `json:"session"`
	TS      float64 `json:"ts"`
	Source  Name    `json:"source"`
}

// Ask is one ask of /api/asks.
type Ask struct {
	ID        Name    `json:"id"`
	Project   Name    `json:"project"`
	Text      Text    `json:"text"`
	State     Name    `json:"state"`
	Opened    float64 `json:"opened"`
	Changed   float64 `json:"changed"`
	SrcOffset int64   `json:"src_offset"`
	By        Name    `json:"by"`

	// SnoozedUntil is served on /api/asks when an ask is snoozed (EC-04e; RO-16b's finding).
	SnoozedUntil Opt[int64] `json:"snoozed_until"`
}

// Asks is /api/asks.
type Asks struct {
	Available Flag    `json:"available"`
	At        float64 `json:"at"`
	Count     int     `json:"count"`
	Asks      []Ask   `json:"asks"`
}

// Pin is one item of /api/board.
type Pin struct {
	ID     Name    `json:"id"`
	Kind   Name    `json:"kind"`
	Text   Text    `json:"text"`
	Owner  Name    `json:"owner"` // who pinned it; a decision has none
	Pinned float64 `json:"pinned"`
	Open   Flag    `json:"open"`
}

// Board is /api/board.
type Board struct {
	Available Flag    `json:"available"`
	At        float64 `json:"at"`
	Count     int     `json:"count"`
	Board     []Pin   `json:"board"`
}

// Spec is what a live-control or enter-secret request asks for. The other keys of `spec` are
// ignored, and there is deliberately no field a secret's value could be in. A key of the wrong
// shape is unknown and leaves the others.
type Spec struct {
	Target Opt[Name] `json:"target"` // live-control: the session
	Action Opt[Text] `json:"action"` // live-control: what the operator would be granting
	Name   Opt[Text] `json:"name"`   // enter-secret: what the secret is
	Sink   Opt[Text] `json:"sink"`   // enter-secret: where it is delivered
}

// Priority is a request's `priority`: the contract's object (Level, Basis and the rest) or, for a
// board decision, its bare integer (Rank).
type Priority struct {
	Rank       Opt[int]  `json:"-"`
	Level      Opt[Name] `json:"level"`
	Basis      Opt[Name] `json:"basis"`
	Due        Opt[Name] `json:"due"` // RFC 3339
	WaitingOn  Opt[Text] `json:"waiting_on"`
	AssertedBy Opt[Name] `json:"asserted_by"`
}

// UnmarshalJSON accepts an object or an integer. Anything else is an error, which the enclosing
// Opt turns into unknown.
func (p *Priority) UnmarshalJSON(b []byte) error {
	*p = Priority{}
	if t := bytes.TrimSpace(b); len(t) > 0 && t[0] == '{' {
		type object Priority // without this method
		return json.Unmarshal(t, (*object)(p))
	}
	var n int
	if err := json.Unmarshal(b, &n); err != nil {
		return err
	}
	p.Rank = Some(n)
	return nil
}

// Request is one open request of /api/requests.
type Request struct {
	ID      Name   `json:"id"`
	Kind    Name   `json:"kind"`
	Store   Name   `json:"store"`
	Project Name   `json:"project"`
	Text    Text   `json:"text"`
	Opened  Name   `json:"opened"` // RFC 3339
	Version Name   `json:"version"`
	Options []Text `json:"options"`
	By      Name   `json:"by"`
	// Image and OptionImages are URLs, as text: the eye never fetches them. OptionImages is
	// parallel to Options; a slot with no image is "".
	Image        Opt[Text]     `json:"image"`
	OptionImages Opt[[]Text]   `json:"option_images"`
	Spec         Opt[Spec]     `json:"spec"`
	SnoozedUntil Opt[int64]    `json:"snoozed_until"` // epoch seconds
	Priority     Opt[Priority] `json:"priority"`
	Session      Opt[Name]     `json:"session"` // who asked (M-02)
	Host         Opt[Name]     `json:"host"`    // M-02
}

// Requests is /api/requests.
type Requests struct {
	Generated Name      `json:"generated"`
	Requests  []Request `json:"requests"`
}

// DecidedItem is one item of /api/decided.
type DecidedItem struct {
	Type      Name     `json:"type"`
	ID        Name     `json:"id"`
	Text      Text     `json:"text"`
	Project   Name     `json:"project"`
	Options   []Text   `json:"options"`
	Choice    Opt[int] `json:"choice"`
	Label     Text     `json:"label"`
	AskedAt   float64  `json:"asked_at"`
	DecidedAt float64  `json:"decided_at"`
	Dismissed Flag     `json:"dismissed"`
	// Outcome is "answered" or "withdrawn" (M-02); unknown is neither.
	Outcome Opt[Name] `json:"outcome"`
	By      Opt[Name] `json:"by"`
}

// Decided is /api/decided.
type Decided struct {
	Available Flag          `json:"available"`
	At        float64       `json:"at"`
	Count     int           `json:"count"`
	Total     int           `json:"total"`
	Decided   []DecidedItem `json:"decided"`
}

// QueueItem is one pending or refused send. It deliberately has no text field: stemd's queue reply may carry the
// send's text, and the eye never decodes or holds it (EC-04c; the eye shows identifiers, never a send's text).
type QueueItem struct {
	ID       Name    `json:"id"`
	Session  Name    `json:"session"`
	Target   Name    `json:"target"`
	Source   Name    `json:"source"`
	Waiting  float64 `json:"waiting"`
	Tries    int     `json:"tries"`
	Why      Text    `json:"why"`
	Collapse Name    `json:"collapse"`
	Harness  Name    `json:"harness"`
	Stuck    Flag    `json:"stuck"`
}

// Queue is /api/queue.
type Queue struct {
	Queue   []QueueItem `json:"queue"`
	Refused []QueueItem `json:"refused"`
}

// Bus is /api/bus: the bus watcher's state.
type Bus struct {
	Unconsumed  int64   `json:"unconsumed"`
	Cursor      int64   `json:"cursor"`
	Size        int64   `json:"size"`
	Behind      int64   `json:"behind"`
	Watching    Flag    `json:"watching"`
	WatchEvery  float64 `json:"watch_every"`
	WatchAge    float64 `json:"watch_age"`
	SilentFound int     `json:"silent_found"`
}

// DialogOption is one choice of a dialog: the key that picks it, its words and whether the cursor
// is on it. A bare string (what the eye's first stand-in fixture had) is a label alone.
type DialogOption struct {
	Key      Name `json:"key"`
	Label    Text `json:"label"`
	Selected Flag `json:"selected"`
}

// UnmarshalJSON accepts an object or a string. Anything else is an empty option: one odd element
// does not cost the dialog.
func (o *DialogOption) UnmarshalJSON(b []byte) error {
	*o = DialogOption{}
	type object DialogOption // without this method
	var v object
	var s string
	switch {
	case json.Unmarshal(b, &s) == nil:
		o.Label = Text(s)
	case json.Unmarshal(b, &v) == nil:
		*o = DialogOption(v)
	}
	return nil
}

// Dialog is /api/dialog/<session>.
type Dialog struct {
	Session Name           `json:"session"`
	State   Name           `json:"state"`
	Ask     Text           `json:"ask"`
	Options []DialogOption `json:"options"`
	Keys    []Name         `json:"keys"`
}

// Cursor is a pane's cursor.
type Cursor struct {
	X       int  `json:"x"`
	Y       int  `json:"y"`
	Visible bool `json:"visible"`
}

// Screen is /api/screen/<x>. Text is SGR-coloured lines: it goes to vt.ParseSGR, never to a
// terminal as it is. Rows is the number of lines returned on a local screen and the pane's height
// on a remote one; Height is the pane's height on both (eye-contract/1), so read PaneRows. A stemd
// from before eye-contract/1 serves no cols and no height.
type Screen struct {
	Session    Name         `json:"session"`
	Runner     Name         `json:"runner"`
	Remote     Flag         `json:"remote"`
	Name       Name         `json:"name"`
	Window     Name         `json:"window"`
	Text       Text         `json:"text"`
	Cols       int          `json:"cols"`
	Rows       int          `json:"rows"`
	Height     Opt[int]     `json:"height"`
	CapturedAt Opt[float64] `json:"captured_at"`
	Cursor     Opt[Cursor]  `json:"cursor"`
	Truncated  Flag         `json:"truncated"`
	Mode       Name         `json:"mode"`
}

// PaneRows is the pane's height: Height, or Rows from a stemd that does not report it.
func (s Screen) PaneRows() int {
	if h, ok := s.Height.Get(); ok {
		return h
	}
	return s.Rows
}

// Target names a session: Session on Host. Host "" (or the stemd's own host, once the client has
// learned it from Federation or SessionsIndex) is a local session; any other host is a runner's.
// The client forms "name" or "name@runner" from it and URL-encodes it.
type Target struct {
	Host    Name
	Session Name
}

// FrameKind says what a Frame carries.
type FrameKind int

const (
	FrameScreen       FrameKind = iota // a screen: Seq, Cols, Rows, Cursor, Text
	FrameGone                          // the session is gone; frames resume if it returns
	FrameReconnecting                  // the screen is not live since Since; Err says why
	FrameClosed                        // the last frame: the client refuses this stemd (Err)
)

// Frame is one update of a mirror. A view shows a FrameReconnecting as the age of the last screen,
// never as a live one.
type Frame struct {
	Kind       FrameKind
	Target     Target
	Seq        int64 // the stream's sequence; 0 when polled
	CapturedAt Opt[float64]
	Cols, Rows int
	Cursor     Opt[Cursor]
	Text       Text
	Remote     bool
	// Polled is true when the frame came from polling Screen, not from the stream route.
	Polled bool
	// Since is when the screen stopped being live (FrameReconnecting).
	Since time.Time
	Err   error
}

// EventKind says what a BusEvent carries.
type EventKind int

const (
	EventLine         EventKind = iota // one bus line
	EventResync                        // the resume point was gone: lines from From on follow, some were missed
	EventReconnecting                  // the stream is down since Since; Err says why
	EventClosed                        // the last event: the client refuses this stemd (Err)
)

// BusEvent is one item of the /events stream.
type BusEvent struct {
	Kind EventKind
	ID   int64 // the byte offset after the line: resume from it with Events(ctx, ID)
	// The line's fields, when it is a JSON object.
	TS      float64
	Session Name
	Window  Name
	State   Name
	Msg     Text
	Cwd     Text
	NType   Name
	Source  Name
	LastMsg Text
	// Origin is the node a mirrored line came from; "" for a line of the stemd's own host.
	Origin Name
	// Raw is the line as stemd sent it.
	Raw Text
	// EventResync: the id asked for and the id the stream resumed from.
	Asked, From int64
	// EventReconnecting: when the stream went down, and why.
	Since time.Time
	Err   error
}
