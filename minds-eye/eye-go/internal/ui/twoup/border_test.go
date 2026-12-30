package twoup

// RO-20: the borders wear the skin's pane roles.

import (
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

func TestBorderRoles(t *testing.T) {
	custom, err := shell.ParseSkin([]byte(`{"pane.work":"green","pane.watch":"magenta","pane.focus":"red"}`))
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		name        string
		skin        shell.Skin
		focus       Place
		work, watch string
	}{
		{"default, work focused", shell.DefaultSkin(), Work, "accent", "dim"},
		{"default, watch focused", shell.DefaultSkin(), Watch, "dim", "accent"},
		{"custom, work focused", custom, Work, "pane.focus", "pane.watch"},
		{"custom, watch focused", custom, Watch, "pane.work", "pane.focus"},
	} {
		v := &View{paint: c.skin, focus: c.focus}
		if work, watch := v.borderRole(Work), v.borderRole(Watch); work != c.work || watch != c.watch {
			t.Errorf("%s: borders %q and %q, want %q and %q", c.name, work, watch, c.work, c.watch)
		}
	}
}

// TestBorderColourReachesTheFrame: a custom role colour is in the drawn border.
func TestBorderColourReachesTheFrame(t *testing.T) {
	skin, err := shell.ParseSkin([]byte(`{"pane.work":"green","pane.watch":"magenta","pane.focus":"red"}`))
	if err != nil {
		t.Fatal(err)
	}
	r := open(t, Options{Painter: skin}).load()
	for _, want := range []struct{ role, border string }{
		{"the focused side", skin.Paint("pane.focus", "│")},
		{"the other side", skin.Paint("pane.watch", "│")},
	} {
		if frame := r.v.View(160, 40); !strings.Contains(frame, want.border) {
			t.Errorf("no %q border on %s:\n%q", want.border, want.role, frame)
		}
	}
}

// The panel with the keyboard has a mark in its border, once, whatever the colours.
func TestFocusMarkFollowsTheKeyboard(t *testing.T) {
	r := open(t, Options{}).load()
	r.selectRow("fabric/daisy")
	r.keys("w")
	for _, size := range [][2]int{{58, 20}, {80, 24}, {160, 48}} {
		r.s.Resize(size[0], size[1])
		for _, want := range []string{"┌► session list ─", "┌► ◉ watching daisy"} {
			if f := r.frame(); !strings.Contains(f, want) || strings.Count(f, "┌►") != 1 {
				t.Errorf("%v: no %q, or not once:\n%s", size, want, f)
			}
			r.keys("tab")
		}
	}
}
