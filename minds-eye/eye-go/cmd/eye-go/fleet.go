package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"
)

// openFleet opens the configured stemd. Tests replace it with a client of the fake.
var openFleet = func() (*stemd.Client, error) {
	path, err := stemd.ConfigPath()
	if err != nil {
		return nil, err
	}
	// No bearer source yet: pairing is EC-13's.
	return stemd.Open(path, nil, stemd.Options{})
}

// runFleet is `eye-go fleet [--all] [--json]`.
func runFleet(args []string, stdout, stderr io.Writer) int {
	flags := flag.NewFlagSet("eye-go fleet", flag.ContinueOnError)
	flags.SetOutput(stderr)
	all := flags.Bool("all", false, "every session: not live and snoozed too")
	asJSON := flags.Bool("json", false, "print the view model as "+fleet.Schema)
	if err := flags.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return exitOK
		}
		return exitUsage
	}
	if flags.NArg() > 0 {
		fmt.Fprintln(stderr, "usage: eye-go fleet [--all] [--json]")
		return exitUsage
	}
	client, err := openFleet()
	if err != nil {
		if errors.Is(err, stemd.ErrNotConfigured) {
			fmt.Fprintln(stderr, noStemd)
		} else {
			fmt.Fprintf(stderr, "eye-go: %v\n", err)
		}
		return exitNoStemd
	}
	defer client.Close()
	data, err := fleet.Load(context.Background(), client)
	if stemd.IsRefusal(err) {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitNoStemd
	}
	// A list with a part missing would read as a whole one, so any failed read fails the command.
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitFailed
	}
	if *asJSON {
		enc := json.NewEncoder(stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(fleet.Document(data, *all)); err != nil {
			fmt.Fprintf(stderr, "eye-go: %v\n", err)
			return exitFailed
		}
		return exitOK
	}
	io.WriteString(stdout, fleet.Text(data, *all))
	return exitOK
}
