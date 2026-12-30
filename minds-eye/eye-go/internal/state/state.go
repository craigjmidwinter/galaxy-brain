// Package state is the eye's per-machine view state file (EPIC-eye-core
// decision 10): ~/.config/eye/state.json, or %APPDATA%\eye\state.json.
//
// It is small and never fatal. A malformed file, or one field of it, costs
// that field and is reported as a problem. It holds view state only: never a
// credential, never text from a session. The only strings from outside the
// operator's own typing are session and host names.
//
// All file I/O is in Load, Save (through write) and Reset.
package state

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode"
	"unicode/utf8"
)

const (
	// Version is the schema version this build reads and writes.
	Version = 1
	// MaxHistory is how many commands the history keeps.
	MaxHistory = 50

	maxFile    = 1 << 20 // a state file larger than this is not ours
	maxName    = 256     // bytes: a session, host or key name
	maxCommand = 1024    // bytes: a history line or one argv element
)

// Values of TwoUp.Orientation, Slot.Side and TwoUp.WorkMode.
const (
	OrientSide   = "side"
	OrientStack  = "stack"
	SideWork     = "work"
	SideWatch    = "watch"
	ModeMirror   = "mirror"
	ModeTerminal = "terminal"
)

// ErrNewer is returned by Save and Update when the file on disk was written by
// a newer major version. It is left as it is.
var ErrNewer = errors.New("state.json was written by a newer eye: not rewritten")

// State is the whole file. Get one from Load or Default.
type State struct {
	TwoUp   TwoUp
	Hosts   Hosts
	Keys    Keys
	Slots   []Slot
	History []string // oldest first, at most MaxHistory
	// HelpSeen: `?` has opened by itself once on this machine.
	HelpSeen bool
}

// TwoUp is the `twoup` object.
type TwoUp struct {
	Orientation string   // OrientSide or OrientStack
	Ratio       Ratio    // per orientation
	Watch       []Target // the watch list, in order
	Work        Target   // the last work-side target
	Watching    Target   // the last watch-side target
	// WorkMode is the remembered work-side mode, by "session" or
	// "session@host": ModeMirror or ModeTerminal (ET-03).
	WorkMode map[string]string
}

// Ratio is the divider position for each orientation, between 0 and 1.
type Ratio struct{ Side, Stack float64 }

// Target names a session. The zero value is "none". At is when it was last
// chosen, so it can be compared with a focus line on the bus.
type Target struct {
	Session string
	Host    string
	At      time.Time
}

// Hosts is the `hosts` object.
type Hosts struct{ Favourites []string }

// Keys is the `keys` object. An empty Leader means the built-in default.
type Keys struct{ Leader string }

// Slot is one command slot. Argv is a list, never a shell string.
type Slot struct {
	ID   int
	Side string
	Argv []string
	Node string
}

// Default is the state of a machine that has no file.
func Default() State {
	return State{TwoUp: TwoUp{Orientation: OrientSide, Ratio: Ratio{Side: 0.5, Stack: 0.5}}}
}

// AddHistory appends a command and drops the oldest beyond MaxHistory. A line
// that is empty, too long or holds control characters is not recorded.
func (s *State) AddHistory(command string) {
	if !clean(command, maxCommand) {
		return
	}
	s.History = append(s.History, command)
	if n := len(s.History) - MaxHistory; n > 0 {
		s.History = append([]string(nil), s.History[n:]...)
	}
}

// Path is where the file lives on goos, with the environment read through
// getenv.
func Path(goos string, getenv func(string) string) (string, error) {
	if goos == "windows" {
		dir := getenv("APPDATA")
		if dir == "" {
			return "", errors.New("APPDATA is not set")
		}
		return filepath.Join(dir, "eye", "state.json"), nil
	}
	home := getenv("HOME")
	if home == "" {
		return "", errors.New("HOME is not set")
	}
	return filepath.Join(home, ".config", "eye", "state.json"), nil
}

// Store reads and writes one state file. Its methods are safe for concurrent
// use within a process.
type Store struct {
	path   string
	mu     sync.Mutex
	rename func(from, to string) error // replaced by tests
}

// Open returns the store for the file at path. It touches nothing.
func Open(path string) *Store { return &Store{path: path, rename: os.Rename} }

// OpenDefault returns the store for this machine's file.
func OpenDefault() (*Store, error) {
	path, err := Path(runtime.GOOS, os.Getenv)
	if err != nil {
		return nil, err
	}
	return Open(path), nil
}

// Path is the file this store reads and writes.
func (st *Store) Path() string { return st.path }

// Load returns the state, with defaults for whatever could not be read, and
// one line for each thing that was wrong. A missing file is not a problem.
func (st *Store) Load() (State, []string) {
	st.mu.Lock()
	defer st.mu.Unlock()
	s, _, problems, _ := st.read()
	return s, problems
}

// Save writes s: a temporary file in the same directory, mode 0600, renamed
// over the old one. Keys this build does not know are carried over from the
// file on disk.
func (st *Store) Save(s State) error {
	st.mu.Lock()
	defer st.mu.Unlock()
	_, old, _, err := st.read()
	if err != nil {
		return err
	}
	return st.write(s, old)
}

// Update loads the file, applies change and saves it. Use it rather than
// holding a State and saving it later, so that one writer (the history) does
// not undo another (the two-up).
func (st *Store) Update(change func(*State)) error {
	st.mu.Lock()
	defer st.mu.Unlock()
	s, old, _, err := st.read()
	if err != nil {
		return err
	}
	change(&s)
	return st.write(s, old)
}

// Document is the JSON that saving the current state would write. For a file
// from a newer version it is the defaults.
func (st *Store) Document() ([]byte, []string, error) {
	st.mu.Lock()
	defer st.mu.Unlock()
	s, old, problems, _ := st.read()
	b, err := encode(s, old)
	return b, problems, err
}

// Reset moves the file aside to <path>.bak, so the next Load gives defaults.
// It returns the backup's path, or "" when there was no file.
func (st *Store) Reset() (string, error) {
	st.mu.Lock()
	defer st.mu.Unlock()
	backup := st.path + ".bak"
	if err := st.rename(st.path, backup); err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return "", nil
		}
		return "", err
	}
	return backup, nil
}

// read returns the decoded state, the raw document (nil if there is none that
// can be kept), the problems, and an error when the file must not be written.
func (st *Store) read() (State, object, []string, error) {
	f, err := os.Open(st.path)
	if errors.Is(err, fs.ErrNotExist) {
		return Default(), nil, nil, nil
	}
	if err != nil {
		return Default(), nil, []string{fmt.Sprintf("state.json: cannot read (%v): using defaults", err)}, err
	}
	defer f.Close()
	b, err := io.ReadAll(io.LimitReader(f, maxFile+1))
	if err != nil {
		return Default(), nil, []string{fmt.Sprintf("state.json: cannot read (%v): using defaults", err)}, err
	}
	if len(b) > maxFile {
		return Default(), nil, []string{"state.json: too large: using defaults"}, nil
	}
	var doc object
	if json.Unmarshal(b, &doc) != nil || doc == nil {
		return Default(), nil, []string{"state.json: not a JSON object: using defaults"}, nil
	}
	var d decoder
	if raw, ok := doc["version"]; ok {
		major, ok := majorVersion(raw)
		if !ok {
			d.bad("version")
		} else if major > Version {
			return Default(), nil, []string{fmt.Sprintf(
				"state.json: version %d is newer than %d: using defaults, the file is not rewritten", major, Version)}, ErrNewer
		}
	}
	s := d.state(doc)
	return s, doc, d.problems, nil
}

// write is the only place the file is written.
func (st *Store) write(s State, old object) (err error) {
	b, err := encode(s, old)
	if err != nil {
		return err
	}
	if len(b) > maxFile {
		return errors.New("state.json: too large to write")
	}
	dir := filepath.Dir(st.path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(dir, ".state-*.json") // 0600
	if err != nil {
		return err
	}
	defer func() {
		if err != nil {
			tmp.Close()
			os.Remove(tmp.Name())
		}
	}()
	if err := tmp.Chmod(0o600); err != nil && runtime.GOOS != "windows" {
		return err
	}
	if _, err := tmp.Write(b); err != nil {
		return err
	}
	if err := tmp.Sync(); err != nil {
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return st.rename(tmp.Name(), st.path)
}

func majorVersion(raw json.RawMessage) (int, bool) {
	text := string(bytes.TrimSpace(raw))
	var str string
	if json.Unmarshal(raw, &str) == nil {
		text = str
	}
	text, _, _ = strings.Cut(text, ".")
	n, err := strconv.Atoi(text)
	if errors.Is(err, strconv.ErrRange) {
		return n, n > 0
	}
	return n, err == nil && n > 0
}

// clean reports whether s is safe to keep and to draw: non-empty, short, valid
// UTF-8 with no control or format characters.
func clean(s string, max int) bool {
	if s == "" || len(s) > max || !utf8.ValidString(s) {
		return false
	}
	for _, r := range s {
		if unicode.IsControl(r) || unicode.Is(unicode.Cf, r) || r == utf8.RuneError {
			return false
		}
	}
	return true
}
