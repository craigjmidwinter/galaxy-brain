package navtest

// The shell-level checks, against stubs of every command decision 7 names.

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// plainView is a view with no list and no keys.
type plainView struct{ name string }

func (v *plainView) Init()                {}
func (v *plainView) Update(any)           {}
func (v *plainView) View(w, h int) string { return "[" + v.name + "]" }
func (v *plainView) Keys() []shell.Key    { return nil }
func (v *plainView) Title() string        { return v.name }
func (v *plainView) Crumb() string        { return v.name }

// shellStubs registers a stub for every command of decision 7. The ones with
// an argument know one session or host.
func shellStubs() *shell.Registry {
	reg := shell.NewRegistry()
	for _, name := range []string{"twoup", "fleet", "asks", "runners", "queue", "send", "events", "help"} {
		reg.Register(name, decision7Aliases[name], func(string) (shell.View, error) {
			return &plainView{name: name}, nil
		})
	}
	for name := range argCommands {
		known := stubArg(name)
		reg.Register(name, nil, func(arg string) (shell.View, error) {
			if arg != known {
				return nil, fmt.Errorf("no match for %q", arg)
			}
			return &plainView{name: name + " " + arg}, nil
		}, func(string) []string { return []string{known} })
	}
	return reg
}

func stubArg(name string) string {
	switch {
	case name == "host":
		return "fabric"
	case argCommands[name]:
		return "brainstem"
	}
	return ""
}

// CheckShell runs N1, N2, N4, N9, N10 and N11 on the shell and its stubs.
func CheckShell() []Result {
	reg := shellStubs()
	names := []string{"twoup", "fleet", "asks", "runners", "queue", "send", "events", "help", "watch", "focus", "host"}
	var n1, n4, n9, n10, n11 []string
	note := func(to *[]string, name string, err error) {
		if err != nil {
			*to = append(*to, name+": "+err.Error())
		}
	}
	for _, name := range names {
		h := newHarness(Subject{Name: name, Arg: stubArg(name), Registry: reg})
		h.favs = favourites(nil)
		note(&n1, name, guard(h.n1))
		note(&n4, name, guard(h.n4))
		note(&n9, name, guard(h.n9))
		note(&n10, name, guard(h.n10))
		note(&n11, name, guard(h.n11))
	}
	h := newHarness(Subject{Name: "fleet", Registry: reg})
	for _, line := range []string{"nosuchview", "watch nobody"} {
		s, err := h.newShell(nil)
		if err != nil {
			n1 = append(n1, err.Error())
			break
		}
		typeCommand(s, line)
		if len(s.Stack()) != 1 || s.Message() == "" {
			n1 = append(n1, ":"+line+" does not say so and stay")
		}
	}
	join := func(id string, bad []string) Result {
		var err error
		if len(bad) > 0 {
			err = fmt.Errorf("%s", strings.Join(bad, "; "))
		}
		return result(id, "shell", err)
	}
	return []Result{
		join("N1", n1),
		result("N2", "shell", guard(h.n2)),
		join("N4", n4),
		join("N9", n9),
		join("N10", n10),
		join("N11", n11),
	}
}

// N2: Up recalls the history, and the state file carries it over a restart.
func (h *harness) n2() error {
	dir, err := os.MkdirTemp("", "navtest")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	hist := stateHistory{filepath.Join(dir, "state.json")}
	recall := func(s *shell.Shell) error {
		s.Key(":")
		for _, want := range []string{"runners", "events"} {
			s.Key("up")
			if s.Input() != want {
				return fmt.Errorf("up recalls %q, want %q", s.Input(), want)
			}
		}
		s.Key("down")
		if s.Input() != "runners" {
			return fmt.Errorf("down recalls %q, want %q", s.Input(), "runners")
		}
		s.Key("esc")
		return nil
	}
	s, err := h.newShell(hist)
	if err != nil {
		return err
	}
	typeCommand(s, "events")
	typeCommand(s, "runners")
	if err := recall(s); err != nil {
		return err
	}
	if s, err = h.newShell(hist); err != nil {
		return err
	}
	if err := recall(s); err != nil {
		return fmt.Errorf("after a restart: %v", err)
	}
	return nil
}
