package main

import (
	"context"
	"errors"
	"regexp"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// When the stemd stops answering, or one read fails, the screen says how old its rows are, drops the
// ✓ and keeps the last ask count.
func TestOldDataSaysHowOld(t *testing.T) {
	banner, was := statusBanner, clock
	t.Cleanup(func() { statusBanner, clock = banner, was })
	statusBanner = ""
	now := time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC)
	clock = func() time.Time { return now }
	f := fakestemd.Demo()
	m := uiOver(t, f, state.TwoUp{})
	m.s.Jump("fleet")
	check := func(want, not string) {
		t.Helper()
		for _, sz := range [][2]int{{58, 20}, {80, 24}, {160, 48}} {
			fr := screenOf(m.s, sz[0], sz[1])
			if (want != "" && lineWith(fr, "home > fleet", want) == "") || strings.Contains(fr, not) {
				t.Fatalf("%v: want %q, not %q:\n%s", sz, want, not, fr)
			}
		}
	}
	tick := func(n int) {
		for range n {
			now = now.Add(time.Second)
			m.Update(second{})
		}
	}
	tick(10)
	check("", "last read")
	tick(4) // the round hangs
	check("last read 14s ago", "✓")
	if fr := screenOf(m.s, 80, 24); lineWith(fr, "stemd fabric not answering") == "" {
		t.Fatalf("the status line does not say so:\n%s", fr)
	}
	m.round()
	check("", "last read")
	f.Fail("/api/requests", 503, "store-unreadable")
	now = now.Add(14 * time.Second)
	m.round()
	check("last read 14s ago: asks", "0 asks")
	if fr := screenOf(m.s, 80, 24); !regexp.MustCompile(`(?m)^asks\s+3\b`).MatchString(fr) {
		t.Fatalf("a failed read lost the ask count:\n%s", fr)
	}
}

// What is not old is not called old, and a stemd is not blamed for a laptop's sleep.
func TestOldDataNoFalseAlarm(t *testing.T) {
	banner, was := statusBanner, clock
	t.Cleanup(func() { statusBanner, clock = banner, was })
	statusBanner = ""
	now := time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC)
	clock = func() time.Time { return now }
	f := fakestemd.Demo()
	m := uiOver(t, f, state.TwoUp{})
	m.s.Jump("fleet")

	now = now.Add(8 * time.Hour) // asleep
	m.Update(second{})
	if fr := screenOf(m.s, 80, 24); lineWith(fr, "last read 8h ago") == "" || strings.Contains(fr, "not answering") {
		t.Fatalf("on waking:\n%s", fr)
	}

	f.Fail("/api/asks", 503, "store-unreadable") // one of the fleet's reads, but not its rows
	m.round()
	now = now.Add(14 * time.Second)
	m.round()
	if fr := screenOf(m.s, 80, 24); strings.Contains(fr, "last read") {
		t.Fatalf("the fleet was just read:\n%s", fr)
	}

	failed := errors.New("timed out") // a round of nothing but timeouts does not hide the age
	now = now.Add(20 * time.Second)
	l := loaded{at: now, took: 50 * time.Second, err: failed, runnersErr: failed, queueErr: failed}
	l.asks.RequestsErr = failed
	m.status = apply(m.s, l, m.base, m.status)
	if fr := screenOf(m.s, 80, 24); lineWith(fr, "last read 20s ago") == "" {
		t.Fatalf("a failed round hid the age:\n%s", fr)
	}

	l.err = context.DeadlineExceeded // nor does a round that read one part and waited for the rest
	l.queue.Queue, l.queueErr = &stemd.Queue{}, nil
	m.status = apply(m.s, l, m.base, m.status)
	if fr := screenOf(m.s, 80, 24); lineWith(fr, "last read 20s ago") == "" {
		t.Fatalf("waiting in vain hid the age:\n%s", fr)
	}

	slow := status{read: [len(partNames)]time.Time{now}, took: 8 * time.Second}
	if got := slow.old(now.Add(20 * time.Second)); got != "" {
		t.Errorf("a slow link: %q", got)
	}
	slow.took = time.Hour
	if got := slow.old(now.Add(61 * time.Second)); got != "last read 1m ago" {
		t.Errorf("past the most: %q", got)
	}
}
