"""Galaxy Brain — the layer that lets agents run on whichever machine fits the work.

Three layers, per README.md: a runner per machine (substrate), a job queue on the existing
bus (fabric), and the conductor above both (control plane, unchanged and deliberately
centralized). This package is the middle two.

Standard library only, Python 3.8 compatible. the oldest runner measured runs 3.8.10 and has no node and no
pip environment worth depending on; the cockpit's own daemon is one stdlib file for the same
reason. `from __future__ import annotations` at the top of every module keeps annotations
lazy so 3.9+ syntax cannot creep in through a type hint.
"""
from __future__ import annotations

import os

#: The release this source was cut from, used only when no VERSION file can be found. The root
#: `VERSION` file is the one source of truth for all three layers (tools/release.py); this
#: literal is a fallback for a copy with no VERSION beside it, and `release.py versions` fails
#: CI when it disagrees with VERSION.
_VERSION_FALLBACK = "0.1.0"


def _read_version():
    """VERSION, from the installed package first and the monorepo root second.

    `install/install.sh` stamps the root VERSION into the installed `galaxybrain/VERSION`. In a
    checkout the package sits at `<root>/galaxy-brain/galaxybrain`, so the root is two levels
    up; that candidate is taken only when the parent really is `galaxy-brain`, so an installed
    tree never picks up an unrelated `lib/VERSION`.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [os.path.join(here, "VERSION")]
    parent = os.path.dirname(here)
    if os.path.basename(parent) == "galaxy-brain":
        candidates.append(os.path.join(os.path.dirname(parent), "VERSION"))
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                value = fh.read().strip()
        except OSError:
            continue
        if value:
            return value
    return _VERSION_FALLBACK


__version__ = _read_version()

# The operator's machines, phase 1. The AUTHORITATIVE inventory is the `runners` file (D-20);
# this is only the default name for the local machine when nothing else says otherwise.
DEFAULT_STATE = "~/.fabric"


def state_home():
    """Galaxy Brain's own state directory.

    Deliberately not `~/.cockpit`: a runner machine has no cockpit, and this package must
    install on a box that has never heard of the conductor. The bus is the one thing that
    joins them, and it resolves separately (bus.bus_path) precisely so job events can land
    in the cockpit's existing bus where one exists.

    `GB_STATE` takes precedence; `FABRIC_STATE` is accepted as a fallback so nothing already
    exporting it breaks across the rename. The default path itself (`~/.fabric`) is untouched
    — that is live state on every deployed machine, and migrating it is a separate act.
    """
    return os.path.abspath(os.path.expanduser(
        os.environ.get("GB_STATE") or os.environ.get("FABRIC_STATE") or DEFAULT_STATE))


# Both spellings of both variables, newest first. `state_home()` and `bus.bus_path()` read
# `GB_*` FIRST and fall back to `FABRIC_*`, so a redirect that sets only the legacy pair is
# silently overridden by whichever `GB_*` the caller already exported — and README tells the
# reader to export exactly those. Measured 2026-08-25: `gb selftest` set only `FABRIC_*`, so
# with `GB_STATE`/`GB_BUS` in the environment its temp dir was ignored, three assertions
# failed, and its `job-queued`/`job-unassigned`/`job-cancel-requested` events were appended
# to the caller's real bus — which is append-only, so they cannot be taken back. That is the
# same footgun already recorded in `bus.bus_path()` (9 phantom runner events, 2026-08-21),
# reached the other way round. Redirecting through here keeps the two lists from drifting
# apart again: the rule lives next to the resolver that defines it.
_STATE_VARS = ("GB_STATE", "FABRIC_STATE")
_BUS_VARS = ("GB_BUS", "FABRIC_BUS")


def redirect_state(tmp, bus_path=None):
    """Point *every* state/bus variable at `tmp`, returning the prior values to restore.

    For self-tests and any other in-process sandbox: setting one spelling is not enough,
    because the other takes precedence over it. Restore with `restore_env(saved)` in a
    `finally` — the redirect is process-global.
    """
    saved = dict((key, os.environ.get(key)) for key in _STATE_VARS + _BUS_VARS)
    bus_path = bus_path or os.path.join(tmp, "events.jsonl")
    for key in _STATE_VARS:
        os.environ[key] = tmp
    for key in _BUS_VARS:
        os.environ[key] = bus_path
    return saved


def restore_env(saved):
    """Put back what `redirect_state()` displaced, unsetting what was unset."""
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def ensure_dir(path, mode=0o700):
    """mkdir -p with a private mode. Returns the path so callers can inline it.

    0700 by default because nearly everything under state_home() is either an identity, a
    credential, or a job's output — and on host-a the runner user shares a box with
    unrelated media workloads.
    """
    try:
        os.makedirs(path, mode=mode, exist_ok=True)
    except OSError:
        pass
    return path


# ----- path computation vs. path creation, kept apart on purpose -------------
#
# CONTRACT §16.27: these four helpers used to be `ensure_dir(join(...))`, so *computing* a
# path wrote to disk and every reader — `GET /api/health`, `/api/jobs`, `gb jobs`,
# `gb sessions` — created `~/.fabric` just by being asked a question. That is wrong for
# three reasons worth naming, because "it's only an empty directory" is how it survived a
# whole wave: a read that mutates cannot be trusted on a machine you are diagnosing; the
# directory's existence stops being evidence, so "is this host provisioned yet?" becomes
# unanswerable; and `preflight.run()` promises in its own docstring not to mutate state,
# a promise the helpers quietly broke underneath it.
#
# So: the plain name computes, the `ensure_` name creates. Every genuine write site calls
# the `ensure_` variant (or an `ensure_dir()` on the file's own parent, which several
# atomic writers already did — `bus.append`, `bus.write_cursor`, `proc.spawn_to_file`,
# `runner.write_json_private`, `transport._write_private`). A reader calls neither and
# tolerates the absence: `os.listdir` on a directory that is not there raises OSError, and
# every scan in this package already treats that as "no records", which is the true answer.


def jobs_dir():
    """`state_home()/jobs` — computed, never created. See §16.27 above."""
    return os.path.join(state_home(), "jobs")


def ensure_jobs_dir():
    """`jobs_dir()`, created 0700. For write sites only (`claim`, `write_done`, the log)."""
    return ensure_dir(jobs_dir())


def peer_dir():
    """`state_home()/peer` — computed, never created. See §16.27 above."""
    return os.path.join(state_home(), "peer")


def ensure_peer_dir():
    """`peer_dir()`, created 0700. For `transport.ensure_identity()` only."""
    return ensure_dir(peer_dir())


def federation_dir():
    """`state_home()/federation` — computed, never created. See §16.27 above."""
    return os.path.join(state_home(), "federation")


def ensure_federation_dir():
    """`federation_dir()`, created 0700. For the mirror's cursor writes."""
    return ensure_dir(federation_dir())


def peers_dir():
    """`state_home()/peers` — computed, never created. See §16.27 above."""
    return os.path.join(state_home(), "peers")


def ensure_peers_dir():
    """`peers_dir()`, created 0700. For the runner's own cursor writes."""
    return ensure_dir(peers_dir())
