package stemd

import (
	"encoding/json"
	"testing"
)

func TestFleetFromMainsStemd(t *testing.T) {
	// Captured by RO-16 from a stemd built from main: created and pane_pid are strings.
	b := []byte(`{"agents": [{"id": "alpha", "session": "alpha", "window": "@0", "cc_state": "-", "activity": 1797999805, "pane": "unknown", "note": "", "why": "hello from alpha", "harness": "claude", "viewer": false, "seen_at": 1797999811.491483, "pane_id": "%0", "pane_pid": "1298921", "created": "1797999805", "cc_role": "", "quiet_for": 4.42, "snoozed": null, "last_turn": null, "pinned": false}], "stale": 0.26, "surveys": 3}`)
	var f Fleet
	if err := json.Unmarshal(b, &f); err != nil {
		t.Fatalf("fleet from main's stemd does not decode: %v", err)
	}
}

func TestLenientNumbers(t *testing.T) {
	var r FleetRow
	body := `{"session":"alpha","created":"1797999805","pane_pid":"1298921","activity":1.5,"quiet_for":"soon","last_turn":null,"seen_at":{"x":1},"ctx_tokens":"12"}`
	if err := json.Unmarshal([]byte(body), &r); err != nil {
		t.Fatal(err)
	}
	if r.Created != 1797999805 || r.PanePID != Some(1298921) || r.Activity != 1.5 || r.QuietFor != 0 || r.SeenAt != 0 || r.CtxTokens != Some(12) || r.Session != "alpha" {
		t.Fatalf("%+v", r)
	}
	var s RemoteSession
	if err := json.Unmarshal([]byte(`{"session":"b","created":"17","ts":"x"}`), &s); err != nil || s.Created != 17 || s.TS != 0 {
		t.Fatalf("%+v %v", s, err)
	}
}
