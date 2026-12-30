// Package navtest is the A9 harness (EPIC-eye-core decision 7, story EC-09):
// navigation conformance for any view registered with the shell. It is for
// tests only; nothing in a build imports it.
//
// A view's package runs it from a test whose name starts with TestA9, which is
// what tools/eye_a9_check.sh runs:
//
//	func TestA9Fleet(t *testing.T) {
//		navtest.Run(t, navtest.Subject{Name: "fleet", Setup: ..., Churn: ...})
//	}
//
// The harness drives the view through a real shell.Shell and judges it by what
// the shell shows and holds afterwards. Each result is one line,
// "PASS <id> <view>", "FAIL <id> <view>: why" or "BLOCKED <id> <question>
// <view>". A blocked check is never a pass.
package navtest

import (
	"fmt"
	"reflect"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// Subject names a registered view and says how to give it data. The harness
// makes many fresh shells, so it takes the view's command and not one view.
type Subject struct {
	Name     string          // the `:` command that reaches the view
	Aliases  []string        // further aliases; decision 7's are checked anyway
	Arg      string          // the argument, for a view that takes one (:watch, :focus, :host)
	Registry *shell.Registry // nil: shell.DefaultRegistry(); the harness adds its own nav* views to it
	// Setup are data messages that load the view. A table view needs at
	// least three rows.
	Setup []any
	// Churn are the scripted bus events of N12, one batch per step. Between
	// them they must insert rows above the middle row, remove rows above it
	// and re-sort the rows around it. A table view without them fails N12.
	Churn [][]any
}

// Status is a result's verdict.
type Status string

// The verdicts. A9 passes only with neither Fail nor Blocked.
const (
	Pass    Status = "PASS"
	Fail    Status = "FAIL"
	Blocked Status = "BLOCKED"
)

// Result is one check of one view.
type Result struct {
	ID     string // N1 to N12, or N7-l
	View   string
	Status Status
	Detail string // why it failed; the question it is blocked on
}

// String is the line eye_a9_check.sh reads.
func (r Result) String() string {
	switch r.Status {
	case Blocked:
		return fmt.Sprintf("%s %s %s %s", r.Status, r.ID, r.Detail, r.View)
	case Fail:
		return fmt.Sprintf("%s %s %s: %s", r.Status, r.ID, r.View, strings.ReplaceAll(r.Detail, "\n", " "))
	}
	return fmt.Sprintf("%s %s %s", r.Status, r.ID, r.View)
}

// Run checks one view and reports on t. Only Fail fails the test; Blocked is
// printed, and eye_a9_check.sh counts it against A9.
func Run(t testing.TB, s Subject) {
	t.Helper()
	report(t, Check(s))
}

// RunShell runs the shell-level checks against the harness's own stubs.
func RunShell(t testing.TB) {
	t.Helper()
	report(t, CheckShell())
}

func report(t testing.TB, results []Result) {
	t.Helper()
	for _, r := range results {
		if testing.Verbose() {
			fmt.Println(r.String())
		}
		if r.Status == Fail {
			t.Error(r.String())
		}
	}
}

const (
	bigW, bigH     = 160, 48
	smallW, smallH = 80, 20
	rootName       = "navroot"
	otherName      = "navother"
	verbLetters    = "enter w s d l t"
)

// decision7Aliases are the aliases PRODUCT decision 11 gives.
var decision7Aliases = map[string][]string{"fleet": {"f"}, "twoup": {"2"}, "asks": {"a"}}

// argCommands are the commands that name what they act on.
var argCommands = map[string]bool{"watch": true, "focus": true, "host": true}

type harness struct {
	s     Subject
	reg   *shell.Registry
	root  string
	favs  []string
	clock time.Time
}

func newHarness(s Subject) *harness {
	h := &harness{s: s, reg: s.Registry, root: rootName, clock: time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)}
	if h.reg == nil {
		h.reg = shell.DefaultRegistry()
	}
	known := map[string]bool{}
	for _, n := range h.reg.Names() {
		known[n] = true
	}
	for _, n := range []string{rootName, otherName} {
		if !known[n] {
			n := n
			h.reg.Register(n, nil, func(string) (shell.View, error) { return &plainView{name: n}, nil })
		}
	}
	if s.Name == "twoup" { // the home view is the root
		h.root = "twoup"
	}
	return h
}

func (h *harness) isRoot() bool { return h.root == h.s.Name }

// base is the stack depth with the subject on top.
func (h *harness) base() int {
	if h.isRoot() {
		return 1
	}
	return 2
}

func (h *harness) newShell(hist shell.History) (*shell.Shell, error) {
	s, err := shell.New(shell.Options{
		Registry:   h.reg,
		Root:       h.root,
		History:    hist,
		Favourites: h.favs,
		Now:        func() time.Time { return h.clock },
	})
	if err != nil {
		return nil, err
	}
	s.Resize(bigW, bigH)
	return s, nil
}

func (h *harness) command() string { return strings.TrimSpace(h.s.Name + " " + h.s.Arg) }

// open is a fresh shell with the subject on top, loaded.
func (h *harness) open() *shell.Shell {
	s, err := h.newShell(nil)
	if err != nil {
		panic(err) // Check opened it once already
	}
	if !h.isRoot() {
		s.Jump(h.command())
	}
	for _, m := range h.s.Setup {
		s.Handle(m)
	}
	frame(s)
	return s
}

// mid is an open shell with the cursor on the middle row.
func (h *harness) mid() *shell.Shell {
	s := h.open()
	if t := tableOf(s.Top()); t != nil && t.Len() > 0 {
		if rows := t.Visible(); len(rows) > 0 {
			t.Select(rows[len(rows)/2].Key)
		}
		frame(s)
	}
	return s
}

// Check runs every per-view check on a subject.
func Check(sub Subject) []Result {
	h := newHarness(sub)
	ids := []string{"N1", "N3", "N4", "N5", "N6", "N7", "N8", "N9", "N10", "N11", "N12"}
	all := func(why string) []Result {
		var out []Result
		for _, id := range ids {
			out = append(out, Result{ID: id, View: sub.Name, Status: Fail, Detail: why})
		}
		return out
	}
	s, err := h.newShell(nil)
	if err != nil {
		return all(err.Error())
	}
	if !h.isRoot() {
		s.Jump(h.command())
		if len(s.Stack()) != 2 {
			return all(fmt.Sprintf(":%s does not reach the view: %q", h.command(), s.Message()))
		}
	}
	for _, m := range sub.Setup {
		s.Handle(m)
	}
	h.favs = favourites(tableOf(s.Top()))

	checks := []func() error{h.n1, h.n3, h.n4, h.n5, h.n6, nil, h.n8, h.n9, h.n10, h.n11, h.n12}
	var out []Result
	for i, id := range ids {
		if id == "N7" {
			out = append(out, h.n7()...)
			continue
		}
		out = append(out, result(id, sub.Name, guard(checks[i])))
	}
	return out
}

func result(id, view string, err error) Result {
	if err != nil {
		return Result{ID: id, View: view, Status: Fail, Detail: err.Error()}
	}
	return Result{ID: id, View: view, Status: Pass}
}

// guard turns a view's panic into that check's failure.
func guard(f func() error) (err error) {
	defer func() {
		if p := recover(); p != nil {
			err = fmt.Errorf("panic: %v", p)
		}
	}()
	return f()
}

// favourites are the table's hosts, padded to nine so that every digit is a
// listed key.
func favourites(t *table.Table) []string {
	var out []string
	if t != nil {
		seen := map[string]bool{}
		for i, c := range t.Columns() {
			if !c.Host {
				continue
			}
			for _, r := range t.Visible() {
				if v := cell(r, i); v != "" && !seen[v] && len(out) < 9 {
					seen[v] = true
					out = append(out, v)
				}
			}
		}
	}
	for len(out) < 9 {
		out = append(out, "navhost"+strconv.Itoa(len(out)+1))
	}
	return out
}

// N1: the view's command and aliases jump to it; an argument completes and is
// acted on.
func (h *harness) n1() error {
	if argCommands[h.s.Name] && h.s.Arg == "" {
		return fmt.Errorf(":%s takes an argument and the subject gives none", h.s.Name)
	}
	want := crumbs(h.open())
	names := append([]string{h.s.Name}, h.s.Aliases...)
	names = append(names, decision7Aliases[h.s.Name]...)
	for _, name := range names {
		s, _ := h.newShell(nil)
		typeCommand(s, strings.TrimSpace(name+" "+h.s.Arg))
		if len(s.Stack()) != h.base() || crumbs(s) != want {
			return fmt.Errorf(":%s does not jump to the view (stack %q, %q)", name, crumbs(s), s.Message())
		}
	}
	if h.s.Arg == "" {
		return nil
	}
	s, _ := h.newShell(nil)
	s.Key(":")
	r := []rune(h.s.Arg)
	typeText(s, h.s.Name+" "+string(r[:(len(r)+1)/2]))
	s.Key("tab")
	if s.Input() != h.command() && !strings.Contains(s.Message(), h.s.Arg) {
		return fmt.Errorf("tab does not complete %q (input %q)", h.s.Arg, s.Input())
	}
	s = h.open()
	if !strings.Contains(frame(s)+dump(s.Top()), h.s.Arg) {
		return fmt.Errorf(":%s shows nothing of %q", h.command(), h.s.Arg)
	}
	return nil
}

// N3: the filter narrows the list, by session, host, project and state.
func (h *harness) n3() error {
	s := h.open()
	t := tableOf(s.Top())
	if t == nil {
		if _, ok := s.Top().(shell.Filterable); !ok {
			return nil // no list
		}
		before := dump(s.Top())
		s.Key("/")
		typeText(s, "zz")
		s.Key("enter")
		if dump(s.Top()) == before {
			return fmt.Errorf("/ does not reach the view's filter")
		}
		s.Key("esc")
		if len(s.Stack()) != h.base() {
			return fmt.Errorf("esc popped with a filter open")
		}
		return nil
	}
	all := t.Visible()
	if len(all) < 3 {
		return fmt.Errorf("the subject loads %d rows; three are needed", len(all))
	}
	target := all[len(all)/2]
	filtered := func(text string) []table.Row {
		s.Key("/")
		for range []rune(s.Input()) {
			s.Key("backspace")
		}
		typeText(s, text)
		s.Key("enter")
		return tableOf(s.Top()).Visible()
	}
	contains := func(r table.Row, v string) bool {
		for _, c := range r.Cells {
			if strings.Contains(strings.ToLower(c), strings.ToLower(v)) {
				return true
			}
		}
		return false
	}
	for i, c := range t.Columns() {
		switch strings.ToLower(c.Title) {
		case "name", "session", "host", "project", "state":
			if !c.Match && !c.Host {
				return fmt.Errorf("the filter does not read the %s column", c.Title)
			}
		}
		v := cell(target, i)
		if (!c.Match && !c.Host) || v == "" {
			continue
		}
		others := 0
		for _, r := range all {
			if !contains(r, v) {
				others++
			}
		}
		got := filtered(regexp.QuoteMeta(v))
		if !hasKey(got, target.Key) || (others > 0 && len(got) >= len(all)) {
			return fmt.Errorf("/%s (%s) gives %d of %d rows", v, c.Title, len(got), len(all))
		}
		for _, r := range got {
			if !contains(r, v) {
				return fmt.Errorf("/%s keeps the row %q, which does not match", v, r.Key)
			}
		}
		if inv := filtered("!" + regexp.QuoteMeta(v)); len(inv) != len(all)-len(got) {
			return fmt.Errorf("/!%s is not the inverse: %d rows, want %d", v, len(inv), len(all)-len(got))
		}
		if re := filtered("^" + regexp.QuoteMeta(v) + "$"); !hasKey(re, target.Key) || !strings.Contains(frame(s), "(regex)") {
			return fmt.Errorf("/^%s$ is not read as a regex", v)
		}
		bad := v + "("
		for _, r := range filtered(bad) {
			if !contains(r, bad) {
				return fmt.Errorf("/%s does not fall back to a literal", bad)
			}
		}
		if !strings.Contains(frame(s), "literal (not a valid regex)") {
			return fmt.Errorf("/%s does not say it is read as a literal", bad)
		}
		s.Key("esc")
		if n := tableOf(s.Top()).Len(); n != len(all) || len(s.Stack()) != h.base() {
			return fmt.Errorf("esc does not clear the filter (%d of %d rows)", n, len(all))
		}
	}
	return nil
}

// N4: esc returns along the stack; the breadcrumb line is the stack.
func (h *harness) n4() error {
	s := h.open()
	s.Jump(otherName)
	s.Key("?")
	check := func() error {
		lines := strings.Split(frame(s), "\n")
		got := strings.TrimSpace(lines[3])
		// A list's count and rule may follow it.
		rest, ok := strings.CutPrefix(got, crumbs(s))
		if !ok || (rest != "" && !strings.HasPrefix(rest, " ")) || strings.HasPrefix(rest, " > ") {
			return fmt.Errorf("breadcrumb line %q, stack %q", got, crumbs(s))
		}
		return nil
	}
	if len(s.Stack()) != h.base()+2 {
		return fmt.Errorf("the stack is %q after :%s and ?", crumbs(s), otherName)
	}
	for len(s.Stack()) > 1 {
		if err := check(); err != nil {
			return err
		}
		want := s.Stack()[:len(s.Stack())-1]
		s.Key("esc")
		got := s.Stack()
		if len(got) != len(want) || got[len(got)-1] != want[len(want)-1] {
			return fmt.Errorf("esc did not go back one view: %q", crumbs(s))
		}
	}
	if err := check(); err != nil {
		return err
	}
	before := snapshot(s)
	s.Key("esc")
	if snapshot(s) != before {
		return fmt.Errorf("esc at the root changes something")
	}
	return nil
}

// standardSorts are the columns whose letter decision 7 fixes.
var standardSorts = map[string]rune{"state": 'S', "ctx": 'C', "age": 'A', "host": 'H'}

// N5: every column sorts by its letter and toggles.
func (h *harness) n5() error {
	s := h.open()
	t := tableOf(s.Top())
	if t == nil {
		return nil // no table
	}
	for _, c := range t.Columns() {
		if want, ok := standardSorts[strings.ToLower(c.Title)]; ok && c.Letter != want {
			return fmt.Errorf("column %s sorts with shift+%c, not shift+%c", c.Title, c.Letter, want)
		}
		for _, desc := range []bool{false, true} {
			s.Key(shell.SortChord(c.Letter))
			letter, got := tableOf(s.Top()).SortState()
			arrow := "↑"
			if desc {
				arrow = "↓"
			}
			if letter != c.Letter || got != desc || !strings.Contains(frame(s), arrow) {
				return fmt.Errorf("shift+%c does not sort %s (descending %v)", c.Letter, c.Title, desc)
			}
		}
	}
	return nil
}

// N6: the digits choose hosts, and do nothing else on a list.
func (h *harness) n6() error {
	s := h.open()
	t := tableOf(s.Top())
	if t == nil {
		return nil // not a list
	}
	host := -1
	for i, c := range t.Columns() {
		if c.Host {
			host = i
		}
	}
	if h.s.Name == "asks" {
		if t.HostDigits() {
			return fmt.Errorf(":asks has the host digits on; 1 to 9 answer there")
		}
		return nil
	}
	if host < 0 {
		return nil
	}
	if !t.HostDigits() {
		return fmt.Errorf("a host column with the digits off")
	}
	all := t.Len()
	for d := 1; d <= 9; d++ {
		s.Key(strconv.Itoa(d))
		t = tableOf(s.Top())
		if len(s.Stack()) != h.base() || s.Mode() != shell.ModeNormal || t.Host() != h.favs[d-1] {
			return fmt.Errorf("%d does not choose favourite host %d", d, d)
		}
		for _, r := range t.Visible() {
			if cell(r, host) != h.favs[d-1] {
				return fmt.Errorf("%d shows a row of host %q", d, cell(r, host))
			}
		}
		s.Key("0")
		t = tableOf(s.Top())
		if t.Host() != "" || t.Len() != all || len(s.Stack()) != h.base() {
			return fmt.Errorf("0 does not show all hosts")
		}
	}
	return nil
}

// N7: each per-row verb acts on the selected row, or says why it cannot.
func (h *harness) n7() []Result {
	var blocked []Result
	err := guard(func() error {
		s := h.open()
		t := tableOf(s.Top())
		if t == nil {
			return nil // no rows
		}
		verbs := map[string]bool{}
		for _, v := range strings.Fields(verbLetters) {
			verbs[v] = true
		}
		rows := t.Visible()
		for _, k := range s.Top().Keys() {
			if !verbs[k.Chord] {
				continue
			}
			if k.Chord == "l" { // the transcript waits on a ruling
				blocked = []Result{{ID: "N7-l", View: h.s.Name, Status: Blocked, Detail: "Q13"}}
				continue
			}
			if k.Needs != "" {
				s := h.mid()
				before := dump(s.Stack())
				s.Key(k.Chord)
				if !strings.Contains(s.Message(), k.Needs) || dump(s.Stack()) != before {
					return fmt.Errorf("%s cannot be done but pressing it does not just say %q", k.Chord, k.Needs)
				}
				continue
			}
			if len(rows) < 2 {
				return fmt.Errorf("the subject loads %d rows; two are needed", len(rows))
			}
			var effects []string
			for _, row := range []table.Row{rows[len(rows)/2], rows[len(rows)-1]} {
				s := h.open()
				tableOf(s.Top()).Select(row.Key)
				frame(s)
				before := snapshot(s)
				s.Key(k.Chord)
				effect := added(before, snapshot(s))
				if !strings.Contains(effect, row.Key) && !(cell(row, 0) != "" && strings.Contains(effect, cell(row, 0))) {
					return fmt.Errorf("%s (%s) on row %q shows nothing of that row", k.Chord, k.Label, row.Key)
				}
				effects = append(effects, effect)
			}
			if effects[0] == effects[1] {
				return fmt.Errorf("%s (%s) does the same on two rows", k.Chord, k.Label)
			}
		}
		return nil
	})
	return append([]Result{result("N7", h.s.Name, err)}, blocked...)
}

// chords are every chord the harness presses.
func chords() []shell.Chord {
	var out []shell.Chord
	for r := '!'; r <= '~'; r++ {
		if r >= 'A' && r <= 'Z' {
			out = append(out, "shift+"+string(r))
		} else {
			out = append(out, string(r))
		}
	}
	out = append(out, "enter", "esc", "tab", "shift+tab", "backspace", "space", "up", "down",
		"left", "right", "pgup", "pgdown", "home", "end", "delete", "insert")
	for r := 'a'; r <= 'z'; r++ {
		out = append(out, "ctrl+"+string(r), "alt+"+string(r))
	}
	for _, c := range []string{"@", "\\", "]", "^", "_", "up", "down", "left", "right"} {
		out = append(out, "ctrl+"+c)
	}
	for i := 1; i <= 12; i++ {
		out = append(out, "f"+strconv.Itoa(i))
	}
	return out
}

// states are the situations each chord is pressed in: the cursor in the
// middle; a favourite host picked; a filter in force.
func (h *harness) states() []func() *shell.Shell {
	return []func() *shell.Shell{
		h.mid,
		func() *shell.Shell {
			s := h.mid()
			if t := tableOf(s.Top()); t != nil && t.HostDigits() {
				s.Key("1")
				frame(s)
			}
			return s
		},
		func() *shell.Shell {
			s := h.mid()
			s.Key("/") // does nothing on a view with no filter
			if s.Mode() == shell.ModeFilter {
				typeText(s, ".")
				s.Key("enter")
				frame(s)
			}
			return s
		},
	}
}

// groupLine is the one line `?` draws for a help group, made from the
// group's first key.
func groupLine(k shell.Key) string {
	g := table.Clean(k.Group)
	l := "  " + table.Pad(g, max(10, table.Width(g)+1)) + " " + k.Label
	if k.Needs != "" {
		l += " (" + k.Needs + ")"
	}
	return strings.TrimRight(table.Truncate(l, bigW), " ")
}

// listed reads the chords `?` shows. A help group's line lists every key of
// that group; the group's name is not a chord. A group whose line `?` does
// not show lists none of its keys.
func (h *harness) listed() map[shell.Chord]bool {
	s := h.open()
	keys := s.Top().Keys()
	groups := map[string]string{} // group to its line
	for _, k := range keys {
		if _, ok := groups[k.Group]; !ok && k.Group != "" {
			groups[k.Group] = groupLine(k)
		}
	}
	start := 4 // below the header and breadcrumbs
	if hl, ok := s.Top().(shell.HelpLeader); ok {
		start += len(hl.HelpLead()) + 1 // plain words, not a list of chords
	}
	s.Key("?")
	lines := strings.Split(plain(s.Render(bigW, 600)), "\n")
	out := map[shell.Chord]bool{}
	shown := map[string]bool{}
lines:
	for _, l := range lines[start : len(lines)-2] {
		for g, want := range groups {
			if !shown[g] && strings.TrimRight(l, " ") == want {
				shown[g] = true
				continue lines
			}
		}
		if f := strings.Fields(l); len(f) > 1 && strings.HasPrefix(l, "  ") {
			out[f[0]] = true
		}
	}
	for _, k := range keys {
		if shown[k.Group] {
			out[k.Chord] = true
		}
	}
	return out
}

// N8: the chords `?` lists are the chords that do something.
func (h *harness) n8() error {
	listed := h.listed()
	var bad []string
	for _, k := range h.open().Top().Keys() {
		if !listed[k.Chord] {
			bad = append(bad, k.Chord+" is in Keys() and not in ?")
		}
	}
	press := chords()
	known := map[shell.Chord]bool{}
	for _, c := range press {
		known[c] = true
	}
	for c := range listed {
		if !known[c] {
			press = append(press, c)
		}
	}
	states := h.states()
	for _, c := range press {
		acts := false
		for _, state := range states {
			s := state()
			before := snapshot(s)
			s.Key(c)
			if snapshot(s) != before {
				acts = true
				break
			}
		}
		if acts && !listed[c] {
			bad = append(bad, c+" acts and is not listed")
		}
		if !acts && listed[c] {
			bad = append(bad, c+" is listed and does nothing")
		}
	}
	if len(bad) > 0 {
		sort.Strings(bad)
		return fmt.Errorf("%s", strings.Join(bad, "; "))
	}
	return nil
}

// N9: no single key quits; :q and ctrl+c do.
func (h *harness) n9() error {
	states := h.states()
	states = append(states, func() *shell.Shell {
		s := h.open()
		s.Key("?")
		return s
	}, func() *shell.Shell {
		s := h.open()
		s.Key(":")
		return s
	}, func() *shell.Shell {
		s := h.open()
		s.Key("/")
		return s
	})
	for _, c := range chords() {
		if c == "ctrl+c" {
			continue
		}
		for _, state := range states {
			s := state()
			s.Key(c)
			if s.Quit() {
				return fmt.Errorf("the single key %s quits", c)
			}
		}
	}
	s := h.open()
	typeCommand(s, "q")
	if !s.Quit() {
		return fmt.Errorf(":q does not quit")
	}
	s = h.open()
	s.Key("ctrl+c")
	if !s.Quit() {
		return fmt.Errorf("ctrl+c does not quit")
	}
	return nil
}

var chipPattern = regexp.MustCompile(`<[^<> ]{1,10}>|\[[^\[\] ]{1,6}\]`)

// hintsIn counts the key hints in one line of a frame.
func hintsIn(line string, keys []shell.Key) int {
	n := 0
	all := append([]shell.Key{{Chord: ":", Label: "cmd"}, {Chord: "/", Label: "filter"}, {Chord: "?", Label: "keys"},
		{Chord: "?", Label: "help"}, {Chord: "q", Label: "quit"}, {Chord: "esc", Label: "back"}}, keys...)
	for _, k := range all {
		re := regexp.MustCompile(`(?i)(^|[\s<\[(|])` + regexp.QuoteMeta(k.Chord) + `([>\])]\s*|\s*[:=]\s*|\s+)` + regexp.QuoteMeta(k.Label) + `\b`)
		if k.Label != "" && re.MatchString(line) {
			n++
		}
	}
	if c := len(chipPattern.FindAllString(line, -1)); c > n {
		n = c
	}
	return n
}

// N10: the hints are in the header and nothing below it is a footer of keys, but for the prompt
// line: a shell.Footer's words (the two-up's, the operator's request of 2026-12-23), the same words for the
// keys of a list or a detail that fill home's panels, and on a small terminal, whose header has no
// room for them, the shell's hints.
func (h *harness) n10() error {
	s := h.mid()
	keys := s.Top().Keys()
	lines := strings.Split(frame(s), "\n")
	header := strings.Join(lines[:3], "\n")
	for _, k := range keys {
		if k.Group != "" {
			continue // `?` names the group; the header has no chip for it
		}
		if !strings.Contains(header, "<"+k.Chord+">") && !strings.Contains(header, "<?> more") {
			return fmt.Errorf("the header has no hint for %s", k.Chord)
		}
	}
	if !strings.Contains(header, "<?>") {
		return fmt.Errorf("the header has no hint for ?")
	}
	s.Resize(smallW, smallH)
	small := strings.Split(frame(s), "\n")
	if !strings.Contains(small[0], "? keys") {
		return fmt.Errorf("at %dx%d the header does not say ? keys", smallW, smallH)
	}
	if h.s.Name == "help" { // its body is a list of keys
		return nil
	}
	for _, f := range []struct {
		lines []string
		top   int // the first line below the header and breadcrumbs
	}{{lines, 4}, {small, 2}} {
		_, footer := s.Top().(shell.Footer)
		for i, l := range f.lines {
			if i < f.top || (i == len(f.lines)-2 && (footer || f.top == 2)) {
				continue
			}
			if hintsIn(l, keys) >= 2 {
				return fmt.Errorf("a footer of keys: %q", strings.TrimSpace(l))
			}
		}
	}
	return nil
}

var sgr = regexp.MustCompile("\x1b\\[([0-9;]*)m")

// colours reports the first escape in a frame that is not SGR with default or
// ANSI colours.
func colours(frame string) error {
	for _, m := range sgr.FindAllStringSubmatch(frame, -1) {
		codes := strings.Split(m[1], ";")
		for i := 0; i < len(codes); i++ {
			n, _ := strconv.Atoi(codes[i])
			switch {
			case n <= 9, n >= 21 && n <= 29, n >= 30 && n <= 37, n == 39,
				n >= 40 && n <= 47, n == 49, n >= 90 && n <= 97, n >= 100 && n <= 107:
			case (n == 38 || n == 48) && i+2 < len(codes) && codes[i+1] == "5":
				if c, err := strconv.Atoi(codes[i+2]); err != nil || c > 15 {
					return fmt.Errorf("palette colour in ESC[%sm", m[1])
				}
				i += 2
			default:
				return fmt.Errorf("not an ANSI colour: ESC[%sm", m[1])
			}
		}
	}
	if strings.ContainsRune(sgr.ReplaceAllString(frame, ""), '\x1b') {
		return fmt.Errorf("an escape that is not SGR")
	}
	return nil
}

// N11: the default skin draws only ANSI indices and default.
func (h *harness) n11() error {
	for _, size := range [][2]int{{bigW, bigH}, {smallW, smallH}} {
		for _, keys := range [][]shell.Chord{nil, {"?"}, {":"}, {"/", "("}} {
			s := h.mid()
			for _, c := range keys {
				s.Key(c)
			}
			if err := colours(s.Render(size[0], size[1])); err != nil {
				return err
			}
		}
	}
	return nil
}

// N12: live updates do not move the selection off its row.
func (h *harness) n12() error {
	s := h.mid()
	t := tableOf(s.Top())
	if t == nil {
		return nil // no rows
	}
	if len(h.s.Churn) == 0 {
		return fmt.Errorf("the subject gives no scripted bus events (Churn)")
	}
	sel, ok := t.Selected()
	if !ok || t.Len() < 3 {
		return fmt.Errorf("the subject loads %d rows; three are needed", t.Len())
	}
	inserted, removed, resorted := false, false, false
	for step, batch := range h.s.Churn {
		t = tableOf(s.Top())
		cursor, before := t.Cursor(), t.Visible()
		for _, m := range batch {
			s.Handle(m)
		}
		frame(s)
		t = tableOf(s.Top())
		got, ok := t.Selected()
		if !ok || got.Key != sel.Key {
			return fmt.Errorf("step %d: the selection moved from %q to %q", step+1, sel.Key, got.Key)
		}
		inserted = inserted || t.Cursor() > cursor
		removed = removed || t.Cursor() < cursor
		resorted = resorted || reordered(before, t.Visible())
	}
	if !inserted || !removed || !resorted {
		return fmt.Errorf("the events do not cover rows inserted above (%v), removed above (%v) and re-sorted (%v)", inserted, removed, resorted)
	}
	return nil
}

// reordered reports whether two rows present in both changed their order.
func reordered(a, b []table.Row) bool {
	at := map[string]int{}
	for i, r := range b {
		at[r.Key] = i
	}
	last := -1
	for _, r := range a {
		if i, ok := at[r.Key]; ok {
			if i < last {
				return true
			}
			last = i
		}
	}
	return false
}

// stateHistory is the command history kept in a real state file.
type stateHistory struct{ path string }

func (h stateHistory) Load() []string {
	s, _ := state.Open(h.path).Load()
	return s.History
}

func (h stateHistory) Add(cmd string) error {
	return state.Open(h.path).Update(func(s *state.State) { s.AddHistory(cmd) })
}

func tableOf(v shell.View) *table.Table {
	if t, ok := v.(shell.Tabular); ok {
		return t.Table()
	}
	return nil
}

func cell(r table.Row, i int) string {
	if i < len(r.Cells) {
		return r.Cells[i]
	}
	return ""
}

func hasKey(rows []table.Row, key string) bool {
	for _, r := range rows {
		if r.Key == key {
			return true
		}
	}
	return false
}

func plain(frame string) string { return sgr.ReplaceAllString(frame, "") }

// frame renders the shell at its size, without colour.
func frame(s *shell.Shell) string {
	w, h := s.Size()
	return plain(s.Render(w, h))
}

func crumbs(s *shell.Shell) string {
	var parts []string
	for _, v := range s.Stack() {
		parts = append(parts, v.Crumb())
	}
	return strings.Join(parts, " > ")
}

func typeText(s *shell.Shell, text string) {
	for _, r := range text {
		switch {
		case r == ' ':
			s.Key("space")
		case r >= 'A' && r <= 'Z':
			s.Key("shift+" + string(r))
		default:
			s.Key(string(r))
		}
	}
}

func typeCommand(s *shell.Shell, line string) {
	s.Key(":")
	typeText(s, line)
	s.Key("enter")
}

// snapshot is everything the shell and its views hold, and what it draws.
func snapshot(s *shell.Shell) string {
	f := frame(s)
	return dump(s) + f
}

// added returns the lines of after that before does not have.
func added(before, after string) string {
	had := map[string]int{}
	for _, l := range strings.Split(before, "\n") {
		had[l]++
	}
	var out []string
	for _, l := range strings.Split(after, "\n") {
		if had[l] > 0 {
			had[l]--
			continue
		}
		out = append(out, l)
	}
	return strings.Join(out, "\n")
}

// dump writes a value and all it points to, unexported fields included, one
// leaf per line. Functions and the shell's registry are left out.
func dump(v any) string {
	var b strings.Builder
	seen := map[uintptr]bool{}
	var walk func(path string, v reflect.Value)
	walk = func(path string, v reflect.Value) {
		switch v.Kind() {
		case reflect.Pointer:
			if v.IsNil() || seen[v.Pointer()] {
				return
			}
			seen[v.Pointer()] = true
			walk(path, v.Elem())
			delete(seen, v.Pointer())
		case reflect.Interface:
			if !v.IsNil() {
				walk(path, v.Elem())
			}
		case reflect.Struct:
			t := v.Type()
			if t.PkgPath() == "regexp" || t.PkgPath() == "time" {
				return
			}
			for i := 0; i < v.NumField(); i++ {
				if n := t.Field(i).Name; n != "reg" {
					walk(path+"."+n, v.Field(i))
				}
			}
		case reflect.Slice, reflect.Array:
			fmt.Fprintf(&b, "%s len %d\n", path, v.Len())
			for i := 0; i < v.Len(); i++ {
				walk(path+"["+strconv.Itoa(i)+"]", v.Index(i))
			}
		case reflect.Map:
			keys := v.MapKeys()
			sort.Slice(keys, func(i, j int) bool { return fmt.Sprint(keys[i]) < fmt.Sprint(keys[j]) })
			for _, k := range keys {
				walk(path+"["+fmt.Sprint(k)+"]", v.MapIndex(k))
			}
		case reflect.String:
			fmt.Fprintf(&b, "%s %s\n", path, v.String())
		case reflect.Bool:
			fmt.Fprintf(&b, "%s %v\n", path, v.Bool())
		case reflect.Int, reflect.Int8, reflect.Int16, reflect.Int32, reflect.Int64:
			fmt.Fprintf(&b, "%s %d\n", path, v.Int())
		case reflect.Uint, reflect.Uint8, reflect.Uint16, reflect.Uint32, reflect.Uint64, reflect.Uintptr:
			fmt.Fprintf(&b, "%s %d\n", path, v.Uint())
		case reflect.Float32, reflect.Float64:
			fmt.Fprintf(&b, "%s %g\n", path, v.Float())
		}
	}
	walk("", reflect.ValueOf(v))
	return b.String()
}
