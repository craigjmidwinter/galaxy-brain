# stemd example clients

Small programs that talk to a running `stemd` over its documented, stable routes only: standard library, no
install. The route reference is [../../docs/API.md](../../docs/API.md). The same data, as a page you can open
in a browser, is the [operator console](../../docs/CONSOLE.md).

| file | what it does | reads |
|---|---|---|
| [`sessions_and_asks.py`](sessions_and_asks.py) | lists the sessions and the open asks | `GET /api/fleet`, `GET /api/requests` |
| [`live_feed.py`](live_feed.py) | a minimal live front-end: follows the bus and prints one line per event (state, session, the first 60 characters of its text); reconnects with `Last-Event-ID`, backing off up to 30 s | `GET /events` |
| [`answer_ask.py`](answer_ask.py) | answers an open ask over HTTP with a signed answer (the one write a client may do; read its docstring for the environment it needs and the two things real use should not copy) | `GET /api/requests`, `POST /api/requests/<id>/respond` |
| [`ci_check.sh`](ci_check.sh) | runs `sessions_and_asks.py` against a throwaway `stemd` in a temp state directory | none of yours |
| [`ci_feed_check.sh`](ci_feed_check.sh) | runs `live_feed.py` against a throwaway `stemd`: a client with no token is refused off loopback, the token one prints a line appended through the CLI, it resumes after `stemd` restarts, and neither client follows a redirect (the token never reaches a second server) | none of yours |
| [`ci_answer_check.sh`](ci_answer_check.sh), [`ci_answer_sign_check.sh`](ci_answer_sign_check.sh) | the same for `answer_ask.py`, and for `stem-answer-sign` | none of yours |

CI runs all four checks when `ci.yml` is dispatched by hand or `release.yml` calls it (hosted runners are off since 2026-12-01), in the `suite` job of `.github/workflows/ci.yml`: "brainstem example
client" (`ci_check.sh`), "the example live feed follows the bus" (`ci_feed_check.sh`) and "the local key holder answers an ask (stem-answer-sign)" (its `--selftest`, then
`ci_answer_sign_check.sh`) on the Linux cells; "the example client answers an ask over HTTP"
(`ci_answer_check.sh`) on every cell, macOS included. Between those runs, a change to these files is gated on the fleet node,
where the checks are run by hand before it lands.

**What to expect, and what is measured.** On Linux each check ends with one line (measured on a Linux host,
2026-11-30): `ci_check: ok (client listed ask <id> over the stable routes)`, `ci_answer_check: ok (wrong key 422,
wrong token refused, right key resolved and verified)`, `stem-answer-sign selftest: ok`, and `ci_answer_sign_check: ok
(wrong key 422, unsafe seed refused before any request, wrong token refused, right key resolved and verified, no
secret printed)`. `ci_feed_check.sh` ends in `ci_feed_check: ok (over this host's LAN address: no token
401, right token printed the line in <n>s, resumed after a restart with no repeat, token never printed)` (measured
on a Linux host, 2026-12-01); on a host with no non-loopback address it says `over loopback (no LAN address here)`
and skips the no-token step, because a loopback caller needs no token. A failure of the feed check or either answer check ends in `<check>: FAIL: <reason>` and the last lines of the throwaway stemd's
log; `ci_check.sh` prints `ci_check: <what went wrong>` and exits 1. A Mac
user running `sh ci_answer_check.sh` should see the same `ci_answer_check: ok (...)` line. **On macOS that is
unmeasured:** CI ran it on the hosted macOS cell until that cell was removed on 2026-12-03, but nobody read that output
for this page; the `mac` workflow does not run it (it runs the three layers' suites), and it has not been run on a Mac by
hand. The script uses only `mktemp -d`, `sed -n` and `grep -q`/`-E`, which behave the same on macOS.

`STEMD_URL` (default `http://127.0.0.1:7431`) says where `stemd` is. **From another machine**, set `STEMD_TOKEN` to the LAN token
(`stemd --lan-token` prints it on the machine that runs `stemd`) and point `STEMD_URL` at that machine.
`sessions_and_asks.py` and `live_feed.py` send it as `Authorization: Bearer` and never print it; it is read from
the environment, never from the command line, where a process listing would show it. A loopback caller needs
no token. Where each step is explained, with the
signing rules, is the section "Example: answering an ask from your own client" in
[../../docs/API.md](../../docs/API.md#example-answering-an-ask-from-your-own-client).
