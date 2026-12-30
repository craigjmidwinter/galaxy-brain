package shell

// Story EC-06c: actions, help groups, the root's Screener, the painter.

import (
	"errors"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
	"github.com/charmbracelet/x/ansi"
)

func TestAction(t *testing.T) {
	w := newWorld(t)
	var got []string
	w.reg.RegisterAction("focus", []string{"fo"}, func(c Ctx, arg string) error {
		if arg != "brainstem" {
			return errors.New("no session")
		}
		got = append(got, arg)
		c.Flash("focused " + arg)
		return nil
	}, func(string) []string { return []string{"brainstem"} })
	s := w.shell(t)
	typeCmd(s, "runners")
	typeCmd(s, "focus brainstem")
	if len(got) != 1 || crumbs(s) != "twoup > runners" || s.Message() != "focused brainstem" {
		t.Fatalf("got %v, %q, %q", got, crumbs(s), s.Message())
	}
	typeCmd(s, "fo nobody")
	if len(got) != 1 || crumbs(s) != "twoup > runners" || s.Message() != "fo: no session" {
		t.Fatalf("got %v, %q, %q", got, crumbs(s), s.Message())
	}
	if h := strings.Join(s.History(), ","); h != "runners,focus brainstem" {
		t.Fatalf("history %q", h)
	}
	press(s, ":", "f", "o", "c", "tab", "space", "b", "tab")
	if s.Input() != "focus brainstem" {
		t.Fatalf("completion: %q", s.Input())
	}
}

// An action may go to the root; only its own line is remembered.
func TestActionJump(t *testing.T) {
	w := newWorld(t)
	w.reg.RegisterAction("focus", nil, func(c Ctx, _ string) error {
		c.Jump("twoup")
		return nil
	})
	s := w.shell(t)
	typeCmd(s, "runners")
	s.Jump("focus x")
	if crumbs(s) != "twoup" {
		t.Fatalf("%q", crumbs(s))
	}
	typeCmd(s, "events")
	if h := strings.Join(s.History(), ","); h != "runners,focus x,events" {
		t.Fatalf("history %q", h)
	}
}

func TestActionNotRoot(t *testing.T) {
	reg := NewRegistry()
	reg.RegisterAction("twoup", nil, func(Ctx, string) error { return nil })
	if _, err := New(Options{Registry: reg}); err == nil {
		t.Fatal("an action was taken for the root")
	}
}

func TestHelpGroup(t *testing.T) {
	w := newWorld(t)
	hit := 0
	keys := []Key{{Chord: "enter", Label: "watch", Do: w.logKey("watch")}}
	for _, c := range []Chord{"a", "b", "c"} {
		keys = append(keys, Key{Chord: c, Label: "read-only: moves focus", Group: "printable keys",
			Do: func(Ctx) { hit++ }})
	}
	keys = append(keys, Key{Chord: "y", Label: "copy", Needs: "no", Group: "clip"},
		Key{Chord: "z", Label: "copy", Needs: "no", Group: "clip"})
	s := w.shell(t)
	s.Push(&stub{title: "v", crumb: "v", keys: keys})
	head := strings.Join(strings.Split(ansi.Strip(s.Render(160, 48)), "\n")[:3], "\n")
	if !strings.Contains(head, "<enter> watch") {
		t.Fatalf("header:\n%s", head)
	}
	for _, chip := range []string{"<a>", "<b>", "<c>", "<y>", "<z>"} {
		if strings.Contains(head, chip) {
			t.Fatalf("a grouped key has a chip %s:\n%s", chip, head)
		}
	}
	press(s, "b")
	if hit != 1 {
		t.Fatal("a grouped key did nothing")
	}
	press(s, "?")
	want := "V\n" +
		"  enter      watch\n" +
		"  printable keys  read-only: moves focus\n" +
		"  clip       copy (no)\n" +
		"\n"
	if got := s.Top().View(80, 40); !strings.HasPrefix(got, want) {
		t.Fatalf("?:\n%s", got)
	}
}

// smallRoot is a root that says when the terminal is too small for it.
type smallRoot struct {
	stub
}

func (v *smallRoot) Screen(w, h int) (string, bool) { return "eye needs 40x10", w < 40 || h < 10 }

func TestRootScreenUnderPushedViews(t *testing.T) {
	reg := NewRegistry()
	reg.Register("twoup", nil, func(string) (View, error) {
		return &smallRoot{stub{title: "two-up", crumb: "twoup"}}, nil
	})
	s, err := New(Options{Registry: reg})
	if err != nil {
		t.Fatal(err)
	}
	press(s, "?")
	for _, sz := range [][2]int{{39, 24}, {80, 9}, {15, 5}} {
		if got := s.Render(sz[0], sz[1]); got != table.Truncate("eye needs 40x10", sz[0]) {
			t.Fatalf("%v: %q", sz, got)
		}
	}
	if got := s.Render(80, 24); strings.Contains(got, "eye needs") || !strings.Contains(got, "GLOBAL") {
		t.Fatalf("?:\n%s", got)
	}
	// The top view's own screen still wins.
	s.Push(&hookStub{stub: stub{title: "v", crumb: "v"}, screen: "mine", useFull: true})
	if got := s.Render(39, 24); got != "mine" {
		t.Fatalf("%q", got)
	}
}

func TestPainter(t *testing.T) {
	skin, err := ParseSkin([]byte(`{"accent": "magenta"}`))
	if err != nil {
		t.Fatal(err)
	}
	want := skin.Paint("accent", "x")
	w := newWorld(t)
	var made, pushed table.Painter
	w.reg.RegisterEnv("painted", []string{"p"}, func(env Env, arg string) (View, error) {
		made = env.Painter
		return &stub{title: "painted", crumb: "painted", keys: []Key{{Chord: "d", Label: "detail",
			Do: func(c Ctx) { pushed = PainterOf(c) }}}}, nil
	})
	s := w.shell(t, func(o *Options) { o.Skin = &skin })
	typeCmd(s, "p")
	press(s, "d")
	for _, p := range []table.Painter{made, pushed} {
		if p == nil || p.Paint("accent", "x") != want {
			t.Fatalf("not the user's painter: %#v", p)
		}
	}
	if PainterOf(nil) != nil {
		t.Fatal("PainterOf(nil)")
	}
}
