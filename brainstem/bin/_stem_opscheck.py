r"""_stem_opscheck — a Python port of the panel-ops contract checks (overview b2482ee, SDK 0.1.6).

THE SOURCE OF TRUTH IS THE VENDORED JAVASCRIPT, not this file:
vendor/panel-ops-b2482ee/server/panel-ops.js (`opsCheck`), its imports
server/jsonschema.js (`validate`), server/secretscan.js (`SECRET_PATTERNS`) and
server/secret-help.js (`hasBadChar`). Since SDK 0.1.3 the server opsCheck carries
the K3/F2 base64 exemption (`base64Fields`, `paramsSchemas`), the portable regex
subset (`patternProblem`, F3) and the by-segment multiline rule (F4), so the
port has no tolerances of its own left.
Each function below names the JS function it ports. When the vendored copy
changes, this port changes with it, and stem-opsd's test 2 runs every vector in
the vendored index.json in both directions.

Matching JS semantics is the whole job, so the places where Python differs by
default are handled on purpose:
  - A string's length (minLength/maxLength) is counted in UTF-16 code units, as
    `v.length` counts it. `x-maxBytes` is counted in UTF-8 bytes, and a lone
    surrogate counts as 3 bytes, as `Buffer.byteLength` counts it.
  - Types follow JS. An integral float is an `integer` (Number.isInteger(2.0)
    is true). A bool is never a number. `const` and `enum` use `===`.
  - Schema patterns are JS regexes with no flags, held to the portable subset
    (patternProblem) and TRANSLATED token by token (translate_js_pattern):
    `$` is the end of input only (P1); \d \w \s \b and their negations are
    JS's ASCII / JS-whitespace sets (P2); `.` excludes all four JS line
    terminators (P3). The selftest pins each against Node's answers.
  - The secret patterns are ASCII-only on both sides; see secretscan.js.
  - date-time is the RFC 3339 regex alone, because V8's Date.parse accepts
    2026-02-30 (it rolls over), and so does `_epoch_ms` here.
  - hasBadChar uses Unicode general categories from Python's `unicodedata`,
    whose Unicode version may differ from Node's ICU for code points assigned
    in between (Cn). The Default_Ignorable_Code_Point set is listed below.

Findings are (path, message). A path is JSONPath-like and CAN contain a key from
the document; callers that surface a finding to anyone must sanitize the path
(stem-opsd does). Messages never contain a value.
"""

import calendar
import hashlib
import json
import os
import re
import unicodedata

VENDOR_LABEL = "panel-ops-b2482ee"
#: sha256 of vendor/panel-ops-b2482ee/SHA256SUMS. That file pins every
#: vendored file by its hash, so this one value pins them all (VENDORED.txt says which files differ from upstream).
VENDOR_SUMS_SHA256 = "cab82efc4b524d8ccea3368db25111bebb115517030e1c2c2d18e417072bb434"

OPS_SCHEMAS = {
    "ops-request": "ops-request.schema.json",
    "ops-result": "ops-result.schema.json",
    "panel-agent-message": "panel-agent-message.schema.json",
    "panel-agent-reply": "panel-agent-reply.schema.json",
    "ops-manifest": "ops-manifest.schema.json",
    "ops-lookup": "ops-lookup.schema.json",
    "ops-audit": "ops-audit.schema.json",
}
SCHEMA_DIRS = ("contract/schemas",)   # 4b7f25d exports priority.schema.json there; the sdk/ workaround is gone

OPS_AUDIT_MAX_WINDOW_MS = 48 * 60 * 60 * 1000
OPS_AUDIT_MAX_ROWS = 5000
OPS_TEXT_MAX_BYTES = 4000
OPS_DEFAULT_MAX_BYTES = 65536
OPS_MAX_BYTES_LIMIT = 16 * 1024 * 1024
INLINE_PARAMS_MAX_BYTES = 16 * 1024

SUPPORTED_KEYWORDS = ["$schema", "$id", "$ref", "title", "description", "type", "enum", "const", "required",
                      "properties", "additionalProperties", "items", "anyOf", "minimum", "maximum", "minLength",
                      "maxLength", "x-maxBytes", "x-encoding", "minItems", "maxItems", "pattern", "format"]
INLINE_KEYWORDS = [k for k in SUPPORTED_KEYWORDS if k not in ("$ref", "$schema", "$id")]

DANGEROUS_WORDS = ["delete", "remove", "destroy", "purge", "drop", "send_mail", "send-mail", "sendmail", "login",
                   "password", "settings", "setting", "mail", "email", "auth", "token", "credential", "secret",
                   "permission", "role", "revoke", "reset", "wipe", "erase", "truncate"]
_SUMMARY_WORD = re.compile(r"(?<![A-Za-z0-9])(?:%s)" % "|".join(re.escape(w) for w in DANGEROUS_WORDS),
                           re.I | re.ASCII)

# ----- secretscan.js ------------------------------------------------------------

_WS = r"[ \t\n\v\f\r]"
SECRET_PATTERNS = [
    ("age secret key", re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{20,}", re.ASCII)),
    ("private key block", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----", re.ASCII)),
    ("bearer token", re.compile(r"\bBearer" + _WS + r"+[A-Za-z0-9._~+/=-]{24,}", re.ASCII)),
    ("api key (sk-)", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}", re.ASCII)),
    ("github token", re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})", re.ASCII)),
    ("slack token", re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}", re.ASCII)),
    ("aws access key", re.compile(r"(?:AKIA|ASIA)[0-9A-Z]{16}", re.ASCII)),
    ("google api key", re.compile(r"AIza[0-9A-Za-z_-]{35}", re.ASCII)),
    ("gitlab token", re.compile(r"glpat-[A-Za-z0-9_-]{20,}", re.ASCII)),
    ("stripe live key", re.compile(r"(?:sk|rk)_live_[A-Za-z0-9]{16,}", re.ASCII)),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", re.ASCII)),
    ("npm token", re.compile(r"npm_[A-Za-z0-9]{36}", re.ASCII)),
    ("labelled secret assignment", re.compile(
        r"\b(?:api[_-]?key|secret[_-]?key|client[_-]?secret|access[_-]?token|auth[_-]?token|password|passwd)\b"
        r"[\"']?" + _WS + r"*[:=]" + _WS + r"*[\"']?[A-Za-z0-9_\-./+=]{24,}", re.I | re.ASCII)),
]


def secret_pattern_in(text):
    """secretscan.js secretPatternIn: the first matching pattern's NAME, or None."""
    if not isinstance(text, str) or not text:
        return None
    for name, rx in SECRET_PATTERNS:
        if rx.search(text):
            return name
    return None


# ----- secret-help.js hasBadChar ----------------------------------------------------

_BAD_CATEGORIES = {"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"}
#: Default_Ignorable_Code_Point (Unicode DerivedCoreProperties.txt).
DEFAULT_IGNORABLE = ((0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
                     (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164),
                     (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
                     (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF))
_ASCII_BAD = re.compile(r"[\x00-\x1f\x7f]")


def _bad_cp(ch):
    o = ord(ch)
    if unicodedata.category(ch) in _BAD_CATEGORIES:
        return True
    for a, b in DEFAULT_IGNORABLE:
        if a <= o <= b:
            return True
    return False


def has_bad_char(s, multiline=False):
    """secret-help.js hasBadChar: Cc, Cf, Cn, Co, Cs, Zl, Zp or a Default_Ignorable
    code point. `multiline` lets newline and tab through."""
    t = str(s)
    if multiline:
        t = t.replace("\t", "").replace("\n", "")
    if t.isascii():
        return bool(_ASCII_BAD.search(t))
    return any(_bad_cp(ch) for ch in t)


# ----- JS value semantics --------------------------------------------------------------

def js_truthy(v):
    """JS truthiness for a JSON value: [] and {} are TRUE, 0 and "" are false."""
    if v is None or v is False:
        return False
    if _is_num(v):
        return v != 0
    if isinstance(v, str):
        return v != ""
    return True


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _js_type(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, list):
        return "array"
    if isinstance(v, int) or (isinstance(v, float) and v.is_integer()):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    return "object"


def _is_type(v, t):
    if t == "number":
        return _is_num(v)
    if t == "integer":
        return _js_type(v) == "integer"
    return _js_type(v) == t


def _js_is_integer(v):
    return _js_type(v) == "integer"


def _js_eq(a, b):
    """`===` for JSON values: objects and arrays are never equal to a literal."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_num(a) and _is_num(b):
        return a == b
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if a is None and b is None:
        return True
    return False


def _utf16_len(s):
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def _utf8_len(s):
    return len(s.encode("utf-8", "surrogatepass"))


def _json_text(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


# ----- jsonschema.js patternProblem (F3) and the regex TRANSLATION (P1-P3) ----------

_CLASS_ESCAPE = re.compile(r"[dDwWsS]")
_PLAIN_ESCAPE = re.compile(r"[tnrfv]")
_PUNCT = re.compile(r"[!-/:-@\[-`{-~]")
_HEX2 = re.compile(r"[0-9A-Fa-f]{2}\Z")
_HEX4 = re.compile(r"[0-9A-Fa-f]{4}\Z")
_QUANT = re.compile(r"\{[0-9]+(?:,[0-9]*)?\}")


def _subset_scan(src):
    """jsonschema.js patternProblem's allow-list scanner, after its `new RegExp`
    check: the first rule `src` breaks, or None."""
    if any(ord(c) > 0xFFFF for c in src):
        return "a character outside the BMP needs the u mode (not in the portable regex subset)"
    in_class, atoms = False, []

    def close_class():
        for k in range(1, len(atoms) - 1):
            if atoms[k] == "-" and (atoms[k - 1] == "set" or atoms[k + 1] == "set"):
                return "a class range with \\d, \\w or \\s as an end (not in the portable regex subset)"
        return None

    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "\\":
            e = src[i + 1] if i + 1 < n else ""
            length, atom = 2, "char"
            if e and _CLASS_ESCAPE.match(e):
                atom = "set"
            elif e and (_PLAIN_ESCAPE.match(e) or e == "b" or (e == "B" and not in_class) or _PUNCT.match(e)):
                atom = "char"
            elif e == "x" and _HEX2.match(src[i + 2:i + 4]):
                length = 4
            elif e == "u" and src[i + 2:i + 3] == "{":
                return "a \\u{...} escape needs the u mode (not in the portable regex subset)"
            elif e == "u" and _HEX4.match(src[i + 2:i + 6]):
                if re.match(r"[dD][89a-fA-F]", src[i + 2:i + 4]):
                    return "a surrogate \\u escape (not in the portable regex subset)"
                length = 6
            elif e in ("p", "P"):
                return "a Unicode property escape \\p{...} (not in the portable regex subset)"
            elif (e and e in "123456789") or e == "k":
                return "a backreference (not in the portable regex subset)"
            elif e == "0":
                return "a \\0 escape (not in the portable regex subset)"
            elif e == "q":
                return "a v-mode \\q{...} escape (not in the portable regex subset)"
            else:
                return "the escape \\%s is not in the portable regex subset" % (
                    e if re.match(r"[A-Za-z]\Z", e or "-") else "?")
            if in_class:
                atoms.append(atom)
            i += length
            continue
        if in_class:
            if c == "]":
                in_class = False
                bad = close_class()
                if bad:
                    return bad
            elif c == "[":
                return "a [ inside a class (a v-mode nested class; escape it as \\[)"
            elif c in "-&|~" and src[i + 1:i + 2] == c:
                return "a doubled %s inside a class (a v-mode set operation; not in the portable regex subset)" % c
            else:
                atoms.append("-" if c == "-" else "char")
            i += 1
            continue
        if c == "[":
            in_class, atoms = True, []
            i += 2 if src[i + 1:i + 2] == "^" else 1
            if src[i:i + 1] == "]":
                return "an empty class [] or [^] (not in the portable regex subset)"
            continue
        if c == "(" and src[i + 1:i + 2] == "?":
            if src[i + 2:i + 3] == ":":
                i += 3
                continue
            if src.startswith("(?<=", i) or src.startswith("(?<!", i):
                return "a lookbehind (?<= or (?<! (not in the portable regex subset)"
            if src[i + 2:i + 3] == "<":
                return "a named group (?<name> (not in the portable regex subset)"
            if src[i + 2:i + 3] in ("=", "!"):
                return "a lookahead (?= or (?! (not in the portable regex subset)"
            return "an inline flag or other (? group; only (?: is in the portable regex subset"
        if c == "{":
            m = _QUANT.match(src, i)
            if not m:
                return "a { that is not a quantifier {n}, {n,} or {n,m} (escape it as \\{)"
            i = m.end()
            continue
        i += 1
    return None


#: JS's \s WITHOUT the u flag (ECMAScript WhiteSpace and LineTerminator): TAB, LF,
#: VT, FF, CR, SPACE, NBSP, U+1680, U+2000-U+200A, U+2028, U+2029, U+202F, U+205F,
#: U+3000 and U+FEFF. Python's \s (Unicode or ASCII) is a different set.
JS_SPACE = "\t\n\x0b\x0c\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
JS_WORD = "A-Za-z0-9_"
JS_DIGIT = "0-9"
_SETS = {"d": JS_DIGIT, "w": JS_WORD, "s": JS_SPACE}
#: P3: JS `.` excludes the four LineTerminators; Python's excludes only \n.
JS_DOT = "[^\n\r\u2028\u2029]"
#: P2: \b and \B over JS's ASCII \w, whatever Python's Unicode \w would say.
JS_BOUNDARY = "(?:(?<=[A-Za-z0-9_])(?![A-Za-z0-9_])|(?<![A-Za-z0-9_])(?=[A-Za-z0-9_]))"
JS_NONBOUNDARY = "(?:(?<=[A-Za-z0-9_])(?=[A-Za-z0-9_])|(?<![A-Za-z0-9_])(?![A-Za-z0-9_]))"


def translate_js_pattern(src):
    r"""A JS pattern (no flags) INSIDE the portable subset, as an equivalent
    Python pattern. A tokenizer over the subset, never a text substitution:
      P1  `$` (outside a class) -> \Z: end of input only, never before a final "\n"
      P2  \d \w \s \D \W \S -> explicit JS sets, also inside a class (a negated
          set inside a class becomes an alternation); \b \B -> ASCII boundaries;
          in a class \b is backspace
      P3  `.` -> any character but \n \r U+2028 U+2029
    Raises ValueError for a pattern outside the subset (patternProblem)."""
    why = _subset_scan(src)
    if why:
        raise ValueError(why)
    out, i, n = [], 0, len(src)

    def escape_atom(j, in_class):
        """(text for a positive atom or None, negated-set class or None, length)."""
        e = src[j + 1]
        if e in "dws":
            return (_SETS[e] if in_class else "[%s]" % _SETS[e]), None, 2
        if e in "DWS":
            neg = "[^%s]" % _SETS[e.lower()]
            return (None, neg, 2) if in_class else (neg, None, 2)
        if e == "b":
            return ("\\x08" if in_class else JS_BOUNDARY), None, 2
        if e == "B":
            return JS_NONBOUNDARY, None, 2
        if e == "x":
            return src[j:j + 4], None, 4
        if e == "u":
            return src[j:j + 6], None, 6
        if e in "tnrfv":
            return "\\" + e, None, 2
        return "\\" + e, None, 2        # escaped punctuation: a literal

    while i < n:
        c = src[i]
        if c == "\\":
            text, _neg, length = escape_atom(i, False)
            out.append(text)
            i += length
            if src[i - 1] in "bB" and length == 2:
                _no_quantifier(src, i)
            continue
        if c == "[":
            j = i + 1
            negated = src[j:j + 1] == "^"
            if negated:
                j += 1
            pos, negs = [], []
            while src[j] != "]":
                if src[j] == "\\":
                    text, neg, length = escape_atom(j, True)
                    if neg:
                        negs.append(neg)
                    else:
                        pos.append(text)
                    j += length
                    continue
                pos.append(src[j])
                j += 1
            body = "".join(pos)
            if not negs:
                out.append("[%s%s]" % ("^" if negated else "", body))
            else:
                union = "(?:%s)" % "|".join((["[%s]" % body] if body else []) + negs)
                out.append("(?:(?!%s)(?s:.))" % union if negated else union)
            i = j + 1
            continue
        if c in "*+?" or c == "{":
            # A quantifier, optionally made lazy by one `?`. Anything quantifying
            # it again is a JS SyntaxError ("Nothing to repeat"), including the
            # possessive `*+` Python 3.11+ would accept.
            m = _QUANT.match(src, i) if c == "{" else None
            length = m.end() - i if m else 1
            out.append(src[i:i + length])
            i += length
            if src[i:i + 1] == "?":
                out.append("?")
                i += 1
            _no_quantifier(src, i)
            continue
        if c == ".":
            out.append(JS_DOT)
        elif c == "$":
            out.append("\\Z")
        else:
            out.append(c)
        i += 1
        if c in "^$":
            _no_quantifier(src, i)
    return "".join(out)


def _no_quantifier(src, i):
    """JS (no u flag) cannot quantify ^ $ \\b \\B or a quantifier ("Nothing to
    repeat"); the translations, and Python's possessive quantifiers, would let
    one follow, so refuse here."""
    if src[i:i + 1] in ("*", "+", "?") or _QUANT.match(src, i):
        raise ValueError("not a valid regular expression")


def pattern_problem(src):
    """jsonschema.js patternProblem: the first rule `src` breaks, or None.
    `new RegExp(src)` validity is judged by compiling the translation."""
    if not isinstance(src, str):
        return "a pattern is a string"
    why = _subset_scan(src)
    if why:
        return why
    try:
        re.compile(translate_js_pattern(src))
    except (re.error, ValueError, IndexError):
        return "not a valid regular expression"
    return None


_RE_CACHE = {}


def js_regex(pattern, translate=True):
    """`new RegExp(pattern)` as a compiled Python regex, through the translation.
    `translate=False` is the selftest's control: the raw pattern, read by Python
    the way it reads its own syntax, which is what P1-P3 say differs."""
    if not translate:
        return re.compile(pattern)
    rx = _RE_CACHE.get(pattern)
    if rx is None:
        rx = re.compile(translate_js_pattern(pattern))
        _RE_CACHE[pattern] = rx
    return rx


_RFC3339 = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d+)?"
                      r"(Z|[+-]([01]\d|2[0-3]):[0-5]\d)\Z", re.ASCII)


def is_date_time(v):
    """jsonschema.js isDateTime (V8's Date.parse accepts every string this regex does)."""
    return isinstance(v, str) and bool(_RFC3339.match(v))


def epoch_ms(v):
    """Date.parse for an RFC 3339 string: day overflow rolls over as in V8, and a
    fraction is truncated to milliseconds."""
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.(\d+))?(Z|([+-])(\d\d):(\d\d))$", v)
    y, mo, d, hh, mi, ss = (int(m.group(i)) for i in range(1, 7))
    ms = int((m.group(7) or "0")[:3].ljust(3, "0"))
    base = calendar.timegm((y, mo, 1, hh, mi, ss, 0, 0, 0)) + (d - 1) * 86400
    off = 0
    if m.group(8) != "Z":
        off = (int(m.group(10)) * 60 + int(m.group(11))) * 60 * (1 if m.group(9) == "+" else -1)
    return (base - off) * 1000 + ms


# ----- the vendored schemas ------------------------------------------------------------

class VendorError(Exception):
    pass


class Vendor(object):
    """The vendored artifacts, hash-checked: SHA256SUMS against VENDOR_SUMS_SHA256,
    then every file this process reads against its line."""

    def __init__(self, root, sums_sha256=None):
        self.root = root
        expected = VENDOR_SUMS_SHA256 if sums_sha256 is None else sums_sha256
        try:
            with open(os.path.join(root, "SHA256SUMS"), "rb") as f:
                raw = f.read()
        except OSError as e:
            raise VendorError("vendored SHA256SUMS unreadable (%s)" % e.__class__.__name__)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise VendorError("vendored SHA256SUMS hash is not the recorded one")
        self.sums = {}
        for line in raw.decode("utf-8").splitlines():
            h, name = line.split(None, 1)
            self.sums[name.strip()] = h
        self.schemas = {}

    def read(self, rel):
        want = self.sums.get(rel)
        if want is None:
            raise VendorError("%s is not in the vendored SHA256SUMS" % rel)
        try:
            with open(os.path.join(self.root, rel), "rb") as f:
                raw = f.read()
        except OSError as e:
            raise VendorError("%s unreadable (%s)" % (rel, e.__class__.__name__))
        if hashlib.sha256(raw).hexdigest() != want:
            raise VendorError("%s differs from its vendored hash" % rel)
        return raw

    def verify_all(self):
        """Every listed file matches (the selftest's check; the broker reads only schemas)."""
        for rel in sorted(self.sums):
            self.read(rel)
        return len(self.sums)

    def load_schema(self, name):
        name = schema_file(name)
        s = self.schemas.get(name)
        if s is None:
            for d in SCHEMA_DIRS:
                rel = "%s/%s" % (d, name)
                if rel in self.sums:
                    s = json.loads(self.read(rel).decode("utf-8"))
                    break
            else:
                raise VendorError("schema %s is not vendored" % name)
            self.schemas[name] = s
        return s

    def load_all_schemas(self):
        for name in OPS_SCHEMAS.values():
            self.load_schema(name)
        self.load_schema("priority.schema.json")


URN_PREFIX = "urn:panel-ops:contract:1:"


def schema_file(ref):
    """jsonschema.js schemaFile: a contract $ref -> its schema file. `urn:panel-ops:contract:1:<name>`
    (the $id/$ref form since SDK 0.1.5) names <name>.schema.json; anything else is a file name."""
    ref = str(ref)
    return ref[len(URN_PREFIX):] + ".schema.json" if ref.startswith(URN_PREFIX) else ref


# ----- jsonschema.js validate ----------------------------------------------------------

BASE64 = re.compile(r"^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?\Z", re.ASCII)


def validate(vendor, schema, value, at="$"):
    """jsonschema.js validate: a list of (path, message); empty means valid."""
    errs = []

    def walk(s, v, p):
        if js_truthy(s.get("$ref")):
            return walk(vendor.load_schema(s["$ref"]), v, p)
        if js_truthy(s.get("anyOf")):
            tries = [validate(vendor, vendor.load_schema(b["$ref"]) if isinstance(b, dict) and b.get("$ref") else b,
                              v, p) for b in s["anyOf"]]
            if not any(len(t) == 0 for t in tries):
                errs.extend(tries[0])
            return
        if "const" in s and not _js_eq(v, s["const"]):
            errs.append((p, "must be %s" % json.dumps(s["const"])))
        if isinstance(s.get("enum"), list) and not any(_js_eq(v, e) for e in s["enum"]):
            errs.append((p, "must be one of the enum"))
        if js_truthy(s.get("type")):
            ts = s["type"] if isinstance(s["type"], list) else [s["type"]]
            if not any(_is_type(v, t) for t in ts):
                errs.append((p, "must be %s" % " or ".join(str(t) for t in ts)))
                return
        if isinstance(v, str):
            n = None
            if js_truthy(s.get("minLength")) and (n := _utf16_len(v)) < s["minLength"]:
                errs.append((p, "shorter than %s" % s["minLength"]))
            if js_truthy(s.get("maxLength")) and (n if n is not None else _utf16_len(v)) > s["maxLength"]:
                errs.append((p, "longer than %s" % s["maxLength"]))
            if "x-maxBytes" in s and _utf8_len(v) > s["x-maxBytes"]:
                errs.append((p, "longer than %s bytes (UTF-8)" % s["x-maxBytes"]))
            if s.get("format") == "date-time" and not is_date_time(v):
                errs.append((p, "not a date-time (RFC 3339)"))
            if js_truthy(s.get("pattern")):
                try:
                    rx = js_regex(s["pattern"])
                except (ValueError, re.error):
                    rx = None       # JS would compile a non-portable pattern; the port cannot read it alike
                if rx is None or not rx.search(v):
                    errs.append((p, "must match the pattern"))
            if "x-encoding" in s and not (s["x-encoding"] == "base64" and BASE64.match(v)):
                errs.append((p, "not base64"))
        if _is_num(v) and "minimum" in s and v < s["minimum"]:
            errs.append((p, "below %s" % s["minimum"]))
        if _is_num(v) and "maximum" in s and v > s["maximum"]:
            errs.append((p, "above %s" % s["maximum"]))
        if isinstance(v, list) and "minItems" in s and len(v) < s["minItems"]:
            errs.append((p, "fewer than %s items" % s["minItems"]))
        if isinstance(v, list) and "maxItems" in s and len(v) > s["maxItems"]:
            errs.append((p, "more than %s items" % s["maxItems"]))
        if isinstance(v, list) and js_truthy(s.get("items")):
            for i, x in enumerate(v):
                walk(s["items"], x, "%s[%d]" % (p, i))
        if isinstance(v, dict):
            props = s.get("properties") or {}
            for k in s.get("required") or []:
                if k not in v:
                    errs.append(("%s.%s" % (p, k), "is required"))
            if s.get("additionalProperties") is False:
                for k in v:
                    if k not in props:
                        errs.append(("%s.%s" % (p, k), "is not allowed here"))
            ap = s.get("additionalProperties")
            if isinstance(ap, dict):
                for k, x in v.items():
                    if k not in props:
                        walk(ap, x, "%s.%s" % (p, k))
            for k, sub in props.items():
                if k in v:
                    walk(sub, v[k], "%s.%s" % (p, k))

    walk(schema, value, at)
    return errs


# ----- panel-ops.js ---------------------------------------------------------------------

def dangerous_word(value, field="id"):
    """panel-ops.js dangerousWord."""
    if not isinstance(value, str):
        return None
    if field == "id":
        low = value.lower()
        for w in DANGEROUS_WORDS:
            if w in low:
                return w
        return None
    m = _SUMMARY_WORD.search(value)
    return m.group(0).lower() if m else None


def apply_actor_label(doc, actor):
    """panel-ops.js applyActorLabel: a copy with `from` (and an object priority's
    asserted_by) set to the actor."""
    out = dict(doc)
    out["from"] = actor
    if isinstance(doc.get("priority"), dict):
        out["priority"] = dict(doc["priority"], asserted_by=actor)
    return out


def multiline_allowed(kind, segs):
    """panel-ops.js multilineAllowed (F4): by path SEGMENT, never by printed path.
    A message or reply allows newline and tab in `text` exactly; a request
    under its top-level `params` key, at any depth below it."""
    if kind in ("panel-agent-message", "panel-agent-reply"):
        return segs == ("text",)
    if kind == "ops-request":
        return len(segs) > 1 and segs[0] == "params"
    return False


def text_findings(doc, kind, exempt=frozenset()):
    """panel-ops.js textFindings. `exempt` holds segment tuples (segmentsKey):
    the strings base64Fields placed skip both scans (K3); nothing else does.
    A tuple keeps index 0 (int) distinct from key "0" (str), as JSON.stringify does."""
    out = []

    def visit(v, p, segs, depth):
        if depth > 32:
            out.append((p, "nested too deeply"))
            return
        if isinstance(v, str):
            if segs in exempt:
                return
            hit = secret_pattern_in(v)
            if hit:
                out.append((p, "looks like it contains a secret (%s); refused" % hit))
            if has_bad_char(v, multiline_allowed(kind, segs)):
                out.append((p, "contains a control character or an invisible character"))
        elif isinstance(v, list):
            for i, x in enumerate(v):
                visit(x, "%s[%d]" % (p, i), segs + (i,), depth + 1)
        elif isinstance(v, dict):
            for k, x in v.items():
                hit = secret_pattern_in(k)
                if hit:
                    out.append((p, "a key looks like it contains a secret (%s); refused" % hit))
                elif has_bad_char(k):
                    out.append((p, "a key contains a control character or an invisible character"))
                else:
                    visit(x, "%s.%s" % (p, k), segs + (k,), depth + 1)

    visit(doc, "$", (), 0)
    return out


def is_base64_node(s):
    """panel-ops.js isBase64Node: x-encoding base64, type exactly string, an integer maxLength >= 0."""
    t = s.get("type")
    types = [] if t is None else (t if isinstance(t, list) else [t])
    return (s.get("x-encoding") == "base64" and ",".join(str(x) for x in types) == "string"
            and _js_is_integer(s.get("maxLength")) and s["maxLength"] >= 0)


def base64_fields(schema, value):
    """panel-ops.js base64Fields (F2): the strings in a request's `params` under a
    BOUNDED base64 node of the capability's params schema, as dicts {path, segs,
    node, value}. Only properties and items are followed; never an anyOf."""
    out = []

    def walk(s, v, p, segs, depth):
        if not isinstance(s, dict) or depth > 8:
            return
        if is_base64_node(s) and isinstance(v, str):
            out.append({"path": p, "segs": segs, "node": s, "value": v})
            return
        if isinstance(v, dict) and isinstance(s.get("properties"), dict):
            for k, sub in s["properties"].items():
                if k in v:
                    walk(sub, v[k], "%s.%s" % (p, k), segs + (k,), depth + 1)
        if isinstance(v, list) and js_truthy(s.get("items")):
            for i, x in enumerate(v):
                walk(s["items"], x, "%s[%d]" % (p, i), segs + (i,), depth + 1)

    walk(schema, value, "$.params", ("params",), 0)
    return out


def resolved_params(params_schemas, cap_id):
    """panel-ops.js resolvedParams: a capability's RESOLVED params schema (inline,
    or the loaded content of its params file), or None."""
    if not params_schemas or not isinstance(cap_id, str):
        return None
    s = params_schemas.get(cap_id)
    return s if isinstance(s, dict) else None


def request_base64_fields(doc, params_schemas):
    schema = resolved_params(params_schemas, doc.get("capability") if isinstance(doc, dict) else None)
    if schema is None or not isinstance(doc.get("params"), dict):     # `{}` is truthy in JS
        return []
    return base64_fields(schema, doc["params"])


def _type_list(x):
    t = x.get("type")
    if t is None:
        return []
    return t if isinstance(t, list) else [t]


def bounds_problems(x, p):
    """panel-ops.js boundsProblems (S1, K3)."""
    out = []
    closed = "enum" in x or "const" in x
    types = _type_list(x)
    if not types and not closed and not isinstance(x.get("anyOf"), list):
        out.append(("%s.type" % p, "must name a type (or an enum, const or anyOf): params are bounded"))
    if "x-encoding" in x:
        if x["x-encoding"] != "base64":
            out.append(("%s.x-encoding" % p, "the only x-encoding is base64"))
        if len(types) != 1 or types[0] != "string" or closed:
            out.append(("%s.type" % p, "x-encoding base64 is only on a plain string"))
    if closed:
        return out
    if "string" in types and "maxLength" not in x:
        out.append(("%s.maxLength" % p, "a string needs maxLength: params are bounded"))
    if "array" in types and "maxItems" not in x:
        out.append(("%s.maxItems" % p, "an array needs maxItems: params are bounded"))
    if ("number" in types or "integer" in types) and ("minimum" not in x or "maximum" not in x):
        out.append(("%s.maximum" % p, "a number needs minimum and maximum: params are bounded"))
    return out


def params_schema_problems(s, where):
    """panel-ops.js paramsSchemaProblems."""
    out = []
    if _utf8_len(_json_text(s)) > INLINE_PARAMS_MAX_BYTES:
        return [(where, "inline params schema is over 16 KB")]

    def walk(x, p, depth):
        if not isinstance(x, dict):
            out.append((p, "must be a schema object"))
            return
        if depth > 8:
            out.append((p, "nested too deeply"))
            return
        for k in x:
            if k not in INLINE_KEYWORDS:
                out.append(("%s.%s" % (p, k), "not in the contract schema subset"))
        props = x.get("properties")
        is_object = "object" in _type_list(x) or js_truthy(props)
        if is_object and x.get("additionalProperties", None) is not False:
            out.append(("%s.additionalProperties" % p, "must be false: params are closed"))
        if "pattern" in x:
            # F3: valid, and inside the portable regex subset (patternProblem)
            why = pattern_problem(x["pattern"])
            if why:
                out.append(("%s.pattern" % p, why))
        out.extend(bounds_problems(x, p))
        for k, sub in _js_entries(props):
            walk(sub, "%s.properties.%s" % (p, k), depth + 1)
        if "items" in x:
            walk(x["items"], "%s.items" % p, depth + 1)
        if isinstance(x.get("anyOf"), list):
            for i, b in enumerate(x["anyOf"]):
                walk(b, "%s.anyOf[%d]" % (p, i), depth + 1)
        ap = x.get("additionalProperties")
        if isinstance(ap, (dict, list)) or (js_truthy(ap) and not isinstance(ap, (bool, int, float, str))):
            walk(ap, "%s.additionalProperties" % p, depth + 1)   # `[]` is a truthy object in JS

    if not (isinstance(s, dict) and s.get("type") == "object"):
        out.append(("%s.type" % where, "an inline params schema must be type object"))
    walk(s, where, 0)
    return out


def _js_entries(v):
    """Object.entries(v) for a truthy object: a dict's items, or an array's
    (index-as-string, value) pairs, as `x.properties && typeof === 'object'` sees them."""
    if isinstance(v, dict):
        return list(v.items())
    if isinstance(v, list):
        return [(str(i), x) for i, x in enumerate(v)]
    return []


def capability_max_bytes(c):
    """panel-ops.js capabilityMaxBytes: max_bytes when it is a valid integer, else 64 KiB."""
    mb = c.get("max_bytes") if isinstance(c, dict) else None
    if _js_is_integer(mb) and 1 <= mb <= OPS_MAX_BYTES_LIMIT:
        return int(mb)
    return OPS_DEFAULT_MAX_BYTES


def base64_cap_problems(s, max_bytes, where):
    """panel-ops.js base64CapProblems (K3)."""
    out = []

    def walk(x, p, depth):
        if not isinstance(x, dict) or depth > 8:
            return
        if x.get("x-encoding") == "base64" and _js_is_integer(x.get("maxLength")) and x["maxLength"] > max_bytes:
            out.append(("%s.maxLength" % p, "a base64 maxLength over the capability's max_bytes"))
        for k, sub in _js_entries(x.get("properties")):
            walk(sub, "%s.properties.%s" % (p, k), depth + 1)
        if "items" in x:
            walk(x["items"], "%s.items" % p, depth + 1)
        if isinstance(x.get("anyOf"), list):
            for i, b in enumerate(x["anyOf"]):
                walk(b, "%s.anyOf[%d]" % (p, i), depth + 1)

    walk(s, where, 0)
    return out


def exclusion_findings(caps, where):
    """panel-ops.js exclusionFindings (A5, P3)."""
    out = []
    if not isinstance(caps, list):
        return out
    for i, c in enumerate(caps):
        if not isinstance(c, dict):
            continue
        w = "%s[%d]" % (where, i)
        if c.get("effect") == "dangerous":
            out.append(("%s.effect" % w, "no dangerous capability exists in v1 (A5)"))
        if dangerous_word(c.get("id"), "id"):
            out.append(("%s.id" % w, "names an excluded word (P3)"))
        if dangerous_word(c.get("summary"), "summary"):
            out.append(("%s.summary" % w, "names an excluded word (P3)"))
    return out


def manifest_rules(doc, out):
    seen = set()
    for i, c in enumerate(doc["capabilities"]):
        w = "$.capabilities[%d]" % i
        if c["id"] in seen:
            out.append(("%s.id" % w, "duplicate capability id"))
        seen.add(c["id"])
        # 0.1.4: the served schema is inline, always (the schema refuses a file
        # name, and these rules run only once it has passed), so it is the one checked.
        out.extend(params_schema_problems(c["params"], "%s.params" % w))
        out.extend(base64_cap_problems(c["params"], capability_max_bytes(c), "%s.params" % w))


def result_rules(r, out):
    st = r.get("status")
    if st != "not_seen" and "capability" not in r:
        out.append(("$.capability", "is required (except with status not_seen)"))
    if st == "refused" and "reason" not in r:
        out.append(("$.reason", "is required with status refused"))
    if st in ("ok", "dry_run", "not_seen") and "reason" in r:
        out.append(("$.reason", "is not allowed with status %s" % st))
    if st == "refused" and r.get("reason") in ("rate_limited", "disabled"):
        out.append(("$.reason", "has its own status"))
    if st in ("rate_limited", "disabled") and "reason" in r and r["reason"] != st:
        out.append(("$.reason", "with status %s the reason, if any, is %s" % (st, st)))
    if "ids" in r and st != "ok":
        out.append(("$.ids", "only with status ok"))
    if st == "not_seen" and "replayed" in r:
        out.append(("$.replayed", "a request never seen has nothing to replay"))


def audit_rules(d, out):
    """panel-ops.js auditRules (4b7f25d): since <= until, a window of at most 48 h,
    every row's `at` inside it, rows in ascending seq order (each seq once).
    Never ordered by `at`: a coalesced row carries an earlier `at` than rows
    written before it."""
    since, until = epoch_ms(d["since"]), epoch_ms(d["until"])
    if since > until:
        out.append(("$.until", "is before since"))
    elif until - since > OPS_AUDIT_MAX_WINDOW_MS:
        out.append(("$.until", "the window is over 48 hours"))
    prev = 0
    for i, r in enumerate(d["rows"]):
        t = epoch_ms(r["at"])
        if t < since or t > until:
            out.append(("$.rows[%d].at" % i, "outside the window"))
        if r["seq"] <= prev:
            out.append(("$.rows[%d].seq" % i, "rows are in ascending seq order"))
        prev = r["seq"]


def ops_check(vendor, kind, doc, params_schemas=None):
    """panel-ops.js opsCheck(kind, doc, {paramsSchemas}): findings as (path,
    message). The text and character findings (and a manifest's exclusions)
    lead, then the schema, then the rules a schema cannot say. `params_schemas`
    maps a capability id to its RESOLVED params schema; a request's strings
    under a bounded base64 node of it skip the text scans and are checked
    against that node instead (K3, F2). With none, the scans stay strict."""
    files = request_base64_fields(doc, params_schemas) if kind == "ops-request" else []
    out = list(text_findings(doc, kind, frozenset(f["segs"] for f in files)))
    for f in files:
        out.extend(validate(vendor, f["node"], f["value"], f["path"]))
    if kind == "ops-manifest":
        out.extend(exclusion_findings(doc.get("capabilities") if isinstance(doc, dict) else None, "$.capabilities"))
    out.extend(validate(vendor, vendor.load_schema(OPS_SCHEMAS[kind]), doc))
    if out:
        return out
    if kind == "ops-manifest":
        manifest_rules(doc, out)
    if kind == "ops-result":
        result_rules(doc, out)
    if kind == "ops-audit":
        audit_rules(doc, out)
    return out


#: A served capability whose `params` is a string: a 0.1.3 guard serving its
#: params FILE NAME. From SDK 0.1.4 the served manifest carries the schema
#: inline, always, and the vendored schema refuses a string; this names that
#: refusal instead of leaving it to read as a generic schema error (a reviewer's
#: condition on vendoring 0.1.4).
PARAMS_FILE_NAME = "params_file_name"
_PARAMS_FILE_RE = re.compile(r"[A-Za-z0-9._-]{1,100}\.schema\.json")


def served_params_problem(cap):
    """A plain-language reason when a served capability's `params` is a string,
    else None. The string is quoted only when it has the file-name shape, so a
    log line never carries arbitrary panel text."""
    if not isinstance(cap, dict) or not isinstance(cap.get("params"), str):
        return None
    p = cap["params"]
    what = repr(p) if _PARAMS_FILE_RE.fullmatch(p) else "a %d-character string" % len(p)
    return ("%s: params is a file name (%s), the panel-ops 0.1.3 form. A served "
            "manifest must carry the params schema inline from SDK 0.1.4; the "
            "panel's guard needs upgrading. Refused, nothing sent."
            % (PARAMS_FILE_NAME, what))


def usable_capabilities(vendor, panel, caps):
    """panel-ops.js usableOps, for a served manifest: each entry checked as a
    one-capability manifest; a bad or duplicate entry is dropped (and counted).
    Returns (kept, dropped, file_named): an entry whose params is a file name
    is NOT counted in `dropped` but listed in `file_named` {id: reason}, so it
    can be refused by name rather than as an unknown capability."""
    kept, seen, dropped, file_named = {}, set(), 0, {}
    if not isinstance(caps, list):
        return kept, 1, file_named
    for c in caps:
        why = served_params_problem(c)
        if why is not None:
            cid = c.get("id")
            if isinstance(cid, str) and cid not in seen:
                file_named[cid] = why
            else:
                dropped += 1
            continue
        errs = ops_check(vendor, "ops-manifest", {"schema": "ops-manifest/1", "panel": panel, "capabilities": [c]})
        if errs or c["id"] in seen:
            dropped += 1
            continue
        seen.add(c["id"])
        kept[c["id"]] = c
    return kept, dropped, file_named
