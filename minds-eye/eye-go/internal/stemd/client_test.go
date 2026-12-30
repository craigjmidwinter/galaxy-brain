package stemd

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
)

const secret = "tok-SECRET-5150"

type clock struct {
	mu sync.Mutex
	t  time.Time
}

func newClock() *clock { return &clock{t: time.Unix(1798000000, 0)} }

func (c *clock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.t
}

func (c *clock) Add(d time.Duration) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.t = c.t.Add(d)
}

type tokSrc struct {
	mu    sync.Mutex
	tok   string
	err   error
	given [][]byte
}

func (s *tokSrc) Bearer() ([]byte, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.err != nil {
		return nil, s.err
	}
	b := []byte(s.tok)
	s.given = append(s.given, b)
	return b, nil
}

func fast() Options {
	return Options{
		Backoff:     []time.Duration{50 * time.Millisecond, 100 * time.Millisecond},
		PollLocal:   20 * time.Millisecond,
		PollRemote:  40 * time.Millisecond,
		ReadTimeout: 3 * time.Second,
		Watchdog:    3 * time.Second,
	}
}

// fakeClient is a client over the in-process transport. The returned context ends before the
// transport closes.
func fakeClient(t *testing.T, h http.Handler, opts Options) (*Client, context.Context) {
	t.Helper()
	c := New(NewFake(h), opts)
	t.Cleanup(c.Close)
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	return c, ctx
}

// doorClient is a client over the door transport to h on 127.0.0.1.
func doorClient(t *testing.T, h http.Handler, src BearerSource, opts Options) (*Client, context.Context) {
	t.Helper()
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	port := srv.Listener.Addr().(*net.TCPAddr).Port
	tr, err := NewDoor(port, src)
	if err != nil {
		t.Fatal(err)
	}
	c := New(tr, opts)
	t.Cleanup(c.Close)
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	return c, ctx
}

func paths(f *fakestemd.Fake) []string {
	var out []string
	for _, r := range f.Requests() {
		out = append(out, r.Path)
	}
	return out
}

func count(f *fakestemd.Fake, path string) int {
	n := 0
	for _, p := range paths(f) {
		if p == path {
			n++
		}
	}
	return n
}

func TestEveryMethodAgainstTheFake(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{})
	c, ctx := fakeClient(t, f, fast())

	h, err := c.Health(ctx)
	if err != nil || h.Door != DoorUnix || !h.Conductor || h.EyeContract != Some(1) {
		t.Fatalf("Health = %+v, %v", h, err)
	}
	fl, err := c.Fleet(ctx)
	if err != nil || len(fl.Agents) != 2 {
		t.Fatalf("Fleet = %+v, %v", fl, err)
	}
	a := fl.Agents[1]
	if a.Session != "demo-build" || a.Clients != Some(0) || a.WindowSz != Some(Name("latest")) ||
		a.Mux != Some(Mux{"tmux", "3.4"}) || a.CtxTokens.OK || a.QuietFor != 1.5 ||
		a.PanePID != Some(4000) || a.Created != 1797999999 {
		t.Errorf("fleet row = %+v", a)
	}
	fed, err := c.Federation(ctx)
	if err != nil || fed.Self != "fabric" || len(fed.Runners) != 1 || fed.Runners[0].Sessions[0].Session != "demo-installer" {
		t.Errorf("Federation = %+v, %v", fed, err)
	}
	si, err := c.SessionsIndex(ctx)
	if err != nil || si.Schema != "sessions-index/1" || si.Sessions[1].Project != "demo-shop" || si.Records[0].Shown != "working" {
		t.Errorf("SessionsIndex = %+v, %v", si, err)
	}
	fo, err := c.Focus(ctx)
	if err != nil || fo.Session != "demo-build" {
		t.Errorf("Focus = %+v, %v", fo, err)
	}
	as, err := c.Asks(ctx)
	if err != nil || !bool(as.Available) || as.Asks[0].Text != "Which rounding rule?" || as.Asks[0].State != "ask-opened" {
		t.Errorf("Asks = %+v, %v", as, err)
	}
	bo, err := c.Board(ctx)
	if err != nil || bo.Board[0].Kind != "decision" || bo.Board[1].Kind != "alert" || bo.Board[1].Owner != "demo-tests" ||
		!bool(bo.Board[1].Open) {
		t.Errorf("Board = %+v, %v", bo, err)
	}
	rq, err := c.Requests(ctx)
	if err != nil || len(rq.Requests[0].Options) != 2 || rq.Requests[0].Store != "board" || rq.Requests[1].By != "demo-build" {
		t.Errorf("Requests = %+v, %v", rq, err)
	}
	de, err := c.Decided(ctx, 0)
	if err != nil || de.Decided[0].Type != "ask-resolved" || de.Decided[0].Choice.OK {
		t.Errorf("Decided = %+v, %v", de, err)
	}
	qu, err := c.Queue(ctx)
	if err != nil || qu.Queue[0].Why != "a turn is running (working)" || qu.Refused == nil {
		t.Errorf("Queue = %+v, %v", qu, err)
	}
	bu, err := c.Bus(ctx)
	if err != nil || bu.Cursor != 0 || bu.Size == 0 || !bool(bu.Watching) {
		t.Errorf("Bus = %+v, %v", bu, err)
	}
	di, err := c.Dialog(ctx, Target{Session: "demo-review"})
	if err != nil || di.Ask != "Do you want to proceed?" || len(di.Keys) < 2 || di.Keys[0] != "1" ||
		len(di.Options) != 2 || di.Options[0] != (DialogOption{Key: "1", Label: "Yes", Selected: true}) {
		t.Errorf("Dialog = %+v, %v", di, err)
	}
	sc, err := c.Screen(ctx, Target{Session: "demo-build"}, 40)
	if err != nil || sc.Cols != 80 || sc.PaneRows() != 24 || sc.Cursor != Some(Cursor{0, 23, false}) || !strings.Contains(string(sc.Text), "demo") {
		t.Errorf("Screen = %+v, %v", sc, err)
	}
	// Federation taught the client that fabric is itself.
	sc, err = c.Screen(ctx, Target{Host: "fabric", Session: "demo-build"}, 0)
	if err != nil || bool(sc.Remote) {
		t.Errorf("Screen(fabric) = %+v, %v", sc, err)
	}
	rs, err := c.Screen(ctx, Target{Host: "greenhouse", Session: "demo-installer"}, 0)
	if err != nil || !bool(rs.Remote) || rs.Runner != "greenhouse" {
		t.Errorf("remote Screen = %+v, %v", rs, err)
	}
	_, err = c.Dialog(ctx, Target{Session: "nobody"})
	if !IsGone(err) {
		t.Errorf("Dialog(nobody) = %v, want no-such-session", err)
	}

	p := paths(f)
	if p[0] != "/api/health" {
		t.Errorf("first request %s, want /api/health", p[0])
	}
	if count(f, "/api/health") != 1 {
		t.Errorf("health read %d times", count(f, "/api/health"))
	}
	want := map[string]bool{"/api/screen/demo-installer@greenhouse": false, "/api/screen/demo-build": false, "lines": false}
	for _, r := range f.Requests() {
		if _, ok := want[r.Path]; ok {
			want[r.Path] = true
		}
		if r.Path == "/api/screen/demo-build" && r.Query == "lines=40" {
			want["lines"] = true
		}
		if r.Header.Get("Authorization") != "" {
			t.Errorf("the unix transport sent a credential to %s", r.Path)
		}
	}
	for k, ok := range want {
		if !ok {
			t.Errorf("no request for %s", k)
		}
	}
	f.AssertOnlyGET(t)

	d := fakestemd.Demo()
	c2, ctx2 := fakeClient(t, d, fast())
	de, err = c2.Decided(ctx2, 1)
	if err != nil || len(de.Decided) != 1 {
		t.Errorf("Decided(1) = %+v, %v", de, err)
	}
}

func TestOptionalValuesAreUnknownNotZero(t *testing.T) {
	f := fakestemd.Demo()
	f.SetFleet([]fakestemd.Row{
		{"session": "bare", "pinned": 1, "zzz-unknown": []any{1, "x"}, "clients": "garbage"},
		{"session": "full", "clients": 2, "window_size": "largest", "mux": fakestemd.Row{"name": "psmux"},
			"ctx_tokens": 5, "note": "stalled", "pinned": false},
	})
	c, ctx := fakeClient(t, f, fast())
	fl, err := c.Fleet(ctx)
	if err != nil {
		t.Fatal(err)
	}
	b, full := fl.Agents[0], fl.Agents[1]
	if b.Clients.OK || b.WindowSz.OK || b.Mux.OK || b.CtxTokens.OK || b.CtxLimit.OK || !bool(b.Pinned) {
		t.Errorf("bare row = %+v", b)
	}
	if full.Clients != Some(2) || full.Mux.V.Name != "psmux" || full.CtxTokens != Some(5) || full.CtxLimit.OK ||
		full.Note != "stalled" || bool(full.Pinned) {
		t.Errorf("full row = %+v", full)
	}
}

func TestRefusals(t *testing.T) {
	t.Run("wrong door", func(t *testing.T) {
		f := fakestemd.New(fakestemd.Options{}) // the socket's health, door "unix", on the port
		c, ctx := doorClient(t, f, &tokSrc{tok: secret}, fast())
		_, err := c.Fleet(ctx)
		if !errors.Is(err, ErrWrongDoor) || !IsRefusal(err) {
			t.Fatalf("Fleet = %v, want the wrong-door refusal", err)
		}
		if err.Error() != "this is not the eye door (is the tunnel pointed at 7431?)" {
			t.Errorf("message %q", err)
		}
		if p := paths(f); len(p) != 1 || p[0] != "/api/health" {
			t.Errorf("requests %v, want health only", p)
		}
	})
	t.Run("not the conductor", func(t *testing.T) {
		f := fakestemd.New(fakestemd.Options{})
		f.Set("/api/health", fakestemd.Row{"ok": true, "eye_contract": 1, "door": "unix", "conductor": false})
		c, ctx := fakeClient(t, f, fast())
		_, err := c.Asks(ctx)
		if !errors.Is(err, ErrNotConductor) || !IsRefusal(err) {
			t.Fatalf("Asks = %v, want the not-the-conductor refusal", err)
		}
		if err.Error() != "this stemd is a runner, not the conductor: it holds a partial fleet" {
			t.Errorf("message %q", err)
		}
		if p := paths(f); len(p) != 1 {
			t.Errorf("requests %v, want health only", p)
		}
		frame := <-c.ScreenStream(ctx, Target{Session: "demo-build"})
		if frame.Kind != FrameClosed || !errors.Is(frame.Err, ErrNotConductor) {
			t.Errorf("ScreenStream frame = %+v", frame)
		}
	})
	t.Run("door on the door", func(t *testing.T) {
		f := fakestemd.New(fakestemd.Options{})
		f.RequireBearer(secret, fakestemd.ScopeRead)
		src := &tokSrc{tok: secret}
		c, ctx := doorClient(t, f, src, fast())
		if _, err := c.Fleet(ctx); err != nil {
			t.Fatal(err)
		}
		for _, r := range f.Requests() {
			if r.Header.Get("Authorization") != "Bearer "+secret {
				t.Errorf("%s: Authorization %q", r.Path, r.Header.Get("Authorization"))
			}
		}
		src.mu.Lock()
		defer src.mu.Unlock()
		if len(src.given) != 2 {
			t.Errorf("Bearer called %d times, want 2", len(src.given))
		}
		for _, b := range src.given {
			for _, x := range b {
				if x != 0 {
					t.Fatalf("a bearer slice was not zeroed: %q", b)
				}
			}
		}
	})
}

func TestConfig(t *testing.T) {
	dir, err := os.MkdirTemp("", "eye")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(dir) })
	t.Setenv("CC_COCKPIT_STATE", dir)
	sock := filepath.Join(dir, "stemd-eye.sock")
	if p, _ := SocketPath(); p != sock {
		t.Fatalf("SocketPath = %s", p)
	}
	l, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	var conns atomic.Int32
	f := fakestemd.New(fakestemd.Options{})
	srv := &http.Server{Handler: f, ConnState: func(_ net.Conn, s http.ConnState) {
		if s == http.StateNew {
			conns.Add(1)
		}
	}}
	go srv.Serve(l)
	t.Cleanup(func() { srv.Close() })

	cfgPath := filepath.Join(dir, "config.json")
	_, err = Open(cfgPath, nil, fast())
	if !errors.Is(err, ErrNotConfigured) || !IsRefusal(err) || err.Error() != NoStemdMessage {
		t.Fatalf("Open with no config = %v", err)
	}
	time.Sleep(50 * time.Millisecond)
	if n := conns.Load(); n != 0 || len(f.Requests()) != 0 {
		t.Fatalf("with no config the socket was used: %d connections", n)
	}

	write := func(s string) {
		t.Helper()
		if err := os.WriteFile(cfgPath, []byte(s), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write(`{"transport": "unix"}`)
	c, err := Open(cfgPath, nil, fast())
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	h, err := c.Health(context.Background())
	if err != nil || h.Door != DoorUnix || conns.Load() == 0 {
		t.Fatalf("unix Health = %+v, %v (connections %d)", h, err, conns.Load())
	}

	for _, ok := range []string{
		`{"transport": "door", "door": {"port": 7433}}`,
		`{"transport": "door", "door": {"port": 7433, "host": "127.0.0.1"}, "device": "laptop"}`,
	} {
		write(ok)
		if _, err := LoadConfig(cfgPath); err != nil {
			t.Errorf("%s: %v", ok, err)
		}
	}
	for _, bad := range []string{
		`{"transport": "door", "door": {"port": 7433, "host": "localhost"}}`,
		`{"transport": "door", "door": {"port": 7433, "host": "::1"}}`,
		`{"transport": "door", "door": {"port": 7433}, "host": "fabric"}`,
		`{"transport": "door", "door": {"port": 7431}}`,
		`{"transport": "door", "door": {"port": 0}}`,
		`{"transport": "door"}`,
		`{"transport": "tcp"}`,
		`{}`,
		`not json`,
	} {
		write(bad)
		_, err := LoadConfig(cfgPath)
		var ce *ConfigError
		if !errors.As(err, &ce) || !IsRefusal(err) || strings.Contains(err.Error(), "\n") {
			t.Errorf("%s: %v, want a one-line ConfigError", bad, err)
		}
	}
	if _, err := NewDoor(7433, nil); err == nil {
		t.Error("NewDoor with no credential")
	}
}

func TestDoorDialsLiteral127(t *testing.T) {
	l, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	port := l.Addr().(*net.TCPAddr).Port
	conn, err := dialDoor(port)(context.Background(), "tcp", "evil.example:80")
	if err != nil {
		t.Fatal(err)
	}
	if got := conn.RemoteAddr().String(); got != fmt.Sprintf("127.0.0.1:%d", port) {
		t.Errorf("dialled %s", got)
	}
	conn.Close()

	src := &tokSrc{tok: secret}
	tr, err := NewDoor(port, src)
	if err != nil {
		t.Fatal(err)
	}
	if tr.base != fmt.Sprintf("http://127.0.0.1:%d", port) {
		t.Errorf("base %s", tr.base)
	}
	for _, u := range []string{fmt.Sprintf("http://localhost:%d/api/health", port), fmt.Sprintf("http://[::1]:%d/", port),
		"http://127.0.0.1:1/"} {
		req, _ := http.NewRequest(http.MethodGet, u, nil)
		if _, err := tr.rt.RoundTrip(req); !errors.Is(err, errBearerHost) {
			t.Errorf("%s: %v, want a refusal", u, err)
		}
	}
	if len(src.given) != 0 {
		t.Errorf("the credential was read for a refused host")
	}
}

func Test401BacksOffAndSaysSoOnce(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{})
	f.RequireBearer("another-device-token", fakestemd.ScopeRead)
	clk := newClock()
	var told []string
	opts := fast()
	opts.Now, opts.Backoff = clk.Now, DefaultBackoff
	opts.Notify = func(m string) { told = append(told, m) }
	c, ctx := doorClient(t, f, &tokSrc{tok: secret}, opts)

	_, err := c.Fleet(ctx)
	var ae *AuthError
	if !errors.As(err, &ae) || ae.Cause != "" {
		t.Fatalf("Fleet = %v, want a 401", err)
	}
	if err.Error() != "stemd: refused by the door (expired, revoked or unknown device): run eye-go pair --rotate" {
		t.Errorf("message %q", err)
	}
	sent := func() int { return len(f.Unauthorized()) }
	for i, step := range []time.Duration{time.Second, 2 * time.Second, 4 * time.Second, 8 * time.Second,
		15 * time.Second, 15 * time.Second, 15 * time.Second} {
		n := sent()
		for range 5 {
			if _, err := c.Fleet(ctx); !errors.As(err, &ae) {
				t.Fatalf("inside the window: %v", err)
			}
		}
		clk.Add(step - time.Millisecond)
		c.Fleet(ctx)
		if sent() != n {
			t.Fatalf("step %d: a request went out %v before the backoff ended", i, step-time.Millisecond)
		}
		clk.Add(time.Millisecond)
		c.Fleet(ctx)
		if sent() != n+1 {
			t.Fatalf("step %d: no request after %v (sent %d)", i, step, sent())
		}
	}
	if len(told) != 1 || told[0] != ae.Error() {
		t.Errorf("notified %q, want the 401 once", told)
	}

	t.Run("cause", func(t *testing.T) {
		h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusUnauthorized)
			io.WriteString(w, `{"error": "unauthorized", "cause": "revoked"}`)
		})
		c, ctx := fakeClient(t, h, fast())
		_, err := c.Health(ctx)
		if !errors.As(err, &ae) || ae.Cause != "revoked" ||
			err.Error() != "stemd: refused by the door (revoked): run eye-go pair --rotate" {
			t.Errorf("Health = %v", err)
		}
		h2 := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.WriteHeader(http.StatusUnauthorized)
			io.WriteString(w, `{"cause": "\u001b[31mpwned"}`)
		})
		c2, ctx2 := fakeClient(t, h2, fast())
		if _, err := c2.Health(ctx2); !errors.As(err, &ae) || ae.Cause != "" {
			t.Errorf("an unknown cause was carried: %v", err)
		}
	})
}

func Test429HonoursRetryAfter(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{})
	clk := newClock()
	opts := fast()
	opts.Now = clk.Now
	c, ctx := fakeClient(t, f, opts)
	f.Fail("/api/fleet", http.StatusTooManyRequests, "rate-limited")
	_, err := c.Fleet(ctx)
	var re *RateLimitError
	if !errors.As(err, &re) || re.After != time.Second {
		t.Fatalf("Fleet = %v, want 429 with 1 s", err)
	}
	c.Fleet(ctx)
	c.Queue(ctx)
	clk.Add(999 * time.Millisecond)
	c.Fleet(ctx)
	if n := count(f, "/api/fleet"); n != 1 || count(f, "/api/queue") != 0 {
		t.Fatalf("%d fleet requests inside Retry-After", n)
	}
	f.Fail("/api/fleet", 0, "")
	clk.Add(time.Millisecond)
	if _, err := c.Fleet(ctx); err != nil {
		t.Fatalf("after Retry-After: %v", err)
	}
	if got := c.limited("", []byte(`{"retry_after": 3}`)).(*RateLimitError).After; got != 3*time.Second {
		t.Errorf("body retry_after: %v", got)
	}
	if got := c.limited("86400", nil).(*RateLimitError).After; got != 5*time.Minute {
		t.Errorf("clamp: %v", got)
	}
}

func TestTokenNeverPrinted(t *testing.T) {
	var errs []any
	add := func(err error) {
		if err == nil {
			t.Helper()
			t.Error("an error path returned nil")
			return
		}
		errs = append(errs, err)
	}

	// 401, through every method and both streams.
	f := fakestemd.New(fakestemd.Options{})
	f.RequireBearer("another-device-token", fakestemd.ScopeRead)
	c, ctx := doorClient(t, f, &tokSrc{tok: secret}, fast())
	errs = append(errs, c, c.Transport())
	_, err := c.Health(ctx)
	add(err)
	_, err = c.Fleet(ctx)
	add(err)
	ev := <-c.Events(ctx, -1)
	add(ev.Err)
	fr := <-c.ScreenStream(ctx, Target{Session: "demo-build"})
	add(fr.Err)

	// The wrong door, a 429, a 500, a malformed body, with a valid credential.
	f2 := fakestemd.New(fakestemd.Options{})
	c2, ctx2 := doorClient(t, f2, &tokSrc{tok: secret}, fast())
	_, err = c2.Fleet(ctx2)
	add(err)
	f3 := fakestemd.New(fakestemd.Options{})
	f3.RequireBearer(secret, fakestemd.ScopeRead)
	f3.Fail("/api/queue", 500, "internal")
	f3.Set("/api/bus", "not an object")
	c3, ctx3 := doorClient(t, f3, &tokSrc{tok: secret}, fast())
	_, err = c3.Queue(ctx3)
	add(err)
	_, err = c3.Bus(ctx3)
	add(err)
	f3.Fail("/api/fleet", 429, "rate-limited")
	_, err = c3.Fleet(ctx3)
	add(err)

	// The store failing, and nobody listening on the port.
	c4, ctx4 := doorClient(t, f3, &tokSrc{err: errors.New("keychain says " + secret)}, fast())
	_, err = c4.Fleet(ctx4)
	add(err)
	l, _ := net.Listen("tcp4", "127.0.0.1:0")
	port := l.Addr().(*net.TCPAddr).Port
	l.Close()
	tr, _ := NewDoor(port, &tokSrc{tok: secret})
	c5 := New(tr, fast())
	_, err = c5.Fleet(context.Background())
	add(err)
	errs = append(errs, tr, c5)

	for _, e := range errs {
		for _, verb := range []string{"%v", "%+v", "%#v", "%s", "%q"} {
			if s := fmt.Sprintf(verb, e); strings.Contains(s, secret) || strings.Contains(s, "keychain says") {
				t.Errorf("%s of %T prints the credential: %s", verb, e, s)
			}
		}
		if err, ok := e.(error); ok {
			for u := errors.Unwrap(err); u != nil; u = errors.Unwrap(u) {
				if strings.Contains(u.Error(), "keychain says") {
					continue // the store's own error is reachable by Unwrap only, and is the store's
				}
				if strings.Contains(fmt.Sprintf("%+v", u), secret) {
					t.Errorf("a wrapped error prints the credential: %T", u)
				}
			}
		}
	}
}

func TestBadTargetsSendNothing(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{})
	c, ctx := fakeClient(t, f, fast())
	for _, tg := range []Target{{Session: ""}, {Session: "a/b"}, {Session: "x/stream"}, {Session: ".."},
		{Session: "a@b"}, {Session: "a\x1bb"}, {Host: "h/x", Session: "ok"}} {
		if _, err := c.Screen(ctx, tg, 0); !errors.Is(err, ErrBadTarget) {
			t.Errorf("%+v: %v", tg, err)
		}
	}
	if len(f.Requests()) != 0 {
		t.Errorf("requests for bad targets: %v", paths(f))
	}
	if _, err := c.Screen(ctx, Target{Session: "a b%"}, 0); !IsGone(err) {
		t.Errorf("escaped name: %v", err)
	}
	if p := paths(f); p[len(p)-1] != "/api/screen/a b%" {
		t.Errorf("path %q", p[len(p)-1])
	}
}

func TestStreamAvailable(t *testing.T) {
	for _, tc := range []struct {
		h    Health
		want bool
	}{
		{Health{}, false},
		{Health{Features: []Name{"screen-stream"}}, false},
		{Health{EyeContract: Some(1)}, false},
		{Health{EyeContract: Some(1), Features: []Name{"screen-stream"}}, true},
		{Health{EyeContract: Some(StreamContract)}, true},
	} {
		if got := StreamAvailable(tc.h); got != tc.want {
			t.Errorf("%+v: %v", tc.h, got)
		}
	}
}

func TestPollIntervals(t *testing.T) {
	c, ctx := fakeClient(t, fakestemd.New(fakestemd.Options{}), Options{})
	local, remote := Target{Session: "demo-build"}, Target{Host: "greenhouse", Session: "demo-installer"}
	if c.pollEvery(local) != 500*time.Millisecond || c.pollEvery(remote) != time.Second {
		t.Errorf("defaults %v %v", c.pollEvery(local), c.pollEvery(remote))
	}
	if c.pollEvery(Target{Host: "fabric", Session: "x"}) != time.Second {
		t.Error("fabric is remote until the client learns it is itself")
	}
	if _, err := c.Federation(ctx); err != nil {
		t.Fatal(err)
	}
	if c.pollEvery(Target{Host: "fabric", Session: "x"}) != 500*time.Millisecond {
		t.Error("fabric is local once Federation says so")
	}
}
