package stemd

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
)

// sseEvent is one dispatched server-sent event.
type sseEvent struct {
	Event string
	Data  string
	ID    string
	HasID bool
}

const maxSSELine = 8 << 20

var errSSELine = errors.New("stemd: event stream line too long")

// sseReader reads text/event-stream: fields event, data and id; comments (keepalives included)
// are skipped; an event is dispatched at a blank line when it has data.
type sseReader struct{ br *bufio.Reader }

func newSSEReader(r io.Reader) *sseReader { return &sseReader{bufio.NewReaderSize(r, 64<<10)} }

func (s *sseReader) line() (string, error) {
	var buf []byte
	for {
		frag, err := s.br.ReadSlice('\n')
		buf = append(buf, frag...)
		if len(buf) > maxSSELine {
			return "", errSSELine
		}
		if errors.Is(err, bufio.ErrBufferFull) {
			continue
		}
		if err != nil {
			return "", err // a line cut by the end of the stream is dropped
		}
		break
	}
	buf = buf[:len(buf)-1]
	if n := len(buf); n > 0 && buf[n-1] == '\r' {
		buf = buf[:n-1]
	}
	return string(buf), nil
}

// Next returns the next event that carries data.
func (s *sseReader) Next() (sseEvent, error) {
	var ev sseEvent
	var data []string
	for {
		l, err := s.line()
		if err != nil {
			return sseEvent{}, err
		}
		if l == "" {
			if data != nil {
				ev.Data = strings.Join(data, "\n")
				return ev, nil
			}
			ev = sseEvent{}
			continue
		}
		if l[0] == ':' {
			continue
		}
		field, value, _ := strings.Cut(l, ":")
		value = strings.TrimPrefix(value, " ")
		switch field {
		case "event":
			ev.Event = value
		case "data":
			data = append(data, value)
		case "id":
			if !strings.ContainsRune(value, 0) {
				ev.ID, ev.HasID = value, true
			}
		}
	}
}

// watchdog cancels a stream after a silence: every byte read pushes it back.
type watchdog struct {
	r     io.Reader
	timer *time.Timer
	d     time.Duration
}

func (w *watchdog) Read(p []byte) (int, error) {
	n, err := w.r.Read(p)
	if n > 0 {
		w.timer.Reset(w.d)
	}
	return n, err
}

func isSSE(contentType string) bool {
	mt, _, err := mime.ParseMediaType(contentType)
	return err == nil && mt == "text/event-stream"
}

var (
	errStreamEnded = errors.New("stemd: stream ended")
	errNotSSE      = errors.New("stemd: not an event stream")
)

// silentError is a stream the watchdog cut.
type silentError struct{ d time.Duration }

func (e *silentError) Error() string { return "stemd: stream silent for " + e.d.String() }

// openStream GETs an event stream. The watchdog runs from before the request, so a stemd that
// never answers is cut too. The caller stops dog and closes the body.
func (c *Client) openStream(ctx context.Context, route, path string, hdr http.Header) (*sseReader, io.Closer, func() error, error) {
	sctx, cancel := context.WithCancel(ctx)
	var silent atomic.Bool
	dog := time.AfterFunc(c.opts.Watchdog, func() { silent.Store(true); cancel() })
	stop := func() error {
		dog.Stop()
		cancel()
		if silent.Load() && ctx.Err() == nil {
			return &silentError{c.opts.Watchdog}
		}
		return nil
	}
	if hdr == nil {
		hdr = http.Header{}
	}
	hdr.Set("Accept", "text/event-stream")
	resp, err := c.do(sctx, route, path, nil, hdr)
	if err != nil {
		if s := stop(); s != nil {
			err = s
		}
		return nil, nil, nil, err
	}
	if !isSSE(resp.Header.Get("Content-Type")) {
		resp.Body.Close()
		stop()
		return nil, nil, nil, errNotSSE
	}
	return newSSEReader(&watchdog{resp.Body, dog, c.opts.Watchdog}), resp.Body, stop, nil
}

func sleep(ctx context.Context, d time.Duration) bool {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-t.C:
		return true
	case <-ctx.Done():
		return false
	}
}

// outage tracks one spell without a live screen or bus.
type outage struct {
	since time.Time
	fails int
}

func (o *outage) ok() { o.since, o.fails = time.Time{}, 0 }

// start marks the outage and returns when it began.
func (o *outage) start() time.Time {
	if o.since.IsZero() {
		o.since = time.Now()
	}
	return o.since
}

// deliverFrame puts f on ch, replacing an unread frame: a slow reader gets the newest screen,
// never a queue of old ones.
func deliverFrame(ctx context.Context, ch chan Frame, f Frame) bool {
	for {
		select {
		case ch <- f:
			return true
		case <-ctx.Done():
			return false
		default:
		}
		select {
		case <-ch:
		default:
		}
	}
}

// ScreenStream follows target's screen until ctx ends, then closes the channel.
//
// It uses /api/screen/<x>/stream only when health says the stream exists (StreamAvailable), and
// otherwise polls Screen every 500 ms (1000 ms for a remote target) with Frame.Polled set. If a
// chosen stream answers anything but text/event-stream, the client polls for the rest of the
// process and says so once. A lost stream or a failed poll is a FrameReconnecting carrying when
// the screen stopped being live, then a retry on decision 6's backoff. A refusal (wrong door, not
// the conductor) is a FrameClosed and the end.
func (c *Client) ScreenStream(ctx context.Context, t Target) <-chan Frame {
	ch := make(chan Frame, 1)
	go c.mirror(ctx, t, ch)
	return ch
}

func (c *Client) mirror(ctx context.Context, t Target, ch chan Frame) {
	defer close(ch)
	if _, err := c.targetPath(t); err != nil {
		deliverFrame(ctx, ch, Frame{Kind: FrameClosed, Target: t, Err: err})
		return
	}
	var o outage
	for ctx.Err() == nil {
		err := c.ensure(ctx)
		if err == nil {
			if c.streamChosen() {
				err = c.streamScreen(ctx, t, ch, &o)
			} else {
				err = c.pollScreen(ctx, t, ch, &o)
			}
		}
		if ctx.Err() != nil {
			return
		}
		if errors.Is(err, errNotSSE) {
			continue // now polling
		}
		if IsRefusal(err) {
			deliverFrame(ctx, ch, Frame{Kind: FrameClosed, Target: t, Err: err})
			return
		}
		since := o.start()
		if !deliverFrame(ctx, ch, Frame{Kind: FrameReconnecting, Target: t, Since: since, Err: err}) {
			return
		}
		d := c.opts.backoff(o.fails)
		o.fails++
		if !sleep(ctx, d) {
			return
		}
	}
}

func (c *Client) fallBack() {
	c.mu.Lock()
	told := c.pollOnly
	c.pollOnly = true
	c.mu.Unlock()
	if !told {
		c.notify("stemd: the screen stream did not answer as a stream; polling screens instead")
	}
}

type frameData struct {
	Seq        int64        `json:"seq"`
	CapturedAt Opt[float64] `json:"captured_at"`
	Cols       int          `json:"cols"`
	Rows       int          `json:"rows"`
	Cursor     Opt[Cursor]  `json:"cursor"`
	Text       Text         `json:"text"`
	Remote     Flag         `json:"remote"`
}

func (c *Client) streamScreen(ctx context.Context, t Target, ch chan Frame, o *outage) error {
	p, err := c.targetPath(t)
	if err != nil {
		return err
	}
	r, body, stop, err := c.openStream(ctx, "screen-stream", "/api/screen/"+p+"/stream", nil)
	var se *StatusError
	if errors.Is(err, errNotSSE) || errors.As(err, &se) {
		c.fallBack()
		return errNotSSE
	}
	if err != nil {
		return err
	}
	defer body.Close()
	defer stop()
	for {
		ev, err := r.Next()
		if err != nil {
			if s := stop(); s != nil {
				return s
			}
			if errors.Is(err, io.EOF) {
				return errStreamEnded
			}
			return err
		}
		var f Frame
		switch ev.Event {
		case "frame", "":
			var d frameData
			if err := json.Unmarshal([]byte(ev.Data), &d); err != nil {
				stop()
				return &DecodeError{"screen-stream", err}
			}
			f = Frame{Kind: FrameScreen, Target: t, Seq: d.Seq, CapturedAt: d.CapturedAt, Cols: d.Cols,
				Rows: d.Rows, Cursor: d.Cursor, Text: d.Text, Remote: bool(d.Remote) || c.remote(t)}
		case "gone":
			f = Frame{Kind: FrameGone, Target: t}
		default:
			continue
		}
		o.ok()
		if !deliverFrame(ctx, ch, f) {
			stop()
			return ctx.Err()
		}
	}
}

func sameFrame(a, b Frame) bool {
	return a.Kind == b.Kind && a.Text == b.Text && a.Cols == b.Cols && a.Rows == b.Rows && a.Cursor == b.Cursor
}

func (c *Client) pollScreen(ctx context.Context, t Target, ch chan Frame, o *outage) error {
	every := c.pollEvery(t)
	var last Frame
	first := true
	for {
		s, err := c.Screen(ctx, t, 0)
		var f Frame
		switch {
		case IsGone(err):
			f = Frame{Kind: FrameGone, Target: t, Polled: true}
		case err != nil:
			return err
		default:
			f = Frame{Kind: FrameScreen, Target: t, CapturedAt: s.CapturedAt, Cols: s.Cols, Rows: s.PaneRows(),
				Cursor: s.Cursor, Text: s.Text, Remote: bool(s.Remote) || c.remote(t), Polled: true}
		}
		wasDown := !o.since.IsZero()
		o.ok()
		if first || wasDown || !sameFrame(last, f) {
			if !deliverFrame(ctx, ch, f) {
				return ctx.Err()
			}
			last, first = f, false
		}
		if !sleep(ctx, every) {
			return ctx.Err()
		}
	}
}

// pollEvery is the polling interval for t: remote screens cost a hop to the runner.
func (c *Client) pollEvery(t Target) time.Duration {
	if c.remote(t) {
		return c.opts.PollRemote
	}
	return c.opts.PollLocal
}

// Events follows the bus from fromID (a BusEvent's ID; 0 is the oldest line stemd still has, and
// a negative id means "from now") until ctx ends, then closes the channel. On a disconnect it
// sends one EventReconnecting with the time the stream went down, waits decision 6's backoff and
// resumes with Last-Event-ID; if stemd no longer has that point it sends EventResync first.
// Lines are never dropped by the client: a reader that stops reading is, by stemd, and resumes.
func (c *Client) Events(ctx context.Context, fromID int64) <-chan BusEvent {
	ch := make(chan BusEvent, 64)
	go c.events(ctx, fromID, ch)
	return ch
}

func (c *Client) events(ctx context.Context, last int64, ch chan BusEvent) {
	defer close(ch)
	send := func(e BusEvent) bool {
		select {
		case ch <- e:
			return true
		case <-ctx.Done():
			return false
		}
	}
	if c.t.kind == KindTunnel {
		send(BusEvent{Kind: EventClosed, Err: ErrNoEventStream})
		return
	}
	var o outage
	for ctx.Err() == nil {
		err := c.ensure(ctx)
		if err == nil {
			err = c.eventStream(ctx, &last, send, &o)
		}
		if ctx.Err() != nil {
			return
		}
		if IsRefusal(err) {
			send(BusEvent{Kind: EventClosed, Err: err})
			return
		}
		if !send(BusEvent{Kind: EventReconnecting, ID: last, Since: o.start(), Err: err}) {
			return
		}
		d := c.opts.backoff(o.fails)
		o.fails++
		if !sleep(ctx, d) {
			return
		}
	}
}

type busLineJSON struct {
	TS      float64 `json:"ts"`
	Session Name    `json:"session"`
	Window  Name    `json:"window"`
	State   Name    `json:"state"`
	Msg     Text    `json:"msg"`
	Cwd     Text    `json:"cwd"`
	NType   Name    `json:"ntype"`
	Source  Name    `json:"source"`
	LastMsg Text    `json:"last_msg"`
	Origin  Name    `json:"origin"`
}

func (c *Client) eventStream(ctx context.Context, last *int64, send func(BusEvent) bool, o *outage) error {
	hdr := http.Header{}
	if *last >= 0 {
		hdr.Set("Last-Event-ID", strconv.FormatInt(*last, 10))
	}
	r, body, stop, err := c.openStream(ctx, "events", "/events", hdr)
	if err != nil {
		return err
	}
	defer body.Close()
	defer stop()
	o.ok()
	for {
		ev, err := r.Next()
		if err != nil {
			if s := stop(); s != nil {
				return s
			}
			if errors.Is(err, io.EOF) {
				return errStreamEnded
			}
			return err
		}
		var e BusEvent
		switch ev.Event {
		case "resync":
			var d struct {
				Asked int64 `json:"asked"`
				From  int64 `json:"from"`
			}
			_ = json.Unmarshal([]byte(ev.Data), &d)
			e = BusEvent{Kind: EventResync, ID: d.From, Asked: d.Asked, From: d.From}
			*last = d.From
		case "", "message":
			var l busLineJSON
			_ = json.Unmarshal([]byte(ev.Data), &l)
			e = BusEvent{Kind: EventLine, TS: l.TS, Session: l.Session, Window: l.Window, State: l.State,
				Msg: l.Msg, Cwd: l.Cwd, NType: l.NType, Source: l.Source, LastMsg: l.LastMsg, Origin: l.Origin, Raw: Text(ev.Data)}
			if ev.HasID {
				if id, err := strconv.ParseInt(ev.ID, 10, 64); err == nil {
					e.ID, *last = id, id
				}
			}
		default:
			continue
		}
		if !send(e) {
			stop()
			return ctx.Err()
		}
	}
}
