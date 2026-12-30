package state

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"slices"
	"strings"
	"testing"
	"time"
)

func newStore(t *testing.T, content string) *Store {
	t.Helper()
	path := filepath.Join(t.TempDir(), "eye", "state.json")
	if content != "" {
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return Open(path)
}

func contents(t *testing.T, st *Store) string {
	t.Helper()
	b, err := os.ReadFile(st.Path())
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

func full() State {
	at := time.Date(2026, 12, 23, 10, 0, 0, 0, time.UTC)
	s := Default()
	s.TwoUp = TwoUp{
		Orientation: OrientStack,
		Ratio:       Ratio{Side: 0.4, Stack: 0.7},
		Watch:       []Target{{Session: "a"}, {Session: "b", Host: "h", At: at}},
		Work:        Target{Session: "w", Host: "h", At: at},
		Watching:    Target{Session: "a"},
		WorkMode:    map[string]string{"w@h": ModeTerminal},
	}
	s.Hosts.Favourites = []string{"h", "i"}
	s.Keys.Leader = "ctrl+]"
	s.Slots = []Slot{{ID: 1, Side: SideWatch, Argv: []string{"vim", "notes.md", ""}, Node: "h"}}
	s.History = []string{"fleet", "watch a"}
	return s
}

func TestMissingFileIsDefaults(t *testing.T) {
	s, problems := newStore(t, "").Load()
	if len(problems) != 0 || !reflect.DeepEqual(s, Default()) {
		t.Fatalf("%+v %v", s, problems)
	}
}

func TestRoundTripAndMode(t *testing.T) {
	st := newStore(t, "")
	if err := st.Save(full()); err != nil {
		t.Fatal(err)
	}
	s, problems := st.Load()
	if len(problems) != 0 || !reflect.DeepEqual(s, full()) {
		t.Fatalf("got %+v\nwant %+v\nproblems %v", s, full(), problems)
	}
	if !strings.Contains(contents(t, st), `"version": 1`) {
		t.Fatal("no version")
	}
	if runtime.GOOS != "windows" {
		info, err := os.Stat(st.Path())
		if err != nil || info.Mode().Perm() != 0o600 {
			t.Fatalf("mode %v %v", info.Mode(), err)
		}
	}
}

func TestMalformedJSON(t *testing.T) {
	for _, content := range []string{"{not json", "[1]", "null", `"x"`, strings.Repeat(" ", maxFile) + "{}"} {
		st := newStore(t, content)
		s, problems := st.Load()
		if len(problems) != 1 || !reflect.DeepEqual(s, Default()) {
			t.Fatalf("%.20q: %+v %v", content, s, problems)
		}
		if err := st.Save(s); err != nil {
			t.Fatal(err)
		}
		if _, problems := st.Load(); len(problems) != 0 {
			t.Fatal(problems)
		}
	}
}

func TestOneBadFieldCostsThatField(t *testing.T) {
	st := newStore(t, `{"version":1,
	  "twoup":{"orientation":"stack","ratio":{"side":"wide","stack":0.7},
	    "watch":[{"session":"a"},7,{"session":"b\u001b[2J"}],"work":{"session":"w"},"watching":3},
	  "hosts":{"favourites":["h",5,"i"]},
	  "keys":[],
	  "slots":[{"id":1,"side":"work","argv":["top"]},{"id":2,"side":"up","argv":["x"]}],
	  "history":["fleet",null,"asks"]}`)
	s, problems := st.Load()
	want := Default()
	want.TwoUp.Orientation = OrientStack
	want.TwoUp.Ratio.Stack = 0.7
	want.TwoUp.Watch = []Target{{Session: "a"}}
	want.TwoUp.Work = Target{Session: "w"}
	want.Hosts.Favourites = []string{"h", "i"}
	want.Slots = []Slot{{ID: 1, Side: SideWork, Argv: []string{"top"}}}
	want.History = []string{"fleet", "asks"}
	if !reflect.DeepEqual(s, want) {
		t.Fatalf("got %+v\nwant %+v", s, want)
	}
	var fields []string
	for _, p := range problems {
		fields = append(fields, strings.TrimSuffix(strings.TrimPrefix(p, "state.json: bad "), ": ignored"))
	}
	slices.Sort(fields)
	wantFields := []string{"history[1]", "hosts.favourites[1]", "keys", "slots[1]",
		"twoup.ratio.side", "twoup.watch[1]", "twoup.watch[2]", "twoup.watching"}
	if !slices.Equal(fields, wantFields) {
		t.Fatalf("problems %q", fields)
	}
}

func TestUnknownKeysKept(t *testing.T) {
	st := newStore(t, `{"version":1,"later":{"x":1},
	  "twoup":{"new":true,"ratio":{"grid":2},"watch":[{"session":"a","colour":"red"}],"work":{"session":"w","pin":1}},
	  "hosts":{"order":"z"},"keys":{"other":"y"},
	  "slots":[{"id":1,"side":"work","argv":["top"],"title":"t"}]}`)
	if err := st.Update(func(s *State) {
		s.AddHistory("fleet")
		s.TwoUp.Watch = append(s.TwoUp.Watch, Target{Session: "b"})
	}); err != nil {
		t.Fatal(err)
	}
	var got map[string]any
	if err := json.Unmarshal([]byte(contents(t, st)), &got); err != nil {
		t.Fatal(err)
	}
	text := fmt.Sprint(got)
	for _, want := range []string{"later:map[x:1]", "new:true", "grid:2", "colour:red", "pin:1", "order:z", "other:y", "title:t", "history:[fleet]", "session:b"} {
		if !strings.Contains(text, want) {
			t.Errorf("lost %q in %s", want, text)
		}
	}
}

func TestInterruptedWriteKeepsOldFile(t *testing.T) {
	st := newStore(t, "")
	if err := st.Save(full()); err != nil {
		t.Fatal(err)
	}
	before := contents(t, st)
	died := errors.New("died before the rename")
	st.rename = func(from, to string) error {
		b, err := os.ReadFile(from)
		if err != nil || len(b) == 0 || filepath.Dir(from) != filepath.Dir(to) {
			t.Fatalf("temp file %s: %v", from, err)
		}
		return died
	}
	if err := st.Save(Default()); !errors.Is(err, died) {
		t.Fatal(err)
	}
	if contents(t, st) != before {
		t.Fatal("old file changed")
	}
	// A killed process leaves half a temporary file behind: it is not read.
	dir := filepath.Dir(st.Path())
	if names, _ := os.ReadDir(dir); len(names) != 1 {
		t.Fatalf("temporary file not removed: %v", names)
	}
	if err := os.WriteFile(filepath.Join(dir, ".state-1.json"), []byte(`{"ver`), 0o600); err != nil {
		t.Fatal(err)
	}
	if s, problems := Open(st.Path()).Load(); len(problems) != 0 || !reflect.DeepEqual(s, full()) {
		t.Fatalf("%+v %v", s, problems)
	}
}

func TestNewerVersionNotRewritten(t *testing.T) {
	for _, v := range []string{`2`, `"2.0"`, `99999999999999999999`} {
		content := `{"version":` + v + `,"history":["fleet"]}`
		st := newStore(t, content)
		s, problems := st.Load()
		if !reflect.DeepEqual(s, Default()) || len(problems) != 1 || !strings.Contains(problems[0], "newer") {
			t.Fatalf("%s: %+v %v", v, s, problems)
		}
		if err := st.Save(full()); !errors.Is(err, ErrNewer) {
			t.Fatalf("%s: save: %v", v, err)
		}
		if err := st.Update(func(*State) { t.Fatal("changed") }); !errors.Is(err, ErrNewer) {
			t.Fatalf("%s: update: %v", v, err)
		}
		if contents(t, st) != content {
			t.Fatal("rewritten")
		}
	}
	// A minor version, or a version that is not one, is read.
	for _, v := range []string{`1.5`, `"soon"`} {
		if s, _ := newStore(t, `{"version":`+v+`,"history":["fleet"]}`).Load(); len(s.History) != 1 {
			t.Fatalf("%s: %+v", v, s)
		}
	}
}

func TestHistoryLastFifty(t *testing.T) {
	st := newStore(t, "")
	for i := range 60 {
		if err := st.Update(func(s *State) { s.AddHistory(fmt.Sprint("cmd ", i)) }); err != nil {
			t.Fatal(err)
		}
	}
	s, _ := st.Load()
	s.AddHistory("")
	s.AddHistory("a\x1bb")
	if len(s.History) != MaxHistory || s.History[0] != "cmd 10" || s.History[49] != "cmd 59" {
		t.Fatalf("%d %v", len(s.History), s.History)
	}
}

func TestReset(t *testing.T) {
	st := newStore(t, `{"version":2}`)
	backup, err := st.Reset()
	if err != nil || backup != st.Path()+".bak" {
		t.Fatal(backup, err)
	}
	if _, err := os.Stat(st.Path()); !errors.Is(err, os.ErrNotExist) {
		t.Fatal(err)
	}
	if backup, err := st.Reset(); err != nil || backup != "" {
		t.Fatal(backup, err)
	}
}

func TestPathSelection(t *testing.T) {
	env := map[string]string{"HOME": "/home/you", "APPDATA": `C:\Users\you\AppData\Roaming`}
	get := func(k string) string { return env[k] }
	for goos, want := range map[string]string{
		"windows": filepath.Join(env["APPDATA"], "eye", "state.json"),
		"linux":   filepath.Join("/home/you", ".config", "eye", "state.json"),
		"darwin":  filepath.Join("/home/you", ".config", "eye", "state.json"),
	} {
		if got, err := Path(goos, get); err != nil || got != want {
			t.Errorf("%s: %q %v, want %q", goos, got, err, want)
		}
	}
	none := func(string) string { return "" }
	for _, goos := range []string{"windows", "linux"} {
		if _, err := Path(goos, none); err == nil {
			t.Errorf("%s: no error with an empty environment", goos)
		}
	}
}
