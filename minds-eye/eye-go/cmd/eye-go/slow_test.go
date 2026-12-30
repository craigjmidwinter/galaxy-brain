package main

import (
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/twoup"
)

// A watched session on another machine is not called gone because the read that lists it failed.
func TestStartWithoutTheOtherMachines(t *testing.T) {
	f := fakestemd.Demo()
	f.Fail("/api/sessions-index", 404, "not-found") // as through the door
	f.Fail("/api/federation", 503, "store-unreadable")
	m := uiOver(t, f, state.TwoUp{Watching: state.Target{Host: "greenhouse", Session: "demo-game"}})
	check := func(step string) {
		t.Helper()
		for _, sz := range [][2]int{{80, 24}, {100, 30}, {160, 48}} {
			fr := screenOf(m.s, sz[0], sz[1])
			if strings.Contains(fr, twoup.GoneLine) || !strings.Contains(fr, "◉ watching demo-game@greenhouse") {
				t.Errorf("%s %v:\n%s", step, sz, fr)
			}
		}
	}
	check("start")
	m.round()
	check("next round")
	f.Fail("/api/federation", 0, "")
	m.round()
	check("read")
}
