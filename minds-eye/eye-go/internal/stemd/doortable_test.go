package stemd

import (
	"context"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"sync"
	"testing"
	"time"
)

// countingDoor serves health and /api/fleet, and refuses every other path with an unknown body.
func countingDoor(t *testing.T) (*Client, func() map[string]int) {
	t.Helper()
	var mu sync.Mutex
	n := map[string]int{}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		n[r.URL.EscapedPath()]++
		mu.Unlock()
		switch r.URL.Path {
		case "/api/health":
			_, _ = w.Write([]byte(doorHealth))
		case "/api/fleet":
			_, _ = w.Write([]byte(`{"agents":[]}`))
		default:
			http.Error(w, "refused", http.StatusNotFound)
		}
	}))
	t.Cleanup(srv.Close)
	u, _ := url.Parse(srv.URL)
	port, _ := strconv.Atoi(u.Port())
	tr, err := NewTunnel(port)
	if err != nil {
		t.Fatal(err)
	}
	c := New(tr, Options{})
	t.Cleanup(c.Close)
	return c, func() map[string]int {
		mu.Lock()
		defer mu.Unlock()
		out := map[string]int{}
		for k, v := range n {
			out[k] = v
		}
		return out
	}
}

// A route the door refuses is asked for once, however often the loop reads it; a route outside the
// table is never sent; a screen's 404 is about its session and is asked for again.
func TestTunnelNeverRepeatsARefusal(t *testing.T) {
	c, seen := countingDoor(t)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	for range 5 {
		if _, err := c.Fleet(ctx); err != nil {
			t.Fatal(err)
		}
		if _, err := c.Requests(ctx); !NotServed(err) || err.Error() != "requests: not served by this door" {
			t.Fatalf("requests: %v", err)
		}
		if _, err := c.Decided(ctx, 5); !NotServed(err) {
			t.Fatalf("decided: %v", err)
		}
		if _, err := c.Bus(ctx); !NotServed(err) {
			t.Fatalf("bus: %v", err)
		}
		if _, err := c.Screen(ctx, Target{Session: "a b", Host: "owl"}, 0); err == nil || NotServed(err) {
			t.Fatalf("screen: %v, want the door's own 404", err)
		}
	}
	got := seen()
	for path, want := range map[string]int{"/api/fleet": 5, "/api/requests": 1, "/api/decided": 1, "/api/bus": 1,
		"/api/screen/a%20b@owl": 5} {
		if got[path] != want {
			t.Errorf("%s: sent %d times, want %d (all: %v)", path, got[path], want, got)
		}
	}
}

func TestDoorRoute(t *testing.T) {
	for path, want := range map[string]bool{
		"/api/health": true, "/api/queue": true, "/api/bus": true, "/api/screen/a@b": true, "/api/dialog/a": true,
		"/events": false, "/api/screen/": false, "/api/screen/a/stream": false,
		"/api/transcript/a": false, "/api/pane/a": false, "/api/requests/1": false, "/": false,
	} {
		if ok, _ := doorRoute(path); ok != want {
			t.Errorf("%s: %v, want %v", path, ok, want)
		}
	}
}
