//go:build eyedeps

// Package deps holds every module B0-3 approved in go.mod and vendor/ before a story imports
// it (EC-01: no later story but ET-01 edits go.mod). It is never built into eye-go: the eyedeps
// tag is set by nothing but EC-01's check. A module that ends up unused is removed by its epic's
// gate story.
package deps

import (
	_ "github.com/charmbracelet/bubbles"
	_ "github.com/charmbracelet/bubbles/cursor"
	_ "github.com/charmbracelet/bubbles/filepicker"
	_ "github.com/charmbracelet/bubbles/help"
	_ "github.com/charmbracelet/bubbles/key"
	_ "github.com/charmbracelet/bubbles/list"
	_ "github.com/charmbracelet/bubbles/paginator"
	_ "github.com/charmbracelet/bubbles/progress"
	_ "github.com/charmbracelet/bubbles/runeutil"
	_ "github.com/charmbracelet/bubbles/spinner"
	_ "github.com/charmbracelet/bubbles/stopwatch"
	_ "github.com/charmbracelet/bubbles/table"
	_ "github.com/charmbracelet/bubbles/textarea"
	_ "github.com/charmbracelet/bubbles/textarea/memoization"
	_ "github.com/charmbracelet/bubbles/textinput"
	_ "github.com/charmbracelet/bubbles/timer"
	_ "github.com/charmbracelet/bubbles/viewport"
	_ "github.com/charmbracelet/bubbletea"
	_ "github.com/charmbracelet/lipgloss"
	_ "github.com/charmbracelet/lipgloss/list"
	_ "github.com/charmbracelet/lipgloss/table"
	_ "github.com/charmbracelet/lipgloss/tree"
)
