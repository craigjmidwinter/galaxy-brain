package twoup

import (
	"sync"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
)

// saver writes the two-up's state SaveAfter after the last change. schedule is called on the
// UI's goroutine; the timer fires on its own.
type saver struct {
	store Store
	after func(time.Duration, func()) func() bool

	// writing is held from taking the pending state until it is written, so that a flush waits for one
	// already under way. Taken before mu; schedule never takes it, so the UI does not wait for the disk.
	writing sync.Mutex

	mu      sync.Mutex
	pending *state.TwoUp
	stop    func() bool
	err     error
}

func newSaver(st Store, after func(time.Duration, func()) func() bool) *saver {
	if after == nil {
		after = func(d time.Duration, f func()) func() bool { return time.AfterFunc(d, f).Stop }
	}
	return &saver{store: st, after: after}
}

func (s *saver) schedule(t state.TwoUp) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.pending = &t
	if s.stop != nil {
		s.stop()
	}
	s.stop = s.after(SaveAfter, func() { _ = s.flush() })
}

// flush writes the pending state, if any, and returns only when no write is under way: the last flush, on
// quit, must not leave the timer's one behind. The work modes (ET's) are kept from the file.
func (s *saver) flush() error {
	s.writing.Lock()
	defer s.writing.Unlock()
	s.mu.Lock()
	p := s.pending
	s.pending = nil
	if s.stop != nil {
		s.stop()
		s.stop = nil
	}
	s.mu.Unlock()
	if p == nil {
		return nil
	}
	err := s.store.Update(func(st *state.State) {
		p.WorkMode = st.TwoUp.WorkMode
		st.TwoUp = *p
	})
	s.mu.Lock()
	s.err = err
	s.mu.Unlock()
	return err
}
