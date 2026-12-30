package main

import (
	"errors"
	"flag"
	"fmt"
	"io"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
)

// runState is `eye-go state --print | --reset`.
func runState(args []string, stdout, stderr io.Writer) int {
	flags := flag.NewFlagSet("eye-go state", flag.ContinueOnError)
	flags.SetOutput(stderr)
	doPrint := flags.Bool("print", false, "print the state as the eye reads it")
	doReset := flags.Bool("reset", false, "move the state file aside and start from the defaults")
	if err := flags.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return exitOK
		}
		return exitUsage
	}
	if flags.NArg() > 0 || *doPrint == *doReset {
		fmt.Fprintln(stderr, "usage: eye-go state --print | --reset")
		return exitUsage
	}
	store, err := state.OpenDefault()
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitFailed
	}
	if *doReset {
		backup, err := store.Reset()
		switch {
		case err != nil:
			fmt.Fprintf(stderr, "eye-go: %v\n", err)
			return exitFailed
		case backup == "":
			fmt.Fprintln(stdout, "no state file: already the defaults")
		default:
			fmt.Fprintf(stdout, "state reset; the old file is %s\n", backup)
		}
		return exitOK
	}
	doc, problems, err := store.Document()
	for _, p := range problems {
		fmt.Fprintln(stderr, p)
	}
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitFailed
	}
	stdout.Write(doc)
	return exitOK
}

// exitFailed is a state command that could not do its work.
const exitFailed = 1

// stateHistory is the shell's command history kept in the state file (State.History).
type stateHistory struct{ store *state.Store }

func (h stateHistory) Load() []string {
	s, _ := h.store.Load()
	return s.History
}

func (h stateHistory) Add(cmd string) error {
	return h.store.Update(func(s *state.State) { s.AddHistory(cmd) })
}
