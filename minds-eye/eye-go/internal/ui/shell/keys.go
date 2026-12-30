package shell

import (
	"fmt"
	"strconv"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// Globals are the chords the shell keeps for itself on every view
// (decision 7). Quitting is `:q` or ctrl-c, never a single key, so `q` is
// bound to nothing.
var Globals = []Chord{":", "/", "?", "esc", "ctrl+c"}

// tableNav are the cursor keys the shell gives every table.
var tableNav = []Key{
	{Chord: "up", Label: "up"},
	{Chord: "down", Label: "down"},
	{Chord: "k", Label: "up"},
	{Chord: "j", Label: "down"},
	{Chord: "pgup", Label: "page up"},
	{Chord: "pgdown", Label: "page down"},
	{Chord: "home", Label: "first row"},
	{Chord: "end", Label: "last row"},
}

// SortChord is the chord that sorts by a column's letter.
func SortChord(letter rune) Chord { return "shift+" + string(letter) }

// Reserved returns the chords a view may not bind, each with its owner:
// the globals, and on a table its cursor keys, its sort chords and, when the
// host digits are on, 0 to 9.
func Reserved(v View) map[Chord]string {
	res := map[Chord]string{}
	for _, c := range Globals {
		res[c] = "global"
	}
	if t := tableOf(v); t != nil {
		for _, k := range tableNav {
			res[k.Chord] = "table cursor"
		}
		for _, c := range t.Columns() {
			res[SortChord(c.Letter)] = "sort by " + c.Title
		}
		if t.HostDigits() {
			for d := 0; d <= 9; d++ {
				res[strconv.Itoa(d)] = "favourite host"
			}
		}
	}
	return res
}

// Validate checks a view's key table: no reserved chord used for something
// else, no chord twice, every key either does something or says why not.
// The shell refuses to show a view that fails; navtest (EC-09) runs it too.
func Validate(v View) error {
	if tab, ok := v.(Tabular); ok && tab.Table() == nil {
		return fmt.Errorf("view %q: Table() is nil", v.Title())
	}
	res := Reserved(v)
	seen := map[Chord]bool{}
	for _, k := range v.Keys() {
		if k.Chord == "" {
			return fmt.Errorf("view %q: a key has no chord", v.Title())
		}
		if owner, ok := res[k.Chord]; ok {
			return fmt.Errorf("view %q: key %q (%s) is reserved: %s", v.Title(), k.Chord, k.Label, owner)
		}
		if seen[k.Chord] {
			return fmt.Errorf("view %q: key %q is bound twice", v.Title(), k.Chord)
		}
		seen[k.Chord] = true
		if k.Do == nil && k.Needs == "" {
			return fmt.Errorf("view %q: key %q does nothing and says no reason", v.Title(), k.Chord)
		}
	}
	return nil
}

func tableOf(v View) *table.Table {
	if tab, ok := v.(Tabular); ok {
		return tab.Table()
	}
	return nil
}

// tableKeys are the keys the shell handles on a table, for `?`.
func tableKeys(t *table.Table) []Key {
	keys := append([]Key(nil), tableNav...)
	for _, c := range t.Columns() {
		keys = append(keys, Key{Chord: SortChord(c.Letter), Label: "sort by " + c.Title})
	}
	if t.HostDigits() {
		keys = append(keys, Key{Chord: "0", Label: "all hosts"})
		for i, h := range t.Favourites() {
			if i >= 9 {
				break
			}
			keys = append(keys, Key{Chord: strconv.Itoa(i + 1), Label: table.Clean(h)})
		}
	}
	return keys
}

// globalKeys are the shell's own keys, for `?`.
func globalKeys(filterable bool) []Key {
	keys := []Key{{Chord: ":", Label: "command; the names show as you type"}}
	if filterable {
		keys = append(keys, Key{Chord: "/", Label: "filter"})
	}
	keys = append(keys,
		Key{Chord: "?", Label: "keys"},
		Key{Chord: "esc", Label: "clear filter, back"},
		Key{Chord: "ctrl+c", Label: "quit, also :q"},
	)
	return keys
}
