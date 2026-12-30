package main

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/events"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// `?` opens by itself once per machine, also over a state file an older build wrote.
func TestFirstHelpOpensOnce(t *testing.T) {
	isolate(t)
	f := fakestemd.New(fakestemd.Options{})
	c := stemd.New(stemd.NewFake(f), stemd.Options{})
	defer c.Close()
	store := state.Open(filepath.Join(t.TempDir(), "eye", "state.json"))
	if err := store.Update(func(s *state.State) { s.AddHistory("fleet") }); err != nil {
		t.Fatal(err)
	}
	for i, want := range []string{"keys", "home"} {
		m, err := newUI(context.Background(), c, uiOptions{context: shell.ContextMsg{Healthy: true}, store: store}, func(any) {})
		if err != nil {
			t.Fatal(err)
		}
		firstHelp(m.s, store)
		if got := m.s.Top().Title(); got != want {
			t.Fatalf("start %d: %q on top, want %q", i+1, got, want)
		}
		m.close()
	}
	if s, problems := store.Load(); !s.HelpSeen || len(s.History) != 1 || len(problems) > 0 {
		t.Fatalf("state %+v, %v", s, problems)
	}
}

// The whole UI's reads against a door that refuses three routes: one refusal each, one
// read of the bus, and the header stays healthy.
func TestUIRoundsSendNoRepeatedRefusals(t *testing.T) {
	isolate(t)
	f := fakestemd.New(fakestemd.Options{})
	refuse := map[string]bool{"/api/requests": true, "/api/queue": true, "/api/sessions-index": true}
	var mu sync.Mutex
	seen := map[string]int{}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		seen[r.URL.Path]++
		mu.Unlock()
		switch {
		case r.URL.Path == "/api/health":
			_, _ = io.WriteString(w, `{"ok": true, "eye_contract": 1, "door": "eye-read-only", "writes": false}`)
		case refuse[r.URL.Path]:
			http.NotFound(w, r)
		default:
			f.ServeHTTP(w, r)
		}
	}))
	defer srv.Close()
	u, _ := url.Parse(srv.URL)
	port, _ := strconv.Atoi(u.Port())
	tr, err := stemd.NewTunnel(port)
	if err != nil {
		t.Fatal(err)
	}
	c := stemd.New(tr, stemd.Options{})
	defer c.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	var last loaded
	for range 4 {
		last = read(ctx, c)
	}
	if bad := problems(last); len(bad) > 0 {
		t.Errorf("problems %v, want none: those views say it themselves", bad)
	}
	var closed int
	events.Follow(ctx, c, func(d events.Data) {
		for _, e := range d.Events {
			if e.Kind == stemd.EventClosed {
				closed++
			}
		}
	})
	if closed != 1 || ctx.Err() != nil {
		t.Errorf("events: %d closed events (%v), want one at once", closed, ctx.Err())
	}
	mu.Lock()
	defer mu.Unlock()
	for path, n := range seen {
		if refuse[path] && n != 1 {
			t.Errorf("%s: refused %d times, want once", path, n)
		}
		if path == "/api/bus" && n != 1 {
			t.Errorf("the bus was read %d times, want once", n)
		}
		if path == "/events" || strings.HasSuffix(path, "/stream") {
			t.Errorf("sent %s", path)
		}
	}
	if len(seen) < 8 {
		t.Errorf("only %v was read", seen)
	}
}
