"""The session record view (fleet RFC 4.1, step S2 part C): `session-state` lines folded by id.

    fold(lines, records, local_host, findings, heard)   pure; updates the three dicts in place
    view(records, heard, now, local_host, include_gone) rows for display, newest class first
    refresh(path=None)                                  the cached fold, read incrementally
    load_state(path) / advance(state, host)             the same, in parts; advance writes nothing

ATTRIBUTION IS NEVER TAKEN FROM THE PAYLOAD ALONE (RFC 4.1, a security reviewer's condition 3).
- A line mirrored from a peer (it carries `origin`) counts only for that peer's own host:
  `liveness.host` must equal `origin`.
- A local line from the host's own stemd counts only for this host.
- A local line from the fleet-worker adapter (S1) may name a VM: the adapter runs here, on
  this host, and its hosts are the ones it serves.
Anything else is not a record but a counted finding, `mismatch`. It is listed by `--why`, and
it is never silent.

FRESHNESS. `session-state` is emitted on transitions only, so a record's age says nothing about
whether its host is still talking. A host's freshness is the newest line of ANY kind heard from
it: its mirrored lines for a peer, every line for this host itself, and the adapter's own lines
(plus `host-unreachable`) for a VM. A record whose host has not been heard for STALE_AFTER
renders `unknown (stale)`. While a `host-unreachable` or `host-not-read` episode is open, the
host's records render `unknown (unreachable)`; the adapter's next line for the host (its
`host-read-again`, or any transition) closes it.
"""
import json
import os
import re
import time

import _stem as C

SCHEMA = "session-records/1"
STATE_FILE = "session-records.json"
STALE_AFTER = 5 * 60 + 60                  # one pass plus 60 s of grace (RFC 4.1)
ADAPTER_SOURCES = ("adapter:worker-panes", "adapter:win-watch")   # S1 VMs; S7 Windows runners
FIELDS = ("id", "host", "session", "project", "harness", "instance", "state", "prev",
          "since", "observed_at", "source")


_ORIGIN = re.compile(rb'"origin":\s*"([^"\\]{1,64})"')
_TS = re.compile(rb'"ts":\s*(\d{1,12})')
_KEEP = (b'"session-state"', b'"host-unreachable"', b'"adapter:worker-panes"', b'"host-pass"',
         b'"adapter:win-watch"')
# An adapter line that says its host was NOT read opens the host's `unknown (unreachable)`;
# any other adapter line naming the host (host-read-again included) closes it. host-not-read
# is the worker-panes adapter's one line for a VM it could not read (C.QUIET_HOST_READ): it
# replaced a `session-state ... -> unknown` per pane, so it must not count as hearing the host.
DOWN_KINDS = ("host-unreachable", "host-not-read")


def prefilter(line, keep, heard):
    """The incremental read's byte filter: a line that could be a record (or an adapter
    host's heartbeat) is kept for the full fold; for every other mirrored line only its
    origin's newest ts is taken, by regex, so a 400 MB bus is not JSON-parsed line by line."""
    if any(k in line for k in _KEEP):
        keep.append(line)
        return
    m = _ORIGIN.search(line)
    if m:
        t = _TS.search(line)
        if t:
            o = m.group(1).decode("utf-8", "replace")
            heard[o] = max(heard.get(o, 0), int(t.group(1)))


def fold(lines, records, local_host, findings, heard):
    for line in lines:
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
        ev = C.parse_event(text)
        if not ev:
            continue
        origin = ev.get("origin") if isinstance(ev.get("origin"), str) else ""
        ts = ev.get("ts") if isinstance(ev.get("ts"), int) else 0
        src = ev.get("source") or ""
        if origin:
            heard[origin] = max(heard.get(origin, 0), ts)
        elif src in ADAPTER_SOURCES:
            lv = ev.get("liveness") or {}
            h = lv.get("host") if isinstance(lv, dict) else None
            if isinstance(h, str) and h:
                if ev.get("state") in DOWN_KINDS:
                    heard.setdefault("!down", {})[h] = ts
                else:
                    heard[h] = max(heard.get(h, 0), ts)
                    heard.setdefault("!down", {}).pop(h, None)
        st = ev.get("state")
        if st != "session-state":
            continue
        lv = ev.get("liveness")
        if not isinstance(lv, dict) or not isinstance(lv.get("id"), str) \
                or not isinstance(lv.get("host"), str):
            findings["malformed"] = findings.get("malformed", 0) + 1
            continue
        host = lv["host"]
        if origin:
            ok = host == origin
        elif src in ADAPTER_SOURCES:
            ok = True
        else:
            ok = host == local_host
        if not ok:
            findings["mismatch"] = findings.get("mismatch", 0) + 1
            continue
        rid = lv["id"]
        cur = records.get(rid)
        if cur and cur.get("ts", 0) > ts:
            continue                         # an older line arriving late never wins
        rec = {k: lv.get(k) for k in FIELDS}
        rec["ts"] = ts
        rec["mirrored"] = bool(origin)
        records[rid] = rec


def view(records, heard, now, local_host, include_gone=False):
    down = heard.get("!down") or {}
    rows = []
    for rec in records.values():
        if rec.get("state") == "gone" and not include_gone:
            continue
        host = rec.get("host") or ""
        shown = rec.get("state") or "unknown"
        if host in down:
            shown = "unknown (unreachable)"
        elif host != local_host and now - heard.get(host, 0) > STALE_AFTER:
            shown = "unknown (stale)"
        rows.append(dict(rec, shown=shown, heard=heard.get(host) if host != local_host else now))
    rows.sort(key=lambda r: (r.get("host") or "", r.get("session") or "", -(r.get("since") or 0)))
    return rows


def host_name():
    """This host's name as a record names it: the short hostname, lower case."""
    import socket
    return socket.gethostname().split(".")[0].lower()


def load_state(path=None):
    """The fold refresh() caches, as {records, heard, findings, tail}, `tail` a C.BusTail at the
    cached cursor. A missing, unreadable or foreign cache is an empty fold (read from byte 0).
    Reads only."""
    path = path or os.path.join(C.state_home(), STATE_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict) or st.get("schema") != SCHEMA:
            st = {}
    except (OSError, ValueError):
        st = {}
    tail = C.BusTail()
    bt = st.get("tail") or {}
    if bt.get("path"):
        tail.path, tail.ino, tail.offset = bt["path"], bt.get("ino"), int(bt.get("offset") or 0)
        tail.head, tail.tail = bytes.fromhex(bt.get("head") or ""), bt.get("tail") or ""
    return {"records": st.get("records") or {}, "heard": st.get("heard") or {},
            "findings": st.get("findings") or {}, "tail": tail}


def advance(state, local_host):
    """Fold the bus bytes appended since `state`'s cursor into `state` (load_state's shape), in
    place, and return it. Reads the bus and writes nothing: refresh() persists, and a long-lived
    reader (stemd's /api/sessions-index, eye-contract/1) keeps its own copy in memory instead,
    so a read never writes the CLI's cache. OSError when the bus cannot be opened."""
    records, heard, findings = state["records"], state["heard"], state["findings"]
    lines = []

    def on_reset():
        records.clear()
        heard.clear()
        findings.clear()
    state["tail"].read(C.events_path(), lambda line: prefilter(line, lines, heard), on_reset)
    fold(lines, records, local_host, findings, heard)
    return state


def refresh(path=None, local_host=None):
    """(records, heard, findings): the cached fold plus the bus bytes appended since."""
    local_host = local_host or host_name()
    path = path or os.path.join(C.state_home(), STATE_FILE)
    state = advance(load_state(path), local_host)
    records, heard, findings, tail = state["records"], state["heard"], state["findings"], state["tail"]
    out = {"schema": SCHEMA, "records": records, "heard": heard, "findings": findings,
           "tail": {"path": tail.path, "ino": tail.ino, "offset": tail.offset,
                    "head": (tail.head or b"").hex(), "tail": tail.tail}}
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f)
        os.replace(tmp, path)
    except OSError:
        pass                                 # a view that cannot cache still answers
    return records, heard, findings, local_host


def document(records, heard, findings, local_host, now=None, include_gone=False):
    now = int(now or time.time())
    return {"schema": SCHEMA, "at": now, "self": local_host,
            "records": view(records, heard, now, local_host, include_gone),
            "findings": dict(sorted(findings.items()))}


def selftest():
    fails = []

    def check(c, what):
        if not c:
            fails.append(what)

    def sl(ts, host, ses, state, prev, source="stemd", origin=None, created="1700000000"):
        e = {"ts": ts, "session": ses, "state": "session-state", "source": source,
             "msg": "x", "liveness": {"id": "%s/%s/%%1@%s" % (host, ses, created), "host": host,
                                      "session": ses, "logical": ses, "project": "",
                                      "harness": "claude", "instance": "%%1:9:%s" % created,
                                      "state": state, "prev": prev, "since": ts,
                                      "observed_at": ts, "source": source}}
        if origin:
            e["origin"] = origin
        return json.dumps(e)

    recs, heard, finds = {}, {}, {}
    fold([sl(100, "falcon", "brainstem", "working", "new"),
          sl(110, "falcon", "brainstem", "idle", "working"),
          sl(105, "laptop", "orchard", "working", "new", origin="laptop"),
          sl(106, "laptop", "spoof", "idle", "new", origin="host-a"),       # payload lies
          sl(107, "laptop", "local-spoof", "idle", "new"),                     # local, not us
          sl(108, "farm-a", "demo-L3", "idle", "new", source="adapter:worker-panes"),
          json.dumps({"ts": 300, "state": "runner-health", "origin": "laptop"}),
          sl(90, "falcon", "brainstem", "dialog", "new")],                     # late, older
         recs, "falcon", finds, heard)
    smuggle = json.loads(sl(111, "falcon", "smug", "idle", "new"))
    smuggle["liveness"]["why"] = "free text that must not travel"
    fold([json.dumps(smuggle)], recs, "falcon", finds, heard)
    check("why" not in recs["falcon/smug/%1@1700000000"], "unknown liveness keys are dropped")
    by = {(r["host"], r["session"]): r for r in recs.values()}
    check(by.get(("falcon", "brainstem"), {}).get("state") == "idle", ("latest wins", by))
    check(("laptop", "orchard") in by and by[("laptop", "orchard")]["mirrored"], by)
    check(("laptop", "spoof") not in by and ("laptop", "local-spoof") not in by, by)
    check(finds == {"mismatch": 2}, finds)
    check(("farm-a", "demo-L3") in by, "adapter lines may name a served VM")
    check(heard.get("laptop") == 300 and heard.get("farm-a") == 108, heard)
    v = {(r["host"], r["session"]): r["shown"] for r in view(recs, heard, 400, "falcon")}
    check(v[("laptop", "orchard")] == "working", v)                # heard 100 s ago
    check(v[("farm-a", "demo-L3")] == "idle", v)
    v = {(r["host"], r["session"]): r["shown"] for r in view(recs, heard, 300 + STALE_AFTER + 1,
                                                              "falcon")}
    check(v[("laptop", "orchard")] == "unknown (stale)" and v[("falcon", "brainstem")] == "idle", v)
    # an unreachable episode, then recovery
    fold([json.dumps({"ts": 500, "state": "host-unreachable", "source": "adapter:worker-panes",
                      "liveness": {"host": "farm-a"}})], recs, "falcon", finds, heard)
    v = {(r["host"], r["session"]): r["shown"] for r in view(recs, heard, 510, "falcon")}
    check(v[("farm-a", "demo-L3")] == "unknown (unreachable)", v)
    fold([sl(520, "farm-a", "demo-L3", "working", "unknown",
             source="adapter:worker-panes")], recs, "falcon", finds, heard)
    v = {(r["host"], r["session"]): r["shown"] for r in view(recs, heard, 530, "falcon")}
    check(v[("farm-a", "demo-L3")] == "working", v)
    # a VM NOT READ: the adapter's one host-not-read opens it and never counts as hearing the
    # host; its one host-read-again closes it, the record's class unchanged
    heard_before = heard.get("farm-a")
    fold([json.dumps({"ts": 525, "state": "host-not-read", "source": "adapter:worker-panes",
                      "liveness": {"host": "farm-a", "fails": 1, "records": 1}})], recs, "falcon", finds, heard)
    v = {(r["host"], r["session"]): r["shown"] for r in view(recs, heard, 526, "falcon")}
    check(v[("farm-a", "demo-L3")] == "unknown (unreachable)" and heard.get("farm-a") == heard_before,
          (v, heard))
    fold([json.dumps({"ts": 527, "state": "host-read-again", "source": "adapter:worker-panes",
                      "liveness": {"host": "farm-a", "fails": 1, "records": 1}})], recs, "falcon", finds, heard)
    v = {(r["host"], r["session"]): r["shown"] for r in view(recs, heard, 528, "falcon")}
    check(v[("farm-a", "demo-L3")] == "working" and heard.get("farm-a") == 527, (v, heard))
    # S7: the Windows watcher's fold on fabric is an adapter too; its lines name the runner
    fold([sl(540, "host-a", "loop-a", "dialog", "new", source="adapter:win-watch")],
         recs, "falcon", finds, heard)
    v = {(r["host"], r["session"]): r["shown"] for r in view(recs, heard, 550, "falcon")}
    check(v.get(("host-a", "loop-a")) == "dialog" and heard.get("host-a") == 540
          and finds == {"mismatch": 2}, (v, finds))
    keep = []
    prefilter(b'{"state":"watcher-down","source":"adapter:win-watch"}', keep, {})
    check(len(keep) == 1, "the incremental read keeps the win adapter's lines")
    # gone is hidden unless asked
    fold([sl(600, "falcon", "brainstem", "gone", "idle")], recs, "falcon", finds, heard)
    check(("falcon", "brainstem") not in {(r["host"], r["session"]) for r in view(recs, heard, 610,
                                                                                   "falcon")}, recs)
    check(("falcon", "brainstem") in {(r["host"], r["session"]) for r in view(
        recs, heard, 610, "falcon", include_gone=True)}, recs)
    doc = document(recs, heard, finds, "falcon", now=610)
    check(doc["schema"] == SCHEMA and doc["findings"] == {"mismatch": 2}, doc)
    # C2 (a security reviewer): --json for Overview carries the record's fields and nothing else: no msg,
    # no pane text, no prose of any kind.
    allowed = set(FIELDS) | {"ts", "mirrored", "shown", "heard"}
    for r in document(recs, heard, finds, "falcon", now=610, include_gone=True)["records"]:
        check(set(r) <= allowed, ("only record fields in --json", sorted(set(r) - allowed)))
    json.dumps(doc)
    if fails:
        for f in fails:
            print("FAIL", f)
        raise SystemExit(1)
    return "records: selftest ok"
