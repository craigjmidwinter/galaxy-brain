package fakestemd

import (
	"encoding/json"
	"fmt"
	"io/fs"
	"strings"
)

type fixture struct {
	Request struct {
		Method string `json:"method"`
		Path   string `json:"path"`
	} `json:"request"`
	Status int             `json:"status"`
	Body   json.RawMessage `json:"body"`
}

// load fills the fake from the 200 GET fixtures at the root of fsys. Routing is
// by the request inside each file, not by its name. Error cases are for
// stemd's own selftest; here they are scripted with Fail.
func (f *Fake) load(fsys fs.FS) error {
	names, err := fs.Glob(fsys, "*.json")
	if err != nil {
		return err
	}
	if len(names) == 0 {
		return fmt.Errorf("no *.json files (is this a monorepo checkout?)")
	}
	for _, name := range names {
		raw, err := fs.ReadFile(fsys, name)
		if err != nil {
			return err
		}
		var x fixture
		if err := json.Unmarshal(raw, &x); err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		if x.Request.Method != "GET" || x.Status != 200 {
			continue
		}
		path, _, _ := strings.Cut(x.Request.Path, "?")
		path = strings.ReplaceAll(path, "%40", "@")
		switch {
		case path == "/events":
			var lines []json.RawMessage
			if err := json.Unmarshal(x.Body, &lines); err != nil {
				return fmt.Errorf("%s: %w", name, err)
			}
			for _, l := range lines {
				f.PushBus(l)
			}
		case strings.HasPrefix(path, "/api/screen/"):
			session := strings.TrimPrefix(path, "/api/screen/")
			if strings.HasSuffix(session, "/stream") {
				continue // a stream is made from the screen
			}
			var s struct {
				Text string `json:"text"`
				Cols int    `json:"cols"`
				Rows int    `json:"rows"`
				// A local screen's `rows` is the number of lines returned; the pane's
				// height is `height`.
				Height *int `json:"height"`
			}
			if err := json.Unmarshal(x.Body, &s); err != nil {
				return fmt.Errorf("%s: %w", name, err)
			}
			if s.Height != nil {
				s.Rows = *s.Height
			}
			f.SetScreen(session, s.Text, s.Cols, s.Rows)
		case path == "/api/health":
			// Made per request: it depends on the door being acted.
		default:
			f.bodies[path] = x.Body
		}
	}
	return nil
}
