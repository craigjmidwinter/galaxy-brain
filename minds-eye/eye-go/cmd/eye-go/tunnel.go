package main

// The configured stemd over the tunnel transport (EC-04f): the read-only eye on a device whose
// only way to the conductor is a tunnel to brainstem's read-only door (127.0.0.1:7441 on the
// conductor's host). config.json names the tunnel's near end:
//
//	{"transport": "tunnel", "tunnel": {"port": 17441}}
//
// Only this transport is wired here; a config naming the unix socket or the bearer door still
// gets the "no stemd client yet" refusal until EC-13 wires those.

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"sync"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/events"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/twoup"
)

// errNoClientYet is a config this build has no client for.
var errNoClientYet = errors.New("names a stemd, but this build has no stemd client yet")

// openTimeoutTunnel bounds the first read of /api/health through the tunnel.
const openTimeoutTunnel = 5 * time.Second

// tunnelStemd is the header's name for the stemd. The status line starts with it too, so that is
// where the line says read-only; shortBanner says it while a message or an error shows.
const tunnelStemd = "door (read-only)"

// tunnelNotes is the banner after the counts: what a user would try and not get. `watch` shows it too.
const tunnelNotes = ":events does not work here"

// openConfigured opens config.json's stemd if it names the tunnel; any other transport is
// errNoClientYet, with the client closed. Tests replace it.
var openConfigured = func(path string) (*stemd.Client, error) {
	c, err := stemd.Open(path, nil, stemd.Options{})
	if err != nil {
		return nil, err
	}
	if c.Transport().Kind() != stemd.KindTunnel {
		c.Close()
		return nil, errNoClientYet
	}
	return c, nil
}

// openTunnel opens and checks the configured tunnel: health first, so a wrong port or a door
// that is not one is refused before the UI starts.
func openTunnel(stderr io.Writer) (*stemd.Client, stemd.Health, bool) {
	path, err := configPath()
	if err != nil {
		fmt.Fprintln(stderr, noStemd)
		return nil, stemd.Health{}, false
	}
	if _, err := os.Stat(path); err != nil {
		fmt.Fprintln(stderr, noStemd)
		return nil, stemd.Health{}, false
	}
	c, err := openConfigured(path)
	if errors.Is(err, errNoClientYet) {
		fmt.Fprintf(stderr, "eye-go: %s %v\n", path, err)
		return nil, stemd.Health{}, false
	}
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return nil, stemd.Health{}, false
	}
	ctx, cancel := context.WithTimeout(context.Background(), openTimeoutTunnel)
	h, err := c.Health(ctx)
	cancel()
	if err != nil {
		c.Close()
		fmt.Fprintf(stderr, "eye-go: %v (%s)\n", err, c.Transport())
		return nil, stemd.Health{}, false
	}
	return c, h, true
}

// tunnelContext is the header's context: this host, and the door where the stemd's name goes.
func tunnelContext(h stemd.Health) shell.ContextMsg {
	host, _ := os.Hostname()
	return shell.ContextMsg{Host: sanitize.Name(host), Stemd: tunnelStemd, Healthy: h.OK}
}

// runConfigured is `eye-go` with a config.json: the tunnel, or the "no client yet" refusal.
func runConfigured(firstOut bool, stdout, stderr io.Writer) int {
	c, h, ok := openTunnel(stderr)
	if !ok {
		return exitNoStemd
	}
	defer c.Close()
	store, err := state.OpenDefault()
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitFailed
	}
	st, problems := store.Load()
	statusBanner = tunnelNotes
	return runUI(c, uiOptions{
		context:    tunnelContext(h),
		store:      store,
		history:    stateHistory{store: store},
		favourites: st.Hosts.Favourites,
		title:      "eye-go",
		flash:      strings.Join(problems, "; "),
		bus:        &tunnelBus{Client: c},
		firstOut:   firstOut,
		pollFocus:  true,
	}, stdout, stderr)
}

// busEvery is how often the door may be asked for /api/bus, at most (Bosun's ruling, 2026-12-24).
const busEvery = 15 * time.Second

// tunnelBus is events.Follow's source through the door: the client's own requests, with every read of
// the bus, whether the last one failed or not, at least busEvery after the one before it.
type tunnelBus struct {
	*stemd.Client
	mu   sync.Mutex
	next time.Time // no read before it
}

var _ events.Paced = (*tunnelBus)(nil)

// RetryAfter is how long Follow waits after a failed read.
func (*tunnelBus) RetryAfter() time.Duration { return busEvery }

// turn books the next read of the bus and is how long after now it may start.
func (b *tunnelBus) turn(now time.Time) time.Duration {
	b.mu.Lock()
	defer b.mu.Unlock()
	at := now
	if b.next.After(now) {
		at = b.next
	}
	b.next = at.Add(busEvery)
	return at.Sub(now)
}

// Bus is /api/bus, when its turn has come. Follow calls it outside the UI's goroutine.
func (b *tunnelBus) Bus(ctx context.Context) (stemd.Bus, error) {
	if d := b.turn(time.Now()); d > 0 {
		select {
		case <-time.After(d):
		case <-ctx.Done():
			return stemd.Bus{}, ctx.Err()
		}
	}
	return b.Client.Bus(ctx)
}

// focusEvery is how often the tunnel's eye reads /api/focus.
const focusEvery = 2 * time.Second

// pollFocus follows /api/focus on the tunnel, where the bus's focus lines never arrive (no
// /events). Its first read only seeds what was seen (the start-up fact is newUI's); after that it
// hands the two-up a focus fact only when the route's answer changes, because a repeat of an old
// fact would undo the operator's own switch. A route the door does not serve stops it at once:
// one 404, not one every two seconds.
func pollFocus(ctx context.Context, r focusReader, send func(any), every time.Duration) {
	var last stemd.Focus
	seeded := false
	for {
		f, err := r.Focus(ctx)
		switch {
		case ctx.Err() != nil:
			return
		case notFound(err):
			return
		case err == nil && !seeded:
			last, seeded = f, true
		case err == nil && f != last:
			last = f
			send(twoup.FocusMsg{Focus: f})
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(every):
		}
	}
}

// notFound is any 404: the door does not serve the route (the live pin before SC-05, or the
// preview's own answer).
func notFound(err error) bool {
	var se *stemd.StatusError
	return errors.As(err, &se) && se.Status == 404
}
