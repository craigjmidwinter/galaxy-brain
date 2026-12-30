package stemd

import (
	"bytes"
	"errors"
	"io"
	"net/http"
	"strings"
	"sync"
)

// The tunnel's route table (EC-04g). A refusal at the read-only door is logged on the conductor's
// host and wakes someone, so the tunnel never sends a path outside this table, and a route the
// door has refused once is not sent again: both are answered here, unsent, with codeNotServed,
// and the views say "not served by this door".

// codeNotServed is the tunnel's own code for a route it does not send.
const codeNotServed = "not-served-by-this-door"

// doorFixed are the routes with no argument. /api/bus is in it by Bosun's ruling of 2026-12-24 (keep
// the read, at most every 15 s: the tunnel's bus source paces it). /events is not: the door serves no
// streams.
var doorFixed = map[string]bool{
	"/api/health": true, "/api/fleet": true, "/api/federation": true, "/api/sessions-index": true,
	"/api/focus": true, "/api/asks": true, "/api/board": true, "/api/requests": true,
	"/api/decided": true, "/api/queue": true, "/api/bus": true,
}

// NotServed reports a route this transport did not send, or a stream the door does not have. The
// preview's own refusal (not-on-live-pin) is not one.
func NotServed(err error) bool {
	var se *StatusError
	return errors.Is(err, ErrNoEventStream) || (errors.As(err, &se) && se.Code == codeNotServed)
}

// doorRoute reports whether the escaped path is in the table, and whether it is a fixed route.
func doorRoute(path string) (ok, fixed bool) {
	if doorFixed[path] {
		return true, true
	}
	for _, pre := range []string{"/api/screen/", "/api/dialog/"} {
		if x, is := strings.CutPrefix(path, pre); is {
			return x != "" && !strings.Contains(x, "/"), false
		}
	}
	return false, false
}

type tunnelRT struct {
	base    *http.Transport
	mu      sync.Mutex
	refused map[string]bool // fixed routes the door answered 403, 404 or 405
}

func (t *tunnelRT) CloseIdleConnections() { t.base.CloseIdleConnections() }

func (t *tunnelRT) RoundTrip(req *http.Request) (*http.Response, error) {
	path := req.URL.EscapedPath()
	ok, fixed := doorRoute(path)
	t.mu.Lock()
	skip := t.refused[path]
	t.mu.Unlock()
	if !ok || skip {
		return notServedHere(req), nil
	}
	resp, err := t.base.RoundTrip(req)
	if err != nil {
		// The door went away: the next one may be a newer stemd that serves more.
		if req.Context().Err() == nil {
			t.mu.Lock()
			t.refused = nil
			t.mu.Unlock()
		}
		return nil, err
	}
	// A screen or dialog 404 is about one session, so only fixed routes are remembered. Health is
	// always asked: its answer decides whether this is a door at all.
	switch resp.StatusCode {
	case http.StatusForbidden, http.StatusNotFound, http.StatusMethodNotAllowed:
		if fixed && path != "/api/health" {
			_ = readSmall(resp)
			t.mu.Lock()
			if t.refused == nil {
				t.refused = map[string]bool{}
			}
			t.refused[path] = true
			t.mu.Unlock()
			return notServedHere(req), nil
		}
	}
	return resp, nil
}

func notServedHere(req *http.Request) *http.Response {
	body := []byte(`{"error":"not served by this door","code":"` + codeNotServed + `"}`)
	return &http.Response{
		Status: "404 Not Found", StatusCode: http.StatusNotFound,
		Proto: "HTTP/1.1", ProtoMajor: 1, ProtoMinor: 1,
		Header:        http.Header{"Content-Type": {"application/json"}},
		Body:          io.NopCloser(bytes.NewReader(body)),
		ContentLength: int64(len(body)),
		Request:       req,
	}
}
