package shell

import (
	"fmt"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
	"github.com/charmbracelet/x/ansi"
)

func screenLines(s *Shell, w, h int) []string {
	return strings.Split(ansi.Strip(s.Render(w, h)), "\n")
}

func TestHeaderPutsTheMainKeysFirst(t *testing.T) {
	s := newWorld(t).shell(t)
	typeCmd(s, "fleet")
	head := strings.Join(screenLines(s, 80, 24)[:3], "\n")
	for _, want := range []string{"<enter> focus", "<w> watch", "<esc> back", "</> filter", "<:> cmd", "<?> more"} {
		if !strings.Contains(head, want) {
			t.Errorf("no %s in:\n%s", want, head)
		}
	}
	for w := 40; w <= 170; w++ {
		for i, l := range screenLines(s, w, 30)[:3] {
			if table.Width(l) > w {
				t.Fatalf("width %d, line %d: %d cells: %q", w, i, table.Width(l), l)
			}
		}
	}
}

func TestHintOrder(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	s.Push(&stub{title: "v", crumb: "v", keys: []Key{
		{Chord: "a", Label: "third", Do: w.logKey("a")},
		{Chord: "b", Label: "second", Do: w.logKey("b"), Hint: 2},
		{Chord: "c", Label: "hidden", Do: w.logKey("c"), Hint: -1},
		{Chord: "d", Label: "first", Do: w.logKey("d"), Hint: 1},
	}})
	head := screenLines(s, 160, 48)[:3]
	for i, want := range []string{"<d> first", "<b> second", "<a> third"} {
		if !strings.Contains(head[i], want) {
			t.Errorf("row %d has no %s: %q", i, want, head[i])
		}
	}
	if all := strings.Join(head, "\n"); strings.Contains(all, "<c>") || !strings.Contains(all, "<?> more") {
		t.Errorf("the hidden key:\n%s", all)
	}
	press(s, "?")
	if body := s.Top().View(100, 60); !strings.Contains(body, "  c          hidden") {
		t.Errorf("? lacks the hidden key:\n%s", body)
	}
}

// Under SmallHeight the header has no chips, so the prompt line has them, until it is needed.
func TestSmallTerminalHints(t *testing.T) {
	s := newWorld(t).shell(t)
	typeCmd(s, "fleet")
	prompt := func() string { l := screenLines(s, 58, 20); return l[len(l)-2] }
	if got := prompt(); !strings.Contains(got, "enter focus") || !strings.Contains(got, "esc back") || table.Width(got) > 58 {
		t.Fatalf("hints: %q", got)
	}
	press(s, "/")
	typeText(s, "a")
	press(s, "enter")
	if got := prompt(); !strings.HasPrefix(got, "/a") || strings.Contains(got, "enter focus") {
		t.Fatalf("filter: %q", got)
	}
}

func TestCommandNamesShowAsTyped(t *testing.T) {
	s := newWorld(t).shell(t)
	prompt := func() string { l := screenLines(s, 100, 30); return l[len(l)-2] }
	press(s, ":")
	if got := prompt(); !strings.Contains(got, "asks") || !strings.Contains(got, "fleet") || !strings.Contains(got, "quit") {
		t.Fatalf(": %q", got)
	}
	typeText(s, "ru")
	if got := prompt(); !strings.Contains(got, "runners") || strings.Contains(got, "fleet") {
		t.Fatalf(":ru %q", got)
	}
	typeText(s, "n x")
	if got := prompt(); strings.Contains(got, "runners") {
		t.Fatalf("an argument still suggests: %q", got)
	}
}

func TestHelpPages(t *testing.T) {
	w := newWorld(t)
	var keys []Key
	for i := range 60 {
		keys = append(keys, Key{Chord: fmt.Sprintf("alt+%d", i), Label: fmt.Sprintf("does-%d-", i), Do: w.logKey("k")})
	}
	for _, sz := range [][2]int{{160, 48}, {100, 30}, {80, 24}, {58, 20}, {40, 10}} {
		s := w.shell(t)
		s.Push(&hookStub{stub: stub{title: "v", crumb: "v", keys: keys}, notes: []string{"the note"}})
		press(s, "?")
		var all strings.Builder
		first := ""
		for n := 0; ; n++ {
			if n > 60 {
				t.Fatalf("%v: no last page", sz)
			}
			lines := screenLines(s, sz[0], sz[1])
			if len(lines) != sz[1] {
				t.Fatalf("%v page %d: %d lines", sz, n+1, len(lines))
			}
			for _, l := range lines {
				if table.Width(l) > sz[0] {
					t.Fatalf("%v page %d: %d cells: %q", sz, n+1, table.Width(l), l)
				}
			}
			frame := strings.Join(lines, "\n")
			if n == 0 {
				first = frame
			}
			if !strings.Contains(frame, "the note") {
				t.Fatalf("%v page %d: no note:\n%s", sz, n+1, frame)
			}
			all.WriteString(frame)
			press(s, "down")
			if s.Message() != "" || s.Top().(*keysView).pages == 1 {
				break
			}
		}
		for i := range keys {
			if want := fmt.Sprintf("does-%d-", i); !strings.Contains(all.String(), want) {
				t.Errorf("%v: no page has %s", sz, want)
			}
		}
		if !strings.Contains(all.String(), "quit, also :q") {
			t.Errorf("%v: no page has the global keys", sz)
		}
		if pages := s.Top().(*keysView).pages; pages > 1 {
			for range pages {
				press(s, "up")
			}
			if !strings.Contains(s.Message(), "first page") {
				t.Errorf("%v: up at the start says %q", sz, s.Message())
			}
			s.Flash("")
			if got := strings.Join(screenLines(s, sz[0], sz[1]), "\n"); got != first {
				t.Errorf("%v: page 1 changed:\n%s\n---\n%s", sz, first, got)
			}
		}
		press(s, "down", "esc")
		if got := crumbs(s); got != "twoup > v" {
			t.Errorf("%v: esc left %q", sz, got)
		}
	}
}

func TestWrapHang(t *testing.T) {
	line := "  w          one two three four"
	for w, want := range map[int]string{
		31: line,
		28: "  w          one two three\n             four", // under the text
		22: "  w          one two\n    three four",          // the text starts past the middle
	} {
		if got := strings.Join(wrapHang(line, w), "\n"); got != want {
			t.Errorf("w=%d:\n%s\nwant\n%s", w, got, want)
		}
	}
	for w := 1; w < 60; w++ {
		for _, l := range wrapHang("  printable keys  read-only: moves focus averyveryverylongwordindeed (why)", w) {
			if table.Width(l) > w {
				t.Fatalf("w=%d: %q", w, l)
			}
		}
	}
}

// A filtered table says how many of its rows are left; no filter, no count.
func TestFilterLineCounts(t *testing.T) {
	s := newWorld(t).shell(t)
	typeCmd(s, "fleet")
	line := func(w int) string { return ansi.Strip(s.promptLine(w)) }
	press(s, "/")
	if got := line(100); strings.Contains(got, " of ") {
		t.Fatalf("a count with nothing typed: %q", got)
	}
	typeText(s, "^(brain|getv)")
	press(s, "enter")
	if got := line(100); !strings.HasSuffix(got, "3 of 6 (regex)") {
		t.Fatalf("kept: %q", got)
	}
	press(s, "esc")
	if got := line(100); got != "" {
		t.Fatalf("cleared: %q", got)
	}
	press(s, "/")
	typeText(s, "zz(")
	for w := 20; w <= 120; w++ {
		if got := line(w); table.Width(got) > w || !strings.Contains(got, "0 of 6") {
			t.Fatalf("width %d: %q", w, got)
		}
	}
}

// A picked host hides rows, so the line says so, and says which key shows them again.
func TestPickedHostIsSaid(t *testing.T) {
	s := newWorld(t).shell(t)
	typeCmd(s, "fleet")
	line := func(w int) string { return ansi.Strip(s.promptLine(w)) }
	press(s, "1")
	if got, want := line(80), "only host fabric · 2 of 6 · 0 shows all hosts"; got != want {
		t.Fatalf("%q, want %q", got, want)
	}
	for w := 24; w <= 80; w++ {
		if got := line(w); table.Width(got) > w || !strings.Contains(got, "2 of 6") || !strings.Contains(got, "all hosts") {
			t.Fatalf("width %d: %q", w, got)
		}
	}
	press(s, "/")
	typeText(s, "cond")
	press(s, "enter")
	if got := line(80); !strings.HasPrefix(got, "/cond  on host fabric ") || !strings.HasSuffix(got, "1 of 6 (regex)") {
		t.Fatalf("with a filter: %q", got)
	}
	press(s, "esc")
	if got := line(80); !strings.HasPrefix(got, "only host fabric ") {
		t.Fatalf("esc clears the filter, not the host: %q", got)
	}
	press(s, "0")
	if got := line(80); got != "" {
		t.Fatalf("0: %q", got)
	}
}

// The view shown now stands out from the way back, and the line's text is the stack's.
func TestCurrentCrumbStandsOut(t *testing.T) {
	s := newWorld(t).shell(t)
	if got, want := s.crumbs(80), s.skin.Paint("crumb", "twoup"); got != want {
		t.Fatalf("the root alone: %q, want %q", got, want)
	}
	typeCmd(s, "fleet")
	press(s, "?")
	want := s.skin.Paint("dim", "twoup > fleet > ") + s.skin.Paint("crumb", "keys")
	if got := s.crumbs(80); got != want {
		t.Fatalf("%q, want %q", got, want)
	}
	s.Push(&stub{title: "v", crumb: "a-rather-long-session-name@tulip-box"})
	for w := 20; w <= 80; w++ {
		got := ansi.Strip(s.crumbs(w))
		if table.Width(got) > w || !strings.Contains(got, "> a-rather-long") {
			t.Fatalf("width %d: %q", w, got)
		}
	}
}

// While a list is filtered esc clears the filter, so nothing may say that it goes back.
func TestEscSaysWhatItDoes(t *testing.T) {
	s := newWorld(t).shell(t)
	typeCmd(s, "fleet")
	check := func(want, not string) {
		t.Helper()
		head := strings.Join(screenLines(s, 80, 24)[:3], "\n")
		if !strings.Contains(head, want) || strings.Contains(head, not) {
			t.Fatalf("want %q, not %q:\n%s", want, not, head)
		}
	}
	check("<esc> back", "clear filter")
	press(s, "/")
	typeText(s, "a")
	check("<esc> clear filter", "<esc> back")
	press(s, "enter")
	check("<esc> clear filter", "<esc> back")
	got := ansi.Strip(s.promptLine(58))
	if !strings.HasPrefix(got, "/a  esc clears ") || !strings.HasSuffix(got, "(regex)") || table.Width(got) > 58 {
		t.Fatalf("%q", got)
	}
	press(s, ":")
	check("<esc> cancel", "clear filter")
	press(s, "esc")
	check("<esc> clear filter", "<esc> back")
	press(s, "esc")
	check("<esc> back", "clear filter")
}

// Old data is said on the breadcrumb line at every width, and the header's ✓ goes.
func TestOldDataIsSaid(t *testing.T) {
	s := newWorld(t).shell(t)
	typeCmd(s, "fleet")
	if f := strings.Join(screenLines(s, 80, 20), "\n"); strings.Contains(f, "last read") {
		t.Fatalf("fresh:\n%s", f)
	}
	s.Handle(StatusMsg{Conn: "stemd fabric", Old: "last read 14s ago: fleet, asks"})
	for w := 40; w <= 160; w++ {
		lines := screenLines(s, w, 20)
		if table.Width(lines[1]) > w || !strings.Contains(lines[1], "14s ago") || !strings.Contains(lines[1], "fleet") {
			t.Fatalf("width %d: %q", w, lines[1])
		}
		if strings.Contains(lines[0], "✓") {
			t.Fatalf("width %d still says ✓: %q", w, lines[0])
		}
	}
}

// / and : are on the breadcrumb line when neither the header nor the prompt line has room for them.
func TestCrumbLineHoldsTheUnseenKeys(t *testing.T) {
	s := newWorld(t).shell(t)
	typeCmd(s, "fleet")
	line := func(w, h, n int) string { return strings.TrimRight(screenLines(s, w, h)[n], " ") }
	if got := line(58, 20, 1); !strings.HasPrefix(got, "twoup > fleet  ") || !strings.HasSuffix(got, "  : cmd") {
		t.Errorf("58x20: %q", got)
	}
	for _, c := range [][3]int{{80, 20, 1}, {80, 24, 3}} {
		if got := line(c[0], c[1], c[2]); got != "twoup > fleet" {
			t.Errorf("%v shows them already: %q", c, got)
		}
	}
	press(s, "/")
	typeText(s, "a")
	if got := line(58, 20, 1); got != "twoup > fleet" {
		t.Errorf("while typing: %q", got)
	}
	press(s, "enter")
	if got := line(58, 20, 1); !strings.HasSuffix(got, "  : cmd") || strings.Contains(got, "/ filter") {
		t.Errorf("filtered: %q", got)
	}
}

type countStub struct {
	tabStub
	hidden int
	read   bool
}

func (v *countStub) Count() (string, int, bool) { return "sessions", v.hidden, v.read }

// The breadcrumb line is a list's title: how many rows it shows, and what is hidden is never left out.
func TestListCount(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	v := &countStub{tabStub: tabStub{stub{title: "fleet", crumb: "fleet", keys: rowKeys(w), t: newSessionTable(t)}}, hidden: 1, read: true}
	s.Push(v)
	v.t.SetFavourites([]string{"fabric"})
	want := func(step, line string) {
		t.Helper()
		if got := screenLines(s, 58, 20)[1]; got != line {
			t.Errorf("%s:\n%q, want\n%q", step, got, line)
		}
	}
	rule := func(n int) string { return strings.Repeat("─", n) }
	want("all", "twoup > fleet  6 sessions · a: 1 hidden "+rule(12)+" : cmd")
	press(s, "1")
	want("one host", "twoup > fleet  2 of 6 · a: 1 hidden ───── / filter · : cmd")
	press(s, "0", "/")
	if l := screenLines(s, 58, 20)[1]; !strings.Contains(l, "6 sessions · 1 hidden ─") {
		t.Errorf("a is a letter now: %q", l)
	}
	press(s, "esc")
	v.read = false
	want("not read", "twoup > fleet "+rule(38)+" : cmd")
	v.read, v.hidden = true, 0
	s.Handle(StatusMsg{Old: "last read 14s ago: fleet, asks"})
	want("old", "twoup > fleet  6 sessions   last read 14s ago: fleet, asks")
	s.Handle(StatusMsg{})
	v.hidden = 1
	for n := 20; n <= 160; n++ {
		l := screenLines(s, n, 20)[1]
		if table.Width(l) > n || (strings.Contains(l, "6 sessions") && !strings.Contains(l, "1 hidden")) {
			t.Errorf("width %d: %q", n, l)
		}
	}
}

// While a command is typed the best match is written ahead, and after a space the names are listed.
func TestTheBestMatchIsWrittenAhead(t *testing.T) {
	w := newWorld(t)
	w.reg.Register("queue", nil, func(string) (View, error) { return &stub{title: "queue", crumb: "queue"}, nil })
	w.reg.RegisterAction("focus", nil, func(Ctx, string) error { return nil })
	s := w.shell(t)
	for _, c := range [][2]string{
		{"f", ":f█leet  tab: fleet · also focus"},
		{"fo", ":fo█cus  tab: focus"},
		{"q", ":q█uit  tab: quit · also queue"},
		{"watch", ":watch█  space, then a name"},
		{"watch ", ":watch █  brainstem  eye-lead  getvect  conductor  weather  skein"},
		{"watch b", ":watch b█rainstem  tab: brainstem"},
		{"zz", ":zz█"},
	} {
		press(s, ":")
		typeText(s, c[0])
		if got := ansi.Strip(s.promptLine(100)); got != c[1] {
			t.Errorf("%q: %q, want %q", c[0], got, c[1])
		}
		for n := 20; n <= 160; n++ {
			if got := s.promptLine(n); table.Width(ansi.Strip(got)) > n {
				t.Errorf("%q at %d: %q", c[0], n, got)
			}
		}
		press(s, "esc")
	}
	for _, take := range []Chord{"tab", "right"} {
		press(s, ":", "f", take)
		if s.Input() != "fleet" {
			t.Errorf("%s: %q", take, s.Input())
		}
		press(s, "esc")
	}
	press(s, ":", "right")
	if s.Input() != "" || s.Message() != "" {
		t.Errorf("right on an empty line: %q, %q", s.Input(), s.Message())
	}
}

// Tab again goes on to the next match and round; any other key ends that.
func TestTabGoesThroughTheMatches(t *testing.T) {
	w := newWorld(t)
	w.reg.RegisterAction("focus", nil, func(Ctx, string) error { return nil })
	s := w.shell(t)
	press(s, ":", "f", "tab")
	if got := ansi.Strip(s.promptLine(100)); got != ":fleet█  tab: focus" {
		t.Errorf("after one tab: %q", got)
	}
	for _, want := range []string{"focus", "fleet"} {
		press(s, "tab")
		if s.Input() != want {
			t.Errorf("tab: %q, want %q", s.Input(), want)
		}
	}
	press(s, "backspace", "tab")
	if s.Input() != "fleet" || s.following() != "" {
		t.Errorf("after an edit: %q, then %q", s.Input(), s.following())
	}
	press(s, "esc")

	w.reg.RegisterAction("wax", nil, func(Ctx, string) error { return nil })
	press(s, ":", "w", "tab") // watch takes a name
	if got := ansi.Strip(s.promptLine(100)); got != ":watch█  tab: wax · space, then a name" {
		t.Errorf("a command that takes a name: %q", got)
	}
	press(s, "esc")

	s.skin.noColor = true
	press(s, ":", "f")
	if got := ansi.Strip(s.promptLine(100)); got != ":f█  tab: fleet · also focus" {
		t.Errorf("without colour: %q", got)
	}
}

// A message is readable at every width, and only a pinned connection keeps its place beside a long one.
func TestMessageTakesTheStatusLine(t *testing.T) {
	w := newWorld(t)
	s := w.shell(t)
	const msg = "unknown command: fl (did you mean fleet?)"
	check := func(want map[int]string) {
		t.Helper()
		for n, text := range want {
			if got := ansi.Strip(s.statusLine(n)); got != text {
				t.Errorf("%d: %q, want %q", n, got, text)
			}
		}
	}
	typeCmd(s, "fl")
	check(map[int]string{
		58:  msg,
		80:  "stemd fabric ✓  │  " + msg,
		160: "stemd fabric ✓  │  14 sessions · 3 asks  │  " + msg,
	})
	const bad = "stemd: /api/fleet: 503 store-unreadable"
	s.Handle(StatusMsg{Conn: bad})
	check(map[int]string{58: msg, 80: msg, 160: bad + "  │  " + msg})
	w.now = w.now.Add(FlashFor + time.Second)
	check(map[int]string{58: bad})

	s.Flash(strings.Repeat("x", 100))
	check(map[int]string{58: strings.Repeat("x", 57) + "…"})
	s.Handle(StatusMsg{Conn: "preview", Counts: bad, Pinned: true})
	check(map[int]string{58: "preview  │  " + strings.Repeat("x", 45) + "…", 7: "preview"})
}

// The ask count says how to read them, but not on the asks themselves or when there are none.
func TestHeaderNamesTheAsksCommand(t *testing.T) {
	s := newWorld(t).shell(t)
	line := func() string { return screenLines(s, 80, 24)[2] }
	if got := line(); !strings.HasPrefix(got, "asks  3  type :asks ") {
		t.Fatalf("home: %q", got)
	}
	typeCmd(s, "asks")
	if got := line(); strings.Contains(got, "type :asks") {
		t.Fatalf("on :asks: %q", got)
	}
	s.Push(&stub{title: "one ask", crumb: "one"})
	if got := line(); strings.Contains(got, "type :asks") {
		t.Fatalf("on one of them: %q", got)
	}
	press(s, "esc", "esc")
	s.Handle(ContextMsg{Host: "fox", Stemd: "fabric", Healthy: true})
	if got := line(); strings.Contains(got, "type :asks") {
		t.Fatalf("no asks: %q", got)
	}
}

func TestAnAliasIsOffered(t *testing.T) {
	w := newWorld(t)
	w.reg.Register("pages", []string{"sheets"}, func(string) (View, error) { return &stub{title: "pages", crumb: "pages"}, nil })
	s := w.shell(t)
	press(s, ":")
	typeText(s, "sh")
	if got := ansi.Strip(s.promptLine(100)); got != ":sh█eets  tab: sheets" {
		t.Errorf("%q", got)
	}
	press(s, "tab", "enter")
	if crumbs(s) != "twoup > pages" {
		t.Errorf("%q", crumbs(s))
	}
	typeCmd(s, "sh")
	if got := s.Message(); got != "unknown command: sh (did you mean sheets?)" {
		t.Errorf("%q", got)
	}
}

type panelStub struct{ stub }

func (*panelStub) PanelNames() (work, watch string) { return "left", "right" }

// A view over home says which of its keys fill which panel, on the line home says it on.
func TestPanelLine(t *testing.T) {
	w := newWorld(t)
	w.reg.Register("panes", nil, func(string) (View, error) {
		return &panelStub{stub{title: "panes", crumb: "panes"}}, nil
	})
	s := w.shell(t, func(o *Options) { o.Root = "panes" })
	want := func(n int, text string) {
		t.Helper()
		if got := ansi.Strip(s.panelLine(n)); got != text {
			t.Errorf("%d: %q, want %q", n, got, text)
		}
	}
	keys := []Key{
		{Chord: "enter", Label: "focus", Help: "show in the left panel", Do: w.logKey("enter")},
		{Chord: "w", Label: "watch", Help: "show in the right panel", Do: w.logKey("w")},
	}
	want(80, "")
	list := &tabStub{stub{title: "v", crumb: "v", t: newSessionTable(t), keys: keys}}
	s.Push(list)
	const both = "LEFT panel: ↑↓ then enter · RIGHT panel: ↑↓ then w"
	want(50, both)
	want(49, "LEFT panel: ↑↓ then enter")
	want(20, "")
	if got := screenLines(s, 80, 24)[22]; got != both {
		t.Errorf("80x24: %q", got)
	}
	if got := screenLines(s, 80, 20)[18]; !strings.HasPrefix(got, "enter left panel · w right panel") {
		t.Errorf("80x20: %q", got)
	}
	list.t.SetRows(nil)
	want(80, "")
	s.Push(&stub{title: "d", crumb: "d", keys: keys})
	want(80, "LEFT panel: enter · RIGHT panel: w")
}

func TestHostDigitChips(t *testing.T) {
	s := newWorld(t).shell(t)
	typeCmd(s, "fleet")
	var got []string
	chips, _ := s.chips()
	for _, c := range chips {
		if c.key >= "0" && c.key <= "9" {
			got = append(got, c.key+" "+c.label)
		}
	}
	if text := strings.Join(got, "|"); text != "1 fabric|2 tulip-box|0 all hosts" {
		t.Errorf("%q", text)
	}
}

// movingPanels is a home whose panels are called what the test says.
type movingPanels struct {
	stub
	work, watch string
}

func (v *movingPanels) PanelNames() (work, watch string) { return v.work, v.watch }

func panelShell(t *testing.T, w *world) (*Shell, *movingPanels) {
	home := &movingPanels{stub: stub{title: "panes", crumb: "panes", keys: []Key{
		{Chord: "w", Label: "pick watch", Help: "pick for the right panel", Do: w.logKey("w")},
	}}, work: "left", watch: "right"}
	w.reg.Register("panes", nil, func(string) (View, error) { return home, nil })
	return w.shell(t, func(o *Options) { o.Root = "panes" }), home
}

// enter and w say which panel they fill, by the name it has now. Another key keeps its own word.
func TestChipsNameThePanel(t *testing.T) {
	w := newWorld(t)
	s, home := panelShell(t, w)
	head := func() string { return strings.Join(screenLines(s, 160, 48)[:3], "\n") }
	if got := head(); !strings.Contains(got, "<w> right panel") {
		t.Errorf("home:\n%s", got)
	}
	s.Push(&stub{title: "v", crumb: "v", keys: []Key{
		{Chord: "enter", Label: "focus", Help: "show in the left panel", Do: w.logKey("enter")},
		{Chord: "w", Label: "watch", Help: "show its session in the right panel", Do: w.logKey("w")},
		{Chord: "c", Label: "conductor", Help: "Conductor in the left panel", Do: w.logKey("c")},
	}})
	for _, n := range [][2]string{{"left", "right"}, {"top", "bottom"}, {"first", "second"}} {
		home.work, home.watch = n[0], n[1]
		for _, want := range []string{"<enter> " + n[0] + " panel", "<w> " + n[1] + " panel", "<c> conductor"} {
			if got := head(); !strings.Contains(got, want) {
				t.Errorf("no %s in:\n%s", want, got)
			}
		}
	}
}

// A key that does nothing in this build has no chip. `?` and the key itself say why.
func TestNoChipForAKeyThatDoesNothing(t *testing.T) {
	s := newWorld(t).shell(t)
	typeCmd(s, "fleet")
	head := strings.Join(screenLines(s, 160, 48)[:3], "\n")
	if strings.Contains(head, "<s>") || strings.Contains(head, "<t>") || !strings.Contains(head, "<?> more") {
		t.Errorf("header:\n%s", head)
	}
	press(s, "s")
	if s.Message() != "send: read-only build" {
		t.Errorf("s says %q", s.Message())
	}
	press(s, "?")
	if body := s.Top().View(100, 60); !strings.Contains(body, "send (read-only build)") {
		t.Errorf("?:\n%s", body)
	}
}

// However narrow the terminal, the way back is on it.
func TestTheWayBackKeepsItsChip(t *testing.T) {
	w := newWorld(t)
	s, home := panelShell(t, w)
	home.work, home.watch = "first", "second"
	s.Push(&stub{title: "v", crumb: "v", keys: []Key{
		{Chord: "enter", Label: "focus", Help: "show in the left panel", Do: w.logKey("enter")},
		{Chord: "w", Label: "watch", Help: "show in the right panel", Do: w.logKey("w")},
		{Chord: "up", Label: "scroll up", Do: w.logKey("up")},
	}})
	for n := 50; n <= 170; n++ {
		if head := strings.Join(screenLines(s, n, 30)[:3], "\n"); !strings.Contains(head, "<esc> back") || !strings.Contains(head, "<?>") {
			t.Errorf("%d wide:\n%s", n, head)
		}
		if l := screenLines(s, n, 20)[18]; !strings.Contains(l, "esc back") || table.Width(l) > n {
			t.Errorf("%d wide, small: %q", n, l)
		}
	}
}

// Asks that were never read are not "0 asks", and saying so moves nothing.
func TestUnreadAsksAreNotCounted(t *testing.T) {
	s := newWorld(t).shell(t)
	big, small := screenLines(s, 80, 24)[2], screenLines(s, 58, 20)[0]
	s.Handle(ContextMsg{Host: "fox", Stemd: "fabric", Healthy: true, AsksUnread: true})
	got := screenLines(s, 80, 24)[2]
	if !strings.HasPrefix(got, "asks  not read yet ") || got[headerLeft:] != big[headerLeft:] {
		t.Errorf("80x24: %q, was %q", got, big)
	}
	if got, want := screenLines(s, 58, 20)[0], strings.Replace(small, "3 asks", "asks ?", 1); got != want {
		t.Errorf("58x20: %q, want %q", got, want)
	}
}

// While he types the header has only the keys that work then, at the same height.
func TestHeaderWhileTyping(t *testing.T) {
	s := newWorld(t).shell(t)
	want := func(step, text string) {
		t.Helper()
		var got []string
		chips, _ := s.fitChips(80 - headerLeft)
		for _, c := range chips {
			got = append(got, c.key+" "+c.label)
		}
		if all := strings.Join(got, "|"); all != text {
			t.Errorf("%s: %q, want %q", step, all, text)
		}
		lines := screenLines(s, 80, 24)
		if len(lines) != 24 || !strings.HasPrefix(lines[3], "twoup") {
			t.Errorf("%s moved the screen:\n%s", step, strings.Join(lines, "\n"))
		}
	}
	press(s, ":")
	want(":", "esc cancel")
	press(s, "f")
	want(":f", "enter run|tab complete|esc cancel")
	if l := screenLines(s, 80, 20)[0]; !strings.HasSuffix(l, "  enter run · tab complete · esc cancel") {
		t.Errorf("80x20: %q", l)
	}
	if l := screenLines(s, 58, 20)[0]; !strings.HasSuffix(l, "  enter run · esc cancel") || table.Width(l) != 58 {
		t.Errorf("58x20: %q", l)
	}
	press(s, "tab")
	want("taken", "enter run|esc cancel")
	press(s, "enter", ":")
	want("with a history", "esc cancel|up earlier command")
	press(s, "up")
	want("up", "enter run|esc cancel|down later command")
	press(s, "esc", "/")
	want("/", "esc cancel")
	press(s, "a")
	want("/a", "enter keep filter|esc clear filter")
}
