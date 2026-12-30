package shell

// This is the only file in internal/ui that names a Bubble Tea type
// (decision 2). A change of Bubble Tea major costs this file, not the views.

import (
	"time"

	tea "github.com/charmbracelet/bubbletea"
)

// Model adapts a Shell to Bubble Tea.
type Model struct {
	S *Shell
}

// NewModel wraps s.
func NewModel(s *Shell) Model { return Model{S: s} }

// flashExpired clears the transient message numbered seq.
type flashExpired struct{ seq int }

// Init starts nothing: data arrives as messages from the wiring.
func (m Model) Init() tea.Cmd {
	if m.S.Message() != "" {
		return m.expiry()
	}
	return nil
}

func (m Model) expiry() tea.Cmd {
	seq := m.S.flashSeq
	return tea.Tick(FlashFor, func(time.Time) tea.Msg { return flashExpired{seq: seq} })
}

// Update converts key messages to chords and passes data messages on.
func (m Model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	seq := m.S.flashSeq
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.S.Resize(msg.Width, msg.Height)
	case tea.KeyMsg:
		if msg.Paste && m.S.Mode() == ModeNormal {
			break // pasted text never fires keys; it types only in a prompt
		}
		for _, c := range Chords(msg) {
			m.S.Key(c)
			if m.S.Quit() {
				break
			}
		}
	case flashExpired:
		m.S.expireFlash(msg.seq)
	default:
		m.S.Handle(msg)
	}
	if m.S.Quit() {
		return m, tea.Quit
	}
	if m.S.flashSeq != seq {
		return m, m.expiry()
	}
	return m, nil
}

// View draws the shell at the last size Bubble Tea reported.
func (m Model) View() string {
	w, h := m.S.Size()
	return m.S.Render(w, h)
}

// Chords converts one Bubble Tea key message to the eye's chords. A paste or
// a burst of runes is one chord per rune; an upper-case letter is
// "shift+X"; space is "space".
func Chords(k tea.KeyMsg) []Chord {
	alt := ""
	if k.Alt {
		alt = "alt+"
	}
	switch k.Type {
	case tea.KeyRunes:
		out := make([]Chord, 0, len(k.Runes))
		for _, r := range k.Runes {
			c := string(r)
			switch {
			case r >= 'A' && r <= 'Z':
				c = "shift+" + c
			case r == ' ':
				c = "space"
			}
			out = append(out, alt+c)
		}
		return out
	case tea.KeySpace:
		return []Chord{alt + "space"}
	}
	s := tea.Key(k).String()
	if s == "" {
		return nil
	}
	return []Chord{s}
}
