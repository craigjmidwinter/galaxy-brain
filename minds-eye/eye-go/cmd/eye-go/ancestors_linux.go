//go:build linux

package main

import (
	"os"
	"strconv"
	"strings"
)

// ancestors is the eye's own pid and its ancestors', read once from /proc, for the two-up's
// self-session check (RO-07): the fleet row whose pane pid is one of them is the session the eye
// runs inside. Nil when nothing can be read.
func ancestors() func(pid int) bool {
	set := map[int]bool{}
	pid := os.Getpid()
	for i := 0; pid > 1 && i < 128 && !set[pid]; i++ {
		set[pid] = true
		next, ok := parentOf(pid)
		if !ok {
			break
		}
		pid = next
	}
	if len(set) == 0 {
		return nil
	}
	return func(p int) bool { return set[p] }
}

// parentOf is pid's parent from /proc/<pid>/stat. The command name may hold spaces and
// parentheses, so the fields are read after its last ')'.
func parentOf(pid int) (int, bool) {
	b, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat")
	if err != nil {
		return 0, false
	}
	return parseStat(string(b))
}

func parseStat(s string) (int, bool) {
	i := strings.LastIndexByte(s, ')')
	if i < 0 {
		return 0, false
	}
	f := strings.Fields(s[i+1:])
	if len(f) < 2 {
		return 0, false
	}
	ppid, err := strconv.Atoi(f[1])
	if err != nil {
		return 0, false
	}
	return ppid, true
}
