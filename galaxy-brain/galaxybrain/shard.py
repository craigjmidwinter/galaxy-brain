"""`gb shard`: run one named test suite as N command jobs and merge the results into one line.

A CLIENT OF EXISTING ROUTES. It plans locally, posts each shard through `dispatch.post` (the
path `gb post` uses), waits on the bus for each job's terminal event, reads each shard's
artifact, and merges. No route, event kind or daemon behaviour is new: a shard is an ordinary
command job, and the runner neither knows nor cares that it is one of several.

THE COUNT IS THE POINT. A sharded run that silently ran fewer tests looks exactly like a green
one: every shard exits 0 and the merged line says "0 failures". So the plan records how many
tests the UNSHARDED suite holds at that ref and how many each shard was given, and the merge
fails unless every shard ran exactly its share and the shares sum to the whole. A module that
fell between two shards, a shard that crashed after loading, a runner that ran a stale tree:
each shows up as a count that does not add up, and each is a FAIL with the shard named.

HOW A SHARD'S RESULT COMES BACK. The runner hashes the declared artifact off its own disk and
puts the sha256 on the `job-done`/`job-failed` event. No route serves an artifact's bytes, so
the shard wrapper also prints the artifact's exact bytes as one marker line in the job's log,
and the conductor reads them from the job's worktree when the job ran here, or else from the
log (on disk here, or over the runner's existing `GET /api/jobs/<id>/log`). Whatever the
source, the bytes must hash to the sha256 the runner reported, or the shard is unreadable,
which is a FAIL: "it printed something plausible" is not evidence.

THE WRAPPER TRAVELS IN THE ARGV. Each job runs `python3 -c <WRAPPER> <config json>`, so a shard
works in any repository at any ref, including one that has never heard of Galaxy Brain. The
wrapper is standard library only and gives its test process a TMPDIR of its own, so two
shards on one machine never share a temp directory.

Python 3.8, stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time

#: The suites `gb shard` knows by name: (kind, directory inside the repo, start directory).
SUITES = {
    "galaxy-brain": ("python", "galaxy-brain", "tests"),
    "minds-eye": ("python", "minds-eye", "tests"),
}
KINDS = ("python", "playwright")
MARKER = "GB-SHARD-RESULT "
#: The TTL a cloud machine started for a shard gets, by default (`--shard-ttl`). The shard's job timeout is this less the
#: boot margin, and the autoscaler sizes a machine to its jobs' timeout plus that margin (cloud/autoscale.py rule 8), so a
#: shard's machine lives `--shard-ttl` and the Governor reserves that, not the cloud file's long `ttl_hours`.
DEFAULT_SHARD_TTL_S = 30 * 60

#: Runs in the job's worktree on the runner. Standard library only, and self-contained: it
#: cannot import Galaxy Brain, because the repository at that ref may not contain it.
WRAPPER = r'''
import json, os, shutil, subprocess, sys, tempfile, time
cfg = json.loads(sys.argv[1])
CHILD = """
import json, sys, unittest
cfg = json.loads(sys.argv[1])
sys.path.insert(0, cfg["start"])
suite = unittest.defaultTestLoader.loadTestsFromNames(cfg["modules"])
r = unittest.TextTestRunner(stream=sys.stderr, verbosity=1).run(suite)
with open(cfg["counts"], "w") as f:
    json.dump({"tests": r.testsRun, "failures": len(r.failures) + len(r.unexpectedSuccesses),
               "errors": len(r.errors), "skipped": len(r.skipped),
               "failed": [t.id() for t, _ in (r.failures + r.errors)][:20]}, f)
sys.exit(0 if r.wasSuccessful() else 1)
"""
top = os.getcwd()
tmp = tempfile.mkdtemp(prefix="gb-shard-%d-" % cfg["index"])
env = dict(os.environ, TMPDIR=tmp, TMP=tmp, TEMP=tmp)
counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
t0 = time.time()
try:
    where = os.path.join(top, cfg["dir"])
    if cfg["kind"] == "python":
        child = dict(start=os.path.join(where, cfg["start"]), modules=cfg["modules"],
                     counts=os.path.join(tmp, "counts.json"))
        rc = subprocess.call([sys.executable, "-c", CHILD, json.dumps(child)], cwd=where, env=env)
        try:
            with open(child["counts"]) as f:
                counts.update(json.load(f))
        except (OSError, ValueError):
            pass
    else:
        argv = cfg.get("argv") or ["npx", "playwright", "test"]
        argv = argv + ["--shard=%d/%d" % (cfg["index"], cfg["of"]), "--reporter=json"]
        p = subprocess.run(argv, cwd=where, env=env, stdout=subprocess.PIPE)
        rc = p.returncode
        try:
            st = json.loads(p.stdout.decode("utf-8", "replace")).get("stats") or {}
            counts.update(tests=sum(int(st.get(k) or 0) for k in
                                    ("expected", "unexpected", "flaky", "skipped")),
                          failures=int(st.get("unexpected") or 0),
                          skipped=int(st.get("skipped") or 0))
        except (ValueError, AttributeError):
            pass
finally:
    shutil.rmtree(tmp, ignore_errors=True)
result = dict(counts, shard=cfg["index"], of=cfg["of"], kind=cfg["kind"], rc=rc,
              secs=round(time.time() - t0, 1), tmpdir_private=True)
line = json.dumps(result, sort_keys=True)
out = os.path.join(top, cfg["out"])
os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
with open(out, "w") as f:
    f.write(line + "\n")
print("GB-SHARD-RESULT " + line, flush=True)
sys.exit(rc if rc else 0)
'''

#: The planner: imported in a subprocess so the suite's modules never load into `gb` itself.
_COUNT = r'''
import json, sys, unittest
start = sys.argv[1]
sys.path.insert(0, start)
loader = unittest.TestLoader()
per = {}
by_module = loader.loadTestsFromModule
def counted(module, *args, **kwargs):
    # Credit a module with what loading IT yields, which is what the shard's
    # loadTestsFromNames will run: a TestCase imported from another module runs twice.
    found = by_module(module, *args, **kwargs)
    n = found.countTestCases()
    if n:
        per[module.__name__] = per.get(module.__name__, 0) + n
    return found
loader.loadTestsFromModule = counted
suite = loader.discover(start, top_level_dir=start)
def failed(s):
    for t in s:
        if isinstance(t, unittest.TestSuite):
            failed(t)
        elif t.id().startswith("unittest.loader._FailedTest."):
            mod = t.id().rsplit(".", 1)[1]
            per[mod] = per.get(mod, 0) + 1
failed(suite)
print(json.dumps({"total": suite.countTestCases(), "modules": per}))
'''


class ShardError(Exception):
    """A refusal before anything was posted (bad suite, ref not in the checkout, plan failed)."""


def resolve_suite(name):
    """`(kind, dir, start)` for a suite name: a known name, `python:<dir>[:<start>]` or
    `playwright:<dir>`."""
    if name in SUITES:
        return SUITES[name]
    kind, _, rest = name.partition(":")
    if kind not in KINDS or not rest:
        raise ShardError("unknown suite %r: known are %s, or python:<dir>[:<start>], "
                         "playwright:<dir>" % (name, ", ".join(sorted(SUITES))))
    where, _, start = rest.partition(":")
    if where.startswith("/") or ".." in where.split("/"):
        raise ShardError("the suite directory must be relative to the repo, got %r" % where)
    return kind, where, (start or "tests") if kind == "python" else ""


def export_ref(checkout, ref, subdir, dest):
    """Extract `subdir` of `ref` from a local checkout into `dest` with `git archive`: the
    plan is made from the ref the shards will run, never from a working tree that may differ."""
    try:
        subprocess.run(["git", "-C", checkout, "cat-file", "-e", ref + "^{commit}"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        raise ShardError("%s is not a commit in %s (fetch it first)" % (ref, checkout))
    tar_path = os.path.join(dest, "suite.tar")
    with open(tar_path, "wb") as handle:
        proc = subprocess.run(["git", "-C", checkout, "archive", "--format=tar", ref, "--", subdir],
                              stdout=handle, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise ShardError("git archive %s -- %s failed: %s"
                         % (ref, subdir, proc.stderr.decode("utf-8", "replace").strip()))
    tree = os.path.join(dest, "tree")
    with tarfile.open(tar_path) as archive:
        for member in archive.getmembers():
            if member.name.startswith("/") or ".." in member.name.split("/"):
                raise ShardError("refusing an archive member outside the tree: %r" % member.name)
        if hasattr(tarfile, "data_filter"):           # 3.12+, and the 3.8-3.11 security releases
            archive.extractall(tree, filter="data")
        else:
            archive.extractall(tree)
    return tree


#: Planning runs the ref's own code on THIS machine (discovery imports every test module; playwright
#: evaluates its config), so it gets a bounded time and only these variables from the environment:
#: no tokens, no real HOME (Bosun R2 on gb shard, 2026-12-06).
PLAN_TIMEOUT_S = 300
PLAN_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT", "PATHEXT", "COMSPEC")


def plan_env(scratch):
    """The environment a planning child runs in: PATH and locale from ours, and HOME, TMPDIR and both
    state homes pointed at `scratch`, so ref code run at plan time sees no credential and no real state."""
    env = dict((k, os.environ[k]) for k in PLAN_ENV_KEEP if k in os.environ)
    env.update(HOME=scratch, USERPROFILE=scratch, TMPDIR=scratch, TEMP=scratch, TMP=scratch,
               GB_STATE=scratch, FABRIC_STATE=scratch,
               npm_config_offline="true",          # npm and npx resolve from the tree, never a registry (Bosun D)
               GB_BUS=os.path.join(scratch, "bus.jsonl"), FABRIC_BUS=os.path.join(scratch, "bus.jsonl"))
    return env


#: after the child has exited, how long its group's leftovers may take to close the pipes
PIPE_DRAIN_S = 5


def run_bounded(argv, cwd=None, env=None, stdout=None, stderr=None, timeout=None):
    """`subprocess.run` for planning, whose timeout ends the WHOLE tree: the child leads its own process
    group (POSIX) and a timeout kills the group, so a test module's or npx's own children cannot outlive
    it (Daisy n2: subprocess.run kills only the child, and node grandchildren kept running). Windows
    has no process groups here: the child is killed, as before. Raises `subprocess.TimeoutExpired`."""
    posix = os.name == "posix"
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=stdout, stderr=stderr, start_new_session=posix)

    def kill_group():
        if posix:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass

    def give_up():
        # wait(), then close the pipes: never read them to EOF. A grandchild that left the group (its own
        # session) can hold a pipe open for ever (Bosun F4 on d398a007).
        kill_group()
        proc.kill()
        proc.wait()
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        return subprocess.TimeoutExpired(argv, timeout)

    # Read in short steps, so a child that EXITS while a helper of its group still holds a pipe is seen at
    # once: then the group is ended and what is left is read with a bound. One long communicate() would sit
    # out the whole timeout on that pipe and report a clean exit as a timeout (Daisy B1 on d320e301).
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        step = 0.5 if deadline is None else max(0.0, min(0.5, deadline - time.monotonic()))
        try:
            out, err = proc.communicate(timeout=step)
            break
        except subprocess.TimeoutExpired:
            if proc.poll() is not None:
                kill_group()
                try:
                    out, err = proc.communicate(timeout=PIPE_DRAIN_S)
                    break
                except subprocess.TimeoutExpired:
                    raise give_up()
            if deadline is not None and time.monotonic() >= deadline:
                raise give_up()
    # A clean exit can leave the group's other members running (a module's helper, npx's node): end them too
    # (Bosun F5 on d398a007). The group is the child's own, made by start_new_session, so this reaches nothing else.
    kill_group()
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def count_python(where, start):
    """`{"total": n, "modules": {module: n}}` for the unittest suite in `where/start`, by
    discovery in a child process with its own TMPDIR and state homes, so planning cannot touch
    real state. It runs from `where`, as the shard's wrapper does (and as the suite's own
    `cd <dir> && python3 -m unittest discover -s <start>` does), so a test module that imports
    the package from the working directory counts here exactly as it runs there."""
    scratch = tempfile.mkdtemp(prefix="gb-shard-plan-")
    try:
        proc = run_bounded([sys.executable, "-c", _COUNT, os.path.join(where, start)], cwd=where,
                           env=plan_env(scratch), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=PLAN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise ShardError("could not count the suite: discovery ran past %ds" % PLAN_TIMEOUT_S)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if proc.returncode != 0:
        raise ShardError("could not count the suite: %s"
                         % proc.stderr.decode("utf-8", "replace").strip()[-400:])
    return json.loads(proc.stdout.decode("utf-8"))


def count_playwright(where, run=run_bounded):
    """The unsharded test count from `npx --no-install playwright test --list` ("Total: N tests in M
    files"). --no-install: a tree with no playwright installed is refused, never fetched from a registry."""
    scratch = tempfile.mkdtemp(prefix="gb-shard-plan-")
    try:
        proc = run(["npx", "--no-install", "playwright", "test", "--list"], cwd=where, env=plan_env(scratch),
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=PLAN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise ShardError("could not count the playwright suite: it ran past %ds" % PLAN_TIMEOUT_S)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    match = re.search(r"Total:\s+(\d+)\s+tests?", proc.stdout.decode("utf-8", "replace"))
    if proc.returncode != 0 or not match:
        raise ShardError("could not count the playwright suite (npx --no-install playwright test --list)")
    return int(match.group(1))


def balance(per_module, n):
    """Split modules into n shards by test count: largest first onto the lightest shard.
    Deterministic (ties break on the name), so the same ref always gives the same plan."""
    shards = [{"modules": [], "tests": 0} for _ in range(n)]
    for module, count in sorted(per_module.items(), key=lambda kv: (-kv[1], kv[0])):
        lightest = min(range(n), key=lambda i: (shards[i]["tests"], i))
        shards[lightest]["modules"].append(module)
        shards[lightest]["tests"] += count
    for shard in shards:
        shard["modules"].sort()
    return shards


def plan(suite, n, checkout, ref, count_pw=None):
    """The plan: what every shard runs and how many tests each must report.

    Python shards by module; Playwright by its own `--shard=i/n`, which only Playwright can
    split, so only the total is known in advance there and per-shard counts are not checked."""
    if not isinstance(n, int) or n < 1:
        raise ShardError("--shards must be a positive number")
    kind, where, start = resolve_suite(suite)
    tmp = tempfile.mkdtemp(prefix="gb-shard-ref-")
    try:
        tree = export_ref(checkout, ref, where, tmp)
        base = os.path.join(tree, where)
        if kind == "python":
            counted = count_python(base, start)
            if not counted["modules"]:
                raise ShardError("no tests found in %s/%s at %s" % (where, start, ref[:12]))
            if n > len(counted["modules"]):
                raise ShardError("--shards %d is more than the %d test modules"
                                 % (n, len(counted["modules"])))
            shards = balance(counted["modules"], n)
            total = counted["total"]
        else:
            total = (count_pw or count_playwright)(base)
            shards = [{"modules": [], "tests": None} for _ in range(n)]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for i, shard in enumerate(shards, 1):
        shard.update(index=i, artifact="out/shard-%d.json" % i)
    return {"suite": suite, "kind": kind, "dir": where, "start": start, "ref": ref,
            "of": n, "total": total, "shards": shards}


def shard_argv(the_plan, shard, python="python3"):
    """The command job's argv: the wrapper and its config, nothing that needs the repo."""
    cfg = {"kind": the_plan["kind"], "dir": the_plan["dir"], "start": the_plan["start"],
           "modules": shard["modules"], "index": shard["index"], "of": the_plan["of"],
           "out": shard["artifact"]}
    return [python, "-c", WRAPPER, json.dumps(cfg, sort_keys=True)]


#: Placement floors (`--max-load`, `--min-free-gb`, measured on each runner's last `runner-health`).
#: A node over the load ceiling or under the memory floor gets no shard: a suite sent to a saturated
#: machine is slow at best, and on a box short of memory it fails tests that are not broken.
DEFAULT_MAX_LOAD = 1.0              # one-minute load per core
DEFAULT_MIN_FREE_GB = 1.5           # available memory
#: A health line older than two of the runner's 300 s periods (plus a minute) is not a measurement.
HEALTH_MAX_AGE_S = 2 * 300 + 60


def _gb(n):
    return "%.1f GB" % (n / float(1 << 30))


def measure(fab, ts, now, max_age_s=HEALTH_MAX_AGE_S):
    """`(load_per_cpu, mem_available_bytes or None, why_not)` from one runner's health payload."""
    if not isinstance(fab, dict):
        return None, None, "no runner-health line on the bus"
    age = now - int(ts or 0)
    if age > max_age_s:
        return None, None, "its last runner-health is %ds old (over %ds)" % (age, max_age_s)
    load1 = fab.get("load1")
    if not isinstance(load1, (int, float)):
        return None, None, "its runner-health has no load1"
    cpus = fab.get("cpus")
    cpus = cpus if isinstance(cpus, int) and cpus > 0 else 1      # an older runner: read its load as one core's
    mem = fab.get("mem_available_bytes")
    return float(load1) / cpus, (mem if isinstance(mem, int) else None), ""


def place(nodes, n, health, now=None, max_load=DEFAULT_MAX_LOAD, min_free_gb=DEFAULT_MIN_FREE_GB,
          max_age_s=HEALTH_MAX_AGE_S):
    """Which of `nodes` each of `n` shards goes to, by MEASURED load and free memory, never by the
    order the nodes were given in. `health(name)` is that runner's last `runner-health` event.

    A node is refused when its health line is missing or stale, its load per core is over
    `max_load`, or its available memory is under `min_free_gb` (a node that does not report
    memory, macOS or Windows, is judged on load alone and the plan says so). Each shard then goes to
    the eligible node with the lowest load per core counting the shards already given to it (one
    shard is one busy core). Returns `(assignment, notes, refused)`; raises `ShardError` when no
    node is eligible."""
    now = time.time() if now is None else now
    floor = int(min_free_gb * (1 << 30))
    eligible, notes, refused = {}, {}, {}
    for name in dict.fromkeys(nodes):
        ev = health(name) or {}
        fab = ev.get("fab") if isinstance(ev, dict) else None
        cpus = (fab or {}).get("cpus")
        cpus = cpus if isinstance(cpus, int) and cpus > 0 else 1
        per_cpu, mem, why = measure(fab, ev.get("ts") if isinstance(ev, dict) else 0, now, max_age_s)
        if not why and per_cpu > max_load:
            why = "load %.2f per core (over %.2f)" % (per_cpu, max_load)
        if not why and mem is not None and mem < floor:
            why = "%s available (under %s)" % (_gb(mem), _gb(floor))
        if why:
            refused[name] = why
            continue
        eligible[name] = [float(fab["load1"]), cpus]
        notes[name] = "load %.2f per core, %s" % (per_cpu, _gb(mem) + " available" if mem is not None
                                                   else "memory not reported")
    if not eligible:
        raise ShardError("no node is fit for a shard: " + "; ".join(
            "%s: %s" % (name, why) for name, why in refused.items()))
    order = list(eligible)
    assignment = []
    for _ in range(n):
        name = min(order, key=lambda k: ((eligible[k][0] + 1) / eligible[k][1], order.index(k)))
        eligible[name][0] += 1
        assignment.append(name)
    return assignment, notes, refused


def bus_health(name):
    """The default `health` for `place`: the runner's last `runner-health` event from the bus tail."""
    from . import dispatch
    return dispatch.last_runner_health(name, whole=True)


def post_all(the_plan, repo, nodes, selectors, timeout_s, post, python="python3"):
    """Post one command job per shard, shard i to `nodes[i]` (from `place`; a shorter list is dealt
    round-robin). Returns `(jobs, problems)`;
    a shard that was not queued is a problem, and nothing is waited on when there is one."""
    jobs, problems = [], []
    for i, shard in enumerate(the_plan["shards"]):
        select = dict(selectors or {})
        if nodes:
            select["node"] = nodes[i % len(nodes)]
        result = post(repo=repo, ref=the_plan["ref"], command=shard_argv(the_plan, shard, python),
                      selectors=select, artifact=shard["artifact"], timeout_s=timeout_s)
        if result.get("outcome") != "queued":
            problems.append("shard %d: %s (%s)" % (shard["index"], result.get("outcome"),
                                                    result.get("reason") or "no reason"))
            continue
        assignee = result.get("assignee") or {}
        jobs.append({"index": shard["index"], "job_id": result["job_id"],
                     "node": assignee.get("name") or "", "fingerprint": assignee.get("fingerprint") or ""})
    return jobs, problems


def wait(job_ids, read_from, offset, deadline_s, poll_s=1.0, clock=time.time, sleep=time.sleep, origins=None):
    """`{job_id: terminal event}` from the bus, reading forward from `offset`. Stops at the
    deadline with whatever finished; a job missing from the answer is reported, never assumed.

    WHOSE ANSWER COUNTS (the security review's N5). `origins` maps a job_id to the set of `origin` names its answer may
    carry: the conductor's mirror stamps every line it copies from a runner with that runner's peer name, so a line
    stamped with ANOTHER origin was written on another machine and cannot be the assignee's answer (a runner refusing a
    forged line names whatever job_id the forger chose). A line with no `origin` was written on this machine's own bus
    (the conductor's own runner, or one sharing its state home) and is accepted as before. A job missing from `origins`
    (or `origins=None`) accepts any origin, as before. A refusal marked `recorded: false` is a forgery notice, never a
    job's terminal answer (events.is_terminal_job_event), whoever sent it."""
    from . import bus, events                         # lazily, like every other galaxybrain import here
    wanted, found = set(job_ids), {}
    origins = origins or {}
    deadline = clock() + deadline_s
    while True:
        text, offset = read_from(offset)
        for raw in bus.split_lines(text):          # "\n" only: a raw U+2028/U+0085 inside a line is not a line end
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            job = event.get("job") if isinstance(event, dict) else None
            job_id = job.get("job_id") if isinstance(job, dict) else None
            if job_id not in wanted or not events.is_terminal_job_event(event):
                continue
            origin = event.get("origin")
            allowed = origins.get(job_id)
            if origin is not None and allowed is not None and origin not in allowed:
                continue                              # another machine's line about this job: not its answer
            found.setdefault(job_id, event)
        if wanted <= set(found) or clock() >= deadline:
            return found
        sleep(poll_s)


def expected_origins(jobs, peers=None):
    """`{job_id: {origin names}}` for `wait`: the names the conductor's mirror stamps on the assignee's lines. That is
    the peer record whose fingerprint is the assignee's (`federation.inventory_peers`), plus the assignee's name (the
    inventory and the peer record name a machine the same way). An assignee no peer record knows keeps its name only."""
    if peers is None and any(job.get("fingerprint") for job in jobs):
        try:
            from . import federation
            peers, _problems = federation.inventory_peers()
        except Exception:                             # noqa: BLE001 -- no peer list is a narrower set, never a wider one
            peers = []
    by_fp = {}
    for p in peers or []:
        if isinstance(p, dict) and p.get("fingerprint") and p.get("name"):
            by_fp.setdefault(str(p["fingerprint"]), set()).add(str(p["name"]))
    out = {}
    for job in jobs:
        names = set(by_fp.get(str(job.get("fingerprint") or ""), ()))
        if job.get("node"):
            names.add(str(job["node"]))
        out[job["job_id"]] = names
    return out


def _matching(text, sha):
    """The marker line in `text` whose bytes (with its newline) hash to `sha`, parsed."""
    for line in (text or "").splitlines():
        if line.startswith(MARKER):
            body = line[len(MARKER):]
            if hashlib.sha256((body + "\n").encode("utf-8")).hexdigest() == sha:
                return json.loads(body)
    return None


def read_result(event, local_log, remote_log):
    """`(result, source)` or `(None, why)` for one shard's terminal event.

    The worktree first (the job ran on this machine), then the log here, then the runner's
    log over `GET /api/jobs/<id>/log`. Every source must hash to the runner's sha256."""
    job = event.get("job") or {}
    sha = job.get("artifact_sha256") or ""
    if not sha:
        return None, "%s with no artifact (%s)" % (event.get("state"), job.get("reason") or
                                                  event.get("msg") or "no reason")
    path = os.path.join(job.get("worktree") or "", job.get("artifact") or "")
    if job.get("worktree") and os.path.isfile(path):
        with open(path, "rb") as handle:
            raw = handle.read()
        if hashlib.sha256(raw).hexdigest() == sha:
            return json.loads(raw.decode("utf-8")), "worktree"
    for source, fetch in (("log", local_log), ("runner log", remote_log)):
        try:
            text = fetch(job.get("job_id"), job)
        except Exception as exc:                       # an absence, reported below
            text, why = None, "%s: %s" % (source, exc)
        else:
            why = ""
        found = _matching(text, sha)
        if found is not None:
            return found, source
    return None, "no copy of the artifact hashes to %s%s" % (sha[:12], (" (%s)" % why) if why
                                                             else "")


def merge(the_plan, jobs, results):
    """`(ok, line, detail)`: one merged line, and a reason per shard that failed or lost tests."""
    problems = []
    tests = failures = errors = skipped = 0
    slowest = 0.0
    by_index = dict((j["index"], j) for j in jobs)
    for shard in the_plan["shards"]:
        i = shard["index"]
        result, why = results.get(i, (None, "not posted"))
        if result is None:
            problems.append("shard %d: %s" % (i, why))
            continue
        tests += int(result.get("tests") or 0)
        failures += int(result.get("failures") or 0)
        errors += int(result.get("errors") or 0)
        skipped += int(result.get("skipped") or 0)
        slowest = max(slowest, float(result.get("secs") or 0))
        if result.get("rc"):
            problems.append("shard %d: exit %s" % (i, result.get("rc")))
        if result.get("failures") or result.get("errors"):
            named = result.get("failed") or []
            problems.append("shard %d: %s failure(s), %s error(s)%s"
                            % (i, result.get("failures") or 0, result.get("errors") or 0,
                               (": " + ", ".join(str(n) for n in named[:20])) if named else ""))
        if shard["tests"] is not None and result.get("tests") != shard["tests"]:
            problems.append("shard %d on %s: ran %s of its %d tests"
                            % (i, by_index.get(i, {}).get("node") or "?", result.get("tests"),
                               shard["tests"]))
    if tests != the_plan["total"] and not any("not posted" in p for p in problems):
        problems.append("the shards ran %d tests, the unsharded suite has %d (%+d)"
                        % (tests, the_plan["total"], tests - the_plan["total"]))
    elif tests != the_plan["total"]:
        problems.append("the shards ran %d tests, the unsharded suite has %d"
                        % (tests, the_plan["total"]))
    ok = not problems
    line = ("gb shard: %s, %s at %s: %d shards, %d tests (unsharded %d), %d failures, %d errors, "
            "%d skipped, slowest shard %ss"
            % ("ok" if ok else "FAIL", the_plan["suite"], the_plan["ref"][:12], the_plan["of"],
               tests, the_plan["total"], failures, errors, skipped, slowest))
    return ok, line, problems


def shard_timeout(shard_ttl_s):
    """The job timeout for a shard whose machine may live `shard_ttl_s`: that less the boot margin."""
    from .cloud.autoscale import BOOT_MARGIN_S
    timeout = int(shard_ttl_s) - BOOT_MARGIN_S
    if timeout < 60:
        raise ShardError("--shard-ttl must leave at least a minute after the %ds boot margin, got %ds"
                         % (BOOT_MARGIN_S, int(shard_ttl_s)))
    return timeout


def execute(the_plan, repo, nodes, selectors, shard_ttl_s, post, read_from, start_offset,
            local_log, remote_log, cancel=None, poll_s=1.0, clock=time.time, sleep=time.sleep,
            python="python3", peers=None):
    """Post every shard, wait for every one, read every result, merge. `(ok, line, problems, jobs)`."""
    timeout_s = shard_timeout(shard_ttl_s)
    jobs, problems = post_all(the_plan, repo, nodes, selectors, timeout_s, post, python)
    if problems:
        for job in jobs:                              # nothing half-run: the ones that did queue are withdrawn
            if cancel is not None:
                cancel(job["job_id"], "gb shard: another shard could not be placed")
        return False, "gb shard: FAIL, %s at %s: not every shard could be placed" % (
            the_plan["suite"], the_plan["ref"][:12]), problems, jobs
    try:
        finished = wait([j["job_id"] for j in jobs], read_from, start_offset,
                        shard_ttl_s + 120, poll_s=poll_s, clock=clock, sleep=sleep,
                        origins=expected_origins(jobs, peers))
    except BaseException as exc:                      # Ctrl-C, or the bus read failing: either way nothing stays queued (Daisy S1)
        withdraw(jobs, {}, cancel, "gb shard: interrupted" if isinstance(exc, KeyboardInterrupt)
                 else "gb shard: the wait failed (%s)" % type(exc).__name__)
        raise
    # A shard left queued would stay unmet work for every later pass, and once an autoscaler acts on
    # unmet work, a machine started for nobody (Bosun R3). So nothing outlives the wait.
    withdraw(jobs, finished, cancel, "gb shard: did not finish within %ds" % (shard_ttl_s + 120))
    results = {}
    for job in jobs:
        event = finished.get(job["job_id"])
        if event is None:
            results[job["index"]] = (None, "%s did not finish within %ds" % (job["job_id"], shard_ttl_s + 120))
        else:
            results[job["index"]] = read_result(event, local_log, remote_log)
    ok, line, merged = merge(the_plan, jobs, results)
    return ok, line, merged, jobs


def withdraw(jobs, finished, cancel, why):
    """Cancel every job in `jobs` with no terminal event in `finished`. A cancel that fails is said on
    stderr and does not stop the others."""
    if cancel is None:
        return
    for job in jobs:
        if job["job_id"] in finished:
            continue
        try:
            cancel(job["job_id"], why)
        except Exception as exc:                      # one failed cancel must not leave the rest queued
            print("gb shard: could not cancel %s: %s" % (job["job_id"], exc), file=sys.stderr)


def default_local_log(job_id, _job):
    """The job's log on THIS machine, when it ran here (the runner writes it before the result)."""
    from . import claim
    with open(claim.log_path(job_id), "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def default_remote_log(job_id, job):
    """The job's log from the runner that ran it, over its existing `GET /api/jobs/<id>/log`."""
    from . import addresses, federation, transport
    fingerprint = str((job.get("assignee") or {}).get("fingerprint") or "")
    peers, _problems = federation.inventory_peers()
    peer = dict((p.get("fingerprint"), p) for p in peers).get(fingerprint)
    if not peer:
        raise ShardError("no address for the runner %s" % (fingerprint or "(none named)"))
    return addresses.fetch_with_failover(peer, transport.fetch_job_log, job_id)
