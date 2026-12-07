# Sending into a session on another machine

`stem-send --host HOST SESSION TEXT` asks **another machine's** stemd to type TEXT into one of its sessions. It is **off by default** on
every machine, at two layers: a **runner** copies nothing off the conductor's bus until its operator creates a `remote-send-intake` file, and a **target** types nothing until its
operator writes a `send-hosts` file naming who may. **Do not turn either on yet** (see below). This page says what turning them on would do, what is
refused and why, and what is and is not measured. The design and the alternatives it was chosen over are in
`katra/tasks/2026-11-29-h1-remote-half-sending-into-a-session-on-another-host.md`; the event kinds are in [schema/events.md](../schema/events.md).

## How it works, in one paragraph

Nothing is pushed to the other machine and no port is opened for it. The sender's stemd appends one `send-requested` line to **its own** bus. The
federation carries it to the target's bus: a **conductor's** mirror copies a runner's lines onto the conductor's bus, stamping each with the `origin` it came from; a
**runner** (a machine with a `conductor.json`) tails the conductor's bus as it always has, and, **only if its operator has created `remote-send-intake`**, also takes in the lines
on it that are one of the four remote-send kinds **and** addressed (`to_host`) to this runner, verbatim. A line the conductor wrote itself has no `origin`, so the runner stamps it
with the conductor's name from its own `conductor.json`; a line already stamped is copied as it came and **never restamped**, and one whose stamp is malformed, or names this
machine, is refused. The **target's** stemd reads its own bus and, for a request addressed to it, runs it through the same `enqueue` a local `stem-send` uses: the same checks,
the same queue, the same guard (it will not type into a dialog or over a draft), the same typing. It answers with `send-request-accepted` (carrying the queued message's id) or
`send-request-refused` (carrying its reason), both **addressed to the requester**, and, when the queue reaches its verdict on the message, one `send-request-outcome` (the queue's own
`sent` or `send-refused` line carries no address, so nothing would carry it back). `--wait` blocks on the sender's bus for those and exits 0 only when the outcome says the text is in the pane.

## Turning it on (the target machine)

**Do not turn it on yet.** The origin check this feature rests on is pending a security review, so no machine should have a `send-hosts` file or a `remote-send-intake` file until that review clears; with neither, remote typing stays off. (A default-on for the conductor's own host was proposed and **not built**: it was ruled out.)

Two files, on two machines. On the **runner** that should take requests in, create `$GB_STATE/remote-send-intake` (an empty regular file, not a symlink; read per line, no restart; remove it to stop). On the **target**, create `$CC_COCKPIT_STATE/send-hosts` (default `~/.cockpit/send-hosts`), one host name per line, `#` for comments:

```
# machines that may type into this one
build-box
```

The file counts only if it is a regular file owned by the daemon's user that group and other cannot write (the same test as `lease-relays` and `operator.json`;
`chmod 600`). A file that is missing, empty, a symlink, or writable by others allows **no one**, and the reason is printed on the daemon's stderr. Edits are picked
up within about five seconds; no restart. Removing a name, or the file, turns it off the same way.

A name here is the `origin` the mirror stamps, not anything the request says about itself. A request body that claims a different `from_host` is shown in the
audit trail and trusted for nothing.

## What is refused, and why

Every refusal is a `send-request-refused` line with the request id and the reason, so the sender sees the target's reason, not a timeout. **Nothing is typed in any of them.**

| Refused | Reason |
|---|---|
| no `send-hosts` file, or the sender's origin is not in it | the operator has not allowed that machine |
| (at the runner) a line that is not one of the four kinds, or is addressed to another machine, or arrives with a malformed or self-naming stamp | the intake copies nothing else off the conductor's bus; the line stays where it was and nothing is answered |
| the line has no `origin` (it was written on this machine) | typing on this machine is plain `stem-send`; a remote request must have been carried here. A request from this host to itself is refused the same way |
| the request is older than 300 seconds, undated, or dated in the future | a request that sat for hours is not typed |
| the request id was seen before | a replayed or redelivered request types at most once, across restarts (the id is recorded before the door is called) |
| a malformed id or session name, no text, or more than 16000 bytes of text | the limit is in **bytes**: a text of 8001 two-byte characters is over it. The sender's stemd refuses it before recording anything |
| the target's own guard: no such session, a dialog on screen, a draft in the composer, no agent in the pane | the same answers a local send gets; they come back carried in the refusal or the `send-refused` line |

## Exit codes of `stem-send --host`

Without `--wait` it exits 3: the request is recorded, nothing is typed from here, and it says so. With `--wait` (default wait 180 seconds, `--wait-secs` to change):
**0** the target's outcome says `sent`; **2** the target refused, or the outcome is another verdict, with its reason on stderr; **3** nothing has answered, so the request may still land (the
target down, the intake off, or a restart between accepting and the verdict: the outcome is held in memory). **On a runner `--wait` is refused up front** (exit 1, nothing recorded): the
runner-to-conductor direction with an answer coming back through the intake has not been measured, so the refusal stays until it has. `--force`, `--clear-first`, `--no-daemon` and
`--fyi` do not apply and are refused. Only lines carrying the **target's** origin answer for the request.

## What is measured, and what is not

- **Measured, on one machine** (`brainstem/tools/h1_remote_bench.sh`, a file relay standing in for the mirror): 20 of 20 byte-exact at the target, and each refusal above typing nothing. Run by the author on a development machine on 2026-11-30; not an independent run.
- **Measured over the real federation, on one machine with two loopback addresses** (`tools/h1_remote_real_check.py`: the real gbd mirror and runner tail, per-node credentials,
  `bearer=lan-http`, the README's pairing): 20 of 20 byte-exact from a conductor to a runner through the intake, end to end 4.7 s minimum, 9.5 s median, 15.8 s maximum; a sender not
  in `send-hosts` refused with the target's reason (exit 2); with the intake switched off the request never arrives (exit 3). **Whose run:** the author's, on one development machine, on
  2026-11-30 (N = 20 once, N = 3 several times, all passing); the brainstem gate runs N = 3 (3 of 3). The 20-run figures are one run, not a distribution across machines or load.
- **What the origin tests show** (`galaxy-brain/tests/test_remote_send_intake.py`): the conductor's mirror takes `origin` from the connection (the peer name it holds) and skips a body that
  carries its own; a line the conductor itself wrote, which has no `origin`, is stamped by the runner from the authenticated fetch with the conductor's name from its own `conductor.json`;
  a line **the conductor's bus already carries stamped is kept as it came**, not restamped, and the runner has no way to check that stamp beyond its shape. So the runner's trust is
  the conductor's bus. **Whether that is enough is the open security review's question**; this page does not claim it is.
- **Not measured:** two real machines over a LAN (a written plan exists, held until the security review clears and the operator decides); a runner to a conductor with an answer coming back; runner to runner through the conductor (the intake supports it; no run exists); Windows as the
  target (only the target-side logic is shared code); more than two machines.
- **A pre-stamped line is trusted as the conductor's bus carries it**: the runner trusts the conductor's `origin` stamp as it already trusts the conductor for job dispatch. The
  Conductor accepted that and it is logged for the security review.
- Any session on the sending machine can send; the allow file is per host, not per session.
