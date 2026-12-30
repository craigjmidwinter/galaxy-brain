package stemd

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"
)

// The eye never decodes or holds a send's text (EC-04c). stemd's queue reply may carry it.
func TestQueueItemHasNoTextField(t *testing.T) {
	typ := reflect.TypeOf(QueueItem{})
	for i := 0; i < typ.NumField(); i++ {
		tag := strings.Split(typ.Field(i).Tag.Get("json"), ",")[0]
		if tag == "text" || typ.Field(i).Name == "Text" {
			t.Fatalf("QueueItem has field %s (json %q): the eye must not hold a send's text", typ.Field(i).Name, tag)
		}
	}
	var q Queue
	body := `{"queue":[{"id":"m1","session":"s","target":"s","text":"SECRET-SEND-TEXT","source":"x"}],"refused":[{"id":"m2","text":"SECRET-SEND-TEXT","why":"mid-turn"}]}`
	if err := json.Unmarshal([]byte(body), &q); err != nil {
		t.Fatal(err)
	}
	// Neither the decoded value nor its re-encoding may carry the send's text.
	if strings.Contains(jsonString(t, q), "SECRET-SEND-TEXT") {
		t.Fatal("a decoded queue still holds the send's text")
	}
}

func TestRunnerObserved(t *testing.T) {
	var f Federation
	if err := json.Unmarshal([]byte(`{"self":"fabric","runners":[{"runner":"r1","observed":true,"reachable":true}]}`), &f); err != nil {
		t.Fatal(err)
	}
	if len(f.Runners) != 1 || !bool(f.Runners[0].Observed) {
		t.Fatalf("observed not decoded: %+v", f.Runners)
	}
}

func jsonString(t *testing.T, v any) string {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}
