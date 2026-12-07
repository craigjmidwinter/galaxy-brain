"""tools/sessions_win_job.py's isolation-failed path, which a real run must never reach silently.

The job runs on a real Windows machine whose DEFAULT psmux server holds live sessions. It puts its own
sessions on a private `-L` server and then PROBES that: if the default server lists its session, the
multiplexer ignored `-L`, and every later command would act on the live server. The promise is: exit 3,
kill only the session the job created, by exact name (`=gbjob...`), and never `kill-server` (with `-L`
ignored that would be the default socket).

A fake tmux here IGNORES `-L` (one shared server, whatever label is passed), which is exactly that
failure, and records every call. POSIX only: the fake is a Python script run directly.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
JOB = os.path.join(os.path.dirname(HERE), "tools", "sessions_win_job.py")

FAKE = r'''#!%(python)s
import json, os, sys, time
state, calls = %(state)r, %(calls)r
argv = sys.argv[1:]
with open(calls, "a", encoding="utf-8") as f:
    f.write(json.dumps(argv) + "\n")
args, i = [], 0
while i < len(argv):                      # -L and -f are IGNORED: one shared (default) server
    if argv[i] in ("-L", "-f", "-S"):
        i += 2
        continue
    args.append(argv[i]); i += 1
try:
    st = json.load(open(state))
except (OSError, ValueError):
    st = {}
cmd = args[0] if args else ""

def target():
    t = args[args.index("-t") + 1] if "-t" in args else ""
    return t[1:] if t.startswith("=") else t

def fmt(name):
    f = args[args.index("-F") + 1] if "-F" in args else "#{session_name}"
    rec = st.get(name, {})
    return (f.replace("#{session_name}", name).replace("#{pane_id}", "%%0")
             .replace("#{session_created}", str(rec.get("created", 0))).replace("#{session_attached}", "0")
             .replace("#{pane_width}", "80").replace("#{pane_height}", "24"))

if cmd == "new-session":
    st[args[args.index("-s") + 1]] = {"created": int(time.time())}
elif cmd == "has-session":
    sys.exit(0 if target() in st else 1)
elif cmd == "list-sessions":
    print("\n".join(fmt(n) for n in st))
elif cmd == "list-panes":
    if target() not in st:
        sys.exit(1)
    print(fmt(target()))
elif cmd == "kill-session":
    st.pop(target(), None)
elif cmd == "kill-server":
    st = {}
json.dump(st, open(state, "w"))
sys.exit(0)
'''


@unittest.skipUnless(os.name == "posix", "the fake tmux is a script run directly")
class IsolationFailedTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gbjob-iso-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.calls = os.path.join(self.tmp, "calls")
        self.fake = os.path.join(self.tmp, "tmux")
        with open(self.fake, "w", encoding="utf-8") as f:
            f.write(FAKE % {"python": sys.executable, "state": os.path.join(self.tmp, "state.json"),
                            "calls": self.calls})
        os.chmod(self.fake, 0o755)

    def test_a_server_that_ignores_L_exits_3_and_kills_only_its_own_session_by_exact_name(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GB_", "FABRIC_", "TMUX"))}
        env["GBJOB_TMP"] = self.tmp
        r = subprocess.run([sys.executable, JOB, "--tmux", self.fake], env=env, capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(3, r.returncode, r.stdout + r.stderr)
        self.assertIn("THE SERVER IS NOT PRIVATE", r.stdout)
        with open(self.calls, encoding="utf-8") as f:
            calls = [json.loads(line) for line in f if line.strip()]
        kills = [c for c in calls if "kill-session" in c]
        self.assertTrue(kills, "the session the job created is removed")
        for c in kills:
            self.assertTrue(c[c.index("-t") + 1].startswith("=gbjob"), c)
        self.assertFalse([c for c in calls if "kill-server" in c],
                         "never kill-server when -L was ignored: that is the default socket")


if __name__ == "__main__":
    unittest.main()
