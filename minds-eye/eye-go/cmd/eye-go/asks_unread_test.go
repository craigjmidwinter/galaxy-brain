package main

import (
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
)

// wantAsks looks for big in the header, or small under 24 rows, and for no false 0.
func wantAsks(t *testing.T, m *uiModel, big, small string) {
	t.Helper()
	for _, sz := range [][2]int{{58, 20}, {80, 24}, {100, 30}, {160, 48}} {
		want := big
		if sz[1] < 24 {
			want = small
		}
		fr := screenOf(m.s, sz[0], sz[1])
		if !strings.Contains(fr, want) || strings.Contains(fr, "asks  0") || strings.Contains(fr, " 0 asks") {
			t.Fatalf("%v: want %q:\n%s", sz, want, fr)
		}
	}
}

func noBanner(t *testing.T) {
	t.Helper()
	was := statusBanner
	t.Cleanup(func() { statusBanner = was })
	statusBanner = ""
}

// "0 asks" means that nobody waits for him: it is not said before the asks were read.
func TestAsksNeverReadAreNotNone(t *testing.T) {
	noBanner(t)
	f := fakestemd.Demo()
	f.Fail("/api/requests", 503, "store-unreadable")
	m := uiOver(t, f, state.TwoUp{})
	m.s.Jump("fleet")
	wantAsks(t, m, "asks  not read yet", "asks ?")
	if fr := screenOf(m.s, 160, 48); lineWith(fr, "12 sessions · asks not read yet") == "" {
		t.Fatalf("the status line:\n%s", fr)
	}
	m.round() // still failing
	wantAsks(t, m, "asks  not read yet", "asks ?")
	f.Fail("/api/requests", 0, "")
	m.round()
	wantAsks(t, m, "asks  3", "3 asks")
	f.Fail("/api/requests", 503, "store-unreadable")
	m.round() // the last good count stays
	wantAsks(t, m, "asks  3", "3 asks")
}

// The preview's asks route may answer that it has none to give.
func TestUnavailableAsksAreNotNone(t *testing.T) {
	noBanner(t)
	f := fakestemd.Demo()
	f.Fail("/api/requests", 404, "not-on-live-pin")
	f.Set("/api/asks", fakestemd.Row{"available": false, "asks": []fakestemd.Row{}})
	m := uiOver(t, f, state.TwoUp{})
	m.s.Jump("fleet")
	wantAsks(t, m, "asks  not read yet", "asks ?")
}

// Part of the fleet is not a count of it; the asks were read.
func TestPartOfTheFleetIsNotCounted(t *testing.T) {
	noBanner(t)
	f := fakestemd.Demo()
	f.Fail("/api/federation", 503, "store-unreadable")
	m := uiOver(t, f, state.TwoUp{})
	m.s.Jump("fleet")
	wantAsks(t, m, "asks  3", "3 asks")
	if fr := screenOf(m.s, 160, 48); lineWith(fr, "sessions · 3 asks") != "" {
		t.Fatalf("a partial count:\n%s", fr)
	}
}
