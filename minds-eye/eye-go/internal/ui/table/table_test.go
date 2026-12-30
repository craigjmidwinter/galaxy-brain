package table

import (
	"strings"
	"testing"
)

func cols() []Column {
	return []Column{
		{Title: "Name", Letter: 'N', Min: 10, Flex: 2, Match: true},
		{Title: "Host", Letter: 'H', Min: 8, Flex: 1, Host: true},
		{Title: "State", Letter: 'S', Width: 8, Match: true},
		{Title: "Ctx", Letter: 'C', Width: 5},
		{Title: "Age", Letter: 'A', Width: 5},
	}
}

func rows() []Row {
	return []Row{
		{Key: "a", Cells: []string{"brainstem", "fabric", "working", "41%", "12m"}},
		{Key: "b", Cells: []string{"eye-lead", "fox", "idle", "63%", "2h"}},
		{Key: "c", Cells: []string{"getvect", "tulip-box", "asking", "8%", "9m"}},
		{Key: "d", Cells: []string{"Conductor", "fabric", "working", "77%", "3d"}},
		{Key: "e", Cells: []string{"weather", "fox", "idle", "5%", "40m"}},
	}
}

func mustTable(t *testing.T) *Table {
	t.Helper()
	tb, err := New(cols())
	if err != nil {
		t.Fatal(err)
	}
	tb.SetRows(rows())
	return tb
}

func keys(tb *Table) string {
	var out []string
	for _, r := range tb.Visible() {
		out = append(out, r.Key)
	}
	return strings.Join(out, "")
}

func TestNewRejectsColumnsWithoutLetters(t *testing.T) {
	bad := [][]Column{
		{{Title: "Name", Letter: 'N'}, {Title: "Host"}},
		{{Title: "Name", Letter: 'n'}},
		{{Title: "Name", Letter: 'N'}, {Title: "Notes", Letter: 'N'}},
		{{Title: "Host", Letter: 'H', Host: true}, {Title: "Node", Letter: 'O', Host: true}},
		{},
	}
	for i, c := range bad {
		if _, err := New(c); err == nil {
			t.Errorf("case %d: New accepted %+v", i, c)
		}
	}
}

func TestEverySortAndItsReverse(t *testing.T) {
	want := map[rune][2]string{
		'N': {"adbce", "ecbda"}, // case-insensitive: brainstem, Conductor, eye-lead, getvect, weather
		'H': {"adbec", "cbead"}, // stable within a host either way
		'S': {"cbead", "adbec"},
		'C': {"ecabd", "dbace"}, // numeric: 5 8 41 63 77
		'A': {"bdcae", "eacdb"}, // leading number: 2h 3d 9m 12m 40m
	}
	for letter, w := range want {
		tb := mustTable(t)
		if !tb.Sort(letter) {
			t.Fatalf("no column %c", letter)
		}
		if got := keys(tb); got != w[0] {
			t.Errorf("sort %c: %s, want %s", letter, got, w[0])
		}
		if l, desc := tb.SortState(); l != letter || desc {
			t.Errorf("sort state %c %v", l, desc)
		}
		tb.Sort(letter)
		if got := keys(tb); got != w[1] {
			t.Errorf("sort %c reversed: %s, want %s", letter, got, w[1])
		}
		head := strings.SplitN(tb.Render(80, 6, nil), "\n", 2)[0] // every row: no count
		if !strings.Contains(head, "↓") {
			t.Errorf("sort %c: no arrow in %q", letter, head)
		}
	}
	tb := mustTable(t)
	if tb.Sort('Z') {
		t.Error("sorted by a letter no column has")
	}
}

func TestSortLetterShownInHeading(t *testing.T) {
	tb, err := New([]Column{{Title: "Session", Letter: 'M', Min: 10}, {Title: "Host", Letter: 'H', Min: 6}})
	if err != nil {
		t.Fatal(err)
	}
	head := tb.Render(40, 1, nil)
	if !strings.HasPrefix(head, "SESSION[M]") || !strings.Contains(head, "HOST") || strings.Contains(head, "HOST[") {
		t.Fatalf("heading %q", head)
	}
}

func TestHostDigits(t *testing.T) {
	tb := mustTable(t)
	tb.SetFavourites([]string{"fabric", "fox"})
	if err := tb.PickHost(1); err != nil || keys(tb) != "ad" {
		t.Fatalf("1: %v %s", err, keys(tb))
	}
	if err := tb.PickHost(2); err != nil || keys(tb) != "be" {
		t.Fatalf("2: %v %s", err, keys(tb))
	}
	if err := tb.PickHost(3); err == nil || keys(tb) != "be" {
		t.Fatalf("3: %v %s", err, keys(tb))
	}
	if err := tb.PickHost(0); err != nil || keys(tb) != "abcde" {
		t.Fatalf("0: %v %s", err, keys(tb))
	}
	tb.PickHost(1)
	tb.SetHostDigits(false) // as :asks does
	if tb.HostDigits() || keys(tb) != "abcde" || tb.PickHost(1) == nil {
		t.Fatal("digits switched off still filter")
	}
	nohost, _ := New([]Column{{Title: "Name", Letter: 'N'}})
	if nohost.HostDigits() {
		t.Fatal("a table with no host column has digits")
	}
}

func TestSelectionFollowsTheRow(t *testing.T) {
	tb := mustTable(t)
	tb.Select("c")
	tb.Sort('N') // c moves from index 2 to 3
	if r, _ := tb.Selected(); r.Key != "c" || tb.Cursor() != 3 {
		t.Fatalf("after sort: %s at %d", r.Key, tb.Cursor())
	}
	// A live update reorders and changes the row: the cursor stays on it.
	rs := rows()
	rs[2].Cells[0] = "aaa-getvect"
	tb.SetRows(rs)
	if r, _ := tb.Selected(); r.Key != "c" || tb.Cursor() != 0 {
		t.Fatalf("after update: %s at %d", r.Key, tb.Cursor())
	}
	// Filtered out: the cursor takes the row now at its place.
	tb.SetFilter(ParseFilter("!aaa"))
	if r, ok := tb.Selected(); !ok || r.Key == "c" {
		t.Fatalf("filtered-out row still selected")
	}
}

func TestSelectionStaysPutWhenRowsInsertedAbove(t *testing.T) {
	var rs []Row
	for _, k := range []string{"k", "l", "m", "n", "o", "p", "q", "r"} {
		rs = append(rs, Row{Key: k, Cells: []string{k, "fox", "idle", "", ""}})
	}
	tb, _ := New(cols())
	tb.SetRows(rs)
	tb.Select("m")
	before := tb.Render(60, 6, nil)
	screenRow := func(s string) int {
		for i, l := range strings.Split(s, "\n") {
			if strings.HasPrefix(l, "m ") {
				return i
			}
		}
		return -1
	}
	at := screenRow(before)
	if at < 0 {
		t.Fatalf("m not drawn:\n%s", before)
	}
	ins := append([]Row{
		{Key: "a", Cells: []string{"a", "fox", "idle", "", ""}},
		{Key: "b", Cells: []string{"b", "fox", "idle", "", ""}},
	}, rs...)
	tb.SetRows(ins)
	if r, _ := tb.Selected(); r.Key != "m" || tb.Cursor() != 4 {
		t.Fatalf("after insert: %s at %d", r.Key, tb.Cursor())
	}
	after := tb.Render(60, 6, nil)
	if got := screenRow(after); got != at {
		t.Fatalf("m moved on the screen from row %d to %d:\n%s\n---\n%s", at, got, before, after)
	}
}

func TestFilter(t *testing.T) {
	cases := []struct {
		text    string
		fields  []string
		match   bool
		reading string
	}{
		{"brain", []string{"brainstem"}, true, "regex"},
		{"BRAIN", []string{"brainstem"}, true, "regex"},
		{"^st", []string{"brainstem"}, false, "regex"},
		{"a(b", []string{"xa(bx"}, true, "literal (not a valid regex)"},
		{"!idle", []string{"idle"}, false, "inverse regex"},
		{"!idle", []string{"working"}, true, "inverse regex"},
		{"![", []string{"a[b"}, false, "inverse literal (not a valid regex)"},
		{"", []string{"x"}, true, ""},
		{"!", []string{"x"}, true, ""},
		{"(a*)*b", []string{strings.Repeat("a", 5000)}, false, "regex"}, // RE2: linear, no hang
	}
	for _, c := range cases {
		f := ParseFilter(c.text)
		if got := f.Match(c.fields...); got != c.match {
			t.Errorf("%q on %q: %v", c.text, c.fields, got)
		}
		if f.Reading() != c.reading {
			t.Errorf("%q reading %q, want %q", c.text, f.Reading(), c.reading)
		}
	}
}

func TestFilterColumns(t *testing.T) {
	tb := mustTable(t)
	tb.SetFilter(ParseFilter("fabric")) // the host column is matched
	if keys(tb) != "ad" {
		t.Fatalf("host: %s", keys(tb))
	}
	tb.SetFilter(ParseFilter("41%")) // ctx is not
	if keys(tb) != "" {
		t.Fatalf("ctx matched: %s", keys(tb))
	}
	if !strings.Contains(tb.Render(40, 3, nil), "no rows match") {
		t.Fatal("empty filtered table says nothing")
	}
}

func TestRenderWidthsAndTruncation(t *testing.T) {
	tb := mustTable(t)
	tb.SetRows(append(rows(), Row{Key: "z", Cells: []string{"a-very-long-session-name-indeed", "a-long-hostname", "idle\x1b[31m", "", ""}}))
	for _, w := range []int{40, 60} {
		out := tb.Render(w, 10, nil)
		for _, l := range strings.Split(out, "\n") {
			if Width(l) > w {
				t.Fatalf("w=%d: %q is %d cells", w, l, Width(l))
			}
			if strings.ContainsRune(l, 0x1b) {
				t.Fatalf("control character drawn: %q", l)
			}
		}
		if !strings.Contains(out, "…") {
			t.Fatalf("w=%d: nothing truncated:\n%s", w, out)
		}
	}
	if got := Truncate("日本語テキスト", 6); got != "日本…" || Width(got) > 6 {
		t.Fatalf("wide truncation %q", got)
	}
	if got := Pad("ab", 4); got != "ab  " {
		t.Fatalf("pad %q", got)
	}
}

type tagPaint struct{}

func (tagPaint) Paint(role, s string) string { return "<" + role + ">" + s + "</>" }

func TestStateRole(t *testing.T) {
	tb := mustTable(t)
	tb.SetStateRole(func(state string) string {
		if state == "eye-lead" {
			return "error"
		}
		return ""
	})
	line := func(w, n int) string { return strings.Split(tb.Render(w, 6, tagPaint{}), "\n")[n] }
	if got := line(40, 2); !strings.HasPrefix(got, "<error>eye-lead</>   fox") {
		t.Errorf("a row with a role: %q", got)
	}
	if got := line(40, 3); strings.Contains(got, "<") {
		t.Errorf("a row without one: %q", got)
	}
	if got := line(4, 2); strings.Contains(got, "<") {
		t.Errorf("too narrow for the word: %q", got)
	}
	tb.Select("b")
	if got := line(40, 2); !strings.HasPrefix(got, "<selection>eye-lead") || strings.Contains(got, "<error>") {
		t.Errorf("the selected row: %q", got)
	}
}

func TestLeftOutColumns(t *testing.T) {
	tb := mustTable(t)
	tb.SetLeftOut(func(col, w int) bool { return w < 50 && (col == 1 || col == 4) })
	if got := tb.Render(50, 6, nil); !strings.Contains(got, "HOST") || !strings.Contains(got, "AGE") {
		t.Fatalf("wide:\n%s", got)
	}
	want := Pad("eye-lead", 25) + " " + Pad("idle", 8) + " 63%"
	if got := strings.Split(tb.Render(40, 6, nil), "\n")[2]; got != want {
		t.Fatalf("narrow: %q, want %q", got, want)
	}
	tb.SetFilter(ParseFilter("tulip"))
	if got := tb.Render(40, 6, nil); keys(tb) != "c" || strings.Contains(got, "tulip-box") {
		t.Fatalf("the filter does not read a column left out:\n%s", got)
	}
	tb.SetFilter(Filter{})
	tb.Sort('A')
	if got := tb.Render(40, 6, nil); !strings.Contains(got, "AGE↑") || strings.Contains(got, "HOST") {
		t.Fatalf("sorted by a column left out:\n%s", got)
	}
}

// Rows out of sight are counted in the blank part of a heading, which takes no line and no column.
func TestHeadingCountsRowsOutOfSight(t *testing.T) {
	tb := mustTable(t)
	for _, c := range []struct {
		key    string
		w, h   int
		want   string
		offset int
	}{
		{"a", 60, 3, "NAME  ↓ 3 more ", 0},
		{"c", 60, 3, "NAME  ↑1 ↓2 ", 1},
		{"e", 60, 3, "NAME  ↑ 3 more ", 3},
		{"a", 40, 3, "NAME  ↓3   HOST", 0},
		{"c", 40, 3, "NAME       HOST", 1}, // no room for both
		{"c", 60, 6, "NAME                    HOST", 0},
	} {
		tb.Select(c.key)
		head, _, _ := strings.Cut(tb.Render(c.w, c.h, nil), "\n")
		if !strings.HasPrefix(head, c.want) || Width(head) != c.w || tb.Offset() != c.offset {
			t.Errorf("%s at %dx%d: %q from row %d", c.key, c.w, c.h, head, tb.Offset())
		}
	}
	tb = mustTable(t)
	tb.Sort('N')
	if got := tb.Render(60, 3, tagPaint{}); !strings.HasPrefix(got, "<table.sorted>NAME↑  </><dim>↓ 3 more") {
		t.Errorf("sorted: %q", got)
	}
}
