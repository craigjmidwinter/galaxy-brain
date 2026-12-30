package table

import "strings"

// KeyLine paints the keys and the `:` commands in a line of hints, and leaves its words plain, so
// that the eye finds what to press.
func KeyLine(p Painter, line string) string {
	var b strings.Builder
	for _, word := range strings.SplitAfter(line, " ") {
		core := strings.TrimRight(word, " ")
		if len(core) > 1 {
			core = strings.TrimRight(core, ",:")
		}
		rest := word[len(core):]
		if core != "" && isKey(core, strings.HasPrefix(rest, ":")) {
			core = p.Paint("key", core)
		}
		b.WriteString(core + rest)
	}
	return b.String()
}

// isKey reports whether a word of a hint is a key or a command. "a" is mostly the article and a digit
// mostly a number: they are keys only before a colon ("a: 3 hidden", "0: all hosts").
func isKey(word string, colon bool) bool {
	switch word {
	case "enter", "esc", "tab", "pgup", "pgdown", "↑↓", "↑", "↓":
		return true
	case "·", "…":
		return false
	}
	if len(word) == 1 {
		c := word[0]
		return colon || c != 'a' && (c < '0' || c > '9')
	}
	return word[0] == ':'
}
