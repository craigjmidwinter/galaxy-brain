# win_job_project_cycle.ps1 - can a Windows node open a project's working copy and evict it again?
#
# A gb COMMAND job for the Windows runner, run one at a time, from the root of a checkout at a pinned sha:
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\win_job_project_cycle.ps1
#
# Against a local bare repo it runs the runner's own open and evict handlers (projectops, so the work root's ACL,
# rehydrate and evict are all real): open, commit, evict.check refuses (unpushed), push, evict succeeds, the
# directory is gone. The signed-request checks in front of those handlers are not exercised here. Prints
# "PASS project-cycle" or "FAIL project-cycle <step>: <why>". PURE ASCII.
#
# THE HOUSE RULES: one fresh temp directory is this job's own HOME/USERPROFILE/state/bus/CC_COCKPIT_STATE/
# TMUX_TMPDIR and git global config, and it is removed in `finally`; system git config and every inherited GIT_*
# redirect are off. Nothing leaves the machine: an https URL is rewritten to the bare repo by url.insteadOf.
#
# Exit code: 0 on PASS, 1 on FAIL, 2 when the job cannot start.

$ErrorActionPreference = 'Stop'
$repo = (Get-Location).Path
$package = Join-Path $repo 'galaxy-brain'
if (-not (Test-Path -LiteralPath (Join-Path $package 'galaxybrain\projectops.py'))) {
    Write-Output ('FAIL project-cycle start: run this from the checkout root; no galaxy-brain under ' + $repo)
    exit 2
}
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) {
    Write-Output 'FAIL project-cycle start: no python on PATH'
    exit 2
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Output 'FAIL project-cycle start: no git on PATH'
    exit 2
}

$work = Join-Path ([System.IO.Path]::GetTempPath()) ('wn14-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
$home2 = Join-Path $work 'home'
$state = Join-Path $work 'state'
New-Item -ItemType Directory -Path $work, $home2, $state | Out-Null

$probeSource = @'
import os, subprocess, sys

sys.path.insert(0, sys.argv[1])
from galaxybrain import events, evict, projectops, rehydrate, state_home

work = os.path.realpath(sys.argv[2])
REMOTE = "https://example.invalid/demo.git"
REQ = "r-0123456789ab"
step = "setup"


class Runner(object):
    name = "probe"

    def __init__(self):
        self.emitted = []

    def emit(self, ev):
        problems = events.validate(ev)
        if problems:
            raise AssertionError("invalid event: %s" % (problems,))
        self.emitted.append(ev)
        return True

    def log(self, message):
        print("runner: %s" % message)


def git(cwd, *args):
    done = subprocess.run(["git"] + list(args), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True, timeout=120)
    if done.returncode != 0:
        raise AssertionError("git %s: %s" % (args[0], done.stderr.strip()[-300:]))
    return done.stdout.strip()


def commit(cwd, name):
    with open(os.path.join(cwd, name), "w") as handle:
        handle.write(name + "\n")
    git(cwd, "add", name)
    git(cwd, "commit", "-q", "-m", name)


def need(condition, why):
    if not condition:
        raise AssertionError(why)


def main():
    global step
    bare = os.path.join(work, "bare.git")
    seed = os.path.join(work, "seed")
    with open(os.environ["GIT_CONFIG_GLOBAL"], "w") as handle:
        handle.write('[user]\n\tname = probe\n\temail = probe@example.invalid\n'
                     '[core]\n\tautocrlf = false\n[commit]\n\tgpgsign = false\n'
                     '[url "%s"]\n\tinsteadOf = %s\n' % (bare.replace("\\", "/"), REMOTE))
    git(work, "init", "-q", "--bare", bare)
    git(bare, "symbolic-ref", "HEAD", "refs/heads/main")
    git(work, "init", "-q", seed)
    git(seed, "symbolic-ref", "HEAD", "refs/heads/main")
    commit(seed, "a.txt")
    git(seed, "push", "-q", bare, "main")

    step = "open"
    runner = Runner()
    path = rehydrate.work_path("demo", "_main", state_home())
    projectops._open_worker(runner, "demo", "_main", path,
                            {"remote": REMOTE, "ref": "HEAD", "branch": "main"}, REQ)
    last = runner.emitted[-1]
    need(last["state"] == "project-opened", "%s %s" % (last["state"], last["proj"].get("rule")))

    step = "commit"
    git(path, "branch", "--set-upstream-to=origin/main", "main")
    commit(path, "b.txt")

    step = "unpushed"
    found = evict.check(path)
    need(found == ["unpushed"], "check gave %s" % (found,))
    projectops._evict_worker(runner, "demo", "_main", path, {}, REQ)
    last = runner.emitted[-1]
    need(last["state"] == "project-evict-refused" and last["proj"]["rule"] == "unpushed",
         "%s %s" % (last["state"], last["proj"].get("rule")))
    need(os.path.isfile(os.path.join(path, "b.txt")), "the refused copy was touched")

    step = "push"
    git(path, "push", "-q", "origin", "main")
    found = evict.check(path)
    need(found == [], "check gave %s" % (found,))

    step = "evict"
    projectops._evict_worker(runner, "demo", "_main", path, {}, REQ)
    last = runner.emitted[-1]
    need(last["state"] == "project-evicted", "%s %s" % (last["state"], last["proj"].get("rules")))

    step = "gone"
    need(not os.path.lexists(path), "the directory is still there")


try:
    main()
except Exception as exc:
    print("FAIL project-cycle %s: %s: %s" % (step, type(exc).__name__, exc))
    sys.exit(1)
print("PASS project-cycle")
'@

$saved = @{}
$names = @('HOME', 'USERPROFILE', 'GB_STATE', 'FABRIC_STATE', 'GB_BUS', 'FABRIC_BUS', 'CC_COCKPIT_STATE',
           'TMUX_TMPDIR', 'TMUX', 'TMUX_PANE', 'PSMUX_SESSION', 'PSMUX_TARGET_SESSION', 'STEM_CONTROL_PORT',
           'XDG_CONFIG_HOME', 'GIT_CONFIG_GLOBAL', 'GIT_CONFIG_NOSYSTEM', 'GIT_CONFIG_COUNT',
           'GIT_CONFIG_PARAMETERS', 'GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE',
           'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_NAMESPACE')
foreach ($n in $names) { $saved[$n] = [Environment]::GetEnvironmentVariable($n, 'Process') }
$code = 1
try {
    foreach ($n in $names) { Remove-Item -LiteralPath ('Env:' + $n) -ErrorAction SilentlyContinue }
    $env:HOME = $home2
    $env:USERPROFILE = $home2
    $env:XDG_CONFIG_HOME = $home2
    $env:GB_STATE = $state
    $env:FABRIC_STATE = $state
    $env:GB_BUS = Join-Path $state 'events.jsonl'
    $env:FABRIC_BUS = $env:GB_BUS
    $env:CC_COCKPIT_STATE = $state
    $env:TMUX_TMPDIR = $work
    $env:GIT_CONFIG_GLOBAL = Join-Path $home2 'gitconfig'
    $env:GIT_CONFIG_NOSYSTEM = '1'
    $probe = Join-Path $work 'probe.py'
    Set-Content -LiteralPath $probe -Value $probeSource -Encoding Ascii
    Write-Output ('win_job_project_cycle: scratch ' + $work)
    $ErrorActionPreference = 'Continue'      # a native command's stderr must not become a terminating error
    & $py.Source $probe $package $work 2>&1 | ForEach-Object { Write-Output $_.ToString() }
    $code = $LASTEXITCODE
}
finally {
    foreach ($n in $names) {
        [Environment]::SetEnvironmentVariable($n, $saved[$n], 'Process')
    }
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Output ('win_job_project_cycle: exit ' + $code)
exit $code
