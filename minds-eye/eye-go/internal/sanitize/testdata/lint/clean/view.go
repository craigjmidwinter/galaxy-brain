// Package clean draws server text only through sanitize.
package clean

import (
	"fmt"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize/testdata/lint/stemd"
)

type View1 struct {
	rows     []stemd.Row
	selected stemd.Name
	open     map[stemd.Name]bool
}

func (v View1) View() string {
	var b strings.Builder
	var names []stemd.Name
	for _, r := range v.rows {
		if r.Session == v.selected || v.open[r.Session] || len(r.Summary) == 0 {
			b.WriteString("> ")
		}
		b.WriteString(sanitize.Name(r.Session))
		b.WriteString(fmt.Sprintf(" %s %d\n", sanitize.Line(r.Summary), r.Ctx))
		names = append(names, r.Session)
		b.WriteString(cell(r.Session))
	}
	fmt.Fprint(&b, len(names), sanitize.Line(string(v.selected)))
	return b.String()
}

func cell(n stemd.Name) string { return sanitize.Name(n) }

// Not drawing code: an Update may use the raw name.
func key(n stemd.Name) string { return string(n) }
