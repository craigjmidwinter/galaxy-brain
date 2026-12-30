package stemd

import (
	"context"
	"io"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
)

func TestSSEReader(t *testing.T) {
	in := ": open\n\n" +
		"event: frame\r\nid: 7\r\ndata: {\"a\":\r\ndata: 1}\r\n\r\n" +
		": keepalive\n\n" +
		"event: nothing\n\n" +
		"data:no-space\n\n" +
		"id: 9\nevent: resync\ndata: x\n\n" +
		"data: cut by the end"
	r := newSSEReader(strings.NewReader(in))
	want := []sseEvent{
		{Event: "frame", ID: "7", HasID: true, Data: "{\"a\":\n1}"},
		{Data: "no-space"},
		{Event: "resync", ID: "9", HasID: true, Data: "x"},
	}
	for i, w := range want {
		got, err := r.Next()
		if err != nil || got != w {
			t.Fatalf("event %d = %+v, %v; want %+v", i, got, err, w)
		}
	}
	if _, err := r.Next(); err != io.EOF {
		t.Errorf("end: %v", err)
	}
	long := "data: " + strings.Repeat("x", maxSSELine+1) + "\n\n"
	if _, err := newSSEReader(strings.NewReader(long)).Next(); err != errSSELine {
		t.Errorf("long line: %v", err)
	}
}

// next reads frames until pred holds.
func next(t *testing.T, ch <-chan Frame, what string, pred func(Frame) bool) Frame {
	t.Helper()
	deadline := time.After(10 * time.Second)
	for {
		select {
		case f, ok := <-ch:
			if !ok {
				t.Fatalf("waiting for %s: the channel closed", what)
			}
			if pred(f) {
				return f
			}
		case <-deadline:
			t.Fatalf("no %s within 10 s", what)
		}
	}
}

func screenWith(text string) func(Frame) bool {
	return func(f Frame) bool { return f.Kind == FrameScreen && strings.Contains(string(f.Text), text) }
}

func noStream(t *testing.T, f *fakestemd.Fake) {
	t.Helper()
	for _, p := range paths(f) {
		if strings.HasSuffix(p, "/stream") {
			t.Errorf("a request went to %s", p)
		}
	}
}

func TestScreenPollsWithoutTheStreamContract(t *testing.T) {
	for _, legacy := range []bool{false, true} {
		f := fakestemd.New(fakestemd.Options{})
		if legacy {
			// A stemd from before eye-contract/1 that is the conductor.
			f.Legacy()
			f.Set("/api/health", fakestemd.Row{"ok": true, "conductor": true, "writes": true})
		}
		c, ctx := fakeClient(t, f, fast())
		ch := c.ScreenStream(ctx, Target{Session: "demo-build"})
		fr := next(t, ch, "a screen", screenWith("demo"))
		if !fr.Polled || fr.Seq != 0 {
			t.Errorf("legacy %v: frame %+v, want polled", legacy, fr)
		}
		f.SetScreen("demo-build", "second screen", 80, 24)
		next(t, ch, "the second screen", screenWith("second screen"))
		f.Drop("demo-build")
		next(t, ch, "gone", func(f Frame) bool { return f.Kind == FrameGone && f.Polled })
		f.SetScreen("demo-build", "back again", 80, 24)
		next(t, ch, "the screen back", screenWith("back again"))
		noStream(t, f)
		if n := count(f, "/api/screen/demo-build"); n < 4 {
			t.Errorf("legacy %v: %d polls", legacy, n)
		}
		f.AssertOnlyGET(t)
	}
}

func streamHealth(f *fakestemd.Fake) {
	f.Set("/api/health", fakestemd.Row{"ok": true, "eye_contract": 1, "features": []string{"screen-stream"},
		"door": "unix", "conductor": true, "writes": false})
}

func TestScreenStream(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{})
	streamHealth(f)
	c, ctx := fakeClient(t, f, fast())
	ch := c.ScreenStream(ctx, Target{Session: "demo-build"})
	fr := next(t, ch, "a streamed screen", screenWith("demo"))
	if fr.Polled || fr.Seq == 0 || fr.Cols != 80 || fr.Cursor != Some(Cursor{0, 23, false}) {
		t.Errorf("frame %+v", fr)
	}
	f.SetScreen("demo-build", "streamed two", 80, 24)
	fr2 := next(t, ch, "the second frame", screenWith("streamed two"))
	if fr2.Seq <= fr.Seq {
		t.Errorf("seq %d after %d", fr2.Seq, fr.Seq)
	}

	f.CutStreams()
	re := next(t, ch, "reconnecting", func(f Frame) bool { return f.Kind == FrameReconnecting })
	if re.Since.IsZero() || re.Err == nil {
		t.Errorf("reconnecting frame %+v", re)
	}
	next(t, ch, "the screen after reconnecting", screenWith("streamed two"))

	f.Drop("demo-build")
	next(t, ch, "gone", func(f Frame) bool { return f.Kind == FrameGone && !f.Polled })
	if n := count(f, "/api/screen/demo-build"); n != 0 {
		t.Errorf("%d polls while the stream was live", n)
	}
	if n := count(f, "/api/screen/demo-build/stream"); n != 2 {
		t.Errorf("%d stream requests, want 2", n)
	}
}

func TestStreamThatIsNotAStreamFallsBackOnce(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{})
	streamHealth(f)
	var streams atomic.Int32
	h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/stream") {
			// Today's stemd reads the path as a session's screen.
			streams.Add(1)
			w.Header().Set("Content-Type", "application/json")
			io.WriteString(w, `{"error": "no such session", "session": "demo-build/stream"}`)
			return
		}
		f.ServeHTTP(w, r)
	})
	var mu sync.Mutex
	var told []string
	opts := fast()
	opts.Notify = func(m string) { mu.Lock(); told = append(told, m); mu.Unlock() }
	c, ctx := fakeClient(t, h, opts)

	fr := next(t, c.ScreenStream(ctx, Target{Session: "demo-build"}), "a screen", screenWith("demo"))
	if !fr.Polled {
		t.Errorf("frame %+v, want polled", fr)
	}
	fr = next(t, c.ScreenStream(ctx, Target{Host: "greenhouse", Session: "demo-installer"}), "a remote screen", screenWith("remote"))
	if !fr.Polled || !fr.Remote {
		t.Errorf("remote frame %+v", fr)
	}
	if n := streams.Load(); n != 1 {
		t.Errorf("%d stream requests, want 1 then polling for the process", n)
	}
	mu.Lock()
	defer mu.Unlock()
	if len(told) != 1 || !strings.Contains(told[0], "polling") {
		t.Errorf("told %q, want one message", told)
	}
}

func TestStreamWatchdog(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{Keepalive: time.Minute})
	streamHealth(f)
	opts := fast()
	opts.Watchdog = 300 * time.Millisecond
	c, ctx := fakeClient(t, f, opts)
	ch := c.ScreenStream(ctx, Target{Session: "demo-build"})
	next(t, ch, "a screen", screenWith("demo"))
	re := next(t, ch, "reconnecting", func(f Frame) bool { return f.Kind == FrameReconnecting })
	if re.Err == nil || !strings.Contains(re.Err.Error(), "silent") {
		t.Errorf("reconnecting %+v, want the watchdog", re)
	}
	next(t, ch, "the screen again", screenWith("demo"))
}

func nextEvent(t *testing.T, ch <-chan BusEvent, what string, pred func(BusEvent) bool) BusEvent {
	t.Helper()
	deadline := time.After(10 * time.Second)
	for {
		select {
		case e, ok := <-ch:
			if !ok {
				t.Fatalf("waiting for %s: the channel closed", what)
			}
			if pred(e) {
				return e
			}
		case <-deadline:
			t.Fatalf("no %s within 10 s", what)
		}
	}
}

func lineMsg(msg string) func(BusEvent) bool {
	return func(e BusEvent) bool { return e.Kind == EventLine && e.Msg == Text(msg) }
}

func TestEventsResume(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{})
	c, ctx := fakeClient(t, f, fast())
	ch := c.Events(ctx, 0)
	first := nextEvent(t, ch, "the fixture line", lineMsg("demo"))
	if first.ID <= 0 || first.Session != "demo-build" || !strings.Contains(string(first.Raw), `"demo-build"`) {
		t.Errorf("first %+v", first)
	}
	f.PushBus(fakestemd.Row{"session": "s", "msg": "live"})
	live := nextEvent(t, ch, "a live line", lineMsg("live"))

	f.CutStreams()
	f.PushBus(fakestemd.Row{"session": "s", "msg": "while away"})
	re := nextEvent(t, ch, "reconnecting", func(e BusEvent) bool { return e.Kind == EventReconnecting })
	if re.Since.IsZero() || re.ID != live.ID {
		t.Errorf("reconnecting %+v", re)
	}
	away := nextEvent(t, ch, "the line pushed while away", lineMsg("while away"))
	if away.ID <= live.ID {
		t.Errorf("ids %d then %d", live.ID, away.ID)
	}

	var ids []string
	for _, r := range f.Requests() {
		if r.Path == "/events" {
			ids = append(ids, r.Header.Get("Last-Event-ID"))
		}
	}
	if len(ids) != 2 || ids[0] != "0" || ids[1] != strconv.FormatInt(live.ID, 10) {
		t.Errorf("Last-Event-ID %q, want [0 %d]", ids, live.ID)
	}
}

func TestEventsResync(t *testing.T) {
	f := fakestemd.New(fakestemd.Options{ReplayMax: 200})
	for i := range 20 {
		f.PushBus(fakestemd.Row{"session": "s", "msg": "line " + strconv.Itoa(i), "pad": strings.Repeat("p", 40)})
	}
	c, ctx := fakeClient(t, f, fast())
	ch := c.Events(ctx, 1)
	rs := nextEvent(t, ch, "a resync", func(e BusEvent) bool { return e.Kind != EventReconnecting })
	if rs.Kind != EventResync || rs.Asked != 1 || rs.From <= 1 {
		t.Fatalf("first event %+v, want a resync", rs)
	}
	nextEvent(t, ch, "the newest line", lineMsg("line 19"))

	ctx2, cancel := context.WithCancel(ctx)
	ch2 := c.Events(ctx2, -1)
	for deadline := time.Now().Add(5 * time.Second); f.EventSubscribers() < 2; time.Sleep(10 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("the second stream never subscribed")
		}
	}
	f.PushBus(fakestemd.Row{"msg": "from now"})
	nextEvent(t, ch2, "a line from now", lineMsg("from now"))
	cancel()
	for range ch2 {
	}
}
