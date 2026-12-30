package shell

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"
)

// ---- command mode ----

func TestCommandJumpAliasArgument(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "fleet")
	if got := crumbs(s); got != "twoup > fleet" {
		t.Fatalf("jump: %q", got)
	}
	typeCmd(s, "a")
	if got := crumbs(s); got != "twoup > fleet > asks" {
		t.Fatalf("alias: %q", got)
	}
	typeCmd(s, "watch brainstem")
	if got := s.Top().Title(); got != "watch brainstem" {
		t.Fatalf("argument: top is %q", got)
	}
	typeCmd(s, "2")
	if got := crumbs(s); got != "twoup" {
		t.Fatalf("jump to the root resets the stack: %q", got)
	}
}

func TestCommandCompletion(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	s.Key(":")
	typeText(s, "wa")
	s.Key("tab")
	if s.Input() != "watch" {
		t.Fatalf("name completion: %q", s.Input())
	}
	typeText(s, " br")
	s.Key("tab")
	if s.Input() != "watch brainstem" {
		t.Fatalf("argument completion: %q", s.Input())
	}
	s.Key("esc")
	s.Key(":")
	typeText(s, "watch ")
	s.Key("tab") // six sessions: no common prefix, all listed
	if s.Input() != "watch " || !strings.Contains(s.Message(), "getvect") {
		t.Fatalf("many completions: input %q, message %q", s.Input(), s.Message())
	}
	s.Key("esc")
	s.Key(":")
	typeText(s, "r")
	s.Key("tab")
	if s.Input() != "runners" {
		t.Fatalf("unique prefix: %q", s.Input())
	}
}

func TestCommandUnknownNameAndArgument(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "fleet")
	typeCmd(s, "requests")
	if crumbs(s) != "twoup > fleet" || s.Message() != "unknown command: requests" {
		t.Fatalf("unknown name: stack %q, message %q", crumbs(s), s.Message())
	}
	typeCmd(s, "watch nobody")
	if crumbs(s) != "twoup > fleet" || s.Message() != `watch: no session "nobody"` {
		t.Fatalf("unknown argument: stack %q, message %q", crumbs(s), s.Message())
	}
	for _, h := range s.History() {
		if h == "requests" || strings.HasPrefix(h, "watch nobody") {
			t.Fatalf("an unrecognised command entered the history: %q", s.History())
		}
	}
}

func TestCommandHistoryAcrossRestart(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "fleet")
	typeCmd(s, "asks")
	typeCmd(s, "watch skein")
	typeCmd(s, "bogus")

	s2 := w.shell(t) // a restart: a new shell over the same store
	if got := strings.Join(s2.History(), ","); got != "fleet,asks,watch skein" {
		t.Fatalf("history after restart: %q", got)
	}
	s2.Key(":")
	typeText(s2, "ru")
	press(s2, "up")
	if s2.Input() != "watch skein" {
		t.Fatalf("up 1: %q", s2.Input())
	}
	press(s2, "up", "up")
	if s2.Input() != "fleet" {
		t.Fatalf("up 3: %q", s2.Input())
	}
	press(s2, "up") // at the oldest it stays
	if s2.Input() != "fleet" {
		t.Fatalf("up 4: %q", s2.Input())
	}
	press(s2, "down", "down", "down")
	if s2.Input() != "ru" {
		t.Fatalf("down back to the draft: %q", s2.Input())
	}
	press(s2, "enter") // "ru" is unknown
	press(s2, ":", "up", "enter")
	if s2.Top().Title() != "watch skein" {
		t.Fatalf("a command from history runs: %q", s2.Top().Title())
	}

	for i := 0; i < 60; i++ {
		typeCmd(s2, "fleet")
		typeCmd(s2, "runners")
	}
	if n := len(w.hist.Lines); n != MaxHistory {
		t.Fatalf("stored history %d lines, want %d", n, MaxHistory)
	}
	if n := len(s2.History()); n != MaxHistory {
		t.Fatalf("shell history %d lines, want %d", n, MaxHistory)
	}
}

// ---- the stack ----

func TestStackPushPopOrder(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "asks")
	typeCmd(s, "runners")
	if crumbs(s) != "twoup > asks > runners" {
		t.Fatalf("pushed: %q", crumbs(s))
	}
	press(s, "esc")
	if crumbs(s) != "twoup > asks" {
		t.Fatalf("first pop: %q", crumbs(s))
	}
	press(s, "esc")
	if crumbs(s) != "twoup" {
		t.Fatalf("second pop: %q", crumbs(s))
	}
	press(s, "esc", "esc") // Esc at the bottom does nothing
	if crumbs(s) != "twoup" || s.Quit() {
		t.Fatalf("esc at the root: %q quit=%v", crumbs(s), s.Quit())
	}
}

func TestStackCap(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	for i := 0; i < 20; i++ {
		typeCmd(s, "runners")
	}
	typeCmd(s, "fleet")
	st := s.Stack()
	if len(st) != MaxStack {
		t.Fatalf("stack %d, want the cap %d", len(st), MaxStack)
	}
	if st[0].Crumb() != "twoup" || st[len(st)-1].Crumb() != "fleet" {
		t.Fatalf("root or top wrong: %q", crumbs(s))
	}
	for i := 0; i < 30; i++ {
		press(s, "esc")
	}
	if crumbs(s) != "twoup" {
		t.Fatalf("popped to %q", crumbs(s))
	}
}

// ---- the filter ----

func visibleNames(s *Shell) string {
	var out []string
	for _, r := range tableOf(s.Top()).Visible() {
		out = append(out, r.Cells[0])
	}
	return strings.Join(out, ",")
}

func TestFilterRegexLiteralInverse(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "fleet")

	press(s, "/")
	typeText(s, "^(brain|getv)")
	if got := visibleNames(s); got != "brainstem,getvect,conductor" { // conductor: project brainstem
		t.Fatalf("live regex: %q", got)
	}
	if !strings.Contains(s.promptLine(100), "(regex)") {
		t.Fatalf("reading not shown: %q", s.promptLine(100))
	}
	press(s, "enter")
	if s.Mode() != ModeNormal || visibleNames(s) != "brainstem,getvect,conductor" {
		t.Fatal("enter keeps the filter")
	}

	press(s, "esc") // clears the filter, does not pop
	if crumbs(s) != "twoup > fleet" || visibleNames(s) != "brainstem,eye-lead,getvect,conductor,weather,skein" {
		t.Fatalf("esc clears first: %q %q", crumbs(s), visibleNames(s))
	}

	// A hostile name that is not a valid regex: the literal fallback.
	rows := append(sessionsCopy(), sessions[0])
	rows[len(rows)-1].Key, rows[len(rows)-1].Cells = "x", []string{"a(b[", "fox", "p", "idle", "", ""}
	tableOf(s.Top()).SetRows(rows)
	press(s, "/")
	typeText(s, "A(B[")
	if got := visibleNames(s); got != "a(b[" {
		t.Fatalf("literal fallback: %q", got)
	}
	if !strings.Contains(s.promptLine(100), "literal") {
		t.Fatalf("reading: %q", s.promptLine(100))
	}
	press(s, "esc") // esc while typing clears
	if visibleNames(s) == "a(b[" {
		t.Fatal("esc in the filter line did not clear")
	}

	press(s, "/")
	typeText(s, "!idle|done")
	press(s, "enter")
	if got := visibleNames(s); got != "brainstem,getvect,conductor" {
		t.Fatalf("inverse: %q", got)
	}
	if !strings.Contains(s.promptLine(100), "inverse regex") {
		t.Fatalf("reading: %q", s.promptLine(100))
	}

	// The filter matches session, host, project and state, not ctx or age.
	press(s, "esc", "/")
	typeText(s, "41%")
	if got := visibleNames(s); got != "" {
		t.Fatalf("ctx column matched: %q", got)
	}
	press(s, "enter")

	press(s, "esc", "esc") // clear, then pop
	if crumbs(s) != "twoup" {
		t.Fatalf("clear then pop: %q", crumbs(s))
	}
}

func sessionsCopy() []tableRow { return append([]tableRow(nil), sessions...) }

func TestFilterOnNonTable(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	press(s, "/") // the stub root is neither a table nor filterable
	if s.Mode() != ModeNormal {
		t.Fatal("/ opened a filter on a view that takes none")
	}
	typeCmd(s, "events")
	press(s, "/")
	typeText(s, "bus")
	v := s.Top().(*filterStub)
	if v.filter.Text() != "bus" || !v.filter.Regex() {
		t.Fatalf("mirror filter: %+v", v.filter)
	}
}

// ---- sorts and host digits through the shell ----

func TestShiftSortsThroughShell(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "fleet")
	press(s, "shift+S")
	if got := visibleNames(s); got != "getvect,skein,eye-lead,weather,brainstem,conductor" {
		t.Fatalf("shift+S: %q", got)
	}
	press(s, "shift+S")
	if got := visibleNames(s); got != "brainstem,conductor,eye-lead,weather,skein,getvect" {
		t.Fatalf("shift+S again: %q", got)
	}
	press(s, "shift+Z") // no such column: nothing, silently
	if s.Message() != "" {
		t.Fatalf("unlisted key said %q", s.Message())
	}
}

func TestHostDigits(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "fleet")
	press(s, "1")
	if got := visibleNames(s); got != "brainstem,conductor" {
		t.Fatalf("1 = fabric: %q", got)
	}
	press(s, "2")
	if got := visibleNames(s); got != "getvect,skein" {
		t.Fatalf("2 = tulip-box: %q", got)
	}
	press(s, "7")
	if s.Message() != "no favourite host 7" || visibleNames(s) != "getvect,skein" {
		t.Fatalf("7: %q %q", s.Message(), visibleNames(s))
	}
	press(s, "0")
	if got := visibleNames(s); got != "brainstem,eye-lead,getvect,conductor,weather,skein" {
		t.Fatalf("0 = all: %q", got)
	}

	// In :asks the digits answer instead.
	typeCmd(s, "asks")
	press(s, "3")
	if len(w.log) != 1 || w.log[0] != "answer 3" {
		t.Fatalf("asks digit: %q", w.log)
	}
	if got := visibleNames(s); got != "brainstem,eye-lead,getvect,conductor,weather,skein" {
		t.Fatalf("asks digit filtered hosts: %q", got)
	}
}

// ---- dispatch ----

func TestDispatchFromKeysOnly(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "fleet")
	press(s, "w", "d", "q", "Q", "z")
	if strings.Join(w.log, ",") != "watch,detail" {
		t.Fatalf("log %q", w.log)
	}
	if s.Message() != "" || s.Quit() {
		t.Fatalf("an unlisted key said something or quit: %q", s.Message())
	}
	press(s, "s")
	if s.Message() != "send: read-only build" {
		t.Fatalf("needs: %q", s.Message())
	}
	press(s, "down")
	if s.Message() != "" {
		t.Fatal("the next key did not clear the message")
	}
}

func TestKeysViewListsExactlyTheKeys(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "fleet")
	press(s, "?")
	if s.Top().Crumb() != "keys" {
		t.Fatalf("? did not open the keys: %q", crumbs(s))
	}
	body := s.Top().View(100, 60)
	for _, want := range []string{"enter", "focus", "send", "(read-only build)", "shift+S", "sort by State", "  1" + strings.Repeat(" ", 10) + "fabric", "  :" + strings.Repeat(" ", 10) + "command", "ctrl+c"} {
		if !strings.Contains(body, want) {
			t.Errorf("keys view lacks %q:\n%s", want, body)
		}
	}
	if regexp.MustCompile(`(?m)^  q `).MatchString(body) {
		t.Errorf("q listed: %s", body)
	}
	press(s, "esc")
	if crumbs(s) != "twoup > fleet" {
		t.Fatalf("esc from keys: %q", crumbs(s))
	}
}

func TestGlobalsReserved(t *testing.T) {
	w := newWorld(t)
	bad := []Key{
		{Chord: "/", Label: "search", Do: func(Ctx) {}},
		{Chord: "?", Label: "x", Do: func(Ctx) {}},
		{Chord: "esc", Label: "x", Do: func(Ctx) {}},
		{Chord: ":", Label: "x", Do: func(Ctx) {}},
		{Chord: "ctrl+c", Label: "x", Do: func(Ctx) {}},
	}
	for _, k := range bad {
		if err := Validate(&stub{title: "bad", keys: []Key{k}}); err == nil {
			t.Errorf("a view bound the global %q", k.Chord)
		}
	}
	tabBad := []Key{
		{Chord: "shift+S", Label: "stop", Do: func(Ctx) {}},
		{Chord: "4", Label: "four", Do: func(Ctx) {}},
		{Chord: "j", Label: "jump", Do: func(Ctx) {}},
	}
	for _, k := range tabBad {
		v := &tabStub{stub{title: "bad", t: newSessionTable(t), keys: []Key{k}}}
		if err := Validate(v); err == nil {
			t.Errorf("a table view bound the reserved %q", k.Chord)
		}
	}
	if err := Validate(&stub{title: "dup", keys: []Key{{Chord: "w", Label: "a", Do: func(Ctx) {}}, {Chord: "w", Label: "b", Do: func(Ctx) {}}}}); err == nil {
		t.Error("a chord bound twice passed")
	}
	if err := Validate(&stub{title: "mute", keys: []Key{{Chord: "w", Label: "a"}}}); err == nil {
		t.Error("a key with neither Do nor Needs passed")
	}
	// The digits are free on a table without host digits (`:asks`).
	s := w.shell(t)
	typeCmd(s, "asks")
	if s.Top().Crumb() != "asks" {
		t.Fatalf("asks refused: %q", s.Message())
	}
	// The shell refuses to push a view that fails.
	s.Push(&stub{title: "bad", crumb: "bad", keys: bad[:1]})
	if s.Top().Crumb() == "bad" || !strings.Contains(s.Message(), "reserved") {
		t.Fatalf("pushed a bad view: %q", s.Message())
	}
}

func TestDataMessagesReachEveryView(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "runners")
	s.Handle("tick")
	for _, v := range s.Stack() {
		if got := v.(*stub).got; len(got) != 1 || got[0] != "tick" {
			t.Fatalf("%s got %v", v.Title(), got)
		}
	}
}

// ---- quit, through the Bubble Tea adapter ----

func teaKey(s string) tea.KeyMsg {
	switch s {
	case "ctrl+c":
		return tea.KeyMsg{Type: tea.KeyCtrlC}
	case "enter":
		return tea.KeyMsg{Type: tea.KeyEnter}
	case "esc":
		return tea.KeyMsg{Type: tea.KeyEsc}
	}
	return tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(s)}
}

func isQuit(cmd tea.Cmd) bool {
	if cmd == nil {
		return false
	}
	_, ok := cmd().(tea.QuitMsg)
	return ok
}

func TestQuit(t *testing.T) {
	w := newWorld(t)
	m := NewModel(w.shell(t))
	if _, cmd := m.Update(teaKey("q")); isQuit(cmd) || m.S.Quit() {
		t.Fatal("q quit")
	}
	m.Update(teaKey(":"))
	m.Update(teaKey("q"))
	if _, cmd := m.Update(teaKey("enter")); !isQuit(cmd) {
		t.Fatal(":q did not quit")
	}

	m = NewModel(w.shell(t))
	if _, cmd := m.Update(teaKey("ctrl+c")); !isQuit(cmd) {
		t.Fatal("ctrl-c did not quit")
	}
	m = NewModel(w.shell(t))
	m.Update(teaKey(":"))
	m.Update(teaKey("flee"))
	if _, cmd := m.Update(teaKey("ctrl+c")); !isQuit(cmd) {
		t.Fatal("ctrl-c in command mode did not quit")
	}
}

func TestChords(t *testing.T) {
	cases := []struct {
		k    tea.KeyMsg
		want string
	}{
		{tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("S")}, "shift+S"},
		{tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("w")}, "w"},
		{tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("ab")}, "a b"},
		{tea.KeyMsg{Type: tea.KeySpace}, "space"},
		{tea.KeyMsg{Type: tea.KeyEsc}, "esc"},
		{tea.KeyMsg{Type: tea.KeyTab}, "tab"},
		{tea.KeyMsg{Type: tea.KeyUp}, "up"},
		{tea.KeyMsg{Type: tea.KeyCtrlC}, "ctrl+c"},
		{tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("x"), Alt: true}, "alt+x"},
	}
	for _, c := range cases {
		if got := strings.Join(Chords(c.k), " "); got != c.want {
			t.Errorf("%v: %q, want %q", c.k, got, c.want)
		}
	}
}

func TestPasteFiresNoKeys(t *testing.T) {
	w := newWorld(t)
	m := NewModel(w.shell(t))
	m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(":fleet"), Paste: true})
	if m.S.Mode() != ModeNormal || len(m.S.Stack()) != 1 {
		t.Fatal("a paste fired keys")
	}
}

// ---- the skin ----

func TestMalformedSkinFallsBack(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, SkinFile)
	for _, body := range []string{`{"accent": "cyan",`, `{"accent": "#ff0000"}`, `{"nonsense": "red"}`, `[1,2]`, `{"key": {"fg": "blue", "blink": true}}`} {
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		skin, warn := LoadSkin(path, false)
		if !strings.Contains(warn, "skin.json is malformed") || !strings.Contains(warn, "using the default skin") {
			t.Fatalf("%s: warning %q", body, warn)
		}
		if skin.Style("accent") != DefaultSkin().Style("accent") {
			t.Fatalf("%s: not the default skin", body)
		}
	}

	// The warning is one status line, shown once, gone after 5 s.
	_, warn := LoadSkin(path, false)
	w := newWorld(t)
	s := w.shell(t, func(o *Options) { o.SkinWarning = warn })
	frame := s.Render(100, 30)
	if n := strings.Count(frame, "skin.json is malformed"); n != 1 {
		t.Fatalf("warning shown %d times:\n%s", n, frame)
	}
	lines := strings.Split(frame, "\n")
	if !strings.Contains(lines[len(lines)-1], "skin.json is malformed") {
		t.Fatalf("warning not in the status line: %q", lines[len(lines)-1])
	}
	w.now = w.now.Add(FlashFor + time.Second)
	if strings.Contains(s.Render(100, 30), "malformed") {
		t.Fatal("warning still shown after 5 s")
	}

	// A good skin is read; a missing one is the default, silently.
	if err := os.WriteFile(path, []byte(`{"accent": "bright-magenta", "selection": {"fg": "black", "bg": 6}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	skin, warn := LoadSkin(path, false)
	if warn != "" || skin.Style("accent").Fg != 13 || skin.Style("selection").Bg != 6 {
		t.Fatalf("good skin: %q %+v", warn, skin.Style("selection"))
	}
	if _, warn := LoadSkin(filepath.Join(dir, "absent.json"), false); warn != "" {
		t.Fatalf("missing skin warned: %q", warn)
	}
}

var sgrRE = regexp.MustCompile("\x1b\\[([0-9;]*)m")

// ansi16Only checks every SGR in a frame is a reset, bold, reverse or one of
// the 16 ANSI colours (decision 12).
func ansi16Only(t *testing.T, frame string) {
	t.Helper()
	for _, m := range sgrRE.FindAllStringSubmatch(frame, -1) {
		for _, p := range strings.Split(m[1], ";") {
			var n int
			fmt.Sscan(p, &n)
			ok := n == 0 || n == 1 || n == 7 || (n >= 30 && n <= 37) || (n >= 90 && n <= 97) || (n >= 40 && n <= 47) || (n >= 100 && n <= 107)
			if !ok {
				t.Fatalf("SGR %q is not ANSI 16", m[0])
			}
		}
	}
}

func TestDefaultSkinIsANSI16AndNoColor(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	typeCmd(s, "fleet")
	frame := s.Render(120, 30)
	if !sgrRE.MatchString(frame) {
		t.Fatal("the default skin painted nothing")
	}
	ansi16Only(t, frame)

	nc := DefaultSkin().NoColor()
	s = w.shell(t, func(o *Options) { o.Skin = &nc })
	typeCmd(s, "fleet")
	for _, m := range sgrRE.FindAllStringSubmatch(s.Render(120, 30), -1) {
		for _, p := range strings.Split(m[1], ";") {
			if p != "0" && p != "1" && p != "7" {
				t.Fatalf("NO_COLOR frame has colour %q", m[0])
			}
		}
	}
}

func TestLoadSkinNoColor(t *testing.T) {
	skin, _ := LoadSkin(filepath.Join(t.TempDir(), SkinFile), true)
	if got := skin.Paint("accent", "x"); got != "x" {
		t.Fatalf("NO_COLOR accent painted %q", got)
	}
	if got := skin.Paint("selection", "x"); got != "\x1b[7mx\x1b[0m" {
		t.Fatalf("NO_COLOR selection %q", got)
	}
}

func TestEnterOnHalfACommand(t *testing.T) {
	s := newWorld(t).shell(t)
	typeCmd(s, "fl")
	if crumbs(s) != "twoup" || s.Message() != "unknown command: fl (did you mean fleet?)" || len(s.History()) != 0 {
		t.Fatalf("%q, %q, history %q", crumbs(s), s.Message(), s.History())
	}
}
