//go:build preview

// The preview's start (EPIC-read-only RO-16; LEAD-AMENDMENTS-r2.3 "RO-16", "SC-00"): the
// read-only eye over the live pin's 127.0.0.1:7431, before the ship gate. Compiled only under the
// `preview` build tag, which tools/eye_build.sh adds to `readonly` (`--tags readonly,preview`).
//
// It needs no config.json and reads no door or bearer: stemd.OpenLegacy7431 is its only way to a
// stemd, and the Health it returns is the only health check (Client.Health keeps the gated rule,
// which refuses the live pin). It has no pairing verb and links no credential code.
package main

import (
	"context"
	"fmt"
	"io"
	"os"
	"strings"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// The preview's banner. previewStemd is the header's context: its stemd line ("stemd preview: not
// gated ✓"), at every height; the host line keeps this host's name after the readonly build's
// `RO`. previewMissing and the transport's notes follow the counts on the status line.
const (
	previewStemd   = "preview: not gated"
	previewMissing = "no focus following, navigation not gated"
	previewEvents  = "events: from now on (no backfill on the live pin)"
	previewDial    = "the preview reads only 127.0.0.1:7431 (the live stemd on this host)"
)

// openTimeout bounds the preview's first read of /api/health.
const openTimeout = 5 * time.Second

// openPreview opens the live pin. Tests replace it with a client of a fake.
var openPreview = func(ctx context.Context) (*stemd.Client, stemd.Health, error) {
	return stemd.OpenLegacy7431(ctx, stemd.Options{})
}

func init() {
	startPreview = runPreview
	// `eye-go watch <session>` reads the live pin too.
	watchClient = func() (uiSource, shell.ContextMsg, func(), bool) {
		ctx, cancel := context.WithTimeout(context.Background(), openTimeout)
		defer cancel()
		c, h, err := openPreview(ctx)
		if err != nil {
			fmt.Fprintf(os.Stderr, "eye-go: %v: %s\n", err, previewDial)
			return nil, shell.ContextMsg{}, nil, false
		}
		statusBanner = previewBanner(c)
		return c, previewContext(h), c.Close, true
	}
	// `eye-go fleet` reads the live pin too: the preview has no config to name another stemd.
	openFleet = func() (*stemd.Client, error) {
		ctx, cancel := context.WithTimeout(context.Background(), openTimeout)
		defer cancel()
		c, _, err := openPreview(ctx)
		if err != nil && !stemd.IsRefusal(err) {
			err = fmt.Errorf("%v (%s)", err, previewDial)
		}
		return c, err
	}
}

// previewBanner is what the status line says after the counts: what is missing, then the
// transport's notes.
func previewBanner(c *stemd.Client) string {
	parts := append([]string{previewStemd + ": " + previewMissing}, stemd.Legacy7431Notes(c.Transport())...)
	return strings.Join(append(parts, previewEvents), " · ")
}

// previewContext is the header's context: this host, and the banner where the stemd's name goes.
func previewContext(h stemd.Health) shell.ContextMsg {
	host, _ := os.Hostname()
	return shell.ContextMsg{Host: sanitize.Name(host), Stemd: previewStemd, Healthy: h.OK}
}

// runPreview is `eye-go` in the preview build.
func runPreview(firstOut bool, stdout, stderr io.Writer) int {
	ctx, cancel := context.WithTimeout(context.Background(), openTimeout)
	c, h, err := openPreview(ctx)
	cancel()
	if err != nil {
		if stemd.IsRefusal(err) {
			fmt.Fprintf(stderr, "eye-go: %v\n", err)
		} else {
			fmt.Fprintf(stderr, "eye-go: %v: %s\n", err, previewDial)
		}
		return exitNoStemd
	}
	defer c.Close()

	store, err := state.OpenDefault()
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitFailed
	}
	st, problems := store.Load()
	statusBanner = previewBanner(c)
	return runUI(c, uiOptions{
		context:    previewContext(h),
		store:      store,
		history:    stateHistory{store: store},
		favourites: st.Hosts.Favourites,
		title:      "eye-go preview (not gated)",
		flash:      strings.Join(problems, "; "),
		bus:        liveBus{c},
		firstOut:   firstOut,
	}, stdout, stderr)
}

// liveBus is events.Follow's source on the live pin, which serves no /api/bus: the bus is
// followed from now on (no Last-Event-ID, stemd's default), with no backfill.
type liveBus struct{ c *stemd.Client }

func (b liveBus) Bus(ctx context.Context) (stemd.Bus, error) {
	v, err := b.c.Bus(ctx)
	if notServed(err) {
		return stemd.Bus{}, nil
	}
	return v, err
}

func (b liveBus) Events(ctx context.Context, _ int64) <-chan stemd.BusEvent {
	return b.c.Events(ctx, -1)
}
