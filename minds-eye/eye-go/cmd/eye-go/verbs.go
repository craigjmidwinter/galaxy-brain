package main

// `eye-go focus` and `eye-go watchlist` (RO-11; PARITY A5, A6): they edit the two-up's targets
// in the eye's own state file and talk to nothing. The two-up reads them when it next starts.

import (
	"fmt"
	"io"
	"strings"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
)

const (
	focusUsage     = "usage: eye-go focus <session>[@host]"
	watchlistUsage = `usage: eye-go watchlist <session>[@host],...   ("" empties the list)`
)

// runFocus saves the work-side target for the next start.
func runFocus(args []string, stdout, stderr io.Writer) int {
	if len(args) != 1 {
		fmt.Fprintln(stderr, focusUsage)
		return exitUsage
	}
	t, err := parseTarget(args[0])
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n%s\n", err, focusUsage)
		return exitUsage
	}
	work := state.Target{Session: string(t.Session), Host: string(t.Host), At: time.Now()}
	if code := saveState(stderr, func(s *state.State) { s.TwoUp.Work = work }); code != exitOK {
		return code
	}
	fmt.Fprintf(stdout, "work side at the next start: %s\n", args[0])
	return exitOK
}

// runWatchlist replaces the watch list.
func runWatchlist(args []string, stdout, stderr io.Writer) int {
	if len(args) != 1 {
		fmt.Fprintln(stderr, watchlistUsage)
		return exitUsage
	}
	var list []state.Target
	var names []string
	if args[0] != "" {
		for _, name := range strings.Split(args[0], ",") {
			t, err := parseTarget(name)
			if err != nil {
				fmt.Fprintf(stderr, "eye-go: %v\n%s\n", err, watchlistUsage)
				return exitUsage
			}
			list = append(list, state.Target{Session: string(t.Session), Host: string(t.Host)})
			names = append(names, name)
		}
	}
	if code := saveState(stderr, func(s *state.State) { s.TwoUp.Watch = list }); code != exitOK {
		return code
	}
	if len(names) == 0 {
		fmt.Fprintln(stdout, "watch list emptied")
		return exitOK
	}
	fmt.Fprintf(stdout, "watch list: %s\n", strings.Join(names, ", "))
	return exitOK
}

func saveState(stderr io.Writer, change func(*state.State)) int {
	store, err := state.OpenDefault()
	if err == nil {
		err = store.Update(change)
	}
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitFailed
	}
	return exitOK
}
