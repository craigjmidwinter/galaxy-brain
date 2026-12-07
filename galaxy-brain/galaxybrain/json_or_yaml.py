"""Parse a config file that may be JSON or the strict YAML subset — one door for both.

The fabric's operator/project config files (`.fabric.yml`, `envelopes/<project>.yml`) are tried
as JSON first, and otherwise go through the strict `yamlsubset` loader, which refuses every
construct outside the subset by name. Shared so `projectfile` and `envelope` cannot drift on
how a file is read. Total: returns `(data, error)`, never raises.

**JSON FIRST IS LOAD-BEARING, not a convenience.** This said JSON was "valid subset-YAML,
never mis-parsed". That is true only of COMPACT JSON: `{"a": 1}` on one line is a flow mapping
the subset understands. Pretty-printed JSON is NOT — `yamlsubset` refuses
`json.dumps(obj, indent=2)` at line 1 with "expected `key: value`, got \'{\'", because a
multi-line flow collection is outside the subset. A config emitted by `json.dumps` with an
indent, which is how a program normally writes JSON, parses ONLY because `json.loads` is tried
first. Swapping the two would break it, and the old wording made that look safe. Measured
2026-08-25; pinned by `tests/test_json_or_yaml.py`.
"""
from __future__ import annotations

import json

from . import yamlsubset


def parse(text, where=""):
    """`(data, error)` — exactly one is truthy. `where` names the source in any error."""
    where = where or "<text>"
    if not text or not text.strip():
        return None, "empty file: %s" % where
    try:
        return json.loads(text), None
    except ValueError:
        pass
    try:
        return yamlsubset.load(text), None
    except yamlsubset.YamlError as exc:
        return None, "could not parse %s: %s" % (where, exc)
