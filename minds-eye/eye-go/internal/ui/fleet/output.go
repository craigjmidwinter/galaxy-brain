package fleet

import (
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// Schema names the JSON of `eye-go fleet --json`.
const Schema = "eye-fleet/1"

// JSONRow is one row of the view model.
type JSONRow struct {
	ID      string `json:"id"`
	Name    string `json:"name"`
	Host    string `json:"host"`
	Live    bool   `json:"live"`
	State   string `json:"state"`
	Kind    string `json:"kind"`
	Project string `json:"project"`
}

// JSONDoc is the view model: the rows the table would draw, untracked ones apart.
type JSONDoc struct {
	Schema    string    `json:"schema"`
	At        float64   `json:"at"`
	Source    string    `json:"source"`
	All       bool      `json:"all"`
	Rows      []JSONRow `json:"rows"`
	Untracked []JSONRow `json:"untracked"`
}

// Document makes the view model of d with the view's defaults, or everything with all.
func Document(d Data, all bool) JSONDoc {
	doc := JSONDoc{Schema: Schema, At: d.Now, Source: "sessions-index", All: all, Rows: []JSONRow{}, Untracked: []JSONRow{}}
	if d.Index == nil {
		doc.Source = "fleet+federation"
	}
	for _, s := range build(d) {
		if !s.visible(all) {
			continue
		}
		r := JSONRow{ID: s.id, Name: s.name, Host: s.host, Live: s.live, State: s.state, Kind: s.kind, Project: s.project}
		if s.untracked {
			doc.Untracked = append(doc.Untracked, r)
		} else {
			doc.Rows = append(doc.Rows, r)
		}
	}
	return doc
}

// textWidth is wide enough for every column at its widest.
const textWidth = 160

// Text is the table as plain sanitised text, flat, in the default order.
func Text(d Data, all bool) string {
	v := New(Options{Painter: table.Plain{}})
	v.all = all
	v.Update(d)
	v.hasCtx, v.hasProject = true, true // the printed table keeps every column
	head, lines, _, _ := v.lines(textWidth, false, false)
	out := append([]string{strings.TrimRight(head, " ")}, lines...)
	if d.NoIndex {
		out = append([]string{noIndexLine}, out...)
	}
	return strings.Join(out, "\n") + "\n"
}
