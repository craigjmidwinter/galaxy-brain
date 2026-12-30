package main

import (
	"bytes"
	"io"
	"strings"
	"sync"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/fakestemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/state"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/shell"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/twoup"
)

type lockedBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (l *lockedBuffer) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.Write(p)
}

func (l *lockedBuffer) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.String()
}

func waitFor(t *testing.T, out *lockedBuffer, want string) {
	t.Helper()
	for end := time.Now().Add(5 * time.Second); time.Now().Before(end); time.Sleep(10 * time.Millisecond) {
		if strings.Contains(out.String(), want) {
			return
		}
	}
	t.Fatalf("never drew %q:\n%q", want, out.String())
}

// startWatch runs `watch` on the fake with a pipe for its keyboard.
func startWatch(t *testing.T, f *fakestemd.Fake, session string) (io.Writer, *lockedBuffer, chan int) {
	t.Helper()
	isolate(t)
	client := stemd.New(stemd.NewFake(f), stemd.Options{})
	t.Cleanup(client.Close)
	in, keys := io.Pipe()
	t.Cleanup(func() { keys.Close() })
	out, done := &lockedBuffer{}, make(chan int, 1)
	go func() {
		done <- watchUI(client, shell.ContextMsg{Host: "demo", Stemd: "fake"}, stemd.Target{Session: stemd.Name(session)},
			out, io.Discard, tea.WithInput(in))
	}()
	return keys, out, done
}

func TestWatch(t *testing.T) {
	for name, quit := range map[string]string{":q": ":q\r", "ctrl-c": "\x03"} {
		t.Run(name, func(t *testing.T) {
			f := fakestemd.Demo()
			keys, out, done := startWatch(t, f, "brainstem")
			waitFor(t, out, "brainstem (read-only build) · ")
			f.SetScreen("brainstem", "first-marker\n", 80, 22)
			waitFor(t, out, "first-marker")
			io.WriteString(keys, "q")
			time.Sleep(200 * time.Millisecond)
			f.SetScreen("brainstem", "after-q-marker\n", 80, 22)
			waitFor(t, out, "after-q-marker")
			select {
			case code := <-done:
				t.Fatalf("q ended watch: exit %d", code)
			default:
			}
			if strings.Contains(out.String(), "session list ─") {
				t.Fatalf("watch drew more than the mirror:\n%q", out.String())
			}
			io.WriteString(keys, quit)
			select {
			case code := <-done:
				if code != exitOK {
					t.Fatalf("exit %d", code)
				}
			case <-time.After(5 * time.Second):
				t.Fatalf("%s did not quit", name)
			}
			f.AssertOnlyGET(t)
		})
	}
}

func TestWatchGone(t *testing.T) {
	keys, out, done := startWatch(t, fakestemd.Demo(), "nosuch")
	waitFor(t, out, goneHint)
	io.WriteString(keys, ":q\r")
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("did not quit")
	}
}

func TestWatchCommand(t *testing.T) {
	isolate(t)
	for _, c := range []struct {
		args []string
		code int
		err  string
	}{
		{[]string{"watch", "brainstem"}, exitNoStemd, noStemd},
		{[]string{"watch"}, exitUsage, watchUsage},
		{[]string{"watch", "a@"}, exitUsage, watchUsage},
		{[]string{"watch", "a\x1bb"}, exitUsage, watchUsage},
		{[]string{"focus"}, exitUsage, focusUsage},
		{[]string{"watchlist", "a,,b"}, exitUsage, watchlistUsage},
	} {
		var out, errb bytes.Buffer
		if code := run(c.args, &out, &errb); code != c.code || !strings.Contains(errb.String(), c.err) {
			t.Fatalf("%q: exit %d, stderr %q", c.args, code, errb.String())
		}
	}
}

// TestStateVerbs: what `focus` and `watchlist` write is what the two-up restores.
func TestStateVerbs(t *testing.T) {
	isolate(t)
	for _, args := range [][]string{{"focus", "demo-tests@tulip-box"}, {"watchlist", "a,b@h,c"}} {
		var out, errb bytes.Buffer
		if code := run(args, &out, &errb); code != exitOK {
			t.Fatalf("%v: exit %d, stderr %q", args, code, errb.String())
		}
	}
	store, err := state.OpenDefault()
	if err != nil {
		t.Fatal(err)
	}
	two := twoup.New(twoup.Options{Store: store})
	if got, ok := two.Occupant(twoup.Work).Target(); !ok || got != (stemd.Target{Session: "demo-tests", Host: "tulip-box"}) {
		t.Fatalf("work side %v %v", got, ok)
	}
	want := []stemd.Target{{Session: "a"}, {Session: "b", Host: "h"}, {Session: "c"}}
	got := two.WatchList()
	if len(got) != len(want) || got[0] != want[0] || got[1] != want[1] || got[2] != want[2] {
		t.Fatalf("watch list %v", got)
	}
	var out, errb bytes.Buffer
	if code := run([]string{"watchlist", ""}, &out, &errb); code != exitOK {
		t.Fatalf("exit %d, stderr %q", code, errb.String())
	}
	if s, _ := store.Load(); len(s.TwoUp.Watch) != 0 || s.TwoUp.Work.Session != "demo-tests" {
		t.Fatalf("state %+v", s.TwoUp)
	}
}
