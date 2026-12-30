package main

import (
	"context"
	"errors"
	"io"
	"net"
	"net/url"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// A stemd that does not answer is said in words that fit; every other error, a refusal of the eye's own
// transport above all, stays as it is.
func TestOutageInPlainWords(t *testing.T) {
	get := func(route string, why error) error {
		return &url.Error{Op: "Get", URL: "http://127.0.0.1:7431/api/" + route, Err: why}
	}
	refused := &net.OpError{Op: "dial", Net: "tcp", Err: errors.New("connect: connection refused")}
	down := loaded{err: get("fleet", refused), runnersErr: get("federation", refused), queueErr: get("queue", refused)}
	const want = "cannot reach stemd, trying again by itself"
	for _, c := range []struct {
		l    loaded
		want string
	}{
		{down, want},
		{loaded{err: get("fleet", context.DeadlineExceeded), queueErr: get("queue", refused)},
			"no answer from stemd, trying again by itself · cannot reach stemd"},
		{loaded{fleetOK: true, err: get("federation", context.DeadlineExceeded), runnersErr: get("federation", context.DeadlineExceeded)},
			"part of stemd is slow, trying again by itself"},
		{loaded{err: get("fleet", io.ErrUnexpectedEOF)}, want},
		{loaded{runnersErr: &stemd.StatusError{Route: "federation", Status: 503}}, "runners: stemd: federation: 503"},
		{loaded{err: get("fleet", errors.New("stemd: the preview does not send this request"))},
			`stemd: Get "http://127.0.0.1:7431/api/fleet": stemd: the preview does not send this request`},
	} {
		if got := strings.Join(problems(c.l), " · "); got != c.want {
			t.Errorf("%q, want %q", got, c.want)
		}
	}

	banner := statusBanner
	t.Cleanup(func() { statusBanner = banner })
	statusBanner = tunnelNotes
	m := uiOver(t, fakestemd.Demo(), state.TwoUp{})
	down.asks.RequestsErr = get("requests", refused)
	m.status = apply(m.s, down, m.base, m.status)
	for _, w := range []int{58, 80, 160} {
		lines := strings.Split(screenOf(m.s, w, 24), "\n")
		if got := strings.TrimRight(lines[len(lines)-1], " "); got != "read-only  │  "+want {
			t.Errorf("%d: %q", w, got)
		}
	}
}
