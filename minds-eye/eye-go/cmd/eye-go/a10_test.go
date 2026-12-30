package main

// RO-90's tests through the real wiring (newUI) against the fake: A10's read lines (the minimum loop,
// tools/eye_a10_check.sh runs the TestA10 ones), A1 against the fake, and decision 7's command names.

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/golden"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/asks"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

var a10SGR = regexp.MustCompile("\x1b\\[[0-9;?]*[A-Za-z]")

// uiOver is the eye's UI, as runUI makes it, over the fake f, with the two-up's state st. The fake
// serves no focus line, so the work side is st's (the fleet when st names none), not the demo's.
func uiOver(t *testing.T, f *fakestemd.Fake, st state.TwoUp) *uiModel {
	t.Helper()
	isolate(t)
	return uiAt(t, f, st)
}

// uiAt is uiOver in the caller's own home, for a test that has put files there.
func uiAt(t *testing.T, f *fakestemd.Fake, st state.TwoUp) *uiModel {
	t.Helper()
	f.Fail("/api/focus", http.StatusNotFound, "not-found")
	c := stemd.New(stemd.NewFake(f), stemd.Options{})
	ctx, cancel := context.WithCancel(context.Background())
	store := &memoryStore{s: state.Default()}
	store.s.TwoUp = st
	m, err := newUI(ctx, c, uiOptions{context: shell.ContextMsg{Host: "fabric", Stemd: "fabric", Healthy: true}, store: store},
		func(any) {})
	if err != nil {
		cancel()
		t.Fatal(err)
	}
	t.Cleanup(func() {
		m.close()
		home = nil
		cancel()
		c.Close()
	})
	return m
}

// round is one round of the read loop (runUI's loop does one every Refresh).
func (m *uiModel) round() { m.status = apply(m.s, read(context.Background(), m.src), m.base, m.status) }

// screenOf is the shell's frame at w by h as plain text.
func screenOf(s *shell.Shell, w, h int) string {
	return a10SGR.ReplaceAllString(strings.Join(golden.Frame(s, w, h)[:h], "\n"), "")
}

// lineWith is the first line of f that holds every one of words, or "".
func lineWith(f string, words ...string) string {
	for _, l := range strings.Split(f, "\n") {
		ok := true
		for _, w := range words {
			ok = ok && strings.Contains(l, w)
		}
		if ok {
			return l
		}
	}
	return ""
}

// getJSON reads path from the fake as a document of its own, not through the eye's client.
func getJSON(t *testing.T, f *fakestemd.Fake, path string) map[string]any {
	t.Helper()
	rec := httptest.NewRecorder()
	f.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, path, nil))
	var doc map[string]any
	if rec.Code != 200 {
		t.Fatalf("%s: %d", path, rec.Code)
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &doc); err != nil {
		t.Fatalf("%s: %v", path, err)
	}
	return doc
}

func rowsOf(doc map[string]any, key string) []map[string]any {
	var out []map[string]any
	list, _ := doc[key].([]any)
	for _, r := range list {
		if m, ok := r.(map[string]any); ok {
			out = append(out, m)
		}
	}
	return out
}

func setRows(f *fakestemd.Fake, path string, doc map[string]any, key string, rows []map[string]any) {
	list := make([]any, len(rows))
	for i, r := range rows {
		list[i] = r
	}
	doc[key] = list
	f.Set(path, doc)
}

// scripted is the demo with session's pane class set to class, in the fleet and the index alike.
func scripted(t *testing.T, session, class string) *fakestemd.Fake {
	t.Helper()
	f := fakestemd.Demo()
	for _, r := range []struct{ path, key, name string }{
		{"/api/fleet", "agents", "session"}, {"/api/sessions-index", "sessions", "name"},
	} {
		doc := getJSON(t, f, r.path)
		rows := rowsOf(doc, r.key)
		found := false
		for _, row := range rows {
			if row[r.name] == session {
				row["pane"], found = class, true
			}
		}
		if !found {
			t.Fatalf("no %s in %s", session, r.path)
		}
		setRows(f, r.path, doc, r.key, rows)
	}
	return f
}

// TestA10SessionState is A10's `L1 session-state`: for the demo's scripted fleet, the fleet view and
// the two-up (its fleet side, zoomed to the full width) show working, waiting, wedged and limit,
// and the context where it is served.
func TestA10SessionState(t *testing.T) {
	f := fakestemd.Demo()
	m := uiOver(t, f, state.TwoUp{Watching: state.Target{Session: "brainstem"}})
	want := map[string]string{
		"brainstem": "● working", "kit-loop": "● waiting", "demo-mesh": "✕ wedged", "demo-docs": "⏸ limit",
	}
	check := func(where, frame string) {
		t.Helper()
		for session, st := range want {
			if lineWith(frame, session, st) == "" {
				t.Errorf("%s: %s is not %q:\n%s", where, session, st, frame)
			}
		}
		if l := lineWith(frame, "brainstem", "126k"); l == "" {
			t.Errorf("%s: brainstem's context (126k of ctx_tokens 126000) is not drawn:\n%s", where, frame)
		}
		if l := lineWith(frame, "demo-docs", "⏸ limit"); l != "" && strings.Contains(l, "%") {
			t.Errorf("%s: a context percentage is drawn (S6): %s", where, l)
		}
	}
	m.s.Key("z") // the fleet side, focused, to the full area
	check("two-up", screenOf(m.s, 160, 48))
	m.s.Key("z")
	m.s.Jump("fleet")
	m.round()
	check(":fleet", screenOf(m.s, 160, 48))
	f.AssertOnlyGET(t)
}

// TestA10NeedsYou is A10's `L1 needs-you`: a session whose pane class is dialog is marked `! needs
// you` in the fleet, in the two-up's fleet side, and on its own side of the two-up (watched), in the
// mirror box's header line.
func TestA10NeedsYou(t *testing.T) {
	f := scripted(t, "bosun", "dialog")
	m := uiOver(t, f, state.TwoUp{Watching: state.Target{Session: "bosun"}})
	frame := screenOf(m.s, 160, 48)
	if lineWith(frame, "bosun", "! needs you") == "" {
		t.Errorf("two-up: the fleet side does not mark bosun:\n%s", frame)
	}
	if lineWith(frame, "watching bosun") == "" || lineWith(frame, "fabric · bosun · claude · ! needs you (dialog)") == "" {
		t.Errorf("two-up: bosun's own side does not say needs you:\n%s", frame)
	}
	m.s.Jump("fleet")
	m.round()
	if frame = screenOf(m.s, 160, 48); lineWith(frame, "bosun", "! needs you") == "" {
		t.Errorf(":fleet does not mark bosun:\n%s", frame)
	}
	f.AssertOnlyGET(t)
}

// asksFake is the demo with RO-08's asks fixtures: an open ask of each of the five kinds, decided
// items and board pins (one of them closed).
func asksFake(t *testing.T) *fakestemd.Fake {
	t.Helper()
	f := fakestemd.Demo()
	for _, r := range []struct{ file, path string }{
		{"requests.json", "/api/requests"}, {"board.json", "/api/board"}, {"decided.json", "/api/decided"},
	} {
		raw, err := os.ReadFile("../../internal/ui/asks/testdata/stemd/" + r.file)
		if err != nil {
			t.Fatal(err)
		}
		var fx struct {
			Body map[string]any `json:"body"`
		}
		if err := json.Unmarshal(raw, &fx); err != nil {
			t.Fatal(err)
		}
		f.Set(r.path, fx.Body)
	}
	return f
}

func asksView(t *testing.T, m *uiModel) *asks.View {
	t.Helper()
	m.s.Jump("asks")
	v, ok := m.s.Top().(*asks.View)
	if !ok {
		t.Fatalf(":asks pushed %T", m.s.Top())
	}
	return v
}

// answerKeys are the write half's chords that would do something on the selected item.
func answerKeys(s *shell.Shell) []string {
	var out []string
	for _, k := range s.Top().Keys() {
		if len(k.Chord) == 1 && strings.Contains("123456789ynxz", k.Chord) && k.Do != nil {
			out = append(out, k.Chord)
		}
	}
	return out
}

// TestA10AsksList is A10's `L2 asks-list` through the real wiring: `:asks` lists an open ask of each
// of the five kinds with its question and answer shape, an image is its host on a line, the header's
// count is the asks listed, and the eye requests only stemd's read routes. `o` through the opener is
// internal/ui/asks's TestOpenImageAndRequestLog (it runs no browser here).
func TestA10AsksList(t *testing.T) {
	f := asksFake(t)
	m := uiOver(t, f, state.TwoUp{})
	v := asksView(t, m)
	for _, c := range []struct{ key, question, shape string }{
		{"ask-approve", "Ship the new checkout page?", "approve / deny"},
		{"ask-choose", "Which rounding rule?", "1. half even"},
		{"ask-answer", "What should the header say?", "free text"},
		{"ask-live", "May I restart it?", "grant / deny"},
		{"ask-secret", "The deploy needs a key.", "secret: DEMO_API_KEY"},
	} {
		if !v.Table().Select(c.key) {
			t.Errorf("no row %s", c.key)
			continue
		}
		frame := screenOf(m.s, 160, 48)
		for _, s := range []string{c.question, c.shape} {
			if !strings.Contains(frame, s) {
				t.Errorf("%s: no %q:\n%s", c.key, s, frame)
			}
		}
		if c.key == "ask-choose" && lineWith(frame, "image: img.example.invalid") == "" {
			t.Errorf("the image is not its host on a line:\n%s", frame)
		}
		if got := answerKeys(m.s); len(got) != 0 {
			t.Errorf("%s: %q would answer in a read-only eye", c.key, got)
		}
	}
	frame := screenOf(m.s, 160, 48)
	if !regexp.MustCompile(`(?m)^asks\s+5\b`).MatchString(frame) {
		t.Errorf("the header's count is not the 5 open asks:\n%s", frame)
	}
	f.AssertOnlyGET(t)
	for _, q := range f.Requests() {
		if !strings.HasPrefix(q.Path, "/api/") || strings.Contains(q.Path+q.Query, "example") {
			t.Errorf("requested %s?%s", q.Path, q.Query)
		}
	}
}

// TestA10BoardPins is A10's `L5 board-pins`: the board's open pins are in `:asks`, marked board,
// with their owner and age; a closed pin is not; no key answers one.
func TestA10BoardPins(t *testing.T) {
	f := asksFake(t)
	m := uiOver(t, f, state.TwoUp{})
	v := asksView(t, m)
	age := regexp.MustCompile(`^\d+[smhd]$`)
	for _, c := range []struct{ key, text, owner string }{
		{"pin:pin-todo", "rotate the demo certificate", "demo-ops"},
		{"pin:pin-alert", "demo disk at 92%", "demo-watch"},
	} {
		if !v.Table().Select(c.key) {
			t.Fatalf("no row %s", c.key)
		}
		row, _ := v.Table().Selected()
		if row.Cells[0] != "board" {
			t.Errorf("%s is not marked board: %q", c.key, row.Cells)
		}
		if !slices.ContainsFunc(row.Cells, age.MatchString) {
			t.Errorf("%s has no age: %q", c.key, row.Cells)
		}
		frame := screenOf(m.s, 160, 48)
		for _, s := range []string{c.text, "pinned by " + c.owner, "never answered"} {
			if !strings.Contains(frame, s) {
				t.Errorf("%s: no %q:\n%s", c.key, s, frame)
			}
		}
		if got := answerKeys(m.s); len(got) != 0 {
			t.Errorf("%s: %q answer a pin", c.key, got)
		}
	}
	if v.Table().Select("pin:pin-done") {
		t.Error("a closed pin is listed")
	}
	f.AssertOnlyGET(t)
}

// TestA1FleetAgainstTheFake is A1 against the fake: `eye-go fleet --json --all` rows are the
// fixture index's sessions by id; `eye-go fleet --json` rows are its live, unsnoozed ones; a
// fleet-only row planted in the fake is in `untracked` and in neither.
func TestA1FleetAgainstTheFake(t *testing.T) {
	f := fakestemd.Demo()
	now := float64(time.Now().Unix())
	idx := getJSON(t, f, "/api/sessions-index")
	sessions := rowsOf(idx, "sessions")
	// A dead session (in no fleet and no federation) and a snoozed project, so the two lists differ.
	sessions = append(sessions, map[string]any{"id": "fabric/demo-old", "name": "demo-old", "runner": "fabric",
		"state": "idle", "live": "dead", "ts": now - 7200, "kind": "pinned", "project": "demo-lab", "source": "bus",
		"observed": "", "harness": "claude", "pane": "dead"})
	idx["snoozed"] = []any{"daisy"}
	setRows(f, "/api/sessions-index", idx, "sessions", sessions)
	fl := getJSON(t, f, "/api/fleet")
	agents := rowsOf(fl, "agents")
	stray := map[string]any{}
	for k, v := range agents[0] {
		stray[k] = v
	}
	stray["session"], stray["id"], stray["pane"], stray["cc_role"], stray["pinned"] = "stray-pane", "@99", "prompt-idle", "", false
	setRows(f, "/api/fleet", fl, "agents", append(agents, stray))

	old := openFleet
	t.Cleanup(func() { openFleet = old })
	openFleet = func() (*stemd.Client, error) { return stemd.New(stemd.NewFake(f), stemd.Options{}), nil }
	doc := func(args ...string) fleet.JSONDoc {
		t.Helper()
		var out, errs bytes.Buffer
		if code := run(append([]string{"fleet", "--json"}, args...), &out, &errs); code != exitOK {
			t.Fatalf("fleet --json %v: %d %s", args, code, errs.String())
		}
		var d fleet.JSONDoc
		if err := json.Unmarshal(out.Bytes(), &d); err != nil {
			t.Fatal(err)
		}
		return d
	}
	ids := func(rows []fleet.JSONRow) []string {
		var out []string
		for _, r := range rows {
			out = append(out, r.ID)
		}
		slices.Sort(out)
		return out
	}
	var all, live []string
	snoozed := map[any]bool{"daisy": true}
	for _, s := range sessions {
		id, _ := s["id"].(string)
		all = append(all, id)
		if s["live"] == "live" && !snoozed[s["project"]] {
			live = append(live, id)
		}
	}
	slices.Sort(all)
	slices.Sort(live)

	dAll, dLive := doc("--all"), doc()
	if got := ids(dAll.Rows); !slices.Equal(got, all) {
		t.Errorf("fleet --json --all rows %q, the index's sessions %q", got, all)
	}
	if got := ids(dLive.Rows); !slices.Equal(got, live) {
		t.Errorf("fleet --json rows %q, the index's live unsnoozed %q", got, live)
	}
	if len(all) != 13 || len(live) != 11 {
		t.Fatalf("the fixture is not what this test plants: %d sessions, %d live unsnoozed", len(all), len(live))
	}
	for _, d := range []fleet.JSONDoc{dAll, dLive} {
		if got := ids(d.Untracked); !slices.Equal(got, []string{"fabric/stray-pane"}) {
			t.Errorf("all=%v: untracked %q, want the planted fabric/stray-pane", d.All, got)
		}
		if slices.ContainsFunc(d.Rows, func(r fleet.JSONRow) bool { return r.Name == "stray-pane" }) {
			t.Errorf("all=%v: the planted row is in rows", d.All)
		}
	}
	f.AssertOnlyGET(t)
	t.Logf("A1: --all %d rows = index sessions by id; default %d rows = live unsnoozed; untracked [fabric/stray-pane] only",
		len(dAll.Rows), len(dLive.Rows))
}

// decision7 are EPIC-eye-core decision 7's command names and aliases. A name no story has registered
// yet is listed in later with the story that registers it; the test fails on any other missing name,
// and on a name listed in later that has since been registered (so the list cannot go stale).
var (
	decision7 = []string{"fleet", "f", "twoup", "2", "asks", "a", "runners", "queue", "send", "events", "help", "q"}
	later     = map[string]string{
		"send": "WR-02 (the send view; never in the readonly build)",
	}
)

func TestDecision7NamesRegistered(t *testing.T) {
	names := shell.DefaultRegistry().Names()
	for _, n := range decision7 {
		has := slices.Contains(names, n)
		owner, waived := later[n]
		switch {
		case !has && !waived:
			t.Errorf(":%s is in decision 7 and no story registers it", n)
		case !has:
			t.Logf("not registered yet: :%s, by %s", n, owner)
		case waived:
			t.Errorf(":%s is registered now: drop it from later", n)
		}
	}
	if readOnly := headerMark == "RO"; readOnly && slices.Contains(names, "send") {
		t.Error(":send is registered in the readonly build")
	}
}
