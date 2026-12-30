package table

import (
	"slices"
	"testing"
)

// An empty list says which kind of empty it is and the keys out of it, as many as fit.
func TestEmptyLines(t *testing.T) {
	bare := func() *Table {
		tb := mustTable(t)
		tb.SetRows(nil)
		return tb
	}
	filtered := func(host int) *Table {
		tb := mustTable(t)
		tb.SetFavourites([]string{"fox"})
		if err := tb.PickHost(host); err != nil {
			t.Fatal(err)
		}
		tb.SetFilter(ParseFilter("zzz"))
		return tb
	}
	stale := bare() // a filter left on when the last row went
	stale.SetFilter(ParseFilter("bra"))
	old := []Row{{Key: "h", Cells: []string{"zzz-old", "fabric"}}}
	for _, c := range []struct {
		name string
		tb   *Table
		e    Empty
		w    int
		want []string
	}{
		{"unread", bare(), Empty{What: "sessions", Unread: true}, 58, []string{"sessions: waiting for stemd", ":q quits"}},
		{"failed", bare(), Empty{What: "sessions", Unread: true, Why: "no answer"}, 58,
			[]string{"sessions not read: no answer", "trying again by itself · :q quits"}},
		{"not served", bare(), Empty{What: "messages", Unread: true, Why: NotServed}, 58,
			[]string{"messages: not available from this stemd", "esc: back"}},
		{"none", bare(), Empty{What: "sessions", Hint: "wait"}, 58, []string{"no sessions", "wait"}},
		{"defaults", bare(), Empty{None: "only old", Hint: "wait", Hidden: old}, 58, []string{"only old", "a: show 1 hidden"}},
		{"defaults, filter left on", stale, Empty{None: "only old", Hidden: old}, 58,
			[]string{"only old", "esc: clear filter · then a: show 1 hidden"}},
		{"not served, filter left on", stale, Empty{What: "messages", Why: NotServed}, 58,
			[]string{"messages: not available from this stemd", "esc: clear filter · then esc: back"}},
		{"host and filter", filtered(1), Empty{What: "sessions", Hidden: old}, 58,
			[]string{"no sessions on fox match /zzz", "esc: clear filter · then 0: all hosts"}},
		{"narrow", filtered(1), Empty{What: "sessions"}, 20, []string{"no sessions on fox …", "esc: clear filter"}},
		{"filter over a hidden row", filtered(0), Empty{What: "sessions", Hidden: old}, 58,
			[]string{"no sessions match /zzz", "esc: clear filter · then a: 1 hidden"}},
	} {
		if got := c.tb.EmptyLines(c.e, c.w, 5, Plain{}); !slices.Equal(got, c.want) {
			t.Errorf("%s: %q, want %q", c.name, got, c.want)
		}
	}
}
