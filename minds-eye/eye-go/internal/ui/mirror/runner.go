package mirror

import (
	"context"
	"sync"
	"sync/atomic"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// HideAfter is how long a hidden mirror keeps its subscription (a zoomed-away or tabbed-away side).
const HideAfter = 10 * time.Second

// Source is what a Runner reads. *stemd.Client is one.
type Source interface {
	ScreenStream(ctx context.Context, t stemd.Target) <-chan stemd.Frame
	Screen(ctx context.Context, t stemd.Target, lines int) (stemd.Screen, error)
}

// RunnerOptions tunes a Runner. The zero value is the production setting.
type RunnerOptions struct {
	// Now is the clock (default time.Now).
	Now func() time.Time
	// AfterFunc runs f after d and returns its stop (default time.AfterFunc).
	AfterFunc func(d time.Duration, f func()) (stop func() bool)
	// HideAfter is how long a hidden mirror keeps its stream (default HideAfter).
	HideAfter time.Duration
}

// Runner holds a mirror's subscription outside the model: it follows ScreenStream while the
// mirror is shown and turns each frame into a FrameMsg for send, which must be safe to call from
// any goroutine (Bubble Tea's Program.Send is). Hidden for more than HideAfter, it lets the stream
// go and says so with a FrameReconnecting, so the mirror never shows a stale screen as live; shown
// again, it subscribes afresh and the first frame is a fresh one.
type Runner struct {
	parent context.Context
	src    Source
	target stemd.Target
	send   func(any)
	o      RunnerOptions

	mu       sync.Mutex
	cancel   context.CancelFunc
	shown    bool
	hiddenAt time.Time
	timer    func() bool
	closed   bool

	// gen is the subscription's generation: every start and stop moves it on (see FrameMsg).
	gen atomic.Uint64
}

// NewRunner makes a runner for t. Nothing is subscribed until Show.
func NewRunner(parent context.Context, src Source, t stemd.Target, send func(any), o RunnerOptions) *Runner {
	if o.Now == nil {
		o.Now = time.Now
	}
	if o.AfterFunc == nil {
		o.AfterFunc = func(d time.Duration, f func()) func() bool { return time.AfterFunc(d, f).Stop }
	}
	if o.HideAfter <= 0 {
		o.HideAfter = HideAfter
	}
	return &Runner{parent: parent, src: src, target: t, send: send, o: o}
}

// Target is the session followed.
func (r *Runner) Target() stemd.Target { return r.target }

// Subscribed reports an open subscription.
func (r *Runner) Subscribed() bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.cancel != nil
}

// Show marks the mirror visible and subscribes if it is not.
func (r *Runner) Show() {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.closed {
		return
	}
	r.shown = true
	if r.timer != nil {
		r.timer()
		r.timer = nil
	}
	if r.cancel == nil {
		r.start()
	}
}

// Hide marks the mirror hidden. After HideAfter of staying hidden the subscription ends.
func (r *Runner) Hide() {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.closed || !r.shown {
		return
	}
	r.shown = false
	r.hiddenAt = r.o.Now()
	r.arm(r.o.HideAfter)
}

func (r *Runner) arm(d time.Duration) {
	if r.timer != nil {
		r.timer()
	}
	r.timer = r.o.AfterFunc(d, r.expire)
}

// expire ends the subscription of a mirror hidden for HideAfter; early, it waits the rest.
func (r *Runner) expire() {
	r.mu.Lock()
	r.timer = nil
	if r.closed || r.shown || r.cancel == nil {
		r.mu.Unlock()
		return
	}
	now := r.o.Now()
	if left := r.o.HideAfter - now.Sub(r.hiddenAt); left > 0 {
		r.arm(left)
		r.mu.Unlock()
		return
	}
	r.stop()
	gen := r.gen.Load()
	r.mu.Unlock()
	r.send(FrameMsg{Frame: stemd.Frame{Kind: stemd.FrameReconnecting, Target: r.target, Since: now}, gen: gen, cur: &r.gen})
}

// Close ends the subscription for good.
func (r *Runner) Close() {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.closed = true
	if r.timer != nil {
		r.timer()
		r.timer = nil
	}
	r.stop()
}

func (r *Runner) start() {
	ctx, cancel := context.WithCancel(r.parent)
	r.cancel = cancel
	ch := r.src.ScreenStream(ctx, r.target)
	gen := r.gen.Add(1)
	go func() {
		for f := range ch {
			if ctx.Err() != nil {
				continue // drain: a frame of an ended subscription is never shown
			}
			r.send(FrameMsg{Frame: f, gen: gen, cur: &r.gen})
		}
	}()
}

func (r *Runner) stop() {
	if r.cancel != nil {
		r.cancel()
		r.cancel = nil
		r.gen.Add(1)
	}
}

// Fetch reads lines of scrollback and sends the answer as a ScrollbackMsg. It is the model's
// Options.Fetch.
func (r *Runner) Fetch(t stemd.Target, lines int) {
	go func() {
		s, err := r.src.Screen(r.parent, t, lines)
		r.send(ScrollbackMsg{Target: t, Lines: lines, Screen: s, Err: err})
	}()
}
