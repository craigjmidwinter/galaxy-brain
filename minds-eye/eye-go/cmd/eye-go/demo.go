package main

import (
	"io"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// runDemo is `eye-go --demo`: the whole UI against an in-process fake stemd holding the design
// spike's data (fakestemd.Demo). It needs no config, opens no socket and no port, and writes no
// state file: the two-up's state lives in memory and starts as spike screen 5 draws it, the
// Conductor on the work side, brainstem watched, and the watch list brainstem, bosun and
// greenhouse/demo-game. The work side is stamped now, newer than the demo's focus line (a minute
// old), so by RO-07's start precedence the state wins and the status line offers `F` to follow.
func runDemo(firstOut bool, stdout, stderr io.Writer) int {
	client := stemd.New(stemd.NewFake(fakestemd.Demo()), stemd.Options{})
	defer client.Close()
	brainstem := state.Target{Session: "brainstem"}
	store := &memoryStore{s: state.Default()}
	store.s.TwoUp.Work = state.Target{Session: "conductor", At: time.Now()}
	store.s.TwoUp.Watching = brainstem
	store.s.TwoUp.Watch = []state.Target{brainstem, {Session: "bosun"}, {Host: "greenhouse", Session: "demo-game"}}
	return runUI(client, uiOptions{
		context:    shell.ContextMsg{Host: "demo data", Stemd: "demo (in-process)", Healthy: true},
		store:      store,
		favourites: []string{"fabric", "greenhouse"},
		title:      "eye-go demo",
		firstOut:   firstOut,
	}, stdout, stderr)
}

// memoryStore is a twoup.Store that keeps the state in memory.
type memoryStore struct{ s state.State }

func (m *memoryStore) Load() (state.State, []string) { return m.s, nil }

func (m *memoryStore) Update(change func(*state.State)) error {
	change(&m.s)
	return nil
}
