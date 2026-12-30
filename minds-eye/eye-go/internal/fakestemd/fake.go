// Package fakestemd is a fake stemd for tests and --demo: an http.Handler that
// serves the eye-contract/1 read routes from fixtures or from scripted state.
// It has no write routes: a non-GET is recorded and answered 404.
package fakestemd

import (
	"encoding/json"
	"io/fs"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Row is one JSON object, in the shape the route serves it.
type Row = map[string]any

// Scopes a device credential can carry (SC decision 4).
const (
	ScopeRead = "eye-read"
	ScopeAct  = "eye-act"
)

// Options configures a Fake. The zero value serves the embedded fixtures
// with stemd's limits.
type Options struct {
	// Fixtures holds the *.json fixtures, each {request, status, body}, at
	// its root. Nil means the sets embedded in this package (embed.go).
	Fixtures fs.FS
	// ReplayMax is how far behind the end of the bus a resume may be before
	// /events answers with a resync (default 1 MiB).
	ReplayMax int64
	// MaxBehind is how far an /events subscriber may fall behind before it is
	// disconnected (default 4 MiB).
	MaxBehind int64
	// Keepalive is the silence after which a stream sends a comment (default 15 s).
	Keepalive time.Duration
}

// Request is one request the fake received.
type Request struct {
	Method string
	Path   string // decoded
	Query  string
	Header http.Header
	At     time.Time
	// Unauthorized says the door refused it with 401.
	Unauthorized bool
}

type failure struct {
	status int
	code   string
}

// Fake is the handler. All methods are safe for concurrent use.
type Fake struct {
	opts Options

	mu      sync.Mutex
	changed chan struct{} // closed and replaced on every change streams watch
	bodies  map[string]any
	screens map[string]*screen
	dropped map[string]bool
	seq     int64
	cut     int // bumped by CutStreams

	bus     []busLine
	busEnd  int64
	busSubs map[*busSub]struct{}
	scrSubs map[string]int

	requests []Request
	fails    map[string]failure
	latency  time.Duration
	door     bool
	token    string // "" behind the door: no valid device record
	scopes   []string
	legacy   bool
}

var _ http.Handler = (*Fake)(nil)

// New returns a fake serving the fixtures. It panics on an unreadable or
// malformed fixture: that is a broken checkout, not a runtime condition.
func New(opts Options) *Fake {
	f := empty(opts)
	sets := []fs.FS{opts.Fixtures}
	if opts.Fixtures == nil {
		sets = defaultFixtures()
	}
	for _, set := range sets {
		if err := f.load(set); err != nil {
			panic("fakestemd: fixtures: " + err.Error())
		}
	}
	return f
}

func empty(opts Options) *Fake {
	if opts.ReplayMax <= 0 {
		opts.ReplayMax = 1 << 20
	}
	if opts.MaxBehind <= 0 {
		opts.MaxBehind = 4 << 20
	}
	if opts.Keepalive <= 0 {
		opts.Keepalive = 15 * time.Second
	}
	return &Fake{
		opts:    opts,
		changed: make(chan struct{}),
		bodies:  map[string]any{},
		screens: map[string]*screen{},
		dropped: map[string]bool{},
		busSubs: map[*busSub]struct{}{},
		scrSubs: map[string]int{},
		fails:   map[string]failure{},
	}
}

// wake tells every open stream to look again. Call with f.mu held.
func (f *Fake) wake() {
	close(f.changed)
	f.changed = make(chan struct{})
}

// encode freezes v at the time it is set, so a caller may reuse its maps.
func encode(v any) json.RawMessage {
	b, err := json.Marshal(v)
	if err != nil {
		panic("fakestemd: " + err.Error())
	}
	return b
}

// Set replaces the 200 body of one GET path, for example "/api/bus".
func (f *Fake) Set(path string, body any) {
	b := encode(body)
	f.mu.Lock()
	defer f.mu.Unlock()
	f.bodies[path] = b
}

// SetFleet replaces the agents of /api/fleet.
func (f *Fake) SetFleet(rows []Row) {
	if rows == nil {
		rows = []Row{}
	}
	f.Set("/api/fleet", Row{"agents": rows, "stale": 0.4, "surveys": 1})
}

// SetDialog sets /api/dialog/<session>.
func (f *Fake) SetDialog(session string, body Row) { f.Set("/api/dialog/"+session, body) }

// Fail makes a route answer status with the closed code. route is a path, or a
// prefix ending in "/" ("/api/screen/"). Status 0 removes the failure.
func (f *Fake) Fail(route string, status int, code string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if status == 0 {
		delete(f.fails, route)
		return
	}
	f.fails[route] = failure{status, code}
}

// Latency delays every answer, and the start of every stream, by d.
func (f *Fake) Latency(d time.Duration) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.latency = d
}

// RequireBearer makes the fake act as the eye door for one device holding
// scopes: any request without that bearer is 401. An empty token is a door
// with no valid device record, where every request is 401. Until it is called
// the fake is the unix door.
func (f *Fake) RequireBearer(token string, scopes ...string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.door, f.token, f.scopes = true, token, append([]string(nil), scopes...)
}

// Legacy makes the fake behave as a stemd from before eye-contract/1: health
// carries no eye_contract, and there is no stream route, so
// /api/screen/<x>/stream is the screen of a session named "<x>/stream".
func (f *Fake) Legacy() {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.legacy = true
}

// Requests returns every request received, oldest first.
func (f *Fake) Requests() []Request {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]Request(nil), f.requests...)
}

// Unauthorized returns the recorded requests that were answered 401.
func (f *Fake) Unauthorized() []Request {
	var out []Request
	for _, r := range f.Requests() {
		if r.Unauthorized {
			out = append(out, r)
		}
	}
	return out
}

// NonGET returns the recorded requests whose method is not GET.
func (f *Fake) NonGET() []Request {
	var out []Request
	for _, r := range f.Requests() {
		if r.Method != http.MethodGet {
			out = append(out, r)
		}
	}
	return out
}

// TB is the part of testing.TB the assertion needs; it keeps "testing" out of
// a --demo build.
type TB interface {
	Helper()
	Errorf(format string, args ...any)
}

// AssertOnlyGET fails t for each request that was not a GET.
func (f *Fake) AssertOnlyGET(t TB) {
	t.Helper()
	for _, r := range f.NonGET() {
		t.Errorf("fakestemd: received %s %s; a read-only eye sends only GET", r.Method, r.Path)
	}
}

// ServeHTTP records the request and answers it.
func (f *Fake) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	path := r.URL.Path
	f.mu.Lock()
	door, token, scopes, legacy := f.door, f.token, f.scopes, f.legacy
	refused := door && (token == "" || r.Header.Get("Authorization") != "Bearer "+token)
	f.requests = append(f.requests, Request{r.Method, path, r.URL.RawQuery, r.Header.Clone(), time.Now(), refused})
	delay := f.latency
	fail, failed := f.failureFor(path)
	f.mu.Unlock()

	if delay > 0 {
		select {
		case <-time.After(delay):
		case <-r.Context().Done():
			return
		}
	}
	if refused {
		// One fixed body for every refused credential (SC decision 3).
		reply(w, http.StatusUnauthorized, Row{"error": "unauthorized"})
		return
	}
	if r.Method != http.MethodGet || (door && !has(scopes, ScopeRead) && !has(scopes, ScopeAct)) {
		notFound(w, path, door)
		return
	}
	if failed {
		body := Row{"error": "scripted failure", "code": fail.code}
		switch fail.status {
		case http.StatusTooManyRequests:
			body["retry_after"] = 1
			w.Header().Set("Retry-After", "1")
		case http.StatusServiceUnavailable:
			body["available"] = false
		}
		reply(w, fail.status, body)
		return
	}
	switch {
	case path == "/events":
		f.serveEvents(w, r)
	case strings.HasPrefix(path, "/api/screen/"):
		x := strings.TrimPrefix(path, "/api/screen/")
		if s, ok := strings.CutSuffix(x, "/stream"); ok && !legacy {
			f.serveStream(w, r, s)
		} else {
			f.serveScreen(w, r, x, legacy)
		}
	case path == "/api/health":
		f.serveHealth(w, door, legacy, scopes, token)
	default:
		f.mu.Lock()
		body, ok := f.bodies[path]
		f.mu.Unlock()
		switch {
		case ok:
			if path == "/api/decided" {
				body = limitDecided(body, r.URL.Query().Get("limit"))
			}
			reply(w, http.StatusOK, body)
		case strings.HasPrefix(path, "/api/dialog/"):
			noSession(w, strings.TrimPrefix(path, "/api/dialog/"))
		default:
			notFound(w, path, door)
		}
	}
}

// failureFor is called with f.mu held. An exact route wins, then the longest prefix.
func (f *Fake) failureFor(path string) (failure, bool) {
	if v, ok := f.fails[path]; ok {
		return v, true
	}
	var keys []string
	for k := range f.fails {
		if strings.HasSuffix(k, "/") && strings.HasPrefix(path, k) {
			keys = append(keys, k)
		}
	}
	if len(keys) == 0 {
		return failure{}, false
	}
	sort.Slice(keys, func(i, j int) bool { return len(keys[i]) > len(keys[j]) })
	return f.fails[keys[0]], true
}

// serveHealth answers with the door's short body (SC-02) or the unix socket's
// (SC-08). A body given to Set("/api/health", ...) is served as it is.
func (f *Fake) serveHealth(w http.ResponseWriter, door, legacy bool, scopes []string, token string) {
	f.mu.Lock()
	body, ok := f.bodies["/api/health"]
	f.mu.Unlock()
	if ok {
		reply(w, http.StatusOK, body)
		return
	}
	if legacy {
		reply(w, http.StatusOK, Row{"ok": true, "pid": 1, "uptime": 60.0, "surveys": 1, "agents": 0,
			"streams": 0, "writes": true, "phase": 2, "serves": "fleet", "watching": true})
		return
	}
	now := float64(time.Now().UnixMilli()) / 1000
	out := Row{"ok": true, "eye_contract": 1, "now": now, "conductor": true}
	if door {
		device := "demo-device"
		if p := strings.Split(token, "."); len(p) == 3 {
			device = p[1]
		}
		out["door"], out["device"], out["scopes"] = true, device, scopes
		out["expires_at"] = int64(now) + 30*24*3600
	} else {
		out["door"], out["writes"] = "unix", false
	}
	reply(w, http.StatusOK, out)
}

func limitDecided(body any, q string) any {
	limit, err := strconv.Atoi(q)
	if err != nil {
		limit = 200
	}
	limit = max(1, min(1000, limit))
	var doc map[string]any
	raw, ok := body.(json.RawMessage)
	if !ok || json.Unmarshal(raw, &doc) != nil {
		return body
	}
	items, ok := doc["decided"].([]any)
	if !ok || len(items) <= limit {
		return body
	}
	doc["decided"], doc["count"] = items[:limit], limit
	return doc
}

func has(list []string, s string) bool {
	for _, v := range list {
		if v == s {
			return true
		}
	}
	return false
}

func reply(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body)
}

// The door says nothing about a route outside the device's scope (SC-02).
func notFound(w http.ResponseWriter, path string, door bool) {
	body := Row{"error": "not found"}
	if !door {
		body["path"] = path
	}
	reply(w, http.StatusNotFound, body)
}

func noSessionBody(session string) Row {
	return Row{"error": "no such session", "session": session, "code": "no-such-session"}
}

func noSession(w http.ResponseWriter, session string) {
	reply(w, http.StatusNotFound, noSessionBody(session))
}
