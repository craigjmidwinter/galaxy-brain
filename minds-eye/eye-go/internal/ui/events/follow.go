package events

import (
	"context"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

const (
	// BackfillLines is how many bus lines the view starts with.
	BackfillLines = 200
	// backfillBytes is how far before the end of the bus the stream is resumed to find them. It is
	// under stemd's 1 MiB replay limit, so the resume is not itself a resync.
	backfillBytes = 512 << 10
	batchMax      = 1000
)

// settle is the silence after which the backfill is taken to be complete, for a bus whose last
// bytes are not a line the stream sends.
var settle = 500 * time.Millisecond

var retry = []time.Duration{time.Second, 2 * time.Second, 4 * time.Second, 8 * time.Second, 15 * time.Second}

// Source is what Follow reads; *stemd.Client is one.
type Source interface {
	Bus(ctx context.Context) (stemd.Bus, error)
	Events(ctx context.Context, fromID int64) <-chan stemd.BusEvent
}

// Paced is a Source that is not asked for the end of the bus again sooner than RetryAfter.
type Paced interface{ RetryAfter() time.Duration }

// pause is the wait after the failed read n (from 0) of src's bus.
func pause(src Source, n int) time.Duration {
	d := retry[min(n, len(retry)-1)]
	if p, ok := src.(Paced); ok {
		d = max(d, p.RetryAfter())
	}
	return d
}

// Data is the message the view takes: bus events in the stream's order. With Replace they are the
// whole log and what the view held is dropped.
type Data struct {
	Events  []stemd.BusEvent
	Replace bool
}

// Follow reads the bus until ctx ends or stemd is refused, and posts Data. It runs outside the
// UI's goroutine; the wiring hands each message to Seed and to the shell.
//
// The backfill and the live tail are one stream, so there is no join to lose or repeat a line at:
// /api/bus gives the end of the bus (/api/bus carries no lines), the stream resumes a little
// before it, and the last BackfillLines lines up to that end are posted first, with Replace.
func Follow(ctx context.Context, src Source, post func(Data)) {
	var end int64
	for n := 0; ; n++ {
		b, err := src.Bus(ctx)
		if ctx.Err() != nil {
			return
		}
		if err == nil {
			end = max(b.Size, 0)
			break
		}
		if stemd.NotServed(err) { // no route to the bus: say so once, never retry
			post(Data{Events: []stemd.BusEvent{{Kind: stemd.EventClosed, Err: stemd.ErrNoEventStream}}})
			return
		}
		if stemd.IsRefusal(err) {
			post(Data{Events: []stemd.BusEvent{{Kind: stemd.EventClosed, Err: err}}})
			return
		}
		post(Data{Events: []stemd.BusEvent{{Kind: stemd.EventReconnecting, Since: time.Now(), Err: err}}})
		select {
		case <-time.After(pause(src, n)):
		case <-ctx.Done():
			return
		}
	}

	from := max(end-backfillBytes, 0)
	ch := src.Events(ctx, from)
	var back []stemd.BusEvent
	lines, filling, first := 0, true, true
	quiet := time.NewTimer(settle)
	defer quiet.Stop()
	flush := func() {
		if !filling {
			return
		}
		filling = false
		post(Data{Events: back, Replace: true})
		back = nil
	}
	add := func(e stemd.BusEvent) {
		back = append(back, e)
		if e.Kind == stemd.EventLine {
			lines++
		}
		for lines > BackfillLines {
			if back[0].Kind == stemd.EventLine {
				lines--
			}
			back = back[1:]
		}
	}
	if from == end {
		flush()
	}
	for {
		select {
		case <-ctx.Done():
			return
		case <-quiet.C:
			// A reconnect or a slow first answer is not the end of the backfill.
			if len(back) > 0 {
				flush()
			}
		case e, ok := <-ch:
			if !ok {
				flush()
				return
			}
			if filling {
				quiet.Reset(settle)
				switch {
				case e.Kind == stemd.EventLine && e.ID <= end:
					// A resume inside a line yields its tail first, which is no line.
					cut := first && from > 0 && e.TS == 0 && e.State == "" && e.Session == ""
					first = false
					if !cut {
						add(e)
					}
					if e.ID == end {
						flush()
					}
					continue
				case e.Kind == stemd.EventResync:
					add(e)
					continue
				}
				flush()
			}
			batch := []stemd.BusEvent{e}
		drain:
			for len(batch) < batchMax {
				select {
				case e, ok := <-ch:
					if !ok {
						break drain
					}
					batch = append(batch, e)
				default:
					break drain
				}
			}
			post(Data{Events: batch})
		}
	}
}
