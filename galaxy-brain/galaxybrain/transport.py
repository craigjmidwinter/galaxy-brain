"""Transport: the bind guard, peer identity, admission, and fetch-by-cursor.

D-19 says the transport is an *interface* — peer identity, announce, admit, publish
(local-append only), fetch-by-cursor — not a VPN pick. SETTLED 2026-08-17 (CONTRACT §16.1):
**LAN-primary, WireGuard for roaming (the operator's own infra).** Every machine sits on the LAN —
the desktop and the VM natively, the laptop through the operator's *existing* WireGuard client into
that LAN — so a runner reaches a conductor by dialing its LAN address directly. Both the
tailnet option (§16.1-OLD) and the SSH-reverse-tunnel carrier (§16.1-SSH) were considered the
same day and **superseded**: no Tailscale, no tunnel, no public rendezvous, and host-a is
deferred. A stationary runner binds its declared `trusted-networks` LAN address; loopback is
the single-machine default. The interface below is unchanged by that ruling; `resolve_bind()`
defaults to loopback and opens to a declared LAN address, never to anything public.

WHY THE BIND GUARD IS THE MOST IMPORTANT THING IN THIS FILE
-----------------------------------------------------------
README's security boundary is "members only, nothing public" (D-19). On this fleet that is
not a documentation claim, it is an arithmetic one: host-a's primary address is a
public IP, so a daemon that bound `0.0.0.0` there would publish a *job-execution surface* on
the open internet, guarded by one symmetric token over cleartext HTTP. So the boundary is
expressed here as code that refuses, not as a sentence in a README that a future flag can
quietly outvote:

  * `is_allowed_bind()` admits loopback and any CIDR the operator declares in the
    `trusted-networks` file. Nothing else. Loopback-only is the default and the v1 path.
  * `resolve_bind()` raises `BindRefused` for `0.0.0.0`, `::`, and every globally-routable
    address, and defaults to `127.0.0.1` when nothing is named. **There is deliberately no
    override — no flag, no environment variable, no "force" argument.** Changing the boundary
    means either editing this function in a commit somebody reviews, or an operator adding a
    CIDR to their own `trusted-networks` file — and even that file cannot admit `0.0.0.0`,
    `::`, or a public address, because those refusals are enforced on the address itself.
  * `fetch_since()` applies the same test to the *peer's* address before it sends the bearer
    token, because a token posted to a public host is a token given to the internet.

All range arithmetic is `ipaddress` from the stdlib. Hand-rolled CIDR math is how a /10
becomes a /8 at 3am.

WHAT THE PHASE-1 IDENTITY DOES AND DOES NOT PROVE
-------------------------------------------------
D-19 wants a per-machine keypair whose private half never leaves the machine, a fingerprint
the operator can read aloud, and admission by appending a line to a file. The stdlib has no
Ed25519, and CONTRACT §0 forbids `pip install cryptography`, so inventing crypto here would
be the worst available option. Instead `ensure_identity()` takes the simplest honest route:

  * If `ssh-keygen` exists (it does on both machines — host-a runs OpenSSH 8.2p1), we
    generate a real **Ed25519 keypair** with it. `peer/key` is 0600 and never read by
    anything in this package; `peer/pub` is the public line; the fingerprint is the standard
    ssh SHA256 fingerprint of the public blob, so `ssh-keygen -lf peer/pub` prints the same
    string this module stores. The operator can verify an announce bundle with a tool they already
    trusts, and the key is immediately usable the day we want a real challenge-response.
  * If `ssh-keygen` is missing, we fall back to a **random 32-byte machine secret** whose
    "public" half is `sha256(secret)` — a commitment, not a public key.

What this proves today: **continuity and naming.** The fingerprint is stable across calls,
unique per machine, derived from a secret that stays in a 0600 file, and it is the string
the operator admits. Two machines cannot collide on it, and a re-installed runner gets a new one,
which is visible.

What it does NOT prove today, stated plainly so no reader assumes otherwise: **nothing on
the wire verifies it.** Phase 1 authenticates with the bearer token (below); the fingerprint
is a *name in a file the operator curates*, not a challenge a peer answers. Nobody proves possession
of the private key over HTTP, there is no certificate, no mutual pinning on the socket, and
the fallback commitment scheme could not support one even in principle. The wire-level half
of D-19's mutual pinning is unbuilt; in the meantime the bind guard (loopback by default, a
declared `trusted-networks` LAN address at most — CONTRACT §16.1) plus the bearer token is
what keeps strangers off the socket — the daemon is only ever reachable from the LAN, and the
token gates who on it may call. (§16.1 also records what that does NOT give: end-to-end
confidentiality on the wire, which is what mTLS-later adds.)

WHAT THE TOKEN IS, AND WHAT IT IS NOT (PROPOSALS §3.1)
------------------------------------------------------
`state_home()/token`, 0600, 32 random bytes as hex, compared with `hmac.compare_digest`.
It is a **symmetric shared secret**: it authenticates the caller to the runner and
**nothing authenticates the runner to the caller**. Without TLS it is replayable by anyone
on the path. Under LAN-primary that path is the trusted LAN between two `fabricd` processes,
so this is defence in depth rather than the boundary itself — the boundary is
`is_allowed_bind`, which keeps the daemon on loopback or a declared LAN address and
refuses to speak to a routable peer at all. §16.1 records the one residual: traffic is
decrypted at the host-a rendezvous between the two forwards, which is what mTLS-later
closes.

`Unreachable` IS NEVER A JOB FAILURE
------------------------------------
The laptop sleeps and roams by design, and the first proof (PLAN T6.4) *requires* the lid
closed mid-run. A runner that cannot reach the conductor has learned nothing about its job:
it keeps working and queues results on its own bus until federation catches up (PROPOSALS
§1.1, "the failure mode that would make the proof lie"). `Unauthorized` is the opposite —
a decision by the far end that no amount of retrying will change, and one the operator must see.
They are separate exception types so a caller physically cannot conflate them with
`except TransportError`.
"""
from __future__ import annotations

import base64
import collections
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time

from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

from . import ensure_dir, ensure_peer_dir, peer_dir, state_home
from . import bus
from . import events
from . import proc
from . import winacl

# ----- the boundary ---------------------------------------------------------

# SETTLED 2026-08-17 (CONTRACT §16.1, "LAN-primary"): Tailscale and the SSH-tunnel carrier are
# both out of the stack (§16.1-OLD/§16.1-SSH, superseded), so the two hardcoded Tailscale CIDRs
# are GONE from this guard. Loopback is the single-machine default — the strongest bind default
# there is — and a stationary runner opens to its declared LAN address. The one way to widen it is
# the operator's own `trusted-networks` file (CONTRACT §16, option (a)/(c)): one CIDR per
# line, human-editable exactly like `admitted-peers`, DEFAULT loopback-only when it is
# absent (fail closed). The file is unused in v1 (every carrier endpoint is loopback) but is
# the sanctioned escape hatch for a stationary LAN peer. The absolute refusal below is
# enforced on the ADDRESS itself, so no line in that file can ever re-admit `0.0.0.0`, `::`,
# or a globally-routable address — a mistake in the operator's list cannot expose the daemon.
TRUSTED_NETWORKS_FILE = "trusted-networks"

# No convention for this exists anywhere in PLAN/PROPOSALS/CONTRACT; the runner daemon is
# wave 2. Named here so `fetch_since` can build a URL from an address alone, and flagged in
# the W1-D report as a number wave 2 must either adopt or correct in one place.
DEFAULT_PORT = 8787

BUS_ROUTE = "/api/bus"

# The offset the server actually served from, when it disagrees with what we asked for.
# `bus.read_from` resets to 0 when the cursor is past EOF, so a mirror that assumed its own
# `from=` was honoured would advance its cursor by the length of a *replay*. See fetch_since.
OFFSET_HEADER = "X-Fabric-Bus-Offset"

#: The origin's GENERATION for the bus file these bytes came from (CONTRACT §16.3). Unlike
#: OFFSET_HEADER this is **optional on the wire and fails OPEN**: an absent or empty value
#: means "this peer does not publish a generation", which is exactly what every peer running a
#: build older than this one does. Federation then falls back to the size comparison it has
#: always used, so a mixed fleet needs no flag day — the stronger check simply engages once
#: both ends have it. Making it a MUST like OFFSET_HEADER would have stopped every mirror in
#: the fleet the moment one side upgraded, which is a worse failure than the one it prevents.
GENERATION_HEADER = "X-Fabric-Bus-Generation"

#: Who answered. Sent by `/api/bus` and `/api/health` to an authorized caller, so a client that
#: knows which fingerprint it meant to reach can tell a machine that has since taken that
#: address (a shared dock's DHCP lease, 2026-10-07) from the one it wanted. Fails OPEN like
#: GENERATION_HEADER: a peer older than this header says nothing and is believed.
FINGERPRINT_HEADER = "X-Fabric-Fingerprint"

#: A runner's address report, riding its own authenticated pull of the conductor's bus
#: (`addresses.py`). Outbound from the runner, so it reaches the conductor even when the
#: conductor can no longer reach the runner — the whole point.
REPORT_HEADER = "X-Fabric-Runner-Report"

#: The conductor's one-line verdict on a report (`recorded`, `unchanged`, `ignored: why`).
REPORT_RESULT_HEADER = "X-Fabric-Report"
#: The conductor's remote-send state on every `/api/bus` answer: "on", or "off" while its kill file is there (the default-on
#: ruling of 2026-12-08). A runner records it, so its target refuses while the fleet is switched off.
REMOTE_SEND_HEADER = "X-GB-Remote-Send"
#: THE PROOF (finding F1 on 8f23ba31). REMOTE_SEND_HEADER is a claim anything at the conductor's address can make, so it can
#: only switch a runner OFF. To be switched on a runner sends a fresh nonce in REMOTE_SEND_NONCE_HEADER, and the conductor
#: answers in REMOTE_SEND_PROOF_HEADER with a statement signed by its identity over that nonce (`remotesig.sign_statement`).
REMOTE_SEND_NONCE_HEADER = "X-GB-Remote-Send-Nonce"
REMOTE_SEND_PROOF_HEADER = "X-GB-Remote-Send-Proof"
REMOTE_TEXT_ROUTE = "/api/remote-send-text/"


class TransportError(Exception):
    """Base for every transport failure, so callers can catch the family deliberately."""


class BindRefused(TransportError):
    """A requested bind (or peer) address would expose the daemon or leak the bearer token.

    Raised, never warned. There is no override and adding one is a reviewed change to
    `resolve_bind`, not a runtime decision. The boundary is loopback-only by default, widened
    only by the operator's `trusted-networks` file (CONTRACT §16.1, §16).
    """


class Unauthorized(TransportError):
    """The far end rejected our credentials. A decision, not a network condition."""


class Unreachable(TransportError):
    """We could not reach the far end. NEVER a job failure — see the module docstring."""


class WrongPeer(Unreachable):
    """Something answered at that address, but it stated a different fingerprint.

    An `Unreachable`, deliberately: the machine we wanted is not there, which is an absence, and
    every caller that already survives an absence survives this. It is a subclass so a caller
    walking candidate addresses can also drop the address from that peer's entry.
    """


def check_fingerprint(resp, peer, url):
    """Raise `WrongPeer` unless the response names exactly the peer's pinned fingerprint.

    FAILS CLOSED (FIX-SCOPE-gb-federation-auth item 4): a response that names no fingerprint is refused, not accepted (it
    used to pass, so anything answering at a peer's address was taken for it), and so is a peer record with no pinned
    fingerprint to compare against. The header is a claim, not a proof; the proof is the server check before any credential.
    """
    want = str((peer or {}).get("fingerprint") or "").strip()
    if not want:
        raise WrongPeer("%s: this machine pins no fingerprint for that peer, so nothing it answers is taken "
                        "(re-admit it with its fingerprint; not a job failure)" % url)
    try:
        got = resp.headers.get(FINGERPRINT_HEADER)
    except AttributeError:
        got = None
    got = str(got or "").strip()
    if got != want:
        raise WrongPeer("%s answered as %s, not %s: that address now belongs to another "
                        "machine, or it is not saying who it is (not a job failure)" % (url, got or "nothing", want))


def trusted_networks_path():
    """`state_home()/trusted-networks` — the operator's declared bind allowlist (CONTRACT §16)."""
    return os.path.join(state_home(), TRUSTED_NETWORKS_FILE)


def read_trusted_networks(path=None):
    """The CIDRs an operator has declared safe to bind, as `ip_network` objects. `[]` when absent.

    One CIDR per line, human-editable exactly like `admitted-peers`: blank lines, `#`
    comments and trailing inline comments are tolerated, and a malformed line is SKIPPED
    rather than fatal, because one typo must not un-declare the rest of the file. A missing
    file reads as `[]` — the default is loopback-only (fail closed), so widening the bind
    boundary is always an intentional act.

    Read on every `is_allowed_bind` call, deliberately, so declaring a network takes effect
    (and deleting the line bites) without restarting a daemon — the same live-file contract
    `admitted-peers` has. The result is only ever *additive* to loopback and is itself
    filtered by the absolute refusals in `is_allowed_bind`, so a mistake here cannot expose
    the daemon on `0.0.0.0`/`::`/a public address.
    """
    target = path or trusted_networks_path()
    nets = []
    try:
        with open(target, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return nets
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if " #" in line:
            line = line.split(" #", 1)[0].strip()
        if "\t#" in line:
            line = line.split("\t#", 1)[0].strip()
        if not line:
            continue
        first = line.split()[0]
        try:
            nets.append(ipaddress.ip_network(first, strict=False))
        except (ValueError, TypeError):
            continue        # a typo'd CIDR is skipped, not fatal — see the docstring
    return nets


def is_allowed_bind(addr):
    """True for loopback, or any address inside a CIDR the operator declared in `trusted-networks`.

    Everything else is False. Loopback is the single-machine default (CONTRACT §16.1,
    "LAN-primary"): a daemon never needs to bind anything wider unless an operator has
    explicitly opted a stationary LAN peer in by declaring its CIDR in `trusted-networks`.

    The absolute refusals are enforced HERE, on the address itself, before the operator's
    list is even consulted: the unspecified addresses (`0.0.0.0`, `::`) and anything globally
    routable are refused under every configuration. That is what makes the escape hatch safe
    — a `trusted-networks` file that mistakenly lists `0.0.0.0/0` or a public CIDR still
    cannot admit a public address, because `is_global`/`is_unspecified` are checked first.

    A malformed address is False rather than an exception: this is a guard, and a guard that
    raises where callers expect a bool gets wrapped in a bare `except` that swallows it.
    """
    ip = _parse_ip(addr)
    if ip is None:
        return False
    if ip.is_loopback:
        return True
    # The absolute boundary — never overridable by the operator's file (CONTRACT §16.1, §16).
    if ip.is_unspecified or ip.is_global:
        return False
    for net in read_trusted_networks():
        if ip.version == net.version and ip in net:
            return True
    return False


def resolve_bind(explicit=None):
    """The address a fabric daemon may listen on. Raises `BindRefused` for a refused explicit choice.

    With `explicit`: the caller's choice is checked against `is_allowed_bind` and returned in
    canonical form. `"localhost"` is accepted as loopback because that is what a human types
    for a single-machine test; every other name is refused rather than resolved, since
    resolving a name here is exactly how `0.0.0.0` sneaks back in wearing a hostname.

    Without `explicit`: **`127.0.0.1`**. Loopback is the single-machine default under
    LAN-primary (CONTRACT §16.1) — a daemon reaches its peers over the trusted LAN, so it never
    needs to bind wider than loopback unless it is a stationary peer other machines dial. This
    is the strongest bind default there is, so it is what a daemon gets when nothing is named. A stationary LAN peer
    opts out by naming its own address explicitly, which its operator must first permit by
    adding the CIDR to `trusted-networks`; there is no automatic discovery of a routable
    address, because a daemon that guessed one could bind a coffee-shop-wifi address that
    changes on the next join.

    The injectable `local_addresses` seam is kept for diagnostics and tests. `explicit` is the
    only parameter because CONTRACT §5.1 fixes this arity, and because a second "and here is
    where to look" argument is one step from a second "and here is what to allow" argument.
    """
    if explicit is not None:
        want = str(explicit).strip()
        if want.lower() in ("localhost", "localhost.",):
            return "127.0.0.1"
        ip = _parse_ip(want)
        if ip is None:
            raise BindRefused(
                "not an IP address: %r. Pass a literal loopback address (or one inside a CIDR "
                "declared in %s); hostnames are not resolved here on purpose (CONTRACT §5.1)."
                % (want, trusted_networks_path()))
        if not is_allowed_bind(want):
            raise BindRefused(_why_refused(ip))
        return str(ip)

    # No explicit choice: loopback, the v1 SSH-carrier default (CONTRACT §16.1).
    return "127.0.0.1"


def local_addresses():
    """This machine's addresses, best effort, stdlib and platform tools only.

    Kept as an injectable seam (tests replace it wholesale) and used for diagnostics; the
    default `resolve_bind()` no longer consults it, because loopback is the single-machine
    default under LAN-primary. Two sources, most authoritative first: the platform's interface lister,
    then `getaddrinfo` on the hostname as a last resort. Every source is optional and every
    failure is swallowed — a traceback out of address discovery would take a daemon down for a
    missing `ifconfig`.

    Tests replace this whole function (`transport.local_addresses = ...`) rather than passing
    a lookup in, which keeps `resolve_bind`'s contract arity exact and keeps this file free of
    a test-only parameter that production code could pass.
    """
    out = []
    for argv in _iface_commands():
        text = _run(argv)
        if text:
            out.extend(_parse_iface_addrs(text))
            break
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            out.append(info[4][0])
    except (socket.gaierror, OSError, UnicodeError):
        pass
    return _dedupe([a for a in out if a])


def _iface_commands():
    """Interface listers to try, guarded by platform. `ip` first on linux, `ifconfig` on mac."""
    cmds = []
    if sys.platform.startswith("linux"):
        ip_bin = shutil.which("ip")
        if ip_bin:
            cmds.append([ip_bin, "-o", "addr", "show"])
    # `ifconfig` covers darwin (this Mac as a runner later, D-20) and is the fallback on a
    # linux box whose PATH lacks iproute2. /sbin is checked by hand because a daemon's PATH
    # is not a login shell's.
    ifconfig = shutil.which("ifconfig")
    if not ifconfig and os.path.exists("/sbin/ifconfig"):
        ifconfig = "/sbin/ifconfig"
    if ifconfig:
        cmds.append([ifconfig, "-a"])
    return cmds


_INET_RE = re.compile(r"\binet6?\s+([0-9a-fA-F:.]+)")


def _parse_iface_addrs(text):
    """Addresses out of `ip -o addr` / `ifconfig` output.

    Both print `inet <addr>[/len]` and `inet6 <addr>[/len][%zone]`, which is the only part of
    either format this needs — deliberately not a parser for the rest of it.
    """
    found = []
    for match in _INET_RE.finditer(text):
        found.append(match.group(1))
    return found


def _run(argv, timeout_s=5):
    """A short, quiet subprocess. Returns stdout text, or "" for any failure at all."""
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except (OSError, ValueError):
        return ""
    try:
        out, _ = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.communicate(timeout=timeout_s)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return ""
    except OSError:
        return ""
    if not out:
        return ""
    return out.decode("utf-8", "replace")


def _parse_ip(addr):
    """An `ip_address` or None. Strips a `/len` suffix and a `%zone` scope id.

    `ifconfig` prints `fe80::1%en0` and `ip -o addr` prints `100.101.102.103/32`; both are
    the same address to this guard, and `ipaddress` rejects both spellings.
    """
    if isinstance(addr, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return addr
    if not isinstance(addr, str):
        return None
    text = addr.strip()
    if not text:
        return None
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    for sep in ("/", "%"):
        if sep in text:
            text = text.split(sep, 1)[0]
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def _why_refused(ip):
    """The refusal message. It names the reason, because "refused" alone teaches nobody."""
    if ip.is_unspecified:
        return ("refusing to bind %s: the unspecified address binds EVERY interface, "
                "including any public address this machine has. That would put a "
                "job-execution surface on the open internet. No flag overrides this "
                "(CONTRACT §5.1)." % (ip,))
    if ip.is_global:
        return ("refusing to bind %s: it is globally routable, and the fabric's boundary is "
                "members-only with nothing public (D-19). No flag overrides this "
                "(CONTRACT §5.1)." % (ip,))
    return ("refusing to bind %s: it is neither loopback nor inside a network declared in %s. "
            "Loopback is the single-machine default under LAN-primary (CONTRACT §16.1); a "
            "stationary LAN peer is enabled by adding its CIDR to that file (CONTRACT §16, "
            "option c) — never by a flag." % (ip, trusted_networks_path()))


def _dedupe(items):
    """Order-preserving dedupe. Interface listers repeat addresses across aliases."""
    seen, out = set(), []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


# ----- identity -------------------------------------------------------------

SSH_KEY_TYPE = "ed25519"


# All three compute; none creates. `peer_dir()` stopped creating in CONTRACT §16.27 —
# `fingerprint_path()` was the accessor that made `preflight` and the announce-bundle
# printer conjure a `peer/` directory on a machine with no identity, which is precisely the
# evidence someone diagnosing that machine needs to be able to trust. `ensure_identity()` is
# the one function here that may provision, and it does so explicitly.


def key_path():
    return os.path.join(peer_dir(), "key")


def pub_path():
    return os.path.join(peer_dir(), "pub")


def fingerprint_path():
    return os.path.join(peer_dir(), "fingerprint")


def fingerprint(pub_bytes):
    """`"SHA256:<base64>"` over exactly the bytes given, ssh-style (unpadded base64).

    The same construction `ssh-keygen -lf` prints, so when `ensure_identity` used ssh-keygen
    the stored fingerprint is verifiable with a tool the operator already trusts — which matters,
    because D-19's admission step is the operator comparing an out-of-band bundle against a file.
    Hashing the caller's bytes verbatim keeps that property honest: pass the *decoded* ssh
    blob, not the base64 text (see `ssh_pub_blob`).
    """
    if isinstance(pub_bytes, str):
        pub_bytes = pub_bytes.encode("utf-8")
    digest = hashlib.sha256(pub_bytes).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def ssh_pub_blob(pub_text):
    """The raw key blob out of an `ssh-ed25519 AAAA... comment` line, or None.

    ssh fingerprints are taken over this blob, not over the file's text. Getting that wrong
    yields a plausible-looking string that no other tool agrees with, which is worse than
    having no fingerprint at all.

    The key type is checked, not just the base64: the fallback scheme's public file is
    `fabric-sha256-commit <64 hex>`, and 64 hex characters are *also* valid base64 of a valid
    length — so a decode-only test would silently report the commitment scheme as an ssh key.
    """
    if not pub_text:
        return None
    parts = str(pub_text).split()
    if len(parts) < 2:
        return None
    if not (parts[0].startswith("ssh-") or parts[0].startswith("ecdsa-")
            or parts[0].startswith("sk-")):
        return None
    try:
        return base64.b64decode(parts[1], validate=True)
    except (ValueError, TypeError):
        return None


def ensure_identity():
    """This machine's peer identity, created once and stable forever after.

    Returns `{"scheme", "fingerprint", "pub", "key_path", "pub_path", "fingerprint_path"}`.
    Idempotent by design: every caller (daemon start, CLI, announce-bundle printer) calls it,
    and a second call must produce the *same fingerprint*, or admission decays into a support
    problem.

    **The private key never leaves the machine.** Nothing in this package reads `peer/key`
    after creation — not `fetch_since`, not the bus, not an event payload. It exists so that
    the wire-level identity D-19 wants can be built later without re-admitting every peer.
    The mode is asserted to 0600 on every call rather than only at creation, because a
    restore-from-backup or a careless `chmod -R` is the realistic way it loosens.

    See the module docstring for exactly what this identity proves (continuity and naming)
    and what it does not (anything on the wire).
    """
    ensure_peer_dir()                # 0700, and the ONLY creator of it (CONTRACT §16.27)
    key = key_path()
    pub = pub_path()

    if not (os.path.exists(key) and os.path.exists(pub)):
        _generate_identity(key, pub)

    _harden(key)
    with open(pub, "r", encoding="utf-8") as f:
        pub_text = f.read().strip()

    blob = ssh_pub_blob(pub_text)
    if blob is not None:
        scheme = "ssh-" + SSH_KEY_TYPE
        fp = fingerprint(blob)
    else:
        scheme = "sha256-commit"
        fp = fingerprint(bytes.fromhex(pub_text.split()[-1])
                         if _is_hex_tail(pub_text) else pub_text.encode("utf-8"))

    _write_private(fingerprint_path(), fp + "\n", mode=0o644)
    return {
        "scheme": scheme,
        "fingerprint": fp,
        "pub": pub_text,
        "key_path": key,
        "pub_path": pub,
        "fingerprint_path": fingerprint_path(),
    }


#: Suffix the previous keypair is moved aside under. Kept, not deleted: the old public half is
#: what lets an operator run `gb revoke <old fingerprint>` on every peer afterwards, and the old
#: private half is evidence in an exposure — the 2026-09-16 log was preserved for exactly that
#: reason rather than shredded.
ROTATED_SUFFIX = ".rotated-"


def rotate_identity():
    """Replace this machine's keypair, keeping the previous one aside with its ACL intact.

    WHAT THIS REVOKES: **nothing on the wire.** Stated here and not only in the CLI, because
    the 2026-09-16 containment order got this exactly wrong — it said "rotate the peer private
    key, then verify the old identity is refused", and neither half is reachable.
    `api._authorized` is "Loopback, or a matching bearer token. Nothing else, and no third
    way": the fingerprint is never presented on the request path, so rotating the key revokes
    no access, and "verify the old identity is refused" is unprovable because nothing ever
    presents that identity to refuse. `is_admitted` is real, but its only production consumer
    is placement (`dispatch.post`), which refuses to *place* a job on an un-admitted runner.
    The command that revokes API access is `rotate_token`, and the CLI says so in one blunt
    line rather than leaving an operator to infer it from this module's docstring.

    What it IS worth doing: the private key was in the leaked log, the fingerprint is what
    `runners` advertises for this machine at a reachable address, and it is the cheaper half.

    THE OLD PAIR IS MOVED, NOT REWRITTEN. `os.replace` within `peer/` is a rename — a metadata
    operation — so the file's own security descriptor travels with it. That matters on Windows
    specifically: `peer/key` carries a NON-INHERITED owner/SYSTEM/Administrators ACL from
    `restrict_windows_acl`, and a copy-then-delete would create the destination fresh and let
    it inherit the parent's ACL instead, i.e. it would *widen* a secret while archiving it.
    The archive is re-hardened afterwards anyway, because belt-and-braces on a private key is
    cheap and `restrict_windows_acl` is idempotent.

    Returns `{"old_fingerprint", "new_fingerprint", "scheme", "archived", "key_path",
    "pub_path"}`. Both fingerprints are in the result and both may be printed: a fingerprint is
    a name, not a secret (`admit`'s docstring fixes that rule), and the operator needs the old
    one to type `gb revoke` on every peer.
    """
    ensure_peer_dir()                # 0700, and still the only creator of it (§16.27)
    before = ensure_identity()       # MEASURED, not remembered: provisions if this machine had
                                     # no identity at all, so a first-run rotate is not a crash
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    archived = []
    # The private half first. If the process dies between the two renames, a leftover `pub`
    # with no `key` is regenerated wholesale by `ensure_identity` below, whereas a leftover
    # `key` with no `pub` would still be a live secret in place.
    for path, mode in ((key_path(), 0o600), (pub_path(), 0o644)):
        if not os.path.exists(path):
            continue
        target = "%s%s%s" % (path, ROTATED_SUFFIX, stamp)
        os.replace(path, target)
        _harden(target, mode)
        archived.append(target)

    after = ensure_identity()         # generates the new pair and rewrites `peer/fingerprint`
    return {
        "old_fingerprint": before["fingerprint"],
        "new_fingerprint": after["fingerprint"],
        "scheme": after["scheme"],
        "archived": archived,
        "key_path": after["key_path"],
        "pub_path": after["pub_path"],
    }


def _is_hex_tail(text):
    tail = text.split()[-1] if text.split() else ""
    if len(tail) % 2 or not tail:
        return False
    try:
        bytes.fromhex(tail)
        return True
    except ValueError:
        return False


def _generate_identity(key, pub):
    """Create the keypair. Real Ed25519 via ssh-keygen when possible, a commitment when not.

    The fallback is not cryptography we invented; it is deliberately *not* cryptography. It
    is a 32-byte secret and its sha256, which gives a stable unique name derived from
    something private, and nothing more. Anyone tempted to build a challenge-response on it
    should read the module docstring first and then install ssh-keygen instead.
    """
    keygen = shutil.which("ssh-keygen")
    if keygen:
        comment = "fabric-peer:%s" % (socket.gethostname() or "unknown",)
        argv = [keygen, "-q", "-t", SSH_KEY_TYPE, "-N", "", "-C", comment, "-f", key]
        _run(argv, timeout_s=30)
        generated = key + ".pub"
        if os.path.exists(key) and os.path.exists(generated):
            os.replace(generated, pub)
            try:
                os.chmod(pub, 0o644)
            except OSError:
                pass
            _harden(key)
            return
        # ssh-keygen exists but did not produce a pair (no entropy, read-only fs, a
        # stray half-written key). Clear the wreckage so the fallback is not confused
        # by it, then fall through rather than leaving the machine with no identity.
        for path in (key, generated):
            try:
                os.unlink(path)
            except OSError:
                pass

    secret = os.urandom(32)
    _write_private(key, secret.hex() + "\n", mode=0o600)
    _write_private(pub, "fabric-sha256-commit %s\n" % hashlib.sha256(secret).hexdigest(),
                   mode=0o644)


def _harden(path, mode=0o600):
    if os.name == "nt" and mode == 0o600:
        if not proc.restrict_windows_acl(path):
            raise OSError("could not protect Windows ACL for private fabric state")
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _write_private(path, text, mode=0o600):
    """Write with the mode set BEFORE any content exists.

    `open()` then `chmod()` leaves a window in which a 0644 secret is on disk; `os.open` with
    the mode in the call does not. The rename is atomic so a crash cannot leave a truncated
    key that looks valid.
    """
    parent = os.path.dirname(os.path.abspath(path)) or "."
    ensure_dir(parent)
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".tmp-")
    try:
        # os.fchmod is ABSENT on win32 (not merely failing) — a bare call raises
        # AttributeError and takes identity/token creation with it. Guard it the same way
        # proc._make_log_private does. Where fchmod is missing, the mode is set after the
        # write by _harden()/os.chmod below; on win32 chmod can only toggle the read-only
        # bit, so real owner-only privacy there is an ACL edit (install.ps1 states this gap).
        fchmod = getattr(os, "fchmod", None)
        if os.name == "nt" and mode == 0o600:
            # Owner-only BEFORE any bytes land (a peer credential, the token, the identity key).
            # FAIL CLOSED: the fd is closed first, so the empty tmp CAN be removed below (Windows
            # will not unlink an open file), and nothing is written.
            if not proc.restrict_windows_acl(tmp):
                os.close(fd)
                raise OSError("could not protect temporary Windows fabric state")
        elif fchmod is not None:
            fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        _harden(path, mode)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ----- the token ------------------------------------------------------------

TOKEN_BYTES = 32


def token_path():
    return os.path.join(state_home(), "token")


def ensure_token():
    """The bearer token, created on first use. 0600, 32 random bytes as hex.

    Re-reads rather than regenerates when it exists: rotating it silently would lock out
    every peer that already holds it, and a peer locked out by surprise looks exactly like a
    compromise. Rotation is a deliberate act (delete the file on both machines).
    """
    path = token_path()
    existing = read_token()
    if existing:
        _harden(path)
        return existing
    value = os.urandom(TOKEN_BYTES).hex()
    _write_private(path, value + "\n", mode=0o600)
    # A token minted by post-M1 code is not a pre-M1 node's fleet token: record the one-shot
    # marker so `ensure_legacy_upgrade` never switches legacy on for a fresh install.
    write_legacy_marker("fresh")
    return value


def rotate_token():
    """Mint a NEW bearer token, deliberately. The counterpart to `ensure_token`'s refusal.

    `ensure_token` will not rotate, and that is right: a peer locked out by surprise looks
    exactly like a compromise, so a daemon must never be able to do this. But "never silently"
    was implemented as "never", and the cost landed on 2026-09-16. A job printed
    `~/.fabric/peer/key` into its own persistent log; the bearer token was in the same log; the
    token is a **shared fleet secret** (this module's own words: "a symmetric shared secret
    copied out of band" — the same bytes on every machine and in `conductor.json`). It sat
    exposed for **ten days**, and the reason it sat was `docs/CLI.md`'s "no rotate flag —
    rotation means deleting the files and re-running". A containment step with no command is a
    containment step that waits for a free afternoon.

    So the rotation is deliberate *and* one command. The deliberateness lives in the CLI's
    `--confirm` and in the follow-through list `gb token --rotate` prints; it does not live in
    the absence of a function.

    Writes through `_write_private`, which sets the mode BEFORE any content exists and applies
    the Windows ACL — the same path `ensure_token` uses. Hand-rolling `open()` + `chmod()` here
    would leave a 0644 window on a secret, which is the bug the rotation exists to fix.

    **Returns a summary that does not contain the value, and there is no parameter that makes
    it.** Nothing needs it: `api._authorized` re-reads the token file on every request, so the
    new value bites with no daemon restart and no caller has to carry it. Measured during the
    2026-09-26 rotation: the new value was accepted immediately on both machines and the old
    one returned 401 on both.
    """
    path = token_path()
    had_previous = bool(read_token())
    value = os.urandom(TOKEN_BYTES).hex()
    _write_private(path, value + "\n", mode=0o600)
    del value                      # out of this frame as early as the language allows
    return {
        "path": path,
        "bytes": TOKEN_BYTES,
        "had_previous": had_previous,
        # Windows' st_mode is synthetic and says nothing about who can read a file, so report
        # the mechanism actually enforced rather than a number that means nothing there.
        "protection": "windows-acl" if os.name == "nt" else "0600",
    }


def read_token():
    """The token, or "" when there is none. Never raises — callers decide what absence means."""
    try:
        with open(token_path(), "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def token_ok(presented):
    """Constant-time comparison against the local token. False when either side is empty.

    `hmac.compare_digest` because a naive `==` leaks the length of the matching prefix by
    timing. An absent local token is not a free pass: a runner with no token refuses
    everyone, which is the safe direction to fail.
    """
    local = read_token()
    if not local or not presented:
        return False
    if isinstance(presented, bytes):
        presented = presented.decode("utf-8", "replace")
    return hmac.compare_digest(local, presented.strip())


def bearer_token(presented_header):
    """The token out of an `Authorization: Bearer <token>` header, or "".

    Case-insensitive on the scheme, because clients differ and a 401 caused by `bearer` vs
    `Bearer` is an hour nobody gets back. No `str.removeprefix` — 3.9+, banned by §0.
    """
    if not presented_header:
        return ""
    text = str(presented_header).strip()
    parts = text.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return ""


# ----- admission (C-6: the operator's own act, never a daemon's) -------------------

_FP_RE = re.compile(r"^SHA256:[A-Za-z0-9+/]{20,60}={0,2}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def admitted_path():
    return os.path.join(state_home(), "admitted-peers")


def read_admitted(path=None):
    """`{fingerprint: name}` from a file the operator writes by hand.

    Format is one `<fingerprint> <name>` per line. Blank lines, `#` comments, full-line
    comments, trailing inline comments and stray whitespace are all tolerated, because this
    file is documentation as much as configuration — D-19 makes it human-editable on purpose,
    like `priority`. A malformed line is skipped rather than fatal: one typo must not
    de-admit the rest of the fleet, and the consequence of skipping is a refused connection
    the operator can see.

    A missing file reads as `{}` — a machine that has admitted nobody admits nobody.
    """
    target = path or admitted_path()
    admitted = {}
    try:
        with open(target, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return admitted
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if " #" in line:
            line = line.split(" #", 1)[0].strip()
        if "\t#" in line:
            line = line.split("\t#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 1)
        fp = parts[0].strip()
        name = parts[1].strip() if len(parts) > 1 else ""
        if not fp:
            continue
        admitted[fp] = name
    return admitted


def is_admitted(fp):
    """True when this exact fingerprint has a line in the file.

    Exact match, no normalisation, no prefix tolerance: "close enough" on an identity check
    is the whole bug. Reads the file on every call — admission must take effect (and removal
    must bite) without restarting a daemon, which is what D-19's "deleting the line refuses
    the next connection" means in practice.
    """
    if not fp or not isinstance(fp, str):
        return False
    return fp.strip() in read_admitted()


def admit(fp, name):
    """Append a peer to `admitted-peers` and record `peer-admitted` on the bus.

    **This is a helper for a CLI the operator runs, not something a daemon calls.** C-6 is a
    standing gate that is never delegated: admitting a peer to the bus admits a
    keyboard-adjacent surface, so the act is theirs — verify the out-of-band announce bundle,
    then run the command. Nothing in this package calls this function except `gb admit` and the
    one deliberate exception, `gb cloud create --join` (galaxybrain/cloud/join.py): the operator
    runs it, with `--yes`, with `cloud.json` opting in, against a machine they just created, whose
    fingerprint was read over an ssh connection pinned to the host key that machine printed on its
    own console. If a daemon calls it, that is the bug this docstring exists to convict.

    Idempotent on the fingerprint (re-admitting with a new name rewrites the line). The
    fingerprint and the name go on the bus because neither is a secret — but note the rule
    they are checked against: nothing that would matter if the bus were replayed in public
    ever goes on it, and a *token* would. Only the fingerprint does.
    """
    fp = (fp or "").strip()
    name = (name or "").strip()
    if not _FP_RE.match(fp):
        raise ValueError(
            "not a fingerprint: %r — expected 'SHA256:<base64>' as printed by "
            "ensure_identity() or `ssh-keygen -lf`" % (fp,))
    if not _NAME_RE.match(name):
        raise ValueError(
            "not a peer name: %r — expected a short [A-Za-z0-9._-] machine name, because "
            "this name appears in bus `session` fields and in file paths" % (name,))

    existing = read_admitted()
    if existing.get(fp) != name:
        _rewrite_admitted(fp, name)
    # The file is the authority; the event is the record of it. `bus.append` returns False on
    # a full disk and never raises, and a failed append must not undo an admission the operator just
    # performed by hand — so the return value is deliberately not checked here.
    bus.append(events.fabric_event(
        "peer-admitted", name, {"fingerprint": fp},
        "admitted peer %s (%s)" % (name, fp), "conductor"))


def remove(fp):
    """Delete a peer's line. The next connection refuses (D-19).

    Every other line is preserved byte-for-byte, comments included: the operator's notes about *why*
    a machine was admitted are the most valuable content in the file and a rewriter that ate
    them would teach them never to annotate it again.
    """
    fp = (fp or "").strip()
    if not fp:
        return
    _rewrite_admitted(fp, None)


def _rewrite_admitted(fp, name):
    """Atomically set (`name`) or delete (`name is None`) one fingerprint's line."""
    path = admitted_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []

    kept, replaced = [], False
    for raw in lines:
        stripped = raw.strip()
        first = stripped.split(None, 1)[0] if stripped and not stripped.startswith("#") else ""
        if first == fp:
            if name is not None and not replaced:
                kept.append("%s %s" % (fp, name))
                replaced = True
            continue
        kept.append(raw)
    if name is not None and not replaced:
        if not kept:
            kept.append("# admitted peers — one '<fingerprint> <name>' per line.")
            kept.append("# Every line here is the operator's own act (PLAN C-6). "
                        "Delete a line to refuse the next connection.")
        kept.append("%s %s" % (fp, name))

    _write_private(path, "\n".join(kept) + ("\n" if kept else ""), mode=0o600)


# ----- per-node credentials (auto-join R1; DESIGN-2026-10-29 §1) -----------
#
# The shared `token` authorizes every caller identically, so removing a peer revokes nothing
# and one leaked value opens every node. These replace it with one credential per DIRECTED
# pair: the SENDER generates its secret (born where used) into `peer-creds/`, and only
# `sha256:<hex>` of it ever reaches the receiver, which keeps it in `peer-tokens`. A hash on
# the bus or in a job spec is harmless — `_authorized` hashes what is presented, so the hash
# itself is not a bearer.
#
# Authorization is the AND of two files, both read per request: the presented secret's hash
# has a `peer-tokens` line AND that line's fingerprint is in `admitted-peers`. Deleting either
# line refuses the next request.

PEER_TOKENS_FILE = "peer-tokens"
REVOKED_FILE = "peer-tokens.revoked"
PEER_CREDS_DIR = "peer-creds"
LEGACY_SWITCH_FILE = "legacy-token-ok"
#: `sha256:<hex>` of the shared token, written at `legacy off` (a reviewer, MUST 2 on 6bf7118), so
#: the retired token is still RECOGNISED after migration step 4 deletes `token`: it keeps
#: getting `legacy-auth-refused` (an ask trigger) instead of falling silently to "unknown".
RETIRED_TOKEN_FILE = "token.retired"
#: The one-shot marker for the legacy switch (a reviewer's F6 ruling on 4e97f82). Its presence
#: means "this node's legacy switch has been decided once": by an upgrade from pre-M1 code
#: (`via: upgrade`, which starts the 14-day sunset clock), by a fresh install, or by a hand
#: `legacy on`/`off`. While it exists the switch is never created automatically again, even if
#: `token.retired` is later deleted. JSON: {"via", "ts"}.
LEGACY_INIT_FILE = "legacy-switch.init"
#: When the last `legacy-switch-failed` went on the bus: the event is rate-limited to the first
#: failure and then once a day (a reviewer, N2 on d70d797); stderr still says it every time.
LEGACY_FAILED_FILE = "legacy-switch.failed"
LEGACY_FAILED_EVERY_S = 86400
#: A temp marker older than this is a crashed writer's leftover and is swept (N4).
LEGACY_TMP_STALE_S = 600
#: A set-aside `.corrupt-*` marker is kept this long for diagnosis, then swept.
LEGACY_CORRUPT_STALE_S = 7 * 86400
#: The lock that serializes every read-check-write of the legacy switch: the upgrade's
#: switch-on and its resume, and a hand `legacy on`/`off` (a reviewer, H1 on cd44b73).
LEGACY_LOCK_FILE = "legacy-switch.lock"
LEGACY_LOCK_TIMEOUT_S = 5.0
#: The migration's step-4 deadline, counted from the upgrade event (design §1).
LEGACY_SUNSET_DAYS = 14
AUTH_STATS_FILE = "auth-stats.json"
#: The loopback opt-in (security review P1 / Q3, 2026-11-27). ABSENT BY DEFAULT, and absent means a bare
#: loopback caller is anonymous exactly like an unauthenticated LAN peer: behind any local
#: proxy, tunnel or `ssh -L`, remote traffic arrives as 127.0.0.1, so the socket peer being
#: loopback says nothing about who is calling. Present, it restores the pre-2026-11-27 rule
#: (loopback is the conductor on every route) for a single-user machine that wants it. A file
#: rather than a flag for the legacy switch's reason: one visible act per node, read per
#: request, so deleting it bites on the next request with no restart.
LOOPBACK_TRUST_FILE = "loopback-trusted"

ROLES = ("runner", "conductor")
VIA = ("admit", "join", "migrate")

_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_ISO_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
_SECRET_RE = re.compile(r"^[0-9a-f]{64}$")

#: auth-stats.json is flushed at most this often. Per-request writes would turn every bus poll
#: into a disk write; a minute is far finer than the 24 h window the sunset reads it over.
AUTH_STATS_FLUSH_S = 60


def peer_tokens_path():
    return os.path.join(state_home(), PEER_TOKENS_FILE)


def revoked_path():
    return os.path.join(state_home(), REVOKED_FILE)


def legacy_switch_path():
    return os.path.join(state_home(), LEGACY_SWITCH_FILE)


def loopback_trust_path():
    return os.path.join(state_home(), LOOPBACK_TRUST_FILE)


#: Why `loopback_trust_status` ignored a `loopback-trusted` that is there. "" = honoured,
#: "absent" = the default. Everything else is a file present but refused, and is reported.
LOOPBACK_TRUST_REFUSALS = ("symlink", "not-a-regular-file", "wrong-owner",
                           "group-or-world-writable", "unreadable")


def loopback_trust_status():
    """`(trusted, reason)` for the `loopback-trusted` opt-in. Never raises.

    Honoured only when `os.lstat` (never `stat`: a symlink is judged as itself, not as what it
    points at) shows a REGULAR file, owned by this effective uid, with neither the group nor
    the world write bit. It is the one file that widens authorization to the conductor role,
    so a symlink planted from elsewhere, a file another user owns, or one anyone could have
    written does not count (security review R2 on c1763b5). `reason` is "" when honoured, "absent" for
    the default, else one of `LOOPBACK_TRUST_REFUSALS`, which callers report.

    ON WINDOWS the owner and the write test come from the file's ACL (`winacl`): `os.lstat`
    reports 0o666 for every writable file there and no uid, so the mode test refused every
    opt-in and it could never be honoured (the real Windows suite run at gb 9493f1b). The
    symlink and regular-file tests are the same on every OS.
    """
    try:
        st = os.lstat(loopback_trust_path())
    except FileNotFoundError:
        return False, "absent"
    except (OSError, ValueError):
        return False, "unreadable"
    if stat.S_ISLNK(st.st_mode):
        return False, "symlink"
    if not stat.S_ISREG(st.st_mode):
        return False, "not-a-regular-file"
    if os.name == "nt":
        why = winacl.owner_only_problem(loopback_trust_path())
        return (False, why) if why else (True, "")
    geteuid = getattr(os, "geteuid", None)
    if geteuid is not None and st.st_uid != geteuid():
        return False, "wrong-owner"
    if st.st_mode & 0o022:
        return False, "group-or-world-writable"
    return True, ""


def loopback_trusted():
    """True only while `loopback_trust_status` honours the opt-in. Never raises.

    The default (no file) is the safe direction: loopback confers no identity. A directory, a
    symlink (live or dangling), a file owned by another uid, or one with the group or world
    write bit set does not count, so neither a stray `mkdir` nor a planted link widens anything.
    """
    return loopback_trust_status()[0]


def auth_stats_path():
    return os.path.join(state_home(), AUTH_STATS_FILE)


def retired_token_path():
    return os.path.join(state_home(), RETIRED_TOKEN_FILE)


def retire_token():
    """Record `sha256(token)` in `token.retired` (0600), before the switch goes off. Returns
    True when there was a token to record. Appends, so an earlier retired hash survives."""
    current = read_token()
    if not current:
        return False
    digest = secret_hash(current)
    try:
        with open(retired_token_path(), "r", encoding="utf-8") as f:
            known = f.read()
    except OSError:
        known = ""
    if digest not in known.split():
        _write_private(retired_token_path(), known + digest + "\n")
    return True


def retired_token_matches(presented):
    """Constant time over every recorded hash, no early exit."""
    try:
        with open(retired_token_path(), "r", encoding="utf-8") as f:
            known = [ln.strip() for ln in f if ln.strip()]
    except OSError:
        return False
    digest = secret_hash(presented)
    hit = False
    for line in known:
        hit = hmac.compare_digest(line, digest) or hit
    return hit


def legacy_failed_path():
    return os.path.join(state_home(), LEGACY_FAILED_FILE)


def _legacy_failed_due(now=None):
    """True when a `legacy-switch-failed` event may go on the bus now: the first failure,
    then at most once per LEGACY_FAILED_EVERY_S (N2 on d70d797). Records the emit time."""
    now = int(time.time() if now is None else now)
    try:
        with open(legacy_failed_path(), "r", encoding="utf-8") as f:
            last = int(f.read().strip() or "0")
    except (OSError, ValueError):
        last = 0
    if last and 0 <= now - last < LEGACY_FAILED_EVERY_S:
        return False
    try:
        _write_private(legacy_failed_path(), "%d\n" % now)
    except OSError:
        pass
    return True


def legacy_init_path():
    return os.path.join(state_home(), LEGACY_INIT_FILE)


#: Raised when the legacy lock is not taken in time. The same exception the bus lock raises,
#: because it IS the bus's lock pattern, reused rather than written a second time.
LegacyLockTimeout = bus.BusLockTimeout

#: `flock`/`msvcrt.locking` exclude other PROCESSES; threads in this one need their own gate,
#: exactly as `bus._process_lock` does for the bus.
_legacy_process_lock = threading.Lock()


@contextlib.contextmanager
def legacy_lock(timeout=LEGACY_LOCK_TIMEOUT_S):
    """Hold the legacy-switch lock across a read-check-write of the switch (H1 on cd44b73).

    Without it, the window between the upgrade marker's link and the switch file IS the N3
    "interrupted" state, so concurrent starters each resumed it (2-9 events where 1 is
    right), and a resume running beside a hand `legacy off` could re-create the switch after
    it. The bus's own lock pattern (`bus._os_lock`, bounded, fcntl or msvcrt) on a dedicated
    file in the state dir. Raises `LegacyLockTimeout`; a caller that cannot get the lock does
    nothing rather than proceed unlocked."""
    if not _legacy_process_lock.acquire(timeout=timeout):
        raise LegacyLockTimeout("legacy lock (in-process) not acquired in %.1fs" % timeout)
    fd = None
    try:
        ensure_dir(state_home())
        fd = os.open(os.path.join(state_home(), LEGACY_LOCK_FILE), os.O_CREAT | os.O_RDWR,
                     0o600)
        bus._os_lock(fd, True, timeout)
        try:
            yield
        finally:
            bus._os_unlock(fd)
    finally:
        if fd is not None:
            os.close(fd)
        _legacy_process_lock.release()


def _fsync_dir(path):
    """Make a rename or link in `path` durable (POSIX; a no-op where a directory cannot be
    opened, as on Windows)."""
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _sweep_legacy_tmp(now=None):
    """Remove `legacy-switch.init.tmp-*` files older than LEGACY_TMP_STALE_S: a writer that
    died between its temp write and the link leaves one behind (N4 on d70d797). Set-aside
    `legacy-switch.init.corrupt-*` files are kept LEGACY_CORRUPT_STALE_S for diagnosis, then
    swept too. NOTHING ELSE is ever touched: the prefixes are the whole of the selection."""
    now = time.time() if now is None else now
    ages = ((LEGACY_INIT_FILE + ".tmp-", LEGACY_TMP_STALE_S),
            (LEGACY_INIT_FILE + ".corrupt-", LEGACY_CORRUPT_STALE_S))
    try:
        names = os.listdir(state_home())
    except OSError:
        return 0
    swept = 0
    for name in names:
        limit = next((age for prefix, age in ages if name.startswith(prefix)), None)
        if limit is None:
            continue
        full = os.path.join(state_home(), name)
        try:
            if now - os.lstat(full).st_mtime > limit:
                os.unlink(full)
                swept += 1
        except OSError:
            pass
    return swept


def _set_aside_corrupt_marker():
    """Move a CORRUPT marker aside so exactly one process may replace it (N1 on d70d797).

    `os.rename` to a unique name is atomic: of two processes that both read "corrupt", one
    rename finds the file and the other gets FileNotFoundError and stops. The winner then
    re-reads what it moved: if another process had already replaced it with a WHOLE marker in
    between, that marker is put back (`os.link`, exclusive) and this call stands down.
    Returns True when the caller may go on to link a new marker.
    """
    path = legacy_init_path()
    aside = "%s.corrupt-%d-%s" % (path, os.getpid(), secrets.token_hex(4))
    try:
        os.rename(path, aside)
    except OSError:
        return False
    if _marker_state_of(aside)[0] == "ok":
        try:
            os.link(aside, path)
            os.unlink(aside)
        except OSError:
            pass
        return False
    return True


def write_legacy_marker(via, now_ts=None, replace=False, extra=None):
    """Create the one-shot marker if absent. True when THIS call created it.

    NEVER EMPTY (a reviewer, G1 on ba77fd1): the JSON is written to a private temp file and
    fsynced first, then `os.link`ed into place, which is exclusive like O_EXCL. A crash leaves
    either no marker or a whole one, never the empty file that read as "decided" with no
    deadline. Two processes starting at once still produce exactly one winner. `replace`
    swaps a WHOLE marker's content in place (`os.replace`): it is used only to stamp a clamped
    future `ts` back (N4). A CORRUPT marker is set aside first and then linked like a fresh
    one (`_set_aside_corrupt_marker`, N1), so two processes cannot both replace it.
    """
    path = legacy_init_path()
    _sweep_legacy_tmp()
    record = {"via": via, "ts": int(time.time() if now_ts is None else now_ts)}
    record.update(extra or {})
    body = json.dumps(record) + "\n"
    tmp = "%s.tmp-%d-%s" % (path, os.getpid(), secrets.token_hex(4))
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        if replace:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)
        _fsync_dir(os.path.dirname(path))
        return True
    except OSError:
        return False
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def legacy_switch_interrupted():
    """The N3 state, with no side effects: an upgrade marker, the token, no switch, nothing
    retired, no per-node credentials. `ensure_legacy_upgrade` resumes exactly this."""
    return (read_legacy_marker().get("via") == "upgrade" and bool(read_token())
            and not legacy_enabled() and not os.path.exists(retired_token_path())
            and not os.path.exists(peer_tokens_path()))


def mark_legacy_decided_by_hand():
    """Record a hand `legacy off` in the marker, REPLACING an upgrade marker (N3 on d70d797).

    The upgrade's resume (`ensure_legacy_upgrade`) acts on a `via: upgrade` marker with the
    switch off; after a hand switch-off the marker must say `via: hand`, or deleting
    `token.retired` later would let the upgrade switch legacy back on. The upgrade's own time
    is kept as `upgrade_ts`, so the step-4 deadline stays visible.
    """
    _, old = legacy_marker_state()
    extra = {}
    if old.get("via") == "upgrade":
        extra["upgrade_ts"] = old["ts"]
    elif isinstance(old.get("upgrade_ts"), int):
        extra["upgrade_ts"] = old["upgrade_ts"]
    return write_legacy_marker("hand", replace=True, extra=extra)


def legacy_marker_state():
    """`(state, marker)`: state is "absent", "ok", or "corrupt" (empty, unparseable, no `via`,
    or a non-int `ts`, a bool included). A future `ts` is "ok" with `future: True` and its
    `ts` clamped to now, and the clamped value is STAMPED BACK into the marker with the
    original kept as `clamped_from` (N4 on d70d797): re-clamping on every read would move the
    deadline forward forever. A stamped marker keeps reporting `future: True`."""
    state, obj = _marker_state_of(legacy_init_path())
    if state == "ok" and obj.get("future") and "clamped_from" not in obj:
        stamped = {k: v for k, v in obj.items() if k not in ("via", "ts", "future")}
        stamped["clamped_from"] = obj["original_ts"]
        stamped.pop("original_ts", None)
        write_legacy_marker(obj["via"], now_ts=obj["ts"], replace=True, extra=stamped)
        obj = dict(obj, clamped_from=stamped["clamped_from"])
    obj.pop("original_ts", None)
    return state, obj


def _marker_state_of(path):
    """`legacy_marker_state` for a given file, with no side effects."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return "absent", {}
    except (OSError, UnicodeDecodeError):
        return "corrupt", {}
    try:
        obj = json.loads(text)
    except ValueError:
        return "corrupt", {}
    if (not isinstance(obj, dict) or not isinstance(obj.get("via"), str)
            or not isinstance(obj.get("ts"), int) or isinstance(obj.get("ts"), bool)):
        return "corrupt", {}
    now = int(time.time())
    if obj["ts"] > now:
        obj = dict(obj, ts=now, future=True, original_ts=obj["ts"])
    elif "clamped_from" in obj:
        obj = dict(obj, future=True)
    return "ok", obj


def read_legacy_marker():
    """`{"via", "ts"}` or {} when absent or corrupt."""
    return legacy_marker_state()[1]


def legacy_sunset_deadline():
    """The step-4 deadline (epoch seconds) when the switch was turned on by an upgrade, else
    None."""
    marker = read_legacy_marker()
    if marker.get("via") == "upgrade":
        start = marker["ts"]
    elif isinstance(marker.get("upgrade_ts"), int) and not isinstance(marker["upgrade_ts"], bool):
        start = marker["upgrade_ts"]                     # switched off by hand since (N3)
    else:
        return None
    return start + LEGACY_SUNSET_DAYS * 86400


#: Called inside the locked section, after the decision and before the switch file is
#: created: the window H1 was about. A test sets it to widen that window so a race is
#: deterministic rather than one it usually wins. None in every real run.
_IN_LEGACY_WINDOW = None


def ensure_legacy_upgrade(now_ts=None):
    """Switch legacy ON exactly once for a node upgrading from pre-M1 code (a reviewer, F6).

    The whole of it runs under `legacy_lock` (H1 on cd44b73). A lock not taken in time means
    nothing is done this time and the next start retries: never proceed unlocked.

    The lock is taken only when there may be something to do. Every action needs a shared
    `token`, and a node whose marker is decided and not interrupted has nothing to do, so
    both return first, unlocked, WITHOUT creating the lock file: a read-only `gb` command must
    leave a fresh state home absent (CONTRACT §16.27). The locked body checks all of it again.
    """
    if not read_token():
        return False
    if (_marker_state_of(legacy_init_path())[0] == "ok"
            and not legacy_switch_interrupted()):
        return False
    try:
        with legacy_lock():
            return _ensure_legacy_upgrade_locked(now_ts)
    except LegacyLockTimeout:
        return False


def _ensure_legacy_upgrade_locked(now_ts=None):
    """`ensure_legacy_upgrade`'s body; the caller holds `legacy_lock`.

    Fires ONLY when all four hold: a shared `token` exists, `peer-tokens` is absent,
    `token.retired` is absent, and the one-shot marker is absent. The marker is written FIRST
    (O_EXCL), so a crash after it, a second process, or a later deletion of `token.retired`
    can never make it fire twice. Called once at `gbd` start and once per `gb` invocation —
    never per request. Returns True when it switched legacy on.
    """
    state, marker = legacy_marker_state()
    if not read_token():
        return False
    if os.path.exists(peer_tokens_path()) or os.path.exists(retired_token_path()):
        return False
    resumed = False
    if state == "ok":
        # N3 on d70d797: a kill between the marker's link and the switch file leaves THIS
        # exact state, and it is the only state that resumes: an upgrade marker, the token,
        # no switch, nothing retired, no per-node credentials. A hand `legacy off` cannot
        # produce it, because switching off with a token present writes `token.retired`
        # first (and without a token there is nothing to switch back on for).
        if not legacy_switch_interrupted():
            return False
        resumed = True
    elif state == "corrupt":
        # A CORRUPT marker (only external damage can make one now) is "not decided" (G1);
        # one process sets it aside, then links a new one like a fresh install (N1).
        if not _set_aside_corrupt_marker():
            return False
        if not write_legacy_marker("upgrade", now_ts):
            return False
    elif not write_legacy_marker("upgrade", now_ts):
        return False
    if _IN_LEGACY_WINDOW is not None:
        _IN_LEGACY_WINDOW()             # test seam: between the decision and the switch
    if not legacy_enabled():
        try:
            _write_private(legacy_switch_path(),
                           "# the shared token is honoured while this file exists "
                           "(auto-join R1 migration; created on upgrade)\n")
        except OSError as exc:
            # G2 on ba77fd1: never swallowed. The marker is dropped so the next start
            # retries, and the failure is said on stderr and on the bus.
            if not resumed:
                try:
                    os.unlink(legacy_init_path())
                except OSError:
                    pass
            sys.stderr.write("galaxy-brain: could not switch the legacy shared token ON after "
                             "the upgrade (%s); this node refuses the shared token until it "
                             "does. It retries on the next start; or run `gb peer-token "
                             "legacy on`.\n" % type(exc).__name__)
            if _legacy_failed_due():
                try:
                    bus.append(events.fabric_event(
                        "legacy-switch-failed", "local",
                        {"via": "upgrade", "error": type(exc).__name__},
                        "legacy shared token could NOT be switched on after the upgrade",
                        "gb"))
                except Exception:                          # noqa: BLE001
                    pass
            return False
    payload = {"on": True, "via": "upgrade"}
    if resumed:
        payload["resumed"] = True
    try:
        os.unlink(legacy_failed_path())
    except OSError:
        pass
    try:
        bus.append(events.fabric_event(
            "legacy-switch", "local", payload,
            "legacy shared token switched ON by the upgrade to per-node credentials; "
            "sunset deadline in %d days" % LEGACY_SUNSET_DAYS, "gb"))
    except Exception:                                      # noqa: BLE001
        pass
    return True


def legacy_enabled():
    """True while `legacy-token-ok` exists: the shared token is still honoured, in and out.

    A file rather than a flag so the switch-off is one visible act per node, read per request,
    with no restart.
    """
    return os.path.exists(legacy_switch_path())


def valid_name(name):
    return isinstance(name, str) and bool(_NAME_RE.match(name))


def valid_fingerprint(fp):
    return isinstance(fp, str) and bool(_FP_RE.match(fp))


def valid_hash(value):
    return isinstance(value, str) and bool(_HASH_RE.match(value))


def secret_hash(secret):
    """`sha256:<hex>` of a presented secret. Unsalted on purpose: the secret is 32 random
    bytes, so there is nothing for a salt to protect (the stemd narrow-token precedent)."""
    if isinstance(secret, bytes):
        secret = secret.decode("utf-8", "replace")
    return "sha256:" + hashlib.sha256(str(secret).strip().encode("utf-8")).hexdigest()


def _iso(ts=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if ts is None else ts))


def _parse_peer_line(line, tombstone=False):
    """One strict line, or None. EXACTLY six fields, each validated (M-3).

    `admitted-peers` is forgiving because a human types it; this file is written by commands,
    so anything that is not exactly their output is skipped — and counted — rather than read.
    A name like `x role=conductor` cannot get here: the name field is validated on its own.
    """
    fields = line.split()
    if len(fields) != 6:
        return None
    fp, name, digest = fields[0], fields[1], fields[2]
    if not (valid_fingerprint(fp) and valid_name(name) and valid_hash(digest)):
        return None
    kv = {}
    for field in fields[3:]:
        key, sep, value = field.partition("=")
        if not sep or not value or key in kv:
            return None
        kv[key] = value
    if tombstone:
        if set(kv) != {"revoked", "by", "reason"} or not _ISO_RE.match(kv["revoked"]):
            return None
        if not valid_name(kv["by"]) or kv["reason"] not in ("revoke", "replaced"):
            return None
        return {"fingerprint": fp, "name": name, "hash": digest, "revoked": kv["revoked"],
                "by": kv["by"], "reason": kv["reason"]}
    if set(kv) != {"role", "issued", "via"}:
        return None
    if kv["role"] not in ROLES or kv["via"] not in VIA or not _ISO_RE.match(kv["issued"]):
        return None
    return {"fingerprint": fp, "name": name, "hash": digest, "role": kv["role"],
            "issued": kv["issued"], "via": kv["via"]}


def _read_lines(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return []


def read_peer_tokens(path=None, tombstones=False):
    """`(entries, malformed)` from `peer-tokens` (or the tombstone file).

    Blank lines and `#` comments are allowed; every other line must parse exactly or it is
    skipped and counted in `malformed`. A skipped line can only ever refuse: it never matches.
    """
    target = path or (revoked_path() if tombstones else peer_tokens_path())
    entries, malformed = [], 0
    for raw in _read_lines(target):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parsed = _parse_peer_line(line, tombstone=tombstones)
        if parsed is None:
            malformed += 1
            continue
        entries.append(parsed)
    return entries, malformed


def _match_hash(entries, digest):
    """The first entry whose hash equals `digest`, comparing against EVERY entry.

    No early exit: how long this takes must not depend on where (or whether) the match is.
    """
    found = None
    for entry in entries:
        if hmac.compare_digest(entry["hash"], digest) and found is None:
            found = entry
    return found


def resolve_bearer(presented):
    """Who a presented bearer is. Never raises; always a dict with `ok` and `reason`.

    `{"ok": True, "kind": "peer", "name", "role", "fingerprint"}` for a per-node credential
    whose fingerprint is admitted; `{"ok": True, "kind": "legacy", "role": "conductor"}` for
    the shared token while the switch is on (today's full rights, M-5). Refusals carry a
    `reason`: `revoked` (a tombstoned hash — checked first, so a hash in both files is
    refused), `not-admitted` (the AND failed), `legacy-off` (the shared token after the
    switch-off, M-6), or `unknown`.
    """
    if isinstance(presented, bytes):
        presented = presented.decode("utf-8", "replace")
    presented = (presented or "").strip()
    if not presented:
        return {"ok": False, "reason": "unknown"}
    digest = secret_hash(presented)
    tombs, _ = read_peer_tokens(tombstones=True)
    entries, _ = read_peer_tokens()
    dead = _match_hash(tombs, digest)
    live = _match_hash(entries, digest)
    if dead is not None:
        return {"ok": False, "reason": "revoked", "name": dead["name"],
                "fingerprint": dead["fingerprint"]}
    if live is not None:
        if live["fingerprint"] not in read_admitted():
            return {"ok": False, "reason": "not-admitted", "name": live["name"],
                    "fingerprint": live["fingerprint"]}
        return {"ok": True, "kind": "peer", "reason": "", "name": live["name"],
                "role": live["role"], "fingerprint": live["fingerprint"]}
    if token_ok(presented):
        if legacy_enabled():
            return {"ok": True, "kind": "legacy", "reason": "", "name": "", "role": "conductor",
                    "fingerprint": ""}
        return {"ok": False, "reason": "legacy-off"}
    if retired_token_matches(presented):
        return {"ok": False, "reason": "legacy-off"}
    return {"ok": False, "reason": "unknown"}


def _creds_filename(fp):
    """A fingerprint as a filename. `SHA256:` + base64 holds `:` `/` `+`, none of which is safe
    as a path component everywhere (`:` is illegal on Windows), so it is mapped one-to-one:
    `SHA256-` + url-safe base64, padding dropped."""
    if not valid_fingerprint(fp):
        raise ValueError("not a fingerprint: %r" % (fp,))
    body = fp[len("SHA256:"):].rstrip("=")
    return "SHA256-" + body.replace("+", "-").replace("/", "_")


def peer_creds_path(fp):
    return os.path.join(state_home(), PEER_CREDS_DIR, _creds_filename(fp))


def read_peer_cred(fp):
    """The secret this machine presents to `fp`, or "". Never raises."""
    try:
        path = peer_creds_path(fp)
    except ValueError:
        return ""
    for raw in _read_lines(path):
        value = raw.strip()
        if _SECRET_RE.match(value):
            return value
    return ""


def create_peer_cred(fp, replace=False):
    """Generate this machine's outbound secret for `fp`. Returns ONLY its `sha256:` hash.

    0600 from birth through `_write_private` (the Windows ACL path included). Refuses to
    overwrite unless `replace`: a silent replacement locks this machine out of that peer until
    the receiver accepts the new hash.
    """
    path = peer_creds_path(fp)
    if os.path.exists(path) and not replace:
        raise FileExistsError(path)
    ensure_dir(os.path.dirname(path))
    secret = os.urandom(TOKEN_BYTES).hex()
    _write_private(path, secret + "\n", mode=0o600)
    digest = secret_hash(secret)
    del secret
    return digest


def delete_peer_cred(fp):
    try:
        os.unlink(peer_creds_path(fp))
        return True
    except (OSError, ValueError):
        return False


_NO_OUTBOUND = ("no credential for this peer: no peer-creds/<fingerprint> for it, and the shared "
                "token is not used because the legacy switch (legacy-token-ok) is off or the "
                "record names no fingerprint. Run `gb peer-token create --for <peer>` here and "
                "`gb peer-token accept` there. Refusing to fetch unauthenticated.")


def outbound_token(peer):
    """The bearer to present to `peer`, or "" (refuse to fetch).

    In order: this machine's `peer-creds` secret for the record's fingerprint; else a token
    the record itself carries (a legacy-era `conductor.json` — `gb peer-token legacy off`
    strips it, so after switch-off no record holds one); else the shared `token`, ONLY while
    the legacy switch is on. The implicit fallback is the one that would spray the fleet
    secret at every peer, so it is the one the switch gates.
    """
    peer = peer if isinstance(peer, dict) else {}
    fp = str(peer.get("fingerprint") or "").strip()
    if fp:
        cred = read_peer_cred(fp)
        if cred:
            return cred
    if not legacy_enabled():
        # MUST 3 on 6bf7118: after switch-off NO record token goes on the wire, not even one
        # a record still carries; it is the shared token by another name.
        return ""
    explicit = str(peer.get("token") or "").strip()
    return explicit or read_token()


def _rewrite_lines(path, drop, add=None, mode=0o600):
    """Atomically drop every non-comment line for which `drop(line)` is true, then append
    `add`. Comments and other lines are kept byte-for-byte. Returns how many were dropped."""
    lines = _read_lines(path)
    kept = [raw for raw in lines
            if not raw.strip() or raw.strip().startswith("#") or not drop(raw.strip())]
    dropped = len(lines) - len(kept)
    if add:
        kept.append(add)
    if dropped or add:
        _write_private(path, "\n".join(kept) + ("\n" if kept else ""), mode=mode)
    return dropped


def remove_inventory_line(fp, path):
    """Drop `fp`'s line from the `runners` inventory, keeping the file's own mode."""
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        return 0
    return _rewrite_lines(path, lambda l: _first_field(l) == fp, mode=mode)


def add_inventory_line(fp, name, labels_text, path):
    """Add (or replace) `fp`'s line in the `runners` inventory: `<fingerprint> <name> [<k=v,k=v>]`. For `gb cloud create --join`; the operator's own act, flagged and default off.
    Validates the three fields first, so a name or a label cannot carry a space or a newline into the file. Keeps the file's own mode (0600 when it did not exist)."""
    if not valid_fingerprint(fp) or not valid_name(name):
        raise ValueError("not a fingerprint and a name: %r %r" % (fp, name))
    if not isinstance(labels_text, str) or re.search(r"[\s#]", labels_text):
        raise ValueError("labels must be k=v,k=v with no whitespace or #")
    ensure_dir(os.path.dirname(path))
    line = ("%s %s %s" % (fp, name, labels_text)).strip()
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        _rewrite_lines(path, lambda l: _first_field(l) == fp, add=line)          # a new file: `_rewrite_lines`'s own private default (and its Windows ACL, via _write_private)
        return
    _rewrite_lines(path, lambda l: _first_field(l) == fp, add=line, mode=mode)


def _first_field(line):
    parts = line.split()
    return parts[0] if parts else ""


def _tombstone(entry, by, reason):
    by = by if valid_name(by) else "unknown"
    line = "%s %s %s revoked=%s by=%s reason=%s" % (
        entry["fingerprint"], entry["name"], entry["hash"], _iso(), by, reason)
    _rewrite_lines(revoked_path(), lambda _l: False, add=line)


def accept_peer_token(name, digest, role="runner", via="migrate", by="cli"):
    """Record an inbound credential for the admitted peer `name`. Returns its fingerprint.

    Validates BEFORE anything is written (M-3). One inbound credential per fingerprint: an
    earlier hash for it is moved to the tombstones (`reason=replaced`), so presenting the old
    secret afterwards is reported as reuse, not as a stranger.
    """
    if not valid_name(name):
        raise ValueError("not a peer name: %r" % (name,))
    if not valid_hash(digest):
        raise ValueError("not a credential hash: expected 'sha256:' + 64 lowercase hex")
    if role not in ROLES:
        raise ValueError("role must be one of %s" % ", ".join(ROLES))
    if via not in VIA:
        raise ValueError("via must be one of %s" % ", ".join(VIA))
    matches = [fp for fp, n in read_admitted().items() if n == name and valid_fingerprint(fp)]
    if not matches:
        raise LookupError("%s is not in %s: admit it first" % (name, admitted_path()))
    if len(matches) > 1:
        raise LookupError("%s names %d admitted fingerprints; remove the stale one first"
                          % (name, len(matches)))
    fp = matches[0]
    entries, _ = read_peer_tokens()
    for entry in entries:
        if entry["fingerprint"] == fp:
            _tombstone(entry, by, "replaced")
    line = "%s %s %s role=%s issued=%s via=%s" % (fp, name, digest, role, _iso(), via)
    _rewrite_lines(peer_tokens_path(), lambda l: _first_field(l) == fp, add=line)
    return fp


def revoke_peer_tokens(fp, by="cli"):
    """Move every `peer-tokens` line for `fp` to the tombstones. Returns how many."""
    entries, _ = read_peer_tokens()
    gone = [e for e in entries if e["fingerprint"] == fp]
    for entry in gone:
        _tombstone(entry, by, "revoke")
    _rewrite_lines(peer_tokens_path(), lambda l: _first_field(l) == fp)
    return len(gone)


# Auth statistics: the positive half of the sunset (M-6). "Zero legacy hits for 24 h" is also
# what an offline node looks like, so switching legacy off needs a recorded SUCCESS from every
# expected client in the window. Kept in memory, flushed at most once a minute, merged into
# the file rather than overwriting it, so two processes on one state home both count.

_stats_lock = threading.Lock()
_stats_pending = {"peers": {}, "legacy": {}, "legacy_loopback": {}}
_stats_flushed_at = [0.0]


def _note(section, key, fingerprint="", ua=""):
    with _stats_lock:
        slot = _stats_pending[section].setdefault(key, {"count": 0, "last": 0, "fp": ""})
        slot["count"] += 1
        slot["last"] = int(time.time())
        if fingerprint:
            slot["fp"] = fingerprint
        if ua:
            slot["ua"] = ua
    flush_auth_stats()


def note_auth_success(name, fingerprint=""):
    _note("peers", name, fingerprint)


def note_legacy_hit(source_ip):
    """Flushed AT ONCE, not on the once-a-minute timer: a legacy hit lost in a daemon restart
    would let the sunset evidence read clean when it was not (a reviewer, SHOULD on 6bf7118)."""
    _note("legacy", source_ip or "?")
    flush_auth_stats(force=True)


#: What a loopback `/api/health` caller presenting the shared token loses once legacy is off: the
#: anonymous payload (anonymous_health_payload) and no fingerprint header. Named in the evidence so
#: a real client (an `ssh -L` forward, say) is visible, not hidden by "non-blocking" (the security review S1).
LOOPBACK_HEALTH_LOSES = ("agent_auth (placement is refused)", "labels and bus.size (sync_remote)",
                         "the X-Fabric-Fingerprint header (check_fingerprint goes silent)")
UA_MAX = 80


def _clean_ua(ua):
    """A User-Agent as DATA: printable ASCII only, at most UA_MAX characters, "" for anything else.
    It is the caller's own words and ends up in an operator's terminal."""
    if not isinstance(ua, str):
        return ""
    return "".join(c for c in ua if " " <= c <= "~")[:UA_MAX]


def note_legacy_loopback_hit(source_ip, ua=""):
    """The shared token on a LOOPBACK request for an anonymous path (`/api/health`). Counted on
    its own and never as a legacy hit: that path is served from loopback without any bearer, so
    switching legacy off does not refuse it, and counting it reset the 24 h sunset window for a
    local poller that never needed the token (the security review, 12-05). Still recorded, and sunset_evidence
    names it, because once legacy is off that caller gets the anonymous health payload."""
    _note("legacy_loopback", source_ip or "?", ua=_clean_ua(ua))


def read_auth_stats():
    try:
        with open(auth_stats_path(), "r", encoding="utf-8") as f:
            obj = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError):
        return {"peers": {}, "legacy": {}, "legacy_loopback": {}}
    if not isinstance(obj, dict):
        return {"peers": {}, "legacy": {}, "legacy_loopback": {}}
    for section in ("peers", "legacy", "legacy_loopback"):
        if not isinstance(obj.get(section), dict):
            obj[section] = {}
    return obj


def flush_auth_stats(force=False):
    """Merge the pending counts into `auth-stats.json`. A no-op inside the flush interval."""
    with _stats_lock:
        nowf = time.time()
        if not force and nowf - _stats_flushed_at[0] < AUTH_STATS_FLUSH_S:
            return False
        pending = {s: dict(v) for s, v in _stats_pending.items()}
        if not any(pending.values()):
            _stats_flushed_at[0] = nowf
            return False
        stats = read_auth_stats()
        for section, rows in pending.items():
            for key, slot in rows.items():
                cur = stats[section].get(key)
                cur = cur if isinstance(cur, dict) else {}
                count = cur.get("count") if isinstance(cur.get("count"), int) else 0
                last = cur.get("last") if isinstance(cur.get("last"), int) else 0
                merged = {"count": count + slot["count"], "last": max(last, slot["last"])}
                if slot.get("fp") or cur.get("fingerprint"):
                    merged["fingerprint"] = slot.get("fp") or cur.get("fingerprint")
                if slot.get("ua") or isinstance(cur.get("ua"), str):
                    merged["ua"] = _clean_ua(slot.get("ua") or cur.get("ua"))
                stats[section][key] = merged
        try:
            _write_private(auth_stats_path(), json.dumps(stats, sort_keys=True) + "\n")
        except OSError:
            return False
        for section in _stats_pending:
            _stats_pending[section].clear()
        _stats_flushed_at[0] = nowf
        return True


def sunset_evidence(window_s=86400, now_ts=None):
    """`(ready, lines)`: may this node switch legacy off, judged from `auth-stats.json`?

    Ready only when there were ZERO legacy hits in the window AND every expected client has a
    per-node success in it. The expected set is EVERY admitted peer plus every machine in the
    `runners` inventory, not only those already holding a `peer-tokens` line: an offline,
    never-migrated node must block the switch-off, not vanish from the count (a reviewer, MUST 1
    on 6bf7118 — the exact M-6 hole).
    """
    now_ts = int(time.time() if now_ts is None else now_ts)
    flush_auth_stats(force=True)
    stats = read_auth_stats()
    admitted = read_admitted()
    entries, _ = read_peer_tokens()
    from . import labels
    try:
        inventory = labels.read_inventory()
    except Exception:                                      # noqa: BLE001
        inventory = {}
    try:
        with open(fingerprint_path(), "r", encoding="utf-8") as f:
            own = f.read().strip()
    except OSError:
        own = ""
    names = dict(admitted)
    for fp, row in inventory.items():
        names.setdefault(fp, (row or {}).get("name") or "")
    names.pop(own, None)                                   # this node is not its own client
    with_token = set(e["fingerprint"] for e in entries)
    expected = sorted((name or fp, fp) for fp, name in names.items())
    lines, ready = [], True
    recent_legacy = [(k, v) for k, v in stats["legacy"].items()
                     if isinstance(v, dict) and isinstance(v.get("last"), int)
                     and now_ts - v["last"] < window_s]
    if recent_legacy:
        ready = False
        for source, row in sorted(recent_legacy):
            lines.append("legacy hits from %s: last %ds ago" % (source, now_ts - row["last"]))
    else:
        lines.append("legacy hits in window: 0")
    # loopback /api/health with the shared token: reported, never blocking (it is served without a
    # bearer from loopback, so legacy-off does not refuse it; it gets the anonymous payload)
    for source, row in sorted(stats["legacy_loopback"].items()):
        if isinstance(row, dict) and isinstance(row.get("last"), int) and now_ts - row["last"] < window_s:
            lines.append("loopback /api/health with the legacy token from %s (User-Agent %s): last %ds "
                         "ago. Not blocking, but after legacy-off it gets the anonymous payload and "
                         "loses %s; if that is a real client, give it a per-node credential"
                         % (source, ('"%s"' % _clean_ua(row.get("ua"))) if _clean_ua(row.get("ua")) else "none",
                            now_ts - row["last"], "; ".join(LOOPBACK_HEALTH_LOSES)))
    if not expected:
        ready = False
        lines.append("no expected clients: nothing is admitted or in the runners inventory")
    for name, fp in expected:
        if fp not in admitted:
            # F4 on a90f1bf: in the runners inventory but never admitted. It cannot
            # authenticate at all, so "not migrated" would send someone to the wrong fix.
            ready = False
            lines.append("%s: in runners but NOT ADMITTED (admit it, or remove the runners "
                         "line)" % name)
            continue
        if fp not in with_token:
            ready = False
            lines.append("%s: NO per-node credential yet (not migrated)" % name)
            continue
        row = stats["peers"].get(name)
        last = row.get("last") if isinstance(row, dict) else None
        if isinstance(last, int) and now_ts - last < window_s:
            lines.append("%s: per-node success %ds ago" % (name, now_ts - last))
        else:
            ready = False
            lines.append("%s: NO per-node success in the window" % name)
    return ready, lines


# ----- the conductor's peer record (CONTRACT §16.22) ------------------------
#
# §16.4 fixed the keys of a peer record and forgot to say where the conductor's own record
# lives; §16.22 named the file (`state_home()/conductor.json`, `$GB_CONDUCTOR`/
# `$FABRIC_CONDUCTOR` overrides) and then said the honest thing: **nobody writes it.**
# `runner.py` has read it since wave 2a, so a runner that has never been pointed at a
# conductor pulls nothing and looks broken for a reason no diagnostic names.
#
# It lives HERE and not in `runner.py` because it is a peer record, and peer records are this
# module's subject — `peer_url` is the thing that consumes it, `token_path` is its sibling, and
# the boundary check that decides whether we may ever send a token to that host is three
# hundred lines up. `runner.conductor_path`/`read_conductor` now delegate here, so there is one
# reader, one writer, and one definition of the keys.
#
# WHY THIS IS LOCAL CONFIGURATION AND NOTHING ELSE. Writing this file performs no network act:
# it does not announce, does not fetch, does not resolve a hostname. The operator has the conductor's
# name, address, fingerprint and token out-of-band already (C-6 is a human act on both sides);
# this is where they write them down without hand-editing JSON on a remote box at 3am.

CONDUCTOR_FILE = "conductor.json"

#: The record's keys, per CONTRACT §16.4, plus §16.4's optional `url` override.
CONDUCTOR_KEYS = ("name", "host", "port", "token", "fingerprint")
CONDUCTOR_OPTIONAL_KEYS = ("url",)


class ConductorRefused(TransportError):
    """A conductor record that would not work, refused before it is written.

    Carries every problem, like `SpecError` and `DispatchRefused`, because a config file with
    two mistakes should cost one round-trip and not two. **Never carries the token**, not even
    to say it was malformed: the problem lines name the KEY, and `token` is the one key whose
    value is never echoed anywhere in this package.
    """

    def __init__(self, problems):
        self.problems = list(problems or [])
        TransportError.__init__(self, "; ".join(self.problems) or "refused")

    def __str__(self):
        return "\n".join(self.problems) or "refused"


def conductor_path():
    """`state_home()/conductor.json`, or `$GB_CONDUCTOR`/`$FABRIC_CONDUCTOR` when set (§16.22)."""
    explicit = os.environ.get("GB_CONDUCTOR") or os.environ.get("FABRIC_CONDUCTOR")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    return os.path.join(state_home(), CONDUCTOR_FILE)


def read_conductor(path=None):
    """The conductor's peer record, or `{}` when this machine has not been pointed at one.

    `{}` rather than an exception: a runner with no conductor is a runner that serves health
    and its own bus and runs nothing, which is exactly the state of a freshly installed machine
    before the operator has pointed it anywhere. That state must show up as a health field and a
    preflight line, not as a daemon that will not start.
    """
    try:
        with open(path or conductor_path(), "r", encoding="utf-8") as f:
            body = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return {}
    try:
        obj = json.loads(body)
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def conductor_problems(record):
    """Every problem with a conductor record, as human lines. `[]` means writable.

    Unknown keys are REFUSED rather than ignored. A record is five keys long and is typed by
    hand once per machine; a silently-dropped `hostname:` is a runner that pulls nothing and a
    support call that starts with "but I configured it". The refusal names the key it did not
    recognise and the ones it knows.

    An address that is an IP LITERAL is checked against the same boundary as our own bind, here
    and now, with no DNS lookup — because writing this file is the moment a public address
    becomes a standing instruction to send the bearer token there. A hostname is not resolved
    (that would be the network step §16.22 forbids); `peer_url` applies the boundary to every
    resolved address at fetch time, which is where the name finally means something.
    """
    if not isinstance(record, dict):
        return ["not a conductor record: %s (expected an object with keys %s)"
                % (type(record).__name__, ", ".join(CONDUCTOR_KEYS))]
    problems = []
    known = set(CONDUCTOR_KEYS) | set(CONDUCTOR_OPTIONAL_KEYS)
    for key in sorted(record):
        if key not in known:
            problems.append("unknown key %r: a conductor record carries %s (and optionally %s)"
                            % (key, ", ".join(CONDUCTOR_KEYS),
                               ", ".join(CONDUCTOR_OPTIONAL_KEYS)))

    name = record.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name.strip() if name else ""):
        problems.append("name must be a short machine name matching "
                        "^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ (it names the conductor in every "
                        "event and in `gb peers`)")

    url = record.get("url")
    host = record.get("host")
    has_url = isinstance(url, str) and url.strip()
    has_host = isinstance(host, str) and host.strip()
    if not has_url and not has_host:
        problems.append("host is required (or url): a record with no address is a runner that "
                        "pulls from nowhere")
    if url is not None and not has_url:
        problems.append("url must be a non-empty string like http://100.64.0.7:8787 when it "
                        "is present at all")
    if has_url:
        parts = urllib_parse.urlsplit(url.strip())
        if parts.scheme not in ("http", "https"):
            problems.append("url must be http:// or https://, got %r" % (url,))
        elif not parts.hostname:
            problems.append("url has no host: %r" % (url,))
        else:
            problems.extend(_literal_address_problems("url", parts.hostname))
    if has_host:
        problems.extend(_literal_address_problems("host", host.strip()))

    port = record.get("port")
    if port is not None:
        try:
            port_i = int(port)
        except (TypeError, ValueError):
            problems.append("port must be an integer 1..65535 (default %d)" % DEFAULT_PORT)
        else:
            if not (1 <= port_i <= 65535):
                problems.append("port %d is not in 1..65535" % port_i)

    token = record.get("token")
    if token is not None:
        if not isinstance(token, str) or not token.strip():
            # Shape only. The value is never echoed, not even to say what shape it had.
            problems.append("token must be a non-empty string when present at all")
        elif len(token.split()) != 1:
            problems.append("token must not contain whitespace (it is sent verbatim in an "
                            "Authorization header)")

    fingerprint = record.get("fingerprint")
    if fingerprint is not None:
        if not isinstance(fingerprint, str) or not _FP_RE.match(fingerprint.strip()):
            problems.append("fingerprint must look like 'SHA256:<base64>' as printed by "
                            "`gb identity` on the conductor (or be omitted)")
    return problems


def _literal_address_problems(key, hostname):
    """The boundary check for an address that is an IP literal. No DNS, ever.

    A name is left alone deliberately: resolving it here would be a network act (§16.22 says
    this is local configuration), and a name that resolves differently tomorrow would have been
    checked against the wrong thing anyway. `peer_url` checks every resolved address before it
    sends the token, which is the check that actually protects the secret.
    """
    ip = _parse_ip(hostname)
    if ip is None or is_allowed_bind(str(ip)):
        return []
    return ["%s %s is not loopback and not inside a declared trusted network (%s): the bearer "
            "token is a symmetric secret sent in cleartext, so pointing a runner at that "
            "address would hand it to the path (PROPOSALS §3.1)"
            % (key, hostname, trusted_networks_path())]


def normalize_conductor(record):
    """A validated record with its strings stripped and its port an int. Refuses otherwise.

    Normalizing on the way IN rather than on every read means the file on disk is the thing a
    human reads back, and `peer_url` receives exactly the types it expects without a second
    coercion nobody remembers to keep in step.
    """
    problems = conductor_problems(record)
    if problems:
        raise ConductorRefused(problems)
    out = {"name": str(record["name"]).strip()}
    for key in ("host", "url", "fingerprint", "token"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
    out["port"] = int(record.get("port") or DEFAULT_PORT)
    return out


def write_conductor(record, path=None):
    """Write the conductor's peer record, atomically, 0600. Returns the redacted summary.

    0600 because the record holds the bearer token — the same mode and the same reason as
    `token_path()`. Atomic because a half-written record read by a daemon two seconds later is
    a record with no token in it, and "unauthorized" is the least informative failure the
    fabric has.

    The return value is `conductor_summary`'s shape, so **nothing that calls this can print the
    token by accident**: the writer's only output is already redacted.
    """
    normalized = normalize_conductor(record)
    target = path or conductor_path()
    _write_private(target, json.dumps(normalized, sort_keys=True, ensure_ascii=False) + "\n",
                   mode=0o600)
    return conductor_summary(path=target)


def conductor_summary(record=None, path=None):
    """The record with the TOKEN REDUCED TO A BOOLEAN, plus the file's presence and mode.

    This is the only shape a CLI, a health payload or a preflight line may see. The token value
    exists inside this function's frame and nowhere else: it is turned into `has_token` and
    dropped, so no caller can leak what it never received. That is why preflight is allowed to
    consult this file at all, and `tests/test_preflight.py` plants a sentinel token in it and
    sweeps every rendered line to prove it.
    """
    target = path or conductor_path()
    rec = read_conductor(target) if record is None else record
    rec = rec if isinstance(rec, dict) else {}
    exists = os.path.exists(target)
    mode = -1
    try:
        mode = stat.S_IMODE(os.stat(target).st_mode)
    except OSError:
        pass
    try:
        port = int(rec.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        # A junk port is reported as the default here and named by `problems` below; a summary
        # that raises would take out the whole preflight over one bad character.
        port = DEFAULT_PORT
    token = rec.get("token")
    return {
        "path": target,
        "present": exists,
        "mode": ("%04o" % mode) if mode >= 0 else "",
        "name": str(rec.get("name") or ""),
        "host": str(rec.get("host") or ""),
        "url": str(rec.get("url") or ""),
        "port": port,
        "fingerprint": str(rec.get("fingerprint") or ""),
        "has_token": bool(isinstance(token, str) and token.strip()),
        "problems": conductor_problems(rec) if rec else [],
    }


# ----- fetch-by-cursor ------------------------------------------------------

def peer_url(peer):
    """A peer's `/api/bus` base URL from a peer dict, checked against the boundary.

    Accepted keys, in order: `url` (a full base like `http://100.64.0.7:8787`), else
    `host`/`addr`/`address` plus an optional `port`. CONTRACT §5.2 types `peer` as a dict but
    does not fix its keys — flagged in the W1-D report; this reader is permissive so wave 2
    can settle it without breaking callers.

    **The peer's address goes through the same guard as our own bind.** We are about to send
    a bearer token in cleartext; sending it to a globally-routable host hands the fabric's
    shared secret to whoever is on the path (PROPOSALS §3.1 — it is a symmetric secret with
    no runner-side authentication and no TLS). Loopback is allowed so a single-machine fabric
    and local tests work; a real peer is reached at its declared LAN address over the trusted
    LAN (§16.1).
    """
    if not isinstance(peer, dict):
        raise BindRefused("peer must be a dict describing one machine, got %r" % (type(peer),))
    url = (peer.get("url") or "").strip()
    if not url:
        host = (peer.get("host") or peer.get("addr") or peer.get("address") or "").strip()
        if not host:
            raise BindRefused(
                "peer %r has no url/host — nothing to fetch from" % (peer.get("name") or peer,))
        port = int(peer.get("port") or DEFAULT_PORT)
        ip = _parse_ip(host)
        shown = "[%s]" % ip if (ip is not None and ip.version == 6) else host
        url = "http://%s:%d" % (shown, port)

    parts = urllib_parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BindRefused("peer url must be http(s): %r" % (url,))
    hostname = parts.hostname or ""
    for addr in _resolve_peer_host(hostname):
        if not is_allowed_bind(addr):
            raise BindRefused(
                "refusing to send the bearer token to %s (%s): it is not loopback and not "
                "inside a declared trusted network (%s). The token is a symmetric shared "
                "secret sent in cleartext; a routable peer address means handing it to the "
                "path (PROPOSALS §3.1)." % (hostname, addr, trusted_networks_path()))
    return url.rstrip("/")


def _resolve_peer_host(hostname):
    """Addresses for a peer host. Literals are used as-is; names are resolved.

    A name that will not resolve raises `Unreachable`, not `BindRefused`: an unresolvable
    peer is an absence (the peer is offline, DNS is not answering yet), and absence is never a
    job failure.
    """
    if not hostname:
        raise BindRefused("peer url has no host")
    ip = _parse_ip(hostname)
    if ip is not None:
        return [str(ip)]
    try:
        infos = socket.getaddrinfo(hostname, None)
    except (socket.gaierror, OSError, UnicodeError) as exc:
        raise Unreachable("cannot resolve peer host %r: %s" % (hostname, exc))
    return _dedupe([info[4][0] for info in infos])


HEALTH_ROUTE = "/api/health"


def fetch_health(peer, timeout_s=10):
    """The parsed `/api/health` payload of a peer, as a dict. Authenticated GET, no side effects.

    This is the evidence CONTRACT §6 / §16.14 want a conductor to judge before it PLACES a job:
    a runner's own report of its agent-auth state (timestamps only, never a token). `dispatch`
    keeps placement pure and fetch-free, so the CLI calls this and injects the result as
    `place(health=...)` — the reason the auth gate can be about the machine that will run the
    job rather than the one doing the placing (the bug this closes: an unauthenticated runner
    accepted a claim because nothing measured its auth before placement).

    Same boundary and error split as `fetch_since`: the peer's address goes through `peer_url`
    (we refuse to send the bearer token to a routable host), `Unauthorized` on 401/403, and
    **`Unreachable` for every network condition — which the CALLER turns into a refusal, not a
    pass** (`health_for` returns None on a raised fetch, and `place` refuses on None: it may
    refuse a placement that would have worked, but it never approves auth nobody measured).
    """
    base_url = peer_url(peer)
    url = "%s%s" % (base_url, HEALTH_ROUTE)
    token = outbound_token(peer)
    if not token:
        raise Unauthorized(_NO_OUTBOUND)

    req = urllib_request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer %s" % token)
    req.add_header("Accept", "application/json")

    try:
        resp = _open_no_redirect(req, timeout_s)
    except urllib_error.HTTPError as exc:
        raise _http_error(exc, url)
    except urllib_error.URLError as exc:
        raise Unreachable("cannot reach %s: %s (not a job failure)" % (url, exc.reason))
    except (socket.timeout, OSError) as exc:
        raise Unreachable("cannot reach %s: %s (not a job failure)" % (url, exc))
    try:
        check_fingerprint(resp, peer, url)
    except WrongPeer:
        resp.close()
        raise

    try:
        try:
            raw = resp.read()
        except (socket.timeout, OSError) as exc:
            raise Unreachable("lost the connection to %s: %s (not a job failure)" % (url, exc))
    finally:
        try:
            resp.close()
        except OSError:
            pass

    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        # A 200 whose body is not JSON is a protocol mismatch, not an absence: a bare
        # TransportError so it is neither laundered into "unreachable" nor "unauthorized".
        raise TransportError("%s returned non-JSON health: %s" % (url, exc))
    if not isinstance(payload, dict):
        raise TransportError("%s health payload is not an object" % url)
    return payload


def fetch_since(peer, offset, timeout_s=30):
    """`(text, new_offset)` — an authenticated read-only fetch of a peer's bus by byte offset.

    `GET <peer>/api/bus?from=<offset>` with `Authorization: Bearer <token>`. A plain
    authenticated GET rather than SSE because a mirror *polls* and must survive long absences
    (a closed lid is a long absence, by design); the SSE route stays for live UI in wave 2.

    The return value mirrors `bus.read_from` **exactly**, deliberately: byte offsets and no
    second notion of position. In particular a half-written trailing line is left behind for
    the next call, because the far end's writer is appending while we read, and a mirror that
    consumed half a JSON line would write a corrupt line into the local bus forever.

    One sharp edge, from `bus.read_from`'s own docstring: it silently resets to 0 when the
    file has shrunk below the requested offset. If that happens on the far end, `offset +
    len(text)` would advance our cursor by the length of a *replay*. So the server may state
    the offset it actually served from in `X-Fabric-Bus-Offset` and we base the arithmetic on
    that; when the header is absent we trust our own `from=`. Detecting the shrink and
    stopping the mirror (`federation-reset`) belongs to federation (PROPOSALS §3.2), which
    also records the origin's size — not here.

    Raises `Unauthorized` when the far end rejects the token, and `Unreachable` for every
    network condition. **`Unreachable` is never a job failure** — the laptop sleeps and roams
    by design and the first proof requires the lid closed mid-run, so a runner that cannot
    reach the conductor keeps working and queues its results locally. They are distinct types
    precisely so no caller can treat an absence as a verdict.
    """
    base_url = peer_url(peer)
    try:
        start = max(0, int(offset))
    except (TypeError, ValueError):
        start = 0

    url = "%s%s?%s" % (base_url, BUS_ROUTE, urllib_parse.urlencode({"from": start}))
    token = outbound_token(peer)
    if not token:
        raise Unauthorized(_NO_OUTBOUND)

    req = urllib_request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer %s" % token)
    req.add_header("Accept", "application/x-ndjson")
    report = peer.get("_report") if isinstance(peer, dict) else None
    if report:
        # The runner's address report (`addresses.py`). Rides this request because it is the
        # one the runner already makes, outbound and token-authed, every poll. It travels in
        # the peer record, in and out (`_report` / `_report_result`), because §16.9 froze this
        # function's signature and return shape: other code is built against both.
        req.add_header(REPORT_HEADER, report)
    nonce = peer.get("_remote_send_nonce") if isinstance(peer, dict) else None
    if nonce:
        req.add_header(REMOTE_SEND_NONCE_HEADER, str(nonce))    # the runner's challenge: "prove remote send is on"

    try:
        resp = _open_no_redirect(req, timeout_s)
    except urllib_error.HTTPError as exc:
        raise _http_error(exc, url)
    except urllib_error.URLError as exc:
        raise Unreachable("cannot reach %s: %s (not a job failure)" % (url, exc.reason))
    except (socket.timeout, OSError) as exc:
        raise Unreachable("cannot reach %s: %s (not a job failure)" % (url, exc))
    try:
        check_fingerprint(resp, peer, url)
        _note_report_result(peer, resp)
        _note_remote_send(peer, resp)
    except WrongPeer:
        resp.close()
        raise

    try:
        try:
            raw = resp.read()
        except (socket.timeout, OSError) as exc:
            # The connection died mid-body: an absence, and we have no trustworthy offset.
            raise Unreachable("lost the connection to %s: %s (not a job failure)" % (url, exc))
        served = _served_offset(resp, start)
    finally:
        try:
            resp.close()
        except OSError:
            pass

    text = raw.decode("utf-8", "replace")
    if text and not text.endswith("\n"):
        cut = text.rfind("\n")
        text = text[:cut + 1] if cut >= 0 else ""
    return text, served + len(text.encode("utf-8"))


#: A runner's job-log route (CONTRACT §10.1), read by `gb shard` for a shard that ran elsewhere.
JOB_LOG_ROUTE = "/api/jobs/%s/log"
_JOB_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")


def fetch_job_log(peer, job_id, max_bytes=8 << 20, timeout_s=30):
    """The text of one job's log from the runner that ran it, read at most `max_bytes + 1` deep.

    `GET <peer>/api/jobs/<job_id>/log` with the same per-node bearer as `/api/bus`: an existing
    GET route, read-only. The job id is checked against the id shape before any URL is built.
    A log over the cap raises `Unreachable` rather than returning a truncated prefix, because a
    caller hunting for one line in it must not conclude the line is absent. Raises
    `Unauthorized` / `WrongPeer` / `Unreachable` exactly as `fetch_since` does.
    """
    if not _JOB_ID_RE.fullmatch(str(job_id or "")):   # fullmatch: `$` would pass a trailing newline (the security review N3)
        raise TransportError("not a job id: %r" % (job_id,))
    url = peer_url(peer) + JOB_LOG_ROUTE % job_id
    token = outbound_token(peer)
    if not token:
        raise Unauthorized(_NO_OUTBOUND)
    req = urllib_request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer %s" % token)
    try:
        resp = _open_no_redirect(req, timeout_s)
    except urllib_error.HTTPError as exc:
        raise _http_error(exc, url)
    except urllib_error.URLError as exc:
        raise Unreachable("cannot reach %s: %s" % (url, exc.reason))
    except (socket.timeout, OSError) as exc:
        raise Unreachable("cannot reach %s: %s" % (url, exc))
    try:
        check_fingerprint(resp, peer, url)
        raw = resp.read(max_bytes + 1)
    except (socket.timeout, OSError) as exc:
        raise Unreachable("lost the connection to %s: %s" % (url, exc))
    finally:
        try:
            resp.close()
        except OSError:
            pass
    if len(raw) > max_bytes:
        raise Unreachable("the log of %s is over %d bytes; not read" % (job_id, max_bytes))
    return raw.decode("utf-8", "replace")


#: The conductor's job-body route (DESIGN-job-queued-argv-cap-2026-11-27, CONTRACT §10.1).
JOB_BODY_ROUTE = "/api/job-bodies/"
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class BodyMissing(TransportError):
    """The conductor has no body under that sha for us (404). Never retried: the runner refuses."""


class BodyOverCap(TransportError):
    """The response was over the cap. Detected after reading at most cap+1 bytes."""


def fetch_job_body(peer, digest, max_bytes, timeout_s=30):
    """The raw bytes of one job body from the conductor, read at most `max_bytes + 1` deep.

    `GET <peer>/api/job-bodies/<digest>` with the same per-node bearer as `/api/bus`. The digest
    is checked (64 lowercase hex) before any URL is built. The cap is enforced on what is READ,
    in bounded chunks, never on `Content-Length` alone (a declared length over the cap is
    refused before reading; a lying one is caught by the read). Proves nothing about content:
    the runner verifies the sha and byte count (`spec.check_command_body`).

    Raises `BodyMissing` (404 — includes "not the assignee of a live job", which the route
    answers as 404 on purpose), `BodyOverCap`, `Unauthorized`, `Unreachable` or `TransportError`.
    """
    if not isinstance(digest, str) or not _DIGEST_RE.match(digest):
        raise ValueError("not a job-body sha256")
    base_url = peer_url(peer)
    url = "%s%s%s" % (base_url, JOB_BODY_ROUTE, digest)
    token = outbound_token(peer)
    if not token:
        raise Unauthorized(_NO_OUTBOUND)
    req = urllib_request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer %s" % token)
    req.add_header("Accept", "application/json")
    try:
        resp = _open_no_redirect(req, timeout_s)
    except urllib_error.HTTPError as exc:
        if getattr(exc, "code", 0) == 404:
            try:
                exc.close()
            except (AttributeError, OSError, KeyError):
                pass
            raise BodyMissing("%s: no such job body for this runner (404)" % url)
        raise _http_error(exc, url)
    except urllib_error.URLError as exc:
        raise Unreachable("cannot reach %s: %s (not a job failure)" % (url, exc.reason))
    except (socket.timeout, OSError) as exc:
        raise Unreachable("cannot reach %s: %s (not a job failure)" % (url, exc))
    try:
        check_fingerprint(resp, peer, url)
        declared = None
        try:
            declared = int((resp.headers or {}).get("Content-Length"))
        except (AttributeError, TypeError, ValueError):
            declared = None
        if declared is not None and declared > max_bytes:
            raise BodyOverCap("%s declares %d bytes, over the %d-byte cap"
                              % (url, declared, max_bytes))
        chunks = []
        remaining = max_bytes + 1
        while remaining > 0:
            try:
                block = resp.read(min(65536, remaining))
            except (socket.timeout, OSError) as exc:
                raise Unreachable("lost the connection to %s: %s (not a job failure)"
                                  % (url, exc))
            if not block:
                break
            chunks.append(block)
            remaining -= len(block)
        raw = b"".join(chunks)
        if len(raw) > max_bytes:
            raise BodyOverCap("%s sent more than the %d-byte cap" % (url, max_bytes))
        return raw
    finally:
        try:
            resp.close()
        except OSError:
            pass


def _note_remote_send(peer, resp):
    """Hand the conductor's remote-send state, and whether it named its fingerprint at all, back through the peer record (the
    same pattern as `_report_result`): `peer["_remote_send"]` ("on"/"off"/"" when unsaid), `peer["_fingerprint_stated"]`, and
    `peer["_remote_send_proof"]`, the signed answer to the nonce this fetch sent ("" when there is none)."""
    if not isinstance(peer, dict):
        return
    try:
        state = resp.headers.get(REMOTE_SEND_HEADER)
        stated = resp.headers.get(FINGERPRINT_HEADER)
        proof = resp.headers.get(REMOTE_SEND_PROOF_HEADER)
    except AttributeError:
        return
    peer["_remote_send"] = str(state or "").strip().lower()[:8]
    peer["_fingerprint_stated"] = bool(str(stated or "").strip())
    peer["_remote_send_proof"] = str(proof or "").strip()[:8193]     # unverified here: the runner checks it against its nonce


def fetch_remote_text(peer, rid, timeout_s=10):
    """The text of remote-send request `rid` from the conductor `peer`, or raise. Per-node credential ONLY (the legacy token
    is never sent here), and the answer must NAME the pinned fingerprint: a peer that says nothing about who it is gets
    nothing back (condition 2's "a missing fingerprint must refuse rather than pass")."""
    want = str((peer or {}).get("fingerprint") or "").strip()
    token = read_peer_cred(want) if want else ""
    if not want or not token:
        raise Unauthorized("no per-node credential for the conductor: remote-send text is never fetched with the legacy token")
    url = "%s%s%s" % (peer_url(peer), REMOTE_TEXT_ROUTE, urllib_parse.quote(rid, safe=""))
    req = urllib_request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer %s" % token)
    try:
        resp = _open_no_redirect(req, timeout_s)
    except urllib_error.HTTPError as exc:
        raise _http_error(exc, url)
    except (urllib_error.URLError, socket.timeout, OSError) as exc:
        raise Unreachable("cannot reach %s: %s" % (url, exc))
    try:
        check_fingerprint(resp, peer, url)       # the one check, fail-closed: no header or another fingerprint takes nothing
        raw = resp.read(70000)
    finally:
        resp.close()
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Unreachable("the conductor's answer for %s was not JSON" % rid)
    text = body.get("text") if isinstance(body, dict) and body.get("rid") == rid else None
    if not isinstance(text, str):
        raise Unreachable("the conductor's answer for %s carried no text" % rid)
    return text


def _note_report_result(peer, resp):
    """Hand the conductor's verdict on our address report back through the peer record.

    `peer` is the caller's own dict (the runner's conductor record), so the runner can read
    `peer["_report_result"]` after the fetch without `fetch_since` changing its return shape.
    """
    try:
        verdict = resp.headers.get(REPORT_RESULT_HEADER)
    except AttributeError:
        return
    if verdict is not None and isinstance(peer, dict):
        peer["_report_result"] = str(verdict)[:200]


def _served_offset(resp, asked):
    """The offset the response actually starts at. `asked` when the server does not say."""
    try:
        stated = resp.headers.get(OFFSET_HEADER)
    except AttributeError:
        stated = None
    if stated is None:
        return asked
    try:
        value = int(str(stated).strip())
    except (TypeError, ValueError):
        return asked
    return value if value >= 0 else asked


BusBytes = collections.namedtuple(
    "BusBytes", "data served_offset stated next_offset generation")
#: `generation` defaults to "" so every existing construction site and test fake stays
#: valid, and so "the peer said nothing" is the value a caller gets by default — the
#: fail-open posture stated on GENERATION_HEADER, expressed in the type.
BusBytes.__new__.__defaults__ = ("",)
BusBytes.__doc__ = """One fetched batch of a peer's bus, in RAW BYTES, with the far end's own
statement about where those bytes start kept SEPARATE from our guess at it.

  * `data` — the batch, **undecoded**, trimmed to the last complete line (`b""` when the
    batch is a single half-written line). Nothing in this tuple is text: `origin_offset` is a
    byte offset, and a decode with `errors="replace"` turns one invalid byte into a
    three-byte U+FFFD, which would shift every later offset in the batch. That is the same
    drift W1-A removed from `bus.read_from` on 2026-08-17, and the reason this variant exists
    (CONTRACT §16.9).
  * `served_offset` — the offset the batch's first byte has in the *origin's* file.
  * `stated` — **True only when the far end said so** in `X-Fabric-Bus-Offset`. When it is
    False, `served_offset` is nothing but the `from=` we asked for, echoed back. The whole
    point of carrying this flag is that `fetch_since` cannot express the difference, so a
    caller could not tell "the server confirmed my offset" from "the server said nothing" —
    and shrink detection has exactly one signal, which is the server stating an offset below
    our cursor (§16.3). Against a silent server a far-end truncation is undetectable, so
    federation refuses to mirror a peer whose batch arrives with `stated=False`.
  * `next_offset` — `served_offset + len(data)`, i.e. where to ask from next. Counted in
    bytes actually consumed, exactly as `bus.read_from` counts.
  * `generation` — the origin's identity for the bus FILE these bytes came from, or `""` when
    the peer did not state one. Unlike `stated`, an absent generation is **not** a refusal:
    it is what every peer older than this field looks like, so federation falls back to its
    size comparison. What it adds when present is the case size cannot see — a bus deleted,
    recreated and regrown past its old size between two polls, where nothing shrank and the
    new lines would otherwise be skipped as already-mirrored duplicates, silently.
"""


def fetch_bytes_since(peer, offset, timeout_s=30):
    """`BusBytes` — the byte-exact, header-honest sibling of `fetch_since` (CONTRACT §16.9).

    Same request, same errors, same trailing-line rule; three differences, all deliberate:

    1. The body is returned **as bytes**. `origin_offset` is a byte offset into the origin's
       file, so a mirror must count the bytes it received, not the length of a decoded copy
       of them.
    2. It reports **whether** the far end stated its offset, not merely what the offset is.
    3. The half-written trailing line is trimmed **in raw bytes** — `raw.rfind(b"\\n")` — which
       is `bus.read_from`'s corrected convention (2026-08-17), so a cursor built from
       `next_offset` lands on a real byte boundary of the origin's file and can never be
       pushed past EOF by a re-encode.

    `fetch_since` is left exactly as it was, byte for byte: §16.9 rules this a fix **by
    addition**, because other code is already built against the `(text, new_offset)` shape and
    a signature change would break a builder mid-flight. That is why the request below is
    written out again here instead of being factored out of `fetch_since`.

    A header that is present but not a non-negative integer counts as **not stated**: a peer
    whose statement cannot be read has not made one, and the safe direction on the one signal
    that detects silent data loss is to fail closed.
    """
    base_url = peer_url(peer)
    try:
        start = max(0, int(offset))
    except (TypeError, ValueError):
        start = 0

    url = "%s%s?%s" % (base_url, BUS_ROUTE, urllib_parse.urlencode({"from": start}))
    token = outbound_token(peer)
    if not token:
        raise Unauthorized(_NO_OUTBOUND)

    req = urllib_request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer %s" % token)
    req.add_header("Accept", "application/x-ndjson")

    try:
        resp = _open_no_redirect(req, timeout_s)
    except urllib_error.HTTPError as exc:
        raise _http_error(exc, url)
    except urllib_error.URLError as exc:
        raise Unreachable("cannot reach %s: %s (not a job failure)" % (url, exc.reason))
    except (socket.timeout, OSError) as exc:
        raise Unreachable("cannot reach %s: %s (not a job failure)" % (url, exc))
    try:
        check_fingerprint(resp, peer, url)
    except WrongPeer:
        resp.close()
        raise


    try:
        try:
            raw = resp.read()
        except (socket.timeout, OSError) as exc:
            # The connection died mid-body: an absence, and we have no trustworthy offset.
            raise Unreachable("lost the connection to %s: %s (not a job failure)" % (url, exc))
        served, stated = _stated_offset(resp, start)
    finally:
        try:
            resp.close()
        except OSError:
            pass

    if not isinstance(raw, bytes):                 # a paranoid reader; urllib returns bytes
        raw = bytes(raw or b"")
    cut = raw.rfind(b"\n")
    data = raw[:cut + 1] if cut >= 0 else b""
    return BusBytes(data, served, stated, served + len(data),
                    _stated_generation(resp))


def _stated_generation(resp):
    """The origin's bus generation, or `""` when it did not state one.

    Deliberately total: any absence, any shape we do not recognise, and any header a proxy
    mangled all collapse to `""`, which federation reads as "no generation information" and
    handles by falling back to the size check. A malformed generation must never be treated as
    a CHANGED generation — that would stop a healthy mirror over a bad proxy, and a false
    rotation alarm is as damaging as a missed real one.
    """
    try:
        value = resp.headers.get(GENERATION_HEADER)
    except AttributeError:
        return ""
    if value is None:
        return ""
    value = str(value).strip()
    # Hex only, bounded: the value this fleet mints is `bus.GENERATION_BYTES` hex bytes. A
    # value outside that shape is not ours and is treated as no information rather than as a
    # difference.
    if not value or len(value) > 128:
        return ""
    stripped = value.lower()
    if any(ch not in "0123456789abcdef" for ch in stripped):
        return ""
    return stripped


def _stated_offset(resp, asked):
    """`(offset, stated)` — the far end's own claim about the first byte, and whether it made one.

    `_served_offset` collapses "the server agreed with me" and "the server said nothing" into
    the same integer, which is precisely the hole §16.9 closes. This one keeps them apart and
    is deliberately additive: `fetch_since` still uses `_served_offset` unchanged.
    """
    try:
        stated = resp.headers.get(OFFSET_HEADER)
    except AttributeError:
        stated = None
    if stated is None:
        return asked, False
    try:
        value = int(str(stated).strip())
    except (TypeError, ValueError):
        return asked, False
    if value < 0:
        return asked, False
    return value, True


#: TESTS ONLY: a stand-in for the network, `(req, timeout=...) -> response`. None in production, where
#: every bearer call opens through the no-redirect opener whatever else has wrapped `urlopen` (the reviewer n3:
#: the earlier seam compared `urlopen` with the stdlib one and failed OPEN when anything wrapped it).
_test_open = None


class _NoRedirect(urllib_request.HTTPRedirectHandler):
    """Never follow a 3xx. urllib replays every header, `Authorization` included, to wherever the
    `Location` points, and that target never passes `peer_url`'s trusted-network guard: a machine
    that inherited a runner's LAN address could forward its bearer to any host (the security review R1 on gb shard,
    2026-12-06). Unfollowed, a 3xx is an HTTPError, which `_http_error` reports as a protocol mismatch."""

    def redirect_request(self, *args, **kwargs):
        return None


def _open_no_redirect(req, timeout_s):
    """Open `req` for every call that carries a bearer, with redirects refused. Only `_test_open`, set by a
    test, replaces the network; `urllib_request.urlopen` is never consulted, wrapped or not."""
    if _test_open is not None:
        return _test_open(req, timeout=timeout_s)
    return urllib_request.build_opener(urllib_request.ProxyHandler({}), _NoRedirect).open(req, timeout=timeout_s)


def _http_error(exc, url):
    """Map an HTTP status onto this module's two-way split, and say why for each case.

    401/403 are the far end *deciding*: `Unauthorized`, which the operator must see — a removed line
    in `admitted-peers` or a token that does not match.

    THE OLD VERSION OF THIS SENTENCE SAID "neither of which retrying fixes", and the message
    below said so to the operator. That is right about the usual cause and wrong about the one
    that actually happened: on 2026-09-26 a token rotation produced a 401 in the same second
    the file was rewritten, and the same URL returned 200 on the next probe. A *rotation window*
    is a legitimate, self-healing reason for a 401, so the promise has moved out of this
    sentence and into a bounded retry — `federation.REFUSED_RETRY_LIMIT` — which is the only
    place that can honestly tell the difference, because only a caller counting consecutive
    refusals knows whether this one is the first or the fourth. A single exception, raised once,
    cannot know that and must not claim to.

    408/429/5xx are indistinguishable from an absence by anything we can observe from here (a
    proxy's 502 and a sleeping laptop look identical), and the correct behaviour for both is
    the same: keep working, retry later. So they are `Unreachable`, which by contract is never
    a job failure.

    Anything else (a 404 on `/api/bus`, a 400) is a protocol mismatch — a real bug in a
    version pairing — and must not be laundered into either bucket, so it stays a bare
    `TransportError`.
    """
    code = getattr(exc, "code", 0)
    try:
        exc.close()      # an HTTPError IS a response; leaving it open leaks a socket
    except (AttributeError, OSError, KeyError):
        # KeyError is not defensive padding, it is PYTHON 3.8. An `HTTPError` built with no
        # file object — which is what any caller raising one by hand produces, including every
        # test in `tests/test_transport.py` — reaches `tempfile.__getattr__` on close and dies
        # on `self.__dict__['file']`:
        #
        #     File ".../python3.8/tempfile.py", line 467, in __getattr__
        #       file = self.__dict__['file']
        #   KeyError: 'file'
        #
        # 3.12 and 3.14 close it without complaint, so this was invisible on every developer
        # machine and failed only on CI's 3.8 leg — the interpreter this project DECLARES as
        # its floor. The close is best-effort by intent; it is now best-effort in fact.
        pass
    if code in (401, 403):
        return Unauthorized(
            "%s refused our credentials (HTTP %s). Either this machine's fingerprint is not "
            "in the peer's admitted-peers file, or the token does not match — or a token is "
            "being rotated right now on one of the two machines, which looks identical for a "
            "few seconds." % (url, code))
    if code in (408, 429) or 500 <= code <= 599:
        return Unreachable(
            "%s is not answering usefully (HTTP %s): treated as an absence, not a job "
            "failure" % (url, code))
    return TransportError("%s returned HTTP %s" % (url, code))
