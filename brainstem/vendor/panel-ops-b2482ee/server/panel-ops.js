// Panel ops (contract/CONTRACT.md §15, design in contract/PANEL-OPS.md): the five envelopes' conformance rules that a
// schema cannot say, shared by server/conformance.js (npm run conformance) and the panel registry's `ops` list
// (server/panels.js). Contract only: no SDK, no routes, no broker here.
//
// Every string of an envelope (keys and values, any depth) is secret-scanned (server/secretscan.js) and may hold no
// control or invisible character, by the same rule as the secret-help text (server/secret-help.js hasBadChar); newline
// and tab are allowed only in a message or reply `text` and under a request's top-level `params` key (matched by path
// segment, F4). A request's bounded `x-encoding: base64` params, when its capability's params schema is resolved
// (opsCheck's `paramsSchemas`), skip both scans and are checked by alphabet and length instead (K3, F2). Messages name a
// path and a rule, never the text.
import { loadSchema, validate, patternProblem, SUPPORTED_KEYWORDS } from './jsonschema.js';
import { secretPatternIn } from './secretscan.js';
import { hasBadChar } from './secret-help.js';

export const OPS_SCHEMAS = {
  'ops-request': 'ops-request.schema.json',
  'ops-result': 'ops-result.schema.json',
  'panel-agent-message': 'panel-agent-message.schema.json',
  'panel-agent-reply': 'panel-agent-reply.schema.json',
  'ops-manifest': 'ops-manifest.schema.json',
  'ops-lookup': 'ops-lookup.schema.json',
  'ops-audit': 'ops-audit.schema.json',
};

/** The longest window an ops-audit/1 answer may cover (the broker's 24 h reconciliation, with room). */
export const OPS_AUDIT_MAX_WINDOW_MS = 48 * 60 * 60 * 1000;
export const OPS_AUDIT_MAX_ROWS = 5000;

/** The cap on a message or reply `text`, in UTF-8 bytes (the schemas say it as x-maxBytes). */
export const OPS_TEXT_MAX_BYTES = 4000;

/**
 * D1: a capability's `max_bytes` is the largest request the door and the panel's guard accept for it (an integer
 * 1..16 MiB, checked by the manifest schema); absent means 64 KiB.
 */
export const OPS_DEFAULT_MAX_BYTES = 65536;
export const OPS_MAX_BYTES_LIMIT = 16 * 1024 * 1024;
/** The request cap for one capability entry (its max_bytes, else the default). */
export const capabilityMaxBytes = (c) =>
  Number.isInteger(c?.max_bytes) && c.max_bytes >= 1 && c.max_bytes <= OPS_MAX_BYTES_LIMIT
    ? c.max_bytes
    : OPS_DEFAULT_MAX_BYTES;

/**
 * v1 exclusions (PANEL-OPS.md B1, P3, A5; widened by Daisy's S2): no capability may be a delete, a settings, login or
 * access change, or a mail send. A capability id that CONTAINS one of these (case-insensitive) is refused; so is a
 * summary with a word that STARTS with one (case-insensitive, so "Deletes", "settings" and "Login" count, and "dropdown"
 * and "author" do too: refusing is the safe side). This list is a TRIPWIRE; the boundary is the token's scope plus the
 * owner's review of each capability (CONTRACT.md §15). sdk/panel-ops/rules.js carries the same list (a test keeps them
 * in step).
 */
export const DANGEROUS_WORDS = [
  'delete',
  'remove',
  'destroy',
  'purge',
  'drop',
  'send_mail',
  'send-mail',
  'sendmail',
  'login',
  'password',
  'settings',
  'setting',
  'mail',
  'email',
  'auth',
  'token',
  'credential',
  'secret',
  'permission',
  'role',
  'revoke',
  'reset',
  'wipe',
  'erase',
  'truncate',
];
const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const SUMMARY_WORD = new RegExp(`(?<![A-Za-z0-9])(?:${DANGEROUS_WORDS.map(escapeRe).join('|')})`, 'i');

/** The first excluded word an id or summary names, or null. Never returns the text around it. */
export function dangerousWord(value, { field = 'id' } = {}) {
  if (typeof value !== 'string') return null;
  if (field === 'id') return DANGEROUS_WORDS.find((w) => value.toLowerCase().includes(w)) ?? null;
  const m = SUMMARY_WORD.exec(value);
  return m ? m[0].toLowerCase() : null;
}

/**
 * A3: the actor label is the TOKEN ROW's, never the body's. Whatever `from` (or `priority.asserted_by`) a caller sent is
 * overwritten with the token row's actor; the guard and the broker use this, so the body's value never reaches an audit
 * row. Returns a copy; the input is not changed.
 */
export function applyActorLabel(doc, actor) {
  const out = { ...doc, from: actor };
  if (doc?.priority && typeof doc.priority === 'object') out.priority = { ...doc.priority, asserted_by: actor };
  return out;
}

const BAD_CHAR_MESSAGE = 'contains a control character or an invisible character';

/**
 * The exact location of a value as its list of segments (keys and array indexes), as a string. A path STRING is
 * ambiguous (a top-level key named `params.x` and the key `x` under `params` both print as `$.params.x`), so every
 * placement decision (the multi-line allowance, a base64 exemption) compares segments, never the printed path (F4).
 */
export const segmentsKey = (segs) => JSON.stringify(segs);

/**
 * F4: newline and tab are allowed only in a message or reply `text` (the top-level key, exactly) and in a value under a
 * request's top-level `params` key (exactly that key, at any depth below it). Matched by segment, never by path prefix.
 */
export function multilineAllowed(kind, segs) {
  if (kind === 'panel-agent-message' || kind === 'panel-agent-reply') return segs.length === 1 && segs[0] === 'text';
  if (kind === 'ops-request') return segs.length > 1 && segs[0] === 'params';
  return false;
}

/**
 * Secret and invisible-character findings over every key and value of an envelope (whatever its shape). `exempt` is a
 * Set of segmentsKey()s (base64Fields) whose strings skip both scans (K3); nothing else is ever skipped.
 */
export function textFindings(doc, kind, exempt = new Set()) {
  const out = [];
  const visit = (v, p, segs, depth) => {
    if (depth > 32) return out.push({ path: p, message: 'nested too deeply' });
    if (typeof v === 'string') {
      if (exempt.has(segmentsKey(segs))) return; // K3: a base64 file field, checked by alphabet, length and bytes
      const hit = secretPatternIn(v);
      if (hit) out.push({ path: p, message: `looks like it contains a secret (${hit}); refused` });
      const multiline = multilineAllowed(kind, segs);
      if (hasBadChar(v, multiline))
        out.push({
          path: p,
          message: multiline ? `${BAD_CHAR_MESSAGE} (only newline and tab are allowed)` : BAD_CHAR_MESSAGE,
        });
    } else if (Array.isArray(v)) v.forEach((x, i) => visit(x, `${p}[${i}]`, [...segs, i], depth + 1));
    else if (v && typeof v === 'object')
      for (const [k, x] of Object.entries(v)) {
        const hit = secretPatternIn(k);
        if (hit) out.push({ path: p, message: `a key looks like it contains a secret (${hit}); refused` });
        else if (hasBadChar(k)) out.push({ path: p, message: `a key ${BAD_CHAR_MESSAGE}` });
        else visit(x, `${p}.${k}`, [...segs, k], depth + 1);
      }
  };
  visit(doc, '$', [], 0);
  return out;
}

/** Is this schema node a bounded base64 file field (a plain string, x-encoding base64, an integer maxLength)? */
const isBase64Node = (s) =>
  s['x-encoding'] === 'base64' &&
  [].concat(s.type ?? []).join() === 'string' &&
  Number.isInteger(s.maxLength) &&
  s.maxLength >= 0;

/**
 * K3 / F2: the strings in a request's `params` that sit under a bounded `x-encoding: base64` node of the capability's
 * params schema: [{ path, segs, ref (segmentsKey, for textFindings' exempt), key (relative: `receipt`, `pages[0]`),
 * value, node }]. Only properties and items are followed: an anyOf branch is never exempt, so a value the schema cannot
 * place is always scanned. sdk/panel-ops/rules.js carries the same function (a test keeps them in step).
 */
export function base64Fields(schema, value) {
  const out = [];
  const walk = (s, v, p, segs, rel, depth) => {
    if (!s || typeof s !== 'object' || depth > 8) return;
    if (isBase64Node(s) && typeof v === 'string')
      return out.push({ path: p, segs, ref: segmentsKey(segs), key: rel, value: v, node: s });
    if (v && typeof v === 'object' && !Array.isArray(v) && s.properties && typeof s.properties === 'object')
      for (const [k, sub] of Object.entries(s.properties))
        if (Object.hasOwn(v, k)) walk(sub, v[k], `${p}.${k}`, [...segs, k], rel ? `${rel}.${k}` : k, depth + 1);
    if (Array.isArray(v) && s.items)
      v.forEach((x, i) => walk(s.items, x, `${p}[${i}]`, [...segs, i], `${rel}[${i}]`, depth + 1));
  };
  walk(schema, value, '$.params', ['params'], '', 0);
  return out;
}

/** The base64 file fields of a request whose capability's params schema is resolved (none otherwise: strict). */
function requestBase64Fields(doc, paramsSchemas) {
  const schema = resolvedParams(paramsSchemas, doc?.capability);
  if (!schema || !doc.params || typeof doc.params !== 'object' || Array.isArray(doc.params)) return [];
  return base64Fields(schema, doc.params);
}

/** A capability's resolved params schema from `paramsSchemas` (a Map or a plain object keyed by capability id). */
function resolvedParams(paramsSchemas, id) {
  if (!paramsSchemas || typeof id !== 'string') return undefined;
  const s =
    paramsSchemas instanceof Map
      ? paramsSchemas.get(id)
      : Object.hasOwn(paramsSchemas, id)
        ? paramsSchemas[id]
        : undefined;
  return s && typeof s === 'object' && !Array.isArray(s) ? s : undefined;
}

const INLINE_PARAMS_MAX_BYTES = 16 * 1024;
const INLINE_KEYWORDS = SUPPORTED_KEYWORDS.filter((k) => !['$ref', '$schema', '$id'].includes(k));

/**
 * An inline params schema must stay inside the contract's subset (server/jsonschema.js), with no $ref, and be closed:
 * type object and additionalProperties false at the top and on every object it describes (B1).
 */
export function paramsSchemaProblems(s, where) {
  const out = [];
  if (Buffer.byteLength(JSON.stringify(s), 'utf8') > INLINE_PARAMS_MAX_BYTES)
    return [{ path: where, message: `inline params schema is over ${INLINE_PARAMS_MAX_BYTES / 1024} KB` }];
  const walk = (x, p, depth) => {
    if (!x || typeof x !== 'object' || Array.isArray(x))
      return out.push({ path: p, message: 'must be a schema object' });
    if (depth > 8) return out.push({ path: p, message: 'nested too deeply' });
    for (const k of Object.keys(x))
      if (!INLINE_KEYWORDS.includes(k))
        out.push({ path: `${p}.${k}`, message: 'not in the contract schema subset (server/jsonschema.js)' });
    const isObject = [].concat(x.type ?? []).includes('object') || x.properties;
    if (isObject && x.additionalProperties !== false)
      out.push({ path: `${p}.additionalProperties`, message: 'must be false: params are closed' });
    if (x.pattern !== undefined) {
      // F3: valid, and inside the portable regex subset (server/jsonschema.js patternProblem).
      const why = patternProblem(x.pattern);
      if (why) out.push({ path: `${p}.pattern`, message: why });
    }
    out.push(...boundsProblems(x, p));
    if (x.properties && typeof x.properties === 'object')
      for (const [k, sub] of Object.entries(x.properties)) walk(sub, `${p}.properties.${k}`, depth + 1);
    if (x.items !== undefined) walk(x.items, `${p}.items`, depth + 1);
    if (Array.isArray(x.anyOf)) x.anyOf.forEach((b, i) => walk(b, `${p}.anyOf[${i}]`, depth + 1));
    if (x.additionalProperties && typeof x.additionalProperties === 'object')
      walk(x.additionalProperties, `${p}.additionalProperties`, depth + 1);
  };
  if (s?.type !== 'object') out.push({ path: `${where}.type`, message: 'an inline params schema must be type object' });
  walk(s, where, 0);
  return out;
}

/**
 * K3: every `x-encoding: base64` string in a params schema must fit the capability's max_bytes (max_bytes counts bytes
 * on the wire, and a base64 string is ASCII, so its maxLength is its byte length): one finding per base64 node whose
 * maxLength is over `maxBytes`.
 */
export function base64CapProblems(s, maxBytes, where) {
  const out = [];
  const walk = (x, p, depth) => {
    if (!x || typeof x !== 'object' || Array.isArray(x) || depth > 8) return;
    if (x['x-encoding'] === 'base64' && Number.isInteger(x.maxLength) && x.maxLength > maxBytes)
      out.push({ path: `${p}.maxLength`, message: `a base64 maxLength over the capability's max_bytes (${maxBytes})` });
    if (x.properties && typeof x.properties === 'object')
      for (const [k, sub] of Object.entries(x.properties)) walk(sub, `${p}.properties.${k}`, depth + 1);
    if (x.items !== undefined) walk(x.items, `${p}.items`, depth + 1);
    if (Array.isArray(x.anyOf)) x.anyOf.forEach((b, i) => walk(b, `${p}.anyOf[${i}]`, depth + 1));
  };
  walk(s, where, 0);
  return out;
}

/**
 * S1 (C2 as a contract rule, Daisy's review of M1): every value a params schema accepts is bounded, so a `pattern` only
 * ever runs on a capped string. A string needs maxLength, an array maxItems, a number or integer both minimum and
 * maximum (an enum or const bounds any of them); a node must say what it accepts (a type, an enum, a const or an anyOf
 * of bounded branches). The SDK's guard applies the same rule to a params schema FILE it is given
 * (sdk/panel-ops/rules.js); conformance sees the one a manifest serves (inline, always).
 */
export function boundsProblems(x, p) {
  const out = [];
  const closedSet = x.enum !== undefined || x.const !== undefined;
  const types = [].concat(x.type ?? []);
  if (!types.length && !closedSet && !Array.isArray(x.anyOf))
    out.push({ path: `${p}.type`, message: 'must name a type (or an enum, const or anyOf): params are bounded' });
  if (x['x-encoding'] !== undefined) {
    // K3: a file in params. Only base64; only on a string; its maxLength is what counts against max_bytes.
    if (x['x-encoding'] !== 'base64') out.push({ path: `${p}.x-encoding`, message: 'the only x-encoding is base64' });
    if (types.length !== 1 || types[0] !== 'string' || closedSet)
      out.push({ path: `${p}.type`, message: 'x-encoding base64 is only on a plain string' });
  }
  if (closedSet) return out;
  if (types.includes('string') && x.maxLength === undefined)
    out.push({ path: `${p}.maxLength`, message: 'a string needs maxLength: params are bounded' });
  if (types.includes('array') && x.maxItems === undefined)
    out.push({ path: `${p}.maxItems`, message: 'an array needs maxItems: params are bounded' });
  if ((types.includes('number') || types.includes('integer')) && (x.minimum === undefined || x.maximum === undefined))
    out.push({ path: `${p}.maximum`, message: 'a number needs minimum and maximum: params are bounded' });
  return out;
}

/** The v1 exclusions over each capability entry; runs whatever else is wrong, so the reason is always named. */
function exclusionFindings(caps, where) {
  const out = [];
  if (!Array.isArray(caps)) return out;
  caps.forEach((c, i) => {
    if (!c || typeof c !== 'object') return;
    const w = `${where}[${i}]`;
    if (c.effect === 'dangerous')
      out.push({ path: `${w}.effect`, message: 'no dangerous capability exists in v1 (A5); a guard refuses to start' });
    const idWord = dangerousWord(c.id, { field: 'id' });
    if (idWord)
      out.push({
        path: `${w}.id`,
        message: `names "${idWord}": a delete, settings or login change, or mail send is excluded in v1 (P3)`,
      });
    const sumWord = dangerousWord(c.summary, { field: 'summary' });
    if (sumWord)
      out.push({
        path: `${w}.summary`,
        message: `names "${sumWord}": a delete, settings or login change, or mail send is excluded in v1 (P3)`,
      });
  });
  return out;
}

function manifestRules(doc, out) {
  const seen = new Set();
  doc.capabilities.forEach((c, i) => {
    const w = `$.capabilities[${i}]`;
    if (seen.has(c.id)) out.push({ path: `${w}.id`, message: 'duplicate capability id' });
    seen.add(c.id);
    // The served schema is inline, always (the schema refuses a file name), so it is the one the rules check.
    out.push(...paramsSchemaProblems(c.params, `${w}.params`));
    out.push(...base64CapProblems(c.params, capabilityMaxBytes(c), `${w}.params`));
  });
}

function resultRules(r, out) {
  if (r.status !== 'not_seen' && r.capability === undefined)
    out.push({ path: '$.capability', message: 'is required (except with status not_seen)' });
  if (r.status === 'refused' && r.reason === undefined)
    out.push({ path: '$.reason', message: 'is required with status refused' });
  if (['ok', 'dry_run', 'not_seen'].includes(r.status) && r.reason !== undefined)
    out.push({ path: '$.reason', message: `is not allowed with status ${r.status}` });
  if (r.status === 'refused' && ['rate_limited', 'disabled'].includes(r.reason))
    out.push({ path: '$.reason', message: `${r.reason} has its own status; use status ${r.reason}` });
  if (['rate_limited', 'disabled'].includes(r.status) && r.reason !== undefined && r.reason !== r.status)
    out.push({ path: '$.reason', message: `with status ${r.status} the reason, if any, is ${r.status}` });
  if (r.ids !== undefined && r.status !== 'ok') out.push({ path: '$.ids', message: 'only with status ok' });
  if (r.status === 'not_seen' && r.replayed !== undefined)
    out.push({ path: '$.replayed', message: 'a request never seen has nothing to replay' });
}

/**
 * ops-audit/1: since <= until, a window of at most 48 h, every row's `at` inside it, rows in ascending seq order (each
 * seq once). Never ordered by `at`: a coalesced row carries an earlier `at` than rows written before it.
 */
function auditRules(d, out) {
  const since = Date.parse(d.since);
  const until = Date.parse(d.until);
  if (since > until) out.push({ path: '$.until', message: 'is before since' });
  else if (until - since > OPS_AUDIT_MAX_WINDOW_MS)
    out.push({ path: '$.until', message: 'the window is over 48 hours' });
  let prev = 0;
  d.rows.forEach((r, i) => {
    const t = Date.parse(r.at);
    if (t < since || t > until) out.push({ path: `$.rows[${i}].at`, message: 'outside the window' });
    if (r.seq <= prev) out.push({ path: `$.rows[${i}].seq`, message: 'rows are in ascending seq order' });
    prev = r.seq;
  });
}

/**
 * Check one panel-ops envelope. The secret and character findings (and, for a manifest, the v1 exclusions) lead and
 * are reported whatever else is wrong; then the schema; then the rules a schema cannot say.
 *
 * `paramsSchemas` (optional; a Map or a plain object) maps a capability id to its RESOLVED params schema: the inline
 * object, or the loaded content of its params file. For an ops-request whose capability has one, the strings under its
 * bounded `x-encoding: base64` nodes skip the secret and character scans (a random 10 MiB of base64 matches some secret
 * shape by chance) and are checked against their node instead (alphabet, padding, maxLength); every other string is
 * scanned as before. With no resolved schema the scans stay strict. A served manifest carries every params schema
 * inline (a file name is refused), so its rules need no map.
 */
export function opsCheck(kind, doc, { paramsSchemas } = {}) {
  const files = kind === 'ops-request' ? requestBase64Fields(doc, paramsSchemas) : [];
  const out = [...textFindings(doc, kind, new Set(files.map((f) => f.ref)))];
  for (const f of files) out.push(...validate(f.node, f.value, f.path));
  if (kind === 'ops-manifest') out.push(...exclusionFindings(doc?.capabilities, '$.capabilities'));
  const errs = validate(loadSchema(OPS_SCHEMAS[kind]), doc);
  out.push(...errs);
  if (out.length) return out;
  if (kind === 'ops-manifest') manifestRules(doc, out);
  if (kind === 'ops-result') resultRules(doc, out);
  if (kind === 'ops-audit') auditRules(doc, out);
  return out;
}

// A registry params file name: no directory part, so a lookup never leaves its directory (server/conformance.js).
export const PARAMS_FILE = /^[a-z0-9][a-z0-9._-]{0,90}\.schema\.json$/;
// What a registry file name is checked as: the served manifest carries the file's content inline, never the name.
const PARAMS_FILE_STANDIN = { type: 'object', additionalProperties: false };

/**
 * A panel's registry `ops` list checked as the manifest body it is ({schema, panel, capabilities: ops}). Only here may
 * `params` name the schema FILE (a source-repo and registry convenience); the served ops-manifest/1 is inline, always.
 */
export function registryOpsFindings(panel, ops) {
  if (!Array.isArray(ops)) return [{ path: '$.capabilities', message: 'ops must be a list of capabilities' }];
  const out = [];
  const capabilities = ops.map((c, i) => {
    if (typeof c?.params !== 'string') return c;
    if (c.params.length > 100 || !PARAMS_FILE.test(c.params))
      out.push({
        path: `$.capabilities[${i}].params`,
        message: 'a params file name is <name>.schema.json (at most 100 characters, no directory)',
      });
    return { ...c, params: PARAMS_FILE_STANDIN };
  });
  return [...out, ...opsCheck('ops-manifest', { schema: 'ops-manifest/1', panel, capabilities })];
}

/** Conformance's registry check over a raw registry document: every panel's declared `ops` is a valid manifest body. */
export function registryOpsProblems(doc) {
  const out = [];
  if (!doc || !Array.isArray(doc.panels)) return out;
  doc.panels.forEach((p, i) => {
    if (!p || typeof p !== 'object' || !('ops' in p)) return;
    for (const e of registryOpsFindings(p.id, p.ops))
      out.push({ path: e.path.replace(/^\$\.capabilities/, `$.panels[${i}].ops`), message: e.message });
  });
  return out;
}

/**
 * The registry loader's view: the usable capabilities of one panel's `ops`. A bad entry (or a duplicate id) is logged
 * by panel id and entry number and dropped, never fatal; a panel without `ops` is untouched (undefined).
 */
export function usableOps(panelId, ops, log = (m) => console.warn(m)) {
  if (ops === undefined) return undefined;
  if (!Array.isArray(ops)) {
    log(`[panels] ${panelId}: ops ignored: must be a list of capabilities`);
    return [];
  }
  const kept = [];
  const seen = new Set();
  ops.forEach((c, i) => {
    const errs = registryOpsFindings(panelId, [c]);
    let why = errs.length ? `${errs[0].path.replace(/^\$\.capabilities\[0\]/, '')} ${errs[0].message}`.trim() : null;
    if (!why && seen.has(c.id)) why = 'duplicate capability id';
    if (why) return log(`[panels] ${panelId}: ops[${i}] ignored: ${why}`);
    seen.add(c.id);
    kept.push(c);
  });
  return kept;
}

/**
 * A served manifest against its registry entry (B1: "the suite also checks a manifest against the registry entry").
 * Only when the registry declares `ops` for that panel: the same capability ids, each with the same effect.
 */
export function manifestRegistryProblems(doc, panels) {
  const entry = (panels || []).find((p) => p.id === doc.panel);
  if (!entry || !Array.isArray(entry.ops)) return [];
  const out = [];
  const declared = new Map(entry.ops.map((c) => [c.id, c.effect]));
  const served = new Set();
  doc.capabilities.forEach((c, i) => {
    served.add(c.id);
    if (!declared.has(c.id))
      out.push({ path: `$.capabilities[${i}].id`, message: 'not declared for this panel in config/panels.json' });
    else if (declared.get(c.id) !== c.effect)
      out.push({ path: `$.capabilities[${i}].effect`, message: 'differs from config/panels.json' });
  });
  for (const id of declared.keys())
    if (!served.has(id))
      out.push({ path: '$.capabilities', message: `declared in config/panels.json but not served: ${id}` });
  return out;
}

export const OPS_KINDS = Object.keys(OPS_SCHEMAS);
