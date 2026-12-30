// Package asks is `:asks` (EPIC-read-only RO-08): the asks addressed to the operator, the board's
// pins and decisions, and what was closed today. It is the read half: nothing here writes to
// stemd, and it has no field to type a value into.
package asks

import (
	"context"
	"errors"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"time"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/sanitize"
	"galaxy-brain.invalid/minds-eye/eye-go/internal/stemd"
)

// DecidedLimit is how many closed items the view asks for.
const DecidedLimit = 20

// Why the write keys do nothing.
const (
	NeedsReadOnly = "read-only build"
	NeedsNoAnswer = "this host never answers"
	NeedsKey      = "needs this device's answer key"
)

// WriteNeeds is the reason a build on a transport cannot answer.
func WriteNeeds(readonly bool, kind stemd.Kind) string {
	switch {
	case readonly:
		return NeedsReadOnly
	case kind == stemd.KindUnix:
		return NeedsNoAnswer
	}
	return NeedsKey
}

// Source is the part of *stemd.Client the view reads.
type Source interface {
	Requests(context.Context) (stemd.Requests, error)
	Asks(context.Context) (stemd.Asks, error)
	Board(context.Context) (stemd.Board, error)
	Decided(context.Context, int) (stemd.Decided, error)
}

// Data is the message that loads the view: the three reads, each with its own error.
type Data struct {
	Requests                        stemd.Requests
	Board                           stemd.Board
	Decided                         stemd.Decided
	RequestsErr, BoardErr, DecidErr error
	// Asks is /api/asks, read only from a stemd with no /api/requests (the preview on the live
	// pin). RequestsErr is then that read's error.
	Asks  *stemd.Asks
	Needs string // why the write keys do nothing; "": read-only build
}

// Fetch does the view's GETs.
func Fetch(ctx context.Context, src Source) Data {
	var d Data
	d.Requests, d.RequestsErr = src.Requests(ctx)
	// Only the preview transport's own local refusal switches to /api/asks: a route is never chosen because a
	// stemd answered 404 (LEAD-AMENDMENTS, EC-04). A gated stemd's 404 stays an error the view shows.
	var se *stemd.StatusError
	if errors.As(d.RequestsErr, &se) && se.Status == 404 && se.Code == "not-on-live-pin" {
		var a stemd.Asks
		a, d.RequestsErr = src.Asks(ctx)
		d.Asks = &a
	}
	d.Board, d.BoardErr = src.Board(ctx)
	d.Decided, d.DecidErr = src.Decided(ctx, DecidedLimit)
	return d
}

// Count is the header's ask count over whichever list was read.
func (d Data) Count() int {
	if d.Asks != nil {
		return len(d.Asks.Asks)
	}
	return Count(d.Requests)
}

// Count is the header's ask count: the open asks addressed to the operator. Board items are not
// counted.
func Count(r stemd.Requests) int {
	n := 0
	for _, q := range r.Requests {
		if q.Store != "board" {
			n++
		}
	}
	return n
}

// item is one row, already sanitised; only the image URLs are kept as sent, for the opener,
// which checks them.
type item struct {
	key, id string
	kind    string // as the server says: choose, answer, …, or alert, todo

	session, project, host string // "" when not served

	text      []string
	options   []string
	optImages []string // parallel to options; "" for none
	image     string

	target, action, secret, secretAt string

	opened                 time.Time
	snoozed, pin, decision bool
	bare                   bool // from /api/asks, which serves no kind, options or spec
}

// answerable reports that the ask is of a kind the eye has answer keys for.
func (it item) answerable() bool {
	switch it.kind {
	case "choose", "answer", "approve", "live-control":
		return !it.pin && !it.decision
	}
	return false
}

func (it item) summary() string {
	for _, l := range it.text {
		if strings.TrimSpace(l) != "" {
			return strings.TrimSpace(l)
		}
	}
	return ""
}

// images are the item's image URLs, the card's first, with what each belongs to.
func (it item) images() (labels, urls []string) {
	if it.image != "" {
		labels, urls = append(labels, "card"), append(urls, it.image)
	}
	for i, u := range it.optImages {
		if u != "" {
			labels, urls = append(labels, "option "+strconv.Itoa(i+1)), append(urls, u)
		}
	}
	return labels, urls
}

// imageLine is `image: <host>`: the eye draws the host and never requests the URL.
func imageLine(raw string) string {
	u, err := url.Parse(raw)
	if err != nil || u.Hostname() == "" {
		return "image: (unreadable link)"
	}
	return "image: " + sanitize.Name(u.Hostname())
}

func lines(t stemd.Text) []string {
	parts := strings.Split(strings.ReplaceAll(string(t), "\r\n", "\n"), "\n")
	for i := range parts {
		parts[i] = sanitize.Line(parts[i])
	}
	return parts
}

// items are the rows, oldest first.
func items(d Data) []item {
	var out []item
	for _, q := range d.Requests.Requests {
		spec, _ := q.Spec.Get()
		image, _ := q.Image.Get()
		session, _ := q.Session.Get()
		host, _ := q.Host.Get()
		target, _ := spec.Target.Get()
		action, _ := spec.Action.Get()
		secret, _ := spec.Name.Get()
		sink, _ := spec.Sink.Get()
		optImages, _ := q.OptionImages.Get()
		it := item{
			id: sanitize.Name(q.ID), kind: sanitize.Name(q.Kind), project: sanitize.Name(q.Project),
			session: sanitize.Name(session), host: sanitize.Name(host), text: lines(q.Text),
			image: string(image), target: sanitize.Name(target), action: sanitize.Line(action),
			secret: sanitize.Line(secret), secretAt: sanitize.Line(sink),
			decision: q.Store == "board",
		}
		it.key = it.id
		if it.session == "" {
			it.session = sanitize.Name(q.By)
		}
		for i, o := range q.Options {
			it.options = append(it.options, sanitize.Line(o))
			img := ""
			if i < len(optImages) {
				img = string(optImages[i])
			}
			it.optImages = append(it.optImages, img)
		}
		it.opened, _ = time.Parse(time.RFC3339, string(q.Opened))
		_, it.snoozed = q.SnoozedUntil.Get()
		out = append(out, it)
	}
	if d.Asks != nil {
		for _, a := range d.Asks.Asks {
			it := item{
				id: sanitize.Name(a.ID), session: sanitize.Name(a.By), project: sanitize.Name(a.Project),
				text: lines(a.Text), bare: true,
			}
			it.key = it.id
			_, it.snoozed = a.SnoozedUntil.Get()
			if a.Opened > 0 {
				it.opened = time.Unix(int64(a.Opened), 0)
			}
			out = append(out, it)
		}
	}
	for _, p := range d.Board.Board {
		// Pins are alerts and todos. The board also lists open decisions, which /api/requests
		// serves (store "board"): one row, not two.
		if !bool(p.Open) || p.Kind == "decision" {
			continue
		}
		it := item{
			id: sanitize.Name(p.ID), kind: sanitize.Name(p.Kind), session: sanitize.Name(p.Owner),
			text: lines(p.Text), pin: true,
		}
		it.key = "pin:" + it.id
		if p.Pinned > 0 {
			it.opened = time.Unix(int64(p.Pinned), 0)
		}
		out = append(out, it)
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].opened.Before(out[j].opened) })
	return out
}

// closedLines are the items closed on now's day: id, summary and ending. Only an item the server
// calls answered is drawn as an answer.
func closedLines(d Data, now time.Time) [][3]string {
	var out [][3]string
	y, m, day := now.Date()
	for _, c := range d.Decided.Decided {
		cy, cm, cd := time.Unix(int64(c.DecidedAt), 0).In(now.Location()).Date()
		if cy != y || cm != m || cd != day {
			continue
		}
		by, _ := c.By.Get()
		outcome, _ := c.Outcome.Get()
		who := sanitize.Name(by)
		if who == "" {
			who = "?"
		}
		end := "closed"
		switch outcome {
		case "withdrawn":
			end = "withdrawn by " + who
		case "answered":
			answer := sanitize.Line(c.Label)
			if n, ok := c.Choice.Get(); answer == "" && ok && n >= 0 && n < len(c.Options) {
				answer = sanitize.Line(c.Options[n])
			}
			end = "answered by " + who
			if answer != "" {
				end += ": " + answer
			}
		}
		out = append(out, [3]string{sanitize.Name(c.ID), sanitize.Line(c.Text), end})
	}
	return out
}

// notServed is failure's word for a route the door does not have; the view dims it.
const notServed = "not served by this door"

// failure says why a read gave nothing, "" when it did.
func failure(err error, available bool) string {
	var se *stemd.StatusError
	var de *stemd.DecodeError
	var ae *stemd.AuthError
	switch {
	case err == nil && available:
		return ""
	case err == nil:
		return "unavailable"
	case stemd.NotServed(err):
		return notServed
	case errors.As(err, &se):
		if se.Kind != "" {
			return sanitize.Name(se.Kind) // the store stemd could not read
		}
		if se.Code != "" {
			return sanitize.Name(se.Code)
		}
		return "http " + strconv.Itoa(se.Status)
	case errors.As(err, &de):
		return "malformed answer"
	case errors.As(err, &ae):
		return "unauthorized"
	}
	return "unreachable"
}
