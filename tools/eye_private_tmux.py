"""A private, named tmux server for the eye's scratch-stemd scripts (Linux; a helper, not a command).

The rule (minds-eye/tests/test_tmux_isolation.py): a script that kills a tmux server runs its own
`-L <unique>` server with $TMUX cleared; TMUX_TMPDIR alone is not enough. stemd runs a bare `tmux`, so
the directory put first on PATH holds a `tmux` that adds the label: the script, stemd and everything they
start reach that server and no other.
"""
import os
import shlex
import shutil


def private_tmux(tmp, env):
    """Point env's `tmux` at a new `-L` server named after tmp; returns the label. TMUX must be cleared."""
    if "TMUX" in env or "TMUX_PANE" in env:
        raise RuntimeError("clear TMUX and TMUX_PANE first")
    env.pop("COCKPIT_TMUX", None)  # stemd would run that program instead of the one on PATH
    real = shutil.which("tmux", path=env.get("PATH"))
    if not real:
        raise RuntimeError("no tmux on PATH")
    label = os.path.basename(tmp)
    shim_dir = os.path.join(tmp, "bin")
    os.mkdir(shim_dir, 0o700)
    shim = os.path.join(shim_dir, "tmux")
    with open(shim, "w", encoding="utf-8") as f:
        f.write('#!/bin/sh\nexec %s -L %s -f /dev/null "$@"\n' % (shlex.quote(real), shlex.quote(label)))
    os.chmod(shim, 0o700)
    env["PATH"] = shim_dir + os.pathsep + env.get("PATH", "")
    return label
