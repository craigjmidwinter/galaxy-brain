// Package shell is the eye's root model (EPIC-eye-core decisions 7, 12 and
// 13; story EC-06): the view stack, `:` command mode, the `/` filter, the
// key-hint header, the breadcrumbs and the status line.
//
// The shell is the only code that receives a key message. Bubble Tea's types
// appear in one file, tea.go, which converts them to the eye's own chords
// (decision 2). Everything else here is pure: Key, Handle and Render take no
// terminal, no network and no clock but the one injected.
//
// Three optional interfaces let the view on top of the stack, and no other,
// take over parts of the screen (story EC-06b). A view that implements none
// is drawn as the shell always draws it:
//   - Headliner replaces the header's first line;
//   - Screener replaces the whole screen (keys still reach the shell);
//   - HelpNoter adds lines under the `?` key list.
//
// One exception: the root view's Screener is also asked while other views
// cover it, so that a terminal too small for the eye says so whatever is on
// top (story EC-06c).
//
// Story EC-06c also added, all optional: RegisterAction, a `:` command that
// acts and pushes no view; Key.Group, one `?` line for many keys; and
// RegisterEnv and PainterOf, the user's painter for pushed views.
//
// What Headline and Screen return may carry SGR styles, as View's output
// does. The shell replaces every other control character and cuts each line
// to the terminal's width; strings from stemd must still pass sanitize first.
package shell

import (
	"fmt"
	"sort"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// A Chord names one key press in the eye's own terms: a single printable
// rune ("w", "?"), "shift+X" for an upper-case letter, or a name: "enter",
// "esc", "tab", "shift+tab", "backspace", "space", "up", "down", "left",
// "right", "pgup", "pgdown", "home", "end", "delete", "ctrl+<x>", "alt+<x>".
type Chord = string

// Key is one entry of a view's key table: the only way a view handles a key.
// `?` and the header's hints are drawn from the same table.
type Key struct {
	Chord Chord
	Label string
	// Help, when set, is what `?` says in place of Label. Write "left panel" and "right panel":
	// `?` puts in the names a PanelNamer root gives them. Where it ends in one of them, the chip
	// of enter or w is that panel's name.
	Help string
	// Do runs on the key. It gets the shell to push, pop, jump and flash.
	Do func(Ctx)
	// Needs, when set, says why this build or device cannot do it (`needs
	// eye-act`, `read-only build`). The key has no chip in the header; `?`
	// lists it with the reason, and pressing it says the reason.
	Needs string
	// Group, when set, puts the key in a help group of that name ("printable
	// keys"): `?` draws the whole group as one line, the name then the Label
	// (and Needs) of the group's first key, and the header shows no chip for
	// any of its keys. The keys themselves work as ever.
	Group string
	// Hint orders the header's chips and the lines of `?`: 1 comes first, 0
	// is table order after those. Below 0 the key has no chip, only its line
	// in `?`, and the header says there is more.
	Hint int
}

// Ctx is what a key's Do may ask of the shell.
type Ctx interface {
	// Push shows v on top of the stack.
	Push(v View)
	// Pop goes back one view; at the root it does nothing.
	Pop()
	// Jump runs a command line as if typed after ':' ("watch brainstem").
	Jump(line string)
	// Flash shows a transient message in the status line.
	Flash(msg string)
}

// View is one screen of the eye. A view never sees a key message: its keys
// are its Keys() table, and Update receives data messages only.
type View interface {
	Init()
	Update(msg any)
	View(w, h int) string
	Keys() []Key
	Title() string
	Crumb() string
}

// Tabular is a view whose body is a table. The shell applies the filter, the
// shift sorts, the favourite-host digits and the cursor keys to it.
type Tabular interface {
	Table() *table.Table
}

// Counter is a Tabular view that says what its rows are (plural) and how many more its defaults
// hide. ok is false while the list, or part of it, was not read: then no count is drawn.
type Counter interface {
	Count() (what string, hidden int, ok bool)
}

// Filterable is a view that is not a table but takes the `/` filter (a
// mirror searches its scrollback with it).
type Filterable interface {
	SetFilter(f table.Filter)
}

// FilterTexter is a view whose filter depends on what in it has the keyboard
// (the two-up: each side has its own). `/` edits, esc clears and the filter
// line shows the text it reports, not the last one typed on the view.
type FilterTexter interface {
	FilterText() string
}

// FilterChooser is a Filterable view that has nothing to filter at times (the
// two-up, with the keyboard on its empty side): then `/` is not offered.
type FilterChooser interface {
	CanFilter() bool
}

// FilterWatcher is a view told when the `/` line opens on it and closes, so
// that what it says about typing is true in both.
type FilterWatcher interface {
	FilterOpen(open bool)
}

// Headliner is a view that may draw the header's first line itself. When ok,
// line replaces it for a terminal of w by h; the header keeps its height, so
// the body and its mouse offsets do not move.
type Headliner interface {
	Headline(w, h int) (line string, ok bool)
}

// Screener is a view that may draw the whole terminal of w by h itself: when
// ok, there is no header, breadcrumb, prompt or status line. It is asked
// before the shell's own size check.
//
// The top view is asked first, then the root view even when it is covered.
// A root view must therefore return ok only for a terminal too small to use,
// never to take the screen for something of its own that a pushed view
// should be able to cover.
type Screener interface {
	Screen(w, h int) (screen string, ok bool)
}

// HelpNoter is a view with notes for `?`: plain lines drawn under its keys.
type HelpNoter interface {
	HelpNotes() []string
}

// HelpLeader is a view with lines for the top of `?`, above its keys: how to do the main thing.
type HelpLeader interface {
	HelpLead() []string
}

// PanelNamer is a root view with two panels: what they are called as they lie now ("top", "bottom").
type PanelNamer interface {
	PanelNames() (work, watch string)
}

// Footer is a view with one line of plain words for the prompt line while nothing is typed there.
// Decision 7 has no footer of keys; the two-up's is the operator's own request (2026-12-23).
type Footer interface {
	Footer(w int) string
}

// Factory makes a view for a `:` command. arg is the rest of the command
// line ("" for none); an argument that matches nothing is an error, which
// the shell shows, and the view stays where it was.
type Factory func(arg string) (View, error)

// Env is what a factory registered with RegisterEnv is made with.
type Env struct {
	// Painter is the user's skin (without colour under NO_COLOR, if the
	// shell's was made so).
	Painter table.Painter
}

// EnvFactory is a Factory that is also given the shell's Env.
type EnvFactory func(env Env, arg string) (View, error)

// PainterOf is the user's painter, for a key's Do (or an Action) that makes a
// view to push. It is nil when c is not the shell (a test's fake), which a
// view reads as "use your default".
func PainterOf(c Ctx) table.Painter {
	if p, ok := c.(interface{ Painter() table.Painter }); ok {
		return p.Painter()
	}
	return nil
}

// PanelsOf is what home's two panels are called now, for a key's Do that says which one it filled.
func PanelsOf(c Ctx) (work, watch string) {
	if s, ok := c.(interface{ Stack() []View }); ok {
		if n, ok := s.Stack()[0].(PanelNamer); ok {
			return n.PanelNames()
		}
	}
	return "left", "right"
}

// Action is a `:` command that acts and pushes no view: the operator stays
// where they are unless the action itself pops or jumps through c. An error
// is shown as "<name>: <error>" and the command is not remembered; otherwise
// the line as typed goes into the history, and nothing the action Jumps to
// does. arg is as for a Factory.
type Action func(c Ctx, arg string) error

// Completer offers completions of an argument for Tab.
type Completer func(arg string) []string

type entry struct {
	name     string
	aliases  []string
	factory  EnvFactory // nil for an action
	action   Action     // nil for a view
	complete Completer
}

// Registry holds the views `:` can name. Views add themselves from their own
// init through Register (decision 13); no story edits a shared list.
type Registry struct {
	entries []*entry
	byName  map[string]*entry
}

// NewRegistry returns an empty registry (tests use their own).
func NewRegistry() *Registry { return &Registry{byName: map[string]*entry{}} }

var defaultRegistry = NewRegistry()

// DefaultRegistry is the registry Register fills.
func DefaultRegistry() *Registry { return defaultRegistry }

// Register adds a view to the default registry. Call it from the view
// package's init. complete, when given, completes the view's argument.
func Register(name string, aliases []string, f Factory, complete ...Completer) {
	defaultRegistry.Register(name, aliases, f, complete...)
}

// RegisterEnv is Register for a view that wants the shell's Env (the user's
// painter).
func RegisterEnv(name string, aliases []string, f EnvFactory, complete ...Completer) {
	defaultRegistry.RegisterEnv(name, aliases, f, complete...)
}

// RegisterAction adds a command that acts without pushing a view. It shares
// the views' names, aliases and Tab completion.
func RegisterAction(name string, aliases []string, a Action, complete ...Completer) {
	defaultRegistry.RegisterAction(name, aliases, a, complete...)
}

// quitNames are the shell's own commands.
var quitNames = []string{"q", "quit"}

// Register adds a view. A name taken twice, a name of the shell's own, or a
// nil factory is a programming error and panics at init.
func (r *Registry) Register(name string, aliases []string, f Factory, complete ...Completer) {
	var ef EnvFactory
	if f != nil {
		ef = func(_ Env, arg string) (View, error) { return f(arg) }
	}
	r.RegisterEnv(name, aliases, ef, complete...)
}

// RegisterEnv is Register with an EnvFactory.
func (r *Registry) RegisterEnv(name string, aliases []string, f EnvFactory, complete ...Completer) {
	if f == nil {
		panic(fmt.Sprintf("shell: view %q registered without a factory", name))
	}
	r.add(&entry{name: name, aliases: append([]string(nil), aliases...), factory: f}, complete)
}

// RegisterAction adds a command that acts without pushing a view.
func (r *Registry) RegisterAction(name string, aliases []string, a Action, complete ...Completer) {
	if a == nil {
		panic(fmt.Sprintf("shell: command %q registered without an action", name))
	}
	r.add(&entry{name: name, aliases: append([]string(nil), aliases...), action: a}, complete)
}

func (r *Registry) add(e *entry, complete []Completer) {
	name, aliases := e.name, e.aliases
	if len(complete) > 0 {
		e.complete = complete[0]
	}
	for _, n := range append([]string{name}, aliases...) {
		if n == "" || strings.ContainsAny(n, " \t") {
			panic(fmt.Sprintf("shell: view %q: bad name or alias %q", name, n))
		}
		for _, q := range quitNames {
			if n == q {
				panic(fmt.Sprintf("shell: view %q: %q is the shell's own command", name, n))
			}
		}
		if _, dup := r.byName[n]; dup {
			panic(fmt.Sprintf("shell: view name or alias %q registered twice", n))
		}
		r.byName[n] = e
	}
	r.entries = append(r.entries, e)
}

func (r *Registry) lookup(name string) (*entry, bool) {
	e, ok := r.byName[name]
	return e, ok
}

// Names returns every command name and alias, the shell's own included,
// sorted.
func (r *Registry) Names() []string {
	out := append([]string(nil), quitNames...)
	for n := range r.byName {
		out = append(out, n)
	}
	sort.Strings(out)
	return out
}
