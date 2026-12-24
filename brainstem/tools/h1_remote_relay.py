#!/usr/bin/env python3
"""h1_remote_relay.py A_BUS B_BUS: the stand-in for the federation mirror in the H1 remote bench (two scratch states on one machine).

It copies, in both directions, what the mirror would carry for a remote send, and builds EVERY copy with galaxy-brain's own
`federation.mirrored_line` (the one builder the real mirror and the runner's intake use): so each copy is the foreign-line
allow-list's output, with `origin` and `origin_offset` stamped by it, and the bench exercises the real mirror's filtering
(the reviewer's take of the relay offer on 7df423ff). The receiving side's `send-hosts` file is checked against that stamp:
  A -> B   every `send-requested` line, origin = box-a
  B -> A   the target's answers, `send-request-accepted`, `send-request-refused` and `send-request-outcome`, origin = box-b
           (the queue's own `sent` lines carry no address and are NOT carried: the target turns the verdict into an outcome)
Each side is read from a byte offset, complete lines only, and a line is never copied twice. `--replay N` additionally appends the
first request line to B's bus N more times (a mirror that re-delivers), which the target must not type again.
It reads and writes only the two files it is given. Stop it with SIGTERM.
galaxy-brain is found beside brainstem in the monorepo (../galaxy-brain), or at $H1_GB_SRC. Without it the relay exits 2 rather
than fall back to a verbatim copy that would not be the mirror.
"""
import json
import os
import signal
import sys
import time


def _mirrored_line():
    src = os.environ.get("H1_GB_SRC") or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "galaxy-brain")
    if not os.path.isfile(os.path.join(src, "galaxybrain", "federation.py")):
        sys.stderr.write("h1_remote_relay: no galaxy-brain at %s (set H1_GB_SRC); refusing a verbatim copy\n" % src)
        sys.exit(2)
    sys.path.insert(0, src)
    from galaxybrain import federation
    return federation.mirrored_line


MIRRORED_LINE = _mirrored_line()

BACK = ("send-request-accepted", "send-request-refused", "send-request-outcome")


def lines_from(path, off):
    """([(byte offset of the line, raw line)], new offset): complete lines only, split on LF alone as the bus is."""
    try:
        with open(path, "rb") as f:
            f.seek(off)
            data = f.read()
    except OSError:
        return [], off
    cut = data.rfind(b"\n")
    if cut < 0:
        return [], off
    out, at = [], off
    for raw in data[:cut + 1].split(b"\n")[:-1]:
        out.append((at, raw))
        at += len(raw) + 1
    return out, off + cut + 1


def mirror(raw, origin, offset):
    """The copy the real mirror would write for one source line, or None for a line it would refuse to build."""
    try:
        return MIRRORED_LINE(raw, origin, offset)
    except ValueError:
        return None


def append(path, ev):
    with open(path, "ab") as f:
        f.write((json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8"))


def carry_text(a_bus, b_bus, rid):
    """Copy A's kept text record for `rid` into B's state, owner-only: what the runner's galaxy-brain does over its per-node
    link to the conductor (galaxybrain/remotesig.py). Each bus sits in its state dir in the bench, which is also its GB_STATE."""
    import re
    if not isinstance(rid, str) or not re.fullmatch(r"[0-9a-f]{12,32}", rid):
        return
    src = os.path.join(os.path.dirname(a_bus), "remote-send-texts", rid + ".json")
    dst_dir = os.path.join(os.path.dirname(b_bus), "remote-send-texts")
    try:
        with open(src, "rb") as f:
            data = f.read()
        os.makedirs(dst_dir, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(dst_dir, rid + ".json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except OSError:
        pass                                            # missing, or already carried (a replay): the target answers either way


def main(argv):
    replay = 0
    if "--replay" in argv:
        i = argv.index("--replay")
        replay = int(argv[i + 1])
        del argv[i:i + 2]
    a_bus, b_bus = argv
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    ao = bo = 0
    first = None
    while not stop:
        raws, ao = lines_from(a_bus, ao)
        for at, raw in raws:
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("state") == "send-requested" and "origin" not in ev:
                copy = mirror(raw, "box-a", at)
                if copy is None:
                    continue
                carry_text(a_bus, b_bus, copy.get("rid"))   # the text travels off the bus, as the runner's gbd fetches it
                append(b_bus, copy)
                if first is None:
                    first = copy
                    for _ in range(replay):
                        append(b_bus, copy)
        raws, bo = lines_from(b_bus, bo)
        for at, raw in raws:
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("state") in BACK and "origin" not in ev:
                copy = mirror(raw, "box-b", at)
                if copy is not None:
                    append(a_bus, copy)
        time.sleep(0.2)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
