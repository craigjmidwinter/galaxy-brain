package fakestemd

import (
	"embed"
	"io/fs"
)

// The default fixtures, in two sets. testdata/captured holds responses cut from a scratch stemd
// (testdata/captured/CAPTURED.md). testdata/provisional holds the stand-ins for the routes that
// could not be captured; the gate reports each file of it until it is gone.

//go:embed testdata/captured/*.ok.json testdata/provisional/*.json
var fixtureFiles embed.FS

func defaultFixtures() []fs.FS {
	var out []fs.FS
	for _, dir := range []string{"testdata/captured", "testdata/provisional"} {
		sub, err := fs.Sub(fixtureFiles, dir)
		if err != nil {
			panic(err)
		}
		out = append(out, sub)
	}
	return out
}
