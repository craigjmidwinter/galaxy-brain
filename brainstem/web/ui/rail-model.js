/* The cockpit rail's ordering rules: pure functions from the rows /api/fleet returned (plus the open asks) to the order and
   labels the rail shows. No DOM, no network, so node can test every rule (tools/rail_model_test.js). The ONE rail order.
   The fields it reads are /api/fleet's: `last_turn` (epoch seconds of the session's newest turn line, null when none; never
   `activity`, which any repaint resets), `snoozed` ({project, since} or null) and `pinned` (the operator's list).

   THE ORDER (the operator, 2026-12-01: "the cockpit UI has no sense of recency or priority"):
     1. PINNED: the sessions the operator listed in $CC_COCKPIT_STATE/cockpit-pinned (the row's `pinned`), above the lanes.
     2. NEEDS YOU: an open ask for the session, or a dialog on screen.
     3. WORKING.
     4. everything else, newest `last_turn` first, a row with none after every row with one. NEVER alphabetical (a name only
        breaks a tie).
     5. PARKED, at the bottom, in ONE group: a snoozed project's sessions, and a session idle with nothing in flight for
        more than 24 h. A parked row with an open ask is still NEEDS YOU, and a pinned row is never parked.
   Read-only: this decides how rows are listed; nothing here classifies a pane or writes anything. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) { module.exports = factory(); }
  else { root.RailModel = factory(); }
})(this, function () {
  "use strict";

  var PARK_AFTER = 24 * 3600;      // seconds: idle with nothing in flight for MORE than this is parked

  function lastOf(row) {
    var v = row.agent && row.agent.last_turn;
    return typeof v === "number" && v > 0 ? v : null;
  }

  /* The rail's age words, rounded exactly as ConsoleModel.ago has always written them (a test holds the two together). */
  function ageText(secs) {
    var d = Math.max(0, Math.floor(secs));
    if (d < 90) { return d + "s"; }
    if (d < 5400) { return Math.round(d / 60) + "m"; }
    if (d < 172800) { return Math.round(d / 3600) + "h"; }
    return Math.round(d / 86400) + "d";
  }

  /* One recency word per rail row, from `last_turn`: "active 3m ago" while the pane is working, otherwise "idle 2d"; "" when the
     session has no turn on the bus. `a` is an /api/fleet agent row. */
  function recencyLabel(a, now) {
    var t = a && a.last_turn;
    if (typeof t !== "number" || !(t > 0)) { return ""; }
    var d = Math.max(0, now - t);
    return a.pane === "working" ? "active " + ageText(d) + " ago" : "idle " + ageText(d);
  }

  function needsYou(row) { return row.bucket === "dialog" || (row.asks || 0) > 0; }

  /* Parked: snoozed, or (idle, nothing in flight: the `nowork` bucket) for more than PARK_AFTER. Needs-you and pinned rows are
     never parked. A row with no `last_turn` is never parked by age (nothing says how long it has been idle). */
  function isParked(row, now, parkAfter) {
    if (needsYou(row) || (row.agent && row.agent.pinned)) { return false; }
    if (row.agent && row.agent.snoozed) { return true; }          // {project, since}
    var last = lastOf(row);
    return row.bucket === "nowork" && last !== null && (now - last) > (parkAfter || PARK_AFTER);
  }

  /* Newest activity first; a row with no clock after every row with one; the name only breaks a tie. */
  function byRecency(x, y) {
    var a = lastOf(x), b = lastOf(y);
    if (a !== b) {
      if (a === null) { return 1; }
      if (b === null) { return -1; }
      return b - a;
    }
    return String(x.name).localeCompare(String(y.name));
  }

  /* rows: [{key, name, bucket, asks, agent: {last_turn, snoozed, pinned}}]; opts: {now, parkAfter}.
     Returns {pinned, needs, working, rest, parked}: arrays of the same row objects, each in display order. */
  function order(rows, opts) {
    var now = (opts && opts.now) || Date.now() / 1000;
    var parkAfter = opts && opts.parkAfter;
    var out = { pinned: [], needs: [], working: [], rest: [], parked: [] };
    rows.forEach(function (r) {
      if (r.agent && r.agent.pinned) { out.pinned.push(r); }
      else if (needsYou(r)) { out.needs.push(r); }
      else if (isParked(r, now, parkAfter)) { out.parked.push(r); }
      else if (r.bucket === "working") { out.working.push(r); }
      else { out.rest.push(r); }
    });
    // Pinned lanes: by the operator's GROUP (`pinned` is 1, 2, ... from the pin file's [header] order; `true` is group 1),
    // then, inside a group, like the rest of the rail: needs you, then working, then recency (an ask still surfaces).
    var grp = function (r) { var p = r.agent && r.agent.pinned; return typeof p === "number" ? p : 1; };
    out.pinned.sort(function (x, y) {
      var rx = needsYou(x) ? 0 : x.bucket === "working" ? 1 : 2, ry = needsYou(y) ? 0 : y.bucket === "working" ? 1 : 2;
      return grp(x) - grp(y) || rx - ry || byRecency(x, y);
    });
    ["needs", "working", "rest", "parked"].forEach(function (k) { out[k].sort(byRecency); });
    return out;
  }

  return { PARK_AFTER: PARK_AFTER, order: order, isParked: isParked, needsYou: needsYou, recencyLabel: recencyLabel,
           ageText: ageText };
});
