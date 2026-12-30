package shell

import (
	"fmt"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// stub is a view for the shell's tests: an optional table and a key table
// whose keys log what they did.
type stub struct {
	title, crumb string
	t            *table.Table
	keys         []Key
	got          []any
	filter       table.Filter
}

func (v *stub) Init()          {}
func (v *stub) Update(msg any) { v.got = append(v.got, msg) }
func (v *stub) Keys() []Key    { return v.keys }
func (v *stub) Title() string  { return v.title }
func (v *stub) Crumb() string  { return v.crumb }
func (v *stub) View(w, h int) string {
	if v.t != nil {
		return v.t.Render(w, h, table.Plain{})
	}
	return "[" + v.title + "]"
}

type tableRow = table.Row

// tabStub is a stub with a table.
type tabStub struct{ stub }

func (v *tabStub) Table() *table.Table { return v.t }

// filterStub is a non-table view that takes the filter (a mirror).
type filterStub struct{ stub }

func (v *filterStub) SetFilter(f table.Filter) { v.filter = f }

var sessions = []table.Row{
	{Key: "brainstem@fabric", Cells: []string{"brainstem", "fabric", "galaxy-brain", "working", "41%", "12m"}},
	{Key: "eye-lead@fox", Cells: []string{"eye-lead", "fox", "galaxy-brain", "idle", "63%", "2h"}},
	{Key: "getvect@tulip-box", Cells: []string{"getvect", "tulip-box", "getvect", "asking", "18%", "9m"}},
	{Key: "conductor@fabric", Cells: []string{"conductor", "fabric", "brainstem", "working", "77%", "3d"}},
	{Key: "weather@fox", Cells: []string{"weather", "fox", "encoder", "idle", "5%", "40m"}},
	{Key: "skein@tulip-box", Cells: []string{"skein", "tulip-box", "galaxy-brain", "done", "92%", "10m"}},
}

func sessionColumns() []table.Column {
	return []table.Column{
		{Title: "Name", Letter: 'N', Min: 12, Flex: 2, Match: true},
		{Title: "Host", Letter: 'H', Min: 9, Flex: 1, Host: true},
		{Title: "Project", Letter: 'P', Min: 12, Flex: 1, Match: true},
		{Title: "State", Letter: 'S', Width: 8, Match: true},
		{Title: "Ctx", Letter: 'C', Width: 5},
		{Title: "Age", Letter: 'A', Width: 5},
	}
}

func newSessionTable(t testing.TB) *table.Table {
	tb, err := table.New(sessionColumns())
	if err != nil {
		t.Fatal(err)
	}
	tb.SetRows(sessions)
	return tb
}

// world is a registry of stub views and the log their keys write.
type world struct {
	reg  *Registry
	log  []string
	hist *MemoryHistory
	now  time.Time
}

func (w *world) logKey(name string) func(Ctx) {
	return func(Ctx) { w.log = append(w.log, name) }
}

func rowKeys(w *world) []Key {
	return []Key{
		{Chord: "enter", Label: "focus", Do: w.logKey("focus")},
		{Chord: "w", Label: "watch", Do: w.logKey("watch")},
		{Chord: "s", Label: "send", Needs: "read-only build"},
		{Chord: "d", Label: "detail", Do: w.logKey("detail")},
		{Chord: "l", Label: "transcript", Do: w.logKey("transcript")},
		{Chord: "t", Label: "attach", Needs: "no typing over ssh"},
	}
}

func newWorld(t testing.TB) *world {
	w := &world{reg: NewRegistry(), hist: &MemoryHistory{}, now: time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC)}
	simple := func(name string) Factory {
		return func(arg string) (View, error) {
			if arg != "" {
				return nil, fmt.Errorf("takes no argument")
			}
			return &stub{title: name, crumb: name}, nil
		}
	}
	w.reg.Register("twoup", []string{"2"}, func(arg string) (View, error) {
		return &stub{title: "two-up", crumb: "twoup", keys: []Key{
			{Chord: "]", Label: "next", Do: w.logKey("next")},
			{Chord: "x", Label: "swap", Do: w.logKey("swap")},
		}}, nil
	})
	w.reg.Register("fleet", []string{"f"}, func(arg string) (View, error) {
		v := &tabStub{stub{title: "fleet", crumb: "fleet", t: newSessionTable(t), keys: rowKeys(w)}}
		return v, nil
	})
	w.reg.Register("asks", []string{"a"}, func(arg string) (View, error) {
		tb := newSessionTable(t)
		tb.SetHostDigits(false)
		keys := []Key{}
		for d := 1; d <= 9; d++ {
			keys = append(keys, Key{Chord: fmt.Sprint(d), Label: fmt.Sprintf("answer %d", d), Do: w.logKey(fmt.Sprintf("answer %d", d))})
		}
		return &tabStub{stub{title: "asks", crumb: "asks", t: tb, keys: keys}}, nil
	})
	w.reg.Register("runners", nil, simple("runners"))
	w.reg.Register("events", nil, func(arg string) (View, error) {
		return &filterStub{stub{title: "events", crumb: "events"}}, nil
	})
	w.reg.Register("watch", nil, func(arg string) (View, error) {
		for _, r := range sessions {
			if r.Cells[0] == arg {
				return &stub{title: "watch " + arg, crumb: "watch"}, nil
			}
		}
		if arg == "" {
			return nil, fmt.Errorf("which session?")
		}
		return nil, fmt.Errorf("no session %q", arg)
	}, func(arg string) []string {
		var out []string
		for _, r := range sessions {
			if strings.HasPrefix(r.Cells[0], arg) {
				out = append(out, r.Cells[0])
			}
		}
		return out
	})
	return w
}

func (w *world) shell(t testing.TB, extra ...func(*Options)) *Shell {
	t.Helper()
	o := Options{
		Registry:   w.reg,
		History:    w.hist,
		Favourites: []string{"fabric", "tulip-box"},
		Now:        func() time.Time { return w.now },
	}
	for _, f := range extra {
		f(&o)
	}
	s, err := New(o)
	if err != nil {
		t.Fatal(err)
	}
	s.Handle(ContextMsg{Host: "fox", Stemd: "fabric", Healthy: true, Asks: 3})
	s.Handle(StatusMsg{Conn: "stemd fabric ✓", Counts: "14 sessions · 3 asks"})
	return s
}

// press presses each chord in turn.
func press(s *Shell, chords ...Chord) {
	for _, c := range chords {
		s.Key(c)
	}
}

// typeCmd types ":" + line + enter, one chord per rune.
func typeCmd(s *Shell, line string) {
	s.Key(":")
	typeText(s, line)
	s.Key("enter")
}

func typeText(s *Shell, text string) {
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

func crumbs(s *Shell) string {
	var parts []string
	for _, v := range s.Stack() {
		parts = append(parts, v.Crumb())
	}
	return strings.Join(parts, " > ")
}
