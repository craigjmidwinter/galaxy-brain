"""No code in this repository calls Win32 through ctypes' shared loader instances, and every handle-returning
call it makes through its own `WinDLL` has a declared `restype`. Read as source, so it runs on Linux.

Why (the w1 gate, 2026-12-22): the galaxy-brain suite access-violated natively on the real Windows box.
`ctypes.windll.<dll>` is ONE object per process: an undeclared call there passes every Python int as a C
int (a 64-bit HANDLE truncated), returns a C int, and any `argtypes`/`restype` set on it by one module
silently changes the calling convention for every other caller. Each module therefore loads its own
`ctypes.WinDLL(...)` and declares the prototypes of the calls it makes.
"""
from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LAYERS = ("galaxy-brain", "brainstem", "minds-eye", "tools")
SHARED = re.compile(r"\b(?:windll|oledll)\s*\.")
#: Win32 calls that return a HANDLE: undeclared, ctypes returns a C int and truncates it on 64-bit.
HANDLE_RETURNING = ("OpenProcess", "GetStdHandle", "CreateJobObjectW", "GetCurrentProcess", "CreateFileW",
                    "CreateEventW", "OpenThread")


def _sources():
    me = os.path.abspath(__file__)
    for layer in LAYERS:
        for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT, layer)):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "node_modules")]
            for name in filenames:
                path = os.path.join(dirpath, name)
                if not name.endswith(".py") or os.path.abspath(path) == me:
                    continue
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    yield os.path.relpath(path, ROOT), f.read()


class NoSharedCtypesLoader(unittest.TestCase):
    def test_nothing_uses_ctypes_shared_windll(self):
        found = ["%s:%d" % (rel, text.count("\n", 0, m.start()) + 1)
                 for rel, text in _sources() for m in SHARED.finditer(text)]
        self.assertEqual([], found, "use a private ctypes.WinDLL(...) with declared prototypes")

    def test_every_handle_returning_call_declares_its_restype(self):
        missing = []
        for rel, text in _sources():
            if "WinDLL(" not in text:
                continue
            for fn in HANDLE_RETURNING:
                called = re.search(r"\.%s\(" % fn, text)
                if called and not re.search(r"\.%s\.restype\s*=" % fn, text):
                    missing.append("%s: %s" % (rel, fn))
        self.assertEqual([], missing)


if __name__ == "__main__":
    unittest.main()
