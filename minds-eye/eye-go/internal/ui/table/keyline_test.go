package table

import (
	"strings"
	"testing"
)

type bracketKeys struct{}

func (bracketKeys) Paint(role, s string) string {
	if role != "key" {
		return "?" + s
	}
	return "[" + s + "]"
}

func TestKeyLinePaintsOnlyTheKeys(t *testing.T) {
	for _, want := range []string{
		"LEFT panel: [↑↓] then [enter] · RIGHT panel: [↑↓] then [w] · [tab] other panel · [?] help · [z] full size · [|] stack · [d] details",
		"LEFT panel: [f], [↑↓], [enter] · RIGHT panel: [w], then [enter] · [x] swap",
		"choose with [↑↓] or [/] and a name · [enter] puts it in this panel · [esc]: back",
		"page 1 of 2 · [↓] [↑] turn the page · [esc] closes help",
		"[esc] closes this help · [?] opens it again",
		"[enter]: open demo-game · [w]: watch · [esc]: back · [↑↓] scroll",
		"[esc]: clear filter · then [0]: all hosts · then [a]: 3 hidden",
		"a new one appears here by itself",
		"[:fleet] lists this machine's sessions",
		"LEFT panel: [↑↓] th…",
		"",
	} {
		line := strings.NewReplacer("[", "", "]", "").Replace(want)
		if got := KeyLine(bracketKeys{}, line); got != want {
			t.Errorf("got  %s\nwant %s", got, want)
		}
	}
}
