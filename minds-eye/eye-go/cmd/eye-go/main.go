// Command eye-go is the Go eye (minds-eye/eye-go; plan EPIC-eye-core).
//
// EC-01 builds the skeleton: --version, and the refusal to start with no
// stemd configured (EPIC-eye-core decision 4). RO-04 adds --demo, the whole UI
// against an in-process fake. RO-16 adds the preview (preview.go, build tag
// `preview` only): the same UI over the live pin's 127.0.0.1:7431. Every other
// behaviour arrives with its own story.
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"runtime/debug"
	"strings"
)

// Set by tools/eye_build.sh through -ldflags -X.
var (
	version = "dev"
	commit  = "unknown"
)

// noStemd is decision 4's line, word for word. The eye does not guess a
// transport: a socket that exists is not a reason to use it.
const noStemd = "no stemd configured: run eye-go config --unix on the conductor host, or eye-go pair on a device"

// startPreview is the preview's start (preview.go sets it, under the `preview`
// build tag only). Nil in every gated build: startup is decision 4's.
var startPreview func(firstOut bool, stdout, stderr io.Writer) int

// Exit codes.
const (
	exitOK      = 0
	exitUsage   = 2
	exitNoStemd = 3
)

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	flags := flag.NewFlagSet("eye-go", flag.ContinueOnError)
	flags.SetOutput(stderr)
	showVersion := flags.Bool("version", false, "print the version, commit, target and build tags, then exit")
	demo := flags.Bool("demo", false, "run the eye against invented data in-process: no config, no network")
	firstOut := flags.Bool("exit-after-first-frame", false, "with --demo (or in the preview): draw the first frame and exit (the startup check)")
	if err := flags.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return exitOK
		}
		return exitUsage
	}
	if *showVersion {
		fmt.Fprintln(stdout, versionLine())
		return exitOK
	}
	if *demo {
		if flags.NArg() > 0 {
			fmt.Fprintln(stderr, "usage: eye-go --demo [--exit-after-first-frame]")
			return exitUsage
		}
		return runDemo(*firstOut, stdout, stderr)
	}
	if *firstOut && startPreview == nil {
		fmt.Fprintln(stderr, "eye-go: --exit-after-first-frame needs --demo")
		return exitUsage
	}
	switch flags.Arg(0) {
	case "state":
		return runState(flags.Args()[1:], stdout, stderr)
	case "fleet":
		return runFleet(flags.Args()[1:], stdout, stderr)
	case "watch":
		return runWatch(flags.Args()[1:], stdout, stderr)
	case "focus":
		return runFocus(flags.Args()[1:], stdout, stderr)
	case "watchlist":
		return runWatchlist(flags.Args()[1:], stdout, stderr)
	}
	if flags.NArg() > 0 {
		fmt.Fprintf(stderr, "eye-go: unknown command %q\n", flags.Arg(0))
		return exitUsage
	}
	if startPreview != nil {
		return startPreview(*firstOut, stdout, stderr)
	}

	// A config naming the tunnel runs the eye over it (EC-04f); any other transport is refused
	// until EC-13 wires it.
	return runConfigured(false, stdout, stderr)
}

// versionLine is `eye-go <VERSION> <commit> <goos>/<goarch>`, followed by
// `tags: <tags>` when the binary was built with any. The tags are how an
// installer and `doctor` tell a release build from a test build (G9).
func versionLine() string {
	line := fmt.Sprintf("eye-go %s %s %s/%s", version, commit, runtime.GOOS, runtime.GOARCH)
	if tags := buildTags(); tags != "" {
		line += " tags: " + tags
	}
	return line
}

// buildTags reads the -tags setting the toolchain records in the binary.
func buildTags() string {
	info, ok := debug.ReadBuildInfo()
	if !ok {
		return ""
	}
	for _, s := range info.Settings {
		if s.Key == "-tags" {
			return strings.TrimSpace(s.Value)
		}
	}
	return ""
}

// configPath is where `eye-go config` and `eye-go pair` write the transport:
// ~/.config/eye/config.json, or %APPDATA%\eye\config.json on Windows.
func configPath() (string, error) {
	if runtime.GOOS == "windows" {
		dir := os.Getenv("APPDATA")
		if dir == "" {
			return "", errors.New("APPDATA is not set")
		}
		return filepath.Join(dir, "eye", "config.json"), nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".config", "eye", "config.json"), nil
}
