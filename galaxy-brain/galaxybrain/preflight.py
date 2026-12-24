"""`gb preflight` — the check that makes the install honest (CONTRACT §13).

The operator's requirement 3 was "something I can install on all the targets easily", and honest
includes **refusing rather than half-working**. So the install script's last act is to run
this, and this is also the answer to "what is the only missing piece for the first proof":
it *names* the missing pieces instead of a human guessing at them.

SETTLED 2026-08-17 (CONTRACT §16.1, "LAN-primary"): the fabric's network IS the trusted LAN.
There is no `tailscale` check and no SSH carrier — peers reach each other directly over the
LAN, each `fabricd` binding a LAN address it declared in `trusted-networks`. `check_transport`
reports which CIDRs are declared (a LAN peer) or loopback-only (a NOTE, not a FAIL: a
single-machine fabric and local jobs need no declared network). Roaming access is the operator's own
WireGuard into the LAN — their infra, which the fabric neither installs nor probes.

THE FORMAT IS THE POINT. One line per check, pass or fail, and **a failure names the human
action**. A bare "FAIL" teaches nobody; the action ends the question. Every line is written
as if it lands in a log that the operator greps in six months, because it will.

NOTHING HERE PRINTS A SECRET, AND THE STRUCTURE ENFORCES THAT RATHER THAN THE AUTHOR'S CARE:

* the token check and the `runner.env` check use `os.stat` and **never open the file**, so no
  credential value enters this process at all — nothing that is not read cannot be leaked,
  and `creds.py` refuses even to report a key *count* for the same reason;
* agent auth goes through `creds.agent_auth_expiry`, which returns timestamps and a state —
  never a token, not truncated, not hashed, not a length;
* the conductor-record check is the **one** check that reads a file holding a secret, because
  the record's *shape* is what is being checked and a shape cannot be stat'ed. It reads it
  through `transport.conductor_summary`, which reduces the token to a boolean inside its own
  frame: the value never reaches a variable here, a `Check`, or a rendered line. That claim is
  not a comment — `tests/test_preflight.py` plants a sentinel token in `conductor.json` and
  sweeps every line and the whole JSON result for it;
* nothing runs `claude`, `git` or a probe and captures its output, because captured output is
  where an environment variable ends up. The one subprocess in the agent-auth path is the
  Keychain **presence** probe in `creds`, run without `-w` with its output sent to /dev/null.

NOTHING HERE MUTATES STATE. Preflight is a diagnosis, so it does not create the token, the
`runners` file or the peer identity even though it knows how — an install step that happens
inside a check makes the second run of the check pass for the wrong reason. It names the
command instead (`gb identity`, `gb admit`), which is also how C-6 stays the operator's own
act rather than a side effect of a diagnostic.

WHAT A FAILURE HERE IS NOT. Loopback-only transport is a **NOTE**, not a crash and not a FAIL:
loopback bind is always available, and a machine with no declared `trusted-networks` is a
single-machine or local-job fabric, not a broken one — the honest line is "transport:
loopback-only". `tmux` absent is not a failure at all — it is the Windows/jobs-only shape (D-20, OQ9), labelled as such, because
implying parity where there is none is the dishonesty this file exists to prevent.
"""
from __future__ import annotations

import json
import ipaddress
import os
import re
import shutil
import stat
import subprocess
import sys
import time

from . import bus
from . import creds
from . import labels as labels_mod
from . import state_home
from . import transport
from . import sessions as sessions_mod

#: The 3.8 floor. the oldest runner measured runs 3.8.10 (measured); the fabric is written to that target and
#: `tests/test_py38_compat.py` is the guard. A machine below it cannot run the package at all.
MIN_PYTHON = (3, 8)
WINDOWS_FIREWALL_NAME = "Galaxy Brain native stack (LAN)"
WINDOWS_FABRIC_PORTS = {"7431", "8787"}

#: The horizon the agent-auth check judges against: auth that will not survive an hour cannot
#: run a job worth dispatching. A real placement uses the job's own `timeout_s`
#: (`dispatch.place`); preflight has no job, so it asks the smallest question that still
#: catches a verifiably expired record. (CORRECTED 2026-08-17: the refresh-token timestamp was real, but the conclusion that host-a could not run `claude` was wrong — it was working, with an emptied credentials record. See PROPOSALS §2.1.)
DEFAULT_JOB_HORIZON_S = 3600

#: Where `claude` lives when it is not on a daemon's PATH. Measured on host-a:
#: `~/.local/bin/claude` (2.1.220). A login shell finds it; a launchd/systemd unit may not,
#: which is exactly the difference this list exists to make visible.
CLAUDE_CANDIDATES = ("~/.local/bin/claude", "/usr/local/bin/claude",
                     "/opt/homebrew/bin/claude", "/usr/bin/claude")

PASS = "pass"
FAIL = "fail"
NOTE = "note"


class Check(object):
    """One preflight finding: a name, a verdict, what was seen, and what to do about it.

    Structured rather than printed directly so the same result can serve `gb preflight`,
    `gb preflight --json`, the installer's summary, and the MCP `fabric_preflight` read
    tool (CONTRACT §12) without three renderings drifting apart.

    `status` is `pass`, `fail`, or `note`. `note` exists for the honest third case — `tmux`
    absent means "jobs only", which is a shape, not a fault — and it deliberately does not
    make the overall result fail, because a check that cries wolf about a supported
    configuration is a check people learn to ignore.
    """

    def __init__(self, name, status, detail, action=""):
        self.name = name
        self.status = status if status in (PASS, FAIL, NOTE) else FAIL
        self.detail = _one_line(detail)
        self.action = _one_line(action)

    @property
    def ok(self):
        """True for anything that is not a failure — a `note` is not a problem."""
        return self.status != FAIL

    def line(self):
        """The one rendered line. A failure carries its action on the same line.

        Same-line on purpose: these get grepped and pasted, and an action on a second line
        is an action that gets separated from its finding.
        """
        head = "%-4s %-16s %s" % (self.status.upper(), self.name, self.detail)
        if self.status == FAIL and self.action:
            return "%s -> %s" % (head, self.action)
        if self.status == NOTE and self.action:
            return "%s (%s)" % (head, self.action)
        return head

    def to_dict(self):
        return {"name": self.name, "status": self.status, "ok": self.ok,
                "detail": self.detail, "action": self.action}


def _one_line(text):
    """Collapse to a single line. Every rendered line is one grep hit, by construction."""
    value = text if isinstance(text, str) else str(text)
    return " ".join(value.replace("\r", " ").replace("\n", " ").split())


def _which(name):
    """`shutil.which`, but never raising. A missing PATH must not end a diagnosis."""
    try:
        return shutil.which(name) or ""
    except (OSError, TypeError):
        return ""


def _mode_of(path):
    """`(exists, octal_mode)` for a path, without opening it.

    Never opens, on purpose: the two files this is used for are the bearer token and
    `runner.env`, and a diagnostic that reads a credential file is one edit away from a
    diagnostic that prints one.
    """
    try:
        st = os.stat(path)
    except OSError:
        return False, 0
    return True, stat.S_IMODE(st.st_mode)


# ----- the checks -----------------------------------------------------------
#
# Each is a zero-argument function returning one Check, so `run()` can call them in a list
# and a crash in one cannot hide the other ten (see `run`).


def check_python():
    """python >= 3.8 — the floor the whole package is written to."""
    v = sys.version_info
    found = "%d.%d.%d at %s" % (v[0], v[1], v[2], sys.executable)
    if (v[0], v[1]) >= MIN_PYTHON:
        return Check("python", PASS, "%s (>= %d.%d)" % (found, MIN_PYTHON[0], MIN_PYTHON[1]))
    return Check("python", FAIL, found,
                 "install python %d.%d or newer and re-run the installer with it "
                 "(Galaxy Brain is stdlib-only, so there is no pip step)"
                 % MIN_PYTHON)


def check_git():
    """`git` present — every job runs in a worktree (D-14), so this is not optional."""
    path = _which("git")
    if path:
        return Check("git", PASS, path)
    return Check("git", FAIL, "not on PATH",
                 "install git (apt-get install git / xcode-select --install): every job "
                 "runs in a git worktree, so a machine without git can run nothing")


def check_transport():
    """The LAN-primary transport state (CONTRACT §16.1, SETTLED 2026-08-17).

    SETTLED 2026-08-17: the fabric's network IS the trusted LAN. There is no SSH carrier and no
    tailnet — peers reach each other **directly** over the LAN, every `fabricd` binding a LAN
    address it has declared in `trusted-networks`. So this check reports which CIDRs the
    operator has declared:

      * declared CIDRs → this machine can be a LAN peer; the line names them.
      * none → loopback-only, which is not broken: a single-machine fabric and every local job
        run with no declared network. It is a NOTE, never a FAIL — a machine that needs no peer
        must not fail for lacking one, and roaming access is the operator's own WireGuard into the LAN
        (their infra, not the fabric's; §16.1), which this check deliberately does not probe.
    """
    try:
        nets = transport.read_trusted_networks()
    except Exception:                                            # noqa: BLE001
        nets = []
    if nets:
        listed = ", ".join(str(n) for n in nets)
        return Check("transport", PASS, "LAN peer: trusted-networks declares %s" % listed,
                     "peers reach each other directly over the LAN, gated by the shared bearer "
                     "token. Reaching it from outside the LAN is your own VPN (WireGuard, for "
                     "example), which Galaxy Brain neither installs nor needs")
    return Check("transport", NOTE, "loopback-only (no trusted-networks declared)",
                 "not a failure: one machine running local jobs needs no declared network. "
                 "To let other machines on your LAN reach this one, add the LAN's CIDR "
                 "(for example 192.0.2.0/24) to the trusted-networks file in the state "
                 "directory; see docs/INSTALL.md")


def check_bind():
    """The resolved default bind address must pass `transport.is_allowed_bind` (CONTRACT §5.1, §13).

    RE-RULED 2026-08-17 (CONTRACT §16.1): loopback bind is always available under the SSH
    carrier, so `resolve_bind()` returns `127.0.0.1` and this is a PASS on every machine —
    `bind` is no longer the blocker it was when it required a tailnet address. `BindRefused`
    can still arise (a malformed `trusted-networks` file is skipped, so the only realistic
    path is a transport bug); it is reported as the boundary doing its job.
    """
    try:
        addr = transport.resolve_bind()
    except transport.BindRefused as exc:
        return Check("bind", FAIL, _first_sentence(exc),
                     "choose a loopback address, or add a CIDR to the trusted-networks file; "
                     "no flag overrides this boundary")
    if transport.is_allowed_bind(addr):
        return Check("bind", PASS, "%s (loopback default; a LAN peer binds its declared "
                     "trusted-networks address)" % addr)
    # Unreachable by construction — resolve_bind returns loopback or raises. Kept because
    # "the guard and the resolver disagree" is worth a loud line.
    return Check("bind", FAIL, "resolve_bind returned %s, which is_allowed_bind rejects" % addr,
                 "this is a bug in transport.py, not a configuration problem: report it")


def _windows_firewall_rule(runner=None):
    """Return metadata for the stack-owned Windows firewall rule, or `{}`.

    This reads firewall policy only. The PowerShell process receives no fabric secret and
    emits only rule metadata. An absent rule and a failed query look the same to the check.
    """
    script = (
        "$ErrorActionPreference='Stop'; "
        "$r=Get-NetFirewallRule -DisplayName '%s' -ErrorAction SilentlyContinue | "
        "Where-Object {$_.Enabled -eq 'True' -and $_.Action -eq 'Allow'} | "
        "Select-Object -First 1; if(-not $r){exit 3}; "
        "$p=$r|Get-NetFirewallPortFilter; $a=$r|Get-NetFirewallAddressFilter; "
        "$x=$r|Get-NetFirewallApplicationFilter; "
        "[pscustomobject]@{ports=@($p.LocalPort);remote=@($a.RemoteAddress);"
        "program=[string]$x.Program;protocol=[string]$p.Protocol}|ConvertTo-Json -Compress"
        % WINDOWS_FIREWALL_NAME.replace("'", "''"))
    run = runner or subprocess.run
    try:
        completed = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
        if completed.returncode != 0:
            return {}
        raw = completed.stdout.decode("utf-8", "replace") \
            if isinstance(completed.stdout, bytes) else str(completed.stdout)
        value = json.loads(raw.strip())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return {}


def _as_networks(values):
    """{ip_network} for every value that names one, in either form a firewall rule or
    trusted-networks may use: `192.168.0.0/16` or Windows' normalised `192.168.0.0/255.255.0.0`
    (a bare address is its /32 or /128). Keywords (`Any`, `LocalSubnet`) and ranges (`a-b`) name
    no single network and are left out; they never count as a match."""
    out = set()
    for v in values:
        try:
            out.add(ipaddress.ip_network(str(v).strip(), strict=False))
        except ValueError:
            continue
    return out


def _trusted_loopback_only():
    """True when `trusted-networks` admits nothing beyond loopback, so gbd cannot listen off it.

    The record of the stack's `-Bind` as this process can read it: the Windows supervisor holds
    the file to 127.0.0.1/32 on a loopback bind and adds the LAN's CIDR on `-Bind lan`. No file
    is loopback-only too (`transport.is_allowed_bind`). A file that cannot be read is not.
    """
    try:
        with open(transport.trusted_networks_path(), "rb"):
            pass
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        return all(net.is_loopback for net in transport.read_trusted_networks())
    except ValueError:                  # not UTF-8
        return False


def check_windows_firewall(platform_name=None, inspector=None):
    """The native stack's inbound rule is narrower than `Any`; only a LAN bind needs one."""
    runtime = os.name if platform_name is None else str(platform_name)
    if runtime != "nt":
        return Check("firewall", NOTE, "not applicable: this runner is not Windows")
    rule = (inspector or _windows_firewall_rule)()
    remedy = "run install/install-windows-stack.ps1 -Bind lan -Elevated from an elevated PowerShell"
    if not rule:
        if _trusted_loopback_only():
            return Check("firewall", NOTE,
                         "not needed: the stack listens on loopback only; "
                         "install-windows-stack.ps1 -Bind lan -Elevated adds it")
        return Check("firewall", FAIL, "%r is absent or unreadable" % WINDOWS_FIREWALL_NAME,
                     remedy)
    ports = {str(p) for p in (rule.get("ports") or [])}
    remotes = {str(a) for a in (rule.get("remote") or [])}
    protocol = str(rule.get("protocol") or "").upper()
    program = os.path.normcase(os.path.abspath(str(rule.get("program") or "")))
    expected_program = os.path.normcase(os.path.abspath(sys.executable))
    problems = []
    if protocol not in ("TCP", "6"):
        problems.append("protocol is %s, not TCP" % (protocol or "absent"))
    if not WINDOWS_FABRIC_PORTS.issubset(ports):
        problems.append("ports are %s, need 7431 and 8787" % (",".join(sorted(ports)) or "absent"))
    declared = {str(n) for n in transport.read_trusted_networks()}
    # Compared as NETWORKS, not text (Windows tier 0, row 5): Windows stores a rule's 192.168.0.0/16
    # as 192.168.0.0/255.255.0.0, and comparing strings called a correct rule a FAIL that re-running
    # the installer could never fix.
    if not remotes or "Any" in remotes or not (_as_networks(declared) & _as_networks(remotes)):
        problems.append("remote scope %s does not match trusted-networks %s"
                        % (",".join(sorted(remotes)) or "absent",
                           ",".join(sorted(declared)) or "absent"))
    if program != expected_program:
        problems.append("program is %s, expected %s" % (rule.get("program") or "absent",
                                                         sys.executable))
    if problems:
        return Check("firewall", FAIL, "; ".join(problems), remedy)
    return Check("firewall", PASS,
                 "TCP 7431,8787 from %s for %s" % (",".join(sorted(remotes)),
                                                    rule.get("program")))


def check_claude():
    """The agent binary. Presence only — this never executes it.

    Not executed because a preflight that starts an agent process at install time can block,
    and because captured output is where a credential ends up. Version and health are the
    runner's `/api/health` job (CONTRACT §10.1).
    """
    path = _which("claude")
    if not path:
        for candidate in CLAUDE_CANDIDATES:
            expanded = os.path.expanduser(candidate)
            if os.path.isfile(expanded) and os.access(expanded, os.X_OK):
                return Check("claude", FAIL,
                             "found at %s but NOT on this environment's PATH" % expanded,
                             "add %s to the PATH the daemon runs with (a launchd/systemd unit "
                             "does not inherit a login shell's PATH)"
                             % os.path.dirname(expanded))
    if path:
        return Check("claude", PASS, "%s (not executed here)" % path)
    return Check("claude", FAIL, "not on PATH and not in %s"
                 % ", ".join(CLAUDE_CANDIDATES),
                 "install the Claude CLI on this machine: a runner without it can run jobs "
                 "that need no agent and nothing else")


def check_agent_auth(horizon_s=DEFAULT_JOB_HORIZON_S, now=None):
    """Agent auth expiry — the highest-value line in this file (CONTRACT §6, §13, §16.13).

    Measured 2026-08-17: host-a's record carried a past refresh expiry (2026-08-09) and
    nothing in the plan knew. That is a job dying minutes in, at 3am, after a dispatch and a
    worktree were spent. Here it is one line naming the date and the fix.

    Timestamps and a state, via `creds.agent_auth_expiry`; the token is never read into this
    process, and on darwin it is not read at all — presence there is `security
    find-generic-password` without `-w`, exit status only. The verdict comes from
    `creds.auth_ok_from_health`, the one pure rule `dispatch` also uses, so preflight and
    placement cannot disagree: a preflight that passed where placement refuses would be worse
    than no preflight, and one that failed where placement permits is a line people learn to
    skip.

    Three verdicts map to the three states:

    * `unverifiable` → **NOTE**, naming the consequence. This is a logged-in Mac whose expiry is
      in the Keychain. FAIL would tell the operator to log in while they are logged in, which is how a
      check gets ignored; PASS would claim an expiry was checked when none was. The action
      states what actually happens — placement proceeds and records that it did not verify.
    * `absent` → FAIL with the login action, because that is a machine that can run no agent.
    * anything read → PASS or FAIL on the horizon, with the dates in the detail.
    """
    info = creds.agent_auth_expiry(now=now)
    path = info.get("path") or creds.agent_credentials_path()
    state = info.get("state") or creds.STATE_ABSENT
    ok, reason = creds.auth_ok_from_health(info, horizon_s, now=now)

    if state == creds.STATE_UNVERIFIABLE:
        return Check("agent-auth", NOTE,
                     "logged in via the macOS Keychain (%s), so %s does not exist and the "
                     "expiry cannot be read (state %s, source %s)"
                     % (creds.KEYCHAIN_SERVICE, path, state, info.get("source") or "?"),
                     "expiry unverifiable on darwin — reading it would need `security -w`, "
                     "i.e. the token in a process. Placement is PERMITTED with "
                     "this reason recorded (§16.13); it is the target's /api/health that "
                     "gives a remote runner a verified expiry")

    if state == creds.STATE_ABSENT:
        return Check("agent-auth", FAIL, "no credentials file at %s and no Keychain item (%s)"
                     % (path, creds.KEYCHAIN_SERVICE),
                     "run `claude` once on this machine to log in. Galaxy Brain never copies an "
                     "agent's login between machines")

    detail = "%s: refresh %s, access %s%s [%s]" % (
        path, _day(info.get("refresh_expires_at")), _day(info.get("expires_at")),
        (", %s" % info["subscription"]) if info.get("subscription") else "", state)
    if ok:
        return Check("agent-auth", PASS, "%s (%s)" % (detail, reason))
    return Check("agent-auth", FAIL, "%s — %s" % (detail, reason),
                 "run `claude` interactively on this machine to log in again; until then the "
                 "conductor does not place jobs on this machine")


def check_conductor():
    """`state_home()/conductor.json` — the record that tells a runner whose bus to pull (§16.22).

    CONTRACT §16.22 fixed the file and then said the honest thing: **nobody wrote it.** A runner
    with no conductor record serves health, serves its own bus, and runs nothing — while looking
    identical to a runner whose daemon is broken. This line is the difference.

    ABSENT IS A NOTE, NOT A FAILURE, and the reason is not politeness. The conductor's own
    machine has no conductor record — it does not pull itself — so failing on absence would put
    a permanent red line on the box the operator runs `gb preflight` on most, which is precisely
    how a check becomes noise. Present-but-wrong IS a failure: a record with a typo'd key or a
    0644 mode is a runner that will refuse or leak, and both have a one-command fix.

    The token's *value* never enters this function: `transport.conductor_summary` reduces it to
    `has_token` in its own frame (see the module docstring).
    """
    summary = transport.conductor_summary()
    path = summary["path"]
    if not summary["present"]:
        return Check("conductor", NOTE, "absent: %s" % path,
                     "correct on the conductor's own machine: it tails its OWN bus and runs "
                     "jobs assigned to itself (the conductor is also a runner), and mirrors "
                     "the other runners' buses. On a RUNNER this absence instead means it "
                     "tails no conductor and will run nothing: point it with "
                     "`gb conductor set --name <conductor> --host <lan-addr> "
                     "--fingerprint <conductor fp>`, then `gb peer-token create --for "
                     "<conductor>` (a per-machine credential, over the LAN)")
    if os.name == "nt" and not creds._windows_acl_private(path):
        return Check("conductor", FAIL,
                     "%s has a Windows ACL readable outside the current user, SYSTEM, "
                     "and Administrators (it holds the bearer token)" % path,
                     "restrict the NTFS ACL, or rewrite it with `gb conductor set ...`")
    if os.name != "nt" and summary["mode"] != "0600":
        return Check("conductor", FAIL, "%s has mode %s, must be 0600 (it holds the bearer "
                                        "token)" % (path, summary["mode"] or "unknown"),
                     "chmod 600 %s" % path)
    if summary["problems"]:
        return Check("conductor", FAIL, "%s is unusable: %s"
                     % (path, "; ".join(summary["problems"])),
                     "rewrite it with `gb conductor set ...`, which validates before it "
                     "writes — never hand-edit a record a daemon reads")
    where = summary["url"] or "%s:%d" % (summary["host"], summary["port"])
    fp = summary["fingerprint"] or ""
    has_cred = bool(fp) and bool(transport.read_peer_cred(fp))
    legacy = transport.legacy_enabled()
    detail = "%s -> %s at %s, per-node credential %s, record token %s, fingerprint %s" % (
        path, summary["name"] or "?", where,
        "present (value not read)" if has_cred else "ABSENT",
        "present (value not read)" if summary["has_token"] else "absent",
        fp or "not pinned")
    # MUST 4 on 6bf7118: a migrated runner passes on its peer-creds; a record token after the
    # switch-off is the shared token by another name and FAILs; nothing advises re-adding it.
    if summary["has_token"] and not legacy:
        return Check("conductor", FAIL, detail,
                     "the legacy switch is off but the record still carries a token: run "
                     "`gb peer-token legacy off` again, which strips it, and never re-add one")
    if has_cred:
        return Check("conductor", PASS, detail)
    if summary["has_token"]:
        return Check("conductor", PASS, detail + " (legacy migration: shared token, until "
                     "`gb peer-token create --for %s`)" % (summary["name"] or "<conductor>"))
    return Check("conductor", FAIL, detail,
                 "%s: create this runner's credential with `gb peer-token create --for %s` "
                 "and have the conductor `gb peer-token accept` its hash; without one this "
                 "runner's fetches are refused (a loopback peer confers no identity either)"
                 % ("pin the conductor's fingerprint first (`gb conductor set --fingerprint "
                    "...`), then" if not fp else "no credential", summary["name"] or
                    "<conductor>"))


def check_conductor_pin():
    """Whose signature this machine's runner obeys (the security review's C4). FAIL when nobody's.

    A runner runs a job, a session request or a cancel only when the conductor whose fingerprint it pinned signed it
    (`remotesig.verify_exec`). A `conductor.json` without a `fingerprint` therefore runs NOTHING, every line refused as
    `no-pinned-conductor`, while the daemon looks healthy and idle. `check_conductor` passes such a record on the legacy
    shared token, so this line is separate, named for a fleet-wide grep (`gb preflight | grep conductor-pin`), and FAILs.
    On the conductor itself (no record) the pin is its own identity's fingerprint, read from `peer/fingerprint` without
    creating anything. Nothing here reads a secret: the record goes through `transport.conductor_summary`.
    """
    summary = transport.conductor_summary()
    if summary["present"]:
        fp = summary["fingerprint"].strip()
        if fp:
            return Check("conductor-pin", PASS, "runs only lines signed by the conductor %s (%s)"
                         % (fp, summary["name"] or "?"))
        return Check("conductor-pin", FAIL,
                     "%s pins no conductor fingerprint: this runner refuses every job, session and cancel "
                     "(no-pinned-conductor) while looking idle" % summary["path"],
                     "run `gb conductor set --fingerprint <the conductor's fingerprint>` (the conductor's own "
                     "`gb identity` prints it), then restart gbd")
    path = transport.fingerprint_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            own = f.read().strip()
    except (OSError, UnicodeDecodeError):
        own = ""
    if own:
        return Check("conductor-pin", PASS, "no conductor.json: this is the conductor, and it runs only lines signed "
                                            "by its own identity %s" % own)
    # A NOTE, not a FAIL: a machine with no identity is a fresh install, and the `token` line already fails on it with
    # the same fix; a second red line for one missing step is how an installer's summary reads as broken.
    return Check("conductor-pin", NOTE, "no conductor.json and no identity fingerprint at %s: as the conductor this "
                                        "machine obeys nothing and runs no job" % path,
                 "run `gb identity` on this machine; on a RUNNER, point it at the conductor with `gb conductor set "
                 "... --fingerprint <the conductor's fingerprint>`")


def _one_machine():
    """True when no LAN is declared: loopback only, so there is no other machine to admit or
    list. The README's one-machine quickstart must not fail on peers it does not have."""
    try:
        return not transport.read_trusted_networks()
    except Exception:                                            # noqa: BLE001
        return False        # unknown: an error must not hide the peer checks


def check_admitted_peers():
    """`admitted-peers` readable — the file the operator curates, and C-6's whole surface.

    Missing is a failure rather than a note: a machine that has admitted nobody can fetch
    nothing and be fetched by nobody, which is a real "not installed yet" state with a real
    action. Only a count is reported; the file's contents are the operator's notes and the point of
    a preflight is not to reprint their files.
    """
    path = transport.admitted_path()
    exists, _mode = _mode_of(path)
    if not exists and _one_machine():
        return Check("admitted-peers", NOTE, "none yet: %s (loopback-only, no other machine)" % path,
                     "not a failure on one machine. When you add a second one, run "
                     "`gb admit <fingerprint> <name>` after checking its announce bundle yourself")
    if not exists:
        return Check("admitted-peers", FAIL, "missing: %s" % path,
                     "admit each machine this one should trust: `gb admit <fingerprint> <name>`, "
                     "after checking that machine's announce bundle yourself. Admission is "
                     "always a person's decision, never automatic")
    try:
        peers = transport.read_admitted(path)
    except Exception as exc:                             # noqa: BLE001 - see run()
        return Check("admitted-peers", FAIL, "unreadable: %s (%r)" % (path, exc),
                     "fix the file's permissions or ownership so this user can read it")
    if not peers:
        return Check("admitted-peers", FAIL, "%s has no admitted peers" % path,
                     "run `gb admit <fingerprint> <name>` once for each machine this one should trust")
    return Check("admitted-peers", PASS, "%s: %d admitted" % (path, len(peers)))


def check_inventory():
    """`runners` readable — the authoritative inventory (D-20).

    Names are reported because they are the fleet, they are already on the bus in every job
    event, and "which machines does this conductor believe in" is precisely the question a
    human runs preflight to answer.
    """
    path = labels_mod.inventory_path()
    exists, _mode = _mode_of(path)
    if not exists and _one_machine():
        return Check("runners", NOTE, "none yet: %s (loopback-only, one machine)" % path,
                     "not a failure on one machine. When you add a second one, create it with "
                     "one `<fingerprint> <name> <k=v,k=v>` line per verified machine")
    if not exists:
        return Check("runners", FAIL, "missing: %s" % path,
                     "create it with one line per machine you have verified: "
                     "`<fingerprint> <name> <k=v,k=v>` (for example `SHA256:... laptop os=linux`). "
                     "It is the authority on which machines exist; a machine's own report "
                     "never overrides it")
    try:
        inventory = labels_mod.read_inventory(path)
    except Exception as exc:                             # noqa: BLE001 - see run()
        return Check("runners", FAIL, "unreadable: %s (%r)" % (path, exc),
                     "fix the file's permissions or ownership so this user can read it")
    if not inventory:
        return Check("runners", FAIL, "%s has no usable lines" % path,
                     "add one `<fingerprint> <name> <k=v,k=v>` line per machine; a line with "
                     "fewer than two fields is skipped, so a fingerprint alone reads as empty")
    names = sorted(str((inventory[fp] or {}).get("name") or "?") for fp in inventory)
    return Check("runners", PASS, "%s: %d machine(s) — %s"
                 % (path, len(inventory), ", ".join(names)))


def check_token():
    """The bearer token exists at exactly 0600. Never read, never printed.

    Mode is checked with `os.stat` and the file is never opened, so this check cannot leak
    the thing it is checking. Exactly 0600, not "no wider than": one expected value is what a
    human can verify by eye, and the fabric writes it itself (`transport.ensure_token`).
    """
    path = transport.token_path()
    exists, mode = _mode_of(path)
    if not exists and not transport.legacy_enabled() and transport.read_peer_tokens()[0]:
        # The end state of the per-node migration (auto-join R1): the shared token deleted,
        # the legacy switch off, and per-node credentials in `peer-tokens`.
        return Check("token", PASS, "no shared token, as intended: per-node credentials in %s"
                     % transport.peer_tokens_path())
    if not exists:
        return Check("token", FAIL, "missing: %s" % path,
                     "run `gb identity` on this machine to create it (32 random bytes, "
                     "0600); every authenticated route needs it, and a machine with no token "
                     "refuses everyone")
    if os.name == "nt" and not creds._windows_acl_private(path):
        return Check("token", FAIL,
                     "%s has a Windows ACL readable outside the current user, SYSTEM, "
                     "and Administrators" % path,
                     "run `gb identity` to replace it with a private token")
    if os.name != "nt" and mode != 0o600:
        return Check("token", FAIL, "%s has mode %04o, must be 0600" % (path, mode),
                     "chmod 600 %s" % path)
    detail = ("%s present, protected by the Windows profile ACL (value not read)" % path
              if os.name == "nt" else
              "%s present, mode 0600 (value not read)" % path)
    state, marker = transport.legacy_marker_state()
    if state == "corrupt":
        # Ruling (c) on ba77fd1: a marker that cannot be read is said, never a silent PASS.
        return Check("token", NOTE, detail + "; legacy marker %s is CORRUPT"
                     % transport.legacy_init_path(),
                     "the next `gb` or gbd start rewrites it when this is an un-migrated node; "
                     "otherwise check it, since it decides whether legacy was ever switched")
    deadline = transport.legacy_sunset_deadline()
    if deadline:
        # F6 on 4e97f82: the upgrade switched legacy on by itself, so the 14-day step-4 clock
        # is shown wherever an operator looks, and a missed deadline is a failure. Shown
        # with the switch OFF too (ruling (c)), so a switch-on that failed stays visible.
        day = time.strftime("%Y-%m-%d", time.localtime(deadline))
        detail += "; legacy %s (upgrade), sunset deadline %s" % (
            "ON" if transport.legacy_enabled() else "OFF", day)
        if marker.get("future"):
            detail += " (marker time was in the future; clamped to now)"
    if transport.legacy_switch_interrupted():
        # N3 on d70d797: the upgrade claimed its marker and never created the switch, so this
        # node refuses the shared token. The next `gb` or gbd start resumes it; say so.
        return Check("token", NOTE, detail + "; legacy switch-on INTERRUPTED after the upgrade "
                     "(marker written, switch absent): this node refuses the shared token",
                     "run any `gb` command or restart gbd to resume it, or "
                     "`gb peer-token legacy on`")
    if deadline and marker.get("future"):
        return Check("token", NOTE, detail, "check this machine's clock")
    if deadline and transport.legacy_enabled() and time.time() > deadline:
        return Check("token", FAIL, detail,
                     "the migration's 14-day deadline has passed: finish per-node "
                     "credentials and `gb peer-token legacy off`, or revoke and rejoin the "
                     "machines still on the shared token")
    return Check("token", PASS, detail)


def check_runner_env():
    """`runner.env` mode, if it exists at all. Absent is normal, not a fault.

    Beyond CONTRACT §13's list and included anyway, because it is the one remaining file
    whose mode decides whether a token is exposed on a publicly-addressable host running
    unrelated media workloads (PROPOSALS §0, §2.3). `creds.read_runner_env` refuses to read
    it at the wrong mode; a runner discovering that at job time is a `job-refused` the operator has
    to interpret, while discovering it here is a `chmod`.

    Checked with `os.stat` — this deliberately does not call `read_runner_env`, because that
    would load every value in the file into this process for no benefit whatsoever.
    """
    path = creds.runner_env_path()
    exists, mode = _mode_of(path)
    if not exists:
        return Check("runner.env", NOTE, "absent: %s" % path,
                     "normal until a job needs a third-party token; create it 0600 when a job "
                     "needs a "
                     "`needs:` name")
    if os.name != "nt" and mode != creds.REQUIRED_MODE:
        return Check("runner.env", FAIL, "%s has mode %04o, must be 0600" % (path, mode),
                     "chmod 600 %s — until then every `needs:` refuses, by design" % path)
    if os.name == "nt":
        if not creds._windows_acl_private(path):
            return Check("runner.env", FAIL,
                         "%s has a Windows ACL readable outside the current user, "
                         "SYSTEM, and Administrators" % path,
                         "restrict the NTFS ACL before placing a job with `needs:`")
        return Check("runner.env", PASS,
                     "%s present, protected by its Windows ACL (contents not read)" % path)
    return Check("runner.env", PASS, "%s present, mode 0600 (contents not read)" % path)


def check_tmux():
    """Report the platform's interactive session substrate. Never a failure.

    Windows uses psmux; Unix uses tmux. A runner with no tmux-compatible backend is a supported
    jobs-only shape, so it is labelled rather than failed. Implying sessions where there is
    no substrate is the specific dishonesty CONTRACT §13 asks the installer to avoid.
    """
    path = sessions_mod.tmux_path() or _which("tmux")
    if path:
        name = "psmux" if os.name == "nt" else "tmux"
        return Check(name, PASS, "%s — attachable sessions available" % path)
    return Check("tmux", NOTE, "not on PATH — jobs-only shape, no gb sessions",
                 "supported, not a failure: this machine runs jobs only; install tmux if this "
                 "machine should host attachable sessions")


def check_bus_capacity():
    """The bus's size against the published capacity policy (`bus.capacity_status`).

    WHY THIS IS A CHECK AND NOT A GRAPH. The bus is append-only and rotation is forbidden by
    design, so it grows forever and nothing in this repo will ever shrink it. A growth number
    with no threshold is an observation; a threshold with no action is a worry. This reports a
    status and names the procedure, which is the only shape that helps at 3am.

    A hard-line bus is a **FAIL**, and that is a deliberate reading of what FAIL means here: it
    does not mean "the daemon will not start" — it will — it means a human has to do something
    that no machine in this project is allowed to do for them. Everything else preflight FAILs
    on is the same shape (admit a peer, write an inventory, create a token).
    """
    status, message = bus.capacity_status()
    if status == bus.CAPACITY_HARD:
        return Check("bus-capacity", FAIL, message,
                     "seal and archive the bus (docs/TASKS.md). Nothing rotates it for you, "
                     "and no threshold here stops the daemon — this is a standing human act, "
                     "like admitting a peer")
    if status == bus.CAPACITY_WARN:
        return Check("bus-capacity", NOTE, message,
                     "not a failure yet: plan the sealed archive before the hard line rather "
                     "than during an incident")
    return Check("bus-capacity", PASS, message)


#: A second bus written within this many seconds is still GROWING: two writers disagree now.
BUS_SPLIT_FRESH_S = 24 * 3600


def check_bus_split(now=None, home=None, bus_file=None):
    """ONE BUS PER MACHINE: a second events.jsonl beside this machine's bus is a split.

    The case (Windows rows 10 and 15, katra task 2026-10-04, a Windows runner): `bus.bus_path()` picks
    `~/.cockpit/events.jsonl` whenever that directory exists, and `~/.fabric/events.jsonl`
    otherwise. It decides on every call. A gbd started before anything made ~/.cockpit wrote
    one file, and from the moment ~/.cockpit appeared, the same gbd wrote the other. On fabric
    ~/.cockpit is a link to ~/.fabric, which is one bus by resolved path and not a split.

    METADATA ONLY: paths, sizes and modification times. The other bus is never opened (it
    holds the same kind of content as the real one). A split is a NOTE, not a FAIL: the daemon
    runs, but a human has to pick the one bus and archive the other. `now`, `home` and
    `bus_file` are test seams."""
    now = time.time() if now is None else now
    home = home or os.path.expanduser("~")
    bus_file = bus_file or bus.bus_path()
    cands = [os.path.join(home, ".cockpit", "events.jsonl"),
             os.path.join(home, ".fabric", "events.jsonl")]
    mine = os.path.realpath(bus_file)
    seen, others = {mine}, []
    for c in cands:
        try:
            st = os.stat(c)
        except OSError:
            continue
        real = os.path.realpath(c)
        if real in seen:
            continue
        seen.add(real)
        others.append((c, st.st_size, st.st_mtime))
    if not others:
        return Check("bus-split", PASS, "one bus: %s" % bus_file)
    parts, growing = [], False
    for path, size, mtime in others:
        fresh = now - mtime < BUS_SPLIT_FRESH_S
        growing = growing or fresh
        # int(): _day() takes whole seconds, and st_mtime is a float, so every date printed "none"
        # (the real Windows run: "574 bytes, last written none")
        parts.append("%s (%d bytes, last written %s, %s)"
                     % (path, size, _day(int(mtime)), "GROWING" if fresh else "stale"))
    detail = "a second bus beside this machine's (%s): %s" % (bus_file, "; ".join(parts))
    if growing:
        return Check("bus-split", NOTE, detail,
                     "two writers disagree on the state home right now: give every daemon one "
                     "CC_COCKPIT_STATE / GB_STATE (or make ~/.cockpit a link to ~/.fabric), "
                     "then archive the other file")
    return Check("bus-split", NOTE, detail,
                 "history from before the bus moved: nothing writes it now; archive it when "
                 "convenient (peers mirror the bus named first)")


#: Where each platform's service manager reads its unit from, and the filename it expects.
#: Only these two are inspected: a unit anywhere else is not a unit the loader will read, and
#: claiming to have checked one would be the same false green this check exists to catch.
SERVICE_UNITS = {
    "darwin": ("~/Library/LaunchAgents", "org.galaxybrain.fabricd.plist"),
    "linux": ("~/.config/systemd/user", "fabricd.service"),
}


#: Unit filenames an earlier release installed in the same directory. install.sh retires
#: them on upgrade (unload, then remove); one still present means two daemons for the same
#: port, or an upgrade that did not run.
LEGACY_SERVICE_UNITS = {
    "darwin": ("com.midwinter.fabricd.plist",),
    "linux": (),
}


def _legacy_unit_paths(plat):
    directory = os.path.expanduser(SERVICE_UNITS[plat][0])
    return [p for p in (os.path.join(directory, n) for n in LEGACY_SERVICE_UNITS.get(plat, ()))
            if os.path.exists(p)]


def _plist_program_and_env(text):
    """Pull (argv, WorkingDirectory, GB_STATE) out of a launchd plist, by structure.

    No plistlib: the shipped template is a commented XML file and `plistlib` is happy to
    parse it, but the failure mode being guarded against is a unit whose VALUES are wrong,
    not one that fails to parse. Reading the two keys directly keeps this readable next to
    the systemd branch, which has no parser at all.
    """
    argv = []
    array = re.search(r"<key>ProgramArguments</key>\s*<array>(.*?)</array>", text, re.S)
    if array:
        argv = re.findall(r"<string>(.*?)</string>", array.group(1), re.S)
    def _string_after(key):
        m = re.search(r"<key>%s</key>\s*<string>(.*?)</string>" % re.escape(key), text, re.S)
        return m.group(1).strip() if m else ""
    return argv, _string_after("WorkingDirectory"), _string_after("GB_STATE")


def _unit_program_and_env(text):
    """Pull (argv, WorkingDirectory, GB_STATE) out of a systemd unit."""
    argv, workdir, state = [], "", ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("ExecStart="):
            argv = line[len("ExecStart="):].split()
        elif line.startswith("WorkingDirectory="):
            workdir = line[len("WorkingDirectory="):].strip()
        elif line.startswith("Environment=") and "GB_STATE=" in line:
            for tok in line[len("Environment="):].split():
                if tok.startswith("GB_STATE="):
                    state = tok[len("GB_STATE="):].strip('"')
    return argv, workdir, state


def check_service_unit(platform_name=None):
    """The INSTALLED unit must name paths that still exist, and a bind this machine has.

    WHY THIS EXISTS, and it is the only check here that looks at a file no Galaxy Brain code
    reads. Every other check asks whether the daemon can work *now*. This one asks whether
    it will come back *after a reboot*, which is a different question with the same answer
    right up until the moment it is not.

    Found 2026-08-27 on this laptop, by reading the plist while answering an unrelated
    question. `org.galaxybrain.fabricd` was loaded, healthy, three days of uptime, `/api/health`
    answering. The plist on disk pointed `ProgramArguments[0]`, `WorkingDirectory`, `GB_STATE`,
    `PATH` and both log paths at
    `/var/folders/.../T/gb-inst-ic_ndb5r/...` -- a macOS temp directory reaped long ago.

    The daemon survived because **launchd holds the loaded job in memory**, independent of the
    file. `launchctl print` showed the good definition (`~/.local/bin/gbd`, `~/.fabric`) while
    the file beside it was wrong. Nothing was broken, nothing was reported, and the next
    reboot -- which re-reads the file -- would have produced "the fabric just stopped working"
    with no obvious cause. That is the worst shape a fault can have.

    The cause was gap 5b: before `2ecee19`, `--prefix`/`--state` did not sandbox the service
    write, so a trial install into a temp prefix overwrote the real unit. **That is fixed at
    the source and cannot recur.** This check exists because fixing the installer does nothing
    for a machine already damaged, and there were no eyes on the installed file at all --
    `gb preflight` had thirteen checks and not one of them opened it.

    GB_STATE is checked as carefully as the binary, and is the more dangerous of the two: a
    unit whose program path is right but whose state directory is gone starts a daemon with
    no token, no `admitted-peers` and no `runner-name`. It comes up as a stranger and refuses
    the fleet it belongs to, which reads as a permissions problem rather than a wrong path.

    The bind is a NOTE, never a FAIL. The unit freezes the address given at install time
    (`--bind`, CONTRACT 16.1 and the katra decision on defaulting to loopback), so a DHCP
    lease change silently invalidates it. This machine has already moved once. But an
    operator may legitimately be mid-move, on a different network, or running loopback on
    purpose, and a FAIL there would cry wolf about a supported configuration -- which is
    exactly what `NOTE` is for in this module.
    """
    runtime = sys.platform if platform_name is None else str(platform_name)
    plat = "darwin" if runtime == "darwin" else ("linux" if runtime.startswith("linux") else "")
    if not plat:
        task = subprocess.run(
            ["schtasks.exe", "/Query", "/TN", "Galaxy Brain Native Stack"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if task.returncode == 0:
            return Check("service-unit", PASS,
                         "Windows Scheduled Task 'Galaxy Brain Native Stack' is registered")
        return Check("service-unit", NOTE, "native stack task is not registered",
                    "install/install-windows-stack.ps1 registers the psmux, gbd, "
                    "and stemd supervisor")

    directory, filename = SERVICE_UNITS[plat]
    path = os.path.join(os.path.expanduser(directory), filename)
    legacy = _legacy_unit_paths(plat)
    if legacy:
        return Check("service-unit", NOTE,
                     "a legacy unit from an earlier release is still installed: %s"
                     % ", ".join(legacy),
                     "it is a second daemon definition for this machine. Re-run install.sh "
                     "as a default install, which unloads and removes it, or remove it by "
                     "hand after unloading it with the service manager")
    if not os.path.exists(path):
        return Check("service-unit", NOTE, "no unit installed at %s" % path,
                     "nothing supervises the daemon; you start gbd by hand and it does not "
                     "survive a reboot. install.sh writes one")

    try:
        with open(path) as fh:
            text = fh.read()
    except (IOError, OSError) as exc:
        return Check("service-unit", FAIL, "cannot read %s: %s" % (path, _first_sentence(exc)),
                     "fix the permissions on the unit file, or reinstall")

    read = _plist_program_and_env if plat == "darwin" else _unit_program_and_env
    argv, workdir, state = read(text)

    if not argv:
        return Check("service-unit", FAIL, "%s names no program" % path,
                     "reinstall with install.sh; do not hand-edit the unit")

    # Ordered worst-first. The program path is checked before the state directory because a
    # missing binary cannot start at all, while a missing state directory starts a stranger.
    for label, target, why in (
            ("program", argv[0], "the daemon cannot start at all"),
            ("GB_STATE", state, "the daemon starts with no token, no admitted-peers and no "
                                "runner-name -- it comes up as a stranger to its own fleet"),
            ("WorkingDirectory", workdir, "the service manager refuses to launch it")):
        if target and not os.path.exists(target):
            return Check(
                "service-unit", FAIL,
                "%s names a %s that does not exist: %s" % (filename, label, target),
                "the unit is loaded from this FILE on the next reboot, so %s. Re-run "
                "install.sh as a default install (no --prefix/--state) with the --bind you "
                "want; do not hand-edit, or the next install reproduces it" % why)

    # Everything on disk resolves. The remaining question is whether the frozen address is
    # still one this machine has.
    bind = ""
    for i, tok in enumerate(argv):
        if tok == "--bind" and i + 1 < len(argv):
            bind = argv[i + 1]
    detail = "%s -> %s" % (filename, argv[0])
    if not bind:
        return Check("service-unit", PASS, "%s (no explicit bind; loopback)" % detail)
    if bind.strip().lower() == "lan":
        return Check("service-unit", PASS,
                     "%s, bind lan (every trusted LAN address, followed as it changes)" % detail)
    if bind.startswith("127.") or bind == "::1":
        return Check("service-unit", PASS, "%s, bind %s (loopback)" % (detail, bind))

    try:
        mine = set(transport.local_addresses() or ())
    except Exception:
        mine = set()
    if mine and bind not in mine:
        return Check("service-unit", NOTE,
                     "%s, bind %s -- not an address this machine currently has (%s)"
                     % (detail, bind, ", ".join(sorted(mine)) or "none found"),
                     "the address was frozen into the unit at install time, so a DHCP change "
                     "invalidates it silently on the next restart. Re-run install.sh with the "
                     "current --bind, or keep a static lease")
    return Check("service-unit", PASS, "%s, bind %s" % (detail, bind))


def installed_bind(platform_name=None):
    """The `--bind` the installed service unit passes gbd: "" for none (loopback), None when
    there is no readable unit on this platform. Reads the same file `check_service_unit` does."""
    runtime = sys.platform if platform_name is None else str(platform_name)
    plat = "darwin" if runtime == "darwin" else ("linux" if runtime.startswith("linux") else "")
    if not plat:
        return None
    directory, filename = SERVICE_UNITS[plat]
    try:
        with open(os.path.join(os.path.expanduser(directory), filename)) as fh:
            text = fh.read()
    except (IOError, OSError):
        return None
    argv = (_plist_program_and_env if plat == "darwin" else _unit_program_and_env)(text)[0]
    for i, tok in enumerate(argv or ()):
        if tok == "--bind" and i + 1 < len(argv):
            return argv[i + 1]
    return ""


def _bind_is_loopback(bind):
    value = (bind or "").strip().lower()
    return value in ("", "localhost", "::1") or value.startswith("127.")


def check_loopback_trust(bind=False):
    """The `loopback-trusted` opt-in (security review R3 on c1763b5).

    Absent is the default and a PASS. Present but refused (a symlink, another owner, group or
    world writable) is a NOTE: the daemon ignores it, but someone made it. Honoured is a NOTE
    on a loopback-bound node, and a FAIL when the installed unit binds a LAN address (`--bind
    lan` or a LAN IP): loopback trust on a node other machines can reach is the tunnel case,
    where remote traffic arrives as 127.0.0.1 and would be the conductor with no credential.
    `bind` is for tests; by default it is read from the installed unit (`installed_bind`).
    """
    path = transport.loopback_trust_path()
    trusted, reason = transport.loopback_trust_status()
    if reason == "absent":
        return Check("loopback-trust", PASS, "off (no %s): loopback confers no identity" % path)
    if not trusted:
        return Check("loopback-trust", NOTE, "%s is present but IGNORED: %s" % (path, reason),
                     "the daemon refuses it (it must be a regular file you own, mode 0600 or "
                     "0644); delete it unless you meant to opt in")
    if bind is False:
        bind = installed_bind()
    if bind is not None and not _bind_is_loopback(bind):
        return Check("loopback-trust", FAIL,
                     "%s is ON and the installed unit binds %s" % (path, bind),
                     "delete %s: on a node other machines can reach, a forwarded or tunnelled "
                     "caller arrives as loopback and would be the conductor with no "
                     "credential. Give each local caller a per-node credential instead "
                     "(docs/MIGRATION-loopback-identity.md)" % path)
    return Check("loopback-trust", NOTE,
                 "%s is ON: every loopback caller is the conductor on every route" % path,
                 "a WARNING, not a failure on a loopback-only node. Never set it on a node "
                 "that is forwarded, proxied or tunnelled; see "
                 "docs/MIGRATION-loopback-identity.md")


#: Order matters: it is reading order for a human. Environment first (can this machine run
#: the code at all), then the network boundary, then the agent, then the fabric's own files.
def check_remote_send():
    """Remote send (`stem-send --host`) on this machine: on or off, and why (the default-on ruling of 2026-12-08, section 6).
    Off is a note, never a failure: off is a legitimate choice. The same reading brainstem's `stem-status --remote-send` gives.
    ON IS A PASS ONLY OVER A TUNNEL: a runner that would take requests in over a link to a non-loopback conductor address
    (plain LAN HTTP) FAILS, because remote send is supported only over an ssh tunnel until the responder is authenticated."""
    from . import federation, remotesig, state_home
    state = state_home()
    cc = remotesig.cockpit_state()
    if remotesig.off_here(state):                  # either state dir counts (finding F3 of the #2 review of 8f23ba31)
        return Check("remote-send", NOTE, "off: %s is there (this machine's opt-out%s)"
                     % (os.path.join(state if remotesig.off(state) else cc, remotesig.OFF_FILE),
                        "" if os.path.exists(transport.conductor_path()) else "; on the conductor it is the fleet kill switch"),
                     "remove that file to turn it back on")
    rec = transport.read_conductor()
    if not rec:
        return Check("remote-send", NOTE, "conductor: requests are signed with this machine's identity and sent to the "
                     "runners that pinned it; `remote-send-off` here stops them fleet-wide"
                     if federation.remote_send_on(state) else "off (the fleet kill switch)")
    fp = str(rec.get("fingerprint") or "").strip()
    if not fp:
        return Check("remote-send", NOTE, "takes nothing in: conductor.json pins no fingerprint",
                     "re-point this runner at its conductor with the conductor's fingerprint")
    if not transport.read_peer_cred(fp):
        return Check("remote-send", NOTE, "takes nothing in: the link to the conductor uses the legacy token",
                     "issue a per-node credential (`gb peer-token create` / `accept`)")
    if os.path.lexists(os.path.join(state, remotesig.FLEET_OFF_MARK)):
        return Check("remote-send", NOTE, "off: the conductor's kill switch is on as this runner last recorded it, or the "
                     "conductor's answer said on without its signed proof (an older conductor, or not the conductor)")
    if not remotesig.REMOTE_SEND_DEFAULT_ON:
        ip = os.path.join(state, remotesig.INTAKE_FILE)
        if not os.path.isfile(ip) or os.path.islink(ip):
            return Check("remote-send", NOTE, "off: remote send is opt-in on this build and %s is not there" % ip,
                         "create that file to take in requests from the pinned conductor")
    link, tunnelled = _remote_send_link(rec)
    if not tunnelled:
        return Check("remote-send", FAIL, "on over a link that is not tunnelled: this runner reaches its conductor at %s, not "
                     "at a loopback address. Remote send is supported only over a tunnel (an ssh -L forward to loopback) until "
                     "the responder at the conductor's address is authenticated: on plain LAN HTTP this runner's bearer and the "
                     "on-proof exchange cross the network to whoever answers there" % link,
                     "point conductor.json at the loopback end of an ssh tunnel to the conductor (`gb conductor set --host "
                     "127.0.0.1 --port <forwarded port> ...`), or turn remote send off here (create %s)"
                     % os.path.join(state, remotesig.OFF_FILE))
    return Check("remote-send", PASS, "on: takes in requests signed by its pinned conductor %s over a per-node link, tunnelled "
                 "to %s (brainstem's send-hosts %s)" % (rec.get("name") or fp, link,
                                                  "decides which sessions; with none, nothing is typed"
                                                  if not remotesig.REMOTE_SEND_DEFAULT_ON else
                                                  "when present, decides which sessions"))


def _remote_send_link(rec):
    """(where the runner reaches its conductor, tunnelled?) for the remote-send check. Tunnelled means a loopback address: the
    local end of an ssh forward. Anything else, a LAN address or a name, http or https (galaxy-brain pins no TLS certificate),
    is a link on which whoever answers at the conductor's address is not authenticated before the bearer is sent."""
    url = str(rec.get("url") or "").strip()
    if url:
        try:
            from urllib.parse import urlsplit
            host = urlsplit(url).hostname or ""
        except ValueError:
            host = ""
        shown = url
    else:
        host = str(rec.get("host") or "").strip()
        shown = "%s:%s" % (host, rec.get("port") or transport.DEFAULT_PORT)
    try:
        loop = ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        loop = host.lower() == "localhost"
    return shown or "(no address)", bool(loop)


CHECKS = (
    check_python,
    check_git,
    check_transport,
    check_bind,
    check_claude,
    check_agent_auth,
    check_admitted_peers,
    check_inventory,
    check_conductor,
    check_conductor_pin,
    check_token,
    check_runner_env,
    check_loopback_trust,
    check_tmux,
    *((check_windows_firewall,) if os.name == "nt" else ()),
    check_bus_capacity,
    check_bus_split,
    check_service_unit,
    check_remote_send,
)


def _day(ts):
    """UTC yyyy-mm-dd for a timestamp, or "none". `time.gmtime` — `zoneinfo` is 3.9+."""
    if not isinstance(ts, int) or isinstance(ts, bool) or ts <= 0:
        return "none"
    try:
        return time.strftime("%Y-%m-%d", time.gmtime(ts))
    except (ValueError, OSError, OverflowError):
        return "unknown-date"


def _first_sentence(exc):
    """The first sentence of an exception message — the refusals here are paragraphs.

    `transport`'s refusal messages explain the whole boundary, which is right for a raised
    exception and too long for a one-line report. The action field carries the fix, so the
    detail only has to say what was observed.
    """
    text = _one_line(exc)
    for sep in (". ", "; "):
        if sep in text:
            return text.split(sep, 1)[0]
    return text


# What a machine that has just been installed and not yet set up looks like. Only these three findings
# are "expected before setup"; anything else (a wrong mode, a claude found but off PATH, a failing bind)
# is a real fault and stays a FAIL even on a fresh install.
FRESH_NEXT = (
    ("token", "missing:", "gb identity",
     "creates this machine's keypair, fingerprint and bearer token (once per machine)"),
    ("claude", "not on PATH and not in", "install the Claude CLI and run `claude` once to log in",
     "a runner without it can run jobs that need no agent and nothing else"),
    ("agent-auth", "no credentials file", "run `claude` once to log in",
     "until then this machine can run no agent"),
)


def _fresh_note(check):
    """The NOTE a not-yet-set-up finding becomes in --fresh-install, or the check unchanged."""
    if check.status != FAIL:
        return check, None
    for name, prefix, step, why in FRESH_NEXT:
        if check.name == name and check.detail.startswith(prefix):
            return (Check(name, NOTE, check.detail, "not set up yet, expected right after install; next: %s" % step),
                    "%s: %s (%s)" % (name, step, why))
    return check, None


def run(checks=None, fresh=False):
    """Run every check and return the structured result. Never raises.

    `fresh=True` is the installer's own call: the three findings a machine has before its first
    setup (no token, no claude, no agent login) are reported as NOTE with the step that closes them,
    not as FAIL, because a newcomer reads a FAIL printed by the install as a failed install. A plain
    `gb preflight` afterwards is unchanged and strict.

    A check that raises is turned into a FAIL line naming the exception, because a preflight
    that dies on its third check has told a human less than one that reports ten findings and
    one crash — and the crash is itself a finding about this machine.

    The result is a plain dict of plain types so it can be JSON-dumped for `--json`, the MCP
    read tool, and the installer's summary without a serializer.
    """
    results = []
    for func in (checks if checks is not None else CHECKS):
        try:
            check = func()
        except Exception as exc:                         # noqa: BLE001 - see docstring
            check = Check(getattr(func, "__name__", "check").replace("check_", ""),
                          FAIL, "check raised %r" % (exc,),
                          "this is a bug in preflight, not necessarily a problem with the "
                          "machine: report it with this line")
        if not isinstance(check, Check):
            check = Check(getattr(func, "__name__", "check"), FAIL,
                          "check returned %s, not a Check" % type(check).__name__,
                          "report this: preflight's own contract was broken")
        results.append(check)
    nexts = []
    if fresh:
        converted = []
        for check in results:
            check, step = _fresh_note(check)
            converted.append(check)
            if step:
                nexts.append(step)
        results = converted
        order = [name for name, _p, _s, _w in FRESH_NEXT]
        nexts.sort(key=lambda line: order.index(line.split(":", 1)[0]))      # identity first, then the login
    failures = [c for c in results if c.status == FAIL]
    return {
        "next": nexts,
        "ok": not failures,
        "generated_at": int(time.time()),
        "state_home": state_home(),
        "checks": [c.to_dict() for c in results],
        "failures": [c.name for c in failures],
        "findings": [("%s: %s" % (c.name, c.action or c.detail)) for c in failures],
        "notes": [("%s: %s" % (c.name, c.detail)) for c in results if c.status == NOTE],
    }


def render(result):
    """The rendered report as a list of lines — one per check, then a verdict.

    A list rather than a string so a caller can prefix, indent, or log line by line, and so a
    test can sweep every line for a planted sentinel without splitting on newlines and hoping.
    """
    lines = ["gb preflight — %s (state %s)"
             % (time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(result.get("generated_at") or 0)),
                result.get("state_home") or "?")]
    for entry in result.get("checks") or []:
        lines.append(Check(entry.get("name") or "?", entry.get("status") or FAIL,
                           entry.get("detail") or "", entry.get("action") or "").line())
    failures = result.get("failures") or []
    if failures:
        lines.append("")
        lines.append("%d finding(s) to fix: %s" % (len(failures), ", ".join(failures)))
        for finding in result.get("findings") or []:
            lines.append("  - %s" % finding)
    else:
        lines.append("")
        lines.append("all required checks pass on this machine")
    if result.get("next"):
        lines.append("")
        lines.append("next, in this order (these are not failures; the install is complete):")
        for step in result["next"]:
            lines.append("  - %s" % step)
        lines.append("then run `gb preflight` again: it checks this machine strictly.")
    return lines


def render_text(result):
    """`render()` joined with newlines, for a CLI that just wants to print it."""
    return "\n".join(render(result))
