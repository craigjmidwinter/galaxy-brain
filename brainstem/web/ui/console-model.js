/* The operator console's model: pure functions from what the documented routes return to what the page
   shows. No DOM, no network, so node can test every rule (tools/console_model_test.js).

   Sources, and only these (brainstem/docs/API.md): GET /api/fleet, /api/federation, /api/requests,
   /api/health, and the /events stream. The console is READ-ONLY: nothing here builds a request body. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) { module.exports = factory(); }
  else { root.ConsoleModel = factory(); }
})(this, function () {
  "use strict";

  /* BRAND.md's status glyph set: blue working, red "needs you", amber idle, green done. `silent`
     (dead, stalled, never-started) is the red the cockpit already uses for "nothing is happening
     here"; `unknown` is muted. */
  var STATES = {
    working: { glyph: "●", label: "working" },
    needs:   { glyph: "◌", label: "needs you" },
    idle:    { glyph: "◌", label: "idle" },
    done:    { glyph: "✓", label: "done" },
    silent:  { glyph: "◌", label: "silent" },
    unknown: { glyph: "○", label: "unknown" }
  };

  var JOB_STATES = ["job-queued", "job-unassigned", "job-refused", "job-claimed", "job-running",
                    "job-done", "job-failed", "job-cancel-requested", "job-cancelled"];
  var JOB_TERMINAL = ["job-done", "job-failed", "job-unassigned", "job-refused", "job-cancelled"];

  /* One agent row of /api/fleet -> a state key. `pane` is the live footer class; `cc_state` is what the
     session's own hooks last said. A session that says done and sits at a prompt is done, not idle. */
  function stateOf(agent) {
    var pane = (agent && agent.pane) || "";
    if (pane === "dialog") { return "needs"; }
    if (pane === "working") { return "working"; }
    if (pane === "stalled" || pane === "dead" || pane === "never-started") { return "silent"; }
    if (pane === "prompt-idle") { return (agent.cc_state === "done") ? "done" : "idle"; }
    return "unknown";
  }

  function kindOf(agent) {
    var h = String((agent && agent.harness) || "").toLowerCase();
    return (h === "claude" || h === "codex") ? h : (h || "agent");
  }

  function tally(agents) {
    var t = { working: 0, needs: 0, idle: 0, done: 0, silent: 0, unknown: 0, total: 0 };
    (agents || []).forEach(function (a) {
      if (a && a.viewer) { return; }
      t[stateOf(a)] += 1; t.total += 1;
    });
    return t;
  }

  /* THE TREE. director -> managers -> agents, from documented fields only. The rule is one function so
     the design can replace it: the director is the session named `directorName` (default "conductor");
     a manager is a session named for a project that has an open ask; an agent belongs to the manager
     whose project name it starts with ("<project>-..."); the rest are `unplaced`. */
  function buildTree(agents, requests, opts) {
    opts = opts || {};
    var directorName = opts.director || "conductor";
    var projects = {};
    (requests || []).forEach(function (r) { if (r && r.project) { projects[r.project] = true; } });
    var names = Object.keys(projects).sort();
    var rows = (agents || []).filter(function (a) { return a && !a.viewer && a.session; });
    var tree = { director: null, managers: [], unplaced: [] };
    var byName = {};
    rows.forEach(function (a) { if (!(a.session in byName)) { byName[a.session] = a; } });
    if (byName[directorName]) { tree.director = node(byName[directorName]); }
    var managerOf = {};
    names.forEach(function (p) {
      if (p !== directorName && byName[p]) {
        var m = { name: p, node: node(byName[p]), agents: [] };
        tree.managers.push(m); managerOf[p] = m;
      }
    });
    Object.keys(byName).sort().forEach(function (s) {
      if (s === directorName || managerOf[s]) { return; }
      var owner = null;
      names.forEach(function (p) {
        if (managerOf[p] && s.indexOf(p + "-") === 0 && (!owner || p.length > owner.length)) { owner = p; }
      });
      if (owner) { managerOf[owner].agents.push(node(byName[s])); }
      else { tree.unplaced.push(node(byName[s])); }
    });
    return tree;
  }

  function node(a) {
    var s = stateOf(a);
    return { session: a.session, kind: kindOf(a), state: s, glyph: STATES[s].glyph,
             label: STATES[s].label, note: a.note || "" };
  }

  /* /api/federation -> one row per runner, unreachable ones kept and said so (never silently dropped). */
  function fleetMap(fed) {
    return ((fed && fed.runners) || []).map(function (r) {
      var sessions = r.sessions || [];
      return { runner: r.runner, host: r.host || "", os: r.os || "", reachable: !!r.reachable,
               error: r.reachable ? "" : (r.error || "unreachable"), sessions: sessions.length,
               live: sessions.filter(function (s) { return s.live; }).length };
    });
  }

  /* The /events lines -> the job lifecycle: one row per job, newest first. A line is the parsed JSON
     event; anything that is not a job event is ignored (expect states the schema does not list). */
  function jobFeed(events, limit) {
    var jobs = {}, order = [];
    (events || []).forEach(function (e) {
      if (!e || JOB_STATES.indexOf(e.state) < 0 || typeof e.session !== "string") { return; }
      var id = e.session.indexOf("job/") === 0 ? e.session.slice(4) : e.session;
      if (!(id in jobs)) { jobs[id] = { id: id, history: [] }; order.push(id); }
      var j = jobs[id];
      j.state = e.state; j.ts = e.ts || 0; j.source = e.source || ""; j.msg = e.msg || "";
      j.terminal = JOB_TERMINAL.indexOf(e.state) >= 0;
      if (j.history.indexOf(e.state) < 0) { j.history.push(e.state); }
    });
    var out = order.map(function (id) { return jobs[id]; });
    out.sort(function (a, b) { return (b.ts - a.ts) || (a.id < b.id ? 1 : -1); });
    return out.slice(0, limit || 50);
  }

  /* /api/requests -> read-only rows. `opened` is ISO 8601 here (epoch on /api/asks). */
  function asksList(requests, nowMs) {
    return (requests || []).map(function (r) {
      var t = Date.parse(r.opened || "");
      return { id: r.id, project: r.project || "", kind: r.kind || "", text: r.text || "",
               options: (r.options || []).length,
               ageS: isNaN(t) ? null : Math.max(0, Math.round(((nowMs || Date.now()) - t) / 1000)),
               snoozed: !!r.snoozed_until };
    });
  }

  function ago(s) {
    if (s === null || s === undefined) { return "?"; }
    if (s < 90) { return s + "s"; }
    if (s < 5400) { return Math.round(s / 60) + "m"; }
    if (s < 172800) { return Math.round(s / 3600) + "h"; }
    return Math.round(s / 86400) + "d";
  }

  /* The top bar: the tally BRAND.md names (a red flag with N waiting on you) plus fleet reach. */
  function topBar(agents, fed, requests) {
    var t = tally(agents), map = fleetMap(fed);
    return { working: t.working, needs: t.needs, silent: t.silent, total: t.total,
             openAsks: (requests || []).length, runners: map.length,
             unreachable: map.filter(function (r) { return !r.reachable; }).length };
  }

  /* ---- slice B: chat. The ONE write the console makes: POST /api/send {session, text}, queued behind
     the daemon's guard (refused on a dialog, held while a turn runs). Everything the page may send is
     decided here, so the rule is one tested function. ---- */
  var SEND_MAX_CHARS = 2000;   /* the daemon's limit is 16000 bytes; the console asks for far less */

  /* Sessions a message may be typed into: this machine's own agent sessions. A session on another runner
     takes no input from here (gbd has no route that accepts any), so none is offered. */
  function chatTargets(agents) {
    return (agents || []).filter(function (a) { return a && !a.viewer && a.session; }).map(function (a) {
      var n = node(a);
      n.blocked = n.state === "needs" ? "on a permission prompt: answer it first, the daemon refuses a message there" : "";
      return n;
    }).sort(function (a, b) { return a.session < b.session ? -1 : 1; });
  }

  /* What the page may send, or why not. The body carries only {session, text, source}. */
  function validateSend(session, text, targets) {
    var t = String(text === undefined || text === null ? "" : text).trim();
    if (!session) { return { ok: false, error: "pick a session" }; }
    var known = (targets || []).filter(function (x) { return x.session === session; })[0];
    if (!known) { return { ok: false, error: "that session is not one this console can send to" }; }
    if (!t) { return { ok: false, error: "write a message first" }; }
    if (t.length > SEND_MAX_CHARS) {
      return { ok: false, error: "message is " + t.length + " characters; the console sends at most " + SEND_MAX_CHARS };
    }
    return { ok: true, body: { session: session, text: t, source: "console" } };
  }

  /* The daemon's answer to a send, in words. Every refusal says which gate refused. */
  function sendResult(status, body) {
    body = body || {};
    if (status === 200 && body.queued) {
      return { ok: true, text: "queued for " + body.queued.session + " (message " + body.queued.id + "); it is typed when the session is free" };
    }
    var why = body.error || ("the daemon answered " + status);
    if (status === 401) { return { ok: false, text: "locked: unlock in the main UI first (" + why + ")" }; }
    if (status === 403) { return { ok: false, text: "refused by a gate (403): " + why }; }
    if (status === 413) { return { ok: false, text: "refused: the message is too large (413)" }; }
    if (status === 415) { return { ok: false, text: "refused: wrong content type (415)" }; }
    if (status === 421) { return { ok: false, text: "refused: this host name is not allowed (421)" }; }
    if (status === 429) { return { ok: false, text: "refused: slow down (429)" }; }
    return { ok: false, text: "not sent: " + why };
  }

  /* GET /api/queue -> what is waiting to be typed and what was just refused. */
  function queueView(q) {
    q = q || {};
    return {
      waiting: (q.queue || []).map(function (m) { return { id: m.id, session: m.session, text: m.text || "",
        waitingS: m.waiting || 0, why: m.why || "", stuck: !!m.stuck, source: m.source || "" }; }),
      refused: (q.refused || []).length
    };
  }

  /* NEUTRAL SAMPLE DATA, for ?demo=1: invented names only, never a real fleet's. */
  var SAMPLE = {
    fleet: { agents: [
      { session: "conductor", harness: "claude", pane: "prompt-idle", cc_state: "done" },
      { session: "project-a", harness: "claude", pane: "working" },
      { session: "project-a-reviewer", harness: "codex", pane: "dialog" },
      { session: "project-a-builder", harness: "claude", pane: "working" },
      { session: "project-b", harness: "codex", pane: "prompt-idle" },
      { session: "project-b-tests", harness: "claude", pane: "stalled" },
      { session: "scratch", harness: "claude", pane: "unknown" }] },
    federation: { runners: [
      { runner: "host-a", host: "host-a.example.test", os: "linux", reachable: true,
        sessions: [{ session: "project-a", live: true }, { session: "project-b", live: true }] },
      { runner: "host-b", host: "host-b.example.test", os: "windows", reachable: true,
        sessions: [{ session: "project-a-builder", live: true }] },
      { runner: "host-c", host: "host-c.example.test", os: "linux", reachable: false,
        error: "bearer not granted", sessions: [] }] },
    requests: [
      { id: "20260101-aaaaaa", kind: "choose", project: "project-a", text: "Ship the release candidate?",
        opened: "2026-01-01T10:00:00Z", options: ["yes", "no"] },
      { id: "20260101-bbbbbb", kind: "answer", project: "project-b", text: "Which fixture set should the tests use?",
        opened: "2026-01-01T11:30:00Z" }],
    events: [
      { ts: 1767261600, session: "job/20260101-100000-aaaa01", state: "job-queued", source: "conductor", msg: "queued for host-a" },
      { ts: 1767261605, session: "job/20260101-100000-aaaa01", state: "job-claimed", source: "runner/host-a", msg: "claimed by host-a" },
      { ts: 1767261610, session: "job/20260101-100000-aaaa01", state: "job-running", source: "runner/host-a", msg: "running on host-a" },
      { ts: 1767261700, session: "job/20260101-100000-aaaa01", state: "job-done", source: "runner/host-a", msg: "done on host-a in 90s" },
      { ts: 1767261720, session: "job/20260101-101200-bbbb02", state: "job-queued", source: "conductor", msg: "queued for host-b" },
      { ts: 1767261800, session: "job/20260101-101200-bbbb02", state: "job-failed", source: "runner/host-b", msg: "failed on host-b: exit 1" }]
  };

  /* The sample asks with `opened` relative to now, so a demo never reads "332d ago". */
  /* ---- slice D: a session's screen, read-only, OFF until the operator ticks the box ----
     stemd already filters a screen (SGR colour kept; every other escape, C0 except \n \t, DEL and C1, and the
     Unicode format controls removed; brainstem/docs/API.md). The console keeps NOTHING but text: SGR goes too,
     anything that got through is removed again here, and the result only ever reaches the page by textContent. */
  var SCREEN_ESC = new RegExp("\x1b\\[[0-?]*[ -/]*[@-~]" +              // CSI, SGR included
                              "|\x1b\\][^\x07\x1b]*(?:\x07|\x1b\\\\)?" +  // OSC (a title, a link)
                              "|\x1b[PX^_][^\x1b]*(?:\x1b\\\\)?" +     // DCS, SOS, PM, APC
                              "|\x1b[ -/]*[0-~]?" +                      // any other escape, or a lone ESC
                              "|[\x00-\x08\x0b-\x1f\x7f-\x9f]" +     // C0 except \t \n, DEL, C1
                              "|[\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "g");  // bidi and BOM
  function screenText(payload) {
    if (!payload || typeof payload !== "object") { return { error: "no screen in the answer" }; }
    if (payload.error) {
      /* a session on another runner: stemd says which runner, and why (withheld, unreachable, refused) */
      var why = payload.reason && String(payload.reason) !== String(payload.error) ? " (" + payload.reason + ")" : "";
      return { error: (payload.remote && payload.runner ? "runner " + payload.runner + ": " : "") +
                      String(payload.error).replace(SCREEN_ESC, "") + String(why).replace(SCREEN_ESC, "") };
    }
    var meta = [];
    if (payload.cols && payload.rows) { meta.push(payload.cols + "x" + payload.rows); }
    meta.push("read-only");
    if (payload.truncated) { meta.push("truncated"); }
    return { text: String(payload.text == null ? "" : payload.text).replace(SCREEN_ESC, ""), meta: meta.join(", ") };
  }

  /* What the screen picker offers: this machine's sessions, then each REACHABLE runner's as "name@runner" (stemd's
     /api/screen/<name>@<runner> proxies to that runner, read-only), and an unreachable runner as one entry that
     cannot be picked and says why, so a runner that is down is visible and breaks nothing else. */
  function screenTargets(agents, fed) {
    var out = chatTargets(agents).map(function (t) { return { key: t.session, label: t.session }; });
    ((fed && fed.runners) || []).forEach(function (r) {
      if (!r || !r.runner) { return; }
      if (!r.reachable) {
        out.push({ key: "", label: r.runner + ": unreachable (" + (r.error || "no reason given") + ")", disabled: true });
        return;
      }
      (r.sessions || []).forEach(function (s) {
        if (s && s.session) { out.push({ key: s.session + "@" + r.runner, label: s.session + " on " + r.runner }); }
      });
    });
    return out;
  }

  /* ---- slice E: a session's transcript, read-only, OFF until the operator ticks the box ----
     stemd's /api/transcript/<session> answers {turns: [{role, ts, parts: [{kind, text, name, error}]}], source, how,
     more, why}. The console shows role, kind and text only: never `source` (a file path in this machine's home),
     never a thinking part, and every string goes through the same filter as a screen before textContent. */
  var TRANSCRIPT_TEXT_MAX = 400;
  function transcriptView(payload) {
    if (!payload || typeof payload !== "object") { return { error: "no transcript in the answer" }; }
    if (payload.error) { return { error: String(payload.error).replace(SCREEN_ESC, "") }; }
    var clean = function (t, max) {
      t = String(t == null ? "" : t).replace(SCREEN_ESC, "");
      return max && t.length > max ? t.slice(0, max) + " ..." : t;
    };
    var lines = [];
    (payload.turns || []).forEach(function (turn) {
      if (!turn || typeof turn !== "object") { return; }
      var role = clean(turn.role || "?", 20);
      (turn.parts || []).forEach(function (p) {
        if (!p || typeof p !== "object" || p.kind === "thinking") { return; }
        if (p.kind === "tool") { lines.push(role + "  tool " + clean(p.name || "tool", 60) + ": " + clean(p.text, TRANSCRIPT_TEXT_MAX)); }
        else if (p.kind === "result") { lines.push(role + "  result" + (p.error ? " (error)" : "") + ": " + clean(p.text, TRANSCRIPT_TEXT_MAX)); }
        else { lines.push(role + "  " + clean(p.text)); }
      });
    });
    var meta = [lines.length + " part" + (lines.length === 1 ? "" : "s"), "read-only"];
    if (payload.more) { meta.push("older turns not shown"); }
    return { text: lines.join("\n\n"), meta: meta.join(", ") };
  }

  /* ASK LINKS. An ask id in transcript text becomes a link only when it names an ask the page has loaded: the open
     inbox (GET /api/asks) and what was decided (GET /api/decided). askIndex folds the two; linkAsks splits a string
     into plain text and {id, text} pieces. Never a guess: an unknown id, or a short hex that two asks share, stays text.
     An id inside a URL or a longer word (a path, a hash, a query value) is not an id. */
  var ASK_RE = /(\d{8}-[0-9a-f]{6})|([0-9a-f]{6})/g;
  var BEFORE_NOT = /[A-Za-z0-9_\-\/.@#=&?%+~$]/;
  var AFTER_NOT = /[A-Za-z0-9_\-\/@=]/;

  function askIndex(asksBody, decidedBody) {
    var byId = {}, byHex = {};
    var put = function (rec) {
      byId[rec.id] = rec;
      var hex = rec.id.slice(9);
      if (!byHex[hex]) { byHex[hex] = []; }
      if (byHex[hex].indexOf(rec.id) < 0) { byHex[hex].push(rec.id); }
    };
    ((asksBody && asksBody.asks) || []).forEach(function (a) {
      if (!a || !/^\d{8}-[0-9a-f]{6}$/.test(String(a.id || ""))) { return; }
      put({ id: a.id, text: a.text || "", project: a.project || "", by: a.by || "",
            status: a.state === "ask-acked" ? "seen" : "open", opened: a.opened || null, at: a.changed || a.opened || null,
            snoozedUntil: typeof a.snoozed_until === "number" ? a.snoozed_until : 0 });
    });
    /* A resolved ask is terminal, so the decided record wins over a stale open one. `resolver` is only on an ask closed
       by an answer (the signed /respond writes it); a bare `stem-ask --resolve` records no answer. */
    ((decidedBody && decidedBody.decided) || []).forEach(function (d) {
      if (!d || d.type !== "ask-resolved" || !/^\d{8}-[0-9a-f]{6}$/.test(String(d.id || ""))) { return; }
      put({ id: d.id, text: d.text || "", project: d.project || "", by: "",
            status: d.resolver ? "answered" : "resolved", resolver: d.resolver || "",
            opened: d.asked_at || null, at: d.decided_at || null });
    });
    var key = Object.keys(byId).sort().map(function (k) { return k + ":" + byId[k].status; }).join(",");
    return { byId: byId, byHex: byHex, key: key };
  }

  function inUrl(text, start, end) {
    var a = start, b = end;
    while (a > 0 && !/\s/.test(text.charAt(a - 1))) { a -= 1; }
    while (b < text.length && !/\s/.test(text.charAt(b))) { b += 1; }
    var tok = text.slice(a, b).toLowerCase();
    return tok.indexOf("://") >= 0 || tok.indexOf("www.") >= 0;
  }

  function linkAsks(text, index) {
    text = String(text == null ? "" : text);
    if (!index || !index.byId) { return [text]; }
    var out = [], last = 0, m;
    ASK_RE.lastIndex = 0;
    while ((m = ASK_RE.exec(text)) !== null) {
      var s = m.index, e = s + m[0].length;
      var prev = s > 0 ? text.charAt(s - 1) : "", next = text.charAt(e);
      if (prev && BEFORE_NOT.test(prev)) { continue; }
      if (next && (AFTER_NOT.test(next) || (next === "." && /[A-Za-z0-9]/.test(text.charAt(e + 1))))) { continue; }
      if (inUrl(text, s, e)) { continue; }
      var id = null;
      if (m[1]) { id = index.byId[m[1]] ? m[1] : null; }
      else { var hits = index.byHex[m[2]] || []; id = hits.length === 1 ? hits[0] : null; }
      if (!id) { continue; }
      if (s > last) { out.push(text.slice(last, s)); }
      out.push({ id: id, text: m[0] });
      last = e;
    }
    if (last < text.length || !out.length) { out.push(text.slice(last)); }
    return out;
  }

  /* OPEN ASKS PER SESSION, from GET /api/asks. Grouped by the record's `project` (the session an ask is filed under,
     what the inbox shows as its owner and what the rail's badge already counts), oldest first. Acked asks are still
     open. An unreadable inbox groups nothing. */
  function openAsksBySession(asksBody) {
    var out = {};
    if (!asksBody || asksBody.available === false) { return out; }
    (asksBody.asks || []).forEach(function (a) {
      if (!a || !a.id || !a.project || a.state === "ask-resolved") { return; }
      (out[a.project] = out[a.project] || []).push(a);
    });
    Object.keys(out).forEach(function (k) {
      out[k].sort(function (x, y) { return (x.opened || 0) - (y.opened || 0) || (x.id < y.id ? -1 : 1); });
    });
    return out;
  }

  /* ---- THE INBOX'S FIND (cockpit asks, Part A): every ask addressable, searchable and filterable ----
     The state is one object, {ask, inbox, q, f, session}, and it lives in the URL hash so a link reproduces it:
       #ask=<id>                          open the Inbox at that ask
       #asks?q=<text>&f=open,today&s=<session>&ask=<id>
     `f` is the status chips that are on (open, snoozed, today); absent means the default (open and snoozed: every open
     ask, the Inbox as it always was), present and empty means none, which shows every ask the page holds. `s` is the
     session the "this session" chip pinned, kept by name so the link means the same thing on another screen. */
  var ASK_ID = /^\d{8}-[0-9a-f]{6}$/;
  var FIND_FILTERS = ["open", "snoozed", "today"];
  var FIND_DEFAULT = ["open", "snoozed"];

  function findState(o) {
    o = o || {};
    var f = Array.isArray(o.f) ? FIND_FILTERS.filter(function (k) { return o.f.indexOf(k) >= 0; }) : FIND_DEFAULT.slice();
    return { ask: ASK_ID.test(String(o.ask || "")) ? String(o.ask) : null, inbox: !!o.inbox,
             q: String(o.q == null ? "" : o.q).slice(0, 200), f: f, session: String(o.session || "").slice(0, 200) };
  }

  function parseAskHash(hash) {
    var h = String(hash == null ? "" : hash).replace(/^#/, "");
    var rest = null, out = {};
    if (/^asks(?:$|[?&])/.test(h)) { rest = h.slice(4).replace(/^[?&]/, ""); out.inbox = true; }
    else if (/^ask=/.test(h)) { rest = h; }
    if (rest === null) { return findState({}); }
    rest.split("&").forEach(function (pair) {
      if (!pair) { return; }
      var i = pair.indexOf("="), k = i < 0 ? pair : pair.slice(0, i), v = i < 0 ? "" : pair.slice(i + 1);
      try { v = decodeURIComponent(v.replace(/\+/g, " ")); } catch (e) { return; }   // a broken escape is dropped, not thrown
      if (k === "ask") { out.ask = v; }
      else if (k === "q") { out.q = v; }
      else if (k === "s") { out.session = v; }
      else if (k === "f") { out.f = v ? v.split(",") : []; }
    });
    var st = findState(out);
    st.inbox = true;                    // any #ask or #asks link opens the Inbox
    return st;
  }

  function buildAskHash(st) {
    st = findState(st);
    var isDefault = st.f.length === FIND_DEFAULT.length && FIND_DEFAULT.every(function (k) { return st.f.indexOf(k) >= 0; });
    if (st.ask && !st.q && !st.session && isDefault) { return "#ask=" + st.ask; }
    var parts = [];
    if (st.q) { parts.push("q=" + encodeURIComponent(st.q)); }
    if (!isDefault) { parts.push("f=" + st.f.join(",")); }
    if (st.session) { parts.push("s=" + encodeURIComponent(st.session)); }
    if (st.ask) { parts.push("ask=" + st.ask); }
    return "#asks" + (parts.length ? "?" + parts.join("&") : "");
  }

  /* An ask's class for the chips: open, snoozed (open, with a snooze still running) or closed. `nowS` is epoch seconds. */
  function askClass(rec, nowS) {
    if (!rec) { return "closed"; }
    if (rec.status !== "open" && rec.status !== "seen") { return "closed"; }
    return rec.snoozedUntil && rec.snoozedUntil > nowS ? "snoozed" : "open";
  }

  /* The start of the viewer's local day, epoch seconds: "answered today" is today where the operator is sitting. */
  function dayStart(nowMs) {
    var d = new Date(nowMs);
    d.setHours(0, 0, 0, 0);
    return Math.floor(d.getTime() / 1000);
  }

  /* GET /api/requests -> {id: [option text]}: option text is known only for asks that route lists (open, typed ones). */
  function optionsById(requestsBody) {
    var out = {};
    ((requestsBody && requestsBody.requests) || []).forEach(function (r) {
      if (r && typeof r.id === "string" && Array.isArray(r.options)) {
        out[r.id] = r.options.map(function (o) { return String(o == null ? "" : o); });
      }
    });
    return out;
  }

  /* Every whitespace-separated term of `q` (case folded) must appear in the id, the question, the session, who asked or
     an option's text. An empty query matches everything. */
  function askMatches(rec, q, options) {
    var terms = String(q || "").toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) { return true; }
    var hay = ["ask:" + rec.id, rec.text, rec.project, rec.by].concat((options && options[rec.id]) || [])
      .join("\n").toLowerCase();
    return terms.every(function (t) { return hay.indexOf(t) >= 0; });
  }

  /* The Inbox's list: the index filtered by the find state. ctx = {now (epoch s), dayStart (epoch s), options, keep}.
     `keep` is the ask the operator opened: it is ALWAYS listed, flagged `kept` when the filter alone would hide it, so a
     click never lands on nothing. The order, in three bands:
       1. NEW: open asks opened in the 24 h before `ctx.now`, newest first, each row flagged `fresh`. With a long backlog
          an oldest-first list put every new ask at the very bottom, where it was never seen;
       2. the other open asks, oldest first (the oldest is the one ignored longest);
       3. closed asks, newest first.
     Ties break by id. A snoozed ask is never `fresh`: the operator has seen it and put it off, so it stays in band 2.
     `opened` and `ctx.now` are epoch seconds. Without `ctx.now` there is no clock to measure against and so no band 1.
     -> {rows: [{rec, cls, kept, fresh}], hidden: how many the filter left out}. */
  var FRESH_S = 24 * 3600;
  function filterAsks(index, st, ctx) {
    st = findState(st); ctx = ctx || {};
    var nowS = ctx.now || 0, start = ctx.dayStart || 0, rows = [], hidden = 0;
    var recs = index && index.byId ? Object.keys(index.byId).map(function (k) { return index.byId[k]; }) : [];
    recs.forEach(function (rec) {
      var cls = askClass(rec, nowS);
      var statusOk = !st.f.length || (cls === "closed" ? st.f.indexOf("today") >= 0 && (rec.at || 0) >= start
                                                       : st.f.indexOf(cls) >= 0);
      var ok = statusOk && (!st.session || rec.project === st.session) && askMatches(rec, st.q, ctx.options);
      var fresh = cls === "open" && nowS > 0 && typeof rec.opened === "number" && rec.opened > 0
                  && nowS - rec.opened < FRESH_S;
      if (ok) { rows.push({ rec: rec, cls: cls, kept: false, fresh: fresh }); }
      else if (ctx.keep && rec.id === ctx.keep) { rows.push({ rec: rec, cls: cls, kept: true, fresh: fresh }); }
      else { hidden += 1; }
    });
    var band = function (r) { return r.cls === "closed" ? 2 : r.fresh ? 0 : 1; };
    rows.sort(function (a, b) {
      var ba = band(a), bb = band(b);
      if (ba !== bb) { return ba - bb; }
      var byId = a.rec.id < b.rec.id ? -1 : 1;
      if (ba === 2) { return ((b.rec.at || 0) - (a.rec.at || 0)) || byId; }
      if (ba === 0) { return (b.rec.opened - a.rec.opened) || byId; }
      return ((a.rec.opened || 0) - (b.rec.opened || 0)) || byId;
    });
    return { rows: rows, hidden: hidden };
  }

  /* Opening an ask by id: "found" (in the index), "wait" (nothing loaded yet: the load in flight decides), "refetch" (not
     in what is loaded: read /api/asks and a wider /api/decided once), "unknown" (still not there after that refetch),
     or "invalid" (not an ask id at all). */
  function resolveAsk(id, index, refetched) {
    if (!ASK_ID.test(String(id || ""))) { return "invalid"; }
    if (!index || !index.byId) { return "wait"; }
    if (index.byId[id]) { return "found"; }
    return refetched ? "unknown" : "refetch";
  }

  function sampleRequests(nowMs) {
    var ages = [2 * 3600, 30 * 60];
    return SAMPLE.requests.map(function (r, i) {
      var c = {}; Object.keys(r).forEach(function (k) { c[k] = r[k]; });
      c.opened = new Date((nowMs || Date.now()) - ages[i % ages.length] * 1000).toISOString();
      return c;
    });
  }

  /* A job's message minus its leading state word: "failed on host-b" after a "failed" label is one word too many. */
  function jobNote(j) {
    var label = String(j.state || "").replace("job-", "");
    var msg = String(j.msg || "");
    return msg.toLowerCase().indexOf(label + " ") === 0 ? msg.slice(label.length + 1) : msg;
  }

  /* After the cockpit rail is rebuilt (LAP 6, verifier pass 3 N1): which control takes the focus back. `before` and
     `after` are the focus keys (row:<s>, plus:<s>, disc:<group>) of the rail's controls in order, `focused` the index
     that had focus before. The same key at the same position among its duplicates, else its first; -1 when the key is
     gone (the row left the rail), so focus is not moved to an unrelated row. */
  function refocusIndex(before, focused, after) {
    var key = (before || [])[focused];
    if (key == null) { return -1; }
    var nth = 0, i;
    for (i = 0; i < focused; i += 1) { if (before[i] === key) { nth += 1; } }
    var hits = [];
    for (i = 0; i < (after || []).length; i += 1) { if (after[i] === key) { hits.push(i); } }
    if (!hits.length) { return -1; }
    return nth < hits.length ? hits[nth] : hits[0];
  }


  /* ---- the cloud panel (GET /api/cloud, read only) ------------------------------------------------------
     cloudView turns the route's answer into what the cockpit's Cloud section shows. Rules, each tested:
       * A number the daemon sent as null is "—", NEVER "$0.00": an unread cost is not a zero.
       * `at` is the file's own time. "updated N min ago" counts from it; stale (the daemon says so, or the
         answer is older than STALE_S here) greys the header and adds the word "stale".
       * The bar draws spent, then committed stacked after it, against the cap. ASSUMPTION, flagged: if
         the tooling's committed_usd already INCLUDES spent_usd the bar overstates; the numbers beside the
         bar are always the file's own and are never summed.
       * A box shows its `name` as its host label (the runner's name once admitted) and its i- id only as
         secondary text; an empty lane is a dash. Every string is for textContent, never HTML. */
  var CLOUD_STALE_S = 15 * 60;

  function money(v) {
    return typeof v === "number" && isFinite(v) ? "$" + v.toFixed(2) : "—";
  }

  function cloudTime(v) {            // an ISO-8601 string (or epoch seconds) -> ms, or null
    if (typeof v === "number" && isFinite(v)) { return v * 1000; }
    if (typeof v !== "string") { return null; }
    var t = Date.parse(v);
    return isNaN(t) ? null : t;
  }

  /* Seconds -> "58m 12s" under an hour, "2h 05m" under a day, "3d 4h" beyond. */
  function span(sec) {
    sec = Math.max(0, Math.floor(sec));
    if (sec < 3600) { return Math.floor(sec / 60) + "m " + (sec % 60 < 10 ? "0" : "") + (sec % 60) + "s"; }
    if (sec < 86400) { return Math.floor(sec / 3600) + "h " + (Math.floor(sec / 60) % 60 < 10 ? "0" : "") + (Math.floor(sec / 60) % 60) + "m"; }
    return Math.floor(sec / 86400) + "d " + (Math.floor(sec / 3600) % 24) + "h";
  }

  /* TTL left, counting down: { text, secs, low }. `low` is the last 10 minutes. No expiry -> "—". */
  function countdown(expiresAt, nowMs) {
    var t = cloudTime(expiresAt);
    if (t === null) { return { text: "—", secs: null, low: false }; }
    var left = Math.floor((t - nowMs) / 1000);
    if (left <= 0) { return { text: "expired", secs: 0, low: true }; }
    return { text: span(left) + " left", secs: left, low: left <= 600 };
  }

  function uptime(launchedAt, nowMs) {
    var t = cloudTime(launchedAt);
    return t === null || t > nowMs ? "—" : span((nowMs - t) / 1000);
  }

  function pct(v, cap) {
    return typeof v === "number" && isFinite(v) && typeof cap === "number" && cap > 0
      ? Math.max(0, Math.min(100, v / cap * 100)) : null;
  }

  /* The bar: spent then committed, in percent of the cap (each 0..100, together at most 100). With no cap
     there is no bar (a bar needs a whole), only the numbers. */
  function cloudBar(spent, committed, cap) {
    var sp = pct(spent, cap), cm = pct(committed, cap);
    var haveBar = sp !== null || cm !== null;
    if (haveBar) {
      sp = sp === null ? 0 : sp;
      cm = cm === null ? 0 : Math.min(cm, 100 - sp);
    }
    return { show: haveBar, spentPct: haveBar ? sp : 0, committedPct: haveBar ? cm : 0,
             over: typeof cap === "number" && typeof spent === "number" && spent > cap,
             text: money(spent) + " spent · " + money(committed) + " committed · " + money(cap) + " cap" };
  }

  /* STOP (the one cloud write). The typed phrase is "stop " and the box's name (its id when it has none),
     exactly what stemd's request_stop expects (_stem_cloud.stop_phrase): the cost so far is shown beside the
     question, not typed, because it moves while the dialog is open. A box can be stopped from here only when
     it has a well-formed instance id, the page is not showing stale or failed status, and no stop has been
     recorded for it. `outcome` is the reaper's word from stops[], shown as it was written. */
  var INSTANCE_ID = /^i-[0-9a-f]{8,17}$/;

  function stopPhrase(box) { return "stop " + (box.name || box.id || ""); }

  function stopMatches(typed, box) { return typeof typed === "string" && typed.trim() === stopPhrase(box); }

  function stopNote(stops, id) {
    var mine = (Array.isArray(stops) ? stops : []).filter(function (s) { return s && s.id === id; });
    if (!mine.length) { return ""; }
    var s = mine[mine.length - 1];
    return "stop: " + (s.outcome ? String(s.outcome) : "requested") + (s.requester ? " \u00b7 by " + s.requester : "");
  }

  function cloudView(data, nowMs, failed) {
    if (failed || !data || typeof data !== "object") {
      return { kind: "unavailable", text: "cloud status unavailable: " + (failed ? String(failed) : "no answer"), boxes: [] };
    }
    if (data.available !== true) {
      return { kind: "unavailable", text: "cloud status unavailable: " + String(data.reason || "unknown"), boxes: [] };
    }
    var at = cloudTime(data.at), ageS = at === null ? null : Math.max(0, Math.floor((nowMs - at) / 1000));
    var stale = data.stale === true || ageS === null || ageS > CLOUD_STALE_S;
    var updated = ageS === null ? "update time unknown"
      : ageS < 60 ? "updated just now" : "updated " + Math.floor(ageS / 60) + " min ago";
    var boxes = (Array.isArray(data.boxes) ? data.boxes : []).map(function (b) {
      var left = countdown(b.expires_at, nowMs);
      var note = stopNote(data.stops, b.id);
      return { name: b.name || b.id || "—", id: b.id || "", type: b.type || "—",
               lane: b.lane ? b.lane : "—", state: b.state || "", uptime: uptime(b.launched_at, nowMs),
               ttl: left.text, ttlLow: left.low, cost: money(b.cost_so_far_usd),
               phrase: stopPhrase(b), stopNote: note,
               canStop: !note && !stale && INSTANCE_ID.test(b.id || "") };
    });
    return { kind: boxes.length ? "ok" : "empty", stale: stale, updated: updated + (stale ? " · stale" : ""),
             error: data.error === true ? String(data.error_text || "AWS read failed") : "",
             bar: cloudBar(data.spent_usd, data.committed_usd, data.cap_usd),
             emptyText: "no cloud machines running", boxes: boxes };
  }


  return { refocusIndex: refocusIndex, sampleRequests: sampleRequests, jobNote: jobNote, STATES: STATES, JOB_STATES: JOB_STATES, JOB_TERMINAL: JOB_TERMINAL, stateOf: stateOf,
           kindOf: kindOf, tally: tally, buildTree: buildTree, fleetMap: fleetMap, jobFeed: jobFeed,
           asksList: asksList, ago: ago, topBar: topBar, SAMPLE: SAMPLE, SEND_MAX_CHARS: SEND_MAX_CHARS,
           chatTargets: chatTargets, validateSend: validateSend, sendResult: sendResult, queueView: queueView,
           screenText: screenText, screenTargets: screenTargets, transcriptView: transcriptView,
           askIndex: askIndex, linkAsks: linkAsks, openAsksBySession: openAsksBySession,
           parseAskHash: parseAskHash, buildAskHash: buildAskHash, findState: findState, askClass: askClass,
           dayStart: dayStart, optionsById: optionsById, askMatches: askMatches, filterAsks: filterAsks,
           resolveAsk: resolveAsk, FIND_DEFAULT: FIND_DEFAULT,
           TRANSCRIPT_LIMIT: 40,
           cloudView: cloudView, cloudBar: cloudBar, countdown: countdown, money: money, CLOUD_STALE_S: CLOUD_STALE_S,
           stopPhrase: stopPhrase, stopMatches: stopMatches, stopNote: stopNote };
});
