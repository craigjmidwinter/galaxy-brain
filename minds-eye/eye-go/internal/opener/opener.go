// Package opener opens one web link in the platform's browser (EPIC-read-only RO-08). It is one
// of the four packages allowed to import os/exec (EC-90). The link is text an agent wrote, so it
// is checked first, and it reaches the platform's opener as exactly one argv element, never
// through a shell.
package opener

import (
	"errors"
	"net/url"
	"os/exec"
	"runtime"
	"strings"
	"unicode"
	"unicode/utf8"
)

// MaxURL is the longest link the eye opens, in bytes.
const MaxURL = 2048

// PathCut is how much of the path Display shows, in characters.
const PathCut = 60

// ErrNotWeb refuses anything that is not a plain https link. Its text is the status line's.
var ErrNotWeb = errors.New("not opening: not a web link")

// ErrHostNotASCII refuses a host with letters outside ASCII, which can pass for another host on
// screen. The eye has no punycode encoder; a host written as xn--... is opened.
var ErrHostNotASCII = errors.New("not opening: the link's host is not plain ASCII")

// Runner starts a program with its arguments.
type Runner func(name string, args ...string) error

// Opener opens links. Tests replace Run, so nothing is ever opened by them.
type Opener struct {
	GOOS string // "": runtime.GOOS
	Run  Runner // nil: start the program
}

// Check accepts only https with an ASCII host and no userinfo.
func Check(raw string) (*url.URL, error) {
	if len(raw) > MaxURL || !utf8.ValidString(raw) {
		return nil, ErrNotWeb
	}
	if strings.ContainsFunc(raw, func(r rune) bool {
		return unicode.IsSpace(r) || unicode.In(r, unicode.Cc, unicode.Cf)
	}) {
		return nil, ErrNotWeb
	}
	u, err := url.Parse(raw)
	if err != nil || u.Scheme != "https" || u.Opaque != "" || u.User != nil || u.Hostname() == "" {
		return nil, ErrNotWeb
	}
	// url.Parse decodes %-escapes in the host, so this is the host the browser would see.
	for i := 0; i < len(u.Host); i++ {
		if u.Host[i] >= utf8.RuneSelf {
			return nil, ErrHostNotASCII
		}
	}
	return u, nil
}

// Display is `<host>/<path cut to 60>`, what the confirmation shows.
func Display(u *url.URL) string {
	path := []rune(strings.TrimPrefix(u.EscapedPath(), "/"))
	if len(path) > PathCut {
		path = append(path[:PathCut-1], '…')
	}
	return u.Host + "/" + string(path)
}

// Open checks raw and hands it to the platform's opener.
func (o Opener) Open(raw string) error {
	if _, err := Check(raw); err != nil {
		return err
	}
	goos := o.GOOS
	if goos == "" {
		goos = runtime.GOOS
	}
	run := o.Run
	if run == nil {
		run = start
	}
	switch goos {
	case "darwin":
		return run("open", raw)
	case "windows":
		return run("rundll32", "url.dll,FileProtocolHandler", raw)
	}
	return run("xdg-open", raw)
}

// start runs the program without waiting and without giving it the terminal.
func start(name string, args ...string) error {
	cmd := exec.Command(name, args...)
	if err := cmd.Start(); err != nil {
		return err
	}
	go func() { _ = cmd.Wait() }()
	return nil
}
