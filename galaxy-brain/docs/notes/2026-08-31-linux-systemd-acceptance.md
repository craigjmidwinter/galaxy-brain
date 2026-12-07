# Linux/systemd acceptance receipt — Leg A

**Tested SHA: `ec29f78f175563f84af423a4cc7d2cc0b78f8865`, working tree clean.**
Date: 2026-08-31. Reproduce with `sh tests/linux_systemd_check.sh`.

This document is a **verbatim transcript**, not a summary. It replaces an earlier version that
independent review correctly refused: that one recorded the systemd version and the test
outcomes in prose, and its harness tarred the live working tree minus `.git` and printed no
SHA, so the bytes it executed were bound to no commit and the result could not be re-derived.

## What changed so this can be graded without trusting me

| deficit raised | how it is closed |
|---|---|
| 1. stale carrier claims still committed | corrected and committed in `6889727` (see below) |
| 2. no bearer-token creation / refusal / success probe | harness step 3b, both directions, response bodies echoed |
| 3. exact systemd version not recorded | harness measures and prints it inside the container |
| 4. bytes not bound to a SHA; dirty tree allowed | `git archive $SHA` extracts the COMMIT; a dirty tree is REFUSED |
| 5. targeted regression: no command or result | harness step 7 prints the command and its raw tail |
| 6. full-suite result narrative-only | harness step 8 prints the command and its raw tail, plus a closing RECEIPT block |

**On deficit 4, the property that matters:** the harness now refuses to run against a dirty
checkout at all. It was proved by watching it refuse its own uncommitted edit —

```
REFUSING: the working tree is dirty, so a SHA on this receipt would be a half-truth.
     M tests/linux_systemd_check.sh
Commit first, or re-run with GB_ALLOW_DIRTY=1 and do not call the result a receipt.
```

`GB_ALLOW_DIRTY=1` exists for iteration and says in its own output that the result is not a
receipt.

## Deficit 1 — the two carrier claims, committed in `6889727`

* `install/fabricd.service` claimed the daemon resolves its bind from the **tailnet
  interface**, and that a refusal means *"no tailnet … `tailscale` is installed on NEITHER
  machine, so this is the DEFAULT state"*. Tailnet was superseded by LAN-primary on 2026-08-17
  (CONTRACT §16.1). Under LAN-primary `resolve_bind` returns loopback absent an explicit
  address, so refusal is **rare**, not the default. The `network-online` ordering survives
  unchanged; only its stated reason was stale.
* `install/install.sh`'s preflight footer named *"the SSH carrier config and a `claude` login
  on host-a"* as the fleet's outstanding items. Both superseded.

Both corrected with the old text **quoted, not deleted**, per this repo's rule against editing
a measured claim in place. Remaining `host-a` mentions are left alone: they are measured
facts about the 3.8 floor.

## The run — verbatim

```text
=== provenance ===
  source SHA        ec29f78f175563f84af423a4cc7d2cc0b78f8865
  working tree      clean
  bytes under test  git archive ec29f78f175563f84af423a4cc7d2cc0b78f8865  (the COMMIT, not the live tree)

=== 0. a Linux box that really runs systemd ===
  PASS  systemd is PID 1

=== environment, measured inside the container ===
  OS                Ubuntu 24.04.4 LTS
  systemd           systemd 255 (255.4-1ubuntu8.17)
  python            Python 3.12.3
  kernel/arch       Linux 6.10.14-linuxkit aarch64
  tmux              ABSENT
  PASS  the user systemd instance is up

=== 1-2. a DEFAULT install writes a loader unit carrying a NON-DEFAULT bind/port ===
  PASS  unit written to the systemd --user loader directory
  PASS  unit carries --bind 172.17.0.2 --port 9443
  PASS  ExecStart names a persistent installed path

=== 3. systemd ACTIVATES it and the daemon binds that exact address ===
  PASS  fabricd.service is active under systemd
  PASS  listening on 172.17.0.2:9443

=== 3b. the bearer boundary holds on that socket ===
  PASS  gb identity created a token (mode 600)
    unauthenticated -> {"error": "a bearer token is required from a non-loopback peer", "hint":
  PASS  unauthenticated non-loopback peer is REFUSED
    authenticated   -> {"ok": true, "runner": "3e67478a4b8e", "fingerprint": "SHA256:CmJ4ZODFAC
  PASS  authenticated peer is SERVED (ok: true)

=== 4. a restart keeps the bind ===
  PASS  restarted into a new process (282 -> 343)
  PASS  still listening on 172.17.0.2:9443 after restart

=== 5. a full reboot brings it back BY ITSELF (lingering) ===
  PASS  unit self-started after reboot (nobody ran start)
  PASS  bound to 172.17.0.2:9443 after reboot

=== 6. preflight agrees, against the running configuration ===
    PASS service-unit     fabricd.service -> /home/you/.local/bin/gbd, bind 172.17.0.2
  PASS  gb preflight reports PASS service-unit

=== 7. targeted regression, in THIS environment ===
    $ python3 -m unittest tests.test_sessions.SpecIsValidatedBeforeTmuxIsRequiredTest \
                           tests.test_sessions.CreateRefusesAnUnusableSpecTest
    Ran 7 tests in 0.001s

    OK
  PASS  targeted regression OK

=== 8. full suite, same PID-1 environment ===
    $ python3 -m unittest discover -s tests -q
    Ran 1759 tests in 51.899s

    OK (skipped=25)
  PASS  full suite OK in the PID-1 systemd environment
  PASS  canary: ~/.galaxy-brain was never created

================ RECEIPT ================
  source SHA   ec29f78f175563f84af423a4cc7d2cc0b78f8865 (clean)
  OS           Ubuntu 24.04.4 LTS
  systemd      systemd 255 (255.4-1ubuntu8.17)
  python       Python 3.12.3
  kernel       Linux 6.10.14-linuxkit aarch64
  bind         172.17.0.2:9443
  18 passed, 0 failed
container left running as 'gb-systemd-check'; remove with: docker rm -f gb-systemd-check
```

## Reading of the result

**18 passed, 0 failed** against a clean `ec29f78`. The claims that matter, and why each is
phrased narrowly:

* **Non-default in both axes.** The default is `127.0.0.1:8787`. A unit that silently reverted
  to loopback — the gap 5a failure — would show as a wrong socket rather than as a pass.
* **Activation, not rendering.** `systemd 255` as PID 1, a real `systemd --user` instance, the
  unit `enabled` and `active`, and the socket held by the daemon's own pid.
* **The reboot case is the one gap 5d's plist could never have demonstrated.** After a full
  re-init, nobody ran `start`; lingering brought it back on a fresh pid and the same socket.
* **Bearer boundary in both directions.** A check that only proved the refusal would pass
  against a daemon that refuses everyone.

## Limits of this receipt, stated rather than left to be discovered

* The host is Docker Desktop's LinuxKit VM on **aarch64**. Real systemd 255 and real
  activation, but this is **not** x86 and **not** bare metal.
* `systemd-logind` is started explicitly by the harness. The image trims most units, so without
  that the reboot step would measure the trimming rather than the unit. A green line whose
  cause cannot be named is not evidence.
* The 25 skips are the tmux-dependent set — the honest result for a jobs-only runner (OQ9), not
  a gap. On darwin (3.14, tmux present) the same tree is 1,759 OK, 1 skipped.
* `trusted-networks` is written by the harness **as the operator**. That is the act
  `install.sh` deliberately refuses (gap 5a). **Installer sandboxing was not weakened.**

## Boundaries held

Nothing on `host-e` was touched: no install, no credentials, no dialogs, no live Windows
state. The operator's live Mac service was re-checked after the run and is unchanged — `pid 9096`,
plist mtime `Aug 28 08:32`. **Nothing was pushed.**

Leg B remains blocked on the two human asks in the routed brief.
