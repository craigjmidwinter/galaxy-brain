package main

import (
	"context"
	"sync"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/twoup"
)

// focusScript answers /api/focus from a list, then 404 for ever.
type focusScript struct {
	mu    sync.Mutex
	seq   []stemd.Focus
	calls int
}

func (s *focusScript) Focus(context.Context) (stemd.Focus, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.calls++
	if len(s.seq) == 0 {
		return stemd.Focus{}, &stemd.StatusError{Route: "focus", Status: 404}
	}
	f := s.seq[0]
	s.seq = s.seq[1:]
	return f, nil
}

// TestPollFocusSendsOnlyChanges: the first answer seeds, a repeat sends nothing (it would undo the
// operator's own switch), a change is one fact, and a 404 ends the poll after one request.
func TestPollFocusSendsOnlyChanges(t *testing.T) {
	a := stemd.Focus{Session: "alpha", TS: 1, Source: "stem-focus"}
	b := stemd.Focus{Session: "beta", TS: 2, Source: "stem-focus"}
	src := &focusScript{seq: []stemd.Focus{a, a, b, b}}
	var mu sync.Mutex
	var got []twoup.FocusMsg
	done := make(chan struct{})
	go func() {
		pollFocus(context.Background(), src, func(m any) {
			mu.Lock()
			got = append(got, m.(twoup.FocusMsg))
			mu.Unlock()
		}, time.Millisecond)
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("the poll did not stop at the 404")
	}
	if len(got) != 1 || got[0].Focus != b || got[0].Start {
		t.Fatalf("sent %+v, want one non-start fact for beta", got)
	}
	if src.calls != 5 {
		t.Fatalf("%d reads, want 5 (four answers and one 404)", src.calls)
	}
}
