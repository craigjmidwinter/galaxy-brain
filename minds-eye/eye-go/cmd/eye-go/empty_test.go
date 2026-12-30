package main

import (
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/queue"
)

// A list that was never read says why, also when it is opened after the read, and fills by itself.
func TestUnreadQueueSaysWhy(t *testing.T) {
	f := fakestemd.Demo()
	f.Fail("/api/queue", 404, "not-on-live-pin") // what the preview's transport answers
	m := uiOver(t, f, state.TwoUp{})
	want := func(text string) {
		t.Helper()
		if fr := screenOf(m.s, 58, 20); !strings.Contains(fr, text) {
			t.Fatalf("no %q:\n%s", text, fr)
		}
	}
	m.s.Push(queue.New(queue.Options{})) // not Jump: other tests of this package have seeded `:queue`
	want("messages: not available from this stemd")
	f.Fail("/api/queue", 503, "store-unreadable")
	m.round()
	want("messages not read: 503 store-unreadable")
	f.Fail("/api/queue", 0, "")
	m.round()
	want("bosun")
}
