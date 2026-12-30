package golden

import (
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// stub draws the lines it holds, padded or cut to h.
type stub struct {
	lines []string
	w, h  int
}

func (s *stub) Resize(w, h int) { s.w, s.h = w, h }

func (s *stub) Render(w, h int) string {
	out := make([]string, h)
	copy(out, s.lines)
	return strings.Join(out, "\n")
}

func scene() *stub {
	return &stub{lines: []string{
		"\x1b[1;36mfabric\x1b[0m · stemd ok",
		"NAME    STATE",
		"\x1b[7mskein   done    \x1b[0m",
		"\x1b[33m東京\x1b[0m    asking",
	}}
}

// recorder is a testing.TB that keeps what Assert reports.
type recorder struct {
	testing.TB
	msgs []string
}

func (r *recorder) Helper()           {}
func (r *recorder) Error(args ...any) { r.msgs = append(r.msgs, fmt.Sprint(args...)) }

func TestGoldenTypedFrame(t *testing.T) {
	s := scene()
	frame := Frame(s, 20, 5)
	if s.w != 20 || s.h != 5 {
		t.Fatalf("Resize got %dx%d", s.w, s.h)
	}
	// testdata/sample.txt is typed by hand, with its own letters and field order.
	Assert(t, "sample", frame)
}

func TestGoldenFrameShape(t *testing.T) {
	got := Frame(scene(), 20, 5)
	want := []string{
		"fabric · stemd ok", "NAME    STATE", "skein   done", "東京    asking", "",
		";;; attrs",
		"aaaaaa", "", "bbbbbbbbbbbbbbbb", "cccc", "",
		";;; styles",
		"a = bold fg:6", "b = reverse", "c = fg:3",
	}
	if !slices.Equal(got, want) {
		t.Fatalf("got %q", got)
	}
}

func TestGoldenColourKinds(t *testing.T) {
	got := Frame(&stub{lines: []string{"\x1b[94;41ma\x1b[0m\x1b[38;5;3mb\x1b[48;2;1;2;255mc"}}, 3, 1)
	want := []string{"abc", ";;; attrs", "abc", ";;; styles", "a = bg:1 fg:12", "b = fg:i3", "c = bg:#0102ff fg:i3"}
	if !slices.Equal(got, want) {
		t.Fatalf("got %q", got)
	}
}

func write(t *testing.T, lines ...string) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "f.txt")
	if err := os.WriteFile(p, []byte(strings.Join(lines, "\n")+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	return p
}

func TestGoldenOneCellOff(t *testing.T) {
	frame := Frame(scene(), 20, 5)
	path := write(t, frame...)
	if err := check(path, frame, false); err != nil {
		t.Fatal(err)
	}

	off := scene()
	off.lines[1] = "NAME    STATS"
	err := check(path, Frame(off, 20, 5), false)
	if err == nil {
		t.Fatal("a frame one cell off passed")
	}
	want := "in 1 cell(s) on 1 row(s):\n" +
		"row 2, first at column 13: want \"E\" (default), got \"S\" (default)\n" +
		"  want |NAME    STATE|\n" +
		"  got  |NAME    STATS|\n" +
		"                    ^"
	if !strings.HasSuffix(err.Error(), want) {
		t.Fatalf("message:\n%v", err)
	}
	t.Log(err)

	// The same text in another colour is one cell off too.
	off = scene()
	off.lines[1] = "NAME    STAT\x1b[31mE\x1b[0m"
	err = check(path, Frame(off, 20, 5), false)
	if err == nil || !strings.Contains(err.Error(), "in 1 cell(s)") || !strings.Contains(err.Error(), `got "E" (fg:1)`) {
		t.Fatalf("message: %v", err)
	}

	// A styled space at the end of a line is a cell like any other.
	off = scene()
	off.lines[2] = "\x1b[7mskein   done   \x1b[0m"
	if err = check(path, Frame(off, 20, 5), false); err == nil || !strings.Contains(err.Error(), "column 16") {
		t.Fatalf("message: %v", err)
	}
}

func TestGoldenAssertReports(t *testing.T) {
	if *update {
		t.Skip("-update rewrites instead of comparing")
	}
	r := &recorder{TB: t}
	Assert(r, "sample", Frame(&stub{}, 20, 5))
	Assert(r, "no-such-frame", Frame(&stub{}, 20, 5))
	if len(r.msgs) != 2 || !strings.Contains(r.msgs[0], "differs in") || !strings.Contains(r.msgs[1], "-update") {
		t.Fatalf("got %q", r.msgs)
	}
}

func TestGoldenTextOnlyFile(t *testing.T) {
	path := write(t, "fabric · stemd ok", "NAME    STATE", "skein   done", "東京    asking", "")
	if err := check(path, Frame(scene(), 20, 5), false); err != nil {
		t.Fatal(err)
	}
	if err := check(path, Frame(scene(), 20, 6), false); err == nil {
		t.Fatal("a frame of another height passed")
	}
}

func TestGoldenUpdateKeepsComment(t *testing.T) {
	path := write(t, ";; screen 5: no key footer (decision 11)", "stale")
	frame := Frame(scene(), 20, 5)
	if err := check(path, frame, true); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if want := ";; screen 5: no key footer (decision 11)\n" + strings.Join(frame, "\n") + "\n"; string(data) != want {
		t.Fatalf("got %q", data)
	}
	if err := check(path, frame, false); err != nil {
		t.Fatal(err)
	}
	// A missing file is created.
	if err := check(filepath.Join(t.TempDir(), "testdata", "new.txt"), frame, true); err != nil {
		t.Fatal(err)
	}
}

func TestGoldenBadFiles(t *testing.T) {
	frame := Frame(scene(), 20, 1)
	for name, lines := range map[string][]string{
		"no styles":      {"x", ";;; attrs", ""},
		"short attrs":    {"x", ";;; attrs", ";;; styles"},
		"undefined code": {"x", ";;; attrs", "z", ";;; styles"},
		"bad field":      {"x", ";;; attrs", "", ";;; styles", "a = blod"},
		"twice":          {"x", ";;; attrs", "", ";;; styles", "a = bold", "a = dim"},
	} {
		if err := check(write(t, lines...), frame, false); err == nil {
			t.Errorf("%s: passed", name)
		}
	}
}

func TestGoldenFramePanics(t *testing.T) {
	for name, m := range map[string]Model{
		"too wide": &stub{lines: []string{"123456"}},
		"too tall": &stub{lines: []string{"a\nb\nc"}},
	} {
		func() {
			defer func() {
				if recover() == nil {
					t.Errorf("%s: no panic", name)
				}
			}()
			Frame(m, 5, 2)
		}()
	}
}

func TestGoldenSizes(t *testing.T) {
	if got := fmt.Sprint(Sizes); got != "[160x48 100x30 80x24 58x20]" {
		t.Fatal(got)
	}
}
