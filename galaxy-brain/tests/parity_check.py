"""Harness parity for Galaxy Brain — measured against the real CLIs, not inferred.

    python3 tests/parity_check.py

Both kinds, always — the grading rule compares them against each other, so there is nothing
to select. (An earlier draft of this docstring advertised a `--kind` flag it never
implemented. Removed rather than built: a per-kind run could not produce a parity verdict.)

NOT collected by `unittest discover` (the name does not start with `test`), because it needs
the agent CLIs installed and reports a measurement rather than a pass/fail the suite owns.

## What "parity" means HERE, which is not what it means for the TUI

`minds-eye/docs/PARITY.md` answers "can I hop into a Claude or Codex session via `fab` and have
the same functionality?" — probes typed at a live pane. Galaxy Brain has no pane. Its
interchangeability claim is about the FABRIC treating the two agent kinds equivalently:

  * the registry's three asserted facts about a kind (binary, invoke form, auth probe) are true
    of the REAL CLI, not just of a stub;
  * the kind's own health payload is accepted by the kind's own placement judge — the round
    trip, which is what a runner and a conductor actually do to each other;
  * the refusals are symmetric: an absent binary and unmeasured health are refused for either
    kind, naming the fix, and neither refusal quotes a credential.

## The grading rule, borrowed deliberately

A probe is a parity failure only when the two kinds DISAGREE. Adopted from minds-eye
CONTRACT §5.2 because the alternative produces false alarms: three of its first probes
"failed" and failed identically without the workspace, so nothing had been lost.

    PARITY      both kinds agree, and it worked
    SAME        both kinds agree, and it failed — the probe or the environment is at fault,
                not the harness support
    BROKEN      the kinds disagree: one can do it and the other cannot
    UNMEASURED  a precondition is missing (a CLI not installed), so no claim is made

**Nothing is inferred from the Claude column.** Where the two legitimately differ, that is
recorded as a measured difference rather than graded — see AUTH SOURCE below.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import galaxybrain                                                        # noqa: E402
from galaxybrain import agents, dispatch, ids, sessions                    # noqa: E402

KINDS = ("claude", "codex")
TIMEOUT_S = 3600

#: The only keys a probe payload may carry. A whitelist rather than a scan for token-shaped
#: strings, so this file never has to handle credential material to prove it is absent.
#: CONTRACT §0 rule 5: credentials travel by NAME only.
ALLOWED_AUTH_KEYS = {
    "present", "state", "source", "path", "expires_at", "refresh_expires_at", "subscription",
}
FORBIDDEN_SUBSTRINGS = ("token", "secret", "key", "password", "credential_value", "bearer")


class Probe(object):
    def __init__(self, name, note=""):
        self.name = name
        self.note = note
        self.results = {}

    def record(self, kind, ok, detail=""):
        self.results[kind] = (ok, detail)

    def verdict(self):
        """A parity claim needs BOTH kinds. One kind measured is UNMEASURED, never PARITY.

        FIXED 2026-08-28, found by running this harness on `host-d` — the first machine it
        has ever run on where a kind was missing. It printed, in the same report:

            Galaxy Brain - harness parity, measured claude=present, codex=ABSENT
            ...
            14 parity checks passed, 0 broken, 0 same-as-each-other, 0 unmeasured

        **Zero unmeasured, with codex absent.** Nine of those fourteen recorded a `claude` row
        and no `codex` row at all, and were graded `PARITY` — a parity verdict on a comparison
        that never happened.

        The old line was `if len(present) < len([k for k in KINDS if measurable.get(k)])`, and
        `measurable` is `{k: bool(shutil.which(k))}`. So the bar was lowered to whichever CLIs
        happened to be installed: with codex absent the expected count was 1, the actual count
        was 1, and a single-kind result graded `PARITY`. **`UNMEASURED` was structurally
        unreachable for a missing CLI — the exact case the module docstring says it exists
        for.** It could only fire on an internal harness error, where a probe failed to record
        a kind that *was* installed.

        The damage is that the counts do not discriminate. `docs/PARITY.md`'s darwin run reads
        *14 passed, 0 broken, 0 same, 0 unmeasured*; the host-d run with **no codex at all**
        printed a numerically identical line. A reader comparing the two would conclude Windows
        parity was proven. Nothing about codex was measured.

        Now the bar is `len(KINDS)`, which is what "parity" means. A kind that is not installed
        makes every probe touching it UNMEASURED, and the summary says so.
        """
        present = [k for k in KINDS if k in self.results]
        if len(present) < len(KINDS):
            return "UNMEASURED"
        oks = set(self.results[k][0] for k in present)
        if len(oks) > 1:
            return "BROKEN"
        return "PARITY" if oks == {True} else "SAME"


def flags_of(argv):
    return [a for a in argv if a.startswith("--")]


def help_text(binary, sub=None):
    """Return `(text, why_not)` for `<binary> [sub] --help`. Never raises.

    TWO FIXES, 2026-08-28, both found by the first run on Windows with codex installed.

    **1. Resolve the binary through `shutil.which` first.** `subprocess.run(["codex", ...])`
    on Windows goes to `CreateProcess`, which appends `.exe` and does **not** resolve a `.cmd`
    shim. npm installs `codex` as `codex.cmd`, so the call raised `FileNotFoundError` on a
    machine where `codex exec --help` works perfectly from a shell. `claude` was unaffected
    only because of how it happens to be installed there — so the harness was measuring
    installation method, not parity.

    **2. Distinguish "could not run it" from "it lacks the flags".** This used to swallow the
    exception and `return ""`, and the caller then reported every flag as `MISSING`. That is a
    failure to measure, reported as a finding — the same false-signal family as the grading bug
    fixed in `73b4cdf`, and worse in one way: it manufactured a `BROKEN` rather than a
    `PARITY`. The host-d run said

        codex False checked codex exec: MISSING --skip-git-repo-check,
                    --dangerously-bypass-approvals-and-sandbox

    while both flags were present in that exact CLI, on that exact box, at that exact version.
    A reader would have filed a fabric asymmetry that did not exist.

    The caller now records UNMEASURABLE detail rather than a flag list when `why_not` is set.
    """
    resolved = shutil.which(binary) or binary
    argv = [resolved] + ([sub] if sub else []) + ["--help"]
    if os.name == "nt" and os.path.splitext(resolved)[1].lower() in (".cmd", ".bat"):
        # CreateProcess cannot execute command scripts directly.  Give cmd.exe one
        # complete, correctly quoted command line, matching the native runner path.
        argv = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c",
                subprocess.list2cmdline(argv)]
    try:
        out = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return "", "%s: %s: %s" % (resolved, type(exc).__name__, exc)
    text = out.stdout.decode("utf-8", "replace")
    if not text.strip():
        return "", "%s exited %s with no output" % (resolved, out.returncode)
    return text, ""


def run():
    tmp = tempfile.mkdtemp(prefix="gb-parity-")
    saved = galaxybrain.redirect_state(tmp)
    try:
        return _run(tmp)
    finally:
        galaxybrain.restore_env(saved)
        shutil.rmtree(tmp, True)


def _run(tmp):
    measurable = dict((k, bool(shutil.which(k))) for k in KINDS)
    probes = []

    def probe(name, note=""):
        p = Probe(name, note)
        probes.append(p)
        return p

    # --- 1. the registry's own claims --------------------------------------
    p_reg = probe("kind is registered", "agents.get() returns it and kinds() lists it")
    p_bin = probe("binary resolves on PATH", "AgentKind.present() against the real resolver")
    p_flags = probe("recorded invoke flags exist in the real CLI",
                    "every --flag in invoke() appears in that CLI's own --help")
    p_probe = probe("probe() answers without raising")
    p_keys = probe("probe payload carries no credential value",
                   "whitelist of documented keys; CONTRACT §0 rule 5")

    # --- 2. the round trip a runner and conductor perform on each other ----
    p_trip = probe("probe() output is approved by its OWN judge",
                   "the measurement a runner publishes must be judgeable by the conductor")

    # --- 3. symmetric refusals ---------------------------------------------
    p_absent = probe("an absent binary is refused, naming the fix")
    p_unmeasured = probe("unmeasured health is refused, never approved", "CONTRACT §16.14")
    p_noleak = probe("no refusal quotes a credential value")

    for kind in KINDS:
        if not measurable[kind]:
            continue
        k = agents.get(kind)
        p_reg.record(kind, k is not None and kind in agents.kinds())
        if k is None:
            continue

        p_bin.record(kind, bool(k.present()), k.binary)

        argv = k.invoke("PROMPT")
        sub = argv[1] if len(argv) > 1 and not argv[1].startswith("-") else None
        text, why_not = help_text(k.binary, sub)
        wanted = flags_of(argv)
        label = "%s%s" % (k.binary, " " + sub if sub else "")
        if why_not:
            # Could not read the help at all. Say that, rather than listing every flag as
            # MISSING — the CLI was never asked, so nothing about its flags was measured.
            p_flags.record(kind, False, "COULD NOT READ %s --help (%s)" % (label, why_not))
        else:
            absent_flags = [f for f in wanted if f not in text]
            p_flags.record(kind, not absent_flags,
                           "checked %s: %s" % (label,
                                               ", ".join(wanted) if not absent_flags
                                               else "MISSING " + ", ".join(absent_flags)))

        try:
            payload = k.probe()
            raised = None
        except Exception as exc:                                          # noqa: BLE001
            payload, raised = None, "%s: %s" % (type(exc).__name__, exc)
        p_probe.record(kind, raised is None, raised or "ok")

        if payload is not None:
            auth = payload.get("auth") or {}
            stray = sorted(set(auth) - ALLOWED_AUTH_KEYS)
            tainted = [key for key in auth
                       if any(bad in key.lower() for bad in FORBIDDEN_SUBSTRINGS)]
            p_keys.record(kind, not stray and not tainted,
                          "source=%s state=%s%s" % (auth.get("source", "?"),
                                                    auth.get("state", "?"),
                                                    "" if not stray
                                                    else " STRAY KEYS %s" % stray))
            ok, reason = agents.judge(kind, {"agents": {kind: payload}}, TIMEOUT_S)
            p_trip.record(kind, ok, reason[:110])
        else:
            p_keys.record(kind, False, "no payload")
            p_trip.record(kind, False, "no payload")

        gone = {"present": False, "auth": {"state": "absent"}}
        ok, reason = agents.judge(kind, {"agents": {kind: gone}}, TIMEOUT_S)
        p_absent.record(kind, (not ok) and ("not present" in reason or "not logged in" in reason),
                        reason[:90])

        ok_none, reason_none = agents.judge(kind, None, TIMEOUT_S)
        ok_empty, _ = agents.judge(kind, {}, TIMEOUT_S)
        p_unmeasured.record(kind, (not ok_none) and (not ok_empty), reason_none[:90])

        canary = "PARITY-CANARY-NOT-A-REAL-TOKEN"
        leaked = False
        for auth in ({"state": "absent", "token": canary},
                     {"state": "present", "access_token": canary},
                     {"state": "unverifiable", "secret": canary}):
            _o, r = agents.judge(kind, {"agents": {kind: {"present": True, "auth": auth}}},
                                 TIMEOUT_S)
            leaked = leaked or (canary in r)
        p_noleak.record(kind, not leaked)

    # --- 4. the harness field, merged 2026-08-25 ---------------------------
    p_spec = probe("a session spec naming this harness validates on BOTH sides",
                   "conductor dispatch.session_spec_problems + runner sessions._spec_problems")
    for kind in KINDS:
        spec = {"kind": "pinned", "command": ["sh", "-c", "true"], "cwd": tmp,
                "labels": {}, "needs": [], "harness": kind}
        conductor = dispatch.session_spec_problems(spec)
        runner = sessions._spec_problems(spec) if hasattr(sessions, "_spec_problems") else []
        p_spec.record(kind, not conductor and not runner,
                      "conductor=%s runner=%s" % (conductor or "ok", runner or "ok"))

    # --- 5. the no-flag-day property, which is not per-kind -----------------
    pre_field = {"kind": "pinned", "command": ["sh", "-c", "true"], "cwd": tmp,
                 "labels": {}, "needs": []}
    unspecified = dispatch.SessionRequest(name="p", kind="pinned",
                                          command=["sh", "-c", "true"], cwd=tmp,
                                          labels={}, needs=[]).spec_dict()
    explicit = dispatch.SessionRequest(name="p", kind="pinned",
                                       command=["sh", "-c", "true"], cwd=tmp,
                                       labels={}, needs=[], harness="claude").spec_dict()
    codexed = dispatch.SessionRequest(name="p", kind="pinned",
                                      command=["sh", "-c", "true"], cwd=tmp,
                                      labels={}, needs=[], harness="codex").spec_dict()
    standalone = [
        ("an unspecified spec hashes as it did before the field existed",
         ids.spec_sha256(unspecified) == ids.spec_sha256(pre_field)),
        ("an explicit claude spec hashes identically too (one default, not two)",
         ids.spec_sha256(explicit) == ids.spec_sha256(pre_field)),
        ("only a codex spec grows the sixth key",
         "harness" in codexed and "harness" not in unspecified),
        ("an unknown harness is refused, not coerced",
         bool(dispatch.session_spec_problems(dict(pre_field, harness="grok")))),
    ]

    return probes, standalone, measurable


def main():
    probes, standalone, measurable = run()

    print("Galaxy Brain - harness parity, measured %s" % ", ".join(
        "%s=%s" % (k, "present" if v else "ABSENT") for k, v in sorted(measurable.items())))
    print()

    counts = {"PARITY": 0, "SAME": 0, "BROKEN": 0, "UNMEASURED": 0}
    for p in probes:
        v = p.verdict()
        counts[v] += 1
        print("%-11s %s" % (v, p.name))
        for kind in KINDS:
            if kind in p.results:
                ok, detail = p.results[kind]
                print("              %-7s %-5s %s" % (kind, ok, detail))
    print()
    for name, ok in standalone:
        counts["PARITY" if ok else "BROKEN"] += 1
        print("%-11s %s" % ("PARITY" if ok else "BROKEN", name))

    print()
    print("%d parity checks passed, %d broken, %d same-as-each-other, %d unmeasured"
          % (counts["PARITY"], counts["BROKEN"], counts["SAME"], counts["UNMEASURED"]))
    print()
    print("MEASURED DIFFERENCE, not graded: the two kinds report auth from different sources "
          "by design -\nclaude via the macOS Keychain (state `unverifiable`: presence is "
          "provable without reading the\nsecret, expiry is not, CONTRACT section 16.13) and codex via "
          "`~/.codex/auth.json` (state `present`).\nEach kind's judge accepts its OWN "
          "vocabulary; neither accepts the other's, deliberately.")
    return 1 if counts["BROKEN"] else 0


if __name__ == "__main__":
    sys.exit(main())
