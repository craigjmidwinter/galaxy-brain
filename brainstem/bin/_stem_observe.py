"""_stem_observe — steward observability v1: the value model, the adapter
allowlist, and the five native adapters.

The plan is docs/history/2026-09-26-observability-v1.md. THE CONTRACT is what
ships here: the JSON Schema schema/steward-observability.v1.json (the
envelope and every measurement), the value model below (a measurement's
status is one of seven states, and a value appears only under fresh or
stale), adapter registration through the allowlist below (a manifest is
admitted only when it passes its closed schema and names one of
IMPLEMENTATIONS, so nothing unreviewed runs), and acceptance as `stem-steward --selftest`. "Steward" is one way to
name a supervising session; nothing here depends on the word. `stem-steward`
is the CLI over this, and
its `--selftest` is where this module is tested — run-tests.sh does not run
`bin/*.py` files.

A PROJECTION, NOT A STORE. Every call recomputes from the stores that already
own the facts: the bus, the board log, the plan files, katra, and stemd's
in-memory fleet. Nothing here writes a file, so there is no copy to drift and
a restart or rebuild is a recompute (acceptance check 11 holds by
construction, and `--selftest` proves the state home is byte-for-byte
unchanged by a collection).

ZERO MEANS THE SOURCE MEASURED ZERO. The contract's sharpest rule, and the one
this codebase's existing readers break: `_stem.board_lines()` and
`_stem.open_asks()` catch OSError and return [], so a board the collector may
not read and a board nobody ever pinned to are the same empty list (plan,
conflict 6). Each adapter here therefore opens its own files and keeps the
three failures apart:

    missing file, state home exists   measured zero — the stores are created by
                                      their first write, so absence is "nothing
                                      yet", exactly as the readers above assume
    PermissionError                   unauthorised — the collector lacks access
    any other OSError                 unavailable — could not be evaluated

and only the pure folds (`fold_asks`, `fold_board`, `open_board`) are reused,
because they are the definitions and a second implementation of them would be
the katra_hub lesson again.

THE STATUS NAMES ARE SHARED WITH stem-memory. `unavailable`, `unauthorised`
and `invalid` mean the same thing there (a scope that could not be searched,
may not be searched, or failed its schema) and the selftest reads that file's
constants to keep it so. Memory has `searched` where this has `fresh`/`stale`
because a memory search has no freshness budget; the contract's six are used
here verbatim.

COUNTS AND ENUMS ONLY. No adapter emits a path, pane text, prompt, question or
title — a scope is a session or project NAME and a `source_ref` is a store name
and a byte offset. Exception messages are never copied into an explanation,
because an OSError's message is where a filesystem path would leak from; only
the exception's class name is.
"""
# STEWARD IDENTITY, STATED WHERE THE CAPABILITY LIVES (a reviewer's condition on
# [ask:20260926-02b187], 2026-09-28): it is SELF-ATTESTED on loopback and the CLI.
# On a single-user host it decides what a caller is SHOWN and is not a security
# boundary; over the LAN a per-steward token is real authentication. grants.json
# is the operator's hand only, and there is no grant command ([ask:20260926-4a19b2]).
# Every surface that introduces steward identity (step 3's code, its --help,
# docs/OBSERVABILITY.md at step 9) repeats this, not only the decision file.
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402

SCHEMA_VERSION = "steward-observability/v1"
KIND = "view"
SCHEMA_FILE = "steward-observability.v1.json"
SOURCE_OWNER = "brainstem"
MAINTAINER = "brainstem"

FRESH, STALE, UNKNOWN = "fresh", "stale", "unknown"
UNAVAILABLE, UNAUTHORISED, INVALID = "unavailable", "unauthorised", "invalid"
STATUSES = (FRESH, STALE, UNKNOWN, UNAVAILABLE, UNAUTHORISED, INVALID)
# The only two states in which `value` is a reading. Everything else is null
# and carries `missing`, which is how measured zero (fresh, 0) stays apart
# from the other five without a flag that could disagree with `status`.
VALUED = (FRESH, STALE)

# Fields that say WHEN rather than WHAT. The revision is computed without them
# so the same facts give the same ETag in any process at any moment; a value
# that is itself an age (survey_age_seconds, oldest_open_age_seconds) is a fact
# and IS in the revision, so it moves the ETag when it moves.
WHEN_KEYS = frozenset(("generated_at", "collected_at", "source_observed_at",
                       "age_seconds", "clock_skew_seconds", "revision"))

SLUG_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


def schema_file():
    """schema/ beside bin/, through the symlink ~/.local/bin holds."""
    here = os.path.dirname(os.path.realpath(__file__))
    return os.path.join(os.path.dirname(here), "schema", SCHEMA_FILE)


_SCHEMA = None


def load_schema():
    global _SCHEMA
    if _SCHEMA is None:
        with open(schema_file(), encoding="utf-8") as f:
            _SCHEMA = json.load(f)
    return _SCHEMA


def rfc3339(epoch):
    """UTC, millisecond precision, or None. Never clamped: a source time in the
    future is written as the source wrote it."""
    if epoch is None:
        return None
    ms = int(round(float(epoch) * 1000))
    secs, ms = divmod(ms, 1000)
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(secs)) + ".%03dZ" % ms


def name_of(raw):
    """A session or project name made safe for a `scope`. Never a path."""
    out = _UNSAFE.sub("-", os.path.basename(str(raw)))[:64].strip(".-") or "unnamed"
    return out


# ----- a small validator ------------------------------------------------------
#
# STDLIB ONLY, so no jsonschema. This implements exactly the keywords the v1
# schema uses and nothing else, and `supported_keywords_only()` walks the schema
# to prove it: a keyword this does not implement would otherwise be ignored in
# silence, which is a validator that says yes to things it never checked.

SUPPORTED = frozenset((
    "$schema", "$id", "$ref", "$defs", "title", "description",
    "type", "enum", "const", "required", "properties", "additionalProperties",
    "items", "minItems", "maxItems", "minimum", "maximum", "minLength",
    "maxLength", "pattern", "anyOf", "allOf", "oneOf", "not", "if", "then",
    "else"))
# Keywords whose value is a map of NAMES to schemas rather than a schema.
_NAMED = ("properties", "$defs")


def _is(t, v):
    if t == "null":
        return v is None
    if t == "boolean":
        return isinstance(v, bool)
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "string":
        return isinstance(v, str)
    if t == "array":
        return isinstance(v, list)
    if t == "object":
        return isinstance(v, dict)
    raise ValueError("unknown type %r" % t)


def _resolve(ref, root):
    if not ref.startswith("#/"):
        raise ValueError("only local $ref is supported: %r" % ref)
    node = root
    for part in ref[2:].split("/"):
        node = node[part]
    return node


def validate(instance, schema=None, root=None, path="$"):
    """Errors as a list of 'path: why' strings; [] means valid."""
    if schema is None:
        schema = load_schema()
    root = root if root is not None else schema
    if schema is True or schema == {}:
        return []
    if schema is False:
        return ["%s: nothing is allowed here" % path]
    errs = []
    if "$ref" in schema:
        errs += validate(instance, _resolve(schema["$ref"], root), root, path)
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is(t, instance) for t in types):
            return errs + ["%s: expected %s" % (path, "|".join(types))]
    if "enum" in schema and instance not in schema["enum"]:
        errs.append("%s: %r is not one of %s" % (path, instance, schema["enum"]))
    if "const" in schema and instance != schema["const"]:
        errs.append("%s: must be %r" % (path, schema["const"]))
    if _is("number", instance):
        if "minimum" in schema and instance < schema["minimum"]:
            errs.append("%s: below %s" % (path, schema["minimum"]))
        if "maximum" in schema and instance > schema["maximum"]:
            errs.append("%s: above %s" % (path, schema["maximum"]))
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errs.append("%s: shorter than %d" % (path, schema["minLength"]))
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errs.append("%s: longer than %d" % (path, schema["maxLength"]))
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errs.append("%s: does not match %s" % (path, schema["pattern"]))
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errs.append("%s: fewer than %d items" % (path, schema["minItems"]))
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errs.append("%s: more than %d items" % (path, schema["maxItems"]))
        if "items" in schema:
            for i, item in enumerate(instance):
                errs += validate(item, schema["items"], root, "%s[%d]" % (path, i))
    if isinstance(instance, dict):
        for k in schema.get("required", ()):
            if k not in instance:
                errs.append("%s: missing required %r" % (path, k))
        props = schema.get("properties", {})
        for k, v in instance.items():
            if k in props:
                errs += validate(v, props[k], root, "%s.%s" % (path, k))
            elif "additionalProperties" in schema:
                ap = schema["additionalProperties"]
                if ap is False:
                    errs.append("%s: unexpected key %r" % (path, k))
                elif isinstance(ap, dict):
                    errs += validate(v, ap, root, "%s.%s" % (path, k))
    for sub in schema.get("allOf", ()):
        errs += validate(instance, sub, root, path)
    if "anyOf" in schema and not any(
            not validate(instance, s, root, path) for s in schema["anyOf"]):
        errs.append("%s: matches none of anyOf" % path)
    if "oneOf" in schema and sum(
            1 for s in schema["oneOf"] if not validate(instance, s, root, path)) != 1:
        errs.append("%s: must match exactly one of oneOf" % path)
    if "not" in schema and not validate(instance, schema["not"], root, path):
        errs.append("%s: matches a schema it must not" % path)
    if "if" in schema:
        if not validate(instance, schema["if"], root, path):
            if "then" in schema:
                errs += validate(instance, schema["then"], root, path)
        elif "else" in schema:
            errs += validate(instance, schema["else"], root, path)
    return errs


def keywords_used(schema=None):
    """Every keyword the schema uses, for the supported-keywords check."""
    schema = load_schema() if schema is None else schema
    seen = set()

    def walk(node, named=False):
        if isinstance(node, dict):
            for k, v in node.items():
                if named:
                    walk(v)
                    continue
                seen.add(k)
                if k in _NAMED:
                    walk(v, named=True)
                elif k in ("enum", "const", "required"):
                    continue
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(schema)
    return seen


def schema_def(name):
    return {"$ref": "#/$defs/%s" % name}


def validate_def(instance, name):
    return validate(instance, schema_def(name), load_schema())


# ----- the value model --------------------------------------------------------


def freshness(source_observed_at, collected_at, stale_after):
    """(freshness, clock_skew_seconds, clock_skew_reason).

    A SOURCE TIME AHEAD OF THE COLLECTOR IS `unknown`, NEVER FRESH. The naive
    age is negative, and a negative age is inside every budget — so without
    this branch a source whose clock runs fast reads as the freshest thing on
    the page (acceptance check 4). The skew is kept as a positive number and
    the source's timestamp is left exactly as it wrote it."""
    base = {"state": UNKNOWN, "age_seconds": None,
            "stale_after_seconds": stale_after, "reason": None}
    if source_observed_at is None:
        return dict(base, reason="no_source_time"), None, None
    skew = float(source_observed_at) - float(collected_at)
    if skew > 0:
        return (dict(base, reason="clock_skew"), round(skew, 3),
                "the source's clock is %.3fs ahead of the collector's; "
                "age is not computed from a future time" % skew)
    age = round(float(collected_at) - float(source_observed_at), 3)
    if stale_after is None:
        return dict(base, age_seconds=age, reason="no_budget"), None, None
    if age <= stale_after:
        return dict(base, state=FRESH, age_seconds=age), None, None
    return dict(base, state=STALE, age_seconds=age, reason="over_budget"), None, None


def missing(reason, explanation):
    return {"reason": reason, "explanation": explanation}


def measurement(metric_id, scope, unit, value=None, status=None, missing_=None,
                provenance=None):
    """One measurement record. `status` None means "a reading" and is filled
    in by `snapshot()` from the snapshot's freshness, so an adapter cannot
    label its own reading fresh."""
    m = {"metric_id": metric_id, "scope": scope, "value": value, "unit": unit,
         "status": status, "missing": missing_}
    if provenance:
        m["provenance"] = provenance
    return m


def reading(metric_id, scope, unit, value, provenance=None):
    return measurement(metric_id, scope, unit, value=value, provenance=provenance)


def failed(metric_id, scope, unit, status, reason, explanation):
    assert status not in VALUED
    return measurement(metric_id, scope, unit, status=status,
                       missing_=missing(reason, explanation))


class Failure(Exception):
    """An adapter-level failure: the whole source, not one measurement."""

    def __init__(self, status, reason, explanation):
        Exception.__init__(self, reason)
        self.status, self.reason, self.explanation = status, reason, explanation


def _default_scope(metric):
    dims = metric.get("dimensions") or ["fleet"]
    return "board" if dims[0] == "board" else "fleet"


def snapshot(manifest, source_ref, source_observed_at, collected_at,
             measurements=None, failure=None, steward_id=None):
    """A contract section 3 snapshot, finished.

    A reading takes the snapshot's freshness as its status: fresh or stale
    keeps the value; anything else nulls it and names why. An adapter-level
    failure still lists every declared metric, each null with the reason, so a
    steward asking for a metric learns what happened to IT rather than
    finding it absent."""
    stale_after = manifest["collection"]["stale_after_seconds"]
    if failure is not None:
        fr = {"state": failure.status, "age_seconds": None,
              "stale_after_seconds": stale_after, "reason": failure.reason}
        skew = skew_reason = None
        miss = missing(failure.reason, failure.explanation)
        rows = [failed(m["metric_id"], _default_scope(m), m["unit"],
                       failure.status, failure.reason, failure.explanation)
                for m in manifest["metrics"]]
    else:
        fr, skew, skew_reason = freshness(source_observed_at, collected_at, stale_after)
        miss = None
        rows = []
        for m in measurements or []:
            m = dict(m)
            if m["status"] is None:
                if fr["state"] in VALUED:
                    m["status"] = fr["state"]
                else:
                    m["status"], m["value"] = fr["state"], None
                    m["missing"] = missing(fr["reason"], skew_reason or
                                           "recency cannot be established: %s"
                                           % fr["reason"])
            rows.append(m)
        if fr["state"] not in VALUED:
            miss = missing(fr["reason"], skew_reason or
                           "recency cannot be established: %s" % fr["reason"])
        if not rows and miss is None:
            miss = missing("no_measurements", "the adapter returned no measurements")
    return {"schema_version": SCHEMA_VERSION, "steward_id": steward_id,
            "adapter_id": manifest["adapter_id"],
            "adapter_version": manifest["version"],
            "source_owner": manifest["source_owner"], "source_ref": source_ref,
            "source_observed_at": rfc3339(source_observed_at),
            "collected_at": rfc3339(collected_at),
            "clock_skew_seconds": skew, "clock_skew_reason": skew_reason,
            "freshness": fr, "classification": manifest["classification"],
            "measurements": rows, "missing": miss}


def _strip_when(node):
    if isinstance(node, dict):
        return {k: _strip_when(v) for k, v in node.items() if k not in WHEN_KEYS}
    if isinstance(node, list):
        return [_strip_when(v) for v in node]
    return node


def revision(envelope):
    """sha256 over the canonical envelope minus its WHEN fields — the ETag."""
    body = json.dumps(_strip_when(envelope), sort_keys=True,
                      separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# ----- collection context -----------------------------------------------------


class Ctx(object):
    """Everything an adapter reads that is not a state-home file, injectable so
    the selftest never reaches a live daemon or a real katra. The state home
    itself is NOT injectable: it is `_stem.state_home()`, the one every other
    program reads, so the adapters and the stores cannot disagree about which
    home is meant."""

    def __init__(self, at=None, fleet_request=None, katra_registry=None,
                 katra_check=None, katra_exe=None, implementations=None):
        self.at = at
        self.fleet_request = fleet_request or request_fleet
        self.katra_registry = (katra_registry if katra_registry is not None
                               else os.path.expanduser(C.KATRA_REGISTRY))
        self.katra_check = katra_check or C.katra_check
        self.katra_exe = katra_exe if katra_exe is not None else (shutil.which("katra") or "")
        self.implementations = implementations

    def clock(self):
        return float(self.at) if self.at is not None else time.time()

    @property
    def home(self):
        return C.state_home()


def _home_or_fail(ctx):
    if not os.path.isdir(ctx.home):
        raise Failure(UNAVAILABLE, "no_state_home",
                      "Brainstem's state home does not exist, so no store in it "
                      "can be read; nothing has been installed or written")


def _os_failure(e, what):
    if isinstance(e, PermissionError):
        return Failure(UNAUTHORISED, "permission_denied",
                       "the collector may not read %s" % what)
    return Failure(UNAVAILABLE, "read_error",
                   "%s could not be read (%s)" % (what, e.__class__.__name__))


def read_store(ctx, name):
    """(lines, nbytes) of an append-only store in the state home.

    Missing is ([], 0) — measured zero — and only because `_home_or_fail` has
    already established the home exists. Every other OSError is a Failure."""
    _home_or_fail(ctx)
    try:
        with open(os.path.join(ctx.home, name), "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return [], 0
    except OSError as e:
        raise _os_failure(e, name)
    return C.split_bus(raw.decode("utf-8", errors="replace"), keepends=True), len(raw)


def _no_record_parses(lines, probe=50):
    """True when a non-empty log has no JSON object in its first `probe`
    non-blank lines: the store answered, and what it said is not the store.
    One bad line in an append-only log is a torn write, not an invalid store,
    and the folds already skip it."""
    seen = 0
    for line in lines:
        if not line.strip():
            continue
        seen += 1
        if C.parse_event(line) is not None:
            return False
        if seen >= probe:
            break
    return seen > 0


# ----- the five native adapters ----------------------------------------------

PANE_CLASSES = ("working", "prompt-idle", "dialog", "unknown", "dead",
                "stalled", "never-started")
FLEET_STALE_AFTER = 30.0    # stemd surveys every 2s (SURVEY_EVERY); 15 missed
                            # passes is a survey that has stopped, not a slow one


def request_fleet(timeout=4.0):
    """stemd's `fleet` reply, or a typed exception.

    ITS OWN CLIENT, not `_stem.daemon()`, for the same reason the file readers
    are separate: `daemon()` turns every OSError into a reason string, so a
    socket the collector may not open (EACCES) and a daemon that is simply not
    running arrive as the same `(None, "...")`. It also reaches for
    `socket.AF_UNIX` unguarded, which is an AttributeError on Windows rather
    than the OSError it catches (plan, conflict 13) — so absence of the family
    is checked by the caller first."""
    if C.control_transport() == "tcp":
        # Windows, or $STEM_TRANSPORT=tcp: the keyed loopback endpoint the
        # daemon publishes (`_stem.control_files`). The same four outcomes are
        # kept apart: no endpoint (FileNotFoundError), refused, a key file the
        # collector may not read (PermissionError), a key the daemon refuses.
        port_file, key_file = C.control_files()
        with open(port_file, encoding="utf-8") as f:
            port = int(f.read().strip())
        with open(key_file, encoding="utf-8") as f:
            key = f.read().strip()
        c = socket.create_connection((C.CONTROL_HOST, port), timeout=timeout)
        try:
            c.sendall((json.dumps({"op": "fleet", "key": key}) + "\n").encode("utf-8"))
            buf = b""
            while b"\n" not in buf:
                chunk = c.recv(65536)
                if not chunk:
                    break
                buf += chunk
        finally:
            c.close()
        reply = json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
        if reply.get("error") == "unauthorised":
            raise PermissionError("stemd refused the control key")
        return reply
    first = None
    for path in C.daemon_socks():
        c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            c.settimeout(timeout)
            try:
                c.connect(path)
            except (FileNotFoundError, ConnectionRefusedError) as e:
                first = first or e
                continue
            c.sendall(b'{"op": "fleet"}\n')
            buf = b""
            while b"\n" not in buf:
                chunk = c.recv(65536)
                if not chunk:
                    break
                buf += chunk
        finally:
            c.close()
        return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
    raise first or FileNotFoundError("no daemon socket")


def collect_fleet(ctx, at):
    """fleet.agents_by_pane_state, fleet.survey_age_seconds.

    Fleet state lives only in stemd's memory (plan, conflict 8), so with the
    daemon down this reads `unavailable` — never an empty fleet, which is the
    fabricated-zero the contract's section 4 names."""
    if os.environ.get("COCKPIT_NO_DAEMON") == "1":
        raise Failure(UNAVAILABLE, "daemon_disabled",
                      "the daemon is disabled by $COCKPIT_NO_DAEMON")
    try:
        reply = ctx.fleet_request()
    except PermissionError:
        raise Failure(UNAUTHORISED, "permission_denied",
                      "the collector may not open stemd's socket")
    except ValueError:
        raise Failure(INVALID, "bad_reply", "stemd answered with something that is not JSON")
    except (OSError, socket.timeout) as e:
        raise Failure(UNAVAILABLE, "daemon_unreachable",
                      "stemd did not answer (%s)" % e.__class__.__name__)
    agents = reply.get("agents") if isinstance(reply, dict) else None
    stale = reply.get("stale") if isinstance(reply, dict) else None
    if (not isinstance(agents, list) or not all(isinstance(a, dict) for a in agents)
            or not (stale is None or (_is("number", stale) and stale >= 0))):
        raise Failure(INVALID, "bad_reply",
                      "stemd's fleet reply is not the shape this adapter knows")
    counts = dict((k, 0) for k in PANE_CLASSES + ("other",))
    for a in agents:
        k = a.get("pane")
        counts[k if k in PANE_CLASSES else "other"] += 1
    surveys = reply.get("surveys")
    ref = "stemd:fleet#surveys=%d" % surveys if _is("integer", surveys) else "stemd:fleet"
    rows = [reading("fleet.agents_by_pane_state", "fleet", "count_by_state", counts)]
    if stale is None:
        # No record has ever been confirmed by a survey. The counts above are
        # nulled by the snapshot's `unknown`, which is the honest reading.
        rows.append(failed("fleet.survey_age_seconds", "fleet", "seconds", UNKNOWN,
                           "no_source_time", "stemd has confirmed no record yet"))
        return ref, None, rows
    rows.append(reading("fleet.survey_age_seconds", "fleet", "seconds", round(stale, 3)))
    return ref, at - stale, rows


def _task_status(path):
    """`status:` from a katra task's front matter. Raises OSError — unlike
    `_stem._front_matter`, which returns {} for a file it may not read."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        if f.readline().strip() != "---":
            return ""
        for _ in range(60):
            line = f.readline()
            if not line or line.strip() == "---":
                break
            k, sep, v = line.partition(":")
            if sep and k.strip() == "status" and not line[:1].isspace():
                return v.strip().strip("'\"").lower()
    return ""


def _registry(ctx):
    """katra's registered directories, or a Failure. Absent registry with katra
    installed is katra's own measured zero — `katra hub list` prints "No katras
    registered yet" for exactly that state (measured on fabric 2026-09-27)."""
    try:
        with open(ctx.katra_registry, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        if ctx.katra_exe:
            return []
        raise Failure(UNAVAILABLE, "katra_absent",
                      "katra is not installed and has no registry")
    except OSError as e:
        raise _os_failure(e, "katra's registry")
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("- "):
            p = line[2:].strip().strip("'\"")
            if p:
                out.append(p)
    return out


def collect_work(ctx, at):
    """work.tasks_doing per project and in total, work.gate per project."""
    kdirs = _registry(ctx)
    rows, total, bad, seen = [], 0, [], set()
    for kdir in kdirs:
        repo = os.path.dirname(os.path.realpath(kdir))
        base = name = name_of(repo)
        n = 1
        while name in seen:
            n += 1
            name = "%s-%d" % (base[:60], n)
        seen.add(name)
        scope = "project:" + name
        prov = {"source_ref": "katra:%s/tasks" % name}
        if not os.path.isdir(kdir):
            bad.append(UNAVAILABLE)
            rows.append(failed("work.tasks_doing", scope, "count", UNAVAILABLE,
                               "katra_missing", "a registered katra is not on disk"))
            rows.append(failed("work.gate", scope, "enum", UNAVAILABLE,
                               "katra_missing", "a registered katra is not on disk"))
            continue
        try:
            try:
                names = sorted(os.listdir(os.path.join(kdir, "tasks")))
            except FileNotFoundError:
                names = []                  # a katra with no task ledger
            doing = sum(1 for n in names if n.endswith(".md")
                        and _task_status(os.path.join(kdir, "tasks", n)) == "doing")
        except OSError as e:
            f = _os_failure(e, "a project's katra tasks")
            bad.append(f.status)
            rows.append(failed("work.tasks_doing", scope, "count",
                               f.status, f.reason, f.explanation))
        else:
            total += doing
            rows.append(reading("work.tasks_doing", scope, "count", doing, prov))
        verdict, _detail = ctx.katra_check(repo)
        if verdict in ("ok", "would-fail"):
            rows.append(reading("work.gate", scope, "enum", verdict,
                                {"source_ref": "katra:%s/check" % name}))
        else:
            rows.append(failed("work.gate", scope, "enum", UNAVAILABLE,
                               "gate_unmeasured", "katra check did not give a verdict"))
    if bad:
        rows.insert(0, failed("work.tasks_doing", "fleet", "count", bad[0], "partial",
                              "%d of %d projects could not be read, so no total "
                              "is given" % (len(bad), len(kdirs))))
    else:
        rows.insert(0, reading("work.tasks_doing", "fleet", "count", total))
    return "katra:registry#projects=%d" % len(kdirs), at, rows


_AUTONOMY_LINE = C._PLAN_SCALAR


def _plan_autonomy(path, session):
    """(value, None) or (None, Failure) for one plan file.

    THE RAW VALUE, CROSS-CHECKED AGAINST THE AUTHORITY. `_stem.read_plan` is
    what the Director and stemd enforce, and it turns any autonomy value that
    is not dispatch|confirm|watch into `watch` without a word. That is the
    right enforcement and the wrong observation, so a value outside the
    vocabulary reads `invalid` here. The value is read through read_plan's own
    scalar helper, so an inline comment means the same to both: the charter's
    example, `autonomy: dispatch   # dispatch | confirm | watch`, is a dispatch
    grant to each (it read as watch until katra 2026-09-27). If this reader and
    read_plan ever disagree about a valid value, that is `invalid` too rather
    than a second opinion."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError as e:
        return None, _os_failure(e, "a plan file")
    vals = []
    for line in text.splitlines():
        m = _AUTONOMY_LINE.match(line)
        if m and m.group(2) == "autonomy":
            vals.append(C._plan_scalar_text(m.group(3)))
    if any(v not in C.AUTONOMY for v in vals):
        return None, Failure(INVALID, "not_a_grant",
                             "the plan's autonomy is not dispatch, confirm or "
                             "watch; it is enforced as watch")
    value = vals[-1] if vals else "watch"   # a plan that grants nothing grants watch
    if C.read_plan(session).get("session_autonomy") != value:
        return None, Failure(INVALID, "reader_disagrees",
                             "this reader and read_plan disagree about this plan")
    return value, None


def collect_plan(ctx, at):
    """plan.autonomy: a count per grant across the fleet, and each session's."""
    _home_or_fail(ctx)
    pdir = os.path.join(ctx.home, "plans")
    try:
        names = sorted(n for n in os.listdir(pdir) if n.endswith(".yml"))
    except FileNotFoundError:
        names = []
    except OSError as e:
        raise _os_failure(e, "the plans directory")
    counts = dict((k, 0) for k in C.AUTONOMY + ("invalid", "unreadable"))
    rows = []
    for n in names:
        session = n[:-4]
        value, fail = _plan_autonomy(os.path.join(pdir, n), session)
        scope = "session:" + name_of(session)
        if fail is None:
            counts[value] += 1
            rows.append(reading("plan.autonomy", scope, "enum", value))
        else:
            counts["invalid" if fail.status == INVALID else "unreadable"] += 1
            rows.append(failed("plan.autonomy", scope, "enum",
                               fail.status, fail.reason, fail.explanation))
    rows.insert(0, reading("plan.autonomy", "fleet", "count_by_state", counts))
    return "state:plans#files=%d" % len(names), at, rows


def collect_ask(ctx, at):
    """ask.open_count, ask.oldest_open_age_seconds — a fold over the bus."""
    lines, nbytes = read_store(ctx, "events.jsonl")
    if _no_record_parses(lines):
        raise Failure(INVALID, "not_jsonl", "the bus holds no JSON records")
    recs = [r for r in C.fold_asks(l for l in lines if '"ask-' in l).values()
            if r["state"] != C.ASK_RESOLVED]
    rows = [reading("ask.open_count", "fleet", "count", len(recs))]
    opened = [r["opened"] for r in recs if _is("number", r.get("opened"))]
    if not opened:
        rows.append(failed("ask.oldest_open_age_seconds", "fleet", "seconds", UNKNOWN,
                           "none_open", "no ask is open, so there is no oldest age"))
    elif min(opened) > at:
        rows.append(failed("ask.oldest_open_age_seconds", "fleet", "seconds", UNKNOWN,
                           "clock_skew", "the oldest open ask is stamped after "
                           "the collector's clock; age is not computed"))
    else:
        rows.append(reading("ask.oldest_open_age_seconds", "fleet", "seconds",
                            round(at - min(opened), 3)))
    # Read time as source time: this IS the owner's store, read directly, so
    # the fact is as of this read (plan, open question 7).
    return "bus:events.jsonl@%d" % nbytes, at, rows


def collect_board(ctx, at):
    """board.open_decisions, board.open_pins, board.over_max."""
    lines, nbytes = read_store(ctx, C.BOARD_FILE)
    if _no_record_parses(lines):
        raise Failure(INVALID, "not_jsonl", "the board log holds no JSON records")
    decisions, pins = C.split_board(C.open_board(lines, now=at))
    return ("board:%s@%d" % (C.BOARD_FILE, nbytes), at, [
        reading("board.open_decisions", "board", "count", len(decisions)),
        reading("board.open_pins", "board", "count", len(pins)),
        reading("board.over_max", "board", "boolean",
                len(decisions) + len(pins) > C.BOARD_MAX)])


# ----- the allowlist ----------------------------------------------------------
#
# A MANIFEST NAMES CODE; IT NEVER IS CODE. The contract's registration rule: "a
# manifest cannot introduce an arbitrary shell command or URL that Brainstem executes".
# So the registry is two things in this file — the manifests and the reviewed
# implementations they name — and a manifest is admitted only when it passes
# the closed schema (no `command`, no `url`, no key it does not name) AND its
# `implementation_ref` is one of the functions below. Nothing reads a manifest
# from disk in v1, so there is no path by which a new one arrives unreviewed.

IMPLEMENTATIONS = {
    "bin/_stem_observe.py:collect_fleet": collect_fleet,
    "bin/_stem_observe.py:collect_work": collect_work,
    "bin/_stem_observe.py:collect_plan": collect_plan,
    "bin/_stem_observe.py:collect_ask": collect_ask,
    "bin/_stem_observe.py:collect_board": collect_board,
}

_FAILURES = {"missing_file": "measured-zero", "permission_error": "unauthorised",
             "os_error": "unavailable", "parse_error": "invalid"}


def _native(name, stale_after, metrics, aggregation, missing_file="measured-zero"):
    aid = "brainstem." + name
    return {
        "adapter_id": aid, "version": "1.0.0", "source_owner": SOURCE_OWNER,
        "maintainer": MAINTAINER, "schema_version": SCHEMA_VERSION,
        "source_type": "native",
        "implementation_ref": "bin/_stem_observe.py:collect_" + name,
        "metrics": metrics,
        "collection": {"mode": "on-request", "timeout_seconds": 5,
                       "stale_after_seconds": stale_after,
                       "failure_mapping": dict(_FAILURES, missing_file=missing_file)},
        "classification": "fleet", "pii_fields": [], "aggregation": aggregation,
        "retention": "none: recomputed on every request, nothing stored",
        "credential_refs": [],
        "fixtures": dict((k, "fixtures/observability/cases.json#%s-%s" % (name, k))
                         for k in ("positive", "missing", "unauthorised")),
    }


def _metric(mid, unit, dims, relevance, values=None):
    m = {"metric_id": mid, "unit": unit, "dimensions": dims, "relevance": relevance}
    if values is not None:
        m["values"] = list(values)
    return m


MANIFESTS = [
    _native("fleet", FLEET_STALE_AFTER, [
        _metric("fleet.agents_by_pane_state", "count_by_state", ["fleet"],
                "how many sessions are working, idle, blocked on a dialog, or "
                "silently dead right now", PANE_CLASSES + ("other",)),
        _metric("fleet.survey_age_seconds", "seconds", ["fleet"],
                "how old stemd's newest survey is; a number that stops rising "
                "means the fleet shown is a memory"),
    ], "counts per pane class over stemd's in-memory fleet", missing_file="unavailable"),
    _native("work", 60.0, [
        _metric("work.tasks_doing", "count", ["fleet", "project"],
                "how much katra work is in progress per project"),
        _metric("work.gate", "enum", ["project"],
                "whether katra's own commit gate would refuse right now",
                ("ok", "would-fail")),
    ], "counts of katra tasks with status doing; katra check's verdict"),
    _native("plan", 60.0, [
        _metric("plan.autonomy", "enum", ["fleet", "session"],
                "which sessions the Director may dispatch into without asking",
                C.AUTONOMY + ("invalid", "unreadable")),
    ], "the autonomy grant per plan file, and a count per grant"),
    _native("ask", 60.0, [
        _metric("ask.open_count", "count", ["fleet"],
                "how many minted asks are waiting on the operator"),
        _metric("ask.oldest_open_age_seconds", "seconds", ["fleet"],
                "how long the most-ignored ask has waited"),
    ], "a fold over ask-opened/acked/resolved lines on the bus"),
    _native("board", 60.0, [
        _metric("board.open_decisions", "count", ["board"],
                "decisions standing in front of the operator"),
        _metric("board.open_pins", "count", ["board"],
                "pins standing in front of the operator"),
        _metric("board.over_max", "boolean", ["board"],
                "whether the board is past its working ceiling of %d" % C.BOARD_MAX),
    ], "a fold over the board log"),
]


def validate_manifest(manifest, implementations=None):
    """Errors, or [] when the manifest is admitted. The schema closes the
    shape; this adds the one rule a schema cannot state — that the named
    implementation is reviewed code in this file."""
    errs = validate_def(manifest, "manifest")
    impls = IMPLEMENTATIONS if implementations is None else implementations
    ref = manifest.get("implementation_ref") if isinstance(manifest, dict) else None
    if isinstance(ref, str) and ref not in impls:
        errs.append("$.implementation_ref: %r is not a reviewed implementation" % ref)
    return errs


def registry(manifests=None, implementations=None):
    """[(manifest, implementation or None, errors)] — an inadmissible manifest
    is kept with its errors, so it is reported `invalid`, never dropped."""
    impls = IMPLEMENTATIONS if implementations is None else implementations
    out = []
    for m in (MANIFESTS if manifests is None else manifests):
        errs = validate_manifest(m, impls)
        out.append((m, None if errs else impls[m["implementation_ref"]], errs))
    return out


_ADAPTER_ID = re.compile(r"^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_-]*)+$")
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


def _stub_manifest(m):
    """Enough of a manifest to report a refused one without trusting any of it
    beyond an id and a version that pass their patterns."""
    safe = m if isinstance(m, dict) else {}
    aid, ver = safe.get("adapter_id"), safe.get("version")
    return {"adapter_id": aid if isinstance(aid, str) and _ADAPTER_ID.match(aid)
            and len(aid) <= 64 else "invalid.manifest",
            "version": ver if isinstance(ver, str) and _VERSION.match(ver) else "0.0.0",
            "source_owner": "unknown", "classification": "restricted",
            "metrics": [], "collection": {"stale_after_seconds": None}}


def collect_one(manifest, impl, ctx, steward_id=None):
    """One snapshot. NEVER RAISES: a Failure is the source's honest state, and
    anything else is this adapter's bug, reported as the adapter's own
    `unavailable` so one broken adapter cannot take the view with it
    (acceptance check 5). The exception's class is named, never its message."""
    at = ctx.clock()
    try:
        ref, observed, rows = impl(ctx, at)
        snap = snapshot(manifest, ref, observed, at, rows, steward_id=steward_id)
    except Failure as f:
        snap = snapshot(manifest, "adapter:%s" % manifest["adapter_id"], None, at,
                        failure=f, steward_id=steward_id)
    except Exception as e:  # noqa: BLE001 — the point is that nothing escapes
        snap = snapshot(manifest, "adapter:%s" % manifest["adapter_id"], None, at,
                        failure=Failure(UNAVAILABLE, "adapter_error",
                                        "the adapter raised %s" % e.__class__.__name__),
                        steward_id=steward_id)
    errs = validate_def(snap, "snapshot")
    if errs:
        # The adapter answered and its answer failed the versioned contract:
        # that is the contract's definition of `invalid`, applied to ourselves.
        snap = snapshot(manifest, "adapter:%s" % manifest["adapter_id"], None, at,
                        failure=Failure(INVALID, "adapter_output_invalid",
                                        "the adapter's snapshot failed the v1 schema "
                                        "(%d errors)" % len(errs)),
                        steward_id=steward_id)
    return snap


def collect_all(ctx=None, manifests=None, steward_id=None):
    """Every admitted adapter's snapshot, in registry order. Never raises."""
    ctx = ctx or Ctx()
    out = []
    for m, impl, errs in registry(manifests, ctx.implementations):
        if impl is None:
            stub = _stub_manifest(m)
            out.append(snapshot(stub, "adapter:%s" % stub["adapter_id"], None,
                                ctx.clock(), failure=Failure(
                                    INVALID, "manifest_invalid",
                                    "the manifest was refused (%d errors)" % len(errs)),
                                steward_id=steward_id))
            continue
        out.append(collect_one(m, impl, ctx, steward_id))
    return out


def missing_sources(snaps):
    return [{"adapter_id": s["adapter_id"], "status": s["freshness"]["state"],
             "reason": s["missing"]["reason"]} for s in snaps if s["missing"]]


_BUILD = None


def service(process):
    """Process identity: build = the loaded module's content hash, commit =
    where that sits in history (an annotation, allowed to be empty) — the same
    split stemd's `_build_id` makes, for the same reason."""
    global _BUILD
    if _BUILD is None:
        src = os.path.realpath(__file__)
        try:
            with open(src, "rb") as f:
                build = hashlib.sha256(f.read()).hexdigest()[:12]
        except OSError:
            build = "unknown"
        commit = ""
        try:
            r = subprocess.run(["git", "-C", os.path.dirname(src), "rev-parse",
                                "--short", "HEAD"], capture_output=True, text=True,
                               timeout=2, **C._hidden_win_kwargs())
            if r.returncode == 0 and re.match(r"^[0-9a-f]{4,40}$", r.stdout.strip()):
                commit = r.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        _BUILD = (build, commit)
    return {"process": process, "build": _BUILD[0], "commit": _BUILD[1], "healthy": True}


def view(ctx=None, subject=None, steward_id=None, process="stem-steward", manifests=None):
    """The envelope: every snapshot, what is missing, and a revision."""
    ctx = ctx or Ctx()
    snaps = collect_all(ctx, manifests, steward_id)
    env = {"schema_version": SCHEMA_VERSION, "kind": KIND,
           "generated_at": rfc3339(ctx.clock()), "revision": "0" * 64,
           "subject": subject or {"type": "operator", "id": "operator", "via": "cli"},
           "service": service(process), "snapshots": snaps,
           "missing_sources": missing_sources(snaps)}
    env["revision"] = revision(env)
    return env
