package stemd

import (
	"bytes"
	"encoding/json"
	"strconv"
)

// stemd serves some numbers as strings: a stemd built from main sends a fleet row's `created` and `pane_pid` as
// "1797999805" (measured by RO-16's capture). A string in a float64 field would fail the whole decode, so these
// types read their numeric keys leniently first: a numeric string becomes the number, and any other value that is
// not a number becomes absent (read as zero, or unknown for an Opt). Every other key decodes as before. (EC-04d)

var (
	fleetRowNumbers      = []string{"activity", "seen_at", "pane_pid", "created", "quiet_for", "snoozed", "last_turn", "clients", "ctx_tokens", "ctx_limit"}
	remoteSessionNumbers = []string{"created", "ts"}
)

// lenientNumbers rewrites the named keys of a JSON object so each is a JSON number or absent.
func lenientNumbers(b []byte, keys []string) ([]byte, error) {
	var m map[string]json.RawMessage
	if err := json.Unmarshal(b, &m); err != nil || m == nil {
		return b, err
	}
	changed := false
	for _, k := range keys {
		raw, ok := m[k]
		if !ok {
			continue
		}
		t := bytes.TrimSpace(raw)
		if len(t) == 0 || bytes.Equal(t, []byte("null")) || (t[0] != '"' && t[0] != '{' && t[0] != '[' && t[0] != 't' && t[0] != 'f') {
			continue // a number or null: as served
		}
		changed = true
		var s string
		if t[0] == '"' && json.Unmarshal(t, &s) == nil {
			if f, err := strconv.ParseFloat(s, 64); err == nil && !isInfOrNaN(f) {
				m[k] = json.RawMessage(strconv.FormatFloat(f, 'f', -1, 64))
				continue
			}
		}
		delete(m, k)
	}
	if !changed {
		return b, nil
	}
	return json.Marshal(m)
}

func isInfOrNaN(f float64) bool {
	return f != f || f > 1.7976931348623157e308 || f < -1.7976931348623157e308
}

// UnmarshalJSON reads a fleet row with lenient numbers.
func (r *FleetRow) UnmarshalJSON(b []byte) error {
	b, err := lenientNumbers(b, fleetRowNumbers)
	if err != nil {
		return err
	}
	type plain FleetRow
	return json.Unmarshal(b, (*plain)(r))
}

// UnmarshalJSON reads a remote session with lenient numbers.
func (r *RemoteSession) UnmarshalJSON(b []byte) error {
	b, err := lenientNumbers(b, remoteSessionNumbers)
	if err != nil {
		return err
	}
	type plain RemoteSession
	return json.Unmarshal(b, (*plain)(r))
}
