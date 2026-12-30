package events

import (
	"errors"
	"strings"
	"testing"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// Through a door with no events the view says so and what to type instead, and promises nothing.
func TestNoEventsPage(t *testing.T) {
	t.Cleanup(func() { latest, down = nil, nil })
	closed := func(err error) Data {
		return Data{Events: []stemd.BusEvent{{Kind: stemd.EventClosed, Err: err}}}
	}
	s, _ := launch(t, closed(stemd.ErrNoEventStream)) // opened before the answer
	if f := screen(s); !strings.Contains(f, noEventsLead) || strings.Contains(f, "stream closed") {
		t.Fatal(f)
	}
	Seed(closed(stemd.ErrNoEventStream))
	s.Key("esc")
	s.Jump("events")
	for _, sz := range [][2]int{{58, 20}, {80, 24}, {100, 30}, {160, 48}} {
		s.Resize(sz[0], sz[1])
		f := screen(s)
		for _, want := range []string{noEventsLead, "waiting will not bring them.", ":sessions  what every session is doing now", ":asks      what is waiting for an answer"} {
			if !strings.Contains(f, want) {
				t.Errorf("%v: no %q:\n%s", sz, want, f)
			}
		}
		for _, not := range []string{"SESSION", "</>", "<enter>", "resume"} {
			if strings.Contains(f, not) {
				t.Errorf("%v: %q is shown:\n%s", sz, not, f)
			}
		}
	}
	s, _ = launch(t, closed(errors.New("other")))
	if f := screen(s); !strings.Contains(f, "stream closed: other") {
		t.Error(f)
	}
}

type pacedSource struct{ Source }

func (pacedSource) RetryAfter() time.Duration { return 15 * time.Second }

// A paced source is never asked again sooner than it allows; the others keep the short first waits.
func TestPausePacesTheBus(t *testing.T) {
	for n := range 8 {
		if d := pause(pacedSource{}, n); d != 15*time.Second {
			t.Errorf("paced, after read %d: %v", n, d)
		}
	}
	if d := pause(nil, 0); d != time.Second {
		t.Errorf("not paced: %v", d)
	}
}

// While the bus cannot be read nothing is promised: through a door no line would come.
func TestReconnectingPromisesNoLines(t *testing.T) {
	s, _ := launch(t, Data{Events: []stemd.BusEvent{{Kind: stemd.EventReconnecting, Since: time.Now()}}})
	if f := screen(s); !strings.Contains(f, "retries by itself") || strings.Contains(f, "will resume") {
		t.Fatal(f)
	}
}
