package shell

import (
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

// keyMessage matches code that handles a key message: a Bubble Tea key type
// by name, or a switch on msg.String() of one.
var keyMessage = regexp.MustCompile(`\btea\.Key(Press|Release)?Msg\b|\bKey(Press|Release)?Msg\b|\btea\.Key[A-Z]\w*\b`)

// lintKeyMessages returns the files under root, other than shell's tea.go,
// that match on a key message (decision 7: a view's Keys() table is its only
// dispatch, and only the shell converts keys).
func lintKeyMessages(root string) ([]string, error) {
	var bad []string
	err := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return nil
		}
		rel, _ := filepath.Rel(root, path)
		if filepath.ToSlash(rel) == "shell/tea.go" {
			return nil
		}
		src, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		if keyMessage.Match(src) {
			bad = append(bad, filepath.ToSlash(rel))
		}
		return nil
	})
	return bad, err
}

func TestDispatchLint(t *testing.T) {
	bad, err := lintKeyMessages("..") // internal/ui
	if err != nil {
		t.Fatal(err)
	}
	if len(bad) > 0 {
		t.Fatalf("these files match on a key message; route keys through a Keys() table: %v", bad)
	}

	// The lint catches what it is for.
	dir := t.TempDir()
	os.MkdirAll(filepath.Join(dir, "shell"), 0o755)
	os.MkdirAll(filepath.Join(dir, "fleet"), 0o755)
	os.WriteFile(filepath.Join(dir, "shell", "tea.go"), []byte("case tea.KeyMsg:"), 0o644)
	os.WriteFile(filepath.Join(dir, "fleet", "fleet.go"), []byte("switch m := msg.(type) {\ncase tea.KeyMsg:\n"), 0o644)
	os.WriteFile(filepath.Join(dir, "fleet", "ok.go"), []byte("func (v *V) Keys() []shell.Key { return nil }"), 0o644)
	bad, err = lintKeyMessages(dir)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Join(bad, ",") != "fleet/fleet.go" {
		t.Fatalf("planted violation: got %v", bad)
	}
}
