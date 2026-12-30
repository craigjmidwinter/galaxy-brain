//go:build linux

package main

import (
	"os"
	"testing"
)

func TestAncestorsHoldSelfAndParent(t *testing.T) {
	is := ancestors()
	if is == nil {
		t.Fatal("no ancestors read from /proc")
	}
	if !is(os.Getpid()) || !is(os.Getppid()) {
		t.Fatalf("own pid %d or parent %d missing", os.Getpid(), os.Getppid())
	}
	if is(-5) {
		t.Fatal("a pid that is not an ancestor matched")
	}
}

func TestParseStat(t *testing.T) {
	for in, want := range map[string]int{
		"42 (sh) S 7 42 42 0":   7,
		"43 (a b) c)) R 9 1 1":  9,
		"44 (x":                 -1,
		"45 (y) S notanumber 1": -1,
	} {
		got, ok := parseStat(in)
		if (want < 0) == ok || (ok && got != want) {
			t.Errorf("parseStat(%q) = %d, %v; want %d", in, got, ok, want)
		}
	}
}
