package main

// The user's skin (RO-19): skin.json, in the directory that holds config.json and state.json,
// is the shell's painter, so every view that asks the shell for its painter wears it.

import (
	"os"
	"path/filepath"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
)

// loadSkin is the user's skin, without colour under NO_COLOR, and the one line to show if the
// file is there and cannot be used. No file, or no config directory, is the default, silently.
func loadSkin() (shell.Skin, string) {
	noColor := os.Getenv("NO_COLOR") != ""
	path, err := configPath()
	if err != nil {
		skin := shell.DefaultSkin()
		if noColor {
			skin = skin.NoColor()
		}
		return skin, ""
	}
	return shell.LoadSkin(filepath.Join(filepath.Dir(path), shell.SkinFile), noColor)
}
