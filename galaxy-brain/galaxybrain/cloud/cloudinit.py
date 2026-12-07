"""The cloud-init user-data that turns a fresh Linux VM into a Galaxy Brain runner, unattended (katra epic `cloud-runners`, gap 2: a wrapper around install.sh).

WHAT IT DOES, in order, as a `#cloud-config` whose `bootcmd` (the earliest module: it runs before any package module or `runcmd`) arms the SELF-DESTRUCT from an ABSOLUTE deadline (`shutdown -h +<minutes left>`, so a reboot re-arms for what remains and cannot extend the machine). It is first so that nothing which can hang or fail
after it (a package mirror, a clone) can leave a machine with no deadline; with the instance's shutdown behaviour set to terminate (the AWS adapter sets it) the machine
ends at its TTL even if the controller that created it is gone. Then it installs git and tmux, clones the repository at a PINNED commit (a full 40-hex sha, never a
branch) and runs the repository's own `install.sh` as the unprivileged user.

WHAT IT DELIBERATELY DOES NOT DO. It carries NO credential and no secret of any kind (user-data is stored by the provider and readable from the machine's metadata service,
so a secret in it is a secret on every process on the box; `render` refuses text that looks like one). It does not admit the machine to a fleet and does not set the
conductor: admission stays a human act (`gb admit`), and secrets are placed by hand, until their security designs are reviewed (epic gaps 3 and 4). A runner built from this
is up, identified and idle.

Every value is validated to a narrow alphabet BEFORE it is placed in the script, so none can carry a quote, a `$`, a newline or a command.
"""
from __future__ import annotations

import re

MAX_BYTES = 16 * 1024                       # the provider's own limit for user-data
_REPO = re.compile(r"\Ahttps://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~-]+){1,6}(\.git)?\Z")
_SHA = re.compile(r"\A[0-9a-f]{40}\Z")
_USER = re.compile(r"\A[a-z_][a-z0-9_-]{0,31}\Z")
_SECRETISH = (re.compile(r"AKIA[0-9A-Z]{12,}|ASIA[0-9A-Z]{12,}"),
              re.compile(r"(?i)(secret|passw(or)?d|token|api[_-]?key|private[_ -]?key)[A-Za-z_ -]{0,24}\s*[:=]"),
              re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"))


class CloudInitError(ValueError):
    pass


def _arm(deadline):
    """The shell command that arms the self-destruct for the ABSOLUTE time `deadline` (Unix seconds). It runs on EVERY boot, and because the deadline is a clock time and not
    a duration, a reboot re-arms for what is LEFT: it cannot extend a machine's life. Past or within a minute of the deadline it shuts down at once."""
    if isinstance(deadline, bool) or not isinstance(deadline, int) or deadline <= 0:
        raise CloudInitError("deadline must be a positive Unix time (an int), got %r" % (deadline,))
    return ("D=%d; N=$(date +%%s); L=$((D-N)); if [ $L -gt 60 ]; then shutdown -h +$(((L+59)/60)) 'galaxy-brain: TTL reached'; "
            "else shutdown -h now 'galaxy-brain: TTL reached'; fi" % deadline)


def render(repo_url, ref, deadline, user="ubuntu", install_args=""):
    """The user-data text. `deadline` is the Unix time the machine must be gone by (`now + ttl`, the same instant as its `gb-expires` tag): the self-destruct is armed for it."""
    if not isinstance(repo_url, str) or not _REPO.match(repo_url):
        raise CloudInitError("repo_url must be a plain https URL, got %r" % (repo_url,))
    if not isinstance(ref, str) or not _SHA.match(ref):
        raise CloudInitError("ref must be a full 40-hex commit sha (a branch can move under a machine nobody is watching), got %r" % (ref,))
    arm = _arm(deadline)
    if not isinstance(user, str) or not _USER.match(user):
        raise CloudInitError("user must be a plain account name, got %r" % (user,))
    if not isinstance(install_args, str) or not re.match(r"\A[A-Za-z0-9 =/._-]*\Z", install_args):
        raise CloudInitError("install_args may hold only letters, digits, space and = / . _ -")
    install = ("sh install.sh " + install_args.strip()).strip()
    text = (
        "#cloud-config\n"
        "# Galaxy Brain runner bootstrap. It carries nothing secret; admission is a human act (gb admit).\n"
        "bootcmd:\n"
        "  - [ sh, -c, \"%s\" ]\n"
        "runcmd:\n"
        "  - [ sh, -c, \"apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git tmux\" ]\n"
        "  - [ su, -, %s, -c, \"git clone --quiet %s galaxy-brain && cd galaxy-brain && git checkout --quiet %s && %s\" ]\n"
        % (arm, user, repo_url, ref, install)
    )
    check(text)
    return text


def render_launch(deadline):
    """The user-data of a machine launched from a testbox IMAGE: the image already holds Galaxy Brain, so all that is left to say is the deadline (the same first-command
    TTL self-destruct as `render`). It carries nothing else: no secret, no join, no admission. The machine makes its own host keys, machine-id and node identity at first boot."""
    arm = _arm(deadline)
    text = ("#cloud-config\n"
            "# Galaxy Brain runner from a testbox image. It carries nothing secret; admission is a human act (gb admit).\n"
            "bootcmd:\n"
            "  - [ sh, -c, \"%s\" ]\n" % arm)
    check(text)
    return text


_NONCE = re.compile(r"\A[0-9a-f]{32}\Z")
_CLAUDE = re.compile(r"\A[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\Z")
READY, FAILED = "GB-IMAGE-READY", "GB-IMAGE-FAILED"
SCRUB_REL = "galaxy-brain/galaxybrain/cloud/imagescrub.py"          # inside the clone of the pinned commit


def render_build(repo_url, ref, deadline, nonce, claude_code_version, user="ubuntu"):
    """The user-data of an IMAGE BUILD machine (slice 1, part d). Like `render`, its FIRST act (bootcmd) is the TTL self-destruct, and it carries no secret and admits nothing.

    Then, as root and in order: the marker `/etc/gb-image-build` (the only thing that lets imagescrub touch `/`), the OS dependencies (git, tmux, curl, python3, node and
    npm), Claude Code as a PACKAGE at a pinned version (installed, never logged in), the pinned commit cloned and its `install.sh` run as the unprivileged user; then the
    SCRUB, `cloud-init clean --logs`, the scrub again (cloud-init writes as it cleans), and the CHECK. Only if the check finds nothing does it remove the marker and print
    `GB-IMAGE-READY <nonce> <sha256 of the install.sh it ran>` on the console, which is how the controller (that this machine has no credentials to call) learns it may stop the machine and image it; otherwise
    it prints `GB-IMAGE-FAILED <nonce>` and the controller makes no image. The nonce is the controller's, so an earlier console line cannot pass for this one.
    """
    if not isinstance(nonce, str) or not _NONCE.match(nonce):
        raise CloudInitError("nonce must be 32 lowercase hex characters, got %r" % (nonce,))
    if not isinstance(claude_code_version, str) or not _CLAUDE.match(claude_code_version):
        raise CloudInitError("claude_code_version must be a pinned x.y.z version, got %r" % (claude_code_version,))
    base = render(repo_url, ref, deadline, user=user)
    arm = _arm(deadline)
    scrub = "python3 /home/%s/galaxy-brain/%s" % (user, SCRUB_REL)
    # ONE script, one chain: every step must succeed for the finish to run, and a failure of ANY of them (a package, the npm install, the clone, install.sh, the sha, a
    # scrub, the check) prints FAILED. cloud-init runs separate runcmd entries independently, so a broken install would otherwise still reach the READY line.
    build = ("touch /etc/gb-image-build && apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git tmux curl ca-certificates python3 nodejs npm "
             "&& npm install -g --silent @anthropic-ai/claude-code@%(v)s "
             "&& su - %(u)s -c 'git clone --quiet %(url)s galaxy-brain && cd galaxy-brain && git checkout --quiet %(ref)s && sh install.sh'"
             % {"v": claude_code_version, "u": user, "url": repo_url, "ref": ref})
    finish = ("SHA=$(sha256sum /home/%(u)s/galaxy-brain/install.sh | cut -d' ' -f1) && [ ${#SHA} -eq 64 ] "
              "&& %(s)s scrub / && cloud-init clean --logs && %(s)s scrub / && %(s)s check / && rm -f /etc/gb-image-build"
              % {"s": scrub, "u": user})
    script = "if %s && %s; then echo %s %s $SHA > /dev/console; else echo %s %s > /dev/console; fi" % (build, finish, READY, nonce, FAILED, nonce)
    text = (
        "#cloud-config\n"
        "# Galaxy Brain image build. It carries nothing secret; it scrubs itself, checks, and reports on the console.\n"
        "bootcmd:\n"
        "  - [ sh, -c, \"%s\" ]\n"
        "runcmd:\n"
        "  - [ sh, -c, \"%s\" ]\n"
        % (arm, script)
    )
    assert base.startswith("#cloud-config\n")
    check(text)
    return text


def check(text):
    """Refuse user-data that is too large or looks like it carries a secret. Raises CloudInitError; returns the text."""
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise CloudInitError("user-data is %d bytes; the limit is %d" % (len(text.encode("utf-8")), MAX_BYTES))
    for pat in _SECRETISH:
        if pat.search(text):
            raise CloudInitError("user-data looks like it carries a secret (%s): it is stored by the provider and readable from the machine" % pat.pattern[:24])
    return text
