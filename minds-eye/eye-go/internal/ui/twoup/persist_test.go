package twoup

import (
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
)

// slowStore is a Store whose write stops half-way until it is let go.
type slowStore struct {
	memStore
	began, let chan struct{}
}

func (s *slowStore) Update(f func(*state.State)) error {
	close(s.began)
	<-s.let
	return s.memStore.Update(f)
}

// Quitting while the timer's save is still writing waits for that write: it holds the last change.
func TestCloseWaitsForTheTimersSave(t *testing.T) {
	store := &slowStore{began: make(chan struct{}), let: make(chan struct{})}
	var fire func()
	r := open(t, Options{Store: store, AfterFunc: func(_ time.Duration, f func()) func() bool {
		fire = f
		return func() bool { return true }
	}})
	r.v.orient = state.OrientStack
	r.v.changed()
	if fire == nil {
		t.Fatal("no save was scheduled")
	}
	saved := make(chan struct{})
	go func() { fire(); close(saved) }()
	<-store.began

	closed := make(chan error, 1)
	go func() { closed <- r.v.Close() }()
	select {
	case <-closed:
		close(store.let)
		<-saved
		t.Fatal("Close returned while the save was still being written")
	case <-time.After(200 * time.Millisecond):
	}
	close(store.let)
	if err := <-closed; err != nil {
		t.Fatal(err)
	}
	if got := store.s.TwoUp.Orientation; got != state.OrientStack {
		t.Fatalf("after Close the store has orientation %q", got)
	}
	<-saved
}
