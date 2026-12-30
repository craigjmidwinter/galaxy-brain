package detail

import (
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/queue"
)

// The local stemd's queue never holds a send to another machine (stemd's `remote_send` op puts a
// `send-requested` line on the bus and queues nothing), so a remote session's detail matches
// nothing in it, not even an item named "name@host" or one that shares its bare name (RO-90's
// fixture for RO-13's assumption). A local session still lists its own.
func TestQueueOfARemoteSession(t *testing.T) {
	local := queue.Data{Self: "fabric", Queue: &stemd.Queue{
		Queue: []stemd.QueueItem{
			{ID: "q-at-host", Session: "gb-lanes-lead@maple", Target: "gb-lanes-lead@maple", Waiting: 3},
			{ID: "q-same-name", Session: "gb-lanes-lead", Target: "gb-lanes-lead:0", Waiting: 4},
			{ID: "q-bosun", Session: "bosun", Target: "bosun:0", Waiting: 5},
		},
		Refused: []stemd.QueueItem{{ID: "r-at-host", Session: "gb-lanes-lead@maple", Why: "refused"}},
	}}
	got := draw(t, stemd.Target{Host: "maple", Session: "gb-lanes-lead"}, 120, 60, local)
	has(t, got, RemoteQueue)
	hasNot(t, got, "q-at-host", "q-same-name", "q-bosun", "r-at-host")

	got = draw(t, stemd.Target{Session: "bosun"}, 120, 100, local)
	has(t, got, "queue (1):", "q-bosun  queued  5s")
	hasNot(t, got, "q-at-host", "q-same-name", RemoteQueue)
}
