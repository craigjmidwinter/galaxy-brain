/* The operator console's page: fetch, render, repeat. Every request is a GET (and EventSource) except ONE:
   the chat button's POST /api/send, which carries {session, text, source} and X-Stem-Client, goes only on a
   click, and is decided by M.validateSend. Every route is documented in brainstem/docs/API.md, and text from
   the fleet is only ever put on the page with textContent. The logic is in console-model.js. */
(function () {
  "use strict";
  var M = window.ConsoleModel;
  var DEMO = /(^|[?&])demo=1(&|$)/.test(window.location.search);
  var POLL_MS = 5000, EVENTS_MAX = 400;
  var state = { fleet: null, federation: null, requests: null, queue: null, events: [], errors: {}, open: {} };
  /* Phone width: the agent tree starts collapsed (a manager with its agents is a <details>), because nesting costs
     width. A person's own open/close is remembered per manager, so the 5 s refresh never undoes it. */
  function narrow() {
    return typeof window.matchMedia === "function" && window.matchMedia("(max-width: 40rem)").matches;
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) { e.className = cls; }
    if (text !== undefined) { e.textContent = text; }
    return e;
  }
  /* A status glyph is decoration: the words beside it say the state, so a screen reader must not read "●" aloud. */
  function glyph(cls, ch) {
    var g = el("span", "glyph" + (cls ? " " + cls : ""), ch);
    g.setAttribute("aria-hidden", "true");
    return g;
  }
  function body(id) { var b = document.querySelector("#" + id + " .body"); b.textContent = ""; return b; }
  function note(parent, cls, text) { parent.appendChild(el("p", cls, text)); }

  function getJSON(path) {
    return fetch(path, { credentials: "same-origin", cache: "no-store" }).catch(function (e) {
      throw new Error("stemd is not answering (" + String((e && e.message) || e) + ")");
    }).then(function (r) {
      if (r.status === 401) { throw new Error("locked: unlock in the main UI first"); }
      if (!r.ok) {
        /* the error keeps stemd's JSON answer when there is one: the screen panel shows a runner's reason from it */
        return r.json().catch(function () { return null; }).then(function (b) {
          var e = new Error(path + " answered " + r.status); e.body = b; throw e;
        });
      }
      return r.json();
    });
  }

  function fillLine(parent, n) {
    parent.appendChild(glyph(n.state, n.glyph));
    parent.appendChild(el("span", "", n.session));
    parent.appendChild(el("span", "kind", n.kind));
    parent.appendChild(el("span", "kind " + n.state, n.label));
    return parent;
  }
  function agentLine(n) { return fillLine(el("li"), n); }

  function renderTree() {
    var b = body("tree");
    if (state.errors.fleet) { note(b, "err", state.errors.fleet); return; }
    if (!state.fleet) { note(b, "empty", "loading"); return; }
    var tree = M.buildTree(state.fleet.agents, state.requests && state.requests.requests);
    if (!tree.director && !tree.managers.length && !tree.unplaced.length) {
      note(b, "empty", "no agent sessions"); return;
    }
    var root = el("ul");
    var top = tree.director ? agentLine(tree.director) : el("li", "dim", "no director session (conductor)");
    var mgrs = el("ul");
    tree.managers.forEach(function (m) {
      var li = m.agents.length ? el("li") : agentLine(m.node);
      if (m.agents.length) {
        var sub = el("ul"); m.agents.forEach(function (a) { sub.appendChild(agentLine(a)); });
        var det = el("details"), sum = fillLine(el("summary"), m.node);
        sum.appendChild(el("span", "kind", m.agents.length + (m.agents.length === 1 ? " agent" : " agents")));
        det.appendChild(sum); det.appendChild(sub);
        var name = m.node.session;
        det.open = name in state.open ? state.open[name] : !narrow();
        det.addEventListener("toggle", function () { state.open[name] = det.open; });
        li.appendChild(det);
      }
      mgrs.appendChild(li);
    });
    if (tree.unplaced.length) {
      var u = el("li", "dim", "unplaced"); var us = el("ul");
      tree.unplaced.forEach(function (a) { us.appendChild(agentLine(a)); });
      u.appendChild(us); mgrs.appendChild(u);
    }
    top.appendChild(mgrs); root.appendChild(top); b.appendChild(root);
  }

  function renderMap() {
    var b = body("map");
    if (state.errors.federation) { note(b, "err", state.errors.federation); return; }
    if (!state.federation) { note(b, "empty", "loading"); return; }
    var rows = M.fleetMap(state.federation);
    if (!rows.length) { note(b, "empty", "no other runners configured"); return; }
    var ul = el("ul");
    rows.forEach(function (r) {
      var li = el("li", "runner");
      li.appendChild(glyph(r.reachable ? "done" : "silent", r.reachable ? "✓" : "◌"));
      li.appendChild(el("span", "sr", r.reachable ? "reachable " : "unreachable "));
      li.appendChild(el("span", "name", r.runner));
      li.appendChild(el("span", "dim", r.os));
      li.appendChild(el("span", "", r.reachable ? (r.live + " live of " + r.sessions + " sessions") : r.error));
      ul.appendChild(li);
    });
    b.appendChild(ul);
  }

  function renderJobs() {
    var b = body("jobs");
    var jobs = M.jobFeed(state.events, 30);
    if (state.errors.events) { note(b, "err", state.errors.events); }
    if (!jobs.length) {
      if (state.errors.events) { return; } note(b, "empty", DEMO ? "no job events" : "no job events since this page opened"); return; }
    var ul = el("ul");
    jobs.forEach(function (j) {
      var li = el("li", "job" + (j.terminal ? " terminal" : ""));
      li.appendChild(el("span", "state " + j.state, j.state.replace("job-", "")));
      li.appendChild(el("span", "id", " " + j.id));
      li.appendChild(el("span", "dim", " " + j.history.map(function (s) { return s.replace("job-", ""); }).join(" > ")));
      var note = M.jobNote(j);
      if (note) { li.appendChild(el("span", "dim", "  " + note)); }
      ul.appendChild(li);
    });
    b.appendChild(ul);
  }

  function renderAsks() {
    var b = body("asks");
    if (state.errors.requests) { note(b, "err", state.errors.requests); return; }
    if (!state.requests) { note(b, "empty", "loading"); return; }
    var rows = M.asksList(state.requests.requests, Date.now());
    if (!rows.length) { note(b, "empty", "nothing is waiting on you"); return; }
    var ul = el("ul");
    rows.forEach(function (a) {
      var li = el("li", "ask");
      li.appendChild(glyph("needs", "◌"));
      li.appendChild(el("span", "sr", "needs you: "));
      li.appendChild(el("span", "", (a.project || "(no project)") + "  "));
      li.appendChild(el("span", "dim", a.kind + (a.options ? ", " + a.options + " options" : "") + ", " + M.ago(a.ageS) + " ago" + (a.snoozed ? ", snoozed" : "")));
      li.appendChild(el("span", "text", a.text));
      ul.appendChild(li);
    });
    b.appendChild(ul);
  }

  function renderBar() {
    var t = M.topBar(state.fleet && state.fleet.agents, state.federation, state.requests && state.requests.requests);
    function stat(id, cls, glyph, n, label, unknown) {
      var s = document.getElementById(id); s.textContent = "";
      var g = el("span", unknown ? "dim" : cls, glyph + " "); g.setAttribute("aria-hidden", "true"); s.appendChild(g);
      s.appendChild(el("b", "", unknown ? "?" : String(n)));
      s.appendChild(el("span", "dim", " " + label + (unknown ? " (unavailable)" : "")));
    }
    /* a number whose source did not answer is "?", never a false zero */
    var noFleet = !!state.errors.fleet, noFed = !!state.errors.federation, noAsks = !!state.errors.requests;
    stat("stat-working", "working", "●", t.working, "working", noFleet);
    stat("stat-needs", "needs", "⚑", t.needs, "need you", noFleet);
    stat("stat-silent", "silent", "◌", t.silent, "silent", noFleet);
    stat("stat-asks", "needs", "◌", t.openAsks, "open asks", noAsks);
    stat("stat-runners", t.unreachable ? "silent" : "done", t.unreachable ? "◌" : "✓", t.runners - t.unreachable + "/" + t.runners, "runners reachable", noFed);
    document.getElementById("updated").textContent = "updated " + new Date().toLocaleTimeString();
  }

  /* ---- slice B: the chat box ---- */
  function chatStatus(text, cls) {
    var s = document.getElementById("chat-status");
    s.textContent = text; s.className = cls || "dim";
  }

  function renderChat() {
    var sel = document.getElementById("chat-session");
    var targets = M.chatTargets(state.fleet && state.fleet.agents);
    var keep = sel.value;
    sel.textContent = "";
    var first = el("option", "", targets.length ? "choose a session" :
      (state.errors.fleet ? "fleet unavailable: " + state.errors.fleet : "no sessions on this machine"));
    first.value = ""; sel.appendChild(first);
    targets.forEach(function (t) {
      var o = el("option", "", t.session + " (" + t.kind + ", " + t.label + ")" + (t.blocked ? " - blocked" : ""));
      o.value = t.session; sel.appendChild(o);
    });
    if (keep) { sel.value = keep; }
    var q = document.getElementById("chat-queue"); q.textContent = "";
    var view = M.queueView(state.queue);
    if (state.errors.queue) { q.appendChild(el("p", "err", state.errors.queue)); return; }
    if (view.waiting.length) {
      var ul = el("ul");
      view.waiting.forEach(function (m) {
        var li = el("li");
        li.appendChild(el("span", "dim", "waiting " + Math.round(m.waitingS) + "s for "));
        li.appendChild(el("span", "", m.session));
        if (m.why) { li.appendChild(el("span", "dim", " (" + m.why + ")")); }
        ul.appendChild(li);
      });
      q.appendChild(ul);
    }
    if (view.refused) { q.appendChild(el("p", "dim", view.refused + " recent refusal" + (view.refused === 1 ? "" : "s"))); }
  }

  function send() {
    var sel = document.getElementById("chat-session"), ta = document.getElementById("chat-text");
    var btn = document.getElementById("chat-send");
    if (btn.disabled) { return; }                    /* one send in flight at a time */
    var v = M.validateSend(sel.value, ta.value, M.chatTargets(state.fleet && state.fleet.agents));
    if (!v.ok) { chatStatus(v.error, "err"); return; }
    if (DEMO) { chatStatus("Demo: nothing is sent.", "dim"); return; }
    btn.disabled = true; chatStatus("sending", "dim");
    fetch("/api/send", { method: "POST", credentials: "same-origin", cache: "no-store",
        headers: { "Content-Type": "application/json", "X-Stem-Client": "console" },
        body: JSON.stringify(v.body) })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (b) { return { status: r.status, body: b }; });
      })
      .then(function (res) {
        var d = M.sendResult(res.status, res.body);
        chatStatus(d.text, d.ok ? "done" : "err");
        if (d.ok) { ta.value = ""; poll(); }
      })
      .catch(function (e) { chatStatus("not sent: " + String(e.message || e), "err"); })
      .then(function () { btn.disabled = false; });
  }

  /* ---- slice D: a session's screen, read-only, OFF until the box is ticked ----
     Off, it makes no request at all. On, it GETs /api/screen/<session> (a documented, read-only route) for the one
     chosen session on each refresh, and puts what M.screenText keeps (text, nothing else) in the <pre> by
     textContent. It never types, never answers, never sends a key. */
  function screenEls() {
    return { on: document.getElementById("screen-on"), sel: document.getElementById("screen-session"),
             pre: document.getElementById("screen-text"), status: document.getElementById("screen-status") };
  }
  function renderScreen() {
    var s = screenEls();
    if (!s.on || !s.sel || !s.pre || !s.status) { return; }
    var keep = s.sel.value, targets = M.screenTargets(state.fleet && state.fleet.agents, state.federation);
    s.sel.textContent = "";
    var first = el("option", "", targets.length ? "choose a session" : "no sessions");
    first.value = ""; s.sel.appendChild(first);
    targets.forEach(function (t) {
      var o = el("option", "", t.label); o.value = t.key;
      if (t.disabled) { o.disabled = true; }
      s.sel.appendChild(o);
    });
    if (keep) { s.sel.value = keep; }
    var v = state.screen;
    if (DEMO) { s.pre.textContent = ""; s.status.textContent = "Demo: no screen is read."; return; }
    if (!s.on.checked) { s.pre.textContent = ""; s.status.textContent = "off: tick the box to read one session's screen"; return; }
    if (!s.sel.value) { s.pre.textContent = ""; s.status.textContent = "choose a session"; return; }
    if (!v || v.session !== s.sel.value) { s.status.textContent = "loading"; return; }
    if (v.error) { s.pre.textContent = ""; s.status.textContent = v.error; return; }
    s.pre.textContent = v.text; s.status.textContent = v.meta;
  }
  function pullScreen() {
    var s = screenEls();
    if (DEMO || !s.on || !s.sel || !s.on.checked || !s.sel.value) { return Promise.resolve(); }
    var key = s.sel.value;
    return getJSON("/api/screen/" + encodeURIComponent(key)).then(function (j) {
      var v = M.screenText(j); v.session = key; state.screen = v;
    }).catch(function (e) {
      var v = e && e.body && e.body.error ? M.screenText(e.body) : { error: String((e && e.message) || e) };
      v.session = key; state.screen = v;
    });
  }
  function screenChanged() { renderScreen(); pullScreen().then(renderScreen); }

  /* ---- slice E: a session's transcript, read-only, OFF until the box is ticked ----
     Same shape as slice D: off, no request; on, GET /api/transcript/<session>?limit=40 (documented, read-only) for the
     one chosen session on each refresh, shown by textContent as M.transcriptView lays it out (role, kind, text;
     never the file path, never a thinking part). This machine's sessions only: the route reads local transcripts. */
  function transcriptEls() {
    return { on: document.getElementById("transcript-on"), sel: document.getElementById("transcript-session"),
             pre: document.getElementById("transcript-text"), status: document.getElementById("transcript-status") };
  }
  function renderTranscript() {
    var s = transcriptEls();
    if (!s.on || !s.sel || !s.pre || !s.status) { return; }
    var keep = s.sel.value, targets = M.chatTargets(state.fleet && state.fleet.agents);
    s.sel.textContent = "";
    var first = el("option", "", targets.length ? "choose a session" : "no sessions on this machine");
    first.value = ""; s.sel.appendChild(first);
    targets.forEach(function (t) { var o = el("option", "", t.session); o.value = t.session; s.sel.appendChild(o); });
    if (keep) { s.sel.value = keep; }
    var v = state.transcript;
    if (DEMO) { s.pre.textContent = ""; s.status.textContent = "Demo: no transcript is read."; return; }
    if (!s.on.checked) { s.pre.textContent = ""; s.status.textContent = "off: tick the box to read one session's transcript"; return; }
    if (!s.sel.value) { s.pre.textContent = ""; s.status.textContent = "choose a session"; return; }
    if (!v || v.session !== s.sel.value) { s.status.textContent = "loading"; return; }
    if (v.error) { s.pre.textContent = ""; s.status.textContent = v.error; return; }
    s.pre.textContent = v.text; s.status.textContent = v.meta;
  }
  function pullTranscript() {
    var s = transcriptEls();
    if (DEMO || !s.on || !s.sel || !s.on.checked || !s.sel.value) { return Promise.resolve(); }
    var key = s.sel.value;
    return getJSON("/api/transcript/" + encodeURIComponent(key) + "?limit=" + M.TRANSCRIPT_LIMIT).then(function (j) {
      var v = M.transcriptView(j); v.session = key; state.transcript = v;
    }).catch(function (e) {
      var v = e && e.body && e.body.error ? M.transcriptView(e.body) : { error: String((e && e.message) || e) };
      v.session = key; state.transcript = v;
    });
  }
  function transcriptChanged() { renderTranscript(); pullTranscript().then(renderTranscript); }

  function render() {
    renderBar(); renderTree(); renderMap(); renderJobs(); renderAsks(); renderChat(); renderScreen(); renderTranscript();
  }

  function pull(key, path) {
    return getJSON(path).then(function (j) { state[key] = j; delete state.errors[key]; })
      .catch(function (e) { state.errors[key] = String(e.message || e); });
  }
  function poll() {
    Promise.all([pull("fleet", "/api/fleet"), pull("federation", "/api/federation"),
                 pull("requests", "/api/requests"), pull("queue", "/api/queue"), pullScreen(),
                 pullTranscript()]).then(render);
  }

  function stream() {
    if (typeof EventSource !== "function") { return; }
    var es = new EventSource("/events");
    /* EventSource reconnects by itself: say so while it is down, and stop saying it the moment it is back */
    es.onerror = function () { state.errors.events = "the event stream is disconnected; job events resume when it reconnects"; renderJobs(); };
    es.onopen = function () { delete state.errors.events; renderJobs(); };
    es.onmessage = function (m) {
      try { state.events.push(JSON.parse(m.data)); } catch (e) { return; }
      if (state.events.length > EVENTS_MAX) { state.events.splice(0, state.events.length - EVENTS_MAX); }
      renderJobs();
    };
  }

  function start() {
    document.getElementById("chat-send").addEventListener("click", send);
    var sc = screenEls();
    if (sc.on && sc.sel) { sc.on.addEventListener("change", screenChanged); sc.sel.addEventListener("change", screenChanged); }
    var tr = transcriptEls();
    if (tr.on && tr.sel) { tr.on.addEventListener("change", transcriptChanged); tr.sel.addEventListener("change", transcriptChanged); }
    if (DEMO) {
      var b = document.getElementById("banner");
      b.hidden = false; b.textContent = "Sample data: invented names, not a real fleet. Remove ?demo=1 for the live console.";
      state.fleet = M.SAMPLE.fleet; state.federation = M.SAMPLE.federation;
      state.requests = { requests: M.sampleRequests(Date.now()) }; state.events = M.SAMPLE.events.slice();
      render(); return;
    }
    poll(); window.setInterval(poll, POLL_MS); stream();
  }
  start();
})();
