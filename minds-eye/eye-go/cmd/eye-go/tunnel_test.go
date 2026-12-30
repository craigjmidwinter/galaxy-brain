package main

import (
	"bytes"
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
)

// TestFleetThroughTunnel: a config naming the tunnel reads the fleet from a read-only door on a
// loopback port, GETs only, no credential, no stream.
func TestFleetThroughTunnel(t *testing.T) {
	if startPreview != nil {
		t.Skip("the preview build reads the live pin only")
	}
	isolate(t)
	f := fakestemd.New(fakestemd.Options{})
	var seen []string
	var bad []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seen = append(seen, r.URL.Path)
		if r.Method != http.MethodGet || r.Header.Get("Authorization") != "" ||
			r.URL.Path == "/events" || strings.HasSuffix(r.URL.Path, "/stream") {
			bad = append(bad, r.Method+" "+r.URL.Path)
		}
		if r.URL.Path == "/api/health" {
			w.Header().Set("Content-Type", "application/json")
			_, _ = io.WriteString(w, `{"ok": true, "eye_contract": 1, "door": "eye-read-only", "writes": false}`)
			return
		}
		f.ServeHTTP(w, r)
	}))
	defer srv.Close()
	u, _ := url.Parse(srv.URL)
	path, err := configPath()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	cfg := `{"transport": "tunnel", "tunnel": {"port": ` + u.Port() + `}}`
	if err := os.WriteFile(path, []byte(cfg), 0o600); err != nil {
		t.Fatal(err)
	}
	var out, errb bytes.Buffer
	if code := run([]string{"fleet", "--json"}, &out, &errb); code != exitOK {
		t.Fatalf("exit %d: %s", code, errb.String())
	}
	if !strings.Contains(out.String(), "\"rows\"") && out.Len() < 20 {
		t.Fatalf("fleet output %q", out.String())
	}
	if len(seen) == 0 || len(bad) > 0 {
		t.Fatalf("requests %v; bad %v", seen, bad)
	}
}

// The door is not asked for /api/bus twice within 15 s, whether the first read failed or not.
func TestTunnelBusIsPaced(t *testing.T) {
	b := &tunnelBus{}
	if d := b.RetryAfter(); d < 15*time.Second {
		t.Errorf("asked again after %v", d)
	}
	t0 := time.Unix(1_800_000_000, 0)
	for _, c := range []struct{ at, wait time.Duration }{
		{0, 0}, {time.Second, 14 * time.Second}, {2 * time.Second, 28 * time.Second}, {60 * time.Second, 0},
	} {
		if d := b.turn(t0.Add(c.at)); d != c.wait {
			t.Errorf("a read asked for at %v waits %v, want %v", c.at, d, c.wait)
		}
	}
	// The read itself waits for its turn: with the next one booked and ctx over, no request is made.
	b = &tunnelBus{next: time.Now().Add(time.Hour)}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := b.Bus(ctx); !errors.Is(err, context.Canceled) {
		t.Errorf("%v", err)
	}
}
