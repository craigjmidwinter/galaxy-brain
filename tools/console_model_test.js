// node --test tools/console_model_test.js
// The operator console's model rules, and a smoke render of its demo mode on a minimal fake DOM.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const UI = path.join(__dirname, "..", "brainstem", "web", "ui");
const M = require(path.join(UI, "console-model.js"));

test("state of an agent: the BRAND glyph set", () => {
  assert.strictEqual(M.stateOf({ pane: "working" }), "working");
  assert.strictEqual(M.stateOf({ pane: "dialog" }), "needs");
  assert.strictEqual(M.stateOf({ pane: "prompt-idle" }), "idle");
  assert.strictEqual(M.stateOf({ pane: "prompt-idle", cc_state: "done" }), "done");
  for (const p of ["stalled", "dead", "never-started"]) assert.strictEqual(M.stateOf({ pane: p }), "silent");
  assert.strictEqual(M.stateOf({ pane: "something-new" }), "unknown");
  assert.strictEqual(M.stateOf({}), "unknown");
  assert.deepStrictEqual([M.STATES.working.glyph, M.STATES.done.glyph], ["●", "✓"]);
});

test("tally ignores viewers and counts the rest once", () => {
  const t = M.tally([{ pane: "working" }, { pane: "dialog" }, { pane: "dialog", viewer: true }, { pane: "dead" }]);
  assert.deepStrictEqual([t.working, t.needs, t.silent, t.total], [1, 1, 1, 3]);
});

test("kind: claude, codex, or the harness as given", () => {
  assert.strictEqual(M.kindOf({ harness: "Claude" }), "claude");
  assert.strictEqual(M.kindOf({ harness: "codex" }), "codex");
  assert.strictEqual(M.kindOf({}), "agent");
});

test("tree: director, managers named for a project with an open ask, agents by prefix, the rest unplaced", () => {
  const S = M.SAMPLE;
  const tree = M.buildTree(S.fleet.agents, S.requests);
  assert.strictEqual(tree.director.session, "conductor");
  assert.deepStrictEqual(tree.managers.map(m => m.name), ["project-a", "project-b"]);
  assert.deepStrictEqual(tree.managers[0].agents.map(a => a.session), ["project-a-builder", "project-a-reviewer"]);
  assert.deepStrictEqual(tree.managers[1].agents.map(a => a.session), ["project-b-tests"]);
  assert.deepStrictEqual(tree.unplaced.map(a => a.session), ["scratch"]);
  assert.strictEqual(tree.managers[0].agents[1].kind, "codex");
});

test("tree: no director session and no asks is still a tree, never a throw", () => {
  const tree = M.buildTree([{ session: "x", pane: "working" }], []);
  assert.strictEqual(tree.director, null);
  assert.deepStrictEqual(tree.unplaced.map(a => a.session), ["x"]);
  assert.deepStrictEqual(M.buildTree(null, null), { director: null, managers: [], unplaced: [] });
});

test("tree: the longest project name owns an agent; a manager is never also an agent; viewers dropped", () => {
  const asks = [{ project: "p" }, { project: "p-sub" }];
  const tree = M.buildTree([{ session: "p", pane: "working" }, { session: "p-sub", pane: "working" },
    { session: "p-sub-x", pane: "idle" }, { session: "p-y", pane: "idle" }, { session: "p-v", viewer: true }], asks);
  assert.deepStrictEqual(tree.managers.map(m => [m.name, m.agents.map(a => a.session)]),
    [["p", ["p-y"]], ["p-sub", ["p-sub-x"]]]);
});

test("fleet map keeps an unreachable runner and says why", () => {
  const rows = M.fleetMap(M.SAMPLE.federation);
  assert.deepStrictEqual(rows.map(r => [r.runner, r.reachable, r.sessions, r.live]),
    [["host-a", true, 2, 2], ["host-b", true, 1, 1], ["host-c", false, 0, 0]]);
  assert.strictEqual(rows[2].error, "bearer not granted");
  assert.strictEqual(M.fleetMap({ runners: [{ runner: "r", reachable: false }] })[0].error, "unreachable");
  assert.deepStrictEqual(M.fleetMap(null), []);
});

test("job feed: one row per job, history in order, terminal flagged, newest first, other events ignored", () => {
  const jobs = M.jobFeed(M.SAMPLE.events.concat([{ ts: 9999999999, session: "s", state: "session-state" }, null]));
  assert.deepStrictEqual(jobs.map(j => [j.id, j.state, j.terminal]),
    [["20260101-101200-bbbb02", "job-failed", true], ["20260101-100000-aaaa01", "job-done", true]]);
  assert.deepStrictEqual(jobs[1].history, ["job-queued", "job-claimed", "job-running", "job-done"]);
  const running = M.jobFeed([{ ts: 1, session: "job/j1", state: "job-queued" }, { ts: 2, session: "job/j1", state: "job-running" }]);
  assert.strictEqual(running[0].terminal, false);
  assert.strictEqual(M.jobFeed(M.SAMPLE.events, 1).length, 1);
});

test("asks: ISO opened to an age; a bad date is unknown, not NaN", () => {
  const now = Date.parse("2026-01-01T12:00:00Z");
  const rows = M.asksList(M.SAMPLE.requests, now);
  assert.deepStrictEqual(rows.map(r => [r.project, r.ageS, r.options]), [["project-a", 7200, 2], ["project-b", 1800, 0]]);
  assert.strictEqual(M.asksList([{ id: "x", opened: "nonsense" }], now)[0].ageS, null);
  assert.deepStrictEqual([M.ago(30), M.ago(600), M.ago(7200), M.ago(300000), M.ago(null)], ["30s", "10m", "2h", "3d", "?"]);
});

test("sample asks are relative to now (never 332d ago); a job note drops its leading state word", () => {
  const now = Date.parse("2026-11-29T12:00:00Z");
  const rows = M.asksList(M.sampleRequests(now), now);
  assert.deepStrictEqual(rows.map(r => r.ageS), [7200, 1800]);
  assert.strictEqual(M.jobNote({ state: "job-failed", msg: "failed on host-b: exit 1" }), "on host-b: exit 1");
  assert.strictEqual(M.jobNote({ state: "job-done", msg: "done on host-a in 90s" }), "on host-a in 90s");
  assert.strictEqual(M.jobNote({ state: "job-queued", msg: "queued for host-a" }), "for host-a");
  assert.strictEqual(M.jobNote({ state: "job-running", msg: "running on a runner" }), "on a runner");
  assert.strictEqual(M.jobNote({ state: "job-failed", msg: "exit 1 on host-b" }), "exit 1 on host-b");
  assert.strictEqual(M.jobNote({ state: "job-failed" }), "");
});

test("top bar: working, need-you, silent, asks, runners reachable", () => {
  const S = M.SAMPLE;
  assert.deepStrictEqual(M.topBar(S.fleet.agents, S.federation, S.requests),
    { working: 2, needs: 1, silent: 1, total: 7, openAsks: 2, runners: 3, unreachable: 1 });
  assert.strictEqual(M.topBar(null, null, null).runners, 0);
});

test("the sample data is invented: no real-looking host, person or project", () => {
  const text = JSON.stringify(M.SAMPLE);
  assert.ok(!/\b(?:\d{1,3}\.){3}\d{1,3}\b/.test(text), "no IP address");
  assert.ok(!/@/.test(text), "no email");
  for (const h of text.match(/"host":"[^"]+"/g)) assert.ok(/example\.test"$/.test(h), h);
});

// ---- slice B: the chat -----------------------------------------------------------------------------
test("chat targets: this machine's agent sessions, sorted, a dialog marked blocked, viewers dropped", () => {
  const t = M.chatTargets(M.SAMPLE.fleet.agents.concat([{ session: "zz-viewer", viewer: true, pane: "working" }]));
  assert.deepStrictEqual(t.map(x => x.session), ["conductor", "project-a", "project-a-builder",
    "project-a-reviewer", "project-b", "project-b-tests", "scratch"]);
  assert.match(t.find(x => x.session === "project-a-reviewer").blocked, /permission prompt/);
  assert.strictEqual(t.find(x => x.session === "project-a").blocked, "");
  assert.deepStrictEqual(M.chatTargets(null), []);
});

test("validateSend: only {session, text, source}, trimmed, and every refusal named", () => {
  const t = M.chatTargets(M.SAMPLE.fleet.agents);
  assert.deepStrictEqual(M.validateSend("project-a", "  hello  ", t),
    { ok: true, body: { session: "project-a", text: "hello", source: "console" } });
  assert.match(M.validateSend("", "x", t).error, /pick a session/);
  assert.match(M.validateSend("host-a", "x", t).error, /not one this console can send to/);
  assert.match(M.validateSend("project-a", "   \n ", t).error, /write a message/);
  assert.match(M.validateSend("project-a", undefined, t).error, /write a message/);
  assert.strictEqual(M.validateSend("project-a", "x".repeat(M.SEND_MAX_CHARS), t).ok, true);
  assert.match(M.validateSend("project-a", "x".repeat(M.SEND_MAX_CHARS + 1), t).error, /at most 2000/);
  assert.deepStrictEqual(Object.keys(M.validateSend("project-a", "x", t).body).sort(), ["session", "source", "text"]);
});

test("sendResult: queued in words; each gate that refuses is named", () => {
  assert.match(M.sendResult(200, { queued: { id: "m1", session: "project-a" } }).text, /queued for project-a \(message m1\)/);
  assert.strictEqual(M.sendResult(200, { queued: { id: "m1", session: "s" } }).ok, true);
  for (const [status, re] of [[401, /locked/], [403, /refused by a gate \(403\)/], [413, /too large/], [415, /content type/],
                              [421, /host name/], [429, /slow down/], [400, /not sent: no such session/]]) {
    const r = M.sendResult(status, { error: status === 400 ? "no such session" : "why" });
    assert.strictEqual(r.ok, false, String(status));
    assert.match(r.text, re, String(status));
  }
  assert.match(M.sendResult(500, null).text, /answered 500/);
});

// ---- psmux: window and pane ids repeat per session, so a send names the SESSION, never an id --------
// The daemon holds the qualified target (=session:index for a window, =session:index.pane for a pane).
// The page must neither send nor show one, and must say a refusal in words rather than drop it.
test("pane-form fleet rows: the target field changes nothing the page sends, and never reaches the body", () => {
  const agents = [
    { session: "alpha", pane: "idle", window: "@1", target: "=alpha:1.0" },
    { session: "beta", pane: "idle", window: "@1", target: "=beta:1.0" },
    { session: "gamma", pane: "idle", window: "@1", target: "=gamma:1" },   // the window form
  ];
  const t = M.chatTargets(agents);
  assert.deepStrictEqual(t.map(x => x.session), ["alpha", "beta", "gamma"]);
  for (const x of t) assert.ok(!/[@%=]/.test(JSON.stringify(x)), "no id or qualified target in the row: " + JSON.stringify(x));
  for (const s of ["alpha", "beta", "gamma"]) {
    const v = M.validateSend(s, "hi", t);
    assert.deepStrictEqual(v.body, { session: s, text: "hi", source: "console" });
  }
});

test("a send the daemon refuses because ids repeat is shown in words, and the text is kept", () => {
  const why = "window or pane ids repeat across sessions on this server (psmux), so the id for alpha could be a different " +
              "session's pane: refused";
  const r = M.sendResult(400, { error: why });
  assert.strictEqual(r.ok, false);
  assert.match(r.text, /^not sent: window or pane ids repeat across sessions/);
  assert.deepStrictEqual(M.queueView({ queue: [], refused: [{ session: "alpha", why }] }).refused, 1);
});

test("queueView: what waits, and how many refusals", () => {
  const v = M.queueView({ queue: [{ id: "a", session: "s", text: "t", waiting: 4.2, why: "composer busy", stuck: false }], refused: [{}, {}] });
  assert.deepStrictEqual([v.waiting.length, v.waiting[0].why, v.refused], [1, "composer busy", 2]);
  assert.deepStrictEqual(M.queueView(null), { waiting: [], refused: 0 });
});

// ---- the page, in demo mode, on a minimal fake DOM -------------------------------------------------
function fakeDom() {
  const byId = {}, sections = {};
  function node(tag) {
    const n = { tag, className: "", _text: "", children: [], hidden: false,
      get textContent() { return this._text + this.children.map(c => c.textContent).join(""); },
      set textContent(v) { this._text = String(v); this.children = []; },
      appendChild(c) { this.children.push(c); return c; }, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, addEventListener() {}, value: "", disabled: false };
    return n;
  }
  for (const id of ["stat-working", "stat-needs", "stat-silent", "stat-asks", "stat-runners", "updated", "banner",
                    "chat-session", "chat-text", "chat-send", "chat-status", "chat-queue"]) byId[id] = node("span");
  for (const id of ["tree", "map", "jobs", "asks"]) { const b = node("div"); sections[id] = b; }
  return {
    createElement: node,
    getElementById: id => byId[id],
    querySelector: sel => sections[sel.replace(/^#/, "").replace(/ \.body$/, "")],
    _byId: byId, _sections: sections };
}

test("demo mode renders every panel from the sample, with the banner, using textContent only", () => {
  const document = fakeDom();
  const win = { location: { search: "?demo=1" }, ConsoleModel: M, setInterval() { throw new Error("demo must not poll"); } };
  const ctx = { window: win, document, fetch() { throw new Error("demo must not fetch"); },
                EventSource: function () { throw new Error("demo must not stream"); }, Date, Promise, String };
  vm.runInNewContext(fs.readFileSync(path.join(UI, "console.js"), "utf8"), ctx);
  const s = document._sections;
  assert.match(s.tree.textContent, /conductor/);
  assert.match(s.tree.textContent, /project-a-reviewer.*codex.*needs you/s);
  assert.match(s.tree.textContent, /unplaced/);
  assert.match(s.map.textContent, /host-c.*bearer not granted/s);
  assert.match(s.jobs.textContent, /failed.*20260101-101200-bbbb02/s);
  assert.match(s.asks.textContent, /Ship the release candidate\?/);
  assert.match(document._byId["stat-needs"].textContent, /1 need you/);
  assert.match(document._byId["stat-runners"].textContent, /2\/3 runners reachable/);
  assert.match(document._byId["chat-session"].textContent, /project-a-reviewer \(codex, needs you\) - blocked/);
  assert.strictEqual(document._byId.banner.hidden, false);
  assert.match(document._byId.banner.textContent, /Sample data/);
});


// ---- the chat button, live mode, on a fake DOM and a recording fetch -----------------------------------
function chatPage(responses) {
  const handlers = {}, byId = {}, secs = {};
  function node(tag) {
    return { tag, className: "", _t: "", value: "", disabled: false, hidden: false, children: [],
      get textContent() { return this._t + this.children.map(c => c.textContent).join(""); },
      set textContent(v) { this._t = String(v); this.children = []; },
      appendChild(c) { this.children.push(c); return c; }, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; },
      addEventListener(ev, fn) { handlers[(this.id || "") + ":" + ev] = fn; } };
  }
  for (const id of ["stat-working", "stat-needs", "stat-silent", "stat-asks", "stat-runners", "updated", "banner",
                    "chat-session", "chat-text", "chat-send", "chat-status", "chat-queue"]) { byId[id] = node("x"); byId[id].id = id; }
  for (const id of ["tree", "map", "jobs", "asks"]) secs[id] = node("div");
  const calls = [];
  const doc = { createElement: node, getElementById: i => byId[i], querySelector: s => secs[s.replace(/^#/, "").replace(/ \.body$/, "")] };
  const fetchFn = (path, opts) => {
    calls.push({ path, opts: opts || {} });
    if (path === "/api/send") {
      const r = responses.send;
      return Promise.resolve({ ok: r.status < 400, status: r.status, json: () => Promise.resolve(r.body) });
    }
    const body = { "/api/fleet": M.SAMPLE.fleet, "/api/federation": M.SAMPLE.federation,
      "/api/requests": { requests: M.SAMPLE.requests }, "/api/queue": { queue: [], refused: [] } }[path];
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
  };
  const win = { location: { search: responses.demo ? "?demo=1" : "" }, ConsoleModel: M, setInterval() {} };
  vm.runInNewContext(fs.readFileSync(path.join(UI, "console.js"), "utf8"),
    { window: win, document: doc, fetch: fetchFn, Date, Promise, String, JSON });
  return { byId, calls, click: () => handlers["chat-send:click"]() };
}
const tick = () => new Promise(r => setTimeout(r, 20));

test("chat: a click posts exactly {session, text, source} to /api/send with the CSRF header, once", async () => {
  const p = chatPage({ send: { status: 200, body: { queued: { id: "m42", session: "project-a" } } } });
  await tick();
  p.byId["chat-session"].value = "project-a"; p.byId["chat-text"].value = "  please run the tests ";
  p.click(); await tick();
  const posts = p.calls.filter(c => c.opts.method);
  assert.strictEqual(posts.length, 1);
  assert.strictEqual(posts[0].path, "/api/send");
  assert.strictEqual(posts[0].opts.method, "POST");
  assert.strictEqual(posts[0].opts.headers["X-Stem-Client"], "console");
  assert.strictEqual(posts[0].opts.headers["Content-Type"], "application/json");
  assert.strictEqual(posts[0].opts.credentials, "same-origin");
  assert.deepStrictEqual(JSON.parse(posts[0].opts.body), { session: "project-a", text: "please run the tests", source: "console" });
  assert.match(p.byId["chat-status"].textContent, /queued for project-a \(message m42\)/);
  assert.strictEqual(p.byId["chat-text"].value, "", "a sent message leaves the box");
  assert.strictEqual(p.byId["chat-send"].disabled, false);
});

test("chat: a refusal is shown, the text stays, and nothing is sent when validation fails", async () => {
  const p = chatPage({ send: { status: 403, body: { error: "cross-site POST" } } });
  await tick();
  p.byId["chat-session"].value = "project-a"; p.byId["chat-text"].value = "hello";
  p.click(); await tick();
  assert.match(p.byId["chat-status"].textContent, /refused by a gate \(403\): cross-site POST/);
  assert.strictEqual(p.byId["chat-text"].value, "hello", "a refused message is not lost");
  const before = p.calls.filter(c => c.opts.method).length;
  p.byId["chat-text"].value = "   "; p.click(); await tick();
  assert.strictEqual(p.calls.filter(c => c.opts.method).length, before, "an empty message sends nothing");
  assert.match(p.byId["chat-status"].textContent, /write a message first/);
  p.byId["chat-session"].value = "no-such"; p.byId["chat-text"].value = "x"; p.click(); await tick();
  assert.strictEqual(p.calls.filter(c => c.opts.method).length, before, "an unknown session sends nothing");
});

test("chat: one send at a time, and demo mode sends nothing at all", async () => {
  const p = chatPage({ send: { status: 200, body: { queued: { id: "m1", session: "project-a" } } } });
  await tick();
  p.byId["chat-session"].value = "project-a"; p.byId["chat-text"].value = "one";
  p.click(); p.click(); await tick();
  assert.strictEqual(p.calls.filter(c => c.opts.method).length, 1, "the second click while in flight is ignored");
  const d = chatPage({ demo: true, send: { status: 200, body: {} } });
  d.byId["chat-session"].value = "project-a"; d.byId["chat-text"].value = "demo";
  d.click(); await tick();
  assert.strictEqual(d.calls.length, 0, "demo mode makes no request at all");
  assert.match(d.byId["chat-status"].textContent, /Demo: nothing is sent/);
});

// ---- empty and error states: every panel says what is wrong, and a number never lies --------------------
// One page on a fake DOM, a fetch that answers per route as told (a body, a status, or a network failure) and an
// EventSource the test drives. `routes` maps a path to {status, body} or {reject: "message"}.
function statePage(routes, withStream, narrowScreen) {
  const byId = {}, secs = {};
  function node(tag) {
    return { tag, className: "", _t: "", value: "", disabled: false, hidden: false, children: [],
      get textContent() { return this._t + this.children.map(c => c.textContent).join(""); },
      set textContent(v) { this._t = String(v); this.children = []; },
      appendChild(c) { this.children.push(c); return c; }, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; },
      addEventListener(ev, fn) { (this.on = this.on || {})[ev] = fn; } };
  }
  for (const id of ["stat-working", "stat-needs", "stat-silent", "stat-asks", "stat-runners", "updated", "banner",
                    "chat-session", "chat-text", "chat-send", "chat-status", "chat-queue"]) byId[id] = node("x");
  for (const id of ["tree", "map", "jobs", "asks"]) secs[id] = node("div");
  const doc = { createElement: node, getElementById: i => byId[i], querySelector: s => secs[s.replace(/^#/, "").replace(/ \.body$/, "")] };
  const fetchFn = (p) => {
    const r = routes[p];
    if (!r) { return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) }); }
    if (r.reject) { return Promise.reject(new Error(r.reject)); }
    return Promise.resolve({ ok: r.status < 400, status: r.status, json: () => Promise.resolve(r.body) });
  };
  const streams = [];
  function ES(url) { this.url = url; streams.push(this); }
  let refresh = null;
  const win = { location: { search: "" }, ConsoleModel: M, setInterval(fn) { refresh = fn; } };
  if (narrowScreen !== undefined) { win.matchMedia = () => ({ matches: narrowScreen }); }
  vm.runInNewContext(fs.readFileSync(path.join(UI, "console.js"), "utf8"),
    { window: win, document: doc, fetch: fetchFn, Date, Promise, String, JSON, EventSource: withStream ? ES : undefined });
  const txt = id => secs[id].textContent;
  const find = (tag) => { const out = []; (function walk(n) { if (n.tag === tag) out.push(n); (n.children || []).forEach(walk); })(secs.tree); return out; };
  return { byId, secs, txt, streams, find, refresh: () => refresh() };
}
const OK = (body) => ({ status: 200, body });
const EMPTY = { "/api/fleet": OK({ agents: [] }), "/api/federation": OK({ runners: [] }),
                "/api/requests": OK({ requests: [] }), "/api/queue": OK({ queue: [], refused: [] }) };
const withRoutes = (over) => Object.assign({}, EMPTY, over);

test("empty states: nothing running, nothing configured, nothing waiting, no events", async () => {
  const p = statePage(EMPTY, true);
  await tick();
  assert.match(p.txt("tree"), /no agent sessions/);
  assert.match(p.txt("map"), /no other runners configured/);
  assert.match(p.txt("asks"), /nothing is waiting on you/);
  assert.match(p.txt("jobs"), /no job events since this page opened/);
  assert.match(p.byId["chat-session"].textContent, /no sessions on this machine/);
  assert.match(p.byId["stat-working"].textContent, /0 working/, "a real zero is shown as a zero");
  assert.doesNotMatch(p.byId["stat-working"].textContent, /unavailable/);
  for (const id of ["tree", "map", "asks", "jobs"]) assert.doesNotMatch(p.txt(id), /answered|not answering|disconnected/, id);
});

test("stemd up but gbd absent: the runner is listed unreachable with the reason, the rest of the page is fine", async () => {
  const fed = { runners: [{ runner: "node-b", os: "linux", reachable: false, error: "connection refused", sessions: [] }] };
  const p = statePage(withRoutes({ "/api/federation": OK(fed) }), true);
  await tick();
  assert.match(p.txt("map"), /node-b/);
  assert.match(p.txt("map"), /connection refused/);
  assert.match(p.byId["stat-runners"].textContent, /0\/1 runners reachable/);
  assert.match(p.txt("tree"), /no agent sessions/, "the local panels are not touched by a remote failure");
});

for (const [route, panel, label] of [["/api/fleet", "tree", "fleet"], ["/api/federation", "map", "federation"],
                                     ["/api/requests", "asks", "requests"]]) {
  test("a 500 from " + route + ": its panel shows the error, not an empty state; the others are untouched", async () => {
    const p = statePage(withRoutes({ [route]: { status: 500, body: {} } }), true);
    await tick();
    assert.match(p.txt(panel), new RegExp(route.replace("/", "\\/") + " answered 500"), panel);
    assert.doesNotMatch(p.txt(panel), /no agent sessions|no other runners|nothing is waiting/, "an error is not an empty state");
    for (const other of ["tree", "map", "asks"].filter(x => x !== panel)) {
      assert.doesNotMatch(p.txt(other), /answered 500/, other + " must not show another route's error");
    }
  });
}

test("a failed source never reads as a false zero in the top bar, and the chat list says why it is empty", async () => {
  const p = statePage(withRoutes({ "/api/fleet": { status: 503, body: {} } }), true);
  await tick();
  for (const id of ["stat-working", "stat-needs", "stat-silent"]) {
    assert.match(p.byId[id].textContent, /\? .*\(unavailable\)/, id + " says ? when /api/fleet failed");
    assert.doesNotMatch(p.byId[id].textContent, / 0 /, id + " must not claim zero");
  }
  assert.match(p.byId["stat-asks"].textContent, /0 open asks/, "an unaffected number stays a number");
  assert.match(p.byId["chat-session"].textContent, /fleet unavailable: \/api\/fleet answered 503/);
});

test("a failed queue read is shown in the chat panel, not hidden", async () => {
  const p = statePage(withRoutes({ "/api/queue": { status: 500, body: {} } }), true);
  await tick();
  assert.match(p.byId["chat-queue"].textContent, /\/api\/queue answered 500/);
});

test("401 says to unlock; a network failure says stemd is not answering, on every panel", async () => {
  const locked = statePage(withRoutes({ "/api/fleet": { status: 401, body: {} } }), true);
  await tick();
  assert.match(locked.txt("tree"), /locked: unlock in the main UI first/);
  const down = statePage({ "/api/fleet": { reject: "Failed to fetch" }, "/api/federation": { reject: "Failed to fetch" },
                           "/api/requests": { reject: "Failed to fetch" }, "/api/queue": { reject: "Failed to fetch" } }, true);
  await tick();
  for (const id of ["tree", "map", "asks"]) assert.match(down.txt(id), /stemd is not answering \(Failed to fetch\)/, id);
  assert.match(down.byId["chat-queue"].textContent, /stemd is not answering/);
  assert.match(down.byId["stat-runners"].textContent, /\? .*\(unavailable\)/);
});

test("the bus: an event stream that drops says so, recovers on reconnect, and keeps the jobs it had", async () => {
  const p = statePage(EMPTY, true);
  await tick();
  const es = p.streams[0];
  assert.ok(es && es.url === "/events");
  es.onmessage({ data: JSON.stringify({ session: "job/j1", state: "job-queued", ts: 1 }) });
  assert.match(p.txt("jobs"), /j1/);
  es.onerror();
  assert.match(p.txt("jobs"), /event stream is disconnected/);
  assert.match(p.txt("jobs"), /j1/, "jobs already seen stay on the page while the stream is down");
  es.onopen();
  assert.doesNotMatch(p.txt("jobs"), /disconnected/, "the notice goes the moment it reconnects");
  const empty = statePage(EMPTY, true);
  await tick();
  empty.streams[0].onerror();
  assert.match(empty.txt("jobs"), /disconnected/);
  assert.doesNotMatch(empty.txt("jobs"), /no job events since/, "a dropped stream is not 'no events'");
});

// ---- accessibility: a status glyph is decoration, and a row says its state in words ------------------------
test("a11y: every glyph is aria-hidden, and a runner and an ask say their state in words for a screen reader", async () => {
  const fed = { runners: [{ runner: "node-b", os: "linux", reachable: false, error: "connection refused", sessions: [] }] };
  const req = { requests: [{ id: "a1", project: "proj", kind: "question", text: "go?", ts: Date.now() / 1000 }] };
  const p = statePage(withRoutes({ "/api/federation": OK(fed), "/api/requests": OK(req),
                                   "/api/fleet": OK({ agents: [{ session: "conductor", pane: "prompt-idle", state: "done", harness: "claude" }] }) }), true);
  await tick();
  function all(n, out) { out.push(n); (n.children || []).forEach(c => all(c, out)); return out; }
  const nodes = [].concat(...["tree", "map", "asks"].map(id => all(p.secs[id], [])), ...Object.values(p.byId).map(n => all(n, [])));
  const glyphs = nodes.filter(n => /(^| )glyph( |$)/.test(n.className));
  assert.ok(glyphs.length >= 3, "the page draws glyphs");
  for (const g of glyphs) assert.strictEqual(g.attrs["aria-hidden"], "true", "glyph " + JSON.stringify(g._t) + " must be aria-hidden");
  assert.match(p.txt("map"), /unreachable node-b/, "the runner's state is in words");
  assert.match(p.txt("asks"), /needs you: proj/, "the ask's state is in words");
  for (const id of ["stat-working", "stat-needs", "stat-silent", "stat-asks", "stat-runners"]) {
    const g = p.byId[id].children[0];
    assert.strictEqual(g.attrs["aria-hidden"], "true", id + " bar glyph is aria-hidden");
  }
});

// ---- the narrow layout: the agent tree collapses, and a person's own choice survives the refresh ----------
const TREE = withRoutes({
  "/api/fleet": OK({ agents: [{ session: "conductor", harness: "claude", pane: "prompt-idle" },
    { session: "proj", harness: "claude", pane: "working" }, { session: "proj-a", harness: "claude", pane: "working" },
    { session: "proj-b", harness: "codex", pane: "dialog" }] }),
  "/api/requests": OK({ requests: [{ id: "r1", project: "proj", kind: "question", text: "go?", ts: Date.now() / 1000 }] }) });

test("narrow: a manager with agents is a native <details>, closed at phone width, open on a wide screen", async () => {
  const wide = statePage(TREE, false);
  await tick();
  const dw = wide.find("details");
  assert.strictEqual(dw.length, 1, "one manager with agents is one details");
  assert.strictEqual(dw[0].open, true, "no media query support (or a wide screen): open");
  assert.match(dw[0].children[0].textContent, /proj/);
  assert.match(dw[0].children[0].textContent, /2 agents/, "the collapsed summary says how many are inside");
  assert.strictEqual(dw[0].children[0].tag, "summary", "the first child is the summary a keyboard user toggles");
  const wide2 = statePage(TREE, false, false);
  await tick();
  assert.strictEqual(wide2.find("details")[0].open, true);
  const narrow = statePage(TREE, false, true);
  await tick();
  assert.strictEqual(narrow.find("details")[0].open, false, "phone width: collapsed");
  assert.match(narrow.txt("tree"), /proj-a/, "the agents are still in the DOM for a reader that expands it");
});

test("narrow: a person's open/close is kept across the 5 s refresh", async () => {
  const p = statePage(TREE, false, true);
  await tick();
  const d = p.find("details")[0];
  d.open = true; d.on.toggle();                 // the person opens it
  p.refresh(); await tick();
  assert.strictEqual(p.find("details")[0].open, true, "the refresh must not collapse what they opened");
  const d2 = p.find("details")[0];
  d2.open = false; d2.on.toggle();
  p.refresh(); await tick();
  assert.strictEqual(p.find("details")[0].open, false);
});

const TRANSCRIPT = { session: "project-a", source: "/srv/example/.claude/projects/p/abc.jsonl", how: "stamp", more: 12,
  why: "resolved by the @cc_session_id stamp", turns: [
    { role: "user", ts: "t1", parts: [{ kind: "text", text: "run <img src=x onerror=alert(1)> \x1b[1mnow\x1b[0m" }] },
    { role: "assistant", ts: "t2", parts: [{ kind: "thinking", text: "PRIVATE REASONING" },
      { kind: "tool", name: "Bash", text: "ls \x1b]0;stolen\x07-la" }, { kind: "result", error: true, text: "x".repeat(500) }] }] };

// ---- slice D: a session's screen, read-only, OFF by default, text only ------------------------------------
const HOSTILE = "ok <script>alert(1)</script> &amp; <b>bold</b>\x1b[31mred\x1b[0m\x1b]0;stolen title\x07" +
                "\x1b]8;;http://x\x1b\\link\x1b]8;;\x1b\\\x1b[2J\x1b[H\x07\x9b‮evil\ttab\nline two";

test("screen: the escaping fixture: every escape and control goes, HTML stays inert text, \\t and \\n stay", () => {
  const v = M.screenText({ text: HOSTILE, cols: 80, rows: 24, truncated: true, mode: "read-only" });
  assert.strictEqual(v.text, "ok <script>alert(1)</script> &amp; <b>bold</b>redlinkevil\ttab\nline two");
  assert.ok(!/[\x00-\x08\x0b-\x1f\x7f-\x9f‪-‮⁦-⁩]/.test(v.text), "no control or bidi character left");
  assert.strictEqual(v.meta, "80x24, read-only, truncated");
  assert.deepStrictEqual(M.screenText({ error: "no such session" }), { error: "no such session" });
  assert.ok(M.screenText(null).error);
});

function screenPage(opts) {
  const handlers = {}, byId = {}, secs = {}, timers = [];
  function node(tag) {
    return { tag, className: "", _t: "", value: "", checked: false, disabled: false, hidden: false, children: [],
      get textContent() { return this._t + this.children.map(c => c.textContent).join(""); },
      set textContent(v) { this._t = String(v); this.children = []; },
      appendChild(c) { this.children.push(c); return c; }, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; },
      addEventListener(ev, fn) { handlers[(this.id || "") + ":" + ev] = fn; } };
  }
  for (const id of ["stat-working", "stat-needs", "stat-silent", "stat-asks", "stat-runners", "updated", "banner",
                    "chat-session", "chat-text", "chat-send", "chat-status", "chat-queue",
                    "screen-on", "screen-session", "screen-text", "screen-status",
                    "transcript-on", "transcript-session", "transcript-text", "transcript-status"]) { byId[id] = node("x"); byId[id].id = id; }
  for (const id of ["tree", "map", "jobs", "asks"]) secs[id] = node("div");
  const calls = [];
  const doc = { createElement: node, getElementById: i => byId[i], querySelector: s => secs[s.replace(/^#/, "").replace(/ \.body$/, "")] };
  const fetchFn = (p, o) => {
    calls.push({ path: p, opts: o || {} });
    if (p.indexOf("/api/screen/") === 0) {
      const r = opts && opts.screen ? opts.screen(p) : { status: 200, body: { text: HOSTILE, cols: 80, rows: 24 } };
      return Promise.resolve({ ok: r.status < 400, status: r.status, json: () => Promise.resolve(r.body) });
    }
    if (p.indexOf("/api/transcript/") === 0) {
      const r = opts && opts.transcript ? opts.transcript(p) : { status: 200, body: TRANSCRIPT };
      return Promise.resolve({ ok: r.status < 400, status: r.status, json: () => Promise.resolve(r.body) });
    }
    const body = { "/api/fleet": M.SAMPLE.fleet, "/api/federation": M.SAMPLE.federation,
      "/api/requests": { requests: M.SAMPLE.requests }, "/api/queue": { queue: [], refused: [] } }[p];
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
  };
  const win = { location: { search: opts && opts.demo ? "?demo=1" : "" }, ConsoleModel: M, setInterval(fn) { timers.push(fn); } };
  vm.runInNewContext(fs.readFileSync(path.join(UI, "console.js"), "utf8"),
    { window: win, document: doc, fetch: fetchFn, Date, Promise, String, JSON, encodeURIComponent });
  return { byId, calls, change: () => handlers["screen-on:change"](), poll: () => timers.forEach(f => f()),
           screenCalls: () => calls.filter(c => c.path.indexOf("/api/screen/") === 0),
           changeT: () => handlers["transcript-on:change"](),
           transcriptCalls: () => calls.filter(c => c.path.indexOf("/api/transcript/") === 0) };
}

test("screen: OFF by default (no request), ON reads exactly one session by GET and shows it as text only", async () => {
  const p = screenPage();
  await tick(); p.poll(); await tick();
  assert.strictEqual(p.screenCalls().length, 0, "off by default: no screen is read, even across refreshes");
  assert.match(p.byId["screen-status"].textContent, /off: tick the box/);
  p.byId["screen-on"].checked = true; p.byId["screen-session"].value = "proj a@runner-1";
  p.change(); await tick();
  const sc = p.screenCalls();
  assert.strictEqual(sc.length, 1);
  assert.strictEqual(sc[0].path, "/api/screen/proj%20a%40runner-1", "the session name is encoded, one path segment");
  assert.strictEqual(sc[0].opts.method, undefined, "a GET, never a write");
  const pre = p.byId["screen-text"];
  assert.strictEqual(pre.textContent, "ok <script>alert(1)</script> &amp; <b>bold</b>redlinkevil\ttab\nline two");
  assert.strictEqual(pre.children.length, 0, "text only: no element is created from screen content");
  assert.match(p.byId["screen-status"].textContent, /80x24, read-only/);
  p.byId["screen-on"].checked = false; p.change(); await tick();
  assert.strictEqual(pre.textContent, "", "off again: the screen is cleared");
  const before = p.screenCalls().length; p.poll(); await tick();
  assert.strictEqual(p.screenCalls().length, before, "off again: the refresh reads no screen");
});

test("screen: demo mode never reads a screen, even when ticked", async () => {
  const p = screenPage({ demo: true });
  p.byId["screen-on"].checked = true; p.byId["screen-session"].value = "project-a"; p.change(); await tick();
  assert.strictEqual(p.calls.length, 0, "demo mode makes no request at all");
  assert.match(p.byId["screen-status"].textContent, /Demo: no screen is read/);
});

// ---- slice D on another runner's session: name@runner, and a runner that is down says why -----------------
test("screen targets: local sessions, each reachable runner's as name@runner, an unreachable runner disabled with its reason", () => {
  const t = M.screenTargets(M.SAMPLE.fleet.agents, M.SAMPLE.federation);
  const keys = t.map(x => x.key);
  assert.ok(keys.includes("project-a"), "a local session");
  assert.ok(keys.includes("project-a@host-a") && keys.includes("project-a-builder@host-b"), "remote sessions, name@runner");
  const down = t.filter(x => x.disabled);
  assert.deepStrictEqual(down.map(x => [x.key, x.label]), [["", "host-c: unreachable (bearer not granted)"]]);
  assert.deepStrictEqual(M.screenTargets(null, null), []);
  const e = M.screenText({ session: "project-a@host-a", runner: "host-a", remote: true, status: 502, code: "withheld",
                          reason: "bearer not granted", error: "this runner has no bearer= grant" });
  assert.deepStrictEqual(e, { error: "runner host-a: this runner has no bearer= grant (bearer not granted)" });
  assert.deepStrictEqual(M.screenText({ error: "no such session" }), { error: "no such session" }, "a local error stays plain");
  assert.ok(!/\x1b/.test(M.screenText({ error: "x\x1b[31m", reason: "y\x1b]0;t\x07", remote: true, runner: "r" }).error),
            "a runner's words are filtered like a screen");
});

test("screen on a runner's session: a refused read shows the runner's reason, and nothing else on the page breaks", async () => {
  const p = screenPage({ screen: path => ({ status: 502, body: { session: "project-a@host-a", runner: "host-a", remote: true,
    status: 502, code: "withheld", reason: "bearer not granted", error: "this runner has no bearer= grant" } }) });
  await tick();
  const opts = p.byId["screen-session"].children;
  assert.ok(opts.some(o => o.value === "project-a@host-a"), "the remote session can be picked");
  assert.ok(opts.some(o => o.disabled && /host-c: unreachable \(bearer not granted\)/.test(o.textContent)),
            "the unreachable runner is listed, cannot be picked, and says why");
  p.byId["screen-on"].checked = true; p.byId["screen-session"].value = "project-a@host-a"; p.change(); await tick();
  assert.deepStrictEqual(p.screenCalls().map(c => c.path), ["/api/screen/project-a%40host-a"]);
  assert.strictEqual(p.byId["screen-status"].textContent, "runner host-a: this runner has no bearer= grant (bearer not granted)");
  assert.strictEqual(p.byId["screen-text"].textContent, "", "no screen text from a refused read");
  // nothing else breaks: the other panels still render from their own routes, and the next refresh still runs
  p.poll(); await tick();
  assert.ok(p.calls.filter(c => c.path === "/api/fleet").length >= 2, "the page keeps refreshing");
  assert.match(p.byId["chat-session"].textContent, /project-a/, "the chat box still lists sessions");
  assert.match(p.byId["stat-runners"].textContent, /2\/3 runners reachable/, "the top bar still counts runners");
});

// ---- slice E: a session's transcript, read-only, OFF by default, text only --------------------------------
test("transcript: role, kind and text only; never the file path or a thinking part; escapes stripped", () => {
  const v = M.transcriptView(TRANSCRIPT);
  const lines = v.text.split("\n\n");
  assert.strictEqual(lines[0], "user  run <img src=x onerror=alert(1)> now", "HTML stays inert text, escapes go");
  assert.strictEqual(lines[1], "assistant  tool Bash: ls -la");
  assert.strictEqual(lines[2], "assistant  result (error): " + "x".repeat(400) + " ...", "a long result is capped");
  assert.ok(!/PRIVATE REASONING/.test(v.text), "a thinking part is never shown");
  assert.ok(!/\.claude|abc\.jsonl|srv\/example/.test(v.text + v.meta), "the transcript's file path is never shown");
  assert.ok(!/[\x00-\x08\x0b-\x1f\x7f-\x9f]/.test(v.text), "no control character left");
  assert.strictEqual(v.meta, "3 parts, read-only, older turns not shown");
  assert.deepStrictEqual(M.transcriptView({ error: "no transcript found for this session's directory" }),
                         { error: "no transcript found for this session's directory" });
});

test("transcript: OFF by default, ON reads one session by GET (?limit=40), text only; its errors are shown", async () => {
  const p = screenPage({ transcript: path => /no-such/.test(path)
    ? { status: 404, body: { error: "no transcript found for this session's directory" } }
    : { status: 200, body: TRANSCRIPT } });
  await tick(); p.poll(); await tick();
  assert.strictEqual(p.transcriptCalls().length, 0, "off by default: no transcript is read, even across refreshes");
  assert.match(p.byId["transcript-status"].textContent, /off: tick the box/);
  p.byId["transcript-on"].checked = true; p.byId["transcript-session"].value = "proj a";
  p.changeT(); await tick();
  assert.deepStrictEqual(p.transcriptCalls().map(c => [c.path, c.opts.method]), [["/api/transcript/proj%20a?limit=40", undefined]]);
  const pre = p.byId["transcript-text"];
  assert.match(pre.textContent, /^user  run <img src=x onerror=alert\(1\)> now/);
  assert.strictEqual(pre.children.length, 0, "text only: no element is created from transcript content");
  assert.match(p.byId["transcript-status"].textContent, /3 parts, read-only, older turns not shown/);
  assert.strictEqual(p.screenCalls().length, 0, "the screen panel stays off: the two boxes are independent");
  p.byId["transcript-session"].value = "no-such"; p.changeT(); await tick();
  assert.strictEqual(p.byId["transcript-status"].textContent, "no transcript found for this session's directory");
  assert.strictEqual(pre.textContent, "");
  p.byId["transcript-on"].checked = false; p.changeT(); await tick();
  const before = p.transcriptCalls().length; p.poll(); await tick();
  assert.strictEqual(p.transcriptCalls().length, before, "off again: the refresh reads no transcript");
  const d = screenPage({ demo: true });
  d.byId["transcript-on"].checked = true; d.byId["transcript-session"].value = "project-a"; d.changeT(); await tick();
  assert.strictEqual(d.calls.length, 0, "demo mode reads nothing");
});

// ---- ask links: an ask id in transcript text links only to an ask the page has loaded ---------------------------
const ASK_IDX = M.askIndex(
  { asks: [{ id: "20261111-691dc3", project: "proj-a", text: "ship it?", state: "ask-opened", opened: 1, changed: 1 },
           { id: "20261112-19f3a0", project: "proj-b", text: "which one?", state: "ask-acked", opened: 2, changed: 3 },
           { id: "20261113-aaaaaa", project: "proj-a", text: "first", state: "ask-opened", opened: 4 }] },
  { decided: [{ type: "ask-resolved", id: "20261114-aaaaaa", text: "second", asked_at: 5, decided_at: 6 },
              { type: "ask-resolved", id: "20261115-0b0b0b", text: "answered", resolver: "board:op", asked_at: 7, decided_at: 8 },
              { type: "board-answer", id: "pin-1", text: "a board decision" }] });
const linked = (t) => M.linkAsks(t, ASK_IDX).filter((p) => typeof p !== "string").map((p) => [p.id, p.text]);

test("ask index: open, seen, resolved and answered from the two folds; board answers are not asks", () => {
  const s = (id) => ASK_IDX.byId[id] && ASK_IDX.byId[id].status;
  assert.deepStrictEqual(["20261111-691dc3", "20261112-19f3a0", "20261114-aaaaaa", "20261115-0b0b0b"].map(s),
                         ["open", "seen", "resolved", "answered"]);
  assert.strictEqual(ASK_IDX.byId["pin-1"], undefined);
  assert.deepStrictEqual(ASK_IDX.byHex.aaaaaa, ["20261113-aaaaaa", "20261114-aaaaaa"]);
  assert.deepStrictEqual(M.askIndex(null, null).byId, {});
});

test("ask links: a full id, [ask:ID], card ID and ask ID link; the pieces rejoin to the original text", () => {
  assert.deepStrictEqual(linked("see 20261111-691dc3."), [["20261111-691dc3", "20261111-691dc3"]]);
  assert.deepStrictEqual(linked("minted [ask:20261111-691dc3] now"), [["20261111-691dc3", "20261111-691dc3"]]);
  assert.deepStrictEqual(linked("on card 20261112-19f3a0, and ask 20261115-0b0b0b"),
                         [["20261112-19f3a0", "20261112-19f3a0"], ["20261115-0b0b0b", "20261115-0b0b0b"]]);
  const t = "a [ask:20261111-691dc3] b";
  assert.strictEqual(M.linkAsks(t, ASK_IDX).map((p) => typeof p === "string" ? p : p.text).join(""), t);
});

test("ask links: a unique short hex links to its ask; an ambiguous or unknown one stays text", () => {
  assert.deepStrictEqual(linked("re 19f3a0, ok"), [["20261112-19f3a0", "19f3a0"]]);
  assert.deepStrictEqual(linked("re aaaaaa"), [], "two asks share aaaaaa");
  assert.deepStrictEqual(linked("re 123abc and 20261111-ffffff"), [], "no loaded ask has these");
  assert.deepStrictEqual(M.linkAsks("re 19f3a0", null), ["re 19f3a0"], "no index, no links");
});

test("ask links: an id inside a URL, a path or a longer word is not an id", () => {
  assert.deepStrictEqual(linked("x://host/a/20261111-691dc3 and www.example.test/19f3a0"), []);
  assert.deepStrictEqual(linked("docs/20261111-691dc3.md id=19f3a0 x19f3a0 19f3a0x 19f3a0-y 20261111-691dc3abc"), []);
  assert.deepStrictEqual(linked("sha 19f3a0e2 then 20261111-691dc3"), [["20261111-691dc3", "20261111-691dc3"]]);
  assert.deepStrictEqual(M.linkAsks("<b>20261111-691dc3</b>", ASK_IDX)[0], "<b>", "the text around a link stays a string");
});

// ---- the open asks strip: a session's open asks, grouped by the record's project ---------------------------------
test("open asks by session: grouped by project, oldest first, acked kept, resolved and project-less dropped", () => {
  const g = M.openAsksBySession({ available: true, asks: [
    { id: "20261112-bbbbbb", project: "proj-a", state: "ask-opened", opened: 20 },
    { id: "20261111-aaaaaa", project: "proj-a", state: "ask-acked", opened: 10 },
    { id: "20261113-cccccc", project: "proj-b", state: "ask-opened", opened: 5 },
    { id: "20261114-dddddd", project: "proj-b", state: "ask-resolved", opened: 1 },
    { id: "20261115-eeeeee", project: "", state: "ask-opened", opened: 1 }, null] });
  assert.deepStrictEqual(Object.keys(g).sort(), ["proj-a", "proj-b"]);
  assert.deepStrictEqual(g["proj-a"].map((a) => a.id), ["20261111-aaaaaa", "20261112-bbbbbb"]);
  assert.deepStrictEqual(g["proj-b"].map((a) => a.id), ["20261113-cccccc"]);
  assert.deepStrictEqual(M.openAsksBySession({ available: false, error: "x" }), {}, "unreadable groups nothing");
  assert.deepStrictEqual(M.openAsksBySession(null), {});
});

// ---- the Inbox's find (cockpit asks, Part A): #ask=<id>, search, the four chips, an id not loaded yet ------------
test("ask hash: #ask=<id> and #asks?q&f&s&ask parse, rebuild, and survive junk", () => {
  const p = M.parseAskHash("#ask=20261111-691dc3");
  assert.deepStrictEqual(p, { ask: "20261111-691dc3", inbox: true, q: "", f: ["open", "snoozed"], session: "" });
  assert.strictEqual(M.buildAskHash(p), "#ask=20261111-691dc3", "the plain link stays the plain link");
  const full = M.parseAskHash("#asks?q=ship%20it&f=today,open&s=proj-a&ask=20261111-691dc3");
  assert.deepStrictEqual(full, { ask: "20261111-691dc3", inbox: true, q: "ship it", f: ["open", "today"], session: "proj-a" });
  assert.deepStrictEqual(M.parseAskHash(M.buildAskHash(full)), full, "a built hash parses back to the same state");
  assert.strictEqual(M.buildAskHash({ q: "a&b=c" }), "#asks?q=a%26b%3Dc");
  assert.deepStrictEqual(M.parseAskHash("#asks?q=a%26b%3Dc").q, "a&b=c");
  assert.deepStrictEqual(M.parseAskHash("#asks?f=").f, [], "f present and empty: no status chip on");
  assert.strictEqual(M.buildAskHash({ f: [] }), "#asks?f=");
  assert.strictEqual(M.buildAskHash({}), "#asks");
  assert.deepStrictEqual(M.parseAskHash("#asks?f=open,bogus").f, ["open"], "an unknown chip is dropped");
  assert.strictEqual(M.parseAskHash("#asks?q=%E0%A4%A").q, "", "a broken escape is dropped, never thrown");
  assert.strictEqual(M.parseAskHash("#ask=../../etc").ask, null, "not an ask id");
  for (const h of ["", "#", "#main", "#asksx", null]) assert.strictEqual(M.parseAskHash(h).inbox, false, String(h));
});

const NOW_S = 1764590400;              // a fixed clock; DAY is that day's start as the test passes it
const DAY = NOW_S - 3600;
const FIND_ASKS = { available: true, asks: [
  { id: "20261201-aaaaaa", project: "proj-a", text: "Ship the release?", state: "ask-opened", opened: NOW_S - 900 },
  { id: "20261130-bbbbbb", project: "proj-b", text: "Which fixture set?", state: "ask-acked", opened: NOW_S - 90000 },
  { id: "20261201-cccccc", project: "proj-a", text: "Rotate later?", state: "ask-opened", opened: NOW_S - 600,
    snoozed_until: NOW_S + 3600 },
  { id: "20261201-dddddd", project: "proj-b", text: "Snooze ran out", state: "ask-opened", opened: NOW_S - 500,
    snoozed_until: NOW_S - 10 }] };
const FIND_DECIDED = { available: true, decided: [
  { type: "ask-resolved", id: "20261201-eeeeee", project: "proj-a", text: "Closed this morning", resolver: "board:op",
    asked_at: NOW_S - 7000, decided_at: NOW_S - 1800 },
  { type: "ask-resolved", id: "20261129-ffffff", project: "proj-b", text: "Closed days ago", asked_at: 1, decided_at: NOW_S - 200000 }] };
const FIND_OPTS = M.optionsById({ requests: [{ id: "20261201-aaaaaa", options: ["yes, tag it", "hold for the batch"] },
                                             { id: "20261130-bbbbbb" }, null] });
const ids = (r) => r.rows.map((x) => x.rec.id);
const find = (st, extra) => M.filterAsks(M.askIndex(FIND_ASKS, FIND_DECIDED), st,
  Object.assign({ now: NOW_S, dayStart: DAY, options: FIND_OPTS }, extra || {}));

test("ask filter: the default is every open ask, the last 24 h first; the chips split open, snoozed and answered today", () => {
  assert.deepStrictEqual(ids(find({})), ["20261201-dddddd", "20261201-aaaaaa", "20261130-bbbbbb", "20261201-cccccc"],
                         "opened in the last 24 h newest first, then the rest oldest first");
  assert.deepStrictEqual(ids(find({ f: ["open"] })), ["20261201-dddddd", "20261201-aaaaaa", "20261130-bbbbbb"],
                         "an ask whose snooze ran out is open again");
  assert.deepStrictEqual(ids(find({ f: ["snoozed"] })), ["20261201-cccccc"]);
  assert.deepStrictEqual(ids(find({ f: ["today"] })), ["20261201-eeeeee"], "closed today only, not days ago");
  assert.deepStrictEqual(find({ f: ["today"] }).rows[0].cls, "closed");
  assert.deepStrictEqual(ids(find({ f: [] })).slice(-2), ["20261201-eeeeee", "20261129-ffffff"],
                         "no chip on: everything the page holds, closed ones newest first after the open");
  assert.strictEqual(find({ f: ["open"] }).hidden, 3);
});

test("ask filter: this session, and search over id, question, session and option text", () => {
  assert.deepStrictEqual(ids(find({ session: "proj-b" })), ["20261201-dddddd", "20261130-bbbbbb"]);
  assert.deepStrictEqual(ids(find({ q: "aaaaaa" })), ["20261201-aaaaaa"], "the id's hex");
  assert.deepStrictEqual(ids(find({ q: "ask:20261130" })), ["20261130-bbbbbb"], "the ask:<id> form");
  assert.deepStrictEqual(ids(find({ q: "FIXTURE" })), ["20261130-bbbbbb"], "question text, case folded");
  assert.deepStrictEqual(ids(find({ q: "proj-a" })), ["20261201-aaaaaa", "20261201-cccccc"], "the session");
  assert.deepStrictEqual(ids(find({ q: "batch" })), ["20261201-aaaaaa"], "an option's text, from /api/requests");
  assert.deepStrictEqual(ids(M.filterAsks(M.askIndex(FIND_ASKS, FIND_DECIDED), { q: "batch" }, { now: NOW_S, dayStart: DAY })), [],
                         "option text is matched only where it was read");
  assert.deepStrictEqual(ids(find({ q: "ship release" })), ["20261201-aaaaaa"], "every term must match");
  assert.deepStrictEqual(ids(find({ q: "ship fixture" })), []);
  assert.deepStrictEqual(ids(find({ q: "morning", f: ["today"], session: "proj-a" })), ["20261201-eeeeee"]);
});

test("ask filter: the ask the operator opened is always listed, flagged when the filter alone would hide it", () => {
  const r = find({ f: ["open"] }, { keep: "20261129-ffffff" });
  assert.deepStrictEqual(r.rows.filter((x) => x.kept).map((x) => x.rec.id), ["20261129-ffffff"]);
  assert.strictEqual(find({}, { keep: "20261201-aaaaaa" }).rows.find((x) => x.rec.id === "20261201-aaaaaa").kept, false);
});

// ---- the Inbox's "new in the last 24 h" band -------------------------------------------------------------------
// 25 open asks from 2 to 26 days old and one opened ten minutes ago: oldest first, that one was card 26 of 26.
const H = 3600;
const hexOf = (i) => ("00000" + i.toString(16)).slice(-6);
const BACKLOG = Array.from({ length: 25 }, (_, i) => (
  { id: "20261101-" + hexOf(i + 1), project: "proj-a", text: "old " + i, state: "ask-opened", opened: NOW_S - (26 - i) * 24 * H }));
const band = (asks, decided, st, ctx) => M.filterAsks(M.askIndex({ available: true, asks }, { available: true, decided: decided || [] }),
  st || {}, ctx === undefined ? { now: NOW_S, dayStart: DAY } : ctx);
const fresh = (r) => r.rows.filter((x) => x.fresh).map((x) => x.rec.id);

test("ask band: a new ask among 26 open ones is the first card, and the backlog stays oldest first", () => {
  const newest = { id: "20261201-abcdef", project: "proj-b", text: "new", state: "ask-opened", opened: NOW_S - 600 };
  const r = band(BACKLOG.concat([newest]));
  assert.strictEqual(r.rows.length, 26);
  assert.strictEqual(ids(r)[0], "20261201-abcdef", "the new ask leads");
  assert.deepStrictEqual(fresh(r), ["20261201-abcdef"], "and it alone is flagged");
  assert.deepStrictEqual(ids(r).slice(1), BACKLOG.map((a) => a.id), "the other 25 oldest first, as before");
  assert.ok(r.rows.slice(1).every((x) => x.fresh === false), "an old ask carries fresh: false, not undefined");
});

test("ask band: two fresh asks newest first; a tie breaks by id; 25 h old stays in the oldest-first tail", () => {
  const asks = [
    { id: "20261130-000001", project: "p", text: "25 h", state: "ask-opened", opened: NOW_S - 25 * H },
    { id: "20261101-000002", project: "p", text: "30 d", state: "ask-opened", opened: NOW_S - 30 * 24 * H },
    { id: "20261201-000003", project: "p", text: "2 h", state: "ask-opened", opened: NOW_S - 2 * H },
    { id: "20261201-000004", project: "p", text: "5 min, seen", state: "ask-acked", opened: NOW_S - 300 },
    { id: "20261201-000006", project: "p", text: "tie b", state: "ask-opened", opened: NOW_S - 7 * H },
    { id: "20261201-000005", project: "p", text: "tie a", state: "ask-opened", opened: NOW_S - 7 * H }];
  const r = band(asks);
  assert.deepStrictEqual(ids(r), ["20261201-000004", "20261201-000003", "20261201-000005", "20261201-000006",
                                  "20261101-000002", "20261130-000001"]);
  assert.deepStrictEqual(fresh(r), ["20261201-000004", "20261201-000003", "20261201-000005", "20261201-000006"]);
});

test("ask band: the edge is 24 h exactly; no opened time, or a snooze still running, is not new", () => {
  const asks = [
    { id: "20261201-00000a", project: "p", text: "one second inside", state: "ask-opened", opened: NOW_S - 24 * H + 1 },
    { id: "20261130-00000b", project: "p", text: "exactly 24 h", state: "ask-opened", opened: NOW_S - 24 * H },
    { id: "20261201-00000c", project: "p", text: "no opened time", state: "ask-opened" },
    { id: "20261201-00000d", project: "p", text: "snoozed", state: "ask-opened", opened: NOW_S - 60, snoozed_until: NOW_S + H }];
  const r = band(asks);
  assert.deepStrictEqual(fresh(r), ["20261201-00000a"]);
  assert.deepStrictEqual(ids(r), ["20261201-00000a", "20261201-00000c", "20261130-00000b", "20261201-00000d"],
                         "then oldest first, an ask with no opened time counted as oldest, as before");
});

test("ask band: closed asks stay last, newest first, and are never new", () => {
  const decided = [
    { type: "ask-resolved", id: "20261201-0000e1", project: "p", text: "closed 1 h ago", asked_at: NOW_S - 2 * H, decided_at: NOW_S - H },
    { type: "ask-resolved", id: "20261201-0000e2", project: "p", text: "closed 5 min ago", asked_at: NOW_S - 3 * H, decided_at: NOW_S - 300 }];
  const asks = [
    { id: "20261101-0000f1", project: "p", text: "old", state: "ask-opened", opened: NOW_S - 9 * 24 * H },
    { id: "20261201-0000f2", project: "p", text: "new", state: "ask-opened", opened: NOW_S - 60 }];
  const r = band(asks, decided, { f: [] });
  assert.deepStrictEqual(ids(r), ["20261201-0000f2", "20261101-0000f1", "20261201-0000e2", "20261201-0000e1"]);
  assert.deepStrictEqual(fresh(r), ["20261201-0000f2"], "asked 2 h ago but closed: not new");
});

test("ask band: the kept row is still listed and flagged kept, in the band its own age gives it", () => {
  const newest = { id: "20261201-abcdef", project: "proj-b", text: "new", state: "ask-opened", opened: NOW_S - 600 };
  const idx = M.askIndex({ available: true, asks: BACKLOG.concat([newest]) }, { available: true, decided: [] });
  const ctx = (keep) => ({ now: NOW_S, dayStart: DAY, keep });
  const a = M.filterAsks(idx, { session: "proj-a" }, ctx("20261201-abcdef"));
  assert.deepStrictEqual(a.rows.filter((x) => x.kept).map((x) => x.rec.id), ["20261201-abcdef"], "hidden by the filter, kept by the click");
  assert.strictEqual(ids(a)[0], "20261201-abcdef");
  assert.strictEqual(a.rows[0].fresh, true);
  assert.strictEqual(a.hidden, 0);
  const b = M.filterAsks(idx, { session: "proj-b" }, ctx(BACKLOG[3].id));
  assert.deepStrictEqual(ids(b), ["20261201-abcdef", BACKLOG[3].id]);
  assert.deepStrictEqual(b.rows.map((x) => [x.kept, x.fresh]), [[false, true], [true, false]]);
  assert.strictEqual(b.hidden, 24);
  const c = M.filterAsks(idx, {}, ctx("20261201-abcdef"));
  assert.strictEqual(c.rows.filter((x) => x.kept).length, 0, "a row the filter shows anyway is not kept");
});

test("ask band: without a clock there is no band, and the order is the old one", () => {
  const newest = { id: "20261201-abcdef", project: "proj-b", text: "new", state: "ask-opened", opened: NOW_S - 600 };
  const old = BACKLOG.map((a) => a.id).concat(["20261201-abcdef"]);
  for (const ctx of [null, {}, { now: 0 }, { dayStart: DAY }]) {
    const r = band(BACKLOG.concat([newest]), [], {}, ctx);
    assert.deepStrictEqual(ids(r), old, JSON.stringify(ctx));
    assert.deepStrictEqual(fresh(r), [], JSON.stringify(ctx));
  }
});

test("ask filter: an ask answered between two polls leaves open and shows under answered today", () => {
  const before = M.askIndex(FIND_ASKS, FIND_DECIDED);
  const ctx = { now: NOW_S, dayStart: DAY };
  assert.ok(ids(M.filterAsks(before, { f: ["open"] }, ctx)).includes("20261201-aaaaaa"));
  // the next poll: /api/asks no longer lists it, /api/decided does
  const asks2 = { available: true, asks: FIND_ASKS.asks.filter((a) => a.id !== "20261201-aaaaaa") };
  const dec2 = { available: true, decided: [{ type: "ask-resolved", id: "20261201-aaaaaa", project: "proj-a",
    text: "Ship the release?", resolver: "board:op", asked_at: NOW_S - 900, decided_at: NOW_S - 5 }].concat(FIND_DECIDED.decided) };
  const after = M.askIndex(asks2, dec2);
  assert.ok(!ids(M.filterAsks(after, { f: ["open"] }, ctx)).includes("20261201-aaaaaa"), "gone from open");
  assert.strictEqual(ids(M.filterAsks(after, { f: ["today"] }, ctx))[0], "20261201-aaaaaa", "newest closed first");
  // a stale /api/asks (its 15 s cache) that still lists it: the decided record wins, so it still leaves open
  const stale = M.askIndex(FIND_ASKS, dec2);
  assert.ok(!ids(M.filterAsks(stale, { f: ["open"] }, ctx)).includes("20261201-aaaaaa"), "decided wins over a stale open");
  assert.notStrictEqual(before.key, after.key, "the index key changes, so the Inbox redraws");
});

test("ask by id: found, wait for the first load, refetch once, then unknown; junk is invalid", () => {
  const idx = M.askIndex(FIND_ASKS, FIND_DECIDED);
  assert.strictEqual(M.resolveAsk("20261201-aaaaaa", idx, false), "found");
  assert.strictEqual(M.resolveAsk("20261201-aaaaaa", null, false), "wait", "nothing loaded yet");
  assert.strictEqual(M.resolveAsk("20260101-123456", idx, false), "refetch", "not loaded: read again once");
  // the refetch (a wider /api/decided) brings it in: found, then focused
  const wider = M.askIndex(FIND_ASKS, { decided: FIND_DECIDED.decided.concat([{ type: "ask-resolved", id: "20260101-123456",
    text: "old", asked_at: 1, decided_at: 2 }]) });
  assert.strictEqual(M.resolveAsk("20260101-123456", wider, true), "found");
  assert.strictEqual(M.resolveAsk("20260101-654321", wider, true), "unknown", "still absent after the one refetch");
  for (const bad of ["", null, "20260101-12345g", "aaaaaa", "ask:20261201-aaaaaa"]) assert.strictEqual(M.resolveAsk(bad, idx, false), "invalid");
});

test("answered today counts from the viewer's local midnight", () => {
  const now = new Date(2026, 11, 1, 15, 30).getTime();
  assert.strictEqual(M.dayStart(now), Math.floor(new Date(2026, 11, 1).getTime() / 1000));
});


test("rail refocus: the focused control is found again after a rebuild, by key and position (LAP 6, pass 3 N1)", () => {
  // the focused row moved down the rail: still found
  assert.strictEqual(M.refocusIndex(["row:a", "plus:a", "row:b"], 2, ["row:c", "plus:c", "row:b", "plus:b"]), 2);
  // its + button, not the row
  assert.strictEqual(M.refocusIndex(["row:a", "plus:a"], 1, ["row:z", "row:a", "plus:a"]), 2);
  // two 'quiet' disclosures: the second keeps the focus, not the first
  assert.strictEqual(M.refocusIndex(["disc:quiet", "row:a", "disc:quiet"], 2, ["disc:quiet", "row:b", "disc:quiet"]), 2);
  // the row left the rail: no unrelated row takes the focus
  assert.strictEqual(M.refocusIndex(["row:a", "row:b"], 0, ["row:b"]), -1);
  // nothing was focused in the rail
  assert.strictEqual(M.refocusIndex(["row:a"], -1, ["row:a"]), -1);
});

// ---- the cockpit's Cloud section (GET /api/cloud): the model rules --------------------------------------
const CLOUD_NOW = Date.parse("2026-12-01T03:00:00Z");
const CLOUD_OK = { available: true, stale: false, at: "2026-12-01T02:57:00Z", source: "bosun", cap_usd: 50, window_hours: 24,
  spent_usd: 3.25, committed_usd: 9.5, deadline: "2026-12-01T22:00:00Z", status: "active", error: false,
  boxes: [{ name: "gbw-b", id: "i-0abc1234", type: "c7g.large", lane: "", region: "eu-west-1", state: "running",
            launched_at: "2026-12-01T02:00:00Z", expires_at: "2026-12-01T03:58:12Z", price_per_hour: 0.0725, cost_so_far_usd: 0.012 }] };

test("cloud countdown: counts down, last ten minutes are low, past is expired, no expiry is a dash", () => {
  const at = (s) => M.countdown(new Date(CLOUD_NOW + s * 1000).toISOString(), CLOUD_NOW);
  assert.strictEqual(at(3492).text, "58m 12s left");
  assert.strictEqual(at(3491).text, "58m 11s left", "one second later it reads one second less");
  assert.strictEqual(at(7500).text, "2h 05m left");
  assert.strictEqual(at(90000).text, "1d 1h left");
  assert.deepStrictEqual([at(601).low, at(600).low, at(1).low], [false, true, true]);
  assert.deepStrictEqual([at(0).text, at(-5).text, at(0).secs], ["expired", "expired", 0]);
  for (const bad of [null, undefined, "", "not a time", {}]) assert.strictEqual(M.countdown(bad, CLOUD_NOW).text, "—");
});

test("cloud bar: spent then committed against the cap, never past 100, an unread number is not drawn as zero money", () => {
  const b = M.cloudBar(5, 10, 50);
  assert.deepStrictEqual([b.show, b.spentPct, b.committedPct, b.over], [true, 10, 20, false]);
  assert.strictEqual(b.text, "$5.00 spent · $10.00 committed · $50.00 cap");
  const full = M.cloudBar(40, 40, 50);
  assert.ok(full.spentPct + full.committedPct <= 100 && full.committedPct === 20, "committed is clipped to what is left");
  assert.strictEqual(M.cloudBar(60, 0, 50).over, true);
  assert.strictEqual(M.cloudBar(60, 0, 50).spentPct, 100);
  const nocap = M.cloudBar(5, 10, null);
  assert.strictEqual(nocap.show, false, "no cap, no bar");
  assert.strictEqual(nocap.text, "$5.00 spent · $10.00 committed · — cap");
  assert.strictEqual(M.cloudBar(null, null, 50).show, false);
  assert.strictEqual(M.cloudBar(null, 10, 50).text, "— spent · $10.00 committed · $50.00 cap", "unread spend is a dash, not $0.00");
  assert.strictEqual(M.cloudBar(1, 1, 0).show, false, "a zero cap is not a whole to draw against");
});

test("cloud view: a box row is name first, the i- id secondary, a dash for an empty lane, uptime and TTL from the clock", () => {
  const v = M.cloudView(CLOUD_OK, CLOUD_NOW);
  assert.strictEqual(v.kind, "ok");
  assert.strictEqual(v.updated, "updated 3 min ago");
  assert.strictEqual(v.stale, false);
  const r = v.boxes[0];
  assert.deepStrictEqual([r.name, r.id, r.type, r.lane], ["gbw-b", "i-0abc1234", "c7g.large", "—"]);
  assert.deepStrictEqual([r.uptime, r.ttl, r.ttlLow, r.cost], ["1h 00m", "58m 12s left", false, "$0.01"]);
  const later = M.cloudView(CLOUD_OK, CLOUD_NOW + 60000).boxes[0];
  assert.strictEqual(later.ttl, "57m 12s left", "the same data a minute later: the countdown moved, nothing was refetched");
  const unnamed = M.cloudView(Object.assign({}, CLOUD_OK, { boxes: [{ id: "i-0abc1234", cost_so_far_usd: null }] }), CLOUD_NOW).boxes[0];
  assert.deepStrictEqual([unnamed.name, unnamed.cost, unnamed.uptime, unnamed.ttl], ["i-0abc1234", "—", "—", "—"], "no name falls back to the id; an unread cost is a dash, not $0.00");
});

test("cloud view: empty, unavailable, stale and an AWS failure", () => {
  const empty = M.cloudView(Object.assign({}, CLOUD_OK, { boxes: [] }), CLOUD_NOW);
  assert.deepStrictEqual([empty.kind, empty.emptyText], ["empty", "no cloud machines running"]);
  assert.strictEqual(M.cloudView({ available: false, reason: "no cloud status" }, CLOUD_NOW).text, "cloud status unavailable: no cloud status");
  assert.strictEqual(M.cloudView({ available: false, reason: "unsafe: over 65536 bytes" }, CLOUD_NOW).kind, "unavailable");
  assert.strictEqual(M.cloudView(null, CLOUD_NOW, "HTTP 401").text, "cloud status unavailable: HTTP 401", "a failed fetch is shown, not an empty panel");
  assert.strictEqual(M.cloudView(undefined, CLOUD_NOW).kind, "unavailable");
  const stale = M.cloudView(Object.assign({}, CLOUD_OK, { stale: true }), CLOUD_NOW);
  assert.deepStrictEqual([stale.stale, /· stale$/.test(stale.updated)], [true, true], "the daemon's stale flag is believed");
  const old = M.cloudView(CLOUD_OK, CLOUD_NOW + 16 * 60 * 1000);
  assert.strictEqual(old.stale, true, "and so is this page's own clock: a tab left open goes stale though no new answer came");
  assert.strictEqual(M.cloudView(Object.assign({}, CLOUD_OK, { at: null }), CLOUD_NOW).updated, "update time unknown · stale");
  assert.strictEqual(M.cloudView(CLOUD_OK, CLOUD_NOW).error, "");
  const failed = M.cloudView(Object.assign({}, CLOUD_OK, { error: true, error_text: "AWS read failed" }), CLOUD_NOW);
  assert.strictEqual(failed.error, "AWS read failed");
  assert.strictEqual(failed.boxes.length, 1, "the last good boxes are still shown beside the failure");
});

// ---- the cockpit's Cloud section, rendered: app.js's own block on a minimal fake DOM ---------------------
function cloudPage() {
  const src = fs.readFileSync(path.join(UI, "app.js"), "utf8");
  const block = src.slice(src.indexOf("function cEl("), src.indexOf("function renderQueue("));
  assert.ok(block.length > 200 && /function renderCloud/.test(block), "the Cloud block is where the check expects it");
  const mk = (tag) => ({ tag, className: "", textContent: "", children: [], style: {}, attrs: {}, listeners: {},
    value: "", disabled: false, type: "", placeholder: "",
    append(...k) { this.children.push(...k); }, replaceChildren(...k) { this.children = k; },
    setAttribute(n, v) { this.attrs[n] = v; }, addEventListener(t, f) { this.listeners[t] = f; },
    focus() { focused.el = this; },
    querySelector(sel) { const c = sel.slice(1); const hit = (e) => e.className.split(" ").includes(c) ? e
      : e.children.map(hit).find(Boolean); return this.children.map(hit).find(Boolean) || null; },
    fire(t) { return this.listeners[t](); } });
  const focused = { el: null };
  const byId = { "cloud-updated": mk("span"), "cloud-count": mk("span"), cloud: mk("div") };
  const calls = [];
  const ctx = { S: { cloud: null, cloudErr: "", stopOpen: "", stopMsg: "", stopTyped: "", stopSent: {} }, ConsoleModel: M, document: { createElement: mk },
    $: (id) => byId[id], Date: { now: () => ctx.nowMs }, nowMs: CLOUD_NOW,
    api: async (p, o) => { calls.push([p, o]); if (ctx.fail) throw new Error(ctx.fail); return ctx.answer; } };
  vm.createContext(ctx);
  vm.runInContext(block + "\nthis.renderCloud = renderCloud; this.loadCloud = loadCloud; this.requestStop = requestStop;", ctx);
  const texts = (e) => [e.textContent].concat(...e.children.map(texts)).filter(Boolean);
  const find = (e, pred) => (pred(e) ? e : e.children.map((c) => find(c, pred)).find(Boolean) || null);
  return { ctx, byId, calls, texts, focused, find, host: () => byId.cloud.children[0] };
}

test("cockpit Cloud section: draws the model, text only, a countdown that moves with the clock, a dash for an unread cost", async () => {
  const p = cloudPage();
  p.ctx.S.cloud = Object.assign({}, CLOUD_OK, { boxes: [{ name: "<img src=x onerror=alert(1)>", id: "i-0abc1234", type: "c7g.large",
    lane: "", launched_at: "2026-12-01T02:00:00Z", expires_at: "2026-12-01T03:58:12Z", cost_so_far_usd: null }] });
  p.ctx.renderCloud();
  const all = p.texts(p.host()).join(" | ");
  assert.match(all, /\$3\.25 spent · \$9\.50 committed · \$50\.00 cap/);
  assert.match(all, /<img src=x onerror=alert\(1\)>/, "a hostile name is shown as text");
  assert.ok(!/\$0\.00/.test(all), "an unread cost is never $0.00");
  assert.match(all, /lane —/); assert.match(all, /— so far/); assert.match(all, /58m 12s left/);
  const walk = (e, f) => { f(e); e.children.forEach((c) => walk(c, f)); };
  walk(p.host(), (e) => assert.ok(!/img/.test(e.tag), "no element is built from the file's text"));
  const bar = p.host().children[0];
  assert.deepStrictEqual([bar.attrs.role, bar.children[0].style.width, bar.children[1].style.width], ["img", "6.5%", "19%"]);
  assert.match(bar.attrs["aria-label"], /\$3\.25 spent/);
  assert.strictEqual(p.byId["cloud-updated"].textContent, "updated 3 min ago");
  assert.ok(!/stale/.test(p.byId["cloud-updated"].className));
  assert.strictEqual(p.byId["cloud-count"].textContent, "1");
  p.ctx.nowMs = CLOUD_NOW + 61000; p.ctx.renderCloud();
  assert.match(p.texts(p.host()).join(" | "), /57m 11s left/, "a second tick, no refetch");
  assert.strictEqual(p.calls.length, 0);
  p.ctx.nowMs = CLOUD_NOW + 16 * 60000; p.ctx.renderCloud();
  assert.match(p.byId["cloud-updated"].className, /stale/); assert.match(p.byId["cloud-updated"].textContent, /stale$/);
});

test("cockpit Cloud section: empty, unavailable, a failed fetch, an AWS failure; GET /api/cloud only", async () => {
  const p = cloudPage();
  p.ctx.S.cloud = Object.assign({}, CLOUD_OK, { boxes: [] });
  p.ctx.renderCloud();
  assert.match(p.texts(p.host()).join(" | "), /no cloud machines running/);
  p.ctx.answer = { available: false, reason: "no cloud status" };
  await p.ctx.loadCloud();
  assert.deepStrictEqual(p.calls, [["/api/cloud", undefined]], "one plain GET, no options, no body");
  assert.strictEqual(p.host().textContent, "cloud status unavailable: no cloud status");
  p.ctx.S.cloud = null; p.ctx.fail = "HTTP 401"; await p.ctx.loadCloud();
  assert.strictEqual(p.host().textContent, "cloud status unavailable: HTTP 401", "a failed first fetch is said, not shown as empty");
  p.ctx.fail = ""; p.ctx.answer = Object.assign({}, CLOUD_OK, { error: true, error_text: "AWS read failed" });
  await p.ctx.loadCloud();
  assert.match(p.texts(p.host()).join(" | "), /AWS read failed/);
  p.ctx.fail = "HTTP 500"; await p.ctx.loadCloud();
  assert.match(p.texts(p.host()).join(" | "), /gbw-b/, "a later failed fetch keeps the last good answer on screen");
});

// ---- the one cloud write: stop = a request file, confirmed by typing "stop <name>" ------------------------
test("cloud stop, model: the phrase is stop + the name (the id when unnamed); who can be stopped; what a stops[] entry says", () => {
  assert.strictEqual(M.stopPhrase({ name: "box-alpha", id: "i-0abc12345" }), "stop box-alpha");
  assert.strictEqual(M.stopPhrase({ id: "i-0abc12345" }), "stop i-0abc12345");
  assert.ok(M.stopMatches("stop box-alpha", { name: "box-alpha" }) && M.stopMatches("  stop box-alpha ", { name: "box-alpha" }));
  for (const bad of ["", "stop", "Stop box-alpha", "stop box-beta", "box-alpha", "stop box-alpha $0.11", null, undefined, 5])
    assert.ok(!M.stopMatches(bad, { name: "box-alpha" }), "not accepted: " + bad);
  const d = (extra, boxes) => Object.assign({}, CLOUD_OK, extra || {}, boxes ? { boxes } : {});
  const box = (id) => ({ name: "n-" + id, id, cost_so_far_usd: 1 });
  const v = M.cloudView(d({ stops: [{ id: "i-0aaaaaaaa", outcome: "stopped", requester: "operator" }, { id: "i-0bbbbbbbb" }] },
    [box("i-0aaaaaaaa"), box("i-0bbbbbbbb"), box("i-0cccccccc"), box("not-an-id"), box("i-0CCCCCCCC"), box("")]), CLOUD_NOW);
  assert.deepStrictEqual(v.boxes.map((b) => b.canStop), [false, false, true, false, false, false], "a recorded stop, a malformed id, no id: no button");
  assert.deepStrictEqual([v.boxes[0].stopNote, v.boxes[1].stopNote, v.boxes[2].stopNote],
    ["stop: stopped \u00b7 by operator", "stop: requested", ""]);
  const stale = M.cloudView(d({ stale: true }, [box("i-0cccccccc")]), CLOUD_NOW);
  assert.strictEqual(stale.boxes[0].canStop, false, "no stop from a stale view");
});

test("cockpit cloud stop: nothing is sent until the exact phrase is typed and the confirm button is pressed; one POST {id, confirm}", async () => {
  const p = cloudPage();
  p.ctx.S.cloud = Object.assign({}, CLOUD_OK, { boxes: [{ name: "<b>box-alpha</b>", id: "i-0abc12345", type: "c7g.large", lane: "",
    launched_at: "2026-12-01T02:00:00Z", expires_at: "2026-12-01T03:58:12Z", cost_so_far_usd: 0.11 }] });
  p.ctx.renderCloud();
  const btn = p.find(p.host(), (e) => e.className === "cstopbtn");
  assert.ok(btn && btn.textContent === "stop" && btn.attrs["aria-label"] === "stop <b>box-alpha</b>", "a stop button, named for its box");
  assert.strictEqual(p.find(p.host(), (e) => e.className === "cstop"), null, "no dialog until it is asked for");
  assert.strictEqual(p.calls.length, 0);
  btn.fire("click");
  assert.strictEqual(p.calls.length, 0, "opening the dialog sends nothing");
  const dlg = p.find(p.host(), (e) => e.className === "cstop");
  assert.ok(dlg, "the dialog is open");
  assert.match(p.texts(dlg).join(" | "), /<b>box-alpha<\/b> \(i-0abc12345\)\? It has cost \$0\.11 so far/, "the box and its cost, as text");
  assert.match(p.texts(dlg).join(" | "), /Type stop <b>box-alpha<\/b> to confirm/);
  assert.strictEqual(p.focused.el.className, "cin", "the field has the focus");
  const inp = p.find(dlg, (e) => e.className === "cin"), go = p.find(dlg, (e) => e.className === "cgo");
  assert.strictEqual(go.disabled, true);
  for (const wrong of ["stop", "stop box-alpha", "STOP <b>box-alpha</b>"]) { inp.value = wrong; inp.fire("input"); assert.strictEqual(go.disabled, true, wrong); }
  go.fire("click");
  assert.strictEqual(p.calls.length, 0, "a click on a disabled-by-rule button with the wrong text sends nothing");
  p.ctx.nowMs += 5000; p.ctx.renderCloud();
  assert.strictEqual(p.find(p.host(), (e) => e.className === "cin"), inp, "a repaint while confirming keeps the very same field (no lost typing)");
  inp.value = "stop <b>box-alpha</b>"; inp.fire("input");
  assert.strictEqual(go.disabled, false);
  p.ctx.answer = Object.assign({}, p.ctx.S.cloud);
  go.fire("click");
  await new Promise((r) => setTimeout(r, 0)); await new Promise((r) => setTimeout(r, 0));
  const posts = p.calls.filter((c) => c[1]);
  assert.strictEqual(posts.length, 1, "exactly one write");
  assert.strictEqual(posts[0][0], "/api/cloud/stop");
  assert.strictEqual(posts[0][1].method, "POST");
  assert.deepStrictEqual(JSON.parse(posts[0][1].body), { id: "i-0abc12345", confirm: "stop <b>box-alpha</b>" });
  assert.strictEqual(posts[0][1].headers["Content-Type"], "application/json");
  assert.ok(p.ctx.S.stopSent["i-0abc12345"] && p.ctx.S.stopOpen === "", "sent and closed");
  assert.match(p.texts(p.host()).join(" | "), /stop: requested/);
  assert.strictEqual(p.find(p.host(), (e) => e.className === "cstopbtn"), null, "no second button for a box already asked");
});

test("cockpit cloud stop: a refusal is shown and nothing is marked requested; cancel sends nothing", async () => {
  const p = cloudPage();
  p.ctx.S.cloud = Object.assign({}, CLOUD_OK);
  p.ctx.renderCloud();
  p.find(p.host(), (e) => e.className === "cstopbtn").fire("click");
  let dlg = p.find(p.host(), (e) => e.className === "cstop");
  const inp = p.find(dlg, (e) => e.className === "cin");
  inp.value = "stop gbw-b"; inp.fire("input");
  p.ctx.answer = Object.assign({}, CLOUD_OK);
  p.ctx.postFail = "the typed phrase does not match";
  const realApi = p.ctx.api;
  p.ctx.api = async (path, o) => { if (o) { p.calls.push([path, o]); throw new Error(p.ctx.postFail); } return realApi(path, o); };
  p.find(dlg, (e) => e.className === "cgo").fire("click");
  await new Promise((r) => setTimeout(r, 0)); await new Promise((r) => setTimeout(r, 0));
  assert.strictEqual(p.calls.filter((c) => c[1]).length, 1);
  assert.deepStrictEqual(p.ctx.S.stopSent, {}, "a refused request is not shown as requested");
  assert.match(p.texts(p.host()).join(" | "), /the typed phrase does not match/);
  assert.ok(p.find(p.host(), (e) => e.className === "cstop"), "the dialog stays open for another try");
  dlg = p.find(p.host(), (e) => e.className === "cstop");
  assert.strictEqual(p.find(dlg, (e) => e.className === "cin").value, "stop gbw-b", "what was typed is kept");
  assert.strictEqual(p.find(dlg, (e) => e.className === "cgo").disabled, false, "so a retry needs no retyping");
  p.find(dlg, (e) => e.className === "cno").fire("click");
  assert.strictEqual(p.find(p.host(), (e) => e.className === "cstop"), null, "cancel closes it");
  assert.strictEqual(p.calls.filter((c) => c[1]).length, 1, "and sends nothing more");
});

test("cockpit cloud stop: no button on stale status, on an unavailable one, or for a box a stop was already recorded for", () => {
  const p = cloudPage();
  p.ctx.S.cloud = Object.assign({}, CLOUD_OK, { stale: true });
  p.ctx.renderCloud();
  assert.strictEqual(p.find(p.host(), (e) => e.className === "cstopbtn"), null, "stale: no button");
  p.ctx.S.cloud = Object.assign({}, CLOUD_OK, { stops: [{ id: "i-0abc1234", outcome: "stopped", requester: "operator" }] });
  p.ctx.renderCloud();
  assert.strictEqual(p.find(p.host(), (e) => e.className === "cstopbtn"), null, "already stopped: no button");
  assert.match(p.texts(p.host()).join(" | "), /stop: stopped \u00b7 by operator/);
  p.ctx.S.cloud = { available: false, reason: "no cloud status" };
  p.ctx.renderCloud();
  assert.strictEqual(p.find(p.host(), (e) => e.className === "cstopbtn"), null, "unavailable: no button");
});
