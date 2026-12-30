// Package raw draws server text unsanitised in every way the lint must catch.
package raw

import (
	"fmt"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize/testdata/lint/stemd"
)

type View1 struct{ row stemd.Row }

//eye:draws footer
func (v View1) View() string {
	var b strings.Builder
	b.WriteString(string(v.row.Summary))            // want
	b.WriteString(fmt.Sprintf("%s", v.row.Session)) // want
	b.WriteString(fmt.Sprint(v.row))                // want
	name := v.row.Session
	var boxed any = name // want
	_ = boxed
	for range v.row.Summary { // want
	}
	b.WriteByte(v.row.Summary[0]) // want
	b.WriteString(helper(v.row.Session))
	b.WriteString(identity(v.row.Session)) // want
	return b.String()
}

func helper(n stemd.Name) string {
	return "> " + string(n) // want
}

func identity[T ~string](s T) string { return string(s) }

func footer(t stemd.Text) string {
	return string(t + "!") // want
}

//eye:draws
func marked(r stemd.Row) []string {
	return []string{string(r.Session[:1])} // want
}
