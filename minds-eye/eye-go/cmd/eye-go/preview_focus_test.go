//go:build preview

package main

import (
	"context"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// TestPreviewDoesNotFollowFocus: the live pin does not serve /api/focus; the preview's transport
// answers not-on-live-pin, and the two-up is told focus is off, never an error (RO-07).
func TestPreviewDoesNotFollowFocus(t *testing.T) {
	bothShapes(t, func(t *testing.T, f *pinFake) {
		c := stemd.New(stemd.NewLegacy7431Fake(f), stemd.Options{PollLocal: 50 * time.Millisecond, PollRemote: 50 * time.Millisecond})
		defer c.Close()
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if _, err := stemd.Legacy7431Check(ctx, c); err != nil {
			t.Fatal(err)
		}
		m, ok := startFocus(ctx, c)
		if !ok || m.Off != "not on the live pin" || m.Start {
			t.Fatalf("startFocus = %+v, %v", m, ok)
		}
	})
}
