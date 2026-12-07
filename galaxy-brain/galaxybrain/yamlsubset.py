"""A tiny, strict YAML *subset* loader — enough for `.fabric.yml`, and no more.

The repo is stdlib-only (CONTRACT §0.1), so PyYAML is off the table; and a project file is a
small, fixed shape. This parses exactly the constructs that shape needs and REFUSES everything
else with a line-numbered error rather than guessing — an unsupported construct that parsed
"close enough" is how a config silently means something other than it says.

Supported:
  * one document, an optional leading `---` and trailing `...`
  * block mappings            key: value
  * block sequences           - item
  * nesting by SPACE indent (tabs are an error, as in real YAML)
  * `#` comments to end of line, outside quotes and flow
  * flow collections          [a, b]   {k: v}
  * scalars: int, float, true/false, null/~, and strings (plain, 'single', "double")

Refused, by name: tab indentation, block scalars (`|`, `>`), anchors/aliases/tags (`&`, `*`,
`!`), explicit keys (`?`), and multiple documents. `load` returns the parsed value, or raises
`YamlError`.
"""
from __future__ import annotations

import re


class YamlError(Exception):
    """A subset-YAML document could not be parsed. Carries a line number where it can."""


_TRUE = {"true", "True", "TRUE"}
_FALSE = {"false", "False", "FALSE"}
_NULL = {"null", "Null", "NULL", "~", ""}


def load(text):
    """Parse `text` as subset-YAML. Returns the value (dict/list/scalar) or None for empty."""
    lines = _logical_lines(text)
    if not lines:
        return None
    # A single-line top-level flow value (e.g. compact JSON) is a value, not a block.
    if len(lines) == 1 and lines[0][1][:1] in ("{", "["):
        return _parse_flow(lines[0][1], lines[0][2])
    value, i = _parse_node(lines, 0, lines[0][0])
    if i != len(lines):
        raise YamlError("line %d: unexpected content %r" % (lines[i][2], lines[i][1]))
    return value


def _logical_lines(text):
    """`[(indent, content, lineno)]` with comments and blank lines removed."""
    out = []
    seen_body = False
    for lineno, raw in enumerate(text.splitlines(), 1):
        marker = raw.strip()
        if marker in ("---", "..."):
            # A LEADING `---` opens the one document this subset supports; a `---` after any
            # content opens a SECOND one, which the module docstring refuses by name. It was
            # not refused: the separator was skipped and both documents' keys merged into one
            # mapping, so `a: 1 / --- / b: 2` became `{"a": 1, "b": 2}` and a second
            # `sessions:` block would silently win. Merging documents is precisely "parsed
            # close enough", which is the failure this parser exists to make impossible.
            if marker == "---" and seen_body:
                raise YamlError(
                    "line %d: multiple documents are not supported (a second `---`). This "
                    "file is one document; split it into separate files instead." % lineno)
            continue
        content = _strip_comment(raw)
        if not content.strip():
            continue
        # Measure ALL leading whitespace, then reject tabs in it. Measuring only SPACES made
        # this check unreachable: `indent` counted leading spaces, so `content[:indent]` was
        # by construction all spaces and could never contain a tab. Proved by enumeration over
        # every leading-whitespace shape — 0 of 15 fired. The effect was the exact silent
        # misparse this module exists to prevent: `a:\n\tb: 1` parsed as
        # `{"a": None, "\tb": 1}` — nesting flattened, parent key nulled, no error.
        lead = content[:len(content) - len(content.lstrip(" \t"))]
        if "\t" in lead:
            raise YamlError("line %d: tab in indentation (use spaces)" % lineno)
        indent = len(lead)
        body = content[indent:].rstrip()
        seen_body = True
        _refuse_unsupported(body, lineno)
        out.append((indent, body, lineno))
    return out


def _strip_comment(line):
    """Drop a `#` comment, respecting quotes and flow brackets. A `#` is a comment only at the
    start of a token (start of line, or preceded by whitespace) and outside any quote/bracket."""
    out = []
    quote = None
    depth = 0
    prev_space = True
    for ch in line:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            prev_space = False
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            prev_space = False
            continue
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth = max(0, depth - 1)
        if ch == "#" and prev_space and depth == 0:
            break
        out.append(ch)
        prev_space = ch in (" ", "\t")
    return "".join(out)


#: `key: |`, `key: >`, and the chomping/indent variants (`|-`, `>+`, `|2`). A block scalar is
#: written as a mapping VALUE, so checking only whether the LINE starts with `|` or `>` could
#: never fire for the form anyone actually types — the same unreachable-guard shape as the tab
#: check and for the same reason: the test was written against a position the construct does
#: not occupy. Before this, `prompt: |` + an indented body reported `unexpected indent`, which
#: points at the body and blames the user for indentation that is perfectly correct YAML.
_BLOCK_SCALAR_VALUE = re.compile(r"^[^:#]+:\s*[|>][-+0-9]*\s*$")


def _refuse_unsupported(body, lineno):
    if body[:1] in ("|", ">") or _BLOCK_SCALAR_VALUE.match(body):
        raise YamlError("line %d: block scalars (| >) are not supported" % lineno)
    if body[:1] in ("&", "*", "!") or body[:2] == "? ":
        raise YamlError("line %d: anchors/aliases/tags/explicit-keys are not supported"
                        % lineno)


def _parse_node(lines, i, indent):
    body = lines[i][1]
    if body == "-" or body.startswith("- "):
        return _parse_sequence(lines, i, indent)
    return _parse_mapping(lines, i, indent)


def _parse_mapping(lines, i, indent):
    result = {}
    while i < len(lines):
        cur_indent, body, lineno = lines[i]
        if cur_indent < indent:
            break
        if cur_indent > indent:
            raise YamlError("line %d: unexpected indent" % lineno)
        if body == "-" or body.startswith("- "):
            raise YamlError("line %d: a sequence item where a mapping key was expected" % lineno)
        key_part, sep, rest = _split_key(body, lineno)
        key = _scalar(key_part, lineno)
        rest = rest.strip()
        if rest:
            result[key] = _parse_flow(rest, lineno)
            i += 1
        else:
            i += 1
            if i < len(lines) and lines[i][0] > indent:
                result[key], i = _parse_node(lines, i, lines[i][0])
            else:
                result[key] = None
    return result, i


def _parse_sequence(lines, i, indent):
    result = []
    while i < len(lines):
        cur_indent, body, lineno = lines[i]
        if cur_indent < indent:
            break
        if cur_indent > indent:
            raise YamlError("line %d: unexpected indent in sequence" % lineno)
        if not (body == "-" or body.startswith("- ")):
            break
        after = body[1:].lstrip(" ")
        if not after:
            i += 1
            if i < len(lines) and lines[i][0] > indent:
                value, i = _parse_node(lines, i, lines[i][0])
            else:
                value = None
            result.append(value)
        elif _is_mapping_start(after, lineno):
            # `- key: value` — a mapping item whose keys align at the column where `after` began.
            item_col = indent + (len(body) - len(after))
            lines[i] = (item_col, after, lineno)
            value, i = _parse_mapping(lines, i, item_col)
            result.append(value)
        else:
            result.append(_parse_flow(after, lineno))
            i += 1
    return result, i


def _is_mapping_start(after, lineno):
    """True if `after` (the text past a `- `) begins a `key: ...` mapping rather than a scalar
    or a flow collection."""
    if after[:1] in ("[", "{", '"', "'"):
        return False
    key_part, sep, _rest = _split_key(after, lineno, soft=True)
    return bool(sep) and bool(key_part.strip())


def _split_key(body, lineno, soft=False):
    """Split `key: rest` on the first top-level `:` that is followed by a space or ends the
    line. Returns `(key, sep, rest)`; `sep` is "" when there is no such colon."""
    quote = None
    depth = 0
    for idx, ch in enumerate(body):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            continue
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth = max(0, depth - 1)
        elif ch == ":" and depth == 0:
            nxt = body[idx + 1:idx + 2]
            if nxt in ("", " "):
                return body[:idx], ":", body[idx + 1:]
    if soft:
        return body, "", ""
    raise YamlError("line %d: expected `key: value`, got %r" % (lineno, body))


# ----- flow (inline) values --------------------------------------------------

def _parse_flow(text, lineno):
    parser = _Flow(text, lineno)
    value = parser.value()
    parser.skip_ws()
    if not parser.at_end():
        raise YamlError("line %d: trailing characters after value: %r"
                        % (lineno, text[parser.pos:]))
    return value


class _Flow(object):
    def __init__(self, text, lineno):
        self.text = text
        self.pos = 0
        self.lineno = lineno

    def at_end(self):
        return self.pos >= len(self.text)

    def peek(self):
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def skip_ws(self):
        while self.pos < len(self.text) and self.text[self.pos] in " \t":
            self.pos += 1

    def value(self):
        self.skip_ws()
        ch = self.peek()
        if ch in ("&", "*", "!"):
            raise YamlError("line %d: anchors/aliases/tags (& * !) are not supported"
                            % self.lineno)
        if ch == "[":
            return self._seq()
        if ch == "{":
            return self._map()
        if ch in ("'", '"'):
            return self._quoted()
        return self._plain(stops=",]}")

    def _seq(self):
        self.pos += 1  # [
        out = []
        self.skip_ws()
        if self.peek() == "]":
            self.pos += 1
            return out
        while True:
            out.append(self.value())
            self.skip_ws()
            ch = self.peek()
            if ch == ",":
                self.pos += 1
                continue
            if ch == "]":
                self.pos += 1
                return out
            raise YamlError("line %d: expected ',' or ']' in flow sequence" % self.lineno)

    def _map(self):
        self.pos += 1  # {
        out = {}
        self.skip_ws()
        if self.peek() == "}":
            self.pos += 1
            return out
        while True:
            self.skip_ws()
            key = self._quoted() if self.peek() in ("'", '"') else self._plain(stops=":,}")
            self.skip_ws()
            if self.peek() != ":":
                raise YamlError("line %d: expected ':' in flow mapping" % self.lineno)
            self.pos += 1
            out[key if isinstance(key, str) else str(key)] = self.value()
            self.skip_ws()
            ch = self.peek()
            if ch == ",":
                self.pos += 1
                continue
            if ch == "}":
                self.pos += 1
                return out
            raise YamlError("line %d: expected ',' or '}' in flow mapping" % self.lineno)

    def _quoted(self):
        q = self.text[self.pos]
        self.pos += 1
        out = []
        while self.pos < len(self.text):
            ch = self.text[self.pos]
            if ch == "\\" and q == '"' and self.pos + 1 < len(self.text):
                nxt = self.text[self.pos + 1]
                out.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\"}.get(nxt, nxt))
                self.pos += 2
                continue
            if ch == q:
                self.pos += 1
                return "".join(out)
            out.append(ch)
            self.pos += 1
        raise YamlError("line %d: unterminated quoted string" % self.lineno)

    def _plain(self, stops):
        start = self.pos
        depth = 0
        while self.pos < len(self.text):
            ch = self.text[self.pos]
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                if depth == 0 and ch in stops:
                    break
                depth = max(0, depth - 1)
            elif depth == 0 and ch in stops:
                break
            self.pos += 1
        return _scalar(self.text[start:self.pos].strip(), self.lineno)


def _scalar(token, lineno):
    """A plain token to a Python scalar: int, float, bool, None, or str."""
    if token in _TRUE:
        return True
    if token in _FALSE:
        return False
    if token in _NULL:
        return None
    try:
        return int(token)
    except ValueError:
        pass
    try:
        return float(token)
    except ValueError:
        pass
    return token
