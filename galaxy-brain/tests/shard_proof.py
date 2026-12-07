#!/usr/bin/env python3
"""By hand, not in the suite: shard galaxy-brain's OWN suite across two scratch runners and print the merged line.

    python3 tests/shard_proof.py [--shards N] [--ref SHA]      # default: 4 shards, HEAD of this checkout

Two `Runner` daemons run in this process against a temp state home and its bus (the single-machine deployment), each
cloning this repository at the ref into its own worktrees; nothing touches real state, and everything is deleted at the
end. Exit 0 when `gb shard` says ok. It takes as long as the slowest shard of the real suite.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

FPS = ("SHA256:PROOFAAAAPROOFAAAAPROOFAAAAPROOFAAAAPROOFA", "SHA256:PROOFBBBBPROOFBBBBPROOFBBBBPROOFBBBBPROOFB")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shards", type=int, default=4)
    ap.add_argument("--ref", default="")
    ap.add_argument("--shard-ttl", type=int, default=1800)
    ap.add_argument("--keep", default="", help="copy every job log into this directory before the temp state goes")
    ap.add_argument("--max-load", type=float, default=None, help="placement's load ceiling per core (gb shard's default)")
    ap.add_argument("--min-free-gb", type=float, default=None, help="placement's memory floor (gb shard's default)")
    args = ap.parse_args()
    top = subprocess.check_output(["git", "-C", HERE, "rev-parse", "--show-toplevel"]).decode().strip()
    ref = args.ref or subprocess.check_output(["git", "-C", top, "rev-parse", "HEAD"]).decode().strip()

    tmp = tempfile.mkdtemp(prefix="gb-shard-proof-")
    state = os.path.join(tmp, "state")
    os.makedirs(state)
    for k in ("GB_STATE", "FABRIC_STATE"):
        os.environ[k] = state
    for k in ("GB_BUS", "FABRIC_BUS"):
        os.environ[k] = os.path.join(state, "events.jsonl")
    os.environ["HOME"] = tmp
    from galaxybrain import bus, claim, dispatch, runner as runner_mod, shard

    with open(os.path.join(state, "runners"), "w") as f:
        f.write("%s proof-a os=linux\n%s proof-b os=linux\n" % FPS)
    daemons = []
    for name, fp in zip(("proof-a", "proof-b"), FPS):
        d = runner_mod.Runner(name=name, identity={"fingerprint": fp}, bind="127.0.0.1",
                              conductor={"name": "conductor"}, fetch=lambda off: bus.read_from(off))
        daemons.append(d)

        def loop(d=d):
            # The health line is the serve loop's (Runner.serve), not tick()'s; placement reads it, so this loop
            # writes one up front and on the serve loop's cadence, or every node is refused for having none.
            while not d.stop.is_set():
                try:
                    if time.time() - d._last_health >= runner_mod.HEALTH_EVERY_S:
                        d.health_event()
                    d.tick()
                    d.poll_children()
                except Exception as exc:
                    print("tick: %s" % exc, file=sys.stderr)
                time.sleep(0.5)
        threading.Thread(target=loop, daemon=True).start()
    try:
        the_plan = shard.plan("galaxy-brain", args.shards, top, ref)
        print("plan: %d tests at %s in %d shards: %s" % (the_plan["total"], ref[:12], args.shards,
              ", ".join(str(s["tests"]) for s in the_plan["shards"])), file=sys.stderr)
        # Both scratch runners share this machine, so they measure the same load and memory: placement refuses both
        # on a busy host (pass --max-load / --min-free-gb to run anyway, and say so) and otherwise splits evenly.
        time.sleep(3)                                   # each runner's loop has written its runner-health line
        floors = dict((k, v) for k, v in (("max_load", args.max_load), ("min_free_gb", args.min_free_gb)) if v is not None)
        try:
            nodes, notes, refused = shard.place(["proof-a", "proof-b"], args.shards, shard.bus_health, **floors)
        except shard.ShardError as exc:
            print("gb shard: %s" % exc)
            return 1
        for name in sorted(notes):
            print("  node %s: %s, %d shard(s)" % (name, notes[name], nodes.count(name)), file=sys.stderr)
        t0 = time.time()
        ok, line, problems, jobs = shard.execute(
            the_plan, top, nodes, {}, args.shard_ttl, dispatch.post, bus.read_from, 0,
            shard.default_local_log, lambda job_id, job: "", poll_s=1.0, python=sys.executable)
        for job in jobs:
            print("  shard %d  %s -> %s" % (job["index"], job["job_id"], job["node"]), file=sys.stderr)
        for problem in problems:
            print("  - %s" % problem, file=sys.stderr)
        if args.keep:
            os.makedirs(args.keep, exist_ok=True)
            for job in jobs:
                src = claim.log_path(job["job_id"])
                if os.path.exists(src):
                    shutil.copy(src, os.path.join(args.keep, "shard-%d.log" % job["index"]))
        print(line)
        print("wall %.0fs" % (time.time() - t0), file=sys.stderr)
        return 0 if ok else 1
    finally:
        for d in daemons:
            d.stop.set()
        time.sleep(1)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
