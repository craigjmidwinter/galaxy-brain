// THE COCKPIT — conductor-first, fleet-wide, read-only by default.
//
// Chat is the interface; the panels are the stores the Conductor already
// writes. `waiting on you` IS the stem-ask inbox, `board` IS the board log,
// `queue` IS on_deck across plans/<session>.yml, and the rail IS the fleet —
// this machine's tmux server plus every other runner gbd can see. This view
// renders those. It does not classify a pane, decide what reaches the operator, or
// notify; that filter stays in the one place that owns it.
//
// NOTHING HERE TAKES THE KEYBOARD. It used to: a focused pane forwarded every
// key to /api/type, which has no gate, so a stray click could answer a
// permission prompt. From off this machine the daemon now refuses raw keys
// outright, and the page no longer offers them. What it offers instead is a
// message QUEUED through /api/send — the one gate every agent goes through:
// refused on a dialog, held while a turn runs or while the composer holds text.

const $ = (id) => document.getElementById(id);
const CONDUCTOR = "conductor";

const SILENT = ["dead", "stalled", "never-started"];
// ENDED: a pane with no agent left in it (dead, never-started) or a remote
// session its runner reports not live. Hidden from the rail by default behind
// one "show ended (N)" toggle; `stalled` is not ended, it stays in view.
const ENDED = ["dead", "never-started"];
const ENDED_KEY = "cockpit.showEnded";
const isEnded = (a) => ENDED.includes(a.pane);
const remoteEnded = (s) => s.live === false || (s.live !== true && ENDED.includes(s.state));

// A VIEW PREFERENCE kept in this browser only. Storage can be absent or throw
// (private window, blocked site data); the default, hidden, holds then.
function loadShowEnded() {
  try { return localStorage.getItem(ENDED_KEY) === "1"; } catch (e) { return false; }
}
function saveShowEnded(v) {
  try { localStorage.setItem(ENDED_KEY, v ? "1" : "0"); } catch (e) { /* view only */ }
}
// The same for the "Parked (N)" group (sessions of a snoozed project): closed unless opened here.
const PARKED_KEY = "cockpit.showParked";
function loadShowParked() {
  try { return localStorage.getItem(PARKED_KEY) === "1"; } catch (e) { return false; }
}
function saveShowParked(v) {
  try { localStorage.setItem(PARKED_KEY, v ? "1" : "0"); } catch (e) { /* view only */ }
}

const S = {
  agents: [], plans: {}, ledger: "", bus: null,
  mode: "chat", open: null, screens: {}, rscreen: {}, rscreenAt: {},
  // A VIEW PREFERENCE, NOT MEMBERSHIP. Which band a session is in is recomputed
  // from the current fleet on every render; this only says whether the quiet
  // band is drawn open.
  quietOpen: false,
  conductorJob: "",
  endedOpen: loadShowEnded(),
  parkedOpen: loadShowParked(),
  lastOk: 0, lastErr: "",
  work: {},
  // The other runners, from /api/federation. Kept apart from `agents`: a pane
  // the daemon measured and a state another machine's bus reported are
  // different instruments, and the rail says which one each row came from.
  fed: null, remoteOpen: {},
  asks: null, board: null, refused: [],
  // GET /api/cloud, read only. `cloud` is the last answer, `cloudErr` why the last fetch failed; the
  // countdown is repainted every second from the clock, with no refetch.
  cloud: null, cloudErr: "",
  // The one cloud write: which box has its stop dialog open, the last refusal, what was typed, and the boxes a stop was sent for.
  stopOpen: "", stopMsg: "", stopTyped: "", stopSent: {},
  // ASK LINKS: what GET /api/decided last said (resolved asks), and the index both folds build (console-model.js).
  decided: null, askIdx: null,
  // What the existing /events stream has carried since this page opened, kept only for the conductor's
  // empty state: job lines and lines about the conductor itself. `evState` is "connecting", "open" or
  // "unavailable"; a stream that failed is reported as unavailable, never as nothing happened.
  evLines: [], evState: "connecting", evSince: Date.now(),
  // LAP 2: a local session opens on its transcript; `pane` is the raw screen. Reset to transcript on every jump.
  sessTab: "transcript", sessSig: "",
};

// A session is addressed by name here and by `name@runner` elsewhere. One key
// for both so the rail, the jump and the session view cannot disagree.
const isRemote = (key) => (key || "").includes("@");
// The runner is after the LAST @ — a mirrored name can carry one of its own
// (host-b lists `demo-frontend@laptop`).
const splitKey = (key) => {
  const i = key.lastIndexOf("@");
  return [key.slice(0, i), key.slice(i + 1)];
};
const remoteOf = (key) => {
  if (!S.fed || !isRemote(key)) return null;
  const [name, runner] = splitKey(key);
  const r = S.fed.runners.find((x) => x.runner === runner);
  return r ? r.sessions.find((x) => x.session === name) || null : null;
};
async function api(path, opts) {
  // stemd refuses a write with no bearer unless it carries X-Stem-Client: a
  // browser cannot add a custom header cross-site, so a rebinding or a
  // cross-site page cannot forge one (review C2 finding 1).
  opts = Object.assign({}, opts || {});
  if ((opts.method || "GET").toUpperCase() !== "GET") {
    opts.headers = Object.assign({ "X-Stem-Client": "gui" }, opts.headers || {});
  }
  const r = await fetch(path, opts);
  const b = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(b.error || r.statusText);
  return b;
}

function age(sec) {
  if (!sec) return "–";
  const d = Math.max(0, Math.floor(Date.now() / 1000 - sec));
  if (d < 60) return d + "s";
  if (d < 3600) return Math.floor(d / 60) + "m";
  if (d < 86400) return Math.floor(d / 3600) + "h";
  return Math.floor(d / 86400) + "d";
}
const dur = (s) => s == null ? "–" : s < 60 ? Math.round(s) + "s"
  : s < 3600 ? Math.round(s / 60) + "m" : Math.round(s / 3600) + "h";

// ---- Claude Code's own frame ----------------------------------------------
// The bottom of any Claude pane is a rule, the composer, another rule and the
// footer. Stripping it is what lets the Conductor's pane read as the
// conversation it is. Presentation only — nothing is summarised or re-ordered,
// and the raw pane is one keystroke away in the session view.
const CHROME = [
  /^[\s─-╿]*$/,
  /^❯[\s ]*$/,
  /^⏵⏵|^\? for shortcuts/,
  /new task\? \/clear to save/,
];
const isChrome = (t) => CHROME.some((re) => re.test(t));

// The screen arrives as TEXT with its SGR escapes (GET /api/screen's `text`); the escapes are dropped only to test a
// line, and the kept lines go to sgrNodes, which builds DOM (never HTML).
function stripChrome(text) {
  return (text || "").split("\n")
    .filter((l) => !isChrome(l.replace(/\x1b\[[0-9;:]*m/g, "").trim()))
    .join("\n").replace(/\n{3,}/g, "\n\n").replace(/^\n+|\n+$/g, "");
}


// ---- the rail --------------------------------------------------------------

function bucket(a, plan) {
  if (a.pane === "dialog") return "dialog";
  if (SILENT.includes(a.pane)) return "silent";
  if (a.pane === "working") return "working";
  // "no work" is not a pane state — it is idle AND an empty on_deck.
  if (a.pane === "prompt-idle" && plan && !plan.on_deck.length) return "nowork";
  return "quiet";
}

// A remote session's band, from what its own bus last said. Coarser than a
// local one on purpose: there is no pane here, only the last event.
function remoteBucket(s) {
  const st = s.state || "";
  // TWO INSTRUMENTS DISAGREEING. gbd says the process is live; that runner's
  // own pane reader (its stemd or sweep) read the pane as a shell. On
  // host-b's psmux every Claude pane is misread this way (katra: measure
  // pane classification on windows psmux), so the row is not called silent —
  // it is shown with the conflict, and folds with the quiet ones.
  if (s.live === true && SILENT.includes(st)) return "quiet";
  if (st === "dialog" || st === "needs_me" || st === "blocked") return "dialog";
  if (SILENT.includes(st)) return "silent";
  if (st === "working") return "working";
  if (s.live === false) return "gone";
  return "quiet";
}

// el(tag, cls, ...kids) -> element (LAP 5): the one DOM builder for fleet text. A string kid becomes a text node, never
// HTML; a node kid is appended; null/false kids are skipped. Every innerHTML this replaces lowers console_check's ceiling.
function el(tag, cls, ...kids) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  for (const k of kids) {
    if (k == null || k === false) continue;
    e.appendChild(typeof k === "string" ? document.createTextNode(k) : k);
  }
  return e;
}

function groupHead(text, sub) {
  return el("div", "rgrp", el("span", "eyebrow", text), sub ? el("span", "sub", sub) : null);
}

// A SHAPE PER STATE, so colour is never the only cue (LAP 1): a filled dot is working, a hollow ring is
// idle, a diamond needs you, a dash is dead, stalled, never-started or ended. aria-hidden: the state word on
// the second line already says it to a screen reader.
const GLYPH = { working: "\u25CF", quiet: "\u25CB", nowork: "\u25CB", dialog: "\u25C6", silent: "\u2013", gone: "\u2013" };

// How many loaded asks name this session (an ask's project is the session it was minted for). Zero when the
// inbox was not read: the badge is a convenience, and the asks panel is where an unread inbox says so.
function asksFor(name) {
  return openAsksOf(name).length;
}
// One grouping for the badge and the session view's strip: console-model.js's openAsksBySession, by `project`.
function openAsksOf(name) {
  const model = window.ConsoleModel;
  if (!model) {
    const list = (S.asks && S.asks.available !== false && S.asks.asks) || [];
    return list.filter((a) => a.project === name);
  }
  return model.openAsksBySession(S.asks)[name] || [];
}

// THE OPEN ASKS STRIP atop a session's view: its open asks as links that open the same card. Hidden when none.
// Rebuilt only when the list changes, so a focused link is not pulled out from under the keyboard.
function renderSessAsks(key) {
  const host = $("sess-asks");
  const name = isRemote(key) ? splitKey(key)[0] : key;
  const list = openAsksOf(name).filter((a) => S.askIdx && S.askIdx.byId[a.id]);
  const sigNow = key + "|" + list.map((a) => a.id + ":" + a.state).join(",");
  if (S.sessAsksSig === sigNow) return;
  S.sessAsksSig = sigNow;
  host.hidden = !list.length;
  if (!list.length) { host.replaceChildren(); return; }
  const head = document.createElement("span");
  head.className = "eyebrow amber";
  head.textContent = `open asks · ${list.length}`;
  const row = document.createElement("div");
  row.className = "sa-list";
  for (const a of list) {
    const text = (a.text || "").replace(/\s+/g, " ").trim();
    const b = askLink(a.id, `ask:${a.id}` + (text ? ` \u00B7 ${text.length > 90 ? text.slice(0, 90) + "\u2026" : text}` : ""));
    b.classList.add("sa-item");
    row.appendChild(b);
  }
  host.replaceChildren(head, row);
}

// TWO LINES: the name, then the state word (and, for another runner's row, which runner). textContent only.
function srow(key, name, b, label, title, runner) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = "srow is-" + b;
  row.setAttribute("aria-current", String(S.open === key));
  const g = document.createElement("span");
  g.className = "glyph";
  g.setAttribute("aria-hidden", "true");
  g.textContent = GLYPH[b] || "\u25CB";
  const txt = document.createElement("span");
  txt.className = "lines";
  const nm = document.createElement("span");
  nm.className = "nm";
  nm.textContent = name;
  const st = document.createElement("span");
  st.className = "st";
  st.textContent = label + (runner ? " \u00B7 " + runner : "");
  txt.append(nm, st);
  row.append(g, txt);
  const n = asksFor(name);
  if (n) {
    const badge = document.createElement("span");
    badge.className = "asks-n";
    badge.textContent = String(n);
    badge.setAttribute("aria-label", n + (n === 1 ? " open ask" : " open asks"));
    badge.title = "show in the Inbox";
    row.appendChild(badge);
  }
  if (title) row.title = title;
  // the asks badge opens the Inbox at this session's oldest open ask; the rest of the row opens the session
  row.onclick = (ev) => {
    const first = ev.target.closest && ev.target.closest(".asks-n") ? openAsksOf(name)[0] : null;
    if (first) showAsk(first.id, row); else jump(key);
  };
  // v2 (pass 2, gap 5): a + on every row opens it in a pane beside the conversation (two panes at least). The row is
  // a button, so the + is its sibling in a wrapper; callers hide the wrapper as they hid the row.
  const plus = el("button", "rplus", "+");
  plus.type = "button";
  plus.setAttribute("aria-label", `open ${name} in a pane beside`);
  plus.onclick = () => { if ($("stage").dataset.panes === "1") setPanes("2"); jump(key); };
  row.dataset.fkey = "row:" + key;
  plus.dataset.fkey = "plus:" + key;
  return el("div", "srow-wrap", row, plus);
}

// A disclosure: `+ N quiet`, closed by default, its own control.
function disclosure(n, open, word, toggle) {
  const q = document.createElement("button");
  q.type = "button";
  q.className = "quiet-n";
  q.setAttribute("aria-expanded", String(open));
  q.textContent = open ? `\u2013 hide ${n} ${word}` : `+ ${n} ${word}`;
  q.onclick = toggle;
  q.dataset.fkey = "disc:" + word;
  return q;
}

// EVERY SESSION IS RENDERED, EVERY TIME — a row that finished moves down the
// rail, it never disappears. `quietOpen` decides only whether the quiet rows
// are displayed; membership is recomputed from the current fleet each render.
function renderRail() {
  const live = S.agents.filter((a) => a.session !== CONDUCTOR);
  const rank = { dialog: 0, silent: 1, working: 2, nowork: 3, quiet: 4, gone: 5 };
  // THE ORDER (rail-model.js, tested in tools/rail_model_test.js; the one place it is decided): pinned lanes first, then what
  // needs you (a dialog, or open asks), then working, then everything else by last_turn newest first, never alphabetical. A
  // snoozed project's rows, and rows idle with nothing in flight for over 24 h, are parked at the very bottom.
  const nowSec = Date.now() / 1000;
  const order = window.RailModel.order(live.map((a) => ({ key: a.session, name: a.session, bucket: bucket(a, S.plans[a.session]),
                                                          asks: asksFor(a.session), agent: a })), { now: nowSec });
  const quiet = order.rest.filter((r) => r.bucket === "quiet");
  // MACHINES (parity matrix, 'machines'): each group head is one machine with its live-session count, from data
  // already loaded. Here: panes with an agent still in them, of every pane this server lists.
  const liveHere = live.filter((a) => !isEnded(a)).length;
  const host = [groupHead((S.fed && S.fed.self) || "this machine", `${liveHere} live of ${live.length} panes`)];
  let endedN = 0;

  const recent = (a, word) => [word, window.RailModel.recencyLabel(a, nowSec)].filter(Boolean).join(" \u00B7 ");
  const localRow = (r, listed) => {
    const a = r.agent, b = r.bucket;
    const el = srow(a.session, a.session, b, recent(a, b === "nowork" ? "no work" : a.pane));
    if (listed === "quiet" && !S.quietOpen && S.open !== a.session) el.hidden = true;
    if (isEnded(a)) {
      endedN++;
      el.hidden = !S.endedOpen && S.open !== a.session;
    }
    return el;
  };
  if (order.pinned.length) host.push(groupHead("Pinned", `${order.pinned.length} pinned`));
  for (const r of order.pinned) host.push(localRow(r, "pinned"));
  if (order.pinned.length && (order.needs.length || order.working.length || order.rest.length)) host.push(groupHead("Lanes", ""));
  for (const r of [...order.needs, ...order.working, ...order.rest]) host.push(localRow(r, r.bucket === "quiet" ? "quiet" : "main"));
  if (quiet.length) {
    const q = disclosure(quiet.length, S.quietOpen, "quiet", () => { S.quietOpen = !S.quietOpen; renderRail(); });
    q.title = "quiet = idle with work already on deck — nothing is asked of you";
    host.push(q);
  }

  // THE OTHER RUNNERS. Same bands, read from the bus rather than a pane, and
  // labelled with how old that reading is — a remote row cannot be fresher
  // than the last event its session sent.
  let remoteLoud = 0, remoteN = 0;
  // A federation answer without a runner list (an old daemon, a rig) is read as no runners, not a crash.
  for (const r of ((S.fed && Array.isArray(S.fed.runners)) ? S.fed.runners : [])) {
    const rrows = (r.sessions || []).map((s) => ({ s, b: remoteBucket(s) }))
      .sort((x, y) => rank[x.b] - rank[y.b] || (y.s.ts || 0) - (x.s.ts || 0));
    remoteN += rrows.length;
    // `observed`: a host no runner is (a fleet-worker VM), read by stem-sweep's pane adapter.
    // Each other machine: a runner (its sessions from its gbd and bus) or a host stem-sweep's pane adapter reads
    // (a fleet-worker VM, observed). Its address when it has one beside its name, and how many sessions are live
    // (`live: true` in /api/federation) of the ones listed, ended ones included.
    const liveN = rrows.filter(({ s }) => s.live === true).length;
    const where = r.host || r.addr || "";
    const counts = `${liveN} live · ${rrows.length} listed`;
    const sub = r.observed ? `${counts} · observed, read-only`
      : r.reachable ? `${counts} · bus state` : `unreachable — ${r.error || "no answer"}`;
    host.push(groupHead(r.runner + (where && where !== r.runner ? ` · ${where}` : ""), sub));
    // Per runner, live-but-quiet rows fold behind `+ N quiet`. Ended rows (the runner reports them not live, or
    // no agent is left) fold behind the ONE `show ended (N)` toggle below, with this machine's, never struck through.
    const open = !!S.remoteOpen[r.runner];
    const quietEls = [];
    for (const { s, b } of rrows) {
      const key = `${s.session}@${r.runner}`;
      const ended = remoteEnded(s);
      const label = (b === "quiet" && SILENT.includes(s.state) ? "live · " + (s.by || "pane") + " says " + s.state
        : ended && b === "gone" ? "ended" : (s.state || (s.live ? "live" : "?")))
        + (s.ts ? " · " + age(s.ts) : "");
      const el = srow(key, s.session, ended ? "gone" : b, label,
                      `${s.session} on ${r.runner} — ${s.state || "no state"}${s.by ? " (" + s.by + ")" : ""}`, r.runner);
      if (ended) {
        endedN++;
        el.hidden = !S.endedOpen && S.open !== key;
        host.push(el);
        continue;
      }
      if (b === "dialog" || b === "silent") remoteLoud++;
      if (b === "quiet") {
        if (!open && S.open !== key) el.hidden = true;
        quietEls.push(el);
        continue;
      }
      host.push(el);
    }
    if (quietEls.length) {
      host.push(...quietEls, disclosure(quietEls.length, open, "quiet",
        () => { S.remoteOpen[r.runner] = !open; renderRail(); }));
    }
  }
  if (endedN) {
    const t = document.createElement("button");
    t.type = "button";
    t.className = "quiet-n";
    t.setAttribute("aria-expanded", String(S.endedOpen));
    t.textContent = S.endedOpen ? `– hide ended (${endedN})` : `show ended (${endedN})`;
    t.title = "ended = no agent left in the pane, or a runner reports the session not live";
    t.onclick = () => { S.endedOpen = !S.endedOpen; saveShowEnded(S.endedOpen); renderRail(); };
    host.push(t);
  }
  // PARKED: this machine's sessions of a snoozed project, and those idle with nothing in flight for over 24 h, never in the
  // list above. One group at the bottom, closed by default; the open session's row stays visible.
  if (order.parked.length) {
    host.push(groupHead(`Parked (${order.parked.length})`, "snoozed, or idle over 24 h"));
    const parkedEls = order.parked.map(({ agent: a, bucket: b }) => {
      const sn = a.snoozed;
      const el = srow(a.session, a.session, b, recent(a, sn ? "snoozed" : b === "nowork" ? "no work" : a.pane),
                      sn ? `${a.session}: project ${sn.project} snoozed` + (sn.since ? " " + age(sn.since) + " ago" : "")
                         : `${a.session}: idle with nothing in flight for over 24 h`);
      el.hidden = !S.parkedOpen && S.open !== a.session;
      return el;
    });
    host.push(...parkedEls, disclosure(parkedEls.length, S.parkedOpen, "parked",
      () => { S.parkedOpen = !S.parkedOpen; saveShowParked(S.parkedOpen); renderRail(); }));
  }
  // KEYBOARD FOCUS SURVIVES THE REBUILD (LAP 6, verifier pass 3 N1): the rail is rebuilt on every refresh, which
  // dropped a focused row to <body> within seconds (so j/k then Enter, and the drawer's focus rule, failed). Each
  // focusable control carries a key (row:/plus:<session>, disc:<group>); the focused one is found again after the
  // rebuild, by key and by its position among controls with that key, and refocused without scrolling.
  const box = $("sessions");
  const prior = [...box.querySelectorAll("[data-fkey]")];
  const focused = prior.indexOf(document.activeElement);
  box.replaceChildren(...host);
  if (focused >= 0 && window.ConsoleModel) {
    const now = [...box.querySelectorAll("[data-fkey]")];
    const i = window.ConsoleModel.refocusIndex(prior.map((x) => x.dataset.fkey), focused, now.map((x) => x.dataset.fkey));
    if (i >= 0 && !now[i].closest("[hidden]")) now[i].focus({ preventScroll: true });
  }

  const n = (p) => live.filter((a) => a.pane === p).length;
  const silent = live.filter((a) => SILENT.includes(a.pane)).length;
  const waiting = S.waiting || 0;
  S.tally = `${live.length + remoteN} sessions · ${n("working")} working here`
    + (waiting ? ` · ${waiting} waiting on you` : "")
    + (silent ? ` · ${silent} silent` : "")
    + (remoteLoud ? ` · ${remoteLoud} need a look elsewhere` : "");
  paintFreshness();
}

const STALE_AFTER = 12;         // seconds; four missed polls

function paintFreshness() {
  const el = $("tally");
  if (!el) return;
  const since = S.lastOk ? Math.round((Date.now() - S.lastOk) / 1000) : null;
  const old = since != null && since >= STALE_AFTER;
  el.textContent = (S.tally || "…")
    + (S.lastErr ? ` · ${S.lastErr}`
       : old ? ` · ${since}s stale — this tab stopped polling` : "");
  el.classList.toggle("stale", !!(old || S.lastErr));
  el.title = el.textContent;   // LAP 5c: where the bar is too narrow and the tally is cut, the whole line is a hover away
}

function renderBus() {
  const b = S.bus;
  if (!b) return;
  $("bus-body").replaceChildren(
    `${b.unconsumed} unconsumed`, el("br", ""),
    `${(b.behind / 1024).toFixed(1)}kb behind`, el("br", ""),
    // NOT "sweep N ago". The launchd sweep stands down while the daemon is up;
    // Watch does that job continuously, so what is true is that it is watching.
    el("span", "dim", b.watching ? `watching · every ${Math.round(b.watch_every)}s` : "not watching"));
}

// ---- the chat: the Conductor's conversation --------------------------------
//
// THIS READS THE TRANSCRIPT, NOT THE SCREEN, and that is the whole of the
// scrollback fix. Claude Code runs in the terminal's alternate screen buffer,
// for which tmux keeps no scrollback whatsoever — `history_size` is 0 by
// construction, so `capture-pane -S -2000` returned the 52 rows that happened
// to be on screen and asking for more could never have worked. The depth
// argument was answering a question the source could not be asked.
//
// The conversation is written in full to ~/.claude/projects/<slug>/<uuid>.jsonl
// — every turn, structured. The daemon serves it tail-first at
// /api/transcript/<session>, and "earlier" pages further back by byte offset.
// Prose renders as prose, thinking and tool results collapse, and no
// chrome-stripping regex is involved, because there is no chrome to strip.
//
// The pane view is NOT replaced by this. It is still the only honest picture of
// a live repaint, a dialog or a TUI — it is just no longer pretending to be
// history. If the transcript cannot be resolved this falls back to it and says
// on screen which source it is showing.

const CHAT_PAGE = 120;

function partEl(p) {
  if (p.kind === "text") {
    const d = document.createElement("div");
    d.className = "p";
    fillLinked(d, p.text);
    return d;
  }
  if (p.kind === "thinking" || p.kind === "result") {
    const d = document.createElement("details");
    d.className = p.kind === "result" ? "res" + (p.error ? " err" : "") : "think";
    const s = document.createElement("summary");
    const first = (p.text || "").trim().split("\n")[0] || "";
    s.textContent = p.kind === "thinking"
      ? "thinking · " + first.slice(0, 80)
      : (p.error ? "error · " : "result · ") + first.slice(0, 80);
    d.appendChild(s);
    const b = document.createElement("div");
    b.className = "b";
    fillLinked(b, p.text);
    d.appendChild(b);
    return d;
  }
  const d = document.createElement("div");   // tool_use: textContent only, the name and its target as given
  d.className = "tool";
  const tn = document.createElement("span");
  tn.className = "tn";
  tn.textContent = p.name || "tool";
  const tg = document.createElement("span");
  tg.className = "tg";
  fillLinked(tg, p.text ? " " + p.text : "");
  d.append(tn, tg);
  return d;
}

// A RUN OF TOOL CALLS IS ONE LINE (LAP 1): consecutive tool calls, with the results that came back between
// them, fold into one details element labelled with the call count; prose and thinking stay where they are.
function partsEls(parts) {
  const out = [];
  let run = null, calls = 0;
  const close = () => {
    if (!run) return;
    const d = document.createElement("details");
    d.className = "calls";
    const s = document.createElement("summary");
    s.textContent = calls === 1 ? "1 tool call" : calls + " tool calls";
    d.appendChild(s);
    for (const el of run) d.appendChild(el);
    out.push(d);
    run = null; calls = 0;
  };
  for (const p of parts || []) {
    const isTool = p.kind !== "text" && p.kind !== "thinking";
    if (!isTool) { close(); out.push(partEl(p)); continue; }
    run = run || [];
    run.push(partEl(p));
    if (p.kind !== "result") calls++;
  }
  close();
  return out;
}

// A user-role turn that holds only tool results is the harness handing results back, not the operator
// speaking: it is never labelled `you`, and its parts join the agent turn before it.
const resultsOnly = (t) => t.role === "user" && (t.parts || []).length > 0
  && (t.parts || []).every((p) => p.kind === "result");

// A turn's clock time (HH:MM, local) from its transcript timestamp; nothing when it has none.
const hhmm = (ts) => { const d = ts ? new Date(ts) : null; return d && !isNaN(d) ? d.toTimeString().slice(0, 5) : ""; };

function turnEl(t, agent) {
  const turn = document.createElement("div");
  turn.className = "turn is-" + (t.role || "assistant");
  const name = t.role === "user" ? "you" : t.role === "system" ? "system" : (agent || "conductor");
  // v2: an agent or system turn carries its speaker's initial in a ring (decoration, aria-hidden); the who line
  // is "name · HH:MM", as in the thread of Operator Console v2.
  if (t.role !== "user") {
    const av = document.createElement("span");
    av.className = "av";
    av.setAttribute("aria-hidden", "true");
    av.textContent = name.charAt(0).toUpperCase();
    turn.appendChild(av);
  }
  const who = document.createElement("div");
  who.className = "who";
  const at = hhmm(t.ts);
  who.textContent = at ? `${name} \u00B7 ${at}` : name;
  if (t.role === "user") {
    // v2 (pass 2, gap 12): your bubble holds only your words; "you · HH:MM" sits under it, right-aligned. The delivery
    // state the design puts beside it is held: the queue's records are not joined to transcript turns.
    turn.appendChild(el("div", "bubble", ...partsEls(t.parts)));
    turn.appendChild(who);
    return turn;
  }
  turn.appendChild(who);
  for (const p of partsEls(t.parts)) turn.appendChild(p);
  return turn;
}

// THE THREAD'S OWN ITEMS (LAP 5b, pass 2 gaps 11 and 13): a day line wherever the date changes, the job lines this
// page has seen for jobs the session asked for (from the existing /events stream), and the read-only choose card for
// each open ask the thread names, set once, right after the turn that first names it.
function jobLinesFor(key) {
  const jid = (e) => (e.session || "").replace(/^job\//, "");
  const ids = new Set(S.evLines.filter((e) => e.job && e.job.requester === key).map(jid));
  return S.evLines.filter((e) => /^job-/.test(e.state || "") && ids.has(jid(e)));
}
function dayLine(d) {
  const today = new Date().toDateString() === d.toDateString();
  const day = today ? "Today" : d.toLocaleDateString([], { month: "short", day: "numeric" });
  return el("div", "dayline", el("span", "", `${day} \u00B7 ${d.toTimeString().slice(0, 5)}`));
}
// A job line in the design's shape (pass 3 addendum): `HH:MM:SS job-claimed <job> on <runner> 2s`, then the line's
// message, muted. The job is shown by a short form of its id (the id's last 8 characters; the full id is the title),
// and the figure, in the signal colour, is the time since this job's previous line on the page, a measured fact.
function jobLine(e, since) {
  const d = new Date((e.ts || 0) * 1000);
  const id = (e.session || "").replace(/^job\//, "");
  const job = el("span", "d", id.length > 12 ? "\u2026" + id.slice(-8) : id);
  job.title = id;
  const host = e.job && e.job.assignee && e.job.assignee.name;
  return el("div", "evline", el("span", "t", isNaN(d) ? "" : d.toTimeString().slice(0, 8)), el("span", "k", e.state),
    job, host ? el("span", "d", "on " + host) : null, since != null ? el("span", "f", dur(since)) : null,
    e.msg ? el("span", "m", e.msg) : null);
}
function threadAskCard(rec) {
  const card = askCard(rec);
  const wrap = el("div", "askcard inline in-thread", card);
  loadAskMedia(rec.id, card.querySelector(".ac-media"));
  return wrap;
}

// Turns -> elements. A result-only user turn attaches to the agent turn before it, and consecutive agent turns
// are one turn (the transcript writes each assistant message separately), so a run of tool calls folds once.
function turnsFrag(turns, agent, jobs) {
  const merged = [];
  for (const t of turns || []) {
    const prev = merged[merged.length - 1];
    const agentish = resultsOnly(t) || t.role === "assistant";
    if (agentish && prev && prev.role === "assistant") {
      merged[merged.length - 1] = Object.assign({}, prev, { parts: (prev.parts || []).concat(t.parts || []) });
      continue;
    }
    if (resultsOnly(t)) { merged.push(Object.assign({}, t, { role: "assistant" })); continue; }
    merged.push(t);
  }
  const frag = document.createDocumentFragment();
  const pending = (jobs || []).slice().sort((a, b) => (a.ts || 0) - (b.ts || 0));
  const asked = new Set();
  const lastAt = {};   // each job's previous line time, for the figure on the next
  let lastDay = "";
  const stamp = (ms) => {
    if (!ms || isNaN(ms)) return;
    const d = new Date(ms);
    if (d.toDateString() !== lastDay) { lastDay = d.toDateString(); frag.appendChild(dayLine(d)); }
  };
  const flushJobs = (until) => {
    while (pending.length && (until == null || (pending[0].ts || 0) * 1000 <= until)) {
      const e = pending.shift();
      stamp((e.ts || 0) * 1000);
      const jk = e.session || "";
      frag.appendChild(jobLine(e, jk in lastAt ? Math.max(0, (e.ts || 0) - lastAt[jk]) : null));
      lastAt[jk] = e.ts || 0;
    }
  };
  for (const t of merged) {
    const ms = Date.parse(t.ts || "");
    if (!isNaN(ms)) flushJobs(ms);
    stamp(ms);
    const node = turnEl(t, agent);
    frag.appendChild(node);
    for (const a of node.querySelectorAll(".asklink[data-ask]")) {
      const rec = S.askIdx && S.askIdx.byId[a.dataset.ask];
      if (!rec || asked.has(rec.id) || !(rec.status === "open" || rec.status === "seen")) continue;
      asked.add(rec.id);
      frag.appendChild(threadAskCard(rec));
    }
  }
  flushJobs(null);
  return frag;
}

// A cheap signature, so an unchanged conversation is not re-laid-out 50 times a
// minute and does not fight the scroll position while they are reading it.
// The ask index's key rides along, so a transcript drawn before the asks loaded is relinked once they have.
const sig = (turns) => ((S.askIdx && S.askIdx.key) || "") + "|" + turns.length + ":" +
  (turns.length ? (turns[turns.length - 1].ts || "") + ":" +
    JSON.stringify(turns[turns.length - 1].parts).length : "");

// A PARKED CONDUCTOR: its pane is a front end for a Claude Code background job,
// and the transcript answer says so (how "parked", job = the jobId). Typing in
// the pane reaches the job, so the chat box still sends; the column says where.
function paintChatJob(r) {
  const job = r && r.how === "parked" ? String(r.job || "") : "";
  S.conductorJob = r && r.how === "parked" ? (job || "?") : "";
  const el = $("chat-job");
  if (!el) return;
  el.hidden = !S.conductorJob;
  el.textContent = S.conductorJob ? `running as a background job (${S.conductorJob})` : "";
}

async function paintChat() {
  const el = $("conv");
  const box = $("transcript");
  const follow = box.scrollHeight - box.clientHeight - box.scrollTop < 60;
  let r;
  try {
    r = await api(`/api/transcript/${CONDUCTOR}?limit=${CHAT_PAGE}`);
  } catch (e) {
    return paintChatFromPane(e.message);
  }
  paintChatJob(r);
  if (!r.turns || !r.turns.length) return paintChatFromPane(r.why || "");
  // ONCE THEY HAVE PAGED BACK, LEAVE IT ALONE. This repaints on a 1.2s timer, and
  // a repaint rebuilds from the tail — which threw away every earlier page the
  // moment it fired, so "load earlier" appeared to do nothing at all. Reading
  // history and following a live conversation are different modes; scrolling
  // back to the bottom is what returns to following.
  if (S.chatPaged) return;
  const cjobs = jobLinesFor(CONDUCTOR);
  if (S.chatSig === sig(r.turns) + "|j" + cjobs.length) return;
  S.chatSig = sig(r.turns) + "|j" + cjobs.length;
  S.chatMore = r.more || 0;

  const host = document.createDocumentFragment();
  if (S.chatMore) {
    const b = document.createElement("button");
    b.className = "earlier";
    b.textContent = "load earlier";
    b.onclick = () => loadEarlier(b);
    host.appendChild(b);
  }
  // WHICH FILE, AND HOW SURE. `newest` means the window carried no
  // @cc_session_id stamp yet, so the file is a guess whenever two sessions
  // share a directory. Shown rather than hidden — a conversation view that is
  // silently the wrong conversation is the worst failure this could have.
  if (r.how === "newest") {
    const n = document.createElement("div");
    n.className = "srcnote";
    n.textContent = "showing the newest transcript in this directory — no "
      + "@cc_session_id stamp on this window yet, so this is a guess if two "
      + "sessions share a cwd. Exact after its next hook fires.";
    host.appendChild(n);
  }
  host.appendChild(turnsFrag(r.turns, undefined, cjobs));
  el.replaceChildren(host);
  el.classList.add("convo");
  el.classList.remove("is-screen");
  if (follow) box.scrollTop = box.scrollHeight;
}

async function loadEarlier(btn) {
  if (!S.chatMore) return;
  btn.disabled = true;
  btn.textContent = "loading…";
  try {
    const r = await api(`/api/transcript/${CONDUCTOR}?limit=${CHAT_PAGE}&before=${S.chatMore}`);
    S.chatMore = r.more || 0;
    const box = $("transcript");
    const before = box.scrollHeight;
    const frag = document.createDocumentFragment();
    frag.appendChild(turnsFrag(r.turns || []));
    btn.replaceWith(frag);
    if (S.chatMore) {
      const b = document.createElement("button");
      b.className = "earlier";
      b.textContent = "load earlier";
      b.onclick = () => loadEarlier(b);
      $("conv").prepend(b);
    }
    // Keep their eye where it was: prepending content must not move the text they
    // are reading, which is the one thing that makes a scrollback unusable.
    box.scrollTop += box.scrollHeight - before;
    S.chatPaged = true;
  } catch (e) {
    btn.disabled = false;
    btn.textContent = "load earlier — " + e.message;
  }
}

// The fallback, and it is labelled. Still the rendered pane, still stripped of
// Claude's frame — it just no longer claims to be the history.
async function paintChatFromPane(why) {
  const conv = $("conv");
  const box = $("transcript");
  const follow = box.scrollHeight - box.clientHeight - box.scrollTop < 40;
  try {
    const r = await api(`/api/screen/${CONDUCTOR}?lines=200`);
    const text = stripChrome(typeof r.text === "string" ? r.text : "");
    if (S.screens[CONDUCTOR] === text) return;
    S.screens[CONDUCTOR] = text;
    conv.classList.remove("convo");
    conv.classList.add("is-screen");   // terminal text keeps the pane's colours: drawn on the terminal ground
    conv.replaceChildren(el("div", "srcnote", "no transcript for this session — showing "
      + "the live pane instead, which is the last screen only." + (why ? ` (${why})` : "")), sgrNodes(text));
    if (follow) box.scrollTop = box.scrollHeight;
  } catch (e) {
    conv.classList.remove("convo", "is-screen");
    // No conductor on this server, or stemd not answering at all: either way the column is the card, which
    // names what it could and could not read. Never blank, never a bare error string.
    conv.replaceChildren(conductorCard(/no such session/i.test(e.message) ? "" : e.message));
  }
}

// THE CONDUCTOR'S EMPTY STATE IS NEVER BLANK (LAP 1). Built only from what this page already loads: the
// /api/fleet poll and the lines the existing /events stream carried since the page opened. No new request.
// Each source says what it read; a source that failed says "unavailable", never zero. textContent only.
function conductorCard(err) {
  const card = document.createElement("div");
  card.className = "empty-card";
  const line = (cls, text) => { const d = document.createElement("div"); d.className = cls; d.textContent = text; return d; };
  card.appendChild(line("h", err ? `conductor: unavailable (${err})` : "conductor is not on this tmux server"));
  // Brainstem's parked-client wording (6d8cd5f1), in this one card: the last transcript answer named a background job.
  if (S.conductorJob) card.appendChild(line("row", `running as a background job (${S.conductorJob})`));
  const since = age(Math.floor(S.evSince / 1000));
  const evOk = S.evState !== "unavailable";
  // last known state: the newest /events line about the conductor
  const mine = S.evLines.filter((e) => e.session === CONDUCTOR && e.state);
  const last = mine[mine.length - 1];
  card.appendChild(line("row", !evOk ? "last known state: unavailable (/events is not connected)"
    : last ? `last known state: ${last.state} · ${age(last.ts)} ago (/events)`
    : `last known state: no line about it on /events since this page opened (${since} ago)`));
  // the fleet poll: what it read, and when
  card.appendChild(line("row", S.lastErr ? `/api/fleet: unavailable (${S.lastErr})`
    : S.lastOk ? `/api/fleet read ${Math.round((Date.now() - S.lastOk) / 1000)}s ago: not listed among `
      + `${S.agents.length} session${S.agents.length === 1 ? "" : "s"} on this server`
    : "/api/fleet: not read yet"));
  // its jobs: job-* lines whose job names it as the requester, folded by console-model.js's jobFeed
  const model = window.ConsoleModel;
  const ids = new Set(S.evLines.filter((e) => e.job && e.job.requester === CONDUCTOR)
    .map((e) => (e.session || "").replace(/^job\//, "")));
  const jobs = model ? model.jobFeed(S.evLines.filter((e) => ids.has((e.session || "").replace(/^job\//, ""))), 8) : null;
  if (!evOk || !model) {
    card.appendChild(line("row", "its jobs: unavailable (" + (!model ? "console-model.js did not load" : "/events is not connected") + ")"));
  } else if (!jobs.length) {
    card.appendChild(line("row", `its jobs: none on /events since this page opened (${since} ago)`));
  } else {
    card.appendChild(line("row", `its jobs, newest first (/events, since this page opened):`));
    for (const j of jobs) card.appendChild(line("job", `${j.id} · ${j.state} · ${age(j.ts)} ago`));
  }
  card.appendChild(line("hint", err || S.lastErr
    ? "Nothing on this page is current until stemd answers again; it retries on its own."
    : "The rail and the panels are still live. A conductor session opens with stem-open."));
  return card;
}
// ---- ask links: an ask id in any transcript opens that ask's card in place ---------------------------
//
// ONE linkify for every transcript renderer. Ids resolve only against what this page already loaded (GET /api/asks
// and GET /api/decided, folded by console-model.js's askIndex); anything else stays text. Every string is set with
// textContent, never as HTML: transcript and ask text are untrusted.
function fillLinked(el, text) {
  const model = window.ConsoleModel;
  const parts = model && S.askIdx ? model.linkAsks(text, S.askIdx) : [String(text == null ? "" : text)];
  if (parts.length === 1 && typeof parts[0] === "string") { el.textContent = parts[0]; return; }
  el.replaceChildren();
  for (const p of parts) {
    if (typeof p === "string") { el.appendChild(document.createTextNode(p)); continue; }
    el.appendChild(askLink(p.id, p.text));
  }
}

// An ask mention anywhere (a thread, the open-asks strip, the jump box) is one button: it opens the Inbox at that ask.
function askLink(id, label) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "asklink";
  b.dataset.ask = id;
  b.textContent = label;
  b.setAttribute("aria-label", `ask ${id}: show it in the Inbox`);
  b.onclick = (ev) => { ev.preventDefault(); ev.stopPropagation(); showAsk(id, b); };
  return b;
}

const ASK_STATUS = { open: "open", seen: "open · seen", answered: "answered", resolved: "resolved" };

// This page's own link to one ask: the same page with #ask=<id>, which a cold load or a hashchange opens (showAsk).
const askHref = (id) => location.origin + location.pathname + location.search + "#ask=" + id;

// COPY. The clipboard API needs a secure context and a permission; where it is refused, the text is put in a
// read-only box, selected, so the operator copies it by hand. Either way the button says what happened.
function copyText(text, btn, label, boxLabel) {
  const said = (t) => {
    btn.textContent = t;
    setTimeout(() => { if (btn.isConnected) btn.textContent = label; }, 2000);
  };
  const byHand = () => {
    let box = btn.parentNode && btn.parentNode.querySelector(".ac-copybox");
    if (!box) {
      box = el("input", "ac-copybox");
      box.readOnly = true;
      box.setAttribute("aria-label", boxLabel);
      btn.after(box);
    }
    box.value = text;
    box.focus();
    box.select();
    said("copy it from the box");
  };
  try {
    if (!navigator.clipboard || !window.isSecureContext) { byHand(); return; }
    navigator.clipboard.writeText(text).then(() => said("copied"), byHand);
  } catch { byHand(); }
}

// COPY LINK: this page's own #ask=<id> link.
function copyAskLink(id, btn) { copyText(askHref(id), btn, "copy link", `link to ask ${id}`); }

// The terminal command that answers an ask: stem-answer-sign signs on the operator's own machine with a key they
// enrolled. The copy button copies it up to the choice, which the operator types.
const answerCmd = (id) => `stem-answer-sign ${id} `;

// THE CARD. What the ask record carries: the question, who asked, its status and when; its own #ask link and a copy
// button; and, for an open ask, how to answer it. READ-ONLY: this page has no ask-answer write (an answer needs a
// signature by a key the operator enrolled), so the foot shows the terminal command that answers THIS ask
// (stem-answer-sign, or the example client), with a copy button. It links nowhere.
// askCard(ask) -> element, pure DOM from an ask record (askIndex's shape) and nothing else. Its `.ac-media` slot is
// empty; whoever mounts the card fills it (fillAskMedia) for an open ask.
function askCard(ask) {
  const line = (cls, text) => el("div", cls, text);
  const open = ask.status === "open" || ask.status === "seen";
  const card = el("div", "ac");
  const title = line("ac-title", `ask:${ask.id}` + (ask.project ? ` · ${ask.project}` : ""));
  title.id = "ac-title-" + ask.id;
  const self = el("a", "ac-self", "#ask=" + ask.id);
  self.href = "#ask=" + ask.id;
  self.dataset.fkey = "self:" + ask.id;
  self.setAttribute("aria-label", `link to ask ${ask.id}`);
  self.onclick = (ev) => { ev.preventDefault(); showAsk(ask.id, self); };
  const copy = el("button", "abtn ac-copy", "copy link");
  copy.type = "button";
  copy.dataset.fkey = "copy:" + ask.id;
  copy.setAttribute("aria-label", `copy the link to ask ${ask.id}`);
  copy.onclick = () => copyAskLink(ask.id, copy);
  const head = el("div", "ac-head", title, el("span", "ac-links", self, copy));
  const when = open ? `asked ${age(ask.opened)} ago` : `${ask.status} ${age(ask.at)} ago · asked ${age(ask.opened)} ago`;
  const snoozed = open && ask.snoozedUntil && ask.snoozedUntil > Date.now() / 1000;
  const status = line("ac-status is-" + ask.status, `${ASK_STATUS[ask.status] || ask.status}`
    + (snoozed ? " · snoozed" : "") + ` · ${when}` + (ask.resolver ? ` · by ${ask.resolver}` : ""));
  const q = line("ac-q", ask.text || "(the record carries no question text)");
  const media = el("div", "ac-media");
  let foot;
  if (!open) {
    foot = line("ac-foot", "Closed. Nothing to answer.");
  } else {
    const cmd = el("code", "ac-cmd", answerCmd(ask.id) + "<choice>");
    const cbtn = el("button", "abtn ac-copy", "copy command");
    cbtn.type = "button";
    cbtn.dataset.fkey = "cmd:" + ask.id;
    cbtn.setAttribute("aria-label", `copy the command that answers ask ${ask.id}`);
    cbtn.onclick = () => copyText(answerCmd(ask.id), cbtn, "copy command", `command that answers ask ${ask.id}`);
    foot = el("div", "ac-foot",
      el("div", "", "This page cannot answer an ask. Answer it from a terminal (or with the example client):"),
      el("div", "ac-cmdrow", cmd, cbtn));
  }
  card.append(head, status, q, media, foot);
  return card;
}

// An open ask's image and options, from one GET /api/requests row (`item`), or why there are none. Text only.
function fillAskMedia(host, item, why) {
  host.replaceChildren();
  if (why) { host.textContent = why; return; }
  if (!item) { host.textContent = "options: not listed by /api/requests (it may have just closed)"; return; }
  const img = (url, alt) => {
    // https only, as stem-ask admits them; the image is fetched with no referrer.
    if (typeof url !== "string" || !/^https:\/\/[^\s]+$/.test(url)) return null;
    const i = document.createElement("img");
    i.src = url; i.alt = alt; i.loading = "lazy"; i.referrerPolicy = "no-referrer";
    return i;
  };
  const main = img(item.image, "the ask's image");
  if (main) host.appendChild(main);
  const opts = item.options || [];
  if (opts.length) {
    const ul = document.createElement("ul");
    ul.className = "ac-opts";
    opts.forEach((o, i) => {
      const li = document.createElement("li");
      const oi = img((item.option_images || [])[i], `option ${i + 1}`);
      if (oi) li.appendChild(oi);
      li.appendChild(document.createTextNode(String(o)));
      ul.appendChild(li);
    });
    host.appendChild(ul);
  } else {
    // pass 3 N2: plain words, not the request's kind word ("a answer ask" read wrong twice over)
    const written = !item.kind || item.kind === "answer" || item.kind === "free-text";
    host.appendChild(document.createTextNode(written ? "no options: it takes a written answer" : "no options listed"));
  }
}

// A thread's card reads its own row (once per card); the Inbox's cards use the one read the Inbox made (S.reqs).
async function loadAskMedia(id, host) {
  host.replaceChildren(document.createTextNode("reading its options…"));
  let item = null;
  try {
    const r = await api("/api/requests");
    item = (r.requests || []).find((x) => x && x.id === id) || null;
  } catch (e) {
    if (host.isConnected) fillAskMedia(host, null, `options: unavailable (${e.message})`);
    return;
  }
  if (host.isConnected) fillAskMedia(host, item);
}

// ---- waiting on you: the stem-ask inbox ------------------------------------
//
// THE INBOX, NOT THE LEDGER. ledger.md is legacy prose; an ask is minted with
// stem-ask, is a fold over the bus, and closes only when it is resolved. So an
// open ask is waiting on the operator by construction, and this panel shows every one
// of them: the ones opened in the last 24 h first, newest first and marked "New",
// then the rest oldest first — the oldest is the one ignored longest. A dialog on a
// pane that nobody has minted yet still leads, because the pane is already true.
//
// FIND IT (cockpit asks, Part A). The Inbox is where an ask lives: every click on an ask opens it here, at that card,
// and the search box and the four chips narrow it. The find state ({q, f, session, ask}, console-model.js) lives in
// the URL hash, so a link reproduces it. The ask the operator opened is always listed even when the filter would hide
// it, so a click never lands on nothing.

function clampEl(cls, ...kids) {
  return el("div", cls + " clamp", ...kids);
}

function moreBtn(txt) {
  const more = document.createElement("button");
  more.className = "abtn";
  more.textContent = "full text";
  more.onclick = () => {
    const clamped = txt.classList.toggle("clamp");
    more.textContent = clamped ? "full text" : "collapse";
  };
  return more;
}

const FIND_EMPTY = { ask: null, inbox: false, q: "", f: ["open", "snoozed"], session: "" };
S.find = window.ConsoleModel ? window.ConsoleModel.parseAskHash(location.hash) : Object.assign({}, FIND_EMPTY);
S.reqs = null; S.reqsErr = "";            // the Inbox's one GET /api/requests: option text and media
S.askOpen = {};                           // which Inbox cards show their full question
S.findNote = ""; S.pendingAsk = null; S.refetching = null; S.refetched = {}; S.wideDecided = false;
S.flash = null;                           // {id, until}: the card just opened, highlighted for 2 s
S.asksSig = "";

// The session "this session" means: the one open in the cockpit, by name (a remote key without its runner).
const currentSession = () => (S.open ? (isRemote(S.open) ? splitKey(S.open)[0] : S.open) : "");

function writeHash() {
  const h = window.ConsoleModel ? window.ConsoleModel.buildAskHash(S.find) : "";
  if (h && location.hash !== h) { try { history.replaceState(history.state, "", h); } catch { /* the link is not kept */ } }
}
function clearHash() {
  if (!location.hash) return;
  try { history.replaceState(history.state, "", location.pathname + location.search); } catch { /* nothing kept */ }
}

// The search box and the chips show S.find. Each chip is a toggle button (aria-pressed), never a colour alone.
function syncFindControls() {
  const q = $("asks-q");
  if (document.activeElement !== q && q.value !== S.find.q) q.value = S.find.q;
  const here = currentSession();
  for (const b of document.querySelectorAll("#asks-chips button")) {
    const k = b.dataset.f;
    if (k === "session") {
      const on = !!S.find.session;
      b.setAttribute("aria-pressed", String(on));
      b.textContent = on && S.find.session !== here ? `session: ${S.find.session}` : "this session";
      b.disabled = !on && !here;
      b.title = !on && !here ? "open a session first" : "";
    } else {
      b.setAttribute("aria-pressed", String(S.find.f.includes(k)));
    }
  }
}

// A change of search or chips is a new look: the ask opened before is no longer pinned to the list.
function setFind(patch) {
  Object.assign(S.find, patch, { ask: null, inbox: true });
  S.findNote = "";
  writeHash();
  renderAsks(true);
}
$("asks-q").addEventListener("input", (ev) => setFind({ q: ev.target.value }));
for (const b of document.querySelectorAll("#asks-chips button")) {
  b.addEventListener("click", () => {
    const k = b.dataset.f;
    if (k === "session") { setFind({ session: S.find.session ? "" : currentSession() }); return; }
    setFind({ f: S.find.f.includes(k) ? S.find.f.filter((x) => x !== k) : S.find.f.concat([k]) });
  });
}

// The Inbox, shown: the pane beside the others on a wide screen, the inbox tab on one column (out of a session, as
// the Asks button does). Its one read of /api/requests follows.
function openInboxPane() {
  if ($("panes").offsetParent) {
    if (!S.inbox) setInbox(true);
  } else {
    if (S.mode === "session") back();
    S.lastTab = "board";
    setTab("board");
  }
  loadReqs();
}
const inboxShown = () => !!S.inbox || $("stage").dataset.tab === "board";

async function loadReqs() {
  try { S.reqs = await api("/api/requests"); S.reqsErr = ""; } catch (e) { S.reqsErr = e.message || "no answer"; }
  renderAsks();
}

// OPEN ONE ASK: the Inbox, at its card, scrolled into view, focused and highlighted for 2 s. An id this page has not
// loaded is looked for once more (GET /api/asks and a wider GET /api/decided); still unknown, the Inbox says so.
function showAsk(id, opener) {
  S.find.ask = id;
  S.find.inbox = true;
  writeHash();
  openInboxPane();
  focusAsk(id, opener);
}

function focusAsk(id) {
  const model = window.ConsoleModel;
  if (!model) return;
  if (S.refetching === id) return;            // the one refetch is in flight; it calls back here
  const r = model.resolveAsk(id, S.askIdx, !!S.refetched[id]);
  S.pendingAsk = null;
  S.findNote = "";
  if (r === "found") {
    S.flash = { id, until: Date.now() + 2000 };
    renderAsks(true);
    const card = $("asks").querySelector(`[data-ask-card="${id}"]`);
    if (card) {
      card.scrollIntoView({ block: "nearest" });
      card.focus({ preventScroll: true });
    }
    setTimeout(unflash, 2050);
    return;
  }
  if (r === "wait") { S.pendingAsk = id; S.findNote = `reading the asks to find ask:${id}…`; renderAsks(true); return; }
  if (r === "refetch") {
    S.pendingAsk = id;
    S.refetching = id;
    S.findNote = `ask:${id} is not loaded yet: reading the asks again…`;
    renderAsks(true);
    loadSlow(true);
    return;
  }
  S.findNote = r === "unknown"
    ? `ask:${id} is not in this page's records: it is not open here, and not among the newest 1000 closed asks `
      + "/api/decided lists. An ask minted on another machine is not loaded by this page either; read it on that machine."
    : "that link does not name an ask.";
  renderAsks(true);
  const note = $("asks-note");
  note.setAttribute("tabindex", "-1");
  note.focus({ preventScroll: true });
}

// The highlight fades; the card keeps aria-current while it is the ask the URL names.
function unflash() {
  if (S.flash && Date.now() < S.flash.until) return;
  S.flash = null;
  for (const c of document.querySelectorAll("#asks .is-flash")) c.classList.remove("is-flash");
  for (const m of document.querySelectorAll("#asks .ac-mark")) m.remove();
}

// One Inbox card: the ask card set inline, its question clamped with "full text", its options from the Inbox's read.
function inboxCard(row) {
  const rec = row.rec;
  const card = askCard(rec);
  const wrap = el("div", "askcard inline", card);
  wrap.dataset.askCard = rec.id;
  wrap.dataset.fkey = "card:" + rec.id;
  wrap.tabIndex = -1;
  wrap.setAttribute("role", "article");
  wrap.setAttribute("aria-labelledby", "ac-title-" + rec.id);
  if (rec.id === S.find.ask) wrap.setAttribute("aria-current", "true");
  if (S.flash && S.flash.id === rec.id && Date.now() < S.flash.until) {
    wrap.classList.add("is-flash");
    // not colour alone: an outline AND words
    wrap.prepend(el("div", "ac-mark", "◆ the ask you opened"));
  }
  // not colour alone: the band of asks opened in the last 24 h (console-model.js filterAsks) says so in words
  if (row.fresh) card.insertBefore(el("div", "ac-new", "New · asked in the last 24 hours"), card.children[1]);
  if (row.kept) card.insertBefore(el("div", "ac-kept", "shown because you opened it: the search or filter would hide it"), card.children[1]);
  const q = card.querySelector(".ac-q");
  if (!S.askOpen[rec.id]) q.classList.add("clamp");
  const more = el("button", "abtn", S.askOpen[rec.id] ? "collapse" : "full text");
  more.type = "button";
  more.dataset.fkey = "more:" + rec.id;
  more.onclick = () => {
    S.askOpen[rec.id] = !S.askOpen[rec.id];
    q.classList.toggle("clamp", !S.askOpen[rec.id]);
    more.textContent = S.askOpen[rec.id] ? "collapse" : "full text";
  };
  card.appendChild(el("div", "acts", more));
  if (row.cls !== "closed" && S.reqs) {
    fillAskMedia(card.querySelector(".ac-media"), (S.reqs.requests || []).find((x) => x && x.id === rec.id) || null);
  }
  return wrap;
}

// A dialog on a pane, or an open ask whose id the index does not hold: the plain row, text only.
function plainAskRow(it) {
  const row = el("div", "ask" + (it.hot ? " hot" : ""));
  const txt = el("div", "txt clamp", it.session ? el("span", "who", it.session) : null, it.session ? " " : null, it.text);
  row.appendChild(txt);
  const acts = el("div", "acts");
  if (it.hot) {
    const b = el("button", "abtn prime", "look at it");
    b.type = "button";
    b.onclick = () => jump(it.session);
    acts.appendChild(b);
  }
  acts.appendChild(moreBtn(txt));
  acts.appendChild(el("span", "age", (it.id ? `ask:${it.id} · ` : "") + (it.acked ? "seen · " : "") + it.when));
  row.appendChild(acts);
  return row;
}

function renderAsks(force) {
  const model = window.ConsoleModel;
  const liveAgents = S.agents.filter((a) => a.session !== CONDUCTOR);
  const asks = S.asks;
  const openList = (asks && asks.available !== false && asks.asks) || [];
  const dialogs = liveAgents.filter((x) => x.pane === "dialog");
  S.waiting = dialogs.length + openList.length;
  // The top-bar chip, in every mode: the open asks, or why there is no number.
  $("asks-chip-n").textContent = !asks ? "…" : asks.available === false ? "unavailable" : `${openList.length} open`;
  $("asks-count").textContent = asks ? (asks.available === false ? "unreadable" : `${openList.length} open`) : "…";
  $("sec-asks").querySelector(".dot").classList.toggle("off", !S.waiting);
  $("sec-asks").querySelector(".eyebrow").classList.toggle("amber", !!S.waiting);
  syncFindControls();
  const n = S.waiting + ((S.board && S.board.board) || []).filter((r) => r.kind === "decision" && r.choice == null).length;
  $("tab-board-n").textContent = n ? ` · ${n}` : "";
  renderOutOfWork(liveAgents);

  // REBUILT ONLY WHEN WHAT IT SHOWS CHANGED (this runs on every 3 s refresh): a focused card, an expanded question or
  // the scroll position is not pulled out from under the operator. The minute is in it, so the ages move.
  const sig = [S.askIdx ? S.askIdx.key : "-", asks ? asks.available : "-", openList.map((a) => a.id + ":" + a.state + ":" + (a.snoozed_until || 0)).join(","),
    dialogs.map((a) => a.session + ":" + (a.why || "")).join("|"), JSON.stringify(S.find), currentSession(),
    S.reqs ? (S.reqs.generated || "") : S.reqsErr, S.findNote,
    Math.floor(Date.now() / 60000)].join("\u0001");
  if (!force && sig === S.asksSig) return;
  S.asksSig = sig;

  const f = S.find, nowS = Date.now() / 1000;
  const isDefault = !f.q && !f.session && f.f.length === 2 && f.f.includes("open") && f.f.includes("snoozed");
  const q = f.q.trim().toLowerCase();
  const textHit = (...xs) => !q || q.split(/\s+/).every((t) => xs.join("\n").toLowerCase().includes(t));
  const wantOpen = !f.f.length || f.f.includes("open");
  const host = el("div", "");
  const items = [];
  // A dialog is not an ask, but it is waiting on you: it leads while the filter is looking at open things.
  if (wantOpen) {
    for (const a of dialogs) {
      const text = (a.why || "a dialog is on screen").trim();
      if ((!f.session || f.session === a.session) && textHit(a.session, text)) {
        items.push(plainAskRow({ hot: true, session: a.session, text, when: age(a.activity), id: "" }));
      }
    }
  }
  let found = { rows: [], hidden: 0 };
  if (model && S.askIdx) {
    const options = model.optionsById(S.reqs);
    found = model.filterAsks(S.askIdx, f, { now: nowS, dayStart: model.dayStart(Date.now()), options, keep: f.ask });
    for (const row of found.rows) items.push(inboxCard(row));
  }
  // An open ask the index could not take (no ConsoleModel, or an id not of the ask shape) is still listed, plainly.
  if (wantOpen) {
    for (const k of openList) {
      if (S.askIdx && S.askIdx.byId[k.id]) continue;
      if ((f.session && f.session !== k.project) || !textHit(k.id, k.project, k.text)) continue;
      items.push(plainAskRow({ hot: false, session: k.project || "", text: k.text || "", id: k.id,
                               when: age(k.opened), acked: k.state === "ask-acked" }));
    }
  }

  const note = $("asks-note");
  const shown = found.rows.length;
  // how many the filter hides, said only when the operator narrowed it (by default every closed ask is "hidden")
  note.textContent = S.findNote || (!isDefault && found.hidden ? `showing ${shown} ask${shown === 1 ? "" : "s"}; ${found.hidden} more `
    + "hidden by the search or the chips" : "") || (S.reqsErr ? `option text not searchable: /api/requests ${S.reqsErr}` : "");

  if (asks && asks.available === false) {
    // AN UNREADABLE STORE IS NOT AN EMPTY ONE — say which.
    host.className = "empty";
    host.replaceChildren(el("b", "", "Could not read the ask inbox."), el("br", ""), asks.error || "");
  } else if (!items.length) {
    host.className = "empty";
    if (!asks) host.replaceChildren(el("b", "", "reading the inbox…"));
    else if (isDefault) {
      host.replaceChildren(el("b", "", "Nothing is waiting on you."), el("br", ""),
        "No open ask in stem-ask, and no session is showing a dialog.");
    } else {
      const reset = el("button", "abtn", "show every open ask");
      reset.type = "button";
      reset.onclick = () => setFind({ q: "", session: "", f: ["open", "snoozed"] });
      host.replaceChildren(el("b", "", "No ask matches this search and these chips."), el("br", ""), reset);
    }
  } else {
    host.className = "rows";
    host.replaceChildren(...items);
  }
  // keep the operator's place: the focused control by its key, and the scroll
  const box = $("asks"), sec = $("sec-asks");
  const act = document.activeElement;
  const fk = act && box.contains(act) ? act.dataset.fkey : null;
  const top = sec.scrollTop;
  box.replaceChildren(host);
  sec.scrollTop = top;
  if (fk) {
    const back = [...box.querySelectorAll("[data-fkey]")].find((x) => x.dataset.fkey === fk);
    if (back) back.focus({ preventScroll: true });
  }
}

// ---- the board: decisions they can settle with a click, and pins -------------
//
// A DECISION IS THE ONE WRITE ON THIS PANEL. The Conductor put a question on
// the board with enumerated answers; clicking one records the ruling on the
// board log and wakes the Conductor with one bus line — exactly what clicking
// it in stem-board-tui does. It types into no pane and approves nothing.

async function answerDecision(rec, i, btns) {
  btns.forEach((b) => { b.disabled = true; });
  try {
    await api("/api/board/answer", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: rec.id, choice: i }) });
    rec.choice = i;
    renderBoard();
    loadSlow();
  } catch (e) {
    btns.forEach((b) => { b.disabled = false; });
    note("not recorded: " + e.message);
  }
}

function renderBoard() {
  const bd = S.board;
  const host = document.createElement("div");
  const recs = (bd && bd.board) || [];
  $("board-count").textContent = bd ? (bd.available === false ? "unreadable" : String(recs.length)) : "…";
  if (bd && bd.available === false) {
    host.className = "empty";
    host.replaceChildren(el("b", "", "Could not read the board."), el("br", ""), bd.error || "");
  } else if (!recs.length) {
    host.className = "empty";
    host.replaceChildren(el("b", "", bd ? "The board is clear." : "reading the board…"));
  } else {
    host.className = "rows";
    for (const r of recs) {
      const pin = document.createElement("div");
      pin.className = "pin is-" + (r.kind || "alert") + (r.priority > 0 ? " pri" : "") + (r.stale ? " stale" : "");
      const mark = r.priority > 1 ? "!! " : r.priority > 0 ? "! " : "";
      const txt = clampEl("txt", el("span", "kind", mark + (r.kind || "")), " " + (r.text || ""));
      pin.appendChild(txt);
      const acts = document.createElement("div");
      acts.className = "acts";
      if (r.kind === "decision") {
        const opts = document.createElement("div");
        opts.className = "opts";
        const btns = [];
        (r.options || []).forEach((label, i) => {
          const b = document.createElement("button");
          b.className = "abtn" + (r.choice === i ? " chosen" : "");
          b.textContent = label;
          b.disabled = r.choice != null;
          b.onclick = () => answerDecision(r, i, btns);
          btns.push(b);
          opts.appendChild(b);
        });
        pin.appendChild(opts);
      }
      acts.appendChild(moreBtn(txt));
      const when = document.createElement("span");
      when.className = "age";
      // An alert or todo is somebody's job: its owner, and "stale" in words (not colour) once past its age.
      const own = r.owner ? (r.stale ? `stale · owner ${r.owner} · ` : `owner ${r.owner} · `) : "";
      when.textContent = `pin:${r.id} · ` + own + (r.choice != null ? "answered · " : "") + age(r.pinned);
      acts.appendChild(when);
      pin.appendChild(acts);
      host.appendChild(pin);
    }
  }
  $("board").replaceChildren(host);
}

// A SUGGESTION, AND SAID TO BE ONE — from plan files, not from the inbox.
function renderOutOfWork(liveAgents) {
  const idle = liveAgents.filter((a) => {
    const p = S.plans[a.session];
    return a.pane === "prompt-idle" && p && !p.on_deck.length;
  });
  $("idle-count").textContent = idle.length ? String(idle.length) : "";
  const host = document.createElement("div");
  if (!idle.length) {
    host.className = "empty";
    host.replaceChildren(el("b", "", "Every idle session has work on deck."));
  } else {
    host.className = "rows";
    for (const a of idle) {
      const row = document.createElement("div");
      row.className = "ask";
      row.appendChild(el("div", "txt", el("span", "who", a.session), " finished and has nothing in on_deck"));
      const acts = document.createElement("div");
      acts.className = "acts";
      const b = document.createElement("button");
      b.className = "abtn";
      b.textContent = "open it";
      b.onclick = () => jump(a.session);
      acts.appendChild(b);
      const when = document.createElement("span");
      when.className = "age";
      when.textContent = age(a.activity);
      acts.appendChild(when);
      row.appendChild(acts);
      host.appendChild(row);
    }
  }
  $("idle").replaceChildren(host);
}

// ---- the queue: on_deck, across every project ------------------------------

// ---- the Cloud block: the foot of the sidebar (the Runners block) ----------------
// The rules (a null cost is a dash, never $0.00; the name is the host label, the i- id is secondary;
// the countdown; the bar; who can be stopped) live in console-model.js's cloudView, which node tests. This only
// draws it, and ONLY with textContent / style.width: nothing from the file is ever parsed as HTML.
function cEl(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
// THE ONE CLOUD WRITE. A stop is a REQUEST: POST /api/cloud/stop writes one file the operator's own reaper acts
// on, and stemd calls no cloud API. It is sent only from the confirm button's click handler, only for a box the
// page is showing, and only after the operator has typed "stop <name>" (the cost so far is shown beside it).
async function requestStop(id, typed) {
  S.stopMsg = "";
  try {
    await api("/api/cloud/stop", { method: "POST", headers: { "Content-Type": "application/json" },
                                   body: JSON.stringify({ id, confirm: typed }) });
    S.stopSent[id] = true; S.stopOpen = ""; S.stopTyped = "";
  } catch (e) { S.stopMsg = e.message || "the request failed"; S.stopTyped = typed; }
  await loadCloud();
  renderCloud(true);          // a refusal must show even though the dialog is open (the repaint guard)
}
function stopDialog(b) {
  const d = cEl("div", "cstop");
  d.setAttribute("role", "group");
  d.setAttribute("aria-label", "stop " + b.name);
  d.append(cEl("div", "cq", "Ask the reaper to stop " + b.name + " (" + b.id + ")? It has cost " + b.cost + " so far."));
  const inp = cEl("input", "cin");
  inp.type = "text"; inp.autocomplete = "off"; inp.spellcheck = false;
  inp.setAttribute("aria-label", "type " + b.phrase + " to confirm");
  inp.placeholder = b.phrase;
  inp.value = S.stopTyped || "";          // what was typed survives a refused attempt
  const go = cEl("button", "cgo", "Request stop");
  go.type = "button"; go.disabled = !ConsoleModel.stopMatches(inp.value, b);
  inp.addEventListener("input", () => { go.disabled = !ConsoleModel.stopMatches(inp.value, b); });
  go.addEventListener("click", () => { if (ConsoleModel.stopMatches(inp.value, b)) { go.disabled = true; requestStop(b.id, inp.value); } });
  const no = cEl("button", "cno", "Cancel");
  no.type = "button";
  no.addEventListener("click", () => { S.stopOpen = ""; S.stopMsg = ""; S.stopTyped = ""; renderCloud(true); });
  const row = cEl("div", "crow");
  row.append(go, no);
  d.append(cEl("div", "cq dim", "Type " + b.phrase + " to confirm."), inp, row);
  if (S.stopMsg) d.append(cEl("div", "cerr", S.stopMsg));
  return d;
}
function renderCloud(force) {
  // While a stop is being confirmed, nothing repaints: it would take the focus and the typed text away.
  if (!force && S.stopOpen && $("cloud").querySelector(".cstop")) return;
  const v = ConsoleModel.cloudView(S.cloud, Date.now(), S.cloudErr && !S.cloud ? S.cloudErr : "");
  const upd = $("cloud-updated");
  upd.textContent = v.updated || "";
  upd.className = "sub cloud-upd" + (v.stale ? " stale" : "");
  $("cloud-count").textContent = v.boxes.length ? String(v.boxes.length) : "";
  const host = cEl("div");
  if (v.kind === "unavailable") {
    host.className = "empty";
    host.textContent = v.text;
  } else {
    if (v.bar.show) {
      const bar = cEl("div", "cbar" + (v.bar.over ? " over" : ""));
      bar.setAttribute("role", "img");
      bar.setAttribute("aria-label", v.bar.text);
      const sp = cEl("span", "spent"), cm = cEl("span", "committed");
      sp.style.width = v.bar.spentPct + "%";
      cm.style.width = v.bar.committedPct + "%";
      bar.append(sp, cm);
      host.append(bar);
    }
    host.append(cEl("div", "cnums", v.bar.text));
    if (v.error) host.append(cEl("div", "cerr", v.error));
    if (v.kind === "empty") {
      host.append(cEl("div", "empty", v.emptyText));
    } else {
      const rows = cEl("div", "rows");
      for (const b of v.boxes) {
        const row = cEl("div", "cbox");
        const top = cEl("div", "ctop");
        top.append(cEl("span", "cname", b.name), cEl("span", "cttl" + (b.ttlLow ? " low" : ""), b.ttl));
        const sub = cEl("div", "cmeta");
        sub.append(cEl("span", "cid", b.id), cEl("span", "", "type " + b.type), cEl("span", "", "lane " + b.lane),
                   cEl("span", "", "up " + b.uptime), cEl("span", "ccost", b.cost + " so far"));
        row.append(top, sub);
        if (b.stopNote || S.stopSent[b.id]) {
          row.append(cEl("div", "cstopnote", b.stopNote || "stop: requested"));
        } else if (b.canStop) {
          const btn = cEl("button", "cstopbtn", "stop");
          btn.type = "button";
          btn.setAttribute("aria-label", "stop " + b.name);
          btn.addEventListener("click", () => { S.stopOpen = b.id; S.stopMsg = ""; S.stopTyped = ""; renderCloud(true); });
          row.append(btn);
        }
        if (S.stopOpen === b.id && b.canStop) row.append(stopDialog(b));
        rows.append(row);
      }
      host.append(rows);
    }
  }
  $("cloud").replaceChildren(host);
  const sec = $("sec-cloud");              // the section's height cap is lifted while a stop is confirmed, so the buttons are not clipped
  if (sec) sec.classList.toggle("confirming", !!S.stopOpen);
  const inp = $("cloud").querySelector(".cin");
  if (inp) inp.focus();
}
async function loadCloud() {
  try { S.cloud = await api("/api/cloud"); S.cloudErr = ""; }
  catch (e) { S.cloudErr = e.message || "request failed"; }
  renderCloud();
}

function renderQueue() {
  const cards = [];
  for (const a of S.agents) {
    const p = S.plans[a.session];
    if (!p || !p.on_deck.length) continue;
    p.on_deck.forEach((item, i) => cards.push({ session: a.session, text: item, head: i === 0,
                                                autonomy: p.session_autonomy }));
  }
  // Head-of-queue items first: those are the ones that go next when a turn ends.
  cards.sort((x, y) => (y.head - x.head) || x.session.localeCompare(y.session));

  $("queue-count").textContent = cards.length ? String(cards.length) : "";
  $("sec-queue").querySelector(".sub").textContent =
    cards.length ? "on_deck · per project" : "on_deck";

  const host = document.createElement("div");
  if (!cards.length) {
    host.className = "empty";
    host.replaceChildren(el("b", "", "Nothing on deck."), el("br", ""),
                         "on_deck is empty in every plans/<session>.yml, so no session has a next task waiting.");
  } else {
    host.className = "rows";
    cards.forEach((c, i) => {
      const row = document.createElement("div");
      row.className = "qcard" + (c.head ? " next" : "");
      const disp = c.autonomy === "dispatch" ? el("span", "disp", "dispatch — goes on its own")
        : c.autonomy === "confirm" ? el("span", "conf", "confirm — it is yours to send")
          : el("span", "watch", "watch — nothing is sent");
      row.append(el("span", "n", String(i + 1)), el("div", "body", el("div", "t", String(c.text)),
        el("div", "meta", el("span", "sess", c.session), disp, c.head ? el("span", "", "next") : null)));
      host.appendChild(row);
    });
  }
  $("queue").replaceChildren(host);
}
// ---- one session -----------------------------------------------------------
//
// A LAYOUT CHANGE, NOT A NAVIGATION. On a wide screen the chat column stays
// live beside it; on a narrow one the session takes the screen and `back`
// returns. Nothing closes, so there is nothing to come back from.

function setTab(tab) {
  $("stage").dataset.tab = tab;
  for (const b of document.querySelectorAll("#tabs button")) {
    b.setAttribute("aria-current", String(b.dataset.tab === tab));
  }
}

function jump(key) {
  if (!key) return;
  if (S.drawer) closeDrawer();
  const first = S.mode !== "session";
  S.open = key;
  S.mode = "session";
  S.sessTab = "transcript";
  S.sessSig = "";
  delete S.screens[key];
  $("stage").dataset.mode = "session";
  $("session").hidden = false;
  $("jumped").hidden = false;
  $("hint-esc").hidden = false;
  setTab("session");
  renderSession();
  renderRail();
  if (first) paintLoop(); else paintSession();
  layout();
}

function back() {
  S.mode = "chat";
  S.open = null;
  $("stage").dataset.mode = "chat";
  $("session").hidden = true;
  $("jumped").hidden = true;
  $("hint-esc").hidden = true;
  setTab(S.lastTab || "chat");
  renderRail();
  layout();
}

function renderSession() {
  const key = S.open;
  if (!key) return;
  renderSessAsks(key);
  if (isRemote(key)) return renderRemote(key);
  applySessTab();
  $("sess-remote").hidden = true;
  $("sess-foot").hidden = false;
  const a = S.agents.find((x) => x.session === key) || {};
  $("sess-name").textContent = key;
  $("sess-crumb").textContent = (S.fed && S.fed.self) || "here";
  $("sess-sub").textContent = `${(S.fed && S.fed.self) || "here"} · tmux ${key} · ${a.pane || "…"}`;
  $("jumped").textContent = `in ${key}${a.pane === "dialog" ? " · dialog on screen" : ""}`;

  // THE GATE, SAID WHERE IT APPLIES. The composer is always usable, because
  // queueing is always safe; what the queue will DO with it depends on the
  // pane, and that is shown rather than discovered.
  // v2 (pass 2, gap 14): the gate is one short line, `gate: verb · reason`; the sentence behind it is its title.
  const [why, long] = {
    dialog: ["gate: refuse · dialog on screen", "a dialog is on screen: the queue REFUSES text into it. Answer it at a terminal."],
    working: ["gate: hold · turn running", "a turn is running: this waits in the queue until it ends."],
    "never-started": ["gate: refuse · no agent in this pane", "no agent in this pane: the queue refuses, because a shell would run it."],
  }[a.pane] || ["gate: send · composer free", "queued, then typed when its composer is free. Never over a dialog, never mid-turn."];
  const rule = $("sess-rule");
  const refused = S.refused.filter((r) => r.session === key && r.age < 900).slice(-2)
    .map((r) => `refused: ${r.why || r.reason || ""}`).join(" · ");
  rule.textContent = why + (refused ? "  —  " + refused : "");
  rule.title = long;
  rule.classList.toggle("hot", a.pane === "dialog" || !!refused);
  const gate = $("sess-gate");
  gate.className = "gate " + (a.pane === "dialog" || a.pane === "never-started" || refused ? "is-refuse"
    : a.pane === "working" ? "is-hold" : "is-ok");
  $("sess-text").placeholder = `Message ${key} — queues, never typed over you`;
  $("sess-text").title = "drop or paste a file to attach its path";
  $("sess-form").classList.toggle("refused", a.pane === "dialog" || a.pane === "never-started");

  $("sess-acts").replaceChildren();
  // session_autonomy: the plan file's grant to the CONDUCTOR. Widening it
  // authorises sends the operator will not watch happen.
  const plan = S.plans[key];
  const wrap = document.createElement("label");
  wrap.className = "autonomy";
  wrap.appendChild(el("span", "", "autonomy"));
  const sel = document.createElement("select");
  for (const v of ["watch", "confirm", "dispatch"]) {
    const o = document.createElement("option");
    o.value = o.textContent = v;
    if (plan && plan.session_autonomy === v) o.selected = true;
    sel.appendChild(o);
  }
  sel.onchange = async (ev) => {
    try {
      await api("/api/plan/" + encodeURIComponent(key), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_autonomy: ev.target.value }) });
      note(`${key}: session_autonomy = ${ev.target.value}`);
      setTimeout(() => note(""), 3000);
      refresh();
    } catch (e) { note("could not set session_autonomy: " + e.message); }
  };
  wrap.appendChild(sel);
  $("sess-acts").appendChild(wrap);
  // STOP TURN (pass 2, gap 9) is a write this page does not make: the CLI command, to copy into a terminal.
  const stop = el("span", "stopcmd", "stop: ", el("code", "", `stem-stop ${key}`));
  stop.title = "Stopping a turn is a write this page does not make; run this in a terminal on this machine.";
  $("sess-acts").appendChild(stop);
  renderWork(key);
}

// A REMOTE SESSION'S SCREEN (H2). Its runner's gbd renders the VISIBLE pane
// (never scrollback) and filters it to SGR colour; stemd proxies it read-only.
// The SGR becomes spans BUILT AS DOM NODES and the text is only ever
// textContent, never innerHTML: a pane can print HTML, and this is where it
// would land. Colours come from this table or from integers clamped to 0-255,
// never from a string the pane chose. Fetched at most every RSCREEN_EVERY ms,
// because gbd answers one read per caller per session per second; a 429, a
// refusal or a network error keeps the last picture and says why under it.
const RSCREEN_EVERY = 2000;
const ANSI16 = ["#414868", "#f7768e", "#9ece6a", "#e0af68", "#7aa2f7", "#bb9af7",
  "#7dcfff", "#a9b1d6", "#565f89", "#ff899d", "#b9f27c", "#ffc777",
  "#8db0ff", "#caa9fa", "#b4f9f8", "#c0caf5"];
function xterm256(n) {
  if (n < 16) return ANSI16[n];
  if (n < 232) {
    const lv = [0, 95, 135, 175, 215, 255];
    n -= 16;
    return `rgb(${lv[Math.floor(n / 36)]},${lv[Math.floor((n % 36) / 6)]},${lv[n % 6]})`;
  }
  const v = 8 + (n - 232) * 10;
  return `rgb(${v},${v},${v})`;
}
function sgrNodes(text) {
  const frag = document.createDocumentFragment();
  const st = {};
  const byte = (x) => Math.max(0, Math.min(255, parseInt(x, 10) || 0));
  const parts = String(text || "").split(/(\x1b\[[0-9;:]*m)/);
  for (const part of parts) {
    if (!part) continue;
    if (part.charCodeAt(0) === 27) {
      const c = part.slice(2, -1).split(/[;:]/);
      for (let i = 0; i < c.length; i++) {
        const n = parseInt(c[i] || "0", 10);
        if (n === 0) { for (const k of Object.keys(st)) delete st[k]; }
        else if (n === 1) st.bold = true;
        else if (n === 2) st.dim = true;
        else if (n === 3) st.ital = true;
        else if (n === 4) st.under = true;
        else if (n === 7) st.rev = true;
        else if (n === 22) { st.bold = false; st.dim = false; }
        else if (n === 23) st.ital = false;
        else if (n === 24) st.under = false;
        else if (n === 27) st.rev = false;
        else if (n >= 30 && n <= 37) st.fg = ANSI16[n - 30];
        else if (n === 39) delete st.fg;
        else if (n >= 40 && n <= 47) st.bg = ANSI16[n - 40];
        else if (n === 49) delete st.bg;
        else if (n >= 90 && n <= 97) st.fg = ANSI16[n - 82];
        else if (n >= 100 && n <= 107) st.bg = ANSI16[n - 92];
        else if ((n === 38 || n === 48) && c[i + 1] === "5" && i + 2 < c.length) {
          st[n === 38 ? "fg" : "bg"] = xterm256(byte(c[i + 2])); i += 2;
        } else if ((n === 38 || n === 48) && c[i + 1] === "2" && i + 4 < c.length) {
          // 38;2;R;G;B, or the colon form 38:2::R:G:B (an empty colour-space id)
          const off = c.length - i >= 6 && c[i + 2] === "" ? 3 : 2;
          st[n === 38 ? "fg" : "bg"] = `rgb(${byte(c[i + off])},${byte(c[i + off + 1])},${byte(c[i + off + 2])})`;
          i += off + 2;
        }
      }
      continue;
    }
    const span = document.createElement("span");
    span.textContent = part;
    const fg = st.rev ? st.bg : st.fg, bg = st.rev ? st.fg : st.bg;
    if (fg) span.style.color = fg;
    if (bg) span.style.background = bg;
    if (st.bold) span.style.fontWeight = "600";
    if (st.dim) span.style.opacity = ".55";
    if (st.ital) span.style.fontStyle = "italic";
    if (st.under) span.style.textDecoration = "underline";
    frag.appendChild(span);
  }
  return frag;
}

function drawRemoteScreen(key) {
  const pre = $("rscreen"), meta = $("rscreen-meta");
  if (!pre || pre.dataset.key !== key) return;
  const got = S.rscreen[key];
  if (!got) { meta.textContent = "reading the screen…"; return; }
  if (got.text != null && pre.dataset.shown !== String(got.at) + "|" + got.text.length) {
    pre.replaceChildren(sgrNodes(got.text));
    pre.dataset.shown = String(got.at) + "|" + got.text.length;
  }
  meta.textContent = (got.text != null
    ? `${got.cols || "?"}×${got.rows || "?"} · read ${got.at ? age(got.at) + " ago" : "just now"}`
      + (got.truncated ? " · cut at 256 KiB" : "")
    : "no screen yet") + (got.note ? ` · ${got.note}` : "");
}

async function paintRemoteScreen(key) {
  const now = Date.now();
  if (now - (S.rscreenAt[key] || 0) < RSCREEN_EVERY) return drawRemoteScreen(key);
  S.rscreenAt[key] = now;
  try {
    const r = await api(`/api/screen/${encodeURIComponent(key)}`);
    S.rscreen[key] = { text: typeof r.text === "string" ? r.text : "", at: r.captured_at,
                       cols: r.cols, rows: r.rows, truncated: !!r.truncated, note: "" };
  } catch (e) {
    S.rscreen[key] = Object.assign({ text: null }, S.rscreen[key] || {}, { note: e.message });
  }
  drawRemoteScreen(key);
}

// A REMOTE SESSION: what its runner and its bus say, and nothing invented.
// Its screen is its runner's rendering (paintRemoteScreen above); there is no
// composer, because gbd accepts no input.
function renderRemote(key) {
  const [name, runner] = splitKey(key);
  const s = remoteOf(key);
  $("sess-screen").hidden = true;
  $("sess-conv").hidden = true;
  // LAP 4: a remote session has two tabs, its screen ("pane") and its context; no transcript is read for it.
  const ctx = S.sessTab === "context" && !!s;
  $("sess-tabs").hidden = false;
  $("sess-tab-transcript").hidden = true;
  $("sess-tab-pane").setAttribute("aria-selected", String(!ctx));
  $("sess-tab-context").setAttribute("aria-selected", String(ctx));
  rovingTabs();
  $("sess-ctx").hidden = !ctx;
  $("sess-remote").hidden = ctx;
  placeCtxTail(ctx);
  $("sess-foot").hidden = true;
  $("sess-acts").replaceChildren();
  $("sess-work").replaceChildren();
  $("sess-name").textContent = name;
  $("sess-crumb").textContent = runner;
  $("jumped").textContent = `in ${name} on ${runner}`;
  if (!s) {
    $("sess-sub").textContent = `${runner} · not in the last federation read`;
    $("sess-remote").replaceChildren(el("div", "empty",
      `${runner} did not list this session in its last answer, and the bus has nothing recent for it.`));
    return;
  }
  $("sess-sub").textContent = `${runner} · ${s.live === true ? "live" : s.live === false ? "ended" : "not a gb session"}`
    + ` · ${s.state || "no state"}${s.by ? " (" + s.by + ")" : ""}${s.ts ? " · " + age(s.ts) + " ago" : ""}`;
  if (ctx) return renderRemoteCtx(key, s, runner);
  const sig = JSON.stringify([s.ts, s.state, s.last_msg, s.live]);
  if (S.screens[key] === sig) return;
  S.screens[key] = sig;
  const box = document.createElement("div");
  const scr = document.createElement("div");
  scr.className = "said";
  const scrHead = document.createElement("div");
  scrHead.className = "eyebrow";
  scrHead.textContent = "screen (read-only, visible pane)";
  const pre = document.createElement("pre");
  pre.id = "rscreen";
  pre.dataset.key = key;
  const scrMeta = document.createElement("div");
  scrMeta.id = "rscreen-meta";
  scrMeta.className = "ev";
  scr.append(scrHead, pre, scrMeta);
  box.appendChild(scr);
  const said = document.createElement("div");
  said.className = "said";
  said.appendChild(el("div", "eyebrow", "last said"));
  const p = document.createElement("div");
  p.className = "prose";
  p.textContent = s.last_msg || "(no prose on the bus for this session yet)";
  said.appendChild(p);
  box.appendChild(said);
  if ((s.recent || []).length) {
    const ev = document.createElement("div");
    ev.className = "said";
    ev.appendChild(el("div", "eyebrow", "recent events"));
    for (const e of s.recent.slice().reverse()) {
      ev.appendChild(el("div", "ev",
        el("span", "t", new Date(e.ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })),
        " ", el("span", "s", `${e.state || ""}${e.by ? " · " + e.by : ""}`), " " + (e.msg || "")));
    }
    box.appendChild(ev);
  }
  const meta = document.createElement("div");
  meta.className = "said";
  meta.append(el("div", "eyebrow", "where"), el("div", "ev", (s.cwd || "cwd unknown") + (s.harness ? " · " + s.harness : "")),
    s.brief ? el("details", "brief", el("summary", "", "launch command"), el("div", "prose", s.brief)) : "");
  box.appendChild(meta);
  const rule = document.createElement("div");
  rule.className = "rule";
  rule.textContent = "read-only: this session runs on " + runner + ". Its runner takes no input over "
    + "the network, so nothing typed here could reach it — use the conductor, or a terminal on "
    + runner + ". The screen is its runner's rendering of the visible pane, re-read every "
    + (RSCREEN_EVERY / 1000) + " s.";
  box.appendChild(rule);
  $("sess-remote").replaceChildren(box);
  drawRemoteScreen(key);
}

// ---- the work axis ---------------------------------------------------------
//
// BESIDE the process axis, never instead of it. The header and the pane say
// what the PROCESS is doing — working, idle, wedged, asking. This says what the
// WORK is: open tasks, unstamped drafts, the session's own last reconcile
// claim, and whether katra's commit gate would refuse. Read-only; nothing here
// writes a katra, and the cockpit must never become its author.
//
// ABSENT RENDERS AS ABSENT. A session with no katra says so, with the reason.
// Showing it as "0 tasks, 0 drafts" would put a confident zero where there is
// no instrument — which is the same lie as a fabricated fleet reading, and this
// project has paid for that one twice. Six of nine sessions have no katra.

function renderWork(session) {
  const host = $("sess-work");
  if (!host) return;
  const w = S.work[session];
  if (!w) { host.replaceChildren(); return; }
  const row = document.createElement("div");
  row.className = "work";
  if (!w.present) {
    row.classList.add("absent");
    row.append(el("span", "wk", "work"), el("span", "wv", `no katra — ${w.why || "not a katra project"}`));
    host.replaceChildren(row);
    return;
  }
  const t = w.tasks || {};
  const doing = (t.doing || []).map((d) => d.title).join(", ");
  const bits = [];
  // A KATRA WITH NO TASKS IS NOT A KATRA WITH NOTHING TO DO. getvect and
  // job-search both keep a dev log and no task ledger at all, so "0 todo" would
  // read as an empty queue rather than as a store nobody populated.
  if (!t.total) bits.push(el("span", "wv dim", "no task ledger in this katra"));
  else bits.push(el("span", "wv", `${t.doing.length} doing · ${t.todo} todo · ${t.done} done`));
  if (doing) bits.push(el("span", "wv doing", doing));
  if (w.drafts_n) bits.push(el("span", "wv", `${w.drafts_n} unstamped draft${w.drafts_n > 1 ? "s" : ""}`));
  if (w.gate === "would-fail") {
    bits.push(el("span", "wv bad", `katra check would REFUSE a commit — ${w.gate_why || ""}`));
  }
  const r = w.reconcile;
  if (r) {
    // A CLAIM, NOT A MEASUREMENT. The session declares how its work related to
    // a task; whether that is true is the Conductor's job to verify. Labelled
    // as declared so it is never read as a verdict.
    const what = r.kind === "none"
      ? `declared no task covers it — ${(r.reason || "").slice(0, 90)}`
      : `${r.kind} ${r.slug || ""}`;
    bits.push(el("span", "wv claim", `last reconcile (session's claim): ${what}`));
  }
  row.append(el("span", "wk", `work · ${w.name || "katra"}`), ...bits);
  host.replaceChildren(row);
}
// ---- files: drop or paste, then the PATH goes in the message ---------------
//
// Claude Code takes a file by path. A dropped file is written to the daemon's
// uploads directory (never into a repo), and its path is put into the composer
// — not typed into the pane. It reaches the session the same way as every
// other word here: through the queue, past the gate.

async function attach(files, textarea) {
  const list = [...files].filter(Boolean);
  const target = textarea === $("chat-text") ? CONDUCTOR : S.open;
  if (!list.length || !target || isRemote(target)) return;
  for (const f of list) {
    if (f.size > 25 * 1024 * 1024) { note(`${f.name || "that file"} is over the 25MB cap`); continue; }
    note(`uploading ${f.name || "pasted file"}…`);
    try {
      const buf = await f.arrayBuffer();
      let bin = "";
      const bytes = new Uint8Array(buf);
      for (let i = 0; i < bytes.length; i += 0x8000)
        bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
      const r = await api("/api/upload", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session: target, name: f.name || "", mime: f.type || "",
                               data: btoa(bin) }) });
      textarea.value = (textarea.value ? textarea.value.replace(/\s*$/, " ") : "") + r.path + " ";
      grow(textarea);
      textarea.focus();
      note(`${r.path} — in the message; send it to deliver`);
      setTimeout(() => note(""), 5000);
    } catch (e) { note("could not upload it: " + e.message); }
  }
}

function wireDrop(el, textarea) {
  for (const t of ["dragenter", "dragover"]) {
    el.addEventListener(t, (ev) => { ev.preventDefault(); el.classList.add("drop"); });
  }
  for (const t of ["dragleave", "drop"]) {
    el.addEventListener(t, (ev) => { ev.preventDefault(); el.classList.remove("drop"); });
  }
  el.addEventListener("drop", (ev) => attach(ev.dataTransfer?.files || [], textarea));
  textarea.addEventListener("paste", (ev) => {
    const files = [...(ev.clipboardData?.files || [])];
    if (files.length) { ev.preventDefault(); attach(files, textarea); }
  });
}

// The rendered pane: tmux's own layout, as text. Selectable and copyable, and
// re-painted only when it changed — and never while a selection is held in it,
// because a repaint would throw away exactly what they are trying to copy.
const SCROLLBACK = 2000;

let painting = false;
// THE TYPED SESSION VIEW (LAP 2). Which tab shows, said in one place: the transcript (default) or the raw pane.
function applySessTab() {
  const t = S.sessTab;
  $("sess-tabs").hidden = false;
  $("sess-tab-transcript").hidden = false;
  $("sess-conv").hidden = t !== "transcript";
  $("sess-screen").hidden = t !== "pane";
  $("sess-ctx").hidden = t !== "context";
  placeCtxTail(t === "context");
  for (const k of ["transcript", "pane", "context"]) $("sess-tab-" + k).setAttribute("aria-selected", String(t === k));
  rovingTabs();
}

// THE SESSION TABS TAKE THE KEYBOARD (LAP 5b): a roving tabindex (only the selected tab is in the Tab order) and the
// WAI-ARIA tabs keys: Left/Right move to the previous/next visible tab and select it, Home/End the first/last.
function rovingTabs() {
  for (const b of $("sess-tabs").querySelectorAll('[role="tab"]')) b.tabIndex = b.getAttribute("aria-selected") === "true" ? 0 : -1;
}
$("sess-tabs").addEventListener("keydown", (ev) => {
  const tabs = [...$("sess-tabs").querySelectorAll('[role="tab"]')].filter((b) => !b.hidden);
  const at = tabs.indexOf(document.activeElement);
  if (at < 0) return;
  const to = { ArrowRight: (at + 1) % tabs.length, ArrowLeft: (at - 1 + tabs.length) % tabs.length, Home: 0, End: tabs.length - 1 }[ev.key];
  if (to == null) return;
  ev.preventDefault();
  setSessTab(tabs[to].id.replace("sess-tab-", ""));
  tabs[to].focus();
});


// CONTEXT (v2): what this page already holds about a local session, nothing fetched for it: its plan
// (/api/plans), its fleet row (/api/fleet) and this machine's name (/api/federation). Redrawn only on a change.
function renderSessCtx(key) {
  const plan = S.plans[key] || {};
  const a = S.agents.find((x) => x.session === key) || {};
  const self = (S.fed && S.fed.self) || "this machine";
  const sigNow = "ctx|" + key + "|" + JSON.stringify([plan, S.plansErr, a.pane, a.harness, a.created, self]);
  if (S.sessSig === sigNow) return;
  S.sessSig = sigNow;
  const mk = el, sec = ctxSec;
  const p = sec(`plan · plans/${key}.yml`);
  if (S.plansErr) p.appendChild(mk("div", "ctx-item bad", `plans: unavailable (/api/plans: ${S.plansErr})`
    + (S.plans[key] ? "; showing the last plan read" : "")));
  if (!S.plansErr || S.plans[key]) {
  p.appendChild(mk("div", "ctx-goal" + (plan.goal ? "" : " dim"), plan.goal || "no goal in its plan"));
  const deck = plan.on_deck || [];
  if (!deck.length) p.appendChild(mk("div", "ctx-item dim", "on_deck is empty"));
  for (const d of deck) p.appendChild(mk("div", "ctx-item", "\u2013 " + d));
  if (plan.notes) p.appendChild(mk("div", "ctx-item", "notes: " + plan.notes));
  p.appendChild(mk("div", "ctx-item", "autonomy: " + (plan.session_autonomy || "none granted (watch)")));
  }
  // PEERS (pass 2, gap 15: PLAN, PEERS, RUNNER): no route gives peer channels yet, so the section says so.
  const peers = sec("peers");
  peers.appendChild(mk("div", "ctx-item dim", "no route gives peer channels yet (held: no data)"));
  const r = sec(`runner · ${self}`);
  const chips = mk("div", "ctx-chips");
  for (const c of [a.harness && "harness=" + a.harness, a.pane && "pane=" + a.pane,
    a.created && "created " + age(a.created) + " ago"].filter(Boolean)) chips.appendChild(mk("span", "ctx-chip", c));
  r.appendChild(chips);
  const how = mk("div", "ctx-item", `To type into the pane yourself, on ${self}: `);
  how.appendChild(mk("code", "", `tmux attach -t =${key}`));
  r.appendChild(how);
  $("sess-ctx").replaceChildren(p, peers, r, ...ctxTail());
}

const ctxSec = (title) => el("div", "ctx-sec", el("div", "eyebrow", title));

// A REMOTE SESSION'S CONTEXT (LAP 4): its row and its runner's in the /api/federation answer this page already holds.
// Its plan lives on its own runner, which this page does not read, so the tab says so rather than showing an empty one.
function renderRemoteCtx(key, s, runner) {
  const r = ((S.fed && S.fed.runners) || []).find((x) => x.runner === runner) || {};
  const sigNow = "rctx|" + key + "|" + JSON.stringify([s, r.host, r.addr, r.os, r.reachable, r.bearer, r.error, r.observed]);
  if (S.sessSig === sigNow) return;
  S.sessSig = sigNow;
  const mk = el;
  const w = ctxSec(`session · ${s.session || splitKey(key)[0]}`);
  w.appendChild(mk("div", "ctx-goal", `${s.live === true ? "live" : s.live === false ? "ended" : "not a gb session"}`
    + ` · ${s.state || "no state"}${s.by ? " (" + s.by + ")" : ""}${s.ts ? " · " + age(s.ts) + " ago" : ""}`));
  const chips = mk("div", "ctx-chips");
  for (const c of [s.harness && "harness=" + s.harness, s.kind && "kind=" + s.kind, s.source && "source=" + s.source,
    s.created && "created " + age(s.created) + " ago"].filter(Boolean)) chips.appendChild(mk("span", "ctx-chip", c));
  w.appendChild(chips);
  w.appendChild(mk("div", "ctx-item" + (s.cwd ? "" : " dim"), s.cwd ? "cwd: " + s.cwd : "cwd unknown"));
  w.appendChild(mk("div", "ctx-item dim", `its plan is on ${runner}; this page reads only this machine's plans`));
  const h = ctxSec(`runner · ${runner}`);
  const rc = mk("div", "ctx-chips");
  for (const c of [r.host && "host=" + r.host, r.addr && "addr=" + r.addr, r.os && "os=" + r.os, r.bearer && "bearer=" + r.bearer,
    r.observed ? "observed, read-only" : r.reachable ? "reachable" : "unreachable"].filter(Boolean)) rc.appendChild(mk("span", "ctx-chip", c));
  h.appendChild(rc);
  if (r.error) h.appendChild(mk("div", "ctx-item", "error: " + r.error));
  const where = r.host || r.addr || runner;
  if (!/win/i.test(r.os || "")) {
    const how = mk("div", "ctx-item", "To type into the pane yourself: ");
    how.appendChild(mk("code", "", `ssh -t ${where} tmux attach -t =${s.session || splitKey(key)[0]}`));
    h.appendChild(how);
  }
  $("sess-ctx").replaceChildren(w, h, ...ctxTail());
}

// ROW 15 (verifier pass 3): on the Context tab the WORK line and the open-asks strip come AFTER RUNNER, inside the
// tab, instead of above it; on Thread and Pane they go back above the content. The same two elements are moved, so
// renderWork and renderSessAsks keep drawing into them by id.
function ctxTail() { return [$("sess-work"), $("sess-asks")]; }
function placeCtxTail(inCtx) {
  const [work, asks] = ctxTail();
  if (inCtx) { if (work.parentNode !== $("sess-ctx")) $("sess-ctx").append(work, asks); return; }
  if (work.parentNode !== $("session")) $("session").insertBefore(work, $("sess-conv"));
  if (asks.parentNode !== $("session")) $("session").insertBefore(asks, $("sess-conv"));
}

function setSessTab(tab) {
  S.sessTab = tab;
  S.sessSig = "";
  delete S.screens[S.open];
  applySessTab();
  paintSession();
}

// A local session's transcript, from the existing /api/transcript/<session> route: the same turns the conductor's
// column draws (tool results folded into the agent's turn, never labelled `you`), every string as textContent.
async function paintSessionTranscript(key) {
  const el = $("sess-conv");
  const sel = window.getSelection();
  if (sel && !sel.isCollapsed && el.contains(sel.anchorNode)) return;
  const follow = el.scrollHeight - el.clientHeight - el.scrollTop < 60;
  let r;
  try {
    r = await api(`/api/transcript/${encodeURIComponent(key)}?limit=${CHAT_PAGE}`);
  } catch (e) {
    r = { turns: [], why: e.message };
  }
  if (S.open !== key || S.sessTab !== "transcript") return;
  const turns = r.turns || [];
  const sjobs = jobLinesFor(key);
  const sigNow = turns.length ? sig(turns) + "|j" + sjobs.length : "none:" + (r.why || "");
  if (S.sessSig === sigNow) return;
  S.sessSig = sigNow;
  if (!turns.length) {
    const n = document.createElement("div");
    n.className = "srcnote";
    n.textContent = `no transcript for ${key}` + (r.why ? ` (${r.why})` : "") + ". The pane tab shows its screen.";
    el.replaceChildren(n);
    return;
  }
  const frag = document.createDocumentFragment();
  if (r.how === "newest") {
    const n = document.createElement("div");
    n.className = "srcnote";
    n.textContent = "the newest transcript in this session's directory: a guess if two sessions share it, exact after its next hook.";
    frag.appendChild(n);
  }
  frag.appendChild(turnsFrag(turns, key, sjobs));
  el.replaceChildren(frag);
  if (follow) el.scrollTop = el.scrollHeight;
}

async function paintSession() {
  const key = S.open;
  if (!key || painting) return;
  if (isRemote(key)) { renderRemote(key); return paintRemoteScreen(key); }
  if (S.sessTab === "context") return renderSessCtx(key);
  if (S.sessTab !== "pane") return paintSessionTranscript(key);
  const el = $("sess-screen");
  const sel = window.getSelection();
  if (sel && !sel.isCollapsed && el.contains(sel.anchorNode)) return;
  painting = true;
  const follow = el.scrollHeight - el.clientHeight - el.scrollTop < 60;
  try {
    const r = await api(`/api/screen/${encodeURIComponent(key)}?lines=${SCROLLBACK}`);
    const text = typeof r.text === "string" ? r.text : "";
    if (S.screens[key] !== text) {
      S.screens[key] = text;
      el.replaceChildren(sgrNodes(text));
      if (follow) el.scrollTop = el.scrollHeight;
    }
  } catch (e) { el.textContent = e.message; }
  finally { painting = false; }
}

function paintLoop() {
  if (S.mode !== "session") return;
  paintSession();
  setTimeout(paintLoop, document.visibilityState === "visible" ? 1000 : 5000);
}

// ---- sending ---------------------------------------------------------------

function note(msg) { $("chat-queue").textContent = msg || ""; }

function grow(el) {
  el.style.height = "auto";
  el.style.height = Math.min(160, el.scrollHeight) + "px";
}

// EVERYTHING GOES THROUGH THE QUEUE. /api/send enqueues; the daemon's one drain
// loop decides when, through the one gate. "queued" is said, not "sent",
// because it has not been yet.
async function sendTo(session, textarea) {
  const text = (textarea.value || "").trim();
  if (!text || !session || isRemote(session)) return;
  try {
    const r = await api("/api/send", { method: "POST", headers: { "Content-Type": "application/json" },
                                       body: JSON.stringify({ session, text, source: "gui" }) });
    textarea.value = "";
    grow(textarea);
    const qid = r.queued && r.queued.id ? ` (${r.queued.id})` : "";
    note(session === CONDUCTOR && S.conductorJob
      ? `delivered to background job ${S.conductorJob}` + qid
      : `queued for ${session}` + qid);
    setTimeout(() => note(""), 4000);
    loadQueue();
  } catch (e) { note("not queued: " + e.message); }
}

// ---- polling ---------------------------------------------------------------

// FETCH FAILURE AND RENDER FAILURE ARE DIFFERENT ILLNESSES, caught apart so a
// TypeError in a renderer never blames the daemon.
async function refresh() {
  let fleet, plans, bus;
  try {
    [fleet, bus] = await Promise.all([api("/api/fleet"), api("/api/bus")]);
    // /api/plans on its own (LAP 5c): a failed read keeps the last plans for the queue and is SAID in a session's
    // Context tab ('unavailable'), instead of failing the whole floor or showing an empty plan.
    try { plans = await api("/api/plans"); S.plansErr = ""; } catch (e) { S.plansErr = e.message || "no answer"; }
    try {
      const wk = await api("/api/work");
      S.work = Object.fromEntries((wk.work || []).map((w) => [w.session, w]));
    } catch { /* the work axis is additive; never let it break the floor */ }
  } catch (e) {
    S.lastErr = /requires the token|401/i.test(e.message) ? "locked — reload to unlock" : "stemd unreachable";
    renderRail();
    return;
  }
  S.agents = fleet.agents;
  if (plans) S.plans = Object.fromEntries((plans.plans || []).map((p) => [p.session, p]));
  S.bus = bus;
  S.lastOk = Date.now();
  S.lastErr = "";
  if (S.open && !isRemote(S.open) && !S.agents.some((x) => x.session === S.open)) back();
  render();
}

function render() {
  try {
    // Asks first: it counts what is waiting, and the rail's tally reports it.
    renderAsks(); renderBoard(); renderRail(); renderBus(); renderQueue(); renderChatMeta();
    if (S.mode === "session") renderSession();
  } catch (e) {
    S.lastErr = "render failed: " + e.message;
    $("tally").textContent = S.lastErr;
    $("tally").classList.add("stale");
    throw e;
  }
}

// The conductor pane's one line of state (v2 pane head), from the /api/fleet row the rail already has.
function renderChatMeta() {
  const c = S.agents.find((a) => a.session === CONDUCTOR);
  const here = (S.fed && S.fed.self) || "here";
  $("chat-meta").textContent = c ? `${c.pane || "…"} · ${here} · tmux ${CONDUCTOR}` : `not on this tmux server · ${here}`;
}

async function loadFed() {
  try { S.fed = await api("/api/federation"); } catch { /* keep the last; the rail says how old */ }
  render();
}

async function loadQueue() {
  try { S.refused = (await api("/api/queue")).refused || []; } catch { /* additive */ }
}

// The inbox and the board are folds the daemon caches for 15s, and the inbox
// fold reads the whole bus — so they are read on a slower clock than the fleet.
// `wide`: the one refetch for an ask id not loaded (focusAsk) reads up to 1000 closed asks, and later polls keep that
// window, so the ask it found does not drop out again 20 s later.
async function loadSlow(wide) {
  if (wide) S.wideDecided = true;
  const [asks, board, decided] = await Promise.allSettled([api("/api/asks"), api("/api/board"),
    S.wideDecided ? api("/api/decided?limit=1000") : api("/api/decided")]);
  S.asks = asks.status === "fulfilled" ? asks.value : { available: false, error: asks.reason.message };
  S.board = board.status === "fulfilled" ? board.value : { available: false, error: board.reason.message };
  S.decided = decided.status === "fulfilled" ? decided.value : { available: false, error: decided.reason.message };
  if (window.ConsoleModel) S.askIdx = window.ConsoleModel.askIndex(S.asks, S.decided);
  if (wide && S.refetching) { S.refetched[S.refetching] = true; S.refetching = null; }
  render();
  layout();   // the Inbox's default follows whether there are open asks (LAP 5d)
  if (inboxShown() && !wide) loadReqs();   // one GET /api/requests per Inbox refresh: option text for the search
  if (S.pendingAsk) focusAsk(S.pendingAsk);
}

// #ask=<id> and #asks?... from inside the page (a pasted link, an #ask link clicked): the Inbox, at that ask.
window.addEventListener("hashchange", () => {
  const model = window.ConsoleModel;
  if (!model) return;
  const st = model.parseAskHash(location.hash);
  if (!st.inbox) return;
  S.find = st;
  if (st.ask) { showAsk(st.ask); return; }
  openInboxPane();
  renderAsks(true);
});

function tick() {
  $("clock").textContent = new Date().toTimeString().slice(0, 5);
  paintFreshness();
}

// ---- wiring ----------------------------------------------------------------

$("chat-form").addEventListener("submit", (ev) => { ev.preventDefault(); sendTo(CONDUCTOR, $("chat-text")); });
$("sess-form").addEventListener("submit", (ev) => { ev.preventDefault(); sendTo(S.open, $("sess-text")); });
// ⏎ sends on a keyboard; on a phone the return key is a newline and the
// button sends, because a soft keyboard has no shift.
const coarse = window.matchMedia("(pointer: coarse)").matches;
for (const [ta, form] of [[$("chat-text"), $("chat-form")], [$("sess-text"), $("sess-form")]]) {
  ta.addEventListener("keydown", (ev) => {
    // Ctrl/Cmd+Enter queues on every device (LAP 2), a phone's keyboard included; plain Enter is unchanged.
    if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); form.requestSubmit(); return; }
    if (ev.key === "Enter" && !ev.shiftKey && !coarse) { ev.preventDefault(); form.requestSubmit(); }
  });
  ta.addEventListener("input", () => grow(ta));
}
wireDrop($("chat"), $("chat-text"));
wireDrop($("session"), $("sess-text"));
$("sess-back").addEventListener("click", back);
$("sess-tab-transcript").addEventListener("click", () => setSessTab("transcript"));
$("sess-tab-pane").addEventListener("click", () => setSessTab("pane"));
$("sess-tab-context").addEventListener("click", () => setSessTab("context"));
$("sess-close").addEventListener("click", back);

// THE PHONE DRAWER (LAP 5c, pass 1 gaps 4 and 5): under 760px the sessions are a full-screen drawer. The button opens
// it and focus moves to its first row; Escape, its close button, the browser's back, or opening a row closes it, and
// focus returns to the button unless a session was opened. Opening pushes one history entry so back closes it.
function openDrawer() {
  if (S.drawer) return;
  S.drawer = true;
  $("stage").dataset.drawer = "open";
  $("drawer-btn").setAttribute("aria-expanded", "true");
  try { history.pushState({ drawer: 1 }, ""); } catch { /* no history: Escape and close still work */ }
  const first = [...document.querySelectorAll("#sessions .srow")].find((r) => !r.closest("[hidden]"));
  (first || $("drawer-close")).focus();
}
function closeDrawer(fromHistory) {
  if (!S.drawer) return;
  S.drawer = false;
  delete $("stage").dataset.drawer;
  $("drawer-btn").setAttribute("aria-expanded", "false");
  if (!fromHistory && history.state && history.state.drawer) { try { history.back(); } catch { /* fine */ } }
  if (S.mode !== "session") $("drawer-btn").focus();
}
$("drawer-btn").addEventListener("click", () => (S.drawer ? closeDrawer() : openDrawer()));
$("drawer-close").addEventListener("click", () => closeDrawer());
window.addEventListener("popstate", () => closeDrawer(true));

// THE THEME (LAP 4): dark by default, light from the theme button; a per-viewer preference in this browser only.
const THEME_KEY = "cockpit.theme";
function setTheme(t, keep) {
  document.documentElement.dataset.theme = t;
  const b = $("theme");
  const g = document.createElement("span");
  g.setAttribute("aria-hidden", "true");
  g.textContent = t === "dark" ? "\u25D0" : "\u25D1";
  const w = document.createElement("span");
  w.className = "tl";
  w.textContent = t;
  b.replaceChildren(g, w);
  b.setAttribute("aria-label", `colour theme: ${t}; switch to ${t === "dark" ? "light" : "dark"}`);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = t === "dark" ? "#0B0E1A" : "#F7F8FB";
  if (keep) { try { localStorage.setItem(THEME_KEY, t); } catch { /* not remembered: still switched */ } }
}
$("theme").addEventListener("click", () => setTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light", true));
setTheme((() => { try { return localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark"; } catch { return "dark"; } })(), false);

// THE PANE LAYOUT (v2), a per-viewer preference kept in this browser only: 1 = the focused pane alone,
// 2 = the conductor beside the panel or the open session (as before), 3 = conductor, session and panel.
const PANES_KEY = "cockpit.panes";
function setPanes(n) {
  $("stage").dataset.panes = n;
  for (const b of document.querySelectorAll("#panes button")) b.setAttribute("aria-pressed", String(b.dataset.panes === n));
  try { localStorage.setItem(PANES_KEY, n); } catch { /* a private window: the layout just is not remembered */ }
  layout();
}

// WHICH PANES ARE SHOWN (LAP 5): of the ones present (the conductor, the open session, the Inbox when opened), the last
// PANES-N. So one pane is whatever was opened last, and the Inbox never takes a column it was not asked for.
// THE INBOX DEFAULT (LAP 5d, the OSS steward's ruling): on a desktop it is open while the existing /api/asks load holds
// open asks and closed while it holds none; under 760px it starts closed. The operator's explicit open or close wins
// for the rest of THIS page load only and is not stored: a closed Inbox remembered from yesterday would hide today's
// asks, so every load starts from the rule. (LAP 5 kept it in localStorage as cockpit.inbox; that key is cleared.)
S.inboxChoice = null;
try { localStorage.removeItem("cockpit.inbox"); } catch { /* nothing stored, or storage refused: either way nothing is read */ }
function inboxDefault() {
  const a = S.asks;
  const open = !!a && a.available !== false && (a.asks || []).length > 0;
  return open && !window.matchMedia("(max-width: 760px)").matches;
}
function layout() {
  S.inbox = S.inboxChoice != null ? S.inboxChoice : inboxDefault();
  const present = ["chat"];
  if (S.mode === "session") present.push("session");
  if (S.inbox) present.push("inbox");
  $("stage").dataset.show = present.slice(-Number($("stage").dataset.panes || 2)).join(" ");
  $("asks-chip").setAttribute("aria-expanded", String(!!S.inbox));
}
function setInbox(open) {
  S.inboxChoice = !!open;
  layout();
}
$("inbox-close").addEventListener("click", () => {
  setInbox(false);
  S.find.ask = null; S.find.inbox = false;
  clearHash();
  $("asks-chip").focus();
});
for (const b of document.querySelectorAll("#panes button")) b.addEventListener("click", () => setPanes(b.dataset.panes));
setPanes((() => { try { return ["1", "2", "3"].includes(localStorage.getItem(PANES_KEY)) ? localStorage.getItem(PANES_KEY) : "2"; } catch { return "2"; } })());

// THE JUMP BOX (v2): the sessions (this machine's and every runner's) and the open asks this page already holds,
// filtered as you type. Enter opens the highlighted one: a session through jump(), an ask through its card.
let jumpHits = [], jumpAt = 0;
function jumpItems() {
  const out = S.agents.map((a) => ({ kind: "session", key: a.session, label: a.session, sub: a.pane || "" }));
  for (const r of (S.fed && Array.isArray(S.fed.runners)) ? S.fed.runners : []) {
    for (const s of r.sessions || []) out.push({ kind: "session", key: `${s.session}@${r.runner}`, label: s.session, sub: `${r.runner} · ${s.state || ""}` });
  }
  // every ask the page holds, open or closed; option text (from the Inbox's /api/requests read) is matched, not shown
  const opts = window.ConsoleModel ? window.ConsoleModel.optionsById(S.reqs) : {};
  for (const rec of Object.values((S.askIdx && S.askIdx.byId) || {})) {
    const st = rec.status === "open" || rec.status === "seen" ? "" : rec.status + " · ";
    out.push({ kind: "ask", key: rec.id, label: `ask:${rec.id}`, sub: `${st}${rec.project} · ${rec.text}`, hay: (opts[rec.id] || []).join(" ") });
  }
  return out;
}
// An ask id typed whole that the page has not loaded is still offered: picking it looks it up (showAsk).
const ASK_TYPED = /^(?:ask:)?(\d{8}-[0-9a-f]{6})$/;
function drawJump() {
  const q = $("jump-q").value.trim().toLowerCase();
  const list = $("jump-list");
  jumpHits = q ? jumpItems().filter((it) => (it.label + " " + it.sub + " " + (it.hay || "")).toLowerCase().includes(q)).slice(0, 8) : [];
  const typed = ASK_TYPED.exec(q);
  if (typed && !jumpHits.some((it) => it.key === typed[1])) jumpHits.push({ kind: "ask", key: typed[1], label: `ask:${typed[1]}`, sub: "not loaded: look it up" });
  jumpAt = Math.min(jumpAt, Math.max(0, jumpHits.length - 1));
  list.replaceChildren(...jumpHits.map((it, i) => {
    const o = document.createElement("div");
    o.id = "jump-o" + i;
    o.className = "jopt";
    o.setAttribute("role", "option");
    o.setAttribute("aria-selected", String(i === jumpAt));
    const l = document.createElement("span"); l.className = "jl"; l.textContent = it.label;
    const s = document.createElement("span"); s.className = "js"; s.textContent = it.kind === "ask" ? it.sub : `${it.kind} · ${it.sub}`;
    o.append(l, s);
    o.onmousedown = (ev) => { ev.preventDefault(); pickJump(i); };
    return o;
  }));
  if (q && !jumpHits.length) { const n = document.createElement("div"); n.className = "jnone"; n.textContent = "nothing loaded matches"; list.appendChild(n); }
  list.hidden = !q;
  $("jump-q").setAttribute("aria-expanded", String(!!q));
  if (jumpHits.length) $("jump-q").setAttribute("aria-activedescendant", "jump-o" + jumpAt); else $("jump-q").removeAttribute("aria-activedescendant");
}
function pickJump(i) {
  const it = jumpHits[i];
  if (!it) return;
  const q = $("jump-q");
  q.value = ""; drawJump(); q.blur();
  if (it.kind === "ask") showAsk(it.key, q);
  else if (it.key === CONDUCTOR) { if (S.mode === "session") back(); }
  else jump(it.key);
}
$("jump-q").addEventListener("input", () => { jumpAt = 0; drawJump(); });
$("jump-q").addEventListener("blur", () => { $("jump-list").hidden = true; $("jump-q").setAttribute("aria-expanded", "false"); });
$("jump-q").addEventListener("keydown", (ev) => {
  if (ev.key === "ArrowDown" || ev.key === "ArrowUp") { ev.preventDefault(); jumpAt = Math.max(0, Math.min(jumpHits.length - 1, jumpAt + (ev.key === "ArrowDown" ? 1 : -1))); drawJump(); }
  else if (ev.key === "Enter") { ev.preventDefault(); pickJump(jumpAt); }
  else if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); ev.target.value = ""; drawJump(); ev.target.blur(); }
});
// The asks chip: out of a session if one is open, then to the panel that holds the asks (its own tab on a
// narrow screen), focused, through the existing back() and setTab().
$("asks-chip").addEventListener("click", () => {
  // A wide screen: the Asks button opens (or closes) the Inbox pane beside what is open, and nothing else moves.
  if ($("panes").offsetParent) {
    setInbox(!S.inbox);
    if (!S.inbox) return;
    loadReqs();
    const sec = $("sec-asks");
    sec.setAttribute("tabindex", "-1");
    sec.focus({ preventScroll: true });
    return;
  }
  // One column (the view tabs): out of a session, then the inbox tab.
  if (S.mode === "session") back();
  S.lastTab = "board";
  setTab("board");
  loadReqs();
  const sec = $("sec-asks");
  sec.setAttribute("tabindex", "-1");
  sec.scrollIntoView({ block: "start" });
  sec.focus({ preventScroll: true });
});
for (const b of document.querySelectorAll("#tabs button")) {
  b.addEventListener("click", () => {
    if (S.mode === "session") back();
    S.lastTab = b.dataset.tab;
    setTab(b.dataset.tab);
  });
}

document.addEventListener("keydown", (ev) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test((document.activeElement || {}).tagName || "");
  if (ev.key === "Escape") {
    if (S.drawer) { ev.preventDefault(); closeDrawer(); return; }
    if (S.mode === "session") { ev.preventDefault(); back(); }
    return;
  }
  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "j") {
    ev.preventDefault();
    // ⌘J goes to whatever needs a human most: a dialog, then a silent session,
    // then whatever is running — the order the rail is sorted in.
    const live = S.agents.filter((a) => a.session !== CONDUCTOR);
    const pick = live.find((a) => a.pane === "dialog")
      || live.find((a) => SILENT.includes(a.pane))
      || live.find((a) => a.pane === "working");
    if (pick) jump(pick.session);
    return;
  }
  // "/" goes to the jump box where it is shown (v2), else to the conductor's composer as before.
  if (!typing && ev.key === "/") { ev.preventDefault(); ($("jump").offsetParent ? $("jump-q") : $("chat-text")).focus(); }
  // j / k MOVE ALONG THE RAIL (LAP 2): focus the next or previous visible row; Enter on a focused row opens it
  // (it is a button). Never while typing, and never with a modifier, so no browser shortcut is taken.
  if (!typing && !ev.metaKey && !ev.ctrlKey && !ev.altKey && (ev.key === "j" || ev.key === "k")) {
    const rows = [...document.querySelectorAll("#sessions .srow")].filter((r) => !r.closest("[hidden]"));
    if (!rows.length) return;
    ev.preventDefault();
    const at = rows.indexOf(document.activeElement);
    const next = at < 0 ? (ev.key === "j" ? 0 : rows.length - 1)
      : Math.max(0, Math.min(rows.length - 1, at + (ev.key === "j" ? 1 : -1)));
    rows[next].focus();
  }
});

// THE BUS PUSHES; THE PAGE COALESCES. Every bus line arrives here — runner
// heartbeats included, several a second at times — and a full refresh per line
// would be a request storm. One refresh per second at most, and always one
// after the last line, so nothing that arrived is left unrendered.
let refreshTimer = null, lastRefresh = 0;
function nudge() {
  if (refreshTimer) return;
  const wait = Math.max(0, 1000 - (Date.now() - lastRefresh));
  refreshTimer = setTimeout(() => { refreshTimer = null; lastRefresh = Date.now(); refresh(); }, wait);
}
const EV_KEEP = 400;
function bus() {
  const es = new EventSource("/events");
  es.onopen = () => { S.evState = "open"; };
  es.onmessage = (m) => {
    S.evState = "open";
    let e = null;
    try { e = JSON.parse(m.data); } catch { /* not a JSON line: nothing to keep */ }
    if (e && typeof e === "object" && (e.session === CONDUCTOR || /^job-/.test(e.state || ""))) {
      S.evLines.push(e);
      if (S.evLines.length > EV_KEEP) S.evLines.splice(0, S.evLines.length - EV_KEEP);
    }
    nudge();
  };
  // stemd closes the stream when the session ends (logout, expiry, revoke) and
  // the reconnect is a 401, which EventSource does not retry. Refresh at once
  // so the rail says "locked" instead of going quietly stale.
  // Any error means the stream is not delivering right now (closed, or reconnecting): say so until it reopens.
  es.onerror = () => { S.evState = "unavailable"; refresh(); };
}

// LOCK: end this browser's session (POST /api/logout clears the cookie) and
// reload, which lands on the unlock page. On loopback there is no session and
// the reload just shows the cockpit again.
$("lock").addEventListener("click", async () => {
  try {
    await api("/api/logout", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  } catch { /* reload either way; the page shows what is true */ }
  location.reload();
});

// COMING BACK TO THE TAB IS A REASON TO READ AGAIN — a hidden tab's timers are
// throttled, and the rail they switch back to would be minutes stale.
function wake() {
  if (document.visibilityState !== "visible") return;
  paintFreshness();
  refresh(); loadFed(); loadSlow();
  paintChat();
  if (S.mode === "session") paintSession();
}
document.addEventListener("visibilitychange", wake);
window.addEventListener("focus", wake);
window.addEventListener("online", wake);

$("transcript").addEventListener("scroll", () => {
  const box = $("transcript");
  if (!S.chatPaged) return;
  if (box.scrollHeight - box.clientHeight - box.scrollTop < 60) {
    S.chatPaged = false;
    S.chatSig = "";
    paintChat();
  }
});

setTab("chat");
// A COLD LOAD OF #ask=<id> or #asks?...: the Inbox opens (the operator's explicit choice for this load), and the ask
// is focused when the first /api/asks load lands (focusAsk from loadSlow).
if (S.find.inbox) {
  openInboxPane();
  if (S.find.ask) S.pendingAsk = S.find.ask;
}
tick();
refresh();
loadFed();
loadSlow();
loadQueue();
loadCloud();
paintChat();
bus();
setInterval(refresh, 3000);
setInterval(loadFed, 6000);
setInterval(loadSlow, 20000);
setInterval(loadQueue, 10000);
setInterval(loadCloud, 15000);
setInterval(renderCloud, 1000);          // the TTL countdown and "updated N min ago", from the clock
setInterval(tick, 10000);
setInterval(paintChat, 1500);
