package main

// `eye-go watch <session>[@host]` (RO-11): one full-terminal mirror and nothing else. It is the
// two-up's own mirror, header and subscription with only that side drawn, in a shell whose one
// view it is: `:q` and ctrl-c quit, `q` is bound to nothing.

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"sync/atomic"
	"unicode"
	"unicode/utf8"

	tea "github.com/charmbracelet/bubbletea"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/mirror"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/twoup"
)

const watchUsage = "usage: eye-go watch <session>[@host]"

// headerMark leads the header's host name. The readonly build sets it to RO (readonly.go).
var headerMark string

// markHost puts headerMark first, where the header's truncation cannot cut it off.
func markHost(host string) string {
	switch {
	case headerMark == "":
		return host
	case host == "":
		return headerMark
	}
	return headerMark + " · " + host
}

// watchClient is the configured stemd as `watch` reads it: the tunnel (EC-04f); any other
// transport has no client yet (EC-13 wires it). Tests put the in-process fake here.
var watchClient = func() (src uiSource, header shell.ContextMsg, done func(), ok bool) {
	c, h, ok := openTunnel(watchStderr)
	if !ok {
		return nil, shell.ContextMsg{}, nil, false
	}
	statusBanner = tunnelNotes
	return c, tunnelContext(h), c.Close, true
}

// watchStderr is where watchClient says why it has no client: runWatch's stderr.
var watchStderr io.Writer = os.Stderr

func runWatch(args []string, stdout, stderr io.Writer) int {
	watchStderr = stderr
	if len(args) != 1 {
		fmt.Fprintln(stderr, watchUsage)
		return exitUsage
	}
	target, err := parseTarget(args[0])
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n%s\n", err, watchUsage)
		return exitUsage
	}
	src, header, done, ok := watchClient()
	if !ok {
		if startPreview != nil {
			return noClient(stderr) // the preview's own words, as before EC-04f
		}
		return exitNoStemd // openTunnel said why
	}
	defer done()
	return watchUI(src, header, target, stdout, stderr, tea.WithAltScreen())
}

// noClient is the refusal of a command that needs stemd, in the words main uses.
func noClient(stderr io.Writer) int {
	if path, err := configPath(); err == nil {
		if _, err := os.Stat(path); err == nil {
			fmt.Fprintf(stderr, "eye-go: %s names a stemd, but this build has no stemd client yet\n", path)
			return exitNoStemd
		}
	}
	fmt.Fprintln(stderr, noStemd)
	return exitNoStemd
}

// parseTarget reads `session` or `session@host`.
func parseTarget(arg string) (stemd.Target, error) {
	session, host := arg, ""
	if i := strings.LastIndex(arg, "@"); i >= 0 {
		session, host = arg[:i], arg[i+1:]
		if !validName(host) {
			return stemd.Target{}, fmt.Errorf("bad host in %q", arg)
		}
	}
	if !validName(session) {
		return stemd.Target{}, errors.New("bad or empty session name")
	}
	return stemd.Target{Session: stemd.Name(session), Host: stemd.Name(host)}, nil
}

// validName is what state.json keeps: short, printable UTF-8 (internal/state).
func validName(s string) bool {
	if s == "" || len(s) > 256 || !utf8.ValidString(s) {
		return false
	}
	for _, r := range s {
		if unicode.IsControl(r) || unicode.Is(unicode.Cf, r) || r == utf8.RuneError {
			return false
		}
	}
	return true
}

// watchView is the shell's only view under `watch`: the two-up's work side, alone.
type watchView struct {
	two   *twoup.View
	paint table.Painter
}

func (v *watchView) Init()                    {}
func (v *watchView) Title() string            { return "watch" }
func (v *watchView) Crumb() string            { return "watch" }
func (v *watchView) Update(msg any)           { v.two.Update(msg) }
func (v *watchView) Keys() []shell.Key        { return v.two.Occupant(twoup.Work).Keys() }
func (v *watchView) SetFilter(f table.Filter) { v.two.SetFilter(f) }
func (v *watchView) FilterText() string       { return v.two.FilterText() }

// goneHint follows the mirror's "gone" line (twoup.GoneLine). The two-up's own hint names keys that
// `watch` does not have, so it is replaced.
const goneHint = "  waiting for it to come back; :q quits"

func (v *watchView) View(w, h int) string {
	side := v.two.Occupant(twoup.Work)
	body := side.Body(max(w-2, 0), max(h-2, 0))
	for i := 0; i+1 < len(body); i++ {
		if strings.Contains(body[i], twoup.GoneLine) {
			body[i+1] = table.Truncate(goneHint, max(w-2, 0))
		}
	}
	return mirror.DrawBox(v.paint, side.Title(), body, w, h, "pane.work")
}

// watchUI runs one mirror of target until :q or ctrl-c. It persists nothing.
func watchUI(src uiSource, header shell.ContextMsg, target stemd.Target, stdout, stderr io.Writer, more ...tea.ProgramOption) int {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	skin, skinWarning := loadSkin()
	var prog atomic.Pointer[tea.Program]
	send := func(m any) {
		if p := prog.Load(); p != nil {
			p.Send(m)
		}
	}
	store := &memoryStore{s: state.Default()}
	store.s.TwoUp.Work = state.Target{Session: string(target.Session), Host: string(target.Host)}
	var sub twoup.Sub
	two := twoup.New(twoup.Options{
		Painter: skin,
		Store:   store,
		Subscribe: func(t stemd.Target) twoup.Sub {
			sub = mirror.NewRunner(ctx, src, t, send, mirror.RunnerOptions{})
			return sub
		},
	})
	defer two.Close()

	reg := shell.NewRegistry()
	view := &watchView{two: two, paint: skin}
	reg.Register("watching", nil, func(string) (shell.View, error) { return view, nil })
	s, err := shell.New(shell.Options{Registry: reg, Root: "watching", Skin: &skin, SkinWarning: skinWarning})
	if err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitFailed
	}
	header.Host = markHost(header.Host)
	prime, stop := context.WithTimeout(ctx, primeFor)
	st := apply(s, read(prime, src), header, status{})
	stop()

	opts := append([]tea.ProgramOption{tea.WithOutput(stdout)}, more...)
	p := tea.NewProgram(&uiModel{inner: shell.NewModel(s), s: s, base: header, title: "eye-go watch", termH: 24, status: st}, opts...)
	prog.Store(p)
	sub.Show()
	go loop(ctx, src, send)
	if _, err := p.Run(); err != nil {
		fmt.Fprintf(stderr, "eye-go: %v\n", err)
		return exitFailed
	}
	return exitOK
}
