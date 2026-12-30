package stemd

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"sync"
)

// NoStemdMessage is decision 4's line, word for word.
const NoStemdMessage = "no stemd configured: run eye-go config --unix on the conductor host, or eye-go pair on a device"

// ErrNotConfigured is the absence of config.json. The client never guesses a transport: a socket
// that exists is not a reason to use it (decision 4, review M9).
var ErrNotConfigured = errors.New(NoStemdMessage)

// doorHost is the only address a bearer is ever sent to (C11): never localhost, never ::1.
const doorHost = "127.0.0.1"

// legacyPort is stemd's full API. The eye never dials it.
const legacyPort = 7431

// BearerSource yields the device credential. cred.Store (EC-10..EC-12) implements it. The slice
// is the caller's: the transport zeroes it once the request is written.
type BearerSource interface {
	Bearer() ([]byte, error)
}

// Config is config.json: {"transport": "unix"} or {"transport": "door", "door": {"port": 7433}}.
// Written by `eye-go config --unix` or `eye-go pair` (EC-13); read here and nowhere else.
type Config struct {
	Transport string      `json:"transport"`
	Door      *DoorConfig `json:"door,omitempty"`
	// Tunnel is the near end of a tunnel to a read-only door that its own key restricts (EC-04f):
	// no bearer is sent, and the client never opens a stream on it.
	Tunnel *DoorConfig `json:"tunnel,omitempty"`
	// Host is not a setting: a config naming any host but 127.0.0.1 is refused.
	Host *string `json:"host,omitempty"`
}

// DoorConfig is the door's local port: the near end of the device's ssh tunnel.
type DoorConfig struct {
	Port int     `json:"port"`
	Host *string `json:"host,omitempty"`
}

// ConfigError is a config the eye refuses. Its message is one line; the caller exits 3.
type ConfigError struct {
	Path string
	Msg  string
}

func (e *ConfigError) Error() string {
	if e.Path == "" {
		return "eye config: " + e.Msg
	}
	return "eye config " + e.Path + ": " + e.Msg
}

// ConfigPath is where config.json lives: ~/.config/eye/config.json, or %APPDATA%\eye\config.json
// on Windows. (cmd/eye-go's configPath is the same rule; EC-13 should call this one.)
func ConfigPath() (string, error) {
	if runtime.GOOS == "windows" {
		dir := os.Getenv("APPDATA")
		if dir == "" {
			return "", errors.New("APPDATA is not set")
		}
		return filepath.Join(dir, "eye", "config.json"), nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".config", "eye", "config.json"), nil
}

// LoadConfig reads and checks config.json. A missing file is ErrNotConfigured; anything it
// refuses is a *ConfigError.
func LoadConfig(path string) (Config, error) {
	raw, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return Config{}, ErrNotConfigured
	}
	if err != nil {
		return Config{}, &ConfigError{path, "unreadable: " + err.Error()}
	}
	var cfg Config
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return Config{}, &ConfigError{path, "not valid JSON"}
	}
	if err := cfg.Check(); err != nil {
		var ce *ConfigError
		if errors.As(err, &ce) {
			ce.Path = path
		}
		return Config{}, err
	}
	return cfg, nil
}

// Check refuses a config the eye will not act on.
func (c Config) Check() error {
	host := func(h *string) error {
		if h != nil && *h != doorHost {
			return &ConfigError{Msg: "the door is always " + doorHost + "; a config naming another host is refused"}
		}
		return nil
	}
	if err := host(c.Host); err != nil {
		return err
	}
	switch c.Transport {
	case "unix":
		return nil
	case "door", "tunnel":
		d, name := c.Door, "door"
		if c.Transport == "tunnel" {
			d, name = c.Tunnel, "tunnel"
		}
		if d == nil {
			return &ConfigError{Msg: `transport "` + name + `" needs "` + name + `": {"port": N}`}
		}
		if err := host(d.Host); err != nil {
			return err
		}
		if d.Port < 1 || d.Port > 65535 {
			return &ConfigError{Msg: name + " port " + strconv.Itoa(d.Port) + " is not a port"}
		}
		if d.Port == legacyPort {
			return &ConfigError{Msg: name + " port 7431 is stemd's full API, not the eye door"}
		}
		return nil
	case "":
		return &ConfigError{Msg: `no "transport"`}
	default:
		return &ConfigError{Msg: "unknown transport (want unix, door or tunnel)"}
	}
}

// SocketPath is the one rule the eye knows about another tree (decision 5):
// $CC_COCKPIT_STATE/stemd-eye.sock, else ~/.cockpit/stemd-eye.sock.
func SocketPath() (string, error) {
	if dir := os.Getenv("CC_COCKPIT_STATE"); dir != "" {
		return filepath.Join(dir, "stemd-eye.sock"), nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".cockpit", "stemd-eye.sock"), nil
}

// Kind is a transport (decision 4).
type Kind string

const (
	KindUnix Kind = "unix" // HTTP over the stemd-eye socket; no credential
	KindDoor Kind = "door" // http://127.0.0.1:<port> with the device bearer
	KindFake Kind = "fake" // in-process, for --demo and tests
	// KindTunnel is http://127.0.0.1:<port> with no credential: the near end of a tunnel to a
	// read-only door whose own key allows that one port (EC-04f). The client never opens a
	// stream on it: screens are polled and /events is not asked for.
	KindTunnel Kind = "tunnel"
)

// Transport carries the client's requests. It never formats the credential.
type Transport struct {
	kind   Kind
	base   string // scheme and host of every request URL
	where  string // for String
	rt     http.RoundTripper
	closer func()
}

// Kind is the transport's kind.
func (t *Transport) Kind() Kind { return t.kind }

func (t *Transport) String() string   { return "stemd." + string(t.kind) + "(" + t.where + ")" }
func (t *Transport) GoString() string { return t.String() }

// Close releases the transport's connections (and stops a fake's server).
func (t *Transport) Close() {
	if ht, ok := t.rt.(interface{ CloseIdleConnections() }); ok {
		ht.CloseIdleConnections()
	}
	if t.closer != nil {
		t.closer()
	}
}

func httpTransport(dial func(ctx context.Context, network, addr string) (net.Conn, error)) *http.Transport {
	return &http.Transport{
		Proxy:               nil, // never a proxy: the bearer goes to 127.0.0.1 and nowhere else
		DialContext:         dial,
		MaxIdleConnsPerHost: 4,
		DisableCompression:  true,
	}
}

// NewUnix is the unix transport over socket. It sends no credential.
func NewUnix(socket string) *Transport {
	var d net.Dialer
	dial := func(ctx context.Context, _, _ string) (net.Conn, error) {
		return d.DialContext(ctx, "unix", socket)
	}
	return &Transport{kind: KindUnix, base: "http://stemd", where: socket, rt: httpTransport(dial)}
}

// dialDoor dials the literal 127.0.0.1:<port>, whatever address it is asked for.
func dialDoor(port int) func(ctx context.Context, network, addr string) (net.Conn, error) {
	var d net.Dialer
	to := net.JoinHostPort(doorHost, strconv.Itoa(port))
	return func(ctx context.Context, _, _ string) (net.Conn, error) {
		return d.DialContext(ctx, "tcp4", to)
	}
}

// NewDoor is the door transport: http://127.0.0.1:<port>, with bearer's credential on every
// request.
func NewDoor(port int, bearer BearerSource) (*Transport, error) {
	if err := (Config{Transport: "door", Door: &DoorConfig{Port: port}}).Check(); err != nil {
		return nil, err
	}
	if bearer == nil {
		return nil, &ConfigError{Msg: "the door needs a device credential: run eye-go pair"}
	}
	host := net.JoinHostPort(doorHost, strconv.Itoa(port))
	rt := &bearerRT{base: httpTransport(dialDoor(port)), src: bearer, host: host}
	return &Transport{kind: KindDoor, base: "http://" + host, where: host, rt: rt}, nil
}

// NewTunnel is the tunnel transport: http://127.0.0.1:<port>, with no credential, and only the
// routes of doortable.go.
func NewTunnel(port int) (*Transport, error) {
	if err := (Config{Transport: "tunnel", Tunnel: &DoorConfig{Port: port}}).Check(); err != nil {
		return nil, err
	}
	host := net.JoinHostPort(doorHost, strconv.Itoa(port))
	return &Transport{kind: KindTunnel, base: "http://" + host, where: host, rt: &tunnelRT{base: httpTransport(dialDoor(port))}}, nil
}

// errBearerHost is a request for another host on the door transport. It cannot happen through
// the client; the check is there so it stays impossible.
var errBearerHost = errors.New("stemd: refusing to send the device credential to a host other than " + doorHost)

// errNoCredential wraps a BearerSource failure without its text, which is the store's.
type credentialError struct{ err error }

func (e *credentialError) Error() string { return "stemd: no device credential (run eye-go doctor)" }
func (e *credentialError) Unwrap() error { return e.err }

type bearerRT struct {
	base *http.Transport
	src  BearerSource
	host string
}

func (b *bearerRT) CloseIdleConnections() { b.base.CloseIdleConnections() }

// RoundTrip attaches the bearer and zeroes every byte slice that held it once the request is
// written. (The header value is a Go string and cannot be zeroed; it lives in this request only.)
func (b *bearerRT) RoundTrip(req *http.Request) (*http.Response, error) {
	if req.URL.Scheme != "http" || req.URL.Host != b.host {
		return nil, errBearerHost
	}
	tok, err := b.src.Bearer()
	if err != nil {
		return nil, &credentialError{err}
	}
	hdr := make([]byte, 0, len("Bearer ")+len(tok))
	hdr = append(hdr, "Bearer "...)
	hdr = append(hdr, tok...)
	clear(tok)
	out := req.Clone(req.Context())
	out.Header.Set("Authorization", string(hdr))
	clear(hdr)
	return b.base.RoundTrip(out)
}

// NewFake serves h in-process over an in-memory connection: no socket, no port. For --demo and
// tests.
func NewFake(h http.Handler) *Transport {
	l := &pipeListener{conns: make(chan net.Conn), done: make(chan struct{})}
	srv := &http.Server{Handler: h}
	go func() { _ = srv.Serve(l) }()
	rt := httpTransport(l.dial)
	return &Transport{kind: KindFake, base: "http://stemd", where: "in-process", rt: rt, closer: func() {
		_ = srv.Close()
		_ = l.Close()
	}}
}

type pipeListener struct {
	conns chan net.Conn
	done  chan struct{}
	once  sync.Once
}

type pipeAddr struct{}

func (pipeAddr) Network() string { return "pipe" }
func (pipeAddr) String() string  { return "fake" }

func (l *pipeListener) Accept() (net.Conn, error) {
	select {
	case c := <-l.conns:
		return c, nil
	case <-l.done:
		return nil, net.ErrClosed
	}
}

func (l *pipeListener) Close() error {
	l.once.Do(func() { close(l.done) })
	return nil
}

func (l *pipeListener) Addr() net.Addr { return pipeAddr{} }

func (l *pipeListener) dial(ctx context.Context, _, _ string) (net.Conn, error) {
	near, far := net.Pipe()
	select {
	case l.conns <- far:
		return near, nil
	case <-l.done:
	case <-ctx.Done():
	}
	_ = near.Close()
	_ = far.Close()
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	return nil, net.ErrClosed
}

// FromConfig builds the transport cfg names. bearer is used by the door only, and may be nil on
// the unix transport.
func FromConfig(cfg Config, bearer BearerSource) (*Transport, error) {
	if err := cfg.Check(); err != nil {
		return nil, err
	}
	switch cfg.Transport {
	case "unix":
		sock, err := SocketPath()
		if err != nil {
			return nil, &ConfigError{Msg: "no socket path: " + err.Error()}
		}
		return NewUnix(sock), nil
	case "door":
		return NewDoor(cfg.Door.Port, bearer)
	case "tunnel":
		return NewTunnel(cfg.Tunnel.Port)
	}
	return nil, &ConfigError{Msg: fmt.Sprintf("unknown transport %q", cfg.Transport)}
}
