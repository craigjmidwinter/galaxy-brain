package main

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
)

func TestFleetUnconfigured(t *testing.T) {
	if startPreview != nil {
		t.Skip("the preview build reads the live pin instead (preview_test.go)")
	}
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", home)
	t.Setenv("APPDATA", home)
	var out, errs bytes.Buffer
	if code := run([]string{"fleet", "--json"}, &out, &errs); code != exitNoStemd || out.Len() != 0 || strings.TrimSpace(errs.String()) != noStemd {
		t.Fatalf("code %d, out %q, err %q", code, out.String(), errs.String())
	}
}

func TestFleetFromTheFake(t *testing.T) {
	fake := fakestemd.Demo()
	old := openFleet
	t.Cleanup(func() { openFleet = old })
	openFleet = func() (*stemd.Client, error) {
		return stemd.New(stemd.NewFake(fake), stemd.Options{}), nil
	}
	var out, errs bytes.Buffer
	if code := run([]string{"fleet", "--json"}, &out, &errs); code != exitOK {
		t.Fatalf("code %d: %s", code, errs.String())
	}
	var doc fleet.JSONDoc
	if err := json.Unmarshal(out.Bytes(), &doc); err != nil {
		t.Fatal(err)
	}
	if doc.Schema != "eye-fleet/1" || doc.Source != "sessions-index" || doc.All || len(doc.Rows) != 12 || len(doc.Untracked) != 0 {
		t.Fatalf("%s", out.String())
	}
	out.Reset()
	if code := run([]string{"fleet"}, &out, &errs); code != exitOK || !strings.Contains(out.String(), "brainstem") || strings.Contains(out.String(), "\x1b") {
		t.Fatalf("code %d: %s %s", code, out.String(), errs.String())
	}
	fake.AssertOnlyGET(t)
	if code := run([]string{"fleet", "extra"}, &out, &errs); code != exitUsage {
		t.Fatalf("code %d", code)
	}
}
