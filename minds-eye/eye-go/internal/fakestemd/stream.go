package fakestemd

import (
	"encoding/json"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"
)

type screen struct {
	text       string
	cols, rows int
	seq        int64
	at         float64
}

type busLine struct {
	end  int64 // byte offset just after the line's newline: the SSE id
	data string
}

type busSub struct {
	off     int64
	dropped bool
	rc      *http.ResponseController
}

// SetScreen sets what a session's pane shows. session is "name", or
// "name@runner" for a remote one. text is SGR-coloured lines.
func (f *Fake) SetScreen(session, text string, cols, rows int) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.seq++
	f.screens[session] = &screen{text, cols, rows, f.seq, float64(time.Now().UnixMilli()) / 1000}
	delete(f.dropped, session)
	f.wake()
}

// Drop ends a session: its screen and dialog are gone, its local fleet row is
// removed, and open mirror streams get "event: gone" and stay open until
// SetScreen brings it back.
func (f *Fake) Drop(session string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	delete(f.screens, session)
	delete(f.bodies, "/api/dialog/"+session)
	f.dropped[session] = true
	if raw, ok := f.bodies["/api/fleet"].(json.RawMessage); ok {
		var doc map[string]any
		if json.Unmarshal(raw, &doc) == nil {
			agents, _ := doc["agents"].([]any)
			kept := []any{}
			for _, a := range agents {
				if row, ok := a.(map[string]any); !ok || row["session"] != session {
					kept = append(kept, a)
				}
			}
			doc["agents"] = kept
			f.bodies["/api/fleet"] = encode(doc)
		}
	}
	f.wake()
}

// CutStreams closes every open stream, as a restarting stemd or a dropped
// tunnel would. New streams are accepted.
func (f *Fake) CutStreams() {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.cut++
	f.wake()
}

// PushBus appends one event to the bus and returns its id (the byte offset
// after it). line is a JSON string, or any value to encode.
func (f *Fake) PushBus(line any) int64 {
	var data string
	if s, ok := line.(string); ok {
		data = strings.NewReplacer("\r", " ", "\n", " ").Replace(s)
	} else {
		data = string(encode(line))
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.busEnd += int64(len(data)) + 1
	f.bus = append(f.bus, busLine{f.busEnd, data})
	for sub := range f.busSubs {
		if f.busEnd-sub.off > f.opts.MaxBehind && !sub.dropped {
			sub.dropped = true
			// Unblocks a write stuck on a client that stopped reading; a writer
			// without deadlines is dropped when its write returns.
			_ = sub.rc.SetWriteDeadline(time.Now())
		}
	}
	f.wake()
	return f.busEnd
}

// EventSubscribers is the number of open /events streams not yet dropped.
func (f *Fake) EventSubscribers() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	n := 0
	for sub := range f.busSubs {
		if !sub.dropped {
			n++
		}
	}
	return n
}

// ScreenSubscribers is the number of open mirror streams for a session.
func (f *Fake) ScreenSubscribers(session string) int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.scrSubs[session]
}

func startSSE(w http.ResponseWriter) *http.ResponseController {
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(http.StatusOK)
	rc := http.NewResponseController(w)
	_ = rc.Flush()
	return rc
}

func send(w http.ResponseWriter, rc *http.ResponseController, frame string) bool {
	if _, err := w.Write([]byte(frame)); err != nil {
		return false
	}
	_ = rc.Flush()
	return true
}

func (f *Fake) serveEvents(w http.ResponseWriter, r *http.Request) {
	asked, err := strconv.ParseInt(r.Header.Get("Last-Event-ID"), 10, 64)
	resume := err == nil && asked >= 0

	f.mu.Lock()
	from, resync, cut := f.busEnd, false, f.cut
	if resume {
		from = asked
		if asked > f.busEnd || f.busEnd-asked > f.opts.ReplayMax {
			resync = true
			// The first line that starts within the last ReplayMax bytes.
			start := int64(0)
			for _, l := range f.bus {
				if start >= f.busEnd-f.opts.ReplayMax {
					break
				}
				start = l.end
			}
			from = start
		}
	}
	sub := &busSub{off: from, rc: http.NewResponseController(w)}
	f.busSubs[sub] = struct{}{}
	f.mu.Unlock()
	defer func() {
		f.mu.Lock()
		delete(f.busSubs, sub)
		f.mu.Unlock()
	}()

	rc := startSSE(w)
	if !send(w, rc, ": open\n\n") {
		return
	}
	if resync {
		data := encode(Row{"asked": asked, "from": from})
		if !send(w, rc, "event: resync\ndata: "+string(data)+"\n\n") {
			return
		}
	}
	idle := time.NewTicker(f.opts.Keepalive)
	defer idle.Stop()
	for {
		f.mu.Lock()
		var next *busLine
		for i := range f.bus {
			if f.bus[i].end > sub.off {
				l := f.bus[i]
				next = &l
				break
			}
		}
		stop, changed := sub.dropped || f.cut != cut, f.changed
		f.mu.Unlock()
		if stop {
			return
		}
		if next != nil {
			if !send(w, rc, fmt.Sprintf("id: %d\ndata: %s\n\n", next.end, next.data)) {
				return
			}
			f.mu.Lock()
			sub.off = next.end
			f.mu.Unlock()
			idle.Reset(f.opts.Keepalive)
			continue
		}
		select {
		case <-r.Context().Done():
			return
		case <-changed:
		case <-idle.C:
			if !send(w, rc, ": keepalive\n\n") {
				return
			}
		}
	}
}

func remoteOf(session string) (name, runner string, remote bool) {
	i := strings.LastIndex(session, "@")
	if i < 0 {
		return session, "", false
	}
	return session[:i], session[i+1:], true
}

func cursorOf(s *screen) Row {
	return Row{"x": 0, "y": max(0, s.rows-1), "visible": false}
}

func (f *Fake) serveScreen(w http.ResponseWriter, r *http.Request, session string, legacy bool) {
	f.mu.Lock()
	s := f.screens[session]
	f.mu.Unlock()
	if s == nil {
		// Legacy, "<x>/stream": the screen route's error, deliberately not a 404.
		if legacy && strings.HasSuffix(session, "/stream") {
			reply(w, http.StatusOK, noSessionBody(session))
			return
		}
		noSession(w, session)
		return
	}
	name, runner, remote := remoteOf(session)
	if remote {
		reply(w, http.StatusOK, Row{"session": session, "runner": runner, "remote": true, "name": name,
			"cols": s.cols, "rows": s.rows, "height": s.rows, "captured_at": s.at, "text": s.text, "truncated": false,
			"bytes": len(s.text), "mode": "read-only", "status": 200})
		return
	}
	asked, err := strconv.Atoi(r.URL.Query().Get("lines"))
	if err != nil {
		asked = 60
	}
	n := max(1, min(5000, asked))
	lines := strings.Split(s.text, "\n")
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	out := Row{"session": session, "window": "@1", "html": "", "text": strings.Join(lines, "\n"),
		"cols": s.cols, "rows": len(lines), "height": s.rows, "captured_at": s.at, "cursor": cursorOf(s), "mode": "read-only",
		"lines_asked": asked, "truncated": asked > 5000}
	if legacy {
		// Today's local screen: rows is the number of lines captured.
		out = Row{"session": session, "window": "@1", "html": "", "text": out["text"], "rows": len(lines)}
	}
	reply(w, http.StatusOK, out)
}

func (f *Fake) serveStream(w http.ResponseWriter, r *http.Request, session string) {
	f.mu.Lock()
	if f.screens[session] == nil && !f.dropped[session] {
		f.mu.Unlock()
		noSession(w, session)
		return
	}
	cut := f.cut
	f.scrSubs[session]++
	f.mu.Unlock()
	defer func() {
		f.mu.Lock()
		f.scrSubs[session]--
		f.mu.Unlock()
	}()

	rc := startSSE(w)
	idle := time.NewTicker(f.opts.Keepalive)
	defer idle.Stop()
	_, _, remote := remoteOf(session)
	last, gone := int64(0), false
	for {
		f.mu.Lock()
		s, stop, changed := f.screens[session], f.cut != cut, f.changed
		f.mu.Unlock()
		if stop {
			return
		}
		// Only the newest screen is ever sent: nothing is queued for a slow reader.
		frame := ""
		switch {
		case s != nil && s.seq != last:
			body := Row{"session": session, "seq": s.seq, "captured_at": s.at, "cols": s.cols,
				"rows": s.rows, "cursor": cursorOf(s), "text": s.text}
			if remote {
				body["remote"] = true
			}
			frame = fmt.Sprintf("event: frame\nid: %d\ndata: %s\n\n", s.seq, encode(body))
			last, gone = s.seq, false
		case s == nil && !gone:
			data, _ := json.Marshal(Row{"session": session, "code": "no-such-session"})
			frame = "event: gone\ndata: " + string(data) + "\n\n"
			gone = true
		}
		if frame != "" {
			if !send(w, rc, frame) {
				return
			}
			idle.Reset(f.opts.Keepalive)
			continue
		}
		select {
		case <-r.Context().Done():
			return
		case <-changed:
		case <-idle.C:
			if !send(w, rc, ": keepalive\n\n") {
				return
			}
		}
	}
}
