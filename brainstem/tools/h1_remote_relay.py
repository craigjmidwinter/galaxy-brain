#!/usr/bin/env python3
"""h1_remote_relay.py A_BUS B_BUS: the stand-in for the federation mirror in the H1 remote bench (two scratch states on one machine).

It copies, in both directions, exactly what the mirror would carry for a remote send, and STAMPS `origin` on each copy the way the
mirror does (the receiving side's `send-hosts` file is checked against that stamp):
  A -> B   every `send-requested` line, origin = box-a
  B -> A   the target's answers, `send-request-accepted`, `send-request-refused` and `send-request-outcome`, origin = box-b
           (the queue's own `sent` lines carry no address and are NOT carried: the target turns the verdict into an outcome)
Each side is read from a byte offset, complete lines only, and a line is never copied twice. `--replay N` additionally appends the
first request line to B's bus N more times (a mirror that re-delivers), which the target must not type again.
It reads and writes only the two files it is given. Stop it with SIGTERM.
"""
import json
import os
import signal
import sys
import time

BACK = ("send-request-accepted", "send-request-refused", "send-request-outcome")


def lines_from(path, off):
    try:
        with open(path, "rb") as f:
            f.seek(off)
            data = f.read()
    except OSError:
        return [], off
    cut = data.rfind(b"\n")
    if cut < 0:
        return [], off
    return data[:cut + 1].splitlines(), off + cut + 1


def append(path, ev):
    with open(path, "ab") as f:
        f.write((json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8"))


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
        for raw in raws:
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("state") == "send-requested":
                ev["origin"] = "box-a"
                append(b_bus, ev)
                if first is None:
                    first = ev
                    for _ in range(replay):
                        append(b_bus, ev)
        raws, bo = lines_from(b_bus, bo)
        for raw in raws:
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("state") in BACK and not ev.get("origin"):
                ev["origin"] = "box-b"
                append(a_bus, ev)
        time.sleep(0.2)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
