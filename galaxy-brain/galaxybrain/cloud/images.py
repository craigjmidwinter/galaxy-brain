"""The testbox image's bookkeeping, independent of any provider: its tags, which one is current, how many are kept, and the rule that none is ever public (slice 1, part d).

An image is tagged `<owner tag>`, `gb-commit=<sha>` (the commit it was built from) and `gb-install-sha=<sha256 of install.sh>` (what it was built with). A machine is launched
from the NEWEST image whose `gb-install-sha` equals today's `install.sh` and otherwise from cloud-init, and `gb cloud` says which. At most `KEEP` images exist: making a
third removes the oldest, and with it its snapshots, but only those carrying the owner tag (the provider enforces that; `retain` never names an image it did not list under
the owner tag).

An image holds a copy of a disk, so one that is public would hand that disk to the world. `assert_private` is called on everything listed; there is no function in this
package that makes an image public, and a test searches the adapter for the call that would.
"""
from __future__ import annotations

import hashlib
import re
import time

from . import cloudinit

from .provider import ProviderError, Spec

KEEP = 2
COMMIT_LABEL = "gb-commit"
INSTALL_SHA_LABEL = "gb-install-sha"
_SHA1 = re.compile(r"\A[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")


class ImagePublic(ProviderError):
    """An image the provider reports as public: refused, loudly, never used."""


def install_sha(path):
    """The sha256 (hex) of the install script's bytes."""
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def labels_for(owner, commit, install_sha_hex, extra=None):
    """The tags every image (and its snapshots) carries."""
    if not _SHA1.match(str(commit)):
        raise ValueError("commit must be a full 40-hex sha, got %r" % (commit,))
    if not _SHA256.match(str(install_sha_hex)):
        raise ValueError("install sha must be a sha256 in hex, got %r" % (install_sha_hex,))
    out = dict(extra or {})
    out[owner[0]] = owner[1]
    out[COMMIT_LABEL] = commit
    out[INSTALL_SHA_LABEL] = install_sha_hex
    return out


def assert_private(images):
    """Return `images`; raise ImagePublic naming the first one that is public."""
    for img in images:
        if img.public:
            raise ImagePublic("image %s is PUBLIC or SHARED outside this account: refusing to list, launch from or keep it; make it private in the account, then run again" % img.id)
    return images


def _newest_first(images):
    return sorted(images, key=lambda i: (i.created_at, i.id), reverse=True)


def usable(provider, install_sha_hex):
    """The newest available image under the owner tag whose install sha matches, or None (then the caller falls back to cloud-init and says so)."""
    imgs = assert_private(provider.list_images({provider.owner[0]: provider.owner[1]}))
    for img in _newest_first(imgs):
        if img.state == "available" and img.labels.get(INSTALL_SHA_LABEL) == install_sha_hex:
            return img
    return None


def retain(provider, keep=KEEP):
    """Remove all but the `keep` newest images under the owner tag. Returns the ids removed. Only an image the provider listed under the tag is ever named."""
    if keep < 1:
        raise ValueError("keep at least one image")
    imgs = assert_private(provider.list_images({provider.owner[0]: provider.owner[1]}))
    removed = []
    for img in _newest_first(imgs)[keep:]:
        provider.deregister_image(img.id)
        removed.append(img.id)
    return removed


class BuildFailed(ProviderError):
    """The build did not produce an image. The build machine has been destroyed (or its destruction failed and the message says so); there is no image (an image registered before
    the failure is deregistered, or the message says it could not be)."""


def _ready_re(nonce):
    return re.compile(r"%s %s ([0-9a-f]{64})\b" % (cloudinit.READY, re.escape(nonce)))


def build(governor, spec, repo_url, ref, claude_code_version, nonce, user="ubuntu", sleep=time.sleep, clock=time.time,
          ready_timeout_s=1800, stop_timeout_s=300, image_timeout_s=1800, poll_s=10):
    """Build ONE testbox image: start a build machine (through the Governor, so the cost cap, the TTL and the limits apply), wait for it to report on its console that it
    scrubbed itself and the check found nothing, stop it, image it, wait for the image, keep at most KEEP, and destroy the build machine whatever happens. Returns the image id.

    `spec` describes the machine (size, region, base image, ttl, labels) and carries no user-data: this adds the build user-data. NO IMAGE is made unless the console
    says `GB-IMAGE-READY <nonce> <sha256>` with THIS build's nonce; a `GB-IMAGE-FAILED`, a timeout, or a machine that will not stop each destroy the machine and raise
    BuildFailed. The image is tagged with the commit and with the install.sh sha the MACHINE reported it ran, not one the controller assumes."""
    provider = governor.provider
    ud = cloudinit.render_build(repo_url, ref, int(clock()) + spec.ttl_s, nonce, claude_code_version, user=user)
    iid = governor.create(Spec(spec.size, spec.region, spec.image, spec.ttl_s, labels=spec.labels, user_data=ud), extra_usd=provider.image_month_usd())
    try:
        ready, failed = _ready_re(nonce), "%s %s" % (cloudinit.FAILED, nonce)
        sha = None
        deadline = clock() + ready_timeout_s
        while sha is None:
            out = provider.console_output(iid)
            m = ready.search(out)
            if m:
                sha = m.group(1)
            elif failed in out:
                raise BuildFailed("the build machine's own check found leftovers: no image was made")
            elif clock() >= deadline:
                raise BuildFailed("the build machine did not report within %d s: no image was made" % ready_timeout_s)
            else:
                sleep(poll_s)
        provider.stop(iid)
        deadline = clock() + stop_timeout_s
        while provider.raw_state(iid) != "stopped":
            if clock() >= deadline:
                raise BuildFailed("the build machine did not stop within %d s: no image was made" % stop_timeout_s)
            sleep(poll_s)
        labels = labels_for(provider.owner, ref, sha)
        aid = provider.create_image(iid, "gb-testbox-%s-%s-%d" % (ref[:12], sha[:12], int(clock())), labels)
        try:
            deadline = clock() + image_timeout_s
            while True:
                mine = [i for i in assert_private(provider.list_images({provider.owner[0]: provider.owner[1]})) if i.id == aid]
                if mine and mine[0].state == "available":
                    break
                if clock() >= deadline:
                    raise BuildFailed("image %s was not available within %d s" % (aid, image_timeout_s))
                sleep(poll_s)
            retain(provider)
        except BaseException as exc:
            # The image now exists and is registered. A build that did not finish must not leave it for `create` to find: remove it (owner-checked by the provider), and say
            # so if even that fails, because then there is an image nobody asked to keep.
            try:
                provider.deregister_image(aid)
            except Exception as gone:
                raise BuildFailed("the build failed (%s) AND image %s could not be removed (%s): remove it by hand" % (exc, aid, gone))
            raise
        return aid
    finally:
        governor.destroy(iid)
