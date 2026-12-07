// Obvious-secret patterns for text that crosses to the home (every string field of a pushed artifact: body, title,
// summary, tags, id, kind, path, source.repo_link and any extra key). A hit REFUSES the push; the
// caller reports the pattern's name, never the matched text. Deliberately narrow: known shapes and labelled
// assignments, not "any long random string" (a sha256 or a git hash in a report is not a secret).
// ops/artifact-push/artifact-push.py carries the same list; keep them in step.
// The distinctive PREFIXED tokens (ghp_ gho_ ghu_ ghs_ ghr_ github_pat_, xox?-, AKIA/ASIA, AIza, glpat-, sk_live_ /
// rk_live_, npm_) carry no \b at either end, so a token glued to other text (x_ghp_..., ...npm_<36>_y) is still
// caught. `sk-`, `eyJ`, `Bearer` and the labelled assignment keep their leading \b: without it, ordinary kebab-case
// words would match (`risk-assessment-for-the-quarter` contains `sk-`).
//
// SEMANTICS, identical on both sides (not only the sources): ASCII-only. The producer compiles every pattern with
// re.ASCII; here no pattern has the u (or v) flag. So \b is a boundary between [A-Za-z0-9_] and anything else (a
// non-ASCII letter or digit, e.g. `é` or `١`, counts as a non-word character on both sides), and case-insensitive
// matching folds ASCII letters only (the long s U+017F and the Kelvin sign U+212A are not `s` and `k`). \s is NOT
// used here, because JavaScript's \s includes Unicode spaces (NBSP, U+2028, BOM) even without the u flag while Python's
// re.ASCII \s is exactly the six ASCII characters: it is spelled [ \t\n\v\f\r] instead (Python keeps \s, which under
// re.ASCII is that same set). test/artifact-push-hardening.test.js runs one corpus through both and requires the same
// verdict on every string, including these edge cases.
export const SECRET_PATTERNS = [
  ['age secret key', /AGE-SECRET-KEY-1[0-9A-Z]{20,}/],
  ['private key block', /-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----/],
  ['bearer token', /\bBearer[ \t\n\v\f\r]+[A-Za-z0-9._~+/=-]{24,}/],
  ['api key (sk-)', /\bsk-[A-Za-z0-9_-]{20,}/],
  // every GitHub prefix: ghp_ (classic), gho_ (OAuth), ghu_ (user-to-server), ghs_ (server-to-server), ghr_ (refresh),
  // and fine-grained github_pat_
  ['github token', /(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})/],
  ['slack token', /xox[abprs]-[A-Za-z0-9-]{10,}/],
  ['aws access key', /(?:AKIA|ASIA)[0-9A-Z]{16}/],
  ['google api key', /AIza[0-9A-Za-z_-]{35}/],
  ['gitlab token', /glpat-[A-Za-z0-9_-]{20,}/],
  ['stripe live key', /(?:sk|rk)_live_[A-Za-z0-9]{16,}/],
  ['jwt', /\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/],
  ['npm token', /npm_[A-Za-z0-9]{36}/],
  [
    'labelled secret assignment',
    /\b(?:api[_-]?key|secret[_-]?key|client[_-]?secret|access[_-]?token|auth[_-]?token|password|passwd)\b["']?[ \t\n\v\f\r]*[:=][ \t\n\v\f\r]*["']?[A-Za-z0-9_\-./+=]{24,}/i,
  ],
];

/** The name of the first pattern that matches, or null. Never returns the matched text. */
export function secretPatternIn(text) {
  if (typeof text !== 'string' || !text) return null;
  for (const [name, re] of SECRET_PATTERNS) if (re.test(text)) return name;
  return null;
}
