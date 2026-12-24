"""Parse JSON somebody sent us, with OUR limit on how deep it may nest.

Python's own limit is not one: it depends on the version and, since 3.14, on the size of the
thread's stack, and 3.12 crashes the whole process on a deep body in a thread with a 1 MB stack.
So the depth is counted first, without recursion, and a body past MAX_DEPTH never reaches the
parser. Every server route that parses a request body calls loads() here.

stdlib only: stem-opsd runs as its own user and loads nothing from _stem.py.
"""
import json
import re

MAX_DEPTH = 64          # arrays and objects inside one another: twice what anything signed may hold (_stem_answersig.MAX_DEPTH, 32)

# a whole string (an unterminated one runs to the end: the parser refuses it), or one bracket
_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"?|[\[{\]}]', re.S)


class TooDeep(ValueError):
    """Nested past the limit. A ValueError, so a caller that refuses bad JSON refuses this too."""


def loads(raw, max_depth=MAX_DEPTH, **kw):
    """json.loads(raw, **kw) for str or bytes; TooDeep before the parser runs when it nests too deep."""
    text = raw if isinstance(raw, str) else bytes(raw).decode(json.detect_encoding(raw), "surrogatepass")
    depth = 0
    for m in _TOKEN.finditer(text):
        c = m.group(0)[0]
        if c in "[{":
            depth += 1
            if depth > max_depth:
                raise TooDeep("nested deeper than %d" % max_depth)
        elif c in "]}":
            depth -= 1
    return json.loads(text, **kw)
