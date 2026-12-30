package stemd

import (
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
)

// doorHealth is the read-only door's health as brainstem serves it on 7441 (Bosun, 12-23): a
// door that names its kind, writes off, no conductor field. It also advertises the screen stream,
// to show the tunnel never asks for one whatever health says.
const doorHealth = `{"ok": true, "eye_contract": 1, "door": "eye-read-only", "writes": false, "features": ["screen-stream"]}`

// tunnelDoor is a loopback HTTP server that acts as the read-only door: its own health, 404 for
// every stream, the fake for every other GET. It records every request.
type tunnelDoor struct {
	srv  *httptest.Server
	port int
	mu   sync.Mutex
	seen []*http.Request
}

func newTunnelDoor(t *testing.T, health string) *tunnelDoor {
	t.Helper()
	f := fakestemd.New(fakestemd.Options{})
	d := &tunnelDoor{}
	d.srv = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		d.mu.Lock()
		d.seen = append(d.seen, r.Clone(context.Background()))
		d.mu.Unlock()
		switch {
		case r.URL.Path == "/api/health":
			w.Header().Set("Content-Type", "application/json")
			_, _ = io.WriteString(w, health)
		case r.URL.Path == "/events" || strings.HasSuffix(r.URL.Path, "/stream"):
			http.NotFound(w, r)
		default:
			f.ServeHTTP(w, r)
		}
	}))
	t.Cleanup(d.srv.Close)
	u, err := url.Parse(d.srv.URL)
	if err != nil {
		t.Fatal(err)
	}
	if d.port, err = strconv.Atoi(u.Port()); err != nil {
		t.Fatal(err)
	}
	return d
}

func (d *tunnelDoor) requests() []*http.Request {
	d.mu.Lock()
	defer d.mu.Unlock()
	return append([]*http.Request(nil), d.seen...)
}

func TestTunnelConfigCheck(t *testing.T) {
	other := "10.0.0.1"
	for name, c := range map[string]Config{
		"no block":   {Transport: "tunnel"},
		"port 0":     {Transport: "tunnel", Tunnel: &DoorConfig{Port: 0}},
		"port 7431":  {Transport: "tunnel", Tunnel: &DoorConfig{Port: 7431}},
		"other host": {Transport: "tunnel", Tunnel: &DoorConfig{Port: 17441, Host: &other}},
	} {
		if err := c.Check(); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	if err := (Config{Transport: "tunnel", Tunnel: &DoorConfig{Port: 17441}}).Check(); err != nil {
		t.Fatalf("a plain tunnel config refused: %v", err)
	}
	tr, err := FromConfig(Config{Transport: "tunnel", Tunnel: &DoorConfig{Port: 17441}}, nil)
	if err != nil || tr.Kind() != KindTunnel || tr.String() != "stemd.tunnel(127.0.0.1:17441)" {
		t.Fatalf("FromConfig: %v %v", tr, err)
	}
}

func TestTunnelReadsWithoutCredentialOrStreams(t *testing.T) {
	d := newTunnelDoor(t, doorHealth)
	tr, err := NewTunnel(d.port)
	if err != nil {
		t.Fatal(err)
	}
	c := New(tr, Options{})
	defer c.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()

	h, err := c.Health(ctx)
	if err != nil {
		t.Fatalf("health through the tunnel: %v (no conductor field must not refuse it)", err)
	}
	if h.Door != DoorOther {
		t.Fatalf("door kind %v", h.Door)
	}
	fl, err := c.Fleet(ctx)
	if err != nil || len(fl.Agents) == 0 {
		t.Fatalf("fleet: %v, %d agents", err, len(fl.Agents))
	}

	// A mirror polls even though health advertises the stream.
	frames := c.ScreenStream(ctx, Target{Session: fl.Agents[0].Session})
	select {
	case fr := <-frames:
		// A polled answer: the screen, or gone for a session the fake has no screen for. Never
		// reconnecting, which is what a refused stream would give.
		if fr.Kind != FrameScreen && fr.Kind != FrameGone {
			t.Fatalf("first frame %v (%v), want a polled screen or gone", fr.Kind, fr.Err)
		}
	case <-ctx.Done():
		t.Fatal("no screen frame")
	}

	// /events is never asked for: one closed event, then the channel ends.
	evs := c.Events(ctx, -1)
	ev, ok := <-evs
	if !ok || ev.Kind != EventClosed || !errors.Is(ev.Err, ErrNoEventStream) {
		t.Fatalf("first event %+v (ok %v), want closed with ErrNoEventStream", ev, ok)
	}
	if _, ok := <-evs; ok {
		t.Fatal("events channel stayed open")
	}
	cancel()

	reqs := d.requests()
	if len(reqs) == 0 {
		t.Fatal("no requests reached the door")
	}
	for _, r := range reqs {
		if r.Method != http.MethodGet {
			t.Errorf("%s %s: not a GET", r.Method, r.URL.Path)
		}
		if r.URL.Path == "/events" || strings.HasSuffix(r.URL.Path, "/stream") {
			t.Errorf("asked the door for a stream: %s", r.URL.Path)
		}
		if a := r.Header.Get("Authorization"); a != "" {
			t.Errorf("%s sent a credential", r.URL.Path)
		}
	}
}

func TestTunnelRefusesAStemdThatIsNoDoor(t *testing.T) {
	d := newTunnelDoor(t, `{"ok": true, "conductor": true}`)
	tr, err := NewTunnel(d.port)
	if err != nil {
		t.Fatal(err)
	}
	c := New(tr, Options{})
	defer c.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if _, err := c.Health(ctx); !errors.Is(err, ErrWrongDoor) {
		t.Fatalf("health of the full API through a tunnel: %v, want ErrWrongDoor", err)
	}
}
