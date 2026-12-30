package fleet

import (
	"testing"
)

// shift+C sorts by the ctx column with "-" (not served) last in both directions (LEAD-AMENDMENTS,
// RO-01; RO-90): the remote sessions serve no ctx_tokens.
func TestCtxSortDashLastBothWays(t *testing.T) {
	s, v := launch(t, demo(t))
	s.Key("a")
	for i, dir := range []string{"ascending", "descending"} {
		s.Key("shift+C")
		if _, desc := v.tab.SortState(); desc != (i == 1) {
			t.Fatalf("%s: the table says desc=%v", dir, desc)
		}
		var cells []string
		for _, r := range v.tab.Visible() {
			cells = append(cells, r.Cells[colCtx])
		}
		dash := false
		served := 0
		for _, c := range cells {
			switch {
			case c == "-":
				dash = true
			case dash:
				t.Fatalf("%s: %q after a -: %q", dir, c, cells)
			default:
				served++
			}
		}
		if !dash || served < 2 {
			t.Fatalf("%s: the demo should have both: %q", dir, cells)
		}
		first, second := v.tab.Visible()[0].Cells[colCtx], v.tab.Visible()[1].Cells[colCtx]
		if a, b := amount(first, map[byte]float64{'k': 1000}), amount(second, map[byte]float64{'k': 1000}); (i == 0 && a > b) || (i == 1 && a < b) {
			t.Fatalf("%s: %q then %q", dir, first, second)
		}
	}
}
