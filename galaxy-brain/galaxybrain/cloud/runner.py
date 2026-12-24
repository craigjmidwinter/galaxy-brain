"""The ONE module in the cloud package that starts a process: the real `aws`, `doctl` and `docker` command runners.

It exists only so `gb cloud` can hand a runner to `aws.AwsCliProvider`, and `gb cloud` reaches it ONLY after the operator's switch, machine description and budget have all
been read and passed. Tests never import this module's `run` against a real binary (they inject a fake runner into the CLI instead); a test asserts that no other cloud module
imports subprocess.
"""
from __future__ import annotations

import os
import subprocess
import tempfile

TIMEOUT_S = 120


def _start(argv, env, name):
    try:
        p = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return 124, "", "the %s command timed out after %d s" % (name, TIMEOUT_S)
    except OSError as exc:
        return 127, "", "the %s command could not be started: %s" % (name, exc.strerror or exc)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def aws_runner(argv, env):
    """Run `argv` (always an `aws ec2 ...` command built by the adapter) with `env`; returns (rc, stdout, stderr). No shell, no stdin, bounded in time."""
    if not argv or argv[0] != "aws" or argv[1:2] != ["ec2"]:
        raise ValueError("only `aws ec2 ...` commands are run here")
    return _start(argv, env, "aws")


def doctl_runner(argv, env):
    """Run `argv` (always a `doctl compute ...` command built by the DigitalOcean adapter) with `env`, which carries the token as DIGITALOCEAN_ACCESS_TOKEN: a command line
    that names the token is refused here too, so even a future caller cannot put it in argv. Returns (rc, stdout, stderr). No shell, no stdin, bounded in time."""
    if not argv or argv[0] != "doctl" or argv[1:2] != ["compute"]:
        raise ValueError("only `doctl compute ...` commands are run here")
    if any(a in ("--access-token", "-t") or a.startswith("--access-token=") for a in argv):
        raise ValueError("a doctl token travels in the environment, never in argv")
    return _start(argv, env, "doctl")


#: The docker subcommands the lane provider may run. Nothing else (no exec, cp, build, pull, login, network, volume, system) reaches the daemon through this runner.
DOCKER_VERBS = ("run", "ps", "inspect", "rm", "stop", "version")
#: Flags refused in any `docker run`, whatever their value: a variable, a host path, a device, a capability, every port, or full privileges for the lane.
_DOCKER_RUN_REFUSED = ("--privileged", "-e", "--env", "--env-file", "--cap-add", "-v", "--volume", "--volumes-from", "--device", "--device-cgroup-rule",
                       "-P", "--publish-all", "--gpus", "--add-host", "--link", "--runtime", "--cgroup-parent", "--group-add")
#: Flags whose value must never name the host's (or another container's) namespace.
_DOCKER_NAMESPACES = ("--network", "--net", "--pid", "--ipc", "--uts", "--userns", "--cgroupns")


def _docker_pairs(args):
    """(flag, value) for every token: `--flag=value` split, otherwise the next token taken as the value (over-reading only ever refuses more)."""
    out = []
    for i, a in enumerate(args):
        if a.startswith("--") and "=" in a:
            flag, value = a.split("=", 1)
            out.append((flag, value))
        else:
            out.append((a, args[i + 1] if i + 1 < len(args) else ""))
    return out


def check_docker_argv(argv):
    """Raise ValueError unless `argv` is a docker command the lane provider may run, whoever built it. Refused: a verb outside DOCKER_VERBS, a docker socket or
    `-H`/`--host` anywhere; and in a `run`: `--privileged`, any `-e`/`--env*`, `--cap-add`, `-v`/`--volume` and every bind or named mount (only an anonymous volume
    or a tmpfs), a device, `-P`, a port published anywhere but 127.0.0.1, `--network host`, `--pid host` or any other host or container namespace, an `unconfined`
    security option, and a root `--user`."""
    if not argv or not isinstance(argv[0], str) or argv[0].replace("\\", "/").rsplit("/", 1)[-1] != "docker" or len(argv) < 2 or argv[1] not in DOCKER_VERBS:
        raise ValueError("only `docker %s ...` commands are run here" % "|".join(DOCKER_VERBS))
    for a in argv[1:]:
        if not isinstance(a, str):
            raise ValueError("a docker argument is text")
        if "docker.sock" in a or a in ("-H", "--host") or a.startswith("--host="):
            raise ValueError("refused docker argument %r: nothing here names a docker daemon or its socket" % (a[:60],))
    if argv[1] != "run":
        return
    for flag, value in _docker_pairs(argv[2:]):
        if not flag.startswith("-"):
            continue
        if flag in _DOCKER_RUN_REFUSED or (flag.startswith("-e") and not flag.startswith("--")):
            raise ValueError("refused docker argument %r: a lane container never gets it" % (flag[:60],))
        if flag in _DOCKER_NAMESPACES and (value == "host" or value.startswith("container:")):
            raise ValueError("refused %s %s: a lane container never shares the host's namespace" % (flag, value[:40]))
        if flag == "--mount":
            parts = dict(p.partition("=")[::2] for p in value.split(","))
            if parts.get("type") not in ("volume", "tmpfs") or {"source", "src"} & set(parts):
                raise ValueError("refused --mount %r: a lane container gets only an anonymous volume, never a host path" % (value[:60],))
        if flag in ("-p", "--publish") and not value.startswith("127.0.0.1:"):
            raise ValueError("refused %s %r: a lane's port is published on 127.0.0.1 only" % (flag, value[:40]))
        if flag == "--security-opt" and "unconfined" in value:
            raise ValueError("refused --security-opt %r" % (value[:40],))
        if flag in ("-u", "--user") and value.split(":")[0] in ("", "0", "root"):
            raise ValueError("refused %s %r: a lane container never runs as root" % (flag, value[:40]))


def docker_runner(argv, env):
    """Run `argv` (a `docker <verb> ...` command built by the docker provider) with `env`; returns (rc, stdout, stderr). `check_docker_argv` refuses it first
    (ValueError). No shell, no stdin, bounded in time."""
    check_docker_argv(argv)
    return _start(argv, env, "docker")


class SshRunner(object):
    """The real `ssh` for `join.Joiner`, here because this is the only module that starts a process. The argv comes from `join.ssh_*_argv` (host key checking strict against a
    pinned `known_hosts` file written 0600 for the call and removed after; no shell; no stdin)."""

    #: The ONLY variables ssh is given. No AWS_* or any other credential, no SSH_AUTH_SOCK (no agent): the key is the file `join.ssh_key` names.
    ENV_PASS = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "USER", "LOGNAME")

    def __init__(self, key, env=None):
        full = dict(os.environ if env is None else env)
        self.key, self.env = key, {k: v for k, v in full.items() if k in self.ENV_PASS}

    def _run(self, argv, timeout=60):
        try:
            p = subprocess.run(argv, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, "", "ssh timed out after %d s" % timeout
        except OSError as exc:
            return 127, "", "ssh could not be started: %s" % (exc.strerror or exc)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")

    def _with_known_hosts(self, text, build):
        fd, path = tempfile.mkstemp(prefix="gb-known-hosts-")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
            return build(path)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def exec(self, host, user, known_hosts, command):
        from . import join
        return self._with_known_hosts(known_hosts, lambda path: self._run(join.ssh_exec_argv(host, user, path, self.key, command)))

    def tunnel_up(self, host, user, known_hosts, control_path, forwards):
        from . import join
        rc, out, err = self._with_known_hosts(known_hosts, lambda path: self._run(join.ssh_tunnel_up_argv(host, user, path, self.key, control_path, forwards)))
        return rc, err

    def tunnel_down(self, host, user, control_path):
        from . import join
        rc, out, err = self._run(join.ssh_tunnel_down_argv(host, user, control_path), timeout=20)
        return (0 if rc == 0 or not os.path.exists(control_path) else rc), err
