"""Nothing outside brainstem reads answer-keys.json.

brainstem's answer-keys.json lists more than the keys whose signature is the operator's word: an entry with
`assurance: "device"` is an eye device's silent key, which signs with no prompt and proves no person. Its one reader,
brainstem's `_stem_operator.answer_keys`, keeps those entries in a map of their own. A second reader, over here, that
took "listed" for "may approve" would turn a silent signature into an approval. There is none today, in galaxy-brain,
in minds-eye or in the repository's tools, and this keeps it so: a program here that needs the answer to "did the
operator approve this" asks brainstem (`stem-ask --verify`), which never says yes to a silent key.

The names of the two functions it could go through instead of the file are looked for as well.
"""
from __future__ import annotations

import os
import re
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MONO_ROOT = os.path.dirname(REPO_ROOT)
#: Where a reader could be added. A layer installed on its own has no siblings: what is not there is not looked at.
PLACES = ("galaxy-brain", "minds-eye", "tools")
#: Tests, documents and recorded answers name the file and read nothing.
SKIPPED_DIRS = {"tests", "docs", "site", "testdata", "fixtures", "node_modules", "__pycache__", ".git"}
CODE = (".py", ".go", ".js", ".sh", ".ps1", ".swift", "")
NAMED = re.compile(r"answer[-_]keys|\bes256\b|device_send", re.I)
#: The lines that name it and read nothing, as they stand: (file, a part of the line).
KNOWN = (("galaxy-brain/bin/gb", "brainstem's answer-keys.json: stemd removes that device's key when it sees the change"),)


def mentions(root):
    """[(path from root, line number, line)] for every line of code under PLACES that names the file or its silent keys."""
    out = []
    for place in PLACES:
        for folder, dirs, names in os.walk(os.path.join(root, place)):
            dirs[:] = sorted(d for d in dirs if d not in SKIPPED_DIRS)
            for name in sorted(names):
                path = os.path.join(folder, name)
                if os.path.splitext(name)[1] not in CODE or os.path.islink(path) or name.endswith("_test.go"):
                    continue
                with open(path, "rb") as handle:
                    data = handle.read()
                if b"\0" in data[:4096]:
                    continue                # a built program, not a source
                for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                    if NAMED.search(line):
                        out.append((os.path.relpath(path, root).replace(os.sep, "/"), number, line.strip()))
    return out


class AnswerKeysReaders(unittest.TestCase):
    def test_no_reader_of_answer_keys_outside_brainstem(self):
        new = [m for m in mentions(MONO_ROOT)
               if not any(m[0] == path and part in m[2] for path, part in KNOWN)]
        self.assertEqual(new, [], "a reader of answer-keys.json outside brainstem must leave out every entry with "
                                  "assurance \"device\" (a silent key approves nothing): ask `stem-ask --verify` instead")

    def test_the_search_sees_a_planted_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            for rel, text in (("galaxy-brain/galaxybrain/planted.py", "PATH = 'answer-keys.json'\n"),
                              ("tools/planted", "#!/bin/sh\ncat \"$HOME/.cockpit/answer-keys.json\"\n"),
                              ("minds-eye/eye-go/internal/x/planted.go", "var keys = doc[\"es256\"]\n"),
                              ("minds-eye/docs/planted.py", "answer_keys\n"), ("tools/planted.md", "answer-keys\n")):
                path = os.path.join(tmp, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text)
            self.assertEqual([m[0] for m in mentions(tmp)],
                             ["galaxy-brain/galaxybrain/planted.py", "minds-eye/eye-go/internal/x/planted.go", "tools/planted"])


if __name__ == "__main__":
    unittest.main()
