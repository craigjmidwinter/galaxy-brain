package main

import (
	"bytes"
	"strings"
	"testing"
)

func TestStateCommand(t *testing.T) {
	isolate(t)
	for _, c := range []struct {
		args []string
		code int
		out  string
	}{
		{[]string{"state", "--print"}, exitOK, `"version": 1`},
		{[]string{"state", "--reset"}, exitOK, "no state file"},
		{[]string{"state"}, exitUsage, ""},
		{[]string{"state", "--print", "--reset"}, exitUsage, ""},
	} {
		var out, errb bytes.Buffer
		if code := run(c.args, &out, &errb); code != c.code {
			t.Fatalf("%v: exit %d, stderr %q", c.args, code, errb.String())
		}
		if !strings.Contains(out.String(), c.out) {
			t.Fatalf("%v: stdout %q", c.args, out.String())
		}
	}
}
