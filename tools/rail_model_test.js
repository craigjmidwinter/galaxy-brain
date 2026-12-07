// node --test tools/rail_model_test.js
// The cockpit rail's ordering rules (brainstem/web/ui/rail-model.js): needs-you > working > recency, parked last, pinned first.
const test = require("node:test");
const assert = require("node:assert");
const path = require("path");
const M = require(path.join(__dirname, "..", "brainstem", "web", "ui", "rail-model.js"));

const NOW = 1_800_000_000;
const H = 3600;
const SNZ = { project: "p", since: 1 };            // /api/fleet's snoozed: {project, since}
// a row as app.js builds it: name, bucket (dialog|silent|working|nowork|quiet|gone), open asks, the /api/fleet fields
const row = (name, bucket, ago, extra) => Object.assign(
  { key: name, name, bucket, asks: 0, agent: { last_turn: ago == null ? null : NOW - ago, snoozed: null, pinned: false } },
  extra || {});
const names = (rows) => rows.map((r) => r.name);

test("order: needs you first, then working, then everything else by recency, never alphabetical", () => {
  const o = M.order([
    row("zulu", "quiet", 60), row("alpha", "nowork", 3 * H), row("mike", "working", 5 * 60),
    row("echo", "dialog", 30 * 60), row("bravo", "working", 60), row("yankee", "quiet", 10),
    row("kilo", "quiet", 0, { asks: 2 }),
  ], { now: NOW });
  assert.deepStrictEqual(names(o.needs), ["kilo", "echo"], "needs you: an open ask or a dialog, newest first");
  assert.deepStrictEqual(names(o.working), ["bravo", "mike"], "working: newest output first");
  assert.deepStrictEqual(names(o.rest), ["yankee", "zulu", "alpha"], "the rest: newest first (not a-z)");
  assert.deepStrictEqual(o.parked, []);
  assert.deepStrictEqual(o.pinned, []);
});

test("the old bug: a quiet lane idle a day does not sit above a working one (silent no longer outranks working)", () => {
  const o = M.order([row("aaa-old", "silent", 2 * 86400), row("zzz-busy", "working", 30)], { now: NOW });
  assert.deepStrictEqual(names(o.working), ["zzz-busy"]);
  assert.deepStrictEqual(names(o.rest), ["aaa-old"]);
});

test("a row with no clock sorts after every row with one, and the name only breaks a tie", () => {
  const o = M.order([row("b", "quiet", null), row("a", "quiet", null), row("c", "quiet", 5000), row("d", "quiet", 5000)],
                    { now: NOW });
  assert.deepStrictEqual(names(o.rest), ["c", "d", "a", "b"]);
});

test("parked: snoozed, and idle with nothing in flight for MORE than 24 h; one group, at the bottom", () => {
  const o = M.order([
    row("snoozed-busy", "working", 30, { agent: { last_turn: NOW - 30, snoozed: SNZ, pinned: false } }),
    row("long-idle", "nowork", 25 * H), row("fresh-idle", "nowork", 2 * H), row("worker", "working", 30),
  ], { now: NOW });
  assert.deepStrictEqual(names(o.parked), ["snoozed-busy", "long-idle"], "parked: newest first, in one group");
  assert.deepStrictEqual(names(o.working), ["worker"]);
  assert.deepStrictEqual(names(o.rest), ["fresh-idle"]);
});

test("the 24 h boundary: exactly 24 h is not parked, one second over is", () => {
  const at = (ago) => M.isParked(row("x", "nowork", ago), NOW);
  assert.strictEqual(at(24 * H - 1), false);
  assert.strictEqual(at(24 * H), false, "exactly 24 h: not over");
  assert.strictEqual(at(24 * H + 1), true);
  assert.strictEqual(M.isParked(row("x", "nowork", null), NOW), false, "no clock: nothing says how long, so it is not parked");
});

test("only 'nothing in flight' parks by age: a quiet lane with work on deck, a working lane, or a stalled one stays", () => {
  for (const b of ["quiet", "working", "silent"]) {
    assert.strictEqual(M.isParked(row("x", b, 3 * 86400), NOW), false, b);
  }
});

test("a snoozed row is parked, but a parked row with an open ask, or a dialog, is still needs-you", () => {
  const snz = { last_turn: NOW - 5 * 86400, snoozed: SNZ, pinned: false };
  const o = M.order([row("with-ask", "nowork", 5 * 86400, { asks: 1, agent: snz }),
                     row("with-dialog", "dialog", 5 * 86400, { agent: snz }),
                     row("plain", "nowork", 5 * 86400, { agent: snz })], { now: NOW });
  assert.deepStrictEqual(new Set(names(o.needs)), new Set(["with-ask", "with-dialog"]));
  assert.deepStrictEqual(names(o.parked), ["plain"]);
});

test("isParked itself refuses a snoozed row that needs you, and a pinned one", () => {
  const snz = { last_turn: NOW - 5 * 86400, snoozed: SNZ, pinned: false };
  assert.strictEqual(M.isParked(row("a", "nowork", 5 * 86400, { asks: 1, agent: snz }), NOW), false);
  assert.strictEqual(M.isParked(row("b", "dialog", 5 * 86400, { agent: snz }), NOW), false);
  assert.strictEqual(M.isParked(row("c", "nowork", 5 * 86400, { agent: Object.assign({}, snz, { pinned: true }) }), NOW), false);
  assert.strictEqual(M.isParked(row("d", "nowork", 5 * 86400, { agent: snz }), NOW), true);
});

test("pinned first, above the lanes, never parked, ordered like the rail", () => {
  const pin = (ago, extra) => Object.assign({ last_turn: NOW - ago, snoozed: null, pinned: true }, extra || {});
  const o = M.order([
    row("lane-new", "working", 10),
    row("pin-idle", "nowork", 9 * 86400, { agent: pin(9 * 86400) }),            // old and idle, but pinned: not parked
    row("pin-snoozed", "nowork", 3 * 86400, { agent: pin(3 * 86400, { snoozed: SNZ }) }),
    row("pin-working", "working", 120, { agent: pin(120) }),
    row("pin-ask", "nowork", 4 * 86400, { asks: 1, agent: pin(4 * 86400) }),
  ], { now: NOW });
  assert.deepStrictEqual(names(o.pinned), ["pin-ask", "pin-working", "pin-snoozed", "pin-idle"],
                         "needs you, working, then recency, inside the pinned group");
  assert.deepStrictEqual(names(o.working), ["lane-new"]);
  assert.deepStrictEqual(o.parked, []);
});

test("recency label: 'active 3m ago' while the pane is working, 'idle 2d' otherwise, nothing without a last_turn", () => {
  const w = (ago) => ({ pane: "working", last_turn: NOW - ago });
  const i = (ago) => ({ pane: "prompt-idle", last_turn: NOW - ago });
  assert.strictEqual(M.recencyLabel(w(180), NOW), "active 3m ago");
  assert.strictEqual(M.recencyLabel(w(30), NOW), "active 30s ago");
  assert.strictEqual(M.recencyLabel(i(2 * 86400), NOW), "idle 2d");
  assert.strictEqual(M.recencyLabel(i(5 * H), NOW), "idle 5h");
  assert.strictEqual(M.recencyLabel(i(180), NOW), "idle 3m", "a finished turn is idle, however recent");
  assert.strictEqual(M.recencyLabel({ pane: "prompt-idle", last_turn: null }, NOW), "");
  assert.strictEqual(M.recencyLabel({ pane: "working" }, NOW), "");
  assert.strictEqual(M.recencyLabel(undefined, NOW), "");
  assert.strictEqual(M.recencyLabel(w(-100), NOW), "active 0s ago", "a clock a little ahead reads as just now");
});

test("the age words are rounded exactly as the console's ago() has always written them", () => {
  const C = require(path.join(__dirname, "..", "brainstem", "web", "ui", "console-model.js"));
  for (const s of [0, 1, 59, 89, 90, 600, 5399, 5400, 7200, 86400, 172799, 172800, 3 * 86400, 40 * 86400]) {
    assert.strictEqual(M.ageText(s), C.ago(s), String(s));
  }
});

test("the rail never reads tmux activity, so a repaint cannot lift a row", () => {
  const o = M.order([
    { key: "repainted", name: "repainted", bucket: "nowork", asks: 0, agent: { activity: NOW, last_turn: NOW - 1000 } },
    { key: "worked", name: "worked", bucket: "nowork", asks: 0, agent: { activity: NOW - 9999, last_turn: NOW - 10 } },
  ], { now: NOW });
  assert.deepStrictEqual(names(o.rest), ["worked", "repainted"]);
});

test("ported from brainstem's console rail tests: needs-you, working, then idle by last_turn with none last; snoozed parked", () => {
  const r = (session, bucket, extra) => ({ key: session, name: session, bucket, asks: 0,
                                           agent: Object.assign({ session, pane: bucket === "working" ? "working" : "prompt-idle" }, extra || {}) });
  const o = M.order([
    r("idle-old", "quiet", { last_turn: 100 }), r("idle-none", "nowork"), r("idle-new", "nowork", { last_turn: 300 }),
    r("idle-mid", "nowork", { last_turn: 200 }), r("busy", "working", { last_turn: 50 }),
    Object.assign(r("asking", "quiet", { last_turn: 10 }), { asks: 2 }), r("prompt", "dialog"),
    r("parked-one", "nowork", { last_turn: 1, snoozed: SNZ }), r("parked-busy", "working", { last_turn: 9, snoozed: SNZ }),
  ], { now: 1000 });
  assert.deepStrictEqual(new Set(names(o.needs)), new Set(["asking", "prompt"]));
  assert.deepStrictEqual(names(o.working), ["busy"]);
  assert.deepStrictEqual(names(o.rest), ["idle-new", "idle-mid", "idle-old", "idle-none"]);
  assert.deepStrictEqual(names(o.parked), ["parked-busy", "parked-one"], "snoozed rows are parked, whatever their state");
  assert.deepStrictEqual(M.order([], { now: 1000 }), { pinned: [], needs: [], working: [], rest: [], parked: [] });
});

test("a row without the new fields (an old daemon) is an ordinary un-parked, un-pinned row", () => {
  const o = M.order([{ key: "old", name: "old", bucket: "quiet", asks: 0, agent: { pane: "prompt-idle" } }], { now: NOW });
  assert.deepStrictEqual(names(o.rest), ["old"]);
});

test("order does not mutate its input and never loses a row", () => {
  const rows = [row("a", "quiet", 5), row("b", "working", 6), row("c", "dialog", 7), row("d", "nowork", 9 * 86400),
                row("e", "quiet", 1, { agent: { last_turn: NOW - 1, snoozed: SNZ, pinned: false } })];
  const before = JSON.stringify(rows);
  const o = M.order(rows, { now: NOW });
  assert.strictEqual(JSON.stringify(rows), before);
  const all = [].concat(o.pinned, o.needs, o.working, o.rest, o.parked);
  assert.strictEqual(all.length, rows.length);
  assert.deepStrictEqual(new Set(names(all)), new Set(names(rows)));
});

test("pinned lanes: by the pin file's group, then (all idle here) newest turn first within a group", () => {
  const p = (name, ago, g) => ({ key: name, name, bucket: "nowork", asks: 0,
                                 agent: { last_turn: NOW - ago, snoozed: null, pinned: g } });
  const o = M.order([p("commercial-new", 10, 2), p("steward-old", 9000, 1), p("steward-new", 20, 1),
                     p("commercial-old", 8000, 2), p("legacy-true", 5, true)], { now: NOW });
  assert.deepStrictEqual(o.pinned.map((r) => r.name),
                         ["legacy-true", "steward-new", "steward-old", "commercial-new", "commercial-old"]);
});
