//go:build preview

// The preview's legacy transport (EPIC-read-only RO-16, LEAD-AMENDMENTS-r2.3 "RO-16"; Bosun's Q7
// ruling). Compiled only under the `preview` build tag: the default and readonly builds never
// contain it, and a symbol test (legacy7431_symbols_test.go) proves it.
//
// It is the one place the eye dials stemd's full API, 127.0.0.1:7431, and it reads only:
//   - a request that is not a GET with no body is refused here, before anything is dialled or
//     written;
//   - only the live pin's read routes are sent: /api/health, /api/fleet, /api/federation,
//     /api/screen/<x>, /api/asks, /api/board and /events. Never a stream route,
//     /api/screen/<x>/stream or another path ending /stream (on the live pin /api/screen/<x>/stream is the
//     screen of a session named "<x>/stream", S7; a session named "stream" is read). Every other
//     route the client knows is answered here with a 404 (code "not-on-live-pin") and never sent;
//   - no credential, no cookie, no proxy, no redirect.
//
// It adapts the pin's shapes to the client's types without inventing a value: a field the pin
// does not serve stays absent (Opt unknown), and the header notes (Legacy7431Notes) say what is
// missing. The adapter is deleted when the read-only pin is installed.
package stemd

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"math"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"
)

// kindLegacy7431 is the preview's transport kind.
const kindLegacy7431 Kind = "legacy7431"

// legacy7431Host is the only address the preview dials.
const legacy7431Host = "127.0.0.1:7431"

// The header notes of the preview. Each is a fixed phrase, never server text.
const (
	Legacy7431NoteContract  = "no contract number: live pin"
	Legacy7431NoteConductor = "conductor: not checked (live pin)"
	Legacy7431NoteFleet     = "fleet: live sessions only (no index yet)"
	Legacy7431NoteScreens   = "screens: polled 1s (no stream on the live pin)"
)

// ErrLegacy7431NotGET is a request the preview refuses before anything is written.
var ErrLegacy7431NotGET = errors.New("stemd: the preview reads only; a request that is not a bodiless GET is refused")

// ErrLegacy7431Route is a request for a path the preview never sends (a stream route, a query it
// does not know, another host).
var ErrLegacy7431Route = errors.New("stemd: the preview does not send this request")

// ErrLegacy7431Runner is a live pin whose health says it is a runner: its fleet is partial.
var ErrLegacy7431Runner = ErrNotConductor

// NewLegacy7431 is the preview's transport: http://127.0.0.1:7431, GET only, read routes only.
func NewLegacy7431() *Transport {
	var d net.Dialer
	return newLegacy7431(func(ctx context.Context, _, _ string) (net.Conn, error) {
		return d.DialContext(ctx, "tcp4", legacy7431Host)
	})
}

// newLegacy7431 takes the dialler so tests can serve fixtures in-process; the URL's host is
// always 127.0.0.1:7431.
func newLegacy7431(dial func(ctx context.Context, network, addr string) (net.Conn, error)) *Transport {
	rt := &legacy7431RT{base: httpTransport(dial)}
	return &Transport{kind: kindLegacy7431, base: "http://" + legacy7431Host, where: legacy7431Host, rt: rt}
}

// NewLegacy7431Fake is the preview transport with its dials served by h in-process: no socket, no
// port. Every rule of the transport applies (GET only, the pin's read routes, the URL host
// 127.0.0.1:7431); only the dial differs. For tests of the preview's wiring.
func NewLegacy7431Fake(h http.Handler) *Transport {
	l := &pipeListener{conns: make(chan net.Conn), done: make(chan struct{})}
	srv := &http.Server{Handler: h}
	go func() { _ = srv.Serve(l) }()
	t := newLegacy7431(l.dial)
	t.closer = func() {
		_ = srv.Close()
		_ = l.Close()
	}
	return t
}

// OpenLegacy7431 is the preview's client: the legacy transport, screens polled every second, and
// the preview's own health check done (see Legacy7431Check). On error the eye exits 3.
func OpenLegacy7431(ctx context.Context, opts Options) (*Client, Health, error) {
	c := NewLegacy7431Client(opts)
	h, err := Legacy7431Check(ctx, c)
	if err != nil {
		c.Close()
		return nil, h, err
	}
	return c, h, nil
}

// NewLegacy7431Client is a client over NewLegacy7431 that polls screens every second, local and
// remote alike (as stem-mirror does). Call Legacy7431Check before any other method.
func NewLegacy7431Client(opts Options) *Client {
	opts.PollLocal, opts.PollRemote = time.Second, time.Second
	return New(NewLegacy7431(), opts)
}

// Legacy7431Check replaces decision 4's health check for the preview client, and must run before
// any other request (Client.Health itself keeps the gated rule and refuses the live pin, which
// serves no `conductor`). It reads /api/health once and refuses a pin whose health names a
// conductor it pulls from (`federation.conductor`, served on a runner only): that stemd is a
// runner. Otherwise it does not claim the stemd is the conductor (the header says
// "conductor: not checked (live pin)") and lets the client go on.
func Legacy7431Check(ctx context.Context, c *Client) (Health, error) {
	rt, ok := c.t.rt.(*legacy7431RT)
	if !ok || c.t.kind != kindLegacy7431 {
		return Health{}, errors.New("stemd: Legacy7431Check needs the preview transport")
	}
	var h Health
	if err := c.fetch(ctx, "health", "/api/health", nil, &h); err != nil {
		return Health{}, err
	}
	if rt.isRunner() {
		return h, ErrLegacy7431Runner
	}
	c.mu.Lock()
	c.checked, c.health = true, h
	c.mu.Unlock()
	return h, nil
}

// Legacy7431Notes is what the preview's header says about the data, in a fixed order. Empty for
// any other transport.
func Legacy7431Notes(t *Transport) []string {
	rt, ok := t.rt.(*legacy7431RT)
	if !ok {
		return nil
	}
	notes := []string{Legacy7431NoteContract, Legacy7431NoteConductor, Legacy7431NoteFleet, Legacy7431NoteScreens}
	if !rt.healthSeen() {
		notes[1] = "conductor: not read yet (live pin)"
	}
	return notes
}

type legacy7431RT struct {
	base *http.Transport

	mu     sync.Mutex
	seen   bool // a health was read
	runner bool // the last health carried federation.conductor
}

func (l *legacy7431RT) CloseIdleConnections() { l.base.CloseIdleConnections() }

func (l *legacy7431RT) isRunner() bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.runner
}

func (l *legacy7431RT) healthSeen() bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.seen
}

// legacy7431Route names the live pin's read route a path is, or "" for a route the preview
// answers itself without sending. A stream route, or any path under /api/screen/<x>/, is never a
// route.
func legacy7431Route(rawPath string) string {
	switch rawPath {
	case "/api/health":
		return "health"
	case "/api/fleet":
		return "fleet"
	case "/api/federation":
		return "federation"
	case "/api/asks":
		return "asks"
	case "/api/board":
		return "board"
	case "/events":
		return "events"
	}
	if x, ok := strings.CutPrefix(rawPath, "/api/screen/"); ok && x != "" && !strings.Contains(x, "/") {
		return "screen"
	}
	return ""
}

// legacy7431Stream reports a stream route: /api/screen/<x>/stream, or any other path ending
// /stream. The screen of a session that is itself named "stream" (/api/screen/stream) is not one.
func legacy7431Stream(path string) bool {
	if x, ok := strings.CutPrefix(path, "/api/screen/"); ok {
		path = x
	}
	return strings.HasSuffix(path, "/stream")
}

// RoundTrip refuses everything but a bodiless GET of a read route on 127.0.0.1:7431, before the
// dial. A route of the client's the pin does not serve is answered here, unsent.
func (l *legacy7431RT) RoundTrip(req *http.Request) (*http.Response, error) {
	if req.Method != http.MethodGet || (req.Body != nil && req.Body != http.NoBody) || req.ContentLength > 0 {
		if req.Body != nil {
			req.Body.Close()
		}
		return nil, ErrLegacy7431NotGET
	}
	u := req.URL
	if u.Scheme != "http" || u.Host != legacy7431Host || u.User != nil || u.Fragment != "" {
		return nil, ErrLegacy7431Route
	}
	raw := u.EscapedPath()
	if legacy7431Stream(raw) || legacy7431Stream(u.Path) {
		return nil, ErrLegacy7431Route
	}
	route := legacy7431Route(raw)
	if route == "" {
		if strings.HasPrefix(raw, "/api/screen/") {
			return nil, ErrLegacy7431Route
		}
		return notOnLivePin(req), nil
	}
	if q := u.Query(); len(q) > 0 {
		if route != "screen" || len(q) != 1 || len(q["lines"]) != 1 {
			return nil, ErrLegacy7431Route
		}
		if n, err := strconv.Atoi(q.Get("lines")); err != nil || n < 1 {
			return nil, ErrLegacy7431Route
		}
	}
	out := req.Clone(req.Context())
	out.Header.Del("Authorization")
	out.Header.Del("Cookie")
	resp, err := l.base.RoundTrip(out)
	if err != nil {
		return nil, err
	}
	return l.adapt(route, resp)
}

// notOnLivePin is the preview's own 404 for a route the live pin does not serve (or the preview
// does not read): /api/sessions-index, /api/focus, /api/requests, /api/decided, /api/queue,
// /api/bus, /api/dialog/<x>. Nothing is sent.
func notOnLivePin(req *http.Request) *http.Response {
	body := []byte(`{"error":"not read by the preview","code":"not-on-live-pin"}`)
	return &http.Response{
		Status: "404 Not Found", StatusCode: http.StatusNotFound,
		Proto: "HTTP/1.1", ProtoMajor: 1, ProtoMinor: 1,
		Header:        http.Header{"Content-Type": {"application/json"}},
		Body:          io.NopCloser(bytes.NewReader(body)),
		ContentLength: int64(len(body)),
		Request:       req,
	}
}

// adapt rewrites the few bodies whose shape differs from the client's types. Asks, board, events
// and a screen that answered 200 pass through byte for byte.
func (l *legacy7431RT) adapt(route string, resp *http.Response) (*http.Response, error) {
	var fix func(map[string]any) bool
	switch {
	case route == "health" && resp.StatusCode == http.StatusOK:
		fix = l.fixHealth
	case route == "fleet" && resp.StatusCode == http.StatusOK:
		fix = fixFleet
	case route == "federation" && resp.StatusCode == http.StatusOK:
		fix = fixFederation
	case route == "screen" && resp.StatusCode == http.StatusNotFound:
		fix = fixNoSession
	default:
		return resp, nil
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, maxBody+1))
	resp.Body.Close()
	if err != nil {
		return nil, err
	}
	if len(body) <= maxBody {
		var m map[string]any
		d := json.NewDecoder(bytes.NewReader(body))
		d.UseNumber()
		if d.Decode(&m) == nil && m != nil && fix(m) {
			if b, err := json.Marshal(m); err == nil {
				body = b
			}
		}
	}
	resp.Body = io.NopCloser(bytes.NewReader(body))
	resp.ContentLength = int64(len(body))
	resp.Header.Del("Content-Length")
	return resp, nil
}

// fixHealth records whether the pin is a runner (federation.conductor is served on a runner
// only) and removes eye_contract and features: the preview never chooses a stream, whatever a pin
// claims. Nothing is added: the pin's health has no conductor field, and none is invented.
func (l *legacy7431RT) fixHealth(m map[string]any) bool {
	runner := false
	if fed, ok := m["federation"].(map[string]any); ok {
		_, runner = fed["conductor"]
	}
	l.mu.Lock()
	l.seen, l.runner = true, runner
	l.mu.Unlock()
	_, a := m["eye_contract"]
	_, b := m["features"]
	delete(m, "eye_contract")
	delete(m, "features")
	return a || b
}

// numberFields makes each named key a JSON number: the pin serves some numbers as strings
// (fleet's created and pane_pid, measured on a scratch stemd). A string that is not a number is
// removed, so the field reads as absent, never as zero or a guess. It reports a change.
func numberFields(m map[string]any, keys ...string) bool {
	changed := false
	for _, k := range keys {
		s, ok := m[k].(string)
		if !ok {
			continue
		}
		changed = true
		if f, err := strconv.ParseFloat(strings.TrimSpace(s), 64); err == nil && !math.IsNaN(f) && !math.IsInf(f, 0) {
			m[k] = f
		} else {
			delete(m, k)
		}
	}
	return changed
}

var fleetNumbers = []string{"activity", "seen_at", "created", "quiet_for", "last_turn", "pane_pid"}

func fixFleet(m map[string]any) bool {
	changed := numberFields(m, "stale", "surveys")
	agents, _ := m["agents"].([]any)
	for _, a := range agents {
		if row, ok := a.(map[string]any); ok && numberFields(row, fleetNumbers...) {
			changed = true
		}
	}
	return changed
}

func fixFederation(m map[string]any) bool {
	changed := numberFields(m, "at")
	runners, _ := m["runners"].([]any)
	for _, r := range runners {
		run, ok := r.(map[string]any)
		if !ok {
			continue
		}
		sessions, _ := run["sessions"].([]any)
		for _, s := range sessions {
			if row, ok := s.(map[string]any); ok && numberFields(row, "created", "ts") {
				changed = true
			}
		}
	}
	return changed
}

// fixNoSession gives the pin's local "no such session" 404 the contract's code, so the mirror
// shows the session as gone. Any other 404 (a runner's, which carries its own code) is unchanged.
func fixNoSession(m map[string]any) bool {
	if _, has := m["code"]; has {
		return false
	}
	if e, _ := m["error"].(string); e != "no such session" {
		return false
	}
	m["code"] = "no-such-session"
	return true
}
