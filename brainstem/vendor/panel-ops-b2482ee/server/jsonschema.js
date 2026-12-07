// The contract's JSON-Schema validator (contract/CONTRACT.md §9), shared by server/conformance.js and the panel
// registry's `ops` check (server/panels.js -> server/panel-ops.js). It lives on its own so the registry loader can use it
// without importing conformance.js (which imports the registry: a cycle). A deliberately small JSON-Schema subset (type,
// enum, const, required, properties, additionalProperties, items, anyOf, minimum, maximum, minLength, maxLength,
// minItems, maxItems, pattern, format date-time, local $ref) plus TWO extension keywords: `x-maxBytes`, a string's length in
// UTF-8 bytes (a standard validator ignores it, so a schema that uses it also states a `maxLength` in characters, which
// the byte cap implies), and `x-encoding: base64` (K3), a params string that must be standard padded base64 (a file
// carried in `params`; panel-ops.js exempts it from the free-text scans, the SDK guard sniffs its decoded bytes instead).
// A `pattern` is held to a portable regex subset (patternProblem, F3) so every port of this validator reads it the same.
// sdk/panel-ops/jsonschema.js is a vendored copy; keep them in step. No new dependency.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const SCHEMA_DIR = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'contract', 'schemas');
const URN_PREFIX = 'urn:panel-ops:contract:1:';
/** A contract $ref -> its schema file: `urn:panel-ops:contract:1:<name>` (the $id form since 0.1.5) or a file name. */
export const schemaFile = (ref) =>
  String(ref).startsWith(URN_PREFIX) ? String(ref).slice(URN_PREFIX.length) + '.schema.json' : String(ref);
/** A schema from contract/schemas/ by contract URN or file name. */
export const loadSchema = (name) =>
  JSON.parse(fs.readFileSync(path.join(SCHEMA_DIR, path.basename(schemaFile(name))), 'utf8'));

/** The keywords validate() understands; anything else in a schema it is given is ignored by it. */
export const SUPPORTED_KEYWORDS = [
  '$schema',
  '$id',
  '$ref',
  'title',
  'description',
  'type',
  'enum',
  'const',
  'required',
  'properties',
  'additionalProperties',
  'items',
  'anyOf',
  'minimum',
  'maximum',
  'minLength',
  'maxLength',
  'x-maxBytes',
  'x-encoding',
  'minItems',
  'maxItems',
  'pattern',
  'format',
];

// `format: date-time` is a full RFC 3339 date-time: date, `T`, time WITH seconds (fraction optional), and an explicit
// `Z` or `+hh:mm` / `-hh:mm`. Date.parse alone accepted "1" (the year 2001) and read an offset-less time in the
// server's own timezone, so a producer's local time could land hours off.
const RFC3339 =
  /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d+)?(Z|[+-]([01]\d|2[0-3]):[0-5]\d)$/;
/** Is this string an RFC 3339 date-time with an explicit zone (and a real instant)? */
export const isDateTime = (v) => typeof v === 'string' && RFC3339.test(v) && !Number.isNaN(Date.parse(v));

// `x-encoding: base64` (K3): the standard alphabet only, padded to a multiple of 4 (no whitespace, no URL-safe - _, no
// missing or extra =). Any other x-encoding value fails closed.
export const BASE64 = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;

// F3, the portable regex subset: a schema `pattern` must mean the same in every port of this validator (brainstem's is
// Python `re`), so only this subset is allowed: literal characters, escaped punctuation, `\t \n \r \f \v`, `\xHH`,
// `\uHHHH` (not a surrogate), `\d \D \w \W \s \S`, `\b \B` (in a class `\b` is backspace), classes `[...]` and `[^...]`
// with ranges, the anchors `^ $`, `.`, the quantifiers `* + ?` `{n}` `{n,}` `{n,m}` (each optionally lazy with `?`),
// capturing groups `(...)`, non-capturing groups `(?:...)` and alternation `|`. Refused: lookbehind `(?<=` `(?<!`,
// lookahead and every other `(?` group but `(?:` (named groups `(?<name>`, inline flags `(?i)` `(?i:...)`), backreferences
// `\1`..`\9` and `\k<name>`, `\0`, property escapes `\p{..}` `\P{..}`, and what needs the u or v mode (`\u{...}`, a
// character outside the BMP, the v mode's nested classes and `--` `&&` set operations). Also refused because JS and
// Python read them differently: a `{` that is not a quantifier (Python reads `{,5}` as one), an empty class `[]` / `[^]`,
// and a class range with `\d`, `\w` or `\s` as an end. A pattern is compiled without flags.
const CLASS_ESCAPE = /[dDwWsS]/;
const PLAIN_ESCAPE = /[tnrfv]/;
const PUNCT = /[!-/:-@[-`{-~]/;
/** The first rule a `pattern` breaks (a message naming the construct, never the pattern), or null when it is portable. */
export function patternProblem(src) {
  if (typeof src !== 'string') return 'a pattern is a string';
  try {
    new RegExp(src);
  } catch {
    return 'not a valid regular expression';
  }
  if ([...src].some((c) => c.codePointAt(0) > 0xffff))
    return 'a character outside the BMP needs the u mode (not in the portable regex subset)';
  let inClass = false;
  let classAtoms = []; // per class: 'set' (\d \w \s and their negations), '-' or 'char'
  const closeClass = () => {
    for (let k = 1; k < classAtoms.length - 1; k++)
      if (classAtoms[k] === '-' && (classAtoms[k - 1] === 'set' || classAtoms[k + 1] === 'set'))
        return 'a class range with \\d, \\w or \\s as an end (not in the portable regex subset)';
    return null;
  };
  for (let i = 0; i < src.length;) {
    const c = src[i];
    if (c === '\\') {
      const n = src[i + 1];
      let len = 2;
      let atom = 'char';
      if (CLASS_ESCAPE.test(n)) atom = 'set';
      else if (PLAIN_ESCAPE.test(n) || n === 'b' || (n === 'B' && !inClass) || PUNCT.test(n)) atom = 'char';
      else if (n === 'x' && /^[0-9A-Fa-f]{2}$/.test(src.slice(i + 2, i + 4))) len = 4;
      else if (n === 'u' && src[i + 2] === '{')
        return 'a \\u{...} escape needs the u mode (not in the portable regex subset)';
      else if (n === 'u' && /^[0-9A-Fa-f]{4}$/.test(src.slice(i + 2, i + 6))) {
        if (/^[dD][89a-fA-F]/.test(src.slice(i + 2, i + 4)))
          return 'a surrogate \\u escape (not in the portable regex subset)';
        len = 6;
      } else if (n === 'p' || n === 'P') return 'a Unicode property escape \\p{...} (not in the portable regex subset)';
      else if (/[1-9]/.test(n) || n === 'k') return 'a backreference (not in the portable regex subset)';
      else if (n === '0') return 'a \\0 escape (not in the portable regex subset)';
      else if (n === 'q') return 'a v-mode \\q{...} escape (not in the portable regex subset)';
      else return `the escape \\${/[A-Za-z]/.test(n) ? n : '?'} is not in the portable regex subset`;
      if (inClass) classAtoms.push(atom);
      i += len;
      continue;
    }
    if (inClass) {
      if (c === ']') {
        inClass = false;
        const bad = closeClass();
        if (bad) return bad;
      } else if (c === '[') return 'a [ inside a class (a v-mode nested class; escape it as \\[)';
      else if ('-&|~'.includes(c) && src[i + 1] === c)
        return `a doubled ${c} inside a class (a v-mode set operation; not in the portable regex subset)`;
      else classAtoms.push(c === '-' ? '-' : 'char');
      i++;
      continue;
    }
    if (c === '[') {
      inClass = true;
      classAtoms = [];
      i += src[i + 1] === '^' ? 2 : 1;
      if (src[i] === ']') return 'an empty class [] or [^] (not in the portable regex subset)';
      continue;
    }
    if (c === '(' && src[i + 1] === '?') {
      if (src[i + 2] === ':') {
        i += 3;
        continue;
      }
      if (src.startsWith('(?<=', i) || src.startsWith('(?<!', i))
        return 'a lookbehind (?<= or (?<! (not in the portable regex subset)';
      if (src[i + 2] === '<') return 'a named group (?<name> (not in the portable regex subset)';
      if (src[i + 2] === '=' || src[i + 2] === '!') return 'a lookahead (?= or (?! (not in the portable regex subset)';
      return 'an inline flag or other (? group; only (?: is in the portable regex subset';
    }
    if (c === '{') {
      const m = /^\{\d+(?:,\d*)?\}/.exec(src.slice(i));
      if (!m) return 'a { that is not a quantifier {n}, {n,} or {n,m} (escape it as \\{)';
      i += m[0].length;
      continue;
    }
    i++;
  }
  return null;
}

/** F3 over a whole schema: one finding per `pattern` (any depth) outside the portable subset. */
export function schemaPatternProblems(schema, where = '$') {
  const out = [];
  const walk = (x, p, depth) => {
    if (!x || typeof x !== 'object' || depth > 64) return;
    if (Array.isArray(x)) return x.forEach((y, i) => walk(y, `${p}[${i}]`, depth + 1));
    if (typeof x.pattern === 'string') {
      const why = patternProblem(x.pattern);
      if (why) out.push({ path: `${p}.pattern`, message: why });
    }
    for (const [k, v] of Object.entries(x)) if (v && typeof v === 'object') walk(v, `${p}.${k}`, depth + 1);
  };
  walk(schema, where, 0);
  return out;
}

const typeOf = (v) => (v === null ? 'null' : Array.isArray(v) ? 'array' : Number.isInteger(v) ? 'integer' : typeof v);
const isType = (v, t) =>
  t === 'number' ? typeof v === 'number' : t === 'integer' ? Number.isInteger(v) : typeOf(v) === t;

/** Returns a list of {path, message}; empty means valid. */
export function validate(schema, value, at = '$') {
  const errs = [];
  const walk = (s, v, p) => {
    if (s.$ref) return walk(loadSchema(s.$ref), v, p);
    if (s.anyOf) {
      // valid if any branch accepts it; otherwise report the first branch's errors
      const tries = s.anyOf.map((b) => validate(b.$ref ? loadSchema(b.$ref) : b, v, p));
      if (!tries.some((t) => t.length === 0)) errs.push(...tries[0]);
      return;
    }
    if (s.const !== undefined && v !== s.const) errs.push({ path: p, message: `must be ${JSON.stringify(s.const)}` });
    if (s.enum && !s.enum.includes(v)) errs.push({ path: p, message: `must be one of ${s.enum.join(' | ')}` });
    if (s.type) {
      const ts = [].concat(s.type);
      if (!ts.some((t) => isType(v, t))) return errs.push({ path: p, message: `must be ${ts.join(' or ')}` });
    }
    if (typeof v === 'string') {
      if (s.minLength && v.length < s.minLength) errs.push({ path: p, message: `shorter than ${s.minLength}` });
      if (s.maxLength && v.length > s.maxLength) errs.push({ path: p, message: `longer than ${s.maxLength}` });
      if (s['x-maxBytes'] !== undefined && Buffer.byteLength(v, 'utf8') > s['x-maxBytes'])
        errs.push({ path: p, message: `longer than ${s['x-maxBytes']} bytes (UTF-8)` });
      if (s.format === 'date-time' && !isDateTime(v))
        errs.push({ path: p, message: 'not a date-time (RFC 3339: date, T, time, and Z or an offset)' });
      if (s.pattern && !new RegExp(s.pattern).test(v)) errs.push({ path: p, message: `must match ${s.pattern}` });
      if (s['x-encoding'] !== undefined && !(s['x-encoding'] === 'base64' && BASE64.test(v)))
        errs.push({
          path: p,
          message: 'not base64 (the standard alphabet A-Z a-z 0-9 + /, padded with = to a multiple of 4)',
        });
    }
    if (typeof v === 'number' && s.minimum !== undefined && v < s.minimum)
      errs.push({ path: p, message: `below ${s.minimum}` });
    if (typeof v === 'number' && s.maximum !== undefined && v > s.maximum)
      errs.push({ path: p, message: `above ${s.maximum}` });
    if (Array.isArray(v) && s.minItems !== undefined && v.length < s.minItems)
      errs.push({ path: p, message: `fewer than ${s.minItems} items` });
    if (Array.isArray(v) && s.maxItems !== undefined && v.length > s.maxItems)
      errs.push({ path: p, message: `more than ${s.maxItems} items` });
    if (Array.isArray(v) && s.items) v.forEach((x, i) => walk(s.items, x, `${p}[${i}]`));
    if (v && typeof v === 'object' && !Array.isArray(v)) {
      for (const k of s.required || [])
        if (!Object.hasOwn(v, k)) errs.push({ path: `${p}.${k}`, message: 'is required' });
      if (s.additionalProperties === false)
        for (const k of Object.keys(v))
          if (!Object.hasOwn(s.properties || {}, k)) errs.push({ path: `${p}.${k}`, message: 'is not allowed here' });
      if (s.additionalProperties && typeof s.additionalProperties === 'object')
        for (const [k, x] of Object.entries(v))
          if (!Object.hasOwn(s.properties || {}, k)) walk(s.additionalProperties, x, `${p}.${k}`);
      for (const [k, sub] of Object.entries(s.properties || {}))
        if (Object.hasOwn(v, k) && v[k] !== undefined) walk(sub, v[k], `${p}.${k}`);
    }
  };
  walk(schema, value, at);
  return errs;
}
