package navtest

import (
	"fmt"
	"slices"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// flaw breaks the stub view in one way.
type flaw struct {
	hidden     bool // a key that acts and `?` does not list
	footer     bool // a footer of keys
	transcript bool // lists `l`
	noRow      bool // a verb that ignores the selection
	loseCursor bool // an update puts the cursor back at the top
	colour     bool // a 256-colour cell
	group      bool // not a flaw: a help group of 26 printable keys
	deadKey    bool // one grouped key does nothing
	noGroup    bool // the group's keys act and `?` does not list them
}

// printable are 26 chords the stub's table and verbs leave free.
const printable = "abcefghimnopruvxyz!#$%&*+,"

type rowsMsg []table.Row

// stubName is the stub's view name. It is no real view's: tools/eye_a9_check.sh
// drops its lines, so the stub can never stand in for one.
const stubName = "navstub"

// stubView is a fleet-like view that conforms to decision 7.
type stubView struct {
	flaw
	t       *table.Table
	acted   []string
	listing bool
}

func (v *stubView) Init()               {}
func (v *stubView) Table() *table.Table { return v.t }
func (v *stubView) Crumb() string       { return stubName }

// Title is read by `?` just before Keys, which is how the hidden flaw keeps
// its key out of the list.
func (v *stubView) Title() string { v.listing = v.hidden || v.noGroup; return stubName }

func (v *stubView) Update(msg any) {
	if rows, ok := msg.(rowsMsg); ok {
		v.t.SetRows(rows)
		if v.loseCursor {
			v.t.Move(-v.t.Len())
		}
	}
}

func (v *stubView) Keys() []shell.Key {
	act := func(verb string) func(shell.Ctx) {
		return func(shell.Ctx) {
			r, _ := v.t.Selected()
			if v.noRow {
				r.Key = "something"
			}
			v.acted = append(v.acted, verb+" "+r.Key)
		}
	}
	keys := []shell.Key{
		{Chord: "enter", Label: "focus", Do: act("focus")},
		{Chord: "w", Label: "watch", Do: act("watch")},
		{Chord: "s", Label: "send", Needs: "read-only build"},
		{Chord: "d", Label: "detail", Do: act("detail")},
		{Chord: "t", Label: "attach", Needs: "no typing over ssh"},
	}
	if v.transcript {
		keys = append(keys, shell.Key{Chord: "l", Label: "transcript", Needs: "needs a route: Q13"})
	}
	listing := v.listing
	v.listing = false
	if v.hidden && !listing {
		keys = append(keys, shell.Key{Chord: "z", Label: "zap", Do: act("zap")})
	}
	if v.group && !(v.noGroup && listing) {
		for _, r := range printable {
			k := shell.Key{Chord: string(r), Label: "types into the pane", Group: "printable keys",
				Do: act("type " + string(r))}
			if v.deadKey && r == 'm' {
				k.Do = func(shell.Ctx) {}
			}
			keys = append(keys, k)
		}
	}
	return keys
}

func (v *stubView) View(w, h int) string {
	if v.colour {
		return "\x1b[38;5;202mhot\x1b[0m"
	}
	if v.footer {
		return v.t.Render(w, h-1, table.Plain{}) + "\n<enter> focus  <w> watch  <q> quit"
	}
	return v.t.Render(w, h, table.Plain{})
}

func row(name, host, project, status, ctx, age string) table.Row {
	return table.Row{Key: name + "@" + host, Cells: []string{name, host, project, status, ctx, age}}
}

var rows = []table.Row{
	row("brainstem", "fabric", "galaxy-brain", "working", "41k", "12m"),
	row("eye-lead", "fox", "galaxy-brain", "idle", "63k", "2h"),
	row("getvect", "tulip-box", "getvect", "asking", "18k", "9m"),
	row("conductor", "fabric", "brainstem", "working", "77k", "3d"),
	row("skein", "tulip-box", "galaxy-brain", "done", "92k", "10m"),
}

// churn inserts above the middle row, removes above it and reorders around it.
func churn() [][]any {
	more := append([]table.Row{row("new1", "fox", "x", "idle", "1k", "1m"), row("new2", "fox", "x", "idle", "2k", "2m")}, rows...)
	less := slices.Clone(rows[1:])
	swapped := slices.Clone(rows)
	slices.Reverse(swapped)
	return [][]any{{rowsMsg(more)}, {rowsMsg(less)}, {rowsMsg(swapped)}}
}

func subject(t testing.TB, f flaw) Subject {
	reg := shell.NewRegistry()
	reg.Register(stubName, []string{"f"}, func(string) (shell.View, error) {
		tb, err := table.New([]table.Column{
			{Title: "Name", Letter: 'N', Min: 12, Flex: 2, Match: true},
			{Title: "Host", Letter: 'H', Min: 9, Flex: 1, Host: true},
			{Title: "Project", Letter: 'P', Min: 12, Flex: 1, Match: true},
			{Title: "State", Letter: 'S', Width: 8, Match: true},
			{Title: "Ctx", Letter: 'C', Width: 5},
			{Title: "Age", Letter: 'A', Width: 5},
		})
		if err != nil {
			t.Fatal(err)
		}
		return &stubView{flaw: f, t: tb}, nil
	})
	return Subject{Name: stubName, Aliases: []string{"f"}, Registry: reg, Setup: []any{rowsMsg(rows)}, Churn: churn()}
}

func TestA9Stub(t *testing.T) {
	s := subject(t, flaw{})
	Run(t, s)
	got := Check(s)
	if len(got) != 11 {
		t.Fatalf("%d results, want 11", len(got))
	}
	for _, r := range got {
		if r.Status != Pass {
			t.Error(r)
		}
	}
}

// A help group of printable keys needs no header chips and is listed by its
// one `?` line.
func TestA9Group(t *testing.T) {
	if len(printable) != 26 {
		t.Fatalf("%d printable chords, want 26", len(printable))
	}
	got := Check(subject(t, flaw{group: true}))
	if len(got) != 11 {
		t.Fatalf("%d results, want 11", len(got))
	}
	for _, r := range got {
		if r.Status != Pass {
			t.Error(r)
		}
	}
}

func TestA9Shell(t *testing.T) { RunShell(t) }

// Each flaw is caught by its check and by no other.
func TestFlaws(t *testing.T) {
	for _, c := range []struct {
		name string
		f    flaw
		want []string
		say  string
	}{
		{"unlisted key", flaw{hidden: true}, []string{"FAIL N8"}, "z acts and is not listed"},
		{"dead grouped key", flaw{group: true, deadKey: true}, []string{"FAIL N8"},
			"navstub: m is listed and does nothing"},
		{"group not listed", flaw{group: true, noGroup: true}, []string{"FAIL N8"},
			"m is in Keys() and not in ?"},
		{"footer", flaw{footer: true}, []string{"FAIL N10"}, "footer of keys"},
		{"transcript", flaw{transcript: true}, []string{"BLOCKED N7-l"}, "Q13"},
		{"verb ignores row", flaw{noRow: true}, []string{"FAIL N7"}, "nothing of that row"},
		{"cursor lost", flaw{loseCursor: true}, []string{"FAIL N12"}, "the selection moved"},
	} {
		t.Run(c.name, func(t *testing.T) {
			var got []string
			var lines []string
			for _, r := range Check(subject(t, c.f)) {
				if r.Status != Pass {
					got = append(got, fmt.Sprintf("%s %s", r.Status, r.ID))
					lines = append(lines, r.String())
				}
			}
			t.Log(strings.Join(lines, "\n"))
			if !slices.Equal(got, c.want) || !strings.Contains(strings.Join(lines, "\n"), c.say) {
				t.Fatalf("got %v %q, want %v saying %q", got, lines, c.want, c.say)
			}
		})
	}
	t.Run("colour", func(t *testing.T) {
		for _, r := range Check(subject(t, flaw{colour: true})) {
			if r.ID == "N11" && r.Status == Fail {
				return
			}
		}
		t.Fatal("a 256-colour cell passes N11")
	})
}

func TestLineFormat(t *testing.T) {
	r := Result{ID: "N7-l", View: "fleet", Status: Blocked, Detail: "Q13"}
	if r.String() != "BLOCKED N7-l Q13 fleet" {
		t.Fatal(r.String())
	}
}
