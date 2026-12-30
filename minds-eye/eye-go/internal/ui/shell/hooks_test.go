package shell

import (
	"fmt"
	"strings"
	"testing"
)

// hookStub is a stub with all three optional interfaces.
type hookStub struct {
	stub
	head, screen     string
	useHead, useFull bool
	notes            []string
}

func (v *hookStub) Headline(w, h int) (string, bool) { return v.head, v.useHead }
func (v *hookStub) Screen(w, h int) (string, bool)   { return v.screen, v.useFull }
func (v *hookStub) HelpNotes() []string              { return v.notes }

var hookSizes = [][2]int{{160, 48}, {80, 24}, {58, 20}, {15, 5}}

// A view without the hooks, and one whose hooks decline, draw the same.
func TestNoHooksUnchanged(t *testing.T) {
	plain := newWorld(t).shell(t)
	plain.Push(&stub{title: "v", crumb: "v"})
	hooked := newWorld(t).shell(t)
	hooked.Push(&hookStub{stub: stub{title: "v", crumb: "v"}, head: "no", screen: "no"})
	for _, keys := range []Chord{"", "?"} {
		if keys != "" {
			press(plain, keys)
			press(hooked, keys)
		}
		for _, sz := range hookSizes {
			if a, b := plain.Render(sz[0], sz[1]), hooked.Render(sz[0], sz[1]); a != b {
				t.Fatalf("%v %q:\n%s\n---\n%s", sz, keys, a, b)
			}
		}
	}
}

func TestHeadline(t *testing.T) {
	for _, sz := range hookSizes[:3] {
		w, h := sz[0], sz[1]
		s := newWorld(t).shell(t)
		v := &hookStub{stub: stub{title: "v", crumb: "v"}}
		s.Push(v)
		before := strings.Split(s.Render(w, h), "\n")
		v.head, v.useHead = "\x1b[7mtab\x1b[0m bar", true
		after := strings.Split(s.Render(w, h), "\n")
		if after[0] != v.head || len(after) != len(before) {
			t.Fatalf("%v: %q, %d lines of %d", sz, after[0], len(after), len(before))
		}
		if strings.Join(after[1:], "\n") != strings.Join(before[1:], "\n") {
			t.Fatalf("%v: more than the first line changed", sz)
		}
	}
}

func TestHeadlineSanitisedAndCut(t *testing.T) {
	for in, want := range map[string]string{
		"a\nb\x1b]0;t\x07c\x1b[2J":   "a?b?]0;t?c?[2J",
		"é\x1b[1mé\x07":              "é\x1b[1mé?\x1b[0m",
		strings.Repeat("x", 30):      strings.Repeat("x", 19) + "…",
		"\x1b[7m\u009bok\x1b[m":      "\x1b[7m?ok\x1b[m",
		"\x1b[7m" + "open, unclosed": "\x1b[7mopen, unclosed\x1b[0m",
	} {
		if got := fitLine(in, 20); got != want {
			t.Errorf("fitLine(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestScreen(t *testing.T) {
	for _, sz := range hookSizes {
		s := newWorld(t).shell(t)
		s.Push(&hookStub{stub: stub{title: "v", crumb: "v"}, screen: "eye needs 40x10", useFull: true,
			head: "no", useHead: true})
		if got := s.Render(sz[0], sz[1]); got != "eye needs 40x10" {
			t.Fatalf("%v: %q", sz, got)
		}
		typeCmd(s, "q")
		if !s.Quit() {
			t.Fatalf("%v: :q did not quit", sz)
		}
	}
	if got := fitScreen("a\x07\nb\nc", 10, 2); got != "a?\nb" {
		t.Fatalf("fitScreen: %q", got)
	}
	s := newWorld(t).shell(t)
	s.Push(&hookStub{screen: "x", useFull: true, stub: stub{title: "v", crumb: "v"}})
	press(s, "ctrl+c")
	if !s.Quit() {
		t.Fatal("ctrl+c did not quit")
	}
}

// Only the view on top is asked.
func TestHooksTopOnly(t *testing.T) {
	s := newWorld(t).shell(t)
	s.Push(&hookStub{stub: stub{title: "v", crumb: "v"}, head: "HEAD", useHead: true, screen: "FULL", useFull: true})
	s.Push(&stub{title: "over", crumb: "over"})
	if f := s.Render(80, 24); strings.Contains(f, "HEAD") || strings.Contains(f, "FULL") {
		t.Fatalf("a covered view was asked:\n%s", f)
	}
}

func TestHelpNotes(t *testing.T) {
	var keys []Key
	for i := 0; i < 40; i++ {
		keys = append(keys, Key{Chord: fmt.Sprintf("alt+%d", i), Label: "k", Needs: "no"})
	}
	for _, h := range []int{60, 12} {
		s := newWorld(t).shell(t)
		s.Push(&hookStub{stub: stub{title: "v", crumb: "v", keys: keys}, notes: []string{"first\x1bnote", "second note"}})
		press(s, "?")
		lines := strings.Split(s.Top().View(80, h), "\n")
		if len(lines) > h || lines[len(lines)-2] != "first?note" || lines[len(lines)-1] != "second note" {
			t.Fatalf("h=%d: %d lines:\n%s", h, len(lines), strings.Join(lines, "\n"))
		}
	}
}
