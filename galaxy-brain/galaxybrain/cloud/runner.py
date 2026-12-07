"""The ONE module in the cloud package that starts a process: the real `aws` and `doctl` command runners.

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
