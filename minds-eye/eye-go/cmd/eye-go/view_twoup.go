package main

import (
	"errors"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/twoup"
)

// home is the two-up, the root of the view stack (RO-04, decision 1). runUI makes it with the
// wiring's options before the shell asks for it; anything else gets a bare one.
var home *twoup.View

func homeView() *twoup.View {
	if home == nil {
		home = twoup.New(twoup.Options{})
	}
	return home
}

// `:twoup` (`:2`) registers itself as the home view; internal/ui/shell is not edited.
func init() { twoup.Register(shell.DefaultRegistry(), homeView) }

// `:focus <session>[@host]` is `enter` on the fleet's row from anywhere (RO-07's own switch: the
// work side is armed at once) and ends at the two-up. `:watch` is `w` there, for the watch side; an
// ask's `w` runs it. `:help` is `?` by name (decision 7). None pushes a command view (EC-06c).
func init() {
	shell.RegisterAction("focus", nil, focusCommand, func(string) []string { return homeView().Sessions() })
	shell.RegisterAction("watch", nil, watchCommand, func(string) []string { return homeView().Sessions() })
	shell.RegisterAction("help", nil, helpCommand)
}

// focusCommand reads its target as `eye-go focus` does (verbs.go).
func focusCommand(c shell.Ctx, arg string) error { return onSession(c, arg, homeView().FocusSession) }

func watchCommand(c shell.Ctx, arg string) error { return onSession(c, arg, homeView().WatchSession) }

func onSession(c shell.Ctx, arg string, do func(shell.Ctx, stemd.Target) error) error {
	if arg == "" {
		return errors.New("name a session")
	}
	t, err := parseTarget(arg)
	if err != nil {
		return err
	}
	return do(c, t)
}

// helpCommand presses `?`, which only the shell can answer: the help is its own view.
func helpCommand(c shell.Ctx, arg string) error {
	if arg != "" {
		return errors.New("takes no argument")
	}
	k, ok := c.(interface{ Key(shell.Chord) })
	if !ok {
		return errors.New("no help here")
	}
	k.Key("?")
	return nil
}
