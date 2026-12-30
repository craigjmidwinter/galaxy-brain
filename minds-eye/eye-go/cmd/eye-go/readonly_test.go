//go:build readonly

package main

import (
	"bytes"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
)

// The symbol-table half of the readonly rule is tools/eye_readonly_symbols.sh.
func TestReadonlyHeader(t *testing.T) {
	isolate(t)
	var out, errb bytes.Buffer
	if code := run([]string{"--demo", "--exit-after-first-frame"}, &out, &errb); code != exitOK {
		t.Fatalf("exit %d, stderr %q", code, errb.String())
	}
	if !strings.Contains(out.String(), "RO · demo data") {
		t.Fatalf("no RO in the header:\n%q", out.String())
	}
}

// RO-90: the readonly build's header draws no `<s> send` chip (it is a build that has no send), on
// the two-up's fleet side and on `:fleet`; `t attach` has no chip either.
func TestReadonlyNoSendChip(t *testing.T) {
	m := uiOver(t, fakestemd.Demo(), state.TwoUp{Watching: state.Target{Session: "brainstem"}})
	for _, where := range []string{"two-up", ":fleet"} {
		if where == ":fleet" {
			m.s.Jump("fleet")
			m.round()
		}
		f := screenOf(m.s, 160, 48)
		header := strings.Join(strings.Split(f, "\n")[:3], "\n")
		if strings.Contains(header, "<s> send") || strings.Contains(header, "<t>") || !strings.Contains(header, "<w> right panel") {
			t.Errorf("%s header:\n%s", where, header)
		}
		for _, k := range m.s.Top().Keys() {
			if k.Chord == "s" && k.Label == "send" {
				t.Errorf("%s lists %q", where, k.Label)
			}
		}
	}
}
