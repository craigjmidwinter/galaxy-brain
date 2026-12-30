package shell

import (
	"fmt"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

type scrollStub struct {
	stub
	s     Scroll
	lines []string
}

func (v *scrollStub) Keys() []Key          { return v.s.Keys() }
func (v *scrollStub) View(w, h int) string { return v.s.View(v.lines, w, h, table.Plain{}) }

func TestScroll(t *testing.T) {
	s := newWorld(t).shell(t)
	v := &scrollStub{stub: stub{title: "v", crumb: "v"}}
	for i := range 40 {
		v.lines = append(v.lines, fmt.Sprintf("line-%02d", i))
	}
	s.Push(v)
	frame := func() string { return strings.Join(screenLines(s, 100, 24), "\n") }
	seen := frame()
	if !strings.Contains(seen, "line-00") || !strings.Contains(seen, " more lines") || strings.Contains(seen, "line-39") {
		t.Fatal(seen)
	}
	for range 40 {
		press(s, "down")
		seen += frame()
	}
	for _, l := range v.lines {
		if !strings.Contains(seen, l) {
			t.Errorf("%s is never drawn", l)
		}
	}
	if s.Message() != "already at the end" {
		t.Errorf("at the end: %q", s.Message())
	}
	if f := frame(); !strings.Contains(f, "line-39") || strings.Contains(f, "more lines") {
		t.Fatal(f)
	}
	for range 5 {
		press(s, "pgup")
		frame()
	}
	if f := frame(); !strings.Contains(f, "line-00") || s.Message() != "already at the top" {
		t.Fatalf("%q\n%s", s.Message(), f)
	}
	if f := strings.Join(screenLines(s, 100, 60), "\n"); strings.Contains(f, "more lines") || !strings.Contains(f, "line-39") {
		t.Fatalf("grown:\n%s", f)
	}
}
