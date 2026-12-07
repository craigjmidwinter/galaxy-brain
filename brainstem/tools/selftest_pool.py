#!/usr/bin/env python3
"""selftest_pool.py: run every bin/ tool's --selftest, N at a time.

The selftests are most of the gb suite's wall time, and they ran one after another. Each one already builds
its own fake tmux and temp state, so they can run side by side. This runs them in a pool of N child processes:

  python3 tools/selftest_pool.py [-j N] [-q] [--bin DIR]
                    every tool, N at a time (default: $STEM_TEST_JOBS, else min(4, cpu count)); -j 1 is serial
  python3 tools/selftest_pool.py --selftest
                    the fault test for the pool itself: discovery, a failure, a silent crash, -j 1 and -j 3 agree

DISCOVERY is the same rule run-tests.sh always used: every executable in bin/ that mentions --selftest, not a .py
module, not __pycache__, and not a symlink (the pre-rename shims are the same programs under older names).

PARTS. A tool whose source mentions --selftest-parts is asked for its part names (`TOOL --selftest-parts`, one per
line), and each part is then its own job (`TOOL --selftest-part NAME`), printed as `TOOL[NAME]`. One long selftest
was the floor of the whole run; split, its parts run side by side. The tool's own --selftest still runs every part
in one process, so a direct run proves the same thing. A tool still counts as ONE suite: it passes only when every
part passes, so README's count does not move when a tool is split. A part list that fails, is empty, repeats a name
or names something that is not a plain word fails that tool as `TOOL[--selftest-parts]`, loudly; it never falls
back to skipping the tool, and never to running its whole --selftest instead.

RULES, so a parallel run proves the same thing a serial one did:
  - every discovered tool runs exactly once, and the run fails if the number that ran differs from the number found;
    for a tool with parts, every listed part runs exactly once (none missing, none twice), or the run fails;
  - the result is the AND of every tool's exit code, never a grep of its output (a tool that dies silently fails);
  - each child gets its own TMPDIR (and TEMP/TMP on Windows), so no two share a scratch directory;
  - output is printed in discovery order, whatever order the children finish in, so two runs diff cleanly.

The last line is machine-read by run-tests.sh: `selftest_pool: ran N pass P fail F jobs J failed: NAMES`.
Standard library only.
"""
import argparse
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(HERE), "bin")


def discover(bin_dir):
    """The tools with a --selftest, in sorted name order (the order the shell glob gave)."""
    found = []
    for name in sorted(os.listdir(bin_dir)):
        path = os.path.join(bin_dir, name)
        if name.endswith(".py") or "__pycache__" in name or os.path.islink(path) or not os.path.isfile(path):
            continue
        if not os.access(path, os.X_OK):
            continue
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            continue
        if b"--selftest" in body:
            found.append(path)
    return found


def argv_for(path, *args):
    """A python tool runs under this interpreter (Windows has no shebang); anything else runs as itself."""
    args = args or ("--selftest",)
    try:
        with open(path, "rb") as f:
            first = f.readline()
    except OSError:
        first = b""
    if first.startswith(b"#!") and b"python" in first:
        return [sys.executable, path] + list(args)
    return [path] + list(args)


def has_parts(path):
    """A tool offers parts when its source mentions the flag; no other tool is ever passed an unknown flag."""
    try:
        with open(path, "rb") as f:
            return b"--selftest-parts" in f.read()
    except OSError:
        return False


PART_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
LIST_FLAG = "--selftest-parts"


def parse_parts(rc, out):
    """(names, None) for a good part list, else (None, why). Never an empty list: that would run nothing."""
    if rc != 0:
        return None, "the part list exited %s" % rc
    names = [l.strip() for l in out.splitlines() if l.strip()]
    if not names:
        return None, "the part list is empty"
    bad = [n for n in names if not PART_NAME.match(n)]
    if bad:
        return None, "not a part name: %r" % (bad[0],)
    if len(set(names)) != len(names):
        return None, "a part is listed twice"
    return names, None


#: A unix socket path is capped at 104 bytes on macOS (108 on Linux), and the selftests bind sockets
#: inside their scratch dir. macOS's own temp dir (/var/folders/xx/<28 chars>/T/) plus this pool's
#: per-tool dir already used half of that, and the first run on a real Mac failed stem-send (bind:
#: "AF_UNIX path too long") and stemd[nudge] (its socket fell back to the hashed name). So when the
#: system temp dir is longer than this, the per-tool dirs go under /tmp instead.
SHORT_TMP_MAX = 24


def scratch_root():
    """Where the per-tool scratch dirs go: the system temp dir, or /tmp when that is too long for
    sockets beneath it (POSIX only; Windows has no AF_UNIX sockets here)."""
    default = tempfile.gettempdir()
    if os.name != "nt" and len(default) > SHORT_TMP_MAX and os.path.isdir("/tmp") \
            and os.access("/tmp", os.W_OK | os.X_OK):
        return "/tmp"
    return default


def run_one(path, *args):
    """(rc, output text, seconds) for one tool (or one part of it), in a scratch directory of its own."""
    scratch = tempfile.mkdtemp(prefix="stp-", dir=scratch_root())
    env = dict(os.environ, TMPDIR=scratch)
    if os.name == "nt":
        env["TEMP"] = env["TMP"] = scratch
    start = time.time()
    try:
        p = subprocess.run(argv_for(path, *args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        rc, out = p.returncode, p.stdout.decode("utf-8", "replace")
    except OSError as e:
        rc, out = 127, "could not start: %s" % e
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return rc, out, time.time() - start


def plan(tools):
    """[(path, part or None)] in discovery order, parts in the order the tool lists them, plus
    {path: (output, why)} for every tool whose part list failed (it gets no jobs, and fails)."""
    jobs, broken = [], {}
    for path in tools:
        if not has_parts(path):
            jobs.append((path, None))
            continue
        rc, out, _secs = run_one(path, LIST_FLAG)
        names, why = parse_parts(rc, out)
        if names is None:
            broken[path] = (out, why)
            continue
        jobs.extend((path, n) for n in names)
    return jobs, broken


def check_ran(tools, jobs, broken, ran):
    """THE RUN-ONCE CHECK. `ran` is every job key as it completed. Each planned job ran exactly once, nothing ran
    that was not planned, and every discovered tool has jobs or a failed part list. Raises SystemExit otherwise."""
    for key in set(ran) | set(jobs):
        n = ran.count(key)
        if n != 1 or key not in jobs:
            raise SystemExit("selftest_pool: %s ran %d times (planned %s)"
                             % (job_name(key), n, "yes" if key in jobs else "no"))
    covered = {p for p, _ in jobs} | set(broken)
    if len(covered) != len(tools) or covered != set(tools):
        raise SystemExit("selftest_pool: %d tools found but %d ran" % (len(tools), len(covered)))


def job_name(key):
    path, part = key
    name = os.path.basename(path)
    return name if part is None else "%s[%s]" % (name, part)


def default_jobs():
    raw = os.environ.get("STEM_TEST_JOBS", "")
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return max(1, min(4, os.cpu_count() or 1))


def job_order(planned, size=os.path.getsize):
    """The order jobs are started in (see run_pool)."""
    rank, seen = {}, {}
    for path, part in planned:
        rank[(path, part)] = seen.get(path, 0)
        seen[path] = seen.get(path, 0) + 1
    return sorted(planned, key=lambda k: (k[1] is None, rank[k], -size(k[0])))


def run_pool(tools, jobs, write, quiet=False, _ran_filter=None, times=None):
    """Run every tool (every part of a tool that has parts); write its line(s) in discovery order.
    Returns (pass, fail, failed names), counted in TOOLS: a tool passes only when all of its parts do.
    `_ran_filter` is the fault hook for this file's own selftest: it can drop or repeat a completed job key.
    `times`, a dict, is filled with each job's seconds by its printed name (what --times writes)."""
    planned, broken = plan(tools)
    # Longest first, so the pool does not end on one long tail. A tool is split only because its selftest is
    # long, so parts start before whole tools: every split tool's first part (each lists its heaviest first),
    # then every second part, and so on, larger file first within a round. Whole tools follow, largest file
    # first: the long selftests belong to the large tools. Printing still follows discovery order.
    order = job_order(planned)
    results, ran = {}, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
        futures = {ex.submit(run_one, k[0], *(() if k[1] is None else ("--selftest-part", k[1]))): k
                   for k in order}
        for fut in concurrent.futures.as_completed(futures):
            results[futures[fut]] = fut.result()
            ran.append(futures[fut])
    if _ran_filter is not None:
        ran = _ran_filter(ran)
    check_ran(tools, planned, broken, ran)
    if times is not None:
        times.update((job_name(k), round(results[k][2], 1)) for k in planned)
    passed, failed = 0, []
    for path in tools:
        if path in broken:
            out, why = broken[path]
            failed.append(job_name((path, LIST_FLAG)))
            write("%-20s FAILED (%s)\n" % (failed[-1], why))
            for line in out.rstrip("\n").splitlines():
                write("    %s\n" % line)
            continue
        ok = True
        for key in [k for k in planned if k[0] == path]:
            rc, out, _secs = results[key]
            lines = out.rstrip("\n").splitlines()
            if rc == 0:
                if not quiet:
                    write("%-20s %s\n" % (job_name(key), lines[-1] if lines else ""))
            else:
                ok = False
                failed.append(job_name(key))
                write("%-20s FAILED\n" % job_name(key))
                for line in lines:
                    write("    %s\n" % line)
        passed += ok
    return passed, len(tools) - passed, failed


def summary(ran, passed, failed_n, jobs, failed):
    return "selftest_pool: ran %d pass %d fail %d jobs %d failed: %s\n" % (ran, passed, failed_n, jobs,
                                                                        " ".join(failed) or "-")


def selftest():
    """The pool against a fake bin/: discovery, pass, fail, silent crash, isolation, serial == parallel, and
    parts: a split tool, a failing part, a part list that errors, the run-once check catching a missing part."""
    d = tempfile.mkdtemp(prefix="selftest-pool-test-")
    # a long system temp dir puts the per-tool dirs under /tmp; a short one is used as it is
    was = tempfile.tempdir
    try:
        tempfile.tempdir = "/" + "x" * (SHORT_TMP_MAX + 1)
        assert scratch_root() == (tempfile.gettempdir() if os.name == "nt" else "/tmp"), scratch_root()
        tempfile.tempdir = "/t"
        assert scratch_root() == "/t", scratch_root()
    finally:
        tempfile.tempdir = was
    try:
        def tool(name, body, mode=0o755):
            p = os.path.join(d, name)
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write("#!/usr/bin/env python3\n# --selftest\nimport os, sys, time\n" + body + "\n")
            os.chmod(p, mode)
            return p
        tool("a-pass", "print('noise'); print('a ok')")
        tool("b-fail", "print('b broke'); sys.exit(3)")
        tool("c-silent", "os._exit(1)")
        tool("d-slow", "time.sleep(0.3); print('d ok')")
        tool("e-tmp", "print(os.environ['TMPDIR'])")
        tool("f-tmp", "print(os.environ['TMPDIR'])")
        # A SPLIT TOOL. Its whole --selftest fails on purpose: the pool must run the parts, never the whole.
        parts = ("# --selftest-parts\n"
                 "a = sys.argv[1:]\n"
                 "if a == ['--selftest-parts']:\n"
                 "    print(%r)\n"
                 "    sys.exit(%d)\n"
                 "if a[:1] == ['--selftest-part'] and a[1] in %r:\n"
                 "    print('part', a[1], os.environ['TMPDIR'])\n"
                 "    sys.exit(2 if a[1] == 'bad' else 0)\n"
                 "print('the whole selftest or an unknown part ran:', a)\n"
                 "sys.exit(9)")
        tool("g-parts", parts % ("x\ny\n", 0, ("x", "y")))
        tool("h-partfail", parts % ("good\nbad", 0, ("good", "bad")))
        tool("i-partlist", parts % ("no list here", 4, ()))
        tool("helper.py", "print('a module, never run')")
        tool("no-exec", "print('not executable')", mode=0o644)
        with open(os.path.join(d, "no-flag"), "w", encoding="utf-8", newline="\n") as f:
            f.write("#!/bin/sh\necho no flag here\n")
        os.chmod(os.path.join(d, "no-flag"), 0o755)
        if hasattr(os, "symlink"):
            try:
                os.symlink(os.path.join(d, "a-pass"), os.path.join(d, "old-name"))
            except OSError:
                pass
        found = [os.path.basename(p) for p in discover(d)]
        want = ["a-pass", "b-fail", "c-silent", "d-slow", "e-tmp", "f-tmp", "g-parts", "h-partfail",
                "i-partlist"]
        if os.name == "nt":                     # no execute bit on Windows: every file passes os.access(X_OK)
            found = [n for n in found if n != "no-exec"]
        assert found == want, found
        outs = {}
        for jobs in (1, 3):
            buf = []
            p, f, names = run_pool(discover(d), jobs, buf.append)
            assert (p, f, names) == (5, 4, ["b-fail", "c-silent", "h-partfail[bad]",
                                            "i-partlist[--selftest-parts]"]), (jobs, p, f, names)
            text = "".join(buf)
            assert "a-pass               a ok\n" in text, text
            assert "b-fail               FAILED\n    b broke\n" in text, text
            assert "c-silent             FAILED\n" in text, text
            assert "noise" not in text, "a passing tool prints only its last line"
            assert text.index("a-pass") < text.index("b-fail") < text.index("d-slow"), "discovery order"
            # parts: one line each, in listed order, each in its own TMPDIR; the whole --selftest never ran
            assert "the whole selftest" not in text, text
            assert text.index("g-parts[x]") < text.index("g-parts[y]") < text.index("h-partfail[good]"), text
            assert "h-partfail[bad]      FAILED\n    part bad " in text, text
            assert "i-partlist[--selftest-parts] FAILED (the part list exited 4)\n    no list here\n" in text, text
            tmps = [l.split()[1] for l in text.splitlines() if l.startswith(("e-tmp", "f-tmp"))]
            tmps += [l.split()[3] for l in text.splitlines() if l.startswith("g-parts[")]
            assert len(tmps) == 4 and len(set(tmps)) == 4, tmps
            outs[jobs] = "\n".join(l.split(" /")[0] for l in text.splitlines()
                                   if not l.startswith(("e-tmp", "f-tmp")))
        assert outs[1] == outs[3], "serial and parallel print the same thing"
        buf, times = [], {}
        run_pool(discover(d), 2, buf.append, quiet=True, times=times)
        assert sorted(times) == ["a-pass", "b-fail", "c-silent", "d-slow", "e-tmp", "f-tmp", "g-parts[x]",
                                 "g-parts[y]", "h-partfail[bad]", "h-partfail[good]"], sorted(times)
        assert times["d-slow"] >= 0.3, times
        assert "a-pass" not in "".join(buf) and "b-fail" in "".join(buf), "quiet prints failures only"
        # THE RUN-ONCE CHECK, with parts: a part that did not run, or ran twice, stops the run (no summary line,
        # which run-tests.sh reports as a failure), and so does a part list nobody asked for.
        for drop, want_msg in ((lambda r: [k for k in r if k[1] != "y"], "g-parts[y] ran 0 times"),
                               (lambda r: r + [k for k in r if k[1] == "x"], "g-parts[x] ran 2 times"),
                               (lambda r: r + [(r[0][0], "z")], "ran 1 times (planned no)")):
            try:
                run_pool(discover(d), 2, [].append, _ran_filter=drop)
                raise AssertionError("the run-once check let a bad run through: " + want_msg)
            except SystemExit as e:
                assert want_msg in str(e), (want_msg, str(e))
        tools = discover(d)
        try:
            check_ran(tools, [(t, None) for t in tools[1:]], {}, [(t, None) for t in tools[1:]])
            raise AssertionError("a tool with no jobs must fail the count")
        except SystemExit as e:
            assert "%d tools found but %d ran" % (len(tools), len(tools) - 1) in str(e), str(e)
        # the part list's own rules: never empty, plain words, no repeats, and its exit code counts
        assert parse_parts(0, "a\n\nb-2\n") == (["a", "b-2"], None)
        assert parse_parts(0, " \n")[0] is None and parse_parts(1, "a\n")[0] is None
        assert parse_parts(0, "a\na\n")[1] == "a part is listed twice"
        assert parse_parts(0, "Traceback (most recent call last):\n")[0] is None
        # parts first, round by round (a small tool's heavy first part is not queued behind a big tool's
        # second), then whole tools, larger first
        sizes = {"big": 9, "small": 1, "w1": 5, "w2": 7}
        assert job_order([("w1", None), ("big", "p"), ("big", "q"), ("small", "heavy"), ("small", "light"),
                          ("w2", None)], size=sizes.get) == \
            [("big", "p"), ("small", "heavy"), ("big", "q"), ("small", "light"), ("w2", None), ("w1", None)]
        assert not has_parts(os.path.join(d, "a-pass")) and has_parts(os.path.join(d, "g-parts"))
        assert summary(6, 4, 2, 3, ["b-fail", "c-silent"]) == \
            "selftest_pool: ran 6 pass 4 fail 2 jobs 3 failed: b-fail c-silent\n"
        assert summary(1, 1, 0, 1, []).endswith("failed: -\n")
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print("selftest ok - discovery, pass/fail/silent crash, one TMPDIR each, -j 1 and -j 3 agree, "
          "parts run once each")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="run every bin/ tool's --selftest, N at a time")
    ap.add_argument("-j", "--jobs", type=int, default=None)
    ap.add_argument("-q", "--quiet", action="store_true")
    ap.add_argument("--bin", default=BIN)
    ap.add_argument("--times", metavar="FILE", default=None,
                    help="also write each job's seconds, by name, to FILE as JSON (for tuning the order)")
    ap.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    jobs = a.jobs if a.jobs and a.jobs > 0 else default_jobs()
    tools = discover(a.bin)
    out = sys.stdout
    times = {} if a.times else None
    start = time.time()
    p, f, names = run_pool(tools, jobs, lambda s: (out.write(s), out.flush()), a.quiet, times=times)
    if a.times:
        import json
        with open(a.times, "w", encoding="utf-8") as fh:
            json.dump({"wall": round(time.time() - start, 1), "jobs": jobs, "times": times}, fh,
                      indent=1, sort_keys=True)
    out.write(summary(len(tools), p, f, jobs, names))
    return 1 if f else 0


if __name__ == "__main__":
    sys.exit(main())
