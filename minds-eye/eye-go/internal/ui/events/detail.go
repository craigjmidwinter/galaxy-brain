package events

import (
	"encoding/json"
	"sort"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// lineView is `d`: one bus line in full. Its strings are sanitised when it is made.
type lineView struct {
	key    string
	fields [][2]string
	paint  table.Painter
	scroll shell.Scroll
}

// baseKeys are drawn first, in the bus's order; any other key follows by name.
var baseKeys = []string{"ts", "session", "window", "state", "msg", "cwd", "ntype", "source", "last_msg"}

func newLineView(key string, e entry, p table.Painter) *lineView {
	v := &lineView{key: key, paint: p}
	var doc map[string]json.RawMessage
	if e.cut || json.Unmarshal([]byte(e.raw), &doc) != nil {
		v.fields = append(v.fields, [2]string{"line", sanitize.Line(e.raw)})
		if e.cut {
			v.fields = append(v.fields, [2]string{"note", "cut: the line is longer than the eye keeps"})
		}
		return v
	}
	rank := map[string]int{}
	for i, k := range baseKeys {
		rank[k] = i - len(baseKeys)
	}
	names := make([]string, 0, len(doc))
	for k := range doc {
		names = append(names, k)
	}
	sort.Slice(names, func(i, j int) bool {
		if rank[names[i]] != rank[names[j]] {
			return rank[names[i]] < rank[names[j]]
		}
		return names[i] < names[j]
	})
	for _, k := range names {
		text := string(doc[k])
		var s string
		if json.Unmarshal(doc[k], &s) == nil {
			text = s
		}
		v.fields = append(v.fields, [2]string{sanitize.Name(k), sanitize.Line(text)})
	}
	return v
}

func (v *lineView) Init()         {}
func (v *lineView) Update(any)    {}
func (v *lineView) Title() string { return "line " + v.key }
func (v *lineView) Crumb() string { return "line " + v.key }

func (v *lineView) Keys() []shell.Key { return v.scroll.Keys() }

// wrap cuts plain s into lines of at most w cells.
func wrap(s string, w int) []string {
	var out []string
	var b strings.Builder
	used := 0
	for _, r := range s {
		rw := table.Width(string(r))
		if used+rw > w && used > 0 {
			out, used = append(out, b.String()), 0
			b.Reset()
		}
		b.WriteRune(r)
		used += rw
	}
	return append(out, b.String())
}

func (v *lineView) View(w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	const label = 10
	out := []string{v.paint.Paint("accent", table.Truncate("bus line "+v.key, w))}
	for _, f := range v.fields {
		name := table.Pad(f[0], label)
		for _, part := range wrap(f[1], max(w-label-1, 1)) {
			out = append(out, table.Truncate(strings.TrimRight(name+" "+part, " "), w))
			name = strings.Repeat(" ", label)
		}
	}
	return v.scroll.View(out, w, h, v.paint)
}
