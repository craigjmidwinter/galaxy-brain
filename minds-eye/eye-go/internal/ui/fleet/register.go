package fleet

import (
	"errors"
	"fmt"
	"slices"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// The `:fleet` and `:host` views are made after the data arrived, so the last of it is kept: a new
// view starts from it and not from nothing. Both are touched by the UI's goroutine only.
var (
	// DefaultActions are given to the views `:` makes. The two-up sets them.
	DefaultActions Actions
	latest         *Data
)

// Seed records d as the latest data. The loader's caller sends d to the shell too.
func Seed(d Data) {
	if latest == nil {
		latest = &Data{}
	}
	latest.merge(d)
}

func open(env shell.Env, host string) *View {
	o := Options{Actions: DefaultActions, Host: host, Painter: env.Painter}
	v := New(o)
	if latest != nil {
		v.Update(*latest)
	}
	return v
}

// Register adds `:fleet` (`:f`, `:sessions`) and `:host <name>` to r.
func Register(r *shell.Registry) {
	r.RegisterEnv("fleet", []string{"f", "sessions"}, func(env shell.Env, arg string) (shell.View, error) {
		if arg != "" {
			return nil, errors.New("takes no argument")
		}
		return open(env, ""), nil
	})
	r.RegisterEnv("host", nil, func(env shell.Env, arg string) (shell.View, error) {
		if arg == "" {
			return nil, errors.New("name a host")
		}
		if latest != nil && !slices.Contains(hosts(*latest), arg) {
			return nil, fmt.Errorf("no host %q", arg)
		}
		return open(env, arg), nil
	}, func(string) []string {
		if latest == nil {
			return nil
		}
		return hosts(*latest)
	})
}

func init() { Register(shell.DefaultRegistry()) }
