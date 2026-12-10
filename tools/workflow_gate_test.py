#!/usr/bin/env python3
"""Every GitHub-hosted job runs only on the PUBLIC repository or by hand, so the private tree cannot bill a job.

WHY. The private repository carries the same .github/workflows/ as the public one, because the
public snapshot is cut from it. Hosted runners are free on the public repository and billed on the private one, where
they are off by decision (2026-12-01, cost). So every job carries, at job level,

    if: github.event.repository.private == false || github.event_name == 'workflow_dispatch'

alone, or as the first conjunct of a longer condition: `(<that>) && <the job's own condition>`. On the private tree a
push or pull request then creates only skipped jobs, which are not billed. It asks whether the repository is PUBLIC
(the billing line itself) rather than naming it: no owner name in code (f3's handle class), and a rename cannot
silently turn CI off. A public fork runs it on its own free minutes, as any public repository would. A workflow_call (release.yml -> ci.yml)
sees the caller's event, so a manual release still runs the whole matrix.

Exempt, and said so in the output: a job on a self-hosted runner (not billed by GitHub), and every job of a workflow
whose only triggers are workflow_dispatch and workflow_call (it can only start by hand).

Stdlib only (the runners' Python has no YAML library guaranteed): workflow files here are written in the plain block
style this reads, `on:` and `jobs:` at column 0, job names at two spaces, job keys at four. A file this cannot read is
a failure, never a pass. `--selftest` is not needed: the fault cases below run first, every time.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")
GATE = "github.event.repository.private == false || github.event_name == 'workflow_dispatch'"
BY_HAND = {"workflow_dispatch", "workflow_call"}


def _strip(expr):
    expr = expr.strip()
    if expr.startswith("${{") and expr.endswith("}}"):
        expr = expr[3:-2].strip()
    if len(expr) >= 2 and expr[0] == expr[-1] and expr[0] in "\"'" and expr.count(expr[0]) == 2:
        expr = expr[1:-1].strip()
    return expr


def gated(expr):
    """True when a job-level `if:` is the gate, alone or as the first conjunct `(<gate>) && ...`."""
    e = _strip(expr)
    return e == GATE or e.startswith("(%s) &&" % GATE)


def parse(text):
    """`(triggers, {job: {"if": str|None, "runs-on": str}})`, or raise ValueError when the shape is not readable."""
    lines = text.splitlines()
    triggers, jobs = set(), {}
    section, job = None, None
    for raw in lines:
        line = raw.split(" #")[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip():
            continue
        if not line.startswith(" "):
            key, _sep, rest = line.partition(":")
            key = key.strip().strip("\"'")
            section, job = key, None
            if key in ("on", "true") and rest.strip():
                inline = rest.strip().strip("[]")
                triggers.update(t.strip() for t in inline.split(",") if t.strip())
            continue
        if section in ("on", "true"):
            m = re.match(r"^  ([A-Za-z_]+):", line)
            if m:
                triggers.add(m.group(1))
        elif section == "jobs":
            m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
            if m:
                job = m.group(1)
                jobs[job] = {"if": None, "runs-on": ""}
                continue
            m = re.match(r"^    (if|runs-on):\s*(.*)$", line)
            if m and job:
                jobs[job][m.group(1)] = m.group(2)
    if not jobs:
        raise ValueError("no jobs found")
    if not triggers:
        raise ValueError("no triggers found")
    return triggers, jobs


def problems(name, text):
    """Each ungated, billable job in one workflow file, as `file: job: why`."""
    try:
        triggers, jobs = parse(text)
    except ValueError as exc:
        return ["%s: unreadable (%s)" % (name, exc)]
    if triggers <= BY_HAND:
        return []
    out = []
    for job, keys in jobs.items():
        if "self-hosted" in (keys["runs-on"] or ""):
            continue
        if keys["if"] is None:
            out.append("%s: %s: no job-level if (needs the public-repository gate)" % (name, job))
        elif not gated(keys["if"]):
            out.append("%s: %s: if does not start with the public-repository gate: %s" % (name, job, keys["if"]))
    return out


FAULTS = [
    ("a job with no if", "on:\n  push:\njobs:\n  a:\n    runs-on: ubuntu-latest\n", 1),
    ("a job whose if is something else", "on:\n  push:\njobs:\n  a:\n    if: github.ref == 'x'\n    runs-on: ubuntu-latest\n", 1),
    ("the gate in a step only, not the job", "on:\n  push:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"
     "      - if: %s\n" % GATE, 1),
    ("an unreadable file", "name: x\n", 1),
]
FINE = [
    ("the gate", "on:\n  push:\njobs:\n  a:\n    if: %s\n    runs-on: ubuntu-latest\n" % GATE),
    ("the gate in ${{ }}", "on:\n  push:\njobs:\n  a:\n    if: ${{ %s }}\n    runs-on: ubuntu-latest\n" % GATE),
    ("the gate merged with the job's own", "on:\n  push:\njobs:\n  a:\n    if: (%s) && github.ref == 'x'\n" % GATE),
    ("self-hosted", "on:\n  push:\njobs:\n  a:\n    runs-on: [self-hosted, macOS]\n"),
    ("dispatch-only workflow", "on:\n  workflow_dispatch:\njobs:\n  a:\n    runs-on: ubuntu-latest\n"),
]


def main():
    bad = []
    for label, text, want in FAULTS:
        if len(problems("fault", text)) != want:
            bad.append("the check did not fire on %s" % label)
    for label, text in FINE:
        got = problems("fine", text)
        if got:
            bad.append("the check fired on %s: %s" % (label, got))
    if bad:
        print("workflow_gate_test: FAIL (fault test)\n  " + "\n  ".join(bad))
        return 1
    files = sorted(f for f in os.listdir(WORKFLOWS) if f.endswith((".yml", ".yaml")))
    found = []
    for f in files:
        with open(os.path.join(WORKFLOWS, f), encoding="utf-8") as fh:
            found += problems(f, fh.read())
    if found:
        print("workflow_gate_test: FAIL\n  " + "\n  ".join(found))
        return 1
    print("workflow_gate_test: ok (%d fault cases fire, %d fine cases pass; every billable job in %s is gated)"
          % (len(FAULTS), len(FINE), ", ".join(files)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
