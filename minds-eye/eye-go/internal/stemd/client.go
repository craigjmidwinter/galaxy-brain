// Package stemd is the eye's client for stemd's eye-contract/1 read routes (EPIC-eye-core EC-04,
// decisions 4 to 6, with LEAD-AMENDMENTS-r2.3).
//
// One client, three transports chosen by config.json and by nothing else (transport.go). Before
// its first request the client reads /api/health and refuses a stemd that is not the eye door or
// not the conductor. Every string the server sends is a Text or a Name, so the sanitiser's lint
// can follow it into the views. Nothing here knows about Bubble Tea.
package stemd

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Refusals of decision 4. Each is one line; the caller exits 3.
var (
	ErrWrongDoor    = errors.New("this is not the eye door (is the tunnel pointed at 7431?)")
	ErrNotConductor = errors.New("this stemd is a runner, not the conductor: it holds a partial fleet")
	// ErrNoEventStream is /events on the tunnel transport, which never asks for a stream: the
	// read-only door serves none, and there is no route to poll for bus lines.
	ErrNoEventStream = errors.New("live events are not served by this door (it serves no streams)")
)

// IsRefusal reports an error after which the eye must not go on with this stemd (exit 3): no
// config, a refused config, the wrong door, not the conductor.
func IsRefusal(err error) bool {
	var ce *ConfigError
	return errors.Is(err, ErrNotConfigured) || errors.Is(err, ErrWrongDoor) ||
		errors.Is(err, ErrNotConductor) || errors.As(err, &ce)
}

// DefaultBackoff is decision 6's schedule: 1, 2, 4, 8, then 15 s, then every 15 s.
var DefaultBackoff = []time.Duration{time.Second, 2 * time.Second, 4 * time.Second, 8 * time.Second, 15 * time.Second}

// Options tunes a Client. The zero value is the production setting.
type Options struct {
	// Notify receives status-line messages: a 401 (once per refusal spell) and the fallback from a
	// stream to polling (once per process). They are the client's own words; server text never
	// reaches them.
	Notify func(msg string)
	// Now is the clock for the 401 and 429 windows (default time.Now).
	Now func() time.Time
	// Backoff is the reconnect and 401 schedule; its last entry repeats (default DefaultBackoff).
	Backoff []time.Duration
	// PollLocal and PollRemote are the polling intervals of a mirror without a stream
	// (default 500 ms and 1000 ms).
	PollLocal, PollRemote time.Duration
	// ReadTimeout bounds every request but a stream (default 5 s).
	ReadTimeout time.Duration
	// Watchdog is the silence after which a stream is presumed dead (default 45 s).
	Watchdog time.Duration
}

func (o *Options) fill() {
	if o.Now == nil {
		o.Now = time.Now
	}
	if len(o.Backoff) == 0 {
		o.Backoff = DefaultBackoff
	}
	if o.PollLocal <= 0 {
		o.PollLocal = 500 * time.Millisecond
	}
	if o.PollRemote <= 0 {
		o.PollRemote = time.Second
	}
	if o.ReadTimeout <= 0 {
		o.ReadTimeout = 5 * time.Second
	}
	if o.Watchdog <= 0 {
		o.Watchdog = 45 * time.Second
	}
}

func (o *Options) backoff(n int) time.Duration {
	return o.Backoff[min(max(n, 0), len(o.Backoff)-1)]
}

// Client talks to one stemd. It is safe for concurrent use.
type Client struct {
	t    *Transport
	hc   *http.Client
	opts Options

	mu         sync.Mutex
	checked    bool
	health     Health
	self       Name
	pollOnly   bool // a chosen stream answered something else: poll for the process
	authFails  int
	authUntil  time.Time
	authCause  Name
	authTold   bool
	retryUntil time.Time
}

// New is a client over t.
func New(t *Transport, opts Options) *Client {
	opts.fill()
	return &Client{t: t, opts: opts, pollOnly: t.kind == KindTunnel, hc: &http.Client{
		Transport: t.rt,
		// A redirect is never followed: the bearer goes to one address only.
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}
}

// Open reads config.json at path, builds the transport it names and returns a client. No config
// is ErrNotConfigured, and the eye does not look for a socket instead.
func Open(path string, bearer BearerSource, opts Options) (*Client, error) {
	cfg, err := LoadConfig(path)
	if err != nil {
		return nil, err
	}
	t, err := FromConfig(cfg, bearer)
	if err != nil {
		return nil, err
	}
	return New(t, opts), nil
}

func (c *Client) String() string   { return "stemd.Client(" + c.t.String() + ")" }
func (c *Client) GoString() string { return c.String() }

// Transport is the client's transport.
func (c *Client) Transport() *Transport { return c.t }

// Close releases the transport.
func (c *Client) Close() { c.t.Close() }

func (c *Client) notify(msg string) {
	if c.opts.Notify != nil {
		c.opts.Notify(msg)
	}
}

// AuthError is a 401 from the door. Cause is "expired", "revoked" or "unknown", or "" when the
// door gives none (SC decision 3: one fixed body).
type AuthError struct {
	Cause Name
	Until time.Time // no request is sent before then
}

func (e *AuthError) Error() string {
	cause := "expired, revoked or unknown device"
	if e.Cause != "" {
		cause = string(e.Cause)
	}
	return "stemd: refused by the door (" + cause + "): run eye-go pair --rotate"
}

// RateLimitError is a 429. No request is sent before After has passed.
type RateLimitError struct {
	After time.Duration
}

func (e *RateLimitError) Error() string {
	return "stemd: too many requests, retrying in " + e.After.Round(time.Second).String()
}

// StatusError is any other answer that is not 200.
type StatusError struct {
	Route  string // the route's shape, never a session name
	Status int
	Code   Name // the contract's closed code, if any
	// Kind is a 503's `kind`, the store that could not be read ("asks"); "" if the body has none
	// or it is not a plain code.
	Kind Name
}

var plainCode = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,39}$`)

func (e *StatusError) Error() string {
	if e.Code == codeNotServed {
		return e.Route + ": not served by this door"
	}
	s := "stemd: " + e.Route + ": " + strconv.Itoa(e.Status)
	// Only a code that looks like one of the contract's is repeated: it is server text.
	if plainCode.MatchString(string(e.Code)) {
		s += " " + string(e.Code)
	}
	return s
}

// IsGone reports the contract's no-such-session.
func IsGone(err error) bool {
	var se *StatusError
	return errors.As(err, &se) && se.Status == http.StatusNotFound && se.Code == "no-such-session"
}

// DecodeError is a 200 whose body does not have the route's shape.
type DecodeError struct {
	Route string
	Err   error
}

func (e *DecodeError) Error() string { return "stemd: " + e.Route + ": malformed answer" }
func (e *DecodeError) Unwrap() error { return e.Err }

// gate returns the error of an open 401 or 429 window, without sending anything.
func (c *Client) gate() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	now := c.opts.Now()
	if now.Before(c.authUntil) {
		return &AuthError{Cause: c.authCause, Until: c.authUntil}
	}
	if now.Before(c.retryUntil) {
		return &RateLimitError{After: c.retryUntil.Sub(now)}
	}
	return nil
}

const maxBody = 16 << 20

// do sends one GET and returns the 200 response; every other status becomes an error here.
// The caller closes the body.
func (c *Client) do(ctx context.Context, route, path string, query url.Values, hdr http.Header) (*http.Response, error) {
	if err := c.gate(); err != nil {
		return nil, err
	}
	u := c.t.base + path
	if len(query) > 0 {
		u += "?" + query.Encode()
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return nil, err
	}
	for k, v := range hdr {
		req.Header[k] = v
	}
	resp, err := c.hc.Do(req)
	if err != nil {
		return nil, err
	}
	switch resp.StatusCode {
	case http.StatusOK:
		c.mu.Lock()
		c.authFails, c.authTold, c.authCause = 0, false, ""
		c.mu.Unlock()
		return resp, nil
	case http.StatusUnauthorized:
		body := readSmall(resp)
		return nil, c.refused(body)
	case http.StatusTooManyRequests:
		body := readSmall(resp)
		return nil, c.limited(resp.Header.Get("Retry-After"), body)
	}
	body := readSmall(resp)
	var e struct {
		Code Name      `json:"code"`
		Kind Opt[Name] `json:"kind"`
	}
	_ = json.Unmarshal(body, &e)
	se := &StatusError{Route: route, Status: resp.StatusCode, Code: e.Code}
	if resp.StatusCode == http.StatusServiceUnavailable && plainCode.MatchString(string(e.Kind.V)) {
		se.Kind = e.Kind.V
	}
	return nil, se
}

func readSmall(resp *http.Response) []byte {
	defer resp.Body.Close()
	b, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	return b
}

// refused records a 401: no request for the next step of the backoff (C10), and one message.
func (c *Client) refused(body []byte) error {
	var e struct {
		Cause Name `json:"cause"`
	}
	_ = json.Unmarshal(body, &e)
	switch e.Cause {
	case "expired", "revoked", "unknown":
	default:
		e.Cause = ""
	}
	c.mu.Lock()
	until := c.opts.Now().Add(c.opts.backoff(c.authFails))
	c.authFails++
	c.authUntil, c.authCause = until, e.Cause
	tell := !c.authTold
	c.authTold = true
	c.mu.Unlock()
	err := &AuthError{Cause: e.Cause, Until: until}
	if tell {
		c.notify(err.Error())
	}
	return err
}

// limited records a 429: no request until Retry-After (seconds or an HTTP date; default 1 s,
// at most 5 min).
func (c *Client) limited(header string, body []byte) error {
	now := c.opts.Now()
	after := time.Second
	if s, err := strconv.Atoi(strings.TrimSpace(header)); err == nil {
		after = time.Duration(s) * time.Second
	} else if t, err := http.ParseTime(header); err == nil {
		after = t.Sub(now)
	} else {
		var e struct {
			RetryAfter float64 `json:"retry_after"`
		}
		if json.Unmarshal(body, &e) == nil && e.RetryAfter > 0 {
			after = time.Duration(e.RetryAfter * float64(time.Second))
		}
	}
	after = min(max(after, 0), 5*time.Minute)
	c.mu.Lock()
	c.retryUntil = now.Add(after)
	c.mu.Unlock()
	return &RateLimitError{After: after}
}

// getJSON is a checked GET decoded into out.
func (c *Client) getJSON(ctx context.Context, route, path string, query url.Values, out any) error {
	if err := c.ensure(ctx); err != nil {
		return err
	}
	return c.fetch(ctx, route, path, query, out)
}

func (c *Client) fetch(ctx context.Context, route, path string, query url.Values, out any) error {
	ctx, cancel := context.WithTimeout(ctx, c.opts.ReadTimeout)
	defer cancel()
	resp, err := c.do(ctx, route, path, query, nil)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if err := json.NewDecoder(io.LimitReader(resp.Body, maxBody)).Decode(out); err != nil {
		return &DecodeError{route, err}
	}
	return nil
}

// ensure runs the health checks once, before any other request.
func (c *Client) ensure(ctx context.Context) error {
	c.mu.Lock()
	ok := c.checked
	c.mu.Unlock()
	if ok {
		return nil
	}
	_, err := c.Health(ctx)
	return err
}

// Health reads /api/health and applies decision 4's checks: on the door, door must be true; on
// any transport, conductor must be true. A refusal is ErrWrongDoor or ErrNotConductor.
func (c *Client) Health(ctx context.Context) (Health, error) {
	var h Health
	if err := c.fetch(ctx, "health", "/api/health", nil, &h); err != nil {
		return Health{}, err
	}
	if c.t.kind == KindDoor && h.Door != DoorPort {
		return h, ErrWrongDoor
	}
	// The tunnel reaches a door, whatever its kind (`true`, "eye-read-only"): a stemd that says it
	// is no door at all is the full API, and is refused. The conductor check is the door's own
	// (it runs on the conductor's host), as on the live pin.
	if c.t.kind == KindTunnel && h.Door == DoorAbsent {
		return h, ErrWrongDoor
	}
	if c.t.kind != KindTunnel && !h.Conductor {
		return h, ErrNotConductor
	}
	c.mu.Lock()
	c.checked, c.health = true, h
	c.mu.Unlock()
	return h, nil
}

// Contract constants for StreamAvailable.
const (
	// StreamContract is the first eye_contract version that promises SC-04's stream route. Until
	// SC-01 numbers it, it is above every version served, so only the feature flag selects a
	// stream.
	StreamContract = 2
	// FeatureScreenStream is the health feature that names SC-04's route.
	FeatureScreenStream Name = "screen-stream"
)

// StreamAvailable is the one rule that chooses /api/screen/<x>/stream (S7): health carries an
// eye_contract, and either lists the "screen-stream" feature or is at least StreamContract.
// Anything else, a stemd from before eye-contract/1 included, polls. Never a 404 probe: on such
// a stemd the stream path is read as a session name. Change this function when SC-01 fixes the
// rule.
func StreamAvailable(h Health) bool {
	v, ok := h.EyeContract.Get()
	if !ok {
		return false
	}
	return v >= StreamContract || slices.Contains(h.Features, FeatureScreenStream)
}

func (c *Client) streamChosen() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return !c.pollOnly && StreamAvailable(c.health)
}

// remote reports a target on a runner. Host "" or the stemd's own host is local.
func (c *Client) remote(t Target) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return t.Host != "" && t.Host != c.self
}

func (c *Client) learnSelf(self Name) {
	if self == "" {
		return
	}
	c.mu.Lock()
	c.self = self
	c.mu.Unlock()
}

// ErrBadTarget is a target the client will not put in a URL.
var ErrBadTarget = errors.New("stemd: not a session name")

func checkName(n Name) error {
	if n == "" || n == "." || n == ".." || len(n) > 256 || strings.ContainsAny(string(n), "/@?#\\") {
		return ErrBadTarget
	}
	for _, r := range n {
		if r < 0x20 || r == 0x7f {
			return ErrBadTarget
		}
	}
	return nil
}

// targetPath is the escaped "name" or "name@runner" of t.
func (c *Client) targetPath(t Target) (string, error) {
	if err := checkName(t.Session); err != nil {
		return "", err
	}
	s := url.PathEscape(string(t.Session))
	if c.remote(t) {
		if err := checkName(t.Host); err != nil {
			return "", err
		}
		s += "@" + url.PathEscape(string(t.Host))
	}
	return s, nil
}

// Fleet is /api/fleet.
func (c *Client) Fleet(ctx context.Context) (Fleet, error) {
	var v Fleet
	err := c.getJSON(ctx, "fleet", "/api/fleet", nil, &v)
	return v, err
}

// Federation is /api/federation. It teaches the client its own host.
func (c *Client) Federation(ctx context.Context) (Federation, error) {
	var v Federation
	err := c.getJSON(ctx, "federation", "/api/federation", nil, &v)
	if err == nil {
		c.learnSelf(v.Self)
	}
	return v, err
}

// SessionsIndex is /api/sessions-index. It teaches the client its own host.
func (c *Client) SessionsIndex(ctx context.Context) (SessionsIndex, error) {
	var v SessionsIndex
	err := c.getJSON(ctx, "sessions-index", "/api/sessions-index", nil, &v)
	if err == nil {
		c.learnSelf(v.Self)
	}
	return v, err
}

// Focus is /api/focus.
func (c *Client) Focus(ctx context.Context) (Focus, error) {
	var v Focus
	err := c.getJSON(ctx, "focus", "/api/focus", nil, &v)
	return v, err
}

// Asks is /api/asks.
func (c *Client) Asks(ctx context.Context) (Asks, error) {
	var v Asks
	err := c.getJSON(ctx, "asks", "/api/asks", nil, &v)
	return v, err
}

// Board is /api/board.
func (c *Client) Board(ctx context.Context) (Board, error) {
	var v Board
	err := c.getJSON(ctx, "board", "/api/board", nil, &v)
	return v, err
}

// Requests is /api/requests.
func (c *Client) Requests(ctx context.Context) (Requests, error) {
	var v Requests
	err := c.getJSON(ctx, "requests", "/api/requests", nil, &v)
	return v, err
}

// Decided is /api/decided. limit 0 is stemd's default.
func (c *Client) Decided(ctx context.Context, limit int) (Decided, error) {
	var q url.Values
	if limit > 0 {
		q = url.Values{"limit": {strconv.Itoa(limit)}}
	}
	var v Decided
	err := c.getJSON(ctx, "decided", "/api/decided", q, &v)
	return v, err
}

// Queue is /api/queue.
func (c *Client) Queue(ctx context.Context) (Queue, error) {
	var v Queue
	err := c.getJSON(ctx, "queue", "/api/queue", nil, &v)
	return v, err
}

// Bus is /api/bus.
func (c *Client) Bus(ctx context.Context) (Bus, error) {
	var v Bus
	err := c.getJSON(ctx, "bus", "/api/bus", nil, &v)
	return v, err
}

// Dialog is /api/dialog/<session>.
func (c *Client) Dialog(ctx context.Context, t Target) (Dialog, error) {
	p, err := c.targetPath(t)
	if err != nil {
		return Dialog{}, err
	}
	var v Dialog
	err = c.getJSON(ctx, "dialog", "/api/dialog/"+p, nil, &v)
	return v, err
}

// Screen is /api/screen/<x>. lines 0 is stemd's default.
func (c *Client) Screen(ctx context.Context, t Target, lines int) (Screen, error) {
	p, err := c.targetPath(t)
	if err != nil {
		return Screen{}, err
	}
	var q url.Values
	if lines > 0 {
		q = url.Values{"lines": {strconv.Itoa(lines)}}
	}
	var v Screen
	err = c.getJSON(ctx, "screen", "/api/screen/"+p, q, &v)
	return v, err
}
