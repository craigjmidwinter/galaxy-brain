//go:build preview

package main

// RO-20: the preview's banner does not hide status-line warnings.

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

func TestPreviewBannerMakesWayForWarnings(t *testing.T) {
	bothShapes(t, func(t *testing.T, f *pinFake) {
		isolate(t)
		usePinFake(t, f)
		path, err := configPath()
		if err != nil {
			t.Fatal(err)
		}
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(filepath.Dir(path), shell.SkinFile), []byte(`{"accent":`), 0o600); err != nil {
			t.Fatal(err)
		}
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		c, h, err := openPreview(ctx)
		if err != nil {
			t.Fatal(err)
		}
		defer c.Close()
		banner := statusBanner
		statusBanner = previewBanner(c)
		defer func() { statusBanner = banner }()
		m, err := newUI(ctx, c, uiOptions{context: previewContext(h), bus: liveBus{c}}, func(any) {})
		if err != nil {
			t.Fatal(err)
		}
		defer m.close()

		line := func() string {
			lines := strings.Split(a10SGR.ReplaceAllString(m.View(), ""), "\n")
			return strings.TrimRight(lines[len(lines)-1], " ")
		}
		for _, w := range []int{80, 160} {
			m.Update(tea.WindowSizeMsg{Width: w, Height: 32})
			got := line()
			t.Logf("%d columns: %q", w, got)
			if !strings.HasPrefix(got, "preview  │  skin.json is malformed") {
				t.Errorf("%d columns: status line %q", w, got)
			}
			m.round()
			if again := line(); again != got {
				t.Errorf("%d columns: after a round %q, was %q", w, again, got)
			}
		}

		// A key clears the warning: the banner is whole again, at once.
		m.Update(tea.KeyMsg{Type: tea.KeyDown})
		if got := line(); !strings.Contains(got, "stemd preview: not gated ✓") || !strings.Contains(got, previewStemd+": "+previewMissing[:20]) {
			t.Errorf("no warning: status line %q", got)
		}
		// A later message wins it too.
		for _, r := range ":zzz" {
			m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{r}})
		}
		m.Update(tea.KeyMsg{Type: tea.KeyEnter})
		if got := line(); !strings.HasPrefix(got, "preview  │  unknown command") {
			t.Errorf("later message: status line %q", got)
		}
	})
}
