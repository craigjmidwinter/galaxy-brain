package shell

import (
	"fmt"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// MaxStack is the view stack's cap, the root included.
const MaxStack = 16

// FlashFor is how long a transient message stays.
const FlashFor = 5 * time.Second

// History keeps the `:` command history across restarts. The shell defines
// it so as not to depend on internal/state; the wiring adapts state.Store to
// it (Load: State.History; Add: Store.Update with State.AddHistory). Only
// commands the shell recognised are added.
type History interface {
	Load() []string // oldest first
	Add(cmd string) error
}

// MemoryHistory is a History in memory, for tests and for a build with no
// state file.
type MemoryHistory struct{ Lines []string }

// Load returns the lines, oldest first.
func (m *MemoryHistory) Load() []string { return append([]string(nil), m.Lines...) }

// Add appends a line, keeping the last MaxHistory.
func (m *MemoryHistory) Add(cmd string) error {
	m.Lines = append(m.Lines, cmd)
	if n := len(m.Lines) - MaxHistory; n > 0 {
		m.Lines = append([]string(nil), m.Lines[n:]...)
	}
	return nil
}

// MaxHistory is how many commands the history keeps.
const MaxHistory = 50

// Mode is what the keyboard is doing.
type Mode int

const (
	ModeNormal  Mode = iota
	ModeCommand      // typing after ':'
	ModeFilter       // typing after '/'
)

// ContextMsg sets the header's context: this host, the stemd the eye talks
// to and its health, and the count of open asks. The strings must already
// have passed sanitize (they come from stemd).
type ContextMsg struct {
	Host       string
	Stemd      string
	Healthy    bool
	Asks       int
	AsksUnread bool // no read of the asks has succeeded yet: Asks is not a count
}

// StatusMsg sets the status line's two lasting slots: the connection
// (`stemd fabric ✓`, `reconnecting 12s`) and the counts (`14 sessions ·
// 3 asks`).
type StatusMsg struct {
	Conn   string
	Counts string
	Old    string // how old the data is ("last read 14s ago"), "" while it is fresh
	Pinned bool   // no message may take the place of Conn
}

// Options configure a Shell.
type Options struct {
	Registry    *Registry // nil: DefaultRegistry()
	Root        string    // the root view's command name; "" means "twoup"
	History     History   // nil: a MemoryHistory
	Skin        *Skin     // nil: DefaultSkin()
	SkinWarning string    // LoadSkin's warning, shown once
	Favourites  []string  // state.json hosts.favourites
	Now         func() time.Time
}

type frame struct {
	view   View
	filter string // as typed after '/'
}

// filterText is the filter in force where the keyboard is.
func (f frame) filterText() string {
	if t, ok := f.view.(FilterTexter); ok {
		return t.FilterText()
	}
	return f.filter
}

// Shell is the root model, free of Bubble Tea; tea.go adapts it.
type Shell struct {
	reg        *Registry
	rootName   string
	old        string // StatusMsg.Old
	reads      ReadMsg
	matches    []string // the command lines tab goes through, the one it wrote last first
	stack      []frame
	mode       Mode
	input      []rune
	hist       History
	history    []string
	histPos    int
	histDraft  string
	acting     int // above 0 while an Action runs: its Jumps are not remembered
	skin       Skin
	ctx        ContextMsg
	conn       string
	pinned     bool
	counts     string
	flash      string
	flashUntil time.Time
	flashSeq   int
	quit       bool
	now        func() time.Time
	favourites []string
	w, h       int
}

// New makes the shell with the root view on the stack.
func New(o Options) (*Shell, error) {
	s := &Shell{
		reg:        o.Registry,
		rootName:   o.Root,
		hist:       o.History,
		now:        o.Now,
		favourites: append([]string(nil), o.Favourites...),
		conn:       "stemd: not connected",
		w:          80,
		h:          24,
	}
	if s.reg == nil {
		s.reg = DefaultRegistry()
	}
	if s.rootName == "" {
		s.rootName = "twoup"
	}
	if s.hist == nil {
		s.hist = &MemoryHistory{}
	}
	if s.now == nil {
		s.now = time.Now
	}
	if o.Skin != nil {
		s.skin = *o.Skin
	} else {
		s.skin = DefaultSkin()
	}
	s.history = s.hist.Load()
	if n := len(s.history) - MaxHistory; n > 0 {
		s.history = s.history[n:]
	}
	e, ok := s.reg.lookup(s.rootName)
	if !ok {
		return nil, fmt.Errorf("shell: no view registered as %q for the root", s.rootName)
	}
	if e.factory == nil {
		return nil, fmt.Errorf("shell: %q is an action and cannot be the root", s.rootName)
	}
	s.rootName = e.name // Root may be an alias
	root, err := e.factory(s.env(), "")
	if err != nil {
		return nil, fmt.Errorf("shell: root view: %v", err)
	}
	if err := Validate(root); err != nil {
		return nil, err
	}
	s.prepare(root)
	s.stack = []frame{{view: root}}
	if o.SkinWarning != "" {
		s.Flash(o.SkinWarning)
	}
	return s, nil
}

// Painter is the user's skin, what views are painted with (see PainterOf).
func (s *Shell) Painter() table.Painter { return s.skin }

func (s *Shell) env() Env { return Env{Painter: s.Painter()} }

// Quit reports whether the operator asked to quit.
func (s *Shell) Quit() bool { return s.quit }

// Mode is the keyboard's mode.
func (s *Shell) Mode() Mode { return s.mode }

// Input is the text typed in the command or filter line.
func (s *Shell) Input() string { return string(s.input) }

// Top is the view on top of the stack.
func (s *Shell) Top() View { return s.stack[len(s.stack)-1].view }

// Stack returns the views, root first.
func (s *Shell) Stack() []View {
	out := make([]View, len(s.stack))
	for i, f := range s.stack {
		out[i] = f.view
	}
	return out
}

// History returns the command history, oldest first.
func (s *Shell) History() []string { return append([]string(nil), s.history...) }

// Message is the transient message, "" when none is showing.
func (s *Shell) Message() string {
	if s.flash != "" && s.now().Before(s.flashUntil) {
		return s.flash
	}
	return ""
}

// Resize records the terminal's size.
func (s *Shell) Resize(w, h int) { s.w, s.h = w, h }

// Size is the terminal's size as last recorded.
func (s *Shell) Size() (int, int) { return s.w, s.h }

// Flash shows msg in the status line for FlashFor or until the next key.
func (s *Shell) Flash(msg string) {
	s.flash = table.Clean(msg)
	s.flashUntil = s.now().Add(FlashFor)
	s.flashSeq++
}

// ClearMessage takes the message away, for a key the wiring handles before the shell sees it.
func (s *Shell) ClearMessage() { s.flash = "" }

// expireFlash clears the message if it is still the one numbered seq.
func (s *Shell) expireFlash(seq int) {
	if seq == s.flashSeq {
		s.flash = ""
	}
}

// ReadMsg says in a few words why each part of the last round was not read, "" for one that was. A
// view opened later is given it too.
type ReadMsg struct{ Fleet, Runners, Queue string }

// Handle takes a data message: the shell's own, or one for the views, which
// every view on the stack receives.
func (s *Shell) Handle(msg any) {
	switch m := msg.(type) {
	case ContextMsg:
		s.ctx = m
	case StatusMsg:
		s.conn, s.counts, s.old, s.pinned = m.Conn, m.Counts, m.Old, m.Pinned
	default:
		if r, ok := msg.(ReadMsg); ok {
			s.reads = r
		}
		for _, f := range s.stack {
			f.view.Update(msg)
		}
	}
}

// prepare readies a view before it is shown.
func (s *Shell) prepare(v View) {
	if t := tableOf(v); t != nil && t.HostDigits() {
		t.SetFavourites(s.favourites)
	}
	v.Init()
	if s.reads != (ReadMsg{}) {
		v.Update(s.reads)
	}
}

// Push shows v on top. Past the cap, the oldest view above the root goes.
func (s *Shell) Push(v View) {
	if err := Validate(v); err != nil {
		s.Flash(err.Error())
		return
	}
	s.prepare(v)
	s.stack = append(s.stack, frame{view: v})
	if len(s.stack) > MaxStack {
		s.stack = append(s.stack[:1], s.stack[2:]...)
	}
}

// Pop goes back one view. The root stays.
func (s *Shell) Pop() {
	if len(s.stack) > 1 {
		s.stack = s.stack[:len(s.stack)-1]
	}
}

// Help shows `?` for the view on top.
func (s *Shell) Help() {
	if _, ok := s.Top().(*keysView); !ok {
		s.Push(newKeysView(s.Top(), s.stack[0].view))
	}
}

// Jump runs a command line as if typed after ':'.
func (s *Shell) Jump(line string) { s.run(line) }

// Key handles one key press. An unlisted key does nothing and says nothing.
func (s *Shell) Key(c Chord) {
	if c == "ctrl+c" {
		s.quit = true
		return
	}
	s.flash = "" // a key clears the transient message
	switch s.mode {
	case ModeCommand:
		s.commandKey(c)
	case ModeFilter:
		s.filterKey(c)
	default:
		s.normalKey(c)
	}
}

func (s *Shell) normalKey(c Chord) {
	top := &s.stack[len(s.stack)-1]
	switch c {
	case ":":
		s.mode, s.input = ModeCommand, nil
		s.histPos, s.histDraft = len(s.history), ""
		return
	case "/":
		if filterable(top.view) {
			s.input = []rune(top.filterText())
			s.setFilterMode(true)
		}
		return
	case "?":
		s.Help()
		return
	case "esc":
		if top.filterText() != "" {
			s.setFilter("")
			return
		}
		s.Pop()
		return
	}
	if t := tableOf(top.view); t != nil && s.tableKey(t, c) {
		return
	}
	for _, k := range top.view.Keys() {
		if k.Chord != c {
			continue
		}
		if k.Needs != "" {
			s.Flash(k.Label + ": " + k.Needs)
			return
		}
		k.Do(s)
		return
	}
}

// tableKey applies the cursor keys, the shift sorts and the host digits.
func (s *Shell) tableKey(t *table.Table, c Chord) bool {
	page := s.h - 8
	if page < 1 {
		page = 1
	}
	switch c {
	case "up", "k":
		t.Move(-1)
	case "down", "j":
		t.Move(1)
	case "pgup":
		t.Move(-page)
	case "pgdown":
		t.Move(page)
	case "home":
		t.Move(-t.Len())
	case "end":
		t.Move(t.Len())
	default:
		if strings.HasPrefix(c, "shift+") && utf8.RuneCountInString(c) == len("shift+")+1 {
			return t.Sort(rune(c[len(c)-1]))
		}
		if len(c) == 1 && c[0] >= '0' && c[0] <= '9' && t.HostDigits() {
			if err := t.PickHost(int(c[0] - '0')); err != nil {
				s.Flash(err.Error())
			}
			return true
		}
		return false
	}
	return true
}

func filterable(v View) bool {
	if tableOf(v) != nil {
		return true
	}
	if c, ok := v.(FilterChooser); ok && !c.CanFilter() {
		return false
	}
	_, ok := v.(Filterable)
	return ok
}

// setFilter sets the top view's filter and applies it.
func (s *Shell) setFilter(text string) {
	top := &s.stack[len(s.stack)-1]
	top.filter = text
	f := table.ParseFilter(text)
	if t := tableOf(top.view); t != nil {
		t.SetFilter(f)
	} else if fv, ok := top.view.(Filterable); ok {
		fv.SetFilter(f)
	}
}

// textOf is the text a chord types in the command or filter line.
func textOf(c Chord) (string, bool) {
	switch {
	case c == "space":
		return " ", true
	case utf8.RuneCountInString(c) == 1:
		return c, true
	case strings.HasPrefix(c, "shift+") && utf8.RuneCountInString(c) == len("shift+")+1:
		return c[len("shift+"):], true
	}
	return "", false
}

// setFilterMode opens or closes the filter line and tells the view on top.
func (s *Shell) setFilterMode(open bool) {
	s.mode = ModeNormal
	if open {
		s.mode = ModeFilter
	}
	if fw, ok := s.Top().(FilterWatcher); ok {
		fw.FilterOpen(open)
	}
}

func (s *Shell) filterKey(c Chord) {
	switch c {
	case "enter":
		s.setFilterMode(false)
	case "esc":
		s.input = nil
		s.setFilterMode(false)
		s.setFilter("")
	case "backspace":
		if n := len(s.input); n > 0 {
			s.input = s.input[:n-1]
			s.setFilter(string(s.input))
		}
	default:
		if t, ok := textOf(c); ok {
			s.input = append(s.input, []rune(t)...)
			s.setFilter(string(s.input))
		}
	}
}

func (s *Shell) commandKey(c Chord) {
	if c != "tab" {
		s.matches = nil
	}
	switch c {
	case "enter":
		line := strings.TrimSpace(string(s.input))
		s.mode, s.input = ModeNormal, nil
		s.run(line)
	case "esc":
		s.mode, s.input = ModeNormal, nil
	case "backspace":
		if n := len(s.input); n > 0 {
			s.input = s.input[:n-1]
		} else {
			s.mode = ModeNormal
		}
	case "tab":
		if !s.next() && !s.take() {
			s.complete()
		}
	case "right":
		s.take()
	case "up":
		if s.histPos > 0 {
			if s.histPos == len(s.history) {
				s.histDraft = string(s.input)
			}
			s.histPos--
			s.input = []rune(s.history[s.histPos])
		}
	case "down":
		if s.histPos < len(s.history) {
			s.histPos++
			if s.histPos == len(s.history) {
				s.input = []rune(s.histDraft)
			} else {
				s.input = []rune(s.history[s.histPos])
			}
		}
	default:
		if t, ok := textOf(c); ok {
			s.input = append(s.input, []rune(t)...)
		}
	}
}

// commands are the command names that start with prefix, sorted; an alias only when no name fits.
func (s *Shell) commands(prefix string) []string {
	var names []string
	for _, e := range s.reg.entries {
		if strings.HasPrefix(e.name, prefix) {
			names = append(names, e.name)
		}
	}
	if strings.HasPrefix("quit", prefix) {
		names = append(names, "quit")
	}
	if len(names) == 0 {
		for _, e := range s.reg.entries {
			if e.name == s.rootName {
				continue // its other names are old ones
			}
			for _, a := range e.aliases {
				if len(a) > len(prefix) && strings.HasPrefix(a, prefix) {
					names = append(names, a)
				}
			}
		}
	}
	slices.Sort(names)
	return names
}

// completion is what the word being typed after ':' can become.
type completion struct {
	lead, word string   // the text before the word, and the word
	names      []string // commands, or the argument's values
	best       string   // the one written ahead, "" for none
}

func (s *Shell) completion() completion {
	name, arg, hasArg := strings.Cut(string(s.input), " ")
	e, known := s.reg.lookup(name)
	m := completion{word: name}
	if hasArg {
		m.lead, m.word = name+" ", strings.TrimLeft(arg, " ")
		if known && e.complete != nil {
			for _, c := range e.complete(m.word) {
				if c = table.Clean(c); strings.HasPrefix(c, m.word) {
					m.names = append(m.names, c)
				}
			}
		}
	} else {
		m.names = s.commands(name)
	}
	if m.word == "" || len(m.names) == 0 || slices.Contains(m.names, m.word) {
		return m
	}
	best := m.names[0]
	switch { // what enter would run comes first: :q is quit, not queue
	case hasArg:
	case name == "q":
		best = "quit"
	case known:
		best = e.name
	}
	if strings.HasPrefix(best, m.word) {
		m.best = best
	}
	return m
}

// take puts the match written ahead in the line.
func (s *Shell) take() bool {
	m := s.completion()
	if m.best == "" {
		return false
	}
	s.matches = []string{m.lead + m.best}
	for _, n := range m.names {
		if n != m.best {
			s.matches = append(s.matches, m.lead+n)
		}
	}
	s.input = []rune(s.matches[0])
	return true
}

// following is the command line another tab writes, "" when there is no other match.
func (s *Shell) following() string {
	if len(s.matches) < 2 || s.matches[0] != string(s.input) {
		return ""
	}
	return s.matches[1]
}

func (s *Shell) next() bool {
	to := s.following()
	if to == "" {
		return false
	}
	s.matches = append(s.matches[1:], s.matches[0])
	s.input = []rune(to)
	return true
}

func splitCommand(line string) (name, arg string) {
	name, arg, _ = strings.Cut(strings.TrimSpace(line), " ")
	return name, strings.TrimSpace(arg)
}

// run executes a command line. An unknown name, or an argument that matches
// nothing, says so and the view stays.
func (s *Shell) run(line string) {
	name, arg := splitCommand(line)
	if name == "" {
		return
	}
	if name == "q" || name == "quit" {
		s.remember(name)
		s.quit = true
		return
	}
	e, ok := s.reg.lookup(name)
	if !ok {
		msg := "unknown command: " + name
		if near := s.commands(name); len(near) > 0 {
			msg += " (did you mean " + near[0] + "?)"
		}
		s.Flash(msg)
		return
	}
	if e.name == s.rootName && arg == "" {
		s.stack = s.stack[:1]
		s.remember(line)
		return
	}
	if e.action != nil {
		s.acting++
		err := e.action(s, arg)
		s.acting--
		if err != nil {
			s.Flash(name + ": " + err.Error())
			return
		}
		s.remember(strings.TrimSpace(name + " " + arg))
		return
	}
	v, err := e.factory(s.env(), arg)
	if err != nil {
		s.Flash(name + ": " + err.Error())
		return
	}
	if err := Validate(v); err != nil {
		s.Flash(err.Error())
		return
	}
	s.remember(strings.TrimSpace(name + " " + arg))
	s.Push(v)
}

// remember adds a recognised command to the history.
func (s *Shell) remember(line string) {
	if s.acting > 0 {
		return
	}
	if n := len(s.history); n > 0 && s.history[n-1] == line {
		return
	}
	s.history = append(s.history, line)
	if n := len(s.history) - MaxHistory; n > 0 {
		s.history = append([]string(nil), s.history[n:]...)
	}
	if err := s.hist.Add(line); err != nil {
		s.Flash("history not saved: " + err.Error())
	}
}

// complete is Tab: a command name, or the view's argument.
func (s *Shell) complete() {
	in := string(s.input)
	name, arg, hasArg := strings.Cut(in, " ")
	var cands []string
	prefix := ""
	if !hasArg {
		for _, n := range s.reg.Names() {
			if strings.HasPrefix(n, name) {
				cands = append(cands, n)
			}
		}
	} else {
		e, ok := s.reg.lookup(name)
		if !ok || e.complete == nil {
			return
		}
		arg = strings.TrimLeft(arg, " ")
		for _, c := range e.complete(arg) {
			if strings.HasPrefix(c, arg) {
				cands = append(cands, table.Clean(c))
			}
		}
		prefix = name + " "
	}
	switch len(cands) {
	case 0:
		s.Flash("no completion")
	case 1:
		s.input = []rune(prefix + cands[0])
	default:
		s.input = []rune(prefix + commonPrefix(cands))
		s.Flash(strings.Join(cands, "  "))
	}
}

func commonPrefix(ss []string) string {
	p := ss[0]
	for _, s := range ss[1:] {
		for !strings.HasPrefix(s, p) {
			_, size := utf8.DecodeLastRuneInString(p)
			p = p[:len(p)-size]
		}
	}
	return p
}
