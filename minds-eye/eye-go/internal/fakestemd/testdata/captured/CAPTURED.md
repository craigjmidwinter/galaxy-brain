# Captured fixtures (RO-21)

Responses of a real stemd, run scratch on a test machine (private tmux 3.4 server, temporary HOME and
state homes, a free loopback port, no agent in any pane), over an invented world.

- Source: ref `offers/sc05-e9b3315e`, commit `e9b3315e0615938c3c8285587dc3e6fb65cdbd52` (SC-05, on
  SC-01 `ac47199e07acef9759104ef2da7ff367ed98ba4a`).
- One capture for both sets: `git diff ac47199e e9b3315e -- brainstem/bin/stemd` adds
  `/api/sessions-index`, `/api/focus` and the records step, and changes no SC-01 route's handler.
- Script: `tools/eye_capture_contract.py` (it was `capture.py` in this directory). Run id: `eye-go/20261223T121947Z-1802475`.

## Files and their routes

| file | route |
|---|---|
| asks.ok.json | GET /api/asks |
| board.ok.json | GET /api/board |
| bus.ok.json | GET /api/bus |
| decided.ok.json | GET /api/decided |
| dialog.ok.json | GET /api/dialog/demo-review |
| events.ok.json | GET /events with `Last-Event-ID: 0` (the body is the frames' data, in order) |
| fleet.ok.json | GET /api/fleet |
| focus.ok.json | GET /api/focus, after `stem-focus demo-build` |
| health.ok.json | GET /api/health over the loopback port (the fake makes health per request and does not serve this file) |
| queue.ok.json | GET /api/queue, after one POST /api/enqueue to the scratch stemd |
| requests.ok.json | GET /api/requests |
| screen.ok.json | GET /api/screen/demo-build |
| sessions-index.ok.json | GET /api/sessions-index |
| ../../../ui/twoup/testdata/focus/api-focus.json | GET /api/focus |
| ../../../ui/twoup/testdata/focus/api-focus-none.json | GET /api/focus, before any focus line |
| ../../../ui/twoup/testdata/focus/bus-focus.jsonl | the bus line `stem-focus` wrote |

## Changes made to the responses

Each file is wrapped as `{request, status, body}` and re-indented. Then:

- the node's host name -> `fabric` (also inside ids);
- epoch seconds, as numbers, numeric strings and inside ids: shifted so the run's start is
  1798000000 (the order and the gaps are kept); RFC 3339 times shifted by the same amount;
- `now` -> 1798000000.5, `captured_at` -> 1798000000.25;
- `uptime` -> 12.5, `stale` -> 0.4, `surveys` -> 3, `quiet_for` -> 1.5, `waiting` -> 4.0,
  `tries` -> 1, `watch_age` -> 4.0;
- stemd's pid -> 4242; `pane_pid` -> "4000" (demo-build), "4001" (demo-review), still strings;
- the queue id -> `demo00.1`; the build hash -> `0123456789ab`.

A fleet row's `note` still says "no output for 14s": it is stemd's sentence, left as served.

The focus files also:

- api-focus.json: `session` demo-build -> `brainstem` (a session of the demo fleet);
- bus-focus.jsonl: the one real line, `session` and `msg` -> a session of the demo fleet, then three copies derived
  from it (ts +1, +2, +3): a session not in the fleet, `source` `someone-else`, and a line
  mirrored from another host (`origin` `maple`).

## Not captured (still in ../provisional)

- federation.ok.json: needs a second host. With no runner configured the real stemd answered
  `{at, self: "", runners: []}`, which has no row for the tests to read.
- screen-remote.ok.json: needs a session on a runner.
- screen-stream.ok.json: stemd at e9b3315e has no stream route (SC-04);
  `GET /api/screen/demo-build/stream` answered 404 `no-such-session` for "demo-build/stream".
