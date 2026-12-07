"""stem-import's pure half: parse the old stores, plan the ledger lines, check them (fleet RFC S8).

Design: the accepted RFC S8 stem-import design, with the reviewer's rulings on it and the
spec's Amendment 1 (second hosts and the pilot):

  Q1  `--apply` refuses while any owner would hold more than 5 open tasks, and an imported `todo`
      counts. Owners triage their rows into `import` or `archive` (a --triage file); the importer
      never picks "the first five", because a script-chosen five is a ranking nobody made.
  Q2  plans/<session>.yml `on_deck` is roadmap: counted, never imported.
  Q3  a katra remote is imported on the host where its owner's session is placed. No placement is
      a listed conflict that a person resolves.
  Q5  each non-mirroring home host writes its own `cutover-recorded` with the SAME fleet date.
  Q7  routed.md is never edited: read-only by chmod 444 plus the event, so its sha256 holds.

EVERY LINE IS THE S6 CONSTRUCTOR'S. `task-opened` and `task-handoff` are built by
`_stem_task.task_event` (source `stem-task`), and each is checked with `_stem_task.would_reject`
against the fold continued over the lines before it: the same accept check `stem-task` runs before
it appends. Nothing here builds a task line by hand.

THIS MODULE DOES NO I/O and has no clock: the CLI reads the stores, passes their bytes and `now`
in, and appends what `plan()` returns. So a dry run and an apply plan from the same bytes are the
same plan, and the selftest can drive every rule without a bus.
"""
import copy
import hashlib
import json
import re
import time
import unicodedata

import _stem as C
import _stem_task as K

IMPORT_SOURCE = "stem-import"
APPLIED, CUT_RECORDED, CUT_WITHDRAWN = "import-applied", "cutover-recorded", "cutover-withdrawn"
KIND = "imported"                                        # NEEDS-RULING upstream (S6 Q6)
NEXT_KATRA = "triage: imported from katra (was doing)"
NEXT_ROUTED = "triage: imported from routed.md"
TITLE_CAP, OWNER_CELL_CAP = 120, 40
DENYLIST = ()     # none built in: name a frozen katra (one holding copies of tasks kept elsewhere) with --deny
CLOSED_WORDS = ("done", "moot", "closed", "deployed", "live", "installed", "answered", "recorded")
PERSON = "!person"                                       # an owner-map value: a human, not a session

COUNT_KEYS = ("emitted", "handoffs", "already-imported", "closed", "personal", "person",
              "unknown-owner", "frozen-duplicate", "worktree-copies-folded", "other-host",
              "duplicate-row", "archived", "not-doing", "quarantined", "unparseable",
              "truncated")
# Every class here blocks --apply (exit 3). homed-elsewhere and title-drift are listed, not
# blocking: the first is the single-writer rule working, the second is a re-run after an edit.
CONFLICT_KINDS = ("over-limit", "id-collision", "multi-owner", "no-placement", "multi-placed",
                  "bad-project", "simulated-reject")


# --- the secret screen and the caps (design section 7) --------------------------------------

KEY_PREFIXES = ("sk-", "ghp_", "gho_", "xox", "AKIA", "-----BEGIN")
_LONG_RUN = re.compile(r"[A-Za-z0-9_-]{32,}")
_PREFIX = re.compile(r"(?:(?<![A-Za-z0-9_])(?:sk-|ghp_|gho_|xox|AKIA))|-----BEGIN")
_KV = re.compile(r"(?i)\b(?:password|token|secret|key)\s*[=:]\s*\S")


def screen(text):
    """The reason `text` is quarantined, or None. A match is never printed, only located."""
    if not isinstance(text, str):
        return None
    if _PREFIX.search(text):
        return "key-prefix"
    if _KV.search(text):
        return "key-value"
    # A 32+ run is token-like only with digits AND mixed case (review finding on 42ff634): long
    # hyphenated slugs ("rfc-s3-placement-grants-evidence-...") were 9 of 10 false positives.
    for m in _LONG_RUN.finditer(text):
        run = m.group(0)
        if any(c.isdigit() for c in run) and any(c.islower() for c in run) \
                and any(c.isupper() for c in run):
            return "long-token"
    return None


def cap_title(raw):
    """(title, truncated): NFC, one line, no control characters and no `|`, at most 120."""
    t = unicodedata.normalize("NFC", raw or "")
    t = "".join(" " if (unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") or ch == "|") else ch
                for ch in t)
    t = " ".join(t.split())
    if len(t) > TITLE_CAP:
        return t[:TITLE_CAP - 1] + "…", True
    return t, False


def h(source_key):
    return hashlib.sha256(source_key.encode("utf-8")).hexdigest()


def task_id(host, yyyymmdd, source_key):
    """T-<runner-name>-<source date>-<sha256(source_key)[:6]>: a pure function, so a re-run on
    another day mints the same id."""
    return "T-%s-%s-%s" % (host, yyyymmdd, h(source_key)[:6])


# --- katra -----------------------------------------------------------------------------------

def normalise_remote(url):
    """origin's URL as host/path: no scheme, user, port or `.git`; `host:path` becomes
    `host/path`; the host is lowercased."""
    u = (url or "").strip()
    u = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://", "", u)
    scheme_less = u
    u = re.sub(r"^[^@/]+@", "", u)
    if "/" in u.split(":", 1)[0] or ":" not in u:
        pass
    elif not re.match(r"^[^/:]+:[0-9]+/", u):
        u = u.replace(":", "/", 1)                       # scp-like host:path
    u = re.sub(r"^([^/:]+):[0-9]+/", r"\1/", u)          # a port
    u = u.rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    if scheme_less.startswith("/"):
        return u                                         # a local path: no host to lowercase
    head, _, rest = u.partition("/")
    return head.lower() + ("/" + rest if rest else "")


def _unquote(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def front_matter(text):
    """{key: value, "tags": [...]} from the block between the first two `---` lines, or None.
    Flat `key: value` lines only, values unquoted, `- x` items under `tags:`. No YAML library,
    and the body is never looked at."""
    lines = (text or "").split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    out, tags, in_tags = {}, [], False
    for line in lines[1:]:
        if line.strip() == "---":
            out["tags"] = tags
            return out
        s = line.strip()
        if in_tags and s.startswith("- "):
            tags.append(_unquote(s[2:]))
            continue
        in_tags = False
        if line[:1] in (" ", "\t") or ":" not in s:
            continue
        k, _, v = s.partition(":")
        k = k.strip()
        if k == "tags":
            in_tags = True
            if v.strip().startswith("["):
                tags.extend(_unquote(x) for x in v.strip()[1:-1].split(",") if x.strip())
            continue
        if k not in out:
            out[k] = _unquote(v)
    return None                                          # no closing ---


def _date8(s):
    m = re.search(r"([0-9]{4})-([0-9]{2})-([0-9]{2})", s or "")
    if not m:
        return None
    try:
        time.strptime(m.group(0), "%Y-%m-%d")
    except ValueError:
        return None
    return "".join(m.groups())


def katra_items(remote, commit, files, owner_map):
    """Raw items from one remote's default-branch katra/tasks: `files` is [(path, text)].
    Returns (items, unparseable, counts)."""
    items, bad, counts = [], [], {"not-doing": 0}
    repo = remote.rsplit("/", 1)[-1]
    for path, text in files:
        loc = "%s@%s:%s" % (remote, commit[:12], path)
        fm = front_matter(text)
        if fm is None:
            bad.append({"store": "katra", "at": loc, "reason": "no-front-matter"})
            continue
        if fm.get("status") != "doing":
            counts["not-doing"] += 1
            continue
        if not fm.get("title"):
            bad.append({"store": "katra", "at": loc, "reason": "no-title"})
            continue
        d8 = _date8(fm.get("date"))
        if not d8:
            bad.append({"store": "katra", "at": loc, "reason": "bad-date"})
            continue
        slug = path.rsplit("/", 1)[-1][:-3] if path.endswith(".md") else path.rsplit("/", 1)[-1]
        layer = next((t.split(":", 1)[1] for t in fm.get("tags") or [] if t.startswith("layer:")), "")
        name = layer or repo
        owner = owner_map.get(_key(name)) or name
        items.append({"store": "katra", "at": loc, "source_key": "katra\x1f%s\x1f%s" % (remote, slug),
                      "date": d8, "raw_title": fm["title"], "owners": [owner], "multi": False,
                      "project": name.lower(), "remote": remote, "slug": slug})
    return items, bad, counts


def katra_link(remote, slug, hh):
    link = "katra:%s#%s" % (remote, slug)
    if len(link) > K.REF_MAX or screen(slug):
        return "katra:%s" % hh[:16]                      # the fold drops a link over REF_MAX
    return link


# --- routed.md ---------------------------------------------------------------------------------

def _key(s):
    return " ".join((s or "").lower().split())


def parse_owner_map(text):
    """{normalised raw name or cell: session | "!person"}, from `name = session` lines."""
    out = {}
    for n, line in enumerate((text or "").split("\n"), 1):
        s = line.split("#", 1)[0].strip()
        if not s:
            continue
        k, sep, v = s.partition("=")
        k, v = _key(k), v.strip()
        if not sep or not k or not (v == PERSON or K.OWNER_RE.match(v)):
            raise ValueError("owner map line %d: want `name = session` or `name = %s`" % (n, PERSON))
        out[k] = v
    return out


_SPLIT = re.compile(r"\s*(?:\+|/|->|→|,|&|\band\b)\s*")


def owner_tokens(cell):
    bare = re.sub(r"\([^)]*\)", " ", cell or "")
    return [t for t in (_key(x) for x in _SPLIT.split(bare)) if t]


def drifted(cell):
    """A `to` cell holding item prose (the column drift measured on a live routed.md)."""
    c = (cell or "").strip()
    bare = re.sub(r"\([^)]*\)", " ", c)
    return len(c) > OWNER_CELL_CAP or bool(re.search(r"[:;.!?]", bare)) or len(bare.split()) > 6


def is_closed(status):
    w = (status or "").strip().split()
    return bool(w) and w[0].lower().rstrip(":") in CLOSED_WORDS


def routed_items(text, owner_map, path="routed.md"):
    """Raw items from routed.md's table rows: (items, unparseable, counts). A row is a line
    starting `| ` with exactly 4 cells that is not the header or the separator; bullet lines
    are the log and never items. The status cell is not in the source key: it changes daily."""
    items, bad, counts = [], [], {"closed": 0, "person": 0, "unknown-owner": 0, "rows": 0}
    for n, line in enumerate((text or "").split("\n"), 1):
        if not line.startswith("| "):
            continue
        s = line.strip()
        if not s.endswith("|"):
            continue
        cells = [c.strip() for c in s[1:-1].split("|")]
        if len(cells) != 4:
            continue
        if cells[0].lower() == "routed" and cells[1].lower() == "to":
            continue
        if all(re.match(r"^:?-+:?$", c) for c in cells):
            continue
        counts["rows"] += 1
        routed, to, item, status = cells
        loc = "%s:%d" % (path, n)
        if is_closed(status):
            counts["closed"] += 1
            continue
        d8 = _date8(routed)
        if not d8:
            bad.append({"store": "routed", "at": loc, "reason": "bad-date"})
            continue
        if drifted(to):
            bad.append({"store": "routed", "at": loc, "reason": "owner-cell-drift"})
            continue
        if not item:
            bad.append({"store": "routed", "at": loc, "reason": "empty-item"})
            continue
        key = "routed\x1f%s\x1f%s\x1f%s" % (" ".join(routed.split()), " ".join(to.split()),
                                            " ".join(item.split()))
        exact = owner_map.get(_key(to))
        toks = owner_tokens(to)
        multi = False
        if exact:
            owner = exact
        else:
            owner = owner_map.get(toks[0]) if toks else None
            multi = len(toks) > 1
        items.append({"store": "routed", "at": loc, "source_key": key, "date": d8, "raw_title": item,
                      "owners": [owner] if owner else [], "multi": multi, "cell_unknown": not owner})
    return items, bad, counts


# --- the plan ----------------------------------------------------------------------------------

def _placed(placements, owner):
    return sorted({(p["host"], p["project"], p["kind"]) for (host, ses), p in placements.items()
                   if ses == owner})


def plan(items, ledger, self_host, here_hosts, placements, now, triage=None, frozen=0):
    """The whole import, decided: {report, lines}. `items` are raw katra and routed items in
    source order (quarantine and person/unknown already applied by `screen_items`), `ledger` the
    current fold, `placements` fold_placements' output, `triage` {id: "import"|"archive"}.
    `lines` are the events --apply would append, in order, and is empty while anything blocks."""
    triage = triage or {}
    counts = dict.fromkeys(COUNT_KEYS, 0)
    counts["frozen-duplicate"] = frozen
    conflicts, emit, homed_elsewhere, drift = [], [], [], []
    by_key, by_id = {}, {}
    links_home = {}
    for t in ledger["tasks"].values():
        for ln in t["links"]:
            if ln.startswith("import:"):
                links_home.setdefault(ln, t)
    here = set(here_hosts) | {self_host}

    def conflict(kind, it, **kw):
        conflicts.append(dict({"kind": kind, "at": it["at"]}, **kw))

    for it in items:
        sk = it["source_key"]
        if sk in by_key:
            counts["duplicate-row"] += 1
            continue
        hh = h(sk)
        tid = task_id(self_host, it["date"], sk)
        by_key[sk] = tid
        if tid in by_id and by_id[tid] != sk:
            conflict("id-collision", it, id=tid)
            continue
        by_id[tid] = sk
        owner = it["owners"][0]
        imp = "import:%s" % hh[:16]
        title, trunc = cap_title(it["raw_title"])
        if tid in ledger["tasks"]:
            counts["already-imported"] += 1
            if ledger["tasks"][tid]["title"] != title:
                drift.append({"id": tid, "at": it["at"]})
            rec = ledger["tasks"][tid]
            it = dict(it, _resume_handoff=rec)           # a crash between opened and handoff
        elif imp in links_home and links_home[imp]["home"] != self_host:
            homed_elsewhere.append({"id": links_home[imp]["id"], "at": it["at"]})
            continue
        places = _placed(placements, owner)
        if any(k == "personal" for _, _, k in places):
            counts["personal"] += 1
            continue
        if not places:
            conflict("no-placement", it, owner=owner, id=tid)
            project, to_host = None, None
        elif len({hst for hst, _, _ in places}) > 1:
            conflict("multi-placed", it, owner=owner, id=tid, hosts=sorted({x for x, _, _ in places}))
            project, to_host = None, None
        else:
            hst, pproj, _ = places[0]
            if it["store"] == "katra":
                if hst not in here:
                    counts["other-host"] += 1            # Q3: its owner's host imports it
                    continue
                project, to_host = it["project"], None
            else:
                project = pproj
                to_host = None if hst in here else hst
        if it["multi"]:
            conflict("multi-owner", it, owner=owner, id=tid)
        if project is not None and not K._project_ok(project):
            conflict("bad-project", it, id=tid)
            project = None
        if trunc:
            counts["truncated"] += 1
        if "_resume_handoff" in it:
            rec = it["_resume_handoff"]
            if to_host and rec["home"] == self_host and not rec["handoff"] and rec["state"] in K.OPEN_STATES:
                emit.append({"id": tid, "owner": owner, "project": rec["project"], "handoff_only": True,
                             "to_host": to_host, "at": it["at"], "store": it["store"]})
            continue
        if triage.get(tid) == "archive":
            counts["archived"] += 1
            continue
        links = [katra_link(it["remote"], it["slug"], hh) if it["store"] == "katra"
                 else "routed:%s" % hh[:16], imp]
        emit.append({"id": tid, "owner": owner, "project": project, "title": title, "links": links,
                     "next": NEXT_KATRA if it["store"] == "katra" else NEXT_ROUTED,
                     "to_host": to_host, "at": it["at"], "store": it["store"], "truncated": trunc})

    # R-d (Q1): existing open tasks on this home plus every candidate, per owner
    per_owner = {}
    for e in emit:
        if e.get("handoff_only"):
            continue
        per_owner.setdefault(e["owner"], []).append(e["id"])
    rd = []
    for owner in sorted(per_owner):
        existing = K._open_count(ledger, self_host, owner)
        total = existing + len(per_owner[owner])
        row = {"owner": owner, "existing_open": existing, "candidates": len(per_owner[owner]),
               "total": total, "over": max(0, total - K.MAX_OPEN_PER_OWNER), "ids": per_owner[owner]}
        rd.append(row)
        if row["over"]:
            conflicts.append({"kind": "over-limit", "owner": owner, "over": row["over"],
                              "ids": per_owner[owner]})
    for t in triage:
        if t not in by_id:
            drift.append({"id": t, "at": "triage", "reason": "triage-unknown-id"})

    # simulate: build each line with the S6 constructor and run stem-task's accept check
    before = K.digest(ledger)
    g = copy.deepcopy(ledger)
    lines = []
    for e in emit:
        if e["project"] is None:
            continue
        evs = []
        if not e.get("handoff_only"):
            evs.append(K.task_event(K.OPENED, now, e["project"],
                                    {"id": e["id"], "title": e["title"], "owner": e["owner"],
                                     "project": e["project"], "next": e["next"], "kind": KIND,
                                     "links": e["links"]}))
        if e["to_host"]:
            evs.append(K.task_event(K.HANDOFF, now, e["project"],
                                    {"id": e["id"], "to_host": e["to_host"], "to_owner": e["owner"]}))
        for ev in evs:
            why = K.would_reject(g, ev, self_host)
            if why:
                conflicts.append({"kind": "simulated-reject", "id": e["id"], "line": ev["state"],
                                  "reason": why, "at": e["at"]})
                continue
            K.fold([json.dumps(ev)], g, self_host)
            lines.append(ev)
    counts["emitted"] = sum(1 for e in lines if e["state"] == K.OPENED)
    counts["handoffs"] = sum(1 for e in lines if e["state"] == K.HANDOFF)
    report = {"host": self_host, "would_emit": [dict((k, v) for k, v in e.items() if k != "next")
                                                for e in emit],
              "counts": counts, "conflicts": conflicts, "homed_elsewhere": homed_elsewhere,
              "drift": drift, "rd": rd, "fold_digest_before": before, "fold_digest_after": K.digest(g),
              "ids_sha256": hashlib.sha256("\n".join(sorted(by_id)).encode()).hexdigest()}
    return {"report": report, "lines": [] if conflicts else lines, "planned_lines": lines}


def screen_items(items, counts, quarantined, unparseable):
    """Drop what is never emitted: quarantined titles (by locator), people, unknown owners."""
    out = []
    for it in items:
        why = screen(it["raw_title"])          # a slug is screened where it becomes a link
        if why:
            quarantined.append({"store": it["store"], "at": it["at"], "reason": why})
            counts["quarantined"] = counts.get("quarantined", 0) + 1
            continue
        title, _ = cap_title(it["raw_title"])
        if not title:
            unparseable.append({"store": it["store"], "at": it["at"], "reason": "empty-title"})
            continue
        if not it["owners"]:
            counts["unknown-owner"] = counts.get("unknown-owner", 0) + 1
            continue
        if it["owners"][0] == PERSON:
            counts["person"] = counts.get("person", 0) + 1
            continue
        if not K.OWNER_RE.match(it["owners"][0]):
            counts["unknown-owner"] = counts.get("unknown-owner", 0) + 1
            continue
        out.append(it)
    return out


# --- receipts and the cutover ------------------------------------------------------------------

def base_event(kind, now, msg, payload_key, payload):
    return {"ts": int(now), "session": "", "window": "", "state": kind, "msg": msg[:400], "cwd": "",
            "ntype": "", "source": IMPORT_SOURCE, "last_msg": "", payload_key: payload}


def applied_event(now, host, build, counts, sources, ids_sha256, before, after):
    return base_event(APPLIED, now, "stem-import applied on %s: %d tasks, %d handoffs"
                      % (host, counts.get("emitted", 0), counts.get("handoffs", 0)), "import",
                      {"host": host, "build": build, "as_of": int(now), "counts": counts,
                       "sources": [{"store": s["store"], "sha256": s["sha256"]} for s in sources],
                       "ids_sha256": ids_sha256, "fold_digest_before": before,
                       "fold_digest_after": after})


def cutover_event(now, host, date, receipts, routed=None):
    p = {"date": date, "hosts": [host], "import_receipts": receipts}
    if routed:
        p["routed"] = routed
    return base_event(CUT_RECORDED, now, "cutover recorded on %s for %s" % (host, date), "cutover", p)


def withdrawn_event(now, host, date):
    return base_event(CUT_WITHDRAWN, now, "cutover withdrawn on %s (%s)" % (host, date), "cutover",
                      {"date": date, "hosts": [host]})


def _own(ev):
    return ev.get("source") == IMPORT_SOURCE and not ev.get("origin")


def receipts(lines):
    """[import payload] of this host's import-applied lines (a mirrored one is not ours)."""
    out = []
    for line in lines:
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
        if APPLIED not in text:
            continue
        ev = C.parse_event(text)
        if ev and ev.get("state") == APPLIED and _own(ev) and isinstance(ev.get("import"), dict):
            out.append(ev["import"])
    return out


def cutover_state(lines):
    """The local cutover in force (its payload), or None: the last own recorded/withdrawn wins.
    The prefilter is `"cutover-` (design 6), for stem-board's todo refusal to share."""
    cur = None
    for line in lines:
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
        if '"cutover-' not in text:
            continue
        ev = C.parse_event(text)
        if not ev or not _own(ev) or not isinstance(ev.get("cutover"), dict):
            continue
        if ev.get("state") == CUT_RECORDED:
            cur = ev["cutover"]
        elif ev.get("state") == CUT_WITHDRAWN:
            cur = None
    return cur


def katra_drift(doing, ledger):
    """[(remote, slug)] of katra `doing` tasks with no ledger task by `import:` link and no
    `ledger:` key: the counted finding after cutover. `doing` is [(remote, slug, front_matter)]."""
    links = {ln for t in ledger["tasks"].values() for ln in t["links"]}
    return [(r, s) for r, s, fm in doing
            if not fm.get("ledger") and "import:%s" % h("katra\x1f%s\x1f%s" % (r, s))[:16] not in links]
