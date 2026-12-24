"""`gb cloud`: cloud runners from the command line. DEFAULT OFF: the switch is `<state>/cloud.json`.

    gb cloud price   --type T --ttl-hours H   what one machine would reserve against the cap (a static price table; no provider call)
    gb cloud create  --type T --ttl-hours H --yes   start one machine (spends money; refuses without --yes)
    gb cloud list    [--json]                 the machines the provider says carry the owner tag
    gb cloud destroy ID                       destroy one machine (refused for a machine without the owner tag)
    gb cloud reap                             destroy every owned machine whose TTL has passed
    gb cloud kill --yes                       the kill switch: destroy everything the owner tag marks, then refuse new creates until `gb cloud reset`
    gb cloud reset                            lift the kill switch

EVERY subcommand refuses, exit 2, before a provider is built or a credential read, unless `cloud.json` exists and is safe and has every field (galaxybrain/cloud/config.py:
no built-in values). The real command runner (`aws`, `doctl` or `docker`, by cloud.json's provider) is imported only after that. Credentials come from the environment and the provider CLI's own configuration; none is read from or
written to a cloud file. There is no default machine type or lifetime: `--type` and `--ttl-hours` are required.

Exit codes: 0 done, 1 a provider or budget refusal (`CapExceeded`, `NotOwned`, `ProviderError`), 2 not allowed to run (no or unsafe or incomplete cloud.json, a bad argument, or --yes missing).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

from . import cloudinit, config, images, join as join_mod
from .aws import AwsCliProvider
from .budget import Governor, reservation
from .digitalocean import DoctlProvider
from .docker import DockerProvider
from .provider import CapExceeded, CloudError, Spec

LABELS = {"role": "testbox"}
VERBS = ("price", "create", "list", "images", "build-image", "destroy", "reap", "kill", "reset")


#: cloud.json's `provider` -> the adapter class. config.PROVIDERS says what each needs in the file; this says what builds it. A provider in one and not the other is a test failure.
PROVIDER_CLASSES = {"aws": AwsCliProvider, "digitalocean": DoctlProvider, "docker": DockerProvider}
#: cloud.json's `provider` -> the name of its real command runner in runner.py (looked up only after every check has passed).
RUNNERS = {"aws": "aws_runner", "digitalocean": "doctl_runner", "docker": "docker_runner"}


def _default_provider(cfg, env):
    from . import runner                       # the only import of a module that starts a process, reached only after every check passed
    real = getattr(runner, RUNNERS[cfg["provider"]])
    return PROVIDER_CLASSES[cfg["provider"]](real, [cfg["region"]], config.owner_of(cfg), env=env)


def _price_of(cfg, spec):
    """The static-table price of `spec` for cloud.json's provider. The adapter is built with a runner that refuses, so this cannot make a call."""
    return PROVIDER_CLASSES[cfg["provider"]](lambda a, e: (1, "", "price makes no call"), [cfg["region"]], config.owner_of(cfg)).price(spec)


def _state():
    from .. import state_home
    return state_home()


def _spec(cfg, size, ttl, now):
    if cfg["provider"] == "docker":                # a lane container is handed nothing at start: no cloud-init, no user-data
        return Spec(size, cfg["region"], cfg["image"], ttl, labels=LABELS, user_data="")
    user_data = cloudinit.render(cfg["repo_url"], cfg["ref"], int(now) + ttl, user=cfg.get("user", "ubuntu"))
    return Spec(size, cfg["region"], cfg["image"], ttl, labels=LABELS, user_data=user_data)


def _parser():
    ap = argparse.ArgumentParser(prog="gb cloud", description="cloud runners (default off: needs <state>/cloud.json; see docs/CLOUD.md)")
    sub = ap.add_subparsers(dest="verb")
    for name in VERBS:
        p = sub.add_parser(name)
        if name in ("price", "create", "build-image"):
            p.add_argument("--type", dest="size", required=True, help="instance type (must be in cloud.json allowed_types)")
            p.add_argument("--ttl-hours", type=float, required=True, help="how long the machine may live (at most cloud.json max_ttl_hours)")
        if name == "create":
            p.add_argument("--join", action="store_true", help="also admit the machine to this fleet (needs cloud.json 'join'; see docs/CLOUD.md)")
            p.add_argument("--name", default="", help="the machine's name in the cloud AND in the fleet (required with --join)")
        if name in ("create", "kill", "build-image"):
            p.add_argument("--yes", action="store_true", help="confirm that this spends money")
        if name in ("list", "price", "images"):
            p.add_argument("--json", action="store_true")
        if name == "destroy":
            p.add_argument("instance_id")
    return ap


class _NoSsh(object):
    """The ssh seam when cloud.json no longer has a `join` object: it can close nothing, and says so, so the record is kept for a later try."""

    def tunnel_down(self, host, user, control_path):
        return 1, "cloud.json has no join object to say how to reach the tunnel's ssh"

    def exec(self, *a, **k):
        return 1, "", "no ssh configured"


def _install_sha(path):
    try:
        return images.install_sha(path)
    except OSError:
        return None


def _default_install_sh():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "..", "..", "..", "install.sh"))


def main(argv, state=None, env=None, provider_factory=None, clock=None, out=None, err=None, sleep=None, install_sh=None, ssh_factory=None, conductor=None):
    out = out or (lambda s: print(s))
    err = err or (lambda s: print(s, file=sys.stderr))
    state = state or _state()
    env = dict(os.environ if env is None else env)
    clock = clock or time.time
    args = _parser().parse_args(argv)
    if not args.verb:
        err("gb cloud: a verb is required (%s)" % ", ".join(VERBS))
        return 2
    try:
        cfg, budget, window_s = config.load_config(state)
        ledger = config.load_ledger(state)
    except config.ConfigError as exc:
        err("gb cloud is OFF or not set up: %s. Create %s in %s (docs/CLOUD.md); nothing was called." % (exc, config.CONFIG, state))
        return 2
    gov = None

    store = join_mod.Store(state)

    def ssh_for(jcfg):
        if ssh_factory is not None:
            return ssh_factory(jcfg)
        from . import runner                       # the only import of a module that starts a process, reached only after every check passed
        return runner.SshRunner(jcfg.ssh_key, env=env)

    def revoker_for(gov_provider):
        """Revoke joined machines BEFORE they are destroyed. Only built when the state holds a join record: with none, nothing is imported or constructed."""
        if not store.all():
            return None
        jcfg = None
        try:
            jcfg = config.join_of(cfg)
        except config.ConfigError:
            pass                                   # cloud.json no longer says how to join; revoking needs only what the RECORD holds

        def revoke(instance_id):
            if store.get(instance_id) is None:
                return []
            joiner = join_mod.Joiner(gov_provider, ssh_for(jcfg) if jcfg else _NoSsh(), conductor or join_mod.local_conductor(), store, jcfg, state, clock=clock,
                                     sleep=sleep or time.sleep)
            return joiner.revoke(instance_id)
        return revoke

    def governor():
        factory = provider_factory or _default_provider
        provider = factory(cfg, env)
        return Governor(provider, budget, clock, ledger=ledger, window_s=window_s, revoker=revoker_for(provider))

    try:
        if args.verb in ("price", "create", "build-image"):
            if args.ttl_hours <= 0:
                err("gb cloud: --ttl-hours must be positive")
                return 2
            ttl = int(round(args.ttl_hours * 3600))
            if args.size not in budget.allowed_types:
                err("gb cloud: instance type %r is not in allowed_types %s; nothing was called." % (args.size, list(budget.allowed_types)))
                return 1
            if ttl > budget.max_ttl_s:
                err("gb cloud: ttl %ds is over max_ttl_hours (%ds); nothing was called." % (ttl, budget.max_ttl_s))
                return 1
            if args.verb == "build-image":
                if not PROVIDER_CLASSES[cfg["provider"]].supports_images:
                    err("gb cloud: provider %s cannot build images (no console to report readiness on); nothing was called." % cfg["provider"])
                    return 2
                if not cfg.get("claude_code_version"):
                    err("gb cloud: build-image needs 'claude_code_version' (a pinned x.y.z) in cloud.json; nothing was called.")
                    return 2
                if not args.yes:
                    err("gb cloud build-image starts a build machine (spends money) and leaves an image that costs about $%.2f a month to keep. Re-run with --yes. "
                        "Nothing was called." % AwsCliProvider.image_monthly_usd(1))
                    return 2
                gov = governor()
                base = Spec(args.size, cfg["region"], cfg["image"], ttl, labels=LABELS)
                import secrets
                aid = images.build(gov, base, cfg["repo_url"], cfg["ref"], cfg["claude_code_version"], secrets.token_hex(16), user=cfg.get("user", "ubuntu"),
                                   sleep=sleep or time.sleep, clock=clock)
                config.save_ledger(state, ledger)
                out("built private image %s from commit %s. Kept: at most %d; each costs about $%.2f a month in snapshot storage while it exists."
                    % (aid, cfg["ref"][:12], images.KEEP, AwsCliProvider.image_monthly_usd(1)))
                return 0
            spec = _spec(cfg, args.size, ttl, clock())
            price = _price_of(cfg, spec)
            need = reservation(price, ttl)
            committed = sum(reservation(v["price"], v["ttl_s"]) for v in ledger.live.values()) + ledger.spent_since(clock() - window_s)
            if args.verb == "price":
                info = {"type": args.size, "ttl_s": ttl, "price_per_hour_usd": price, "reserves_usd": round(need, 6), "committed_usd": round(committed, 6),
                        "cap_usd": budget.cap_usd, "headroom_usd": round(budget.cap_usd - committed - need, 6), "window_hours": window_s / 3600.0}
                out(json.dumps(info, indent=1, sort_keys=True) if args.json else
                    "1 x %(type)s for %(ttl_s)ds reserves $%(reserves_usd).4f of the $%(cap_usd).2f cap ($%(committed_usd).4f committed in the last %(window_hours)gh, "
                    "headroom $%(headroom_usd).4f after). Nothing was called." % info)
                return 0
            if not args.yes:
                err("gb cloud create spends money: this would reserve $%.4f of the $%.2f cap. Re-run with --yes. Nothing was called." % (need, budget.cap_usd))
                return 2
            jcfg = None
            if args.join and cfg["provider"] == "docker":
                err("gb cloud: --join refused: a lane container is not a node (it is never admitted); its host drives it. Nothing was called.")
                return 2
            if args.join:
                try:
                    jcfg = config.join_of(cfg)
                except config.ConfigError as exc:
                    err("gb cloud: --join refused: %s; nothing was called." % exc)
                    return 2
                if not re.match(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z", args.name or ""):
                    err("gb cloud: --join needs --name, the machine's name in the cloud AND in the fleet ([A-Za-z0-9._-]); nothing was called.")
                    return 2
            elif args.name:
                err("gb cloud: --name is for --join (the machine's name in the fleet); nothing was called.")
                return 2
            joiner = None
            if args.join:
                why = join_mod.state_private(state)
                if why:
                    err("gb cloud: --join refused: the state directory %s %s; nothing was called." % (state, why))
                    return 2
                try:                                               # everything that can fail WITHOUT a machine existing is built before one does
                    joiner = join_mod.Joiner(None, ssh_for(jcfg), conductor or join_mod.local_conductor(), store, jcfg, state, clock=clock, sleep=sleep or time.sleep)
                except Exception as exc:                           # noqa: BLE001
                    err("gb cloud: --join refused: %s (%s); nothing was created." % (type(exc).__name__, exc))
                    return 2
            gov = governor()
            sha = _install_sha(install_sh or _default_install_sh())
            img = images.usable(gov.provider, sha) if sha and gov.provider.supports_images else None
            if img is not None:
                spec = Spec(args.size, cfg["region"], img.id.split(":", 1)[1], ttl, labels=LABELS, user_data=cloudinit.render_launch(int(clock()) + ttl))
                built = img.labels.get(images.COMMIT_LABEL, "?")
                how = "from testbox image %s (built from commit %s; its install.sh matches today's)" % (img.id, built[:12])
                if built != cfg["ref"]:
                    how += " -- NOT today's pinned ref %s: `gb cloud build-image` to rebuild" % cfg["ref"][:12]
            elif cfg["provider"] == "docker":
                how = "as a lane container on %s (not a node, never admitted)" % cfg["region"]
            else:
                if not gov.provider.supports_images:
                    how = "by cloud-init (provider %s has no testbox images)" % cfg["provider"]
                else:
                    how = ("by cloud-init (no testbox image matches today's install.sh%s: `gb cloud build-image` makes one)"
                           % ("" if sha else ", and install.sh was not found to compare"))
            if args.join:
                spec = spec.with_label("Name", args.name)
            iid = gov.create(spec)
            try:                                                   # from here the machine exists and bills: EVERY failure destroys it, the ledger write included
                config.save_ledger(state, ledger)
                if not args.join:
                    tail = "" if cfg["provider"] == "docker" else " It is a runner only after you admit it: gb admit."
                    out("started %s %s (expires in %ds; reserved $%.4f).%s" % (iid, how, ttl, need, tail))
                    return 0
                joiner.provider = gov.provider
                rec = joiner.join(iid, args.name)
            except BaseException as exc:
                try:
                    gov.destroy(iid)
                    gone = None
                except Exception as problem:                       # noqa: BLE001
                    gone = problem
                try:
                    config.save_ledger(state, ledger)
                except Exception:                                  # noqa: BLE001
                    pass
                if not isinstance(exc, Exception):
                    raise                                          # Ctrl-C and exit still propagate, after the machine is gone
                if gone is None:
                    err("gb cloud: the %s did not happen: %s. %s was destroyed." % ("join" if args.join else "create", exc, iid))
                else:
                    err("gb cloud: the %s did not happen: %s. %s was NOT destroyed (%s): run `gb cloud destroy %s`." % ("join" if args.join else "create", exc, iid, gone, iid))
                return 1
            out("started %s %s and joined it to this fleet as %s (fingerprint %s; tunnel on 127.0.0.1:%d; expires in %ds; reserved $%.4f)."
                % (iid, how, args.name, rec["fingerprint"], jcfg.local_port, ttl, need))
            return 0
        if args.verb == "reset":
            ledger.killed = False
            config.save_ledger(state, ledger)
            out("kill switch lifted")
            return 0
        if args.verb == "kill" and not args.yes:
            err("gb cloud kill destroys every machine the owner tag marks. Re-run with --yes.")
            return 2
        gov = governor()
        if args.verb == "list":
            owned = gov._owned()
            if args.json:
                out(json.dumps([{"id": i.id, "size": i.size, "state": i.state, "expires": i.labels.get("gb-expires", "")} for i in owned], indent=1))
            else:
                for i in owned:
                    out("%s  %s  %s  expires %s" % (i.id, i.size, i.state, i.labels.get("gb-expires", "?")))
                out("%d machine(s) carry %s=%s" % (len(owned), cfg["owner_tag"].split("=")[0], cfg["owner_tag"].split("=")[1]))
            return 0
        if args.verb == "images" and not gov.provider.supports_images:
            err("gb cloud: provider %s has no images; nothing was called." % cfg["provider"])
            return 2
        if args.verb == "images":
            sha = _install_sha(install_sh or _default_install_sh())
            imgs = images.assert_private(gov.provider.list_images({cfg["owner_tag"].split("=")[0]: cfg["owner_tag"].split("=")[1]}))
            rows = [{"id": i.id, "state": i.state, "commit": i.labels.get(images.COMMIT_LABEL, ""), "install_sha": i.labels.get(images.INSTALL_SHA_LABEL, ""),
                     "matches_today": bool(sha) and i.labels.get(images.INSTALL_SHA_LABEL) == sha} for i in imgs]
            if args.json:
                out(json.dumps(rows, indent=1))
            else:
                for r in rows:
                    out("%s  %s  commit %s  %s" % (r["id"], r["state"], r["commit"][:12], "matches today's install.sh" if r["matches_today"] else "does not match today's install.sh"))
                out("%d image(s); %.2f USD a month in snapshot storage" % (len(rows), AwsCliProvider.image_monthly_usd(len(rows))))
            return 0
        if args.verb == "destroy":
            gov.destroy(args.instance_id)
            out("destroyed %s" % args.instance_id)
            if gov.problems:
                config.save_ledger(state, ledger)
                err("gb cloud: destroyed, but NOT fully revoked: %s (the record is kept; `gb cloud reap` or `destroy` retries)" % "; ".join(gov.problems))
                return 1
        elif args.verb == "reap":
            done = gov.reap()
            gov.revoke_gone(list(store.all()))
            out("reaped %d machine(s): %s" % (len(done), ", ".join(done) or "-"))
            if gov.problems:
                config.save_ledger(state, ledger)
                err("gb cloud: NOT fully revoked: %s (the record is kept; the next reap retries)" % "; ".join(gov.problems))
                return 1
        elif args.verb == "kill":
            errors = gov.kill_all()
            gov.revoke_gone(list(store.all()))
            for iid, msg in errors:
                err("could not destroy %s: %s" % (iid, msg))
            for problem in gov.problems:
                err("NOT fully revoked: %s" % problem)
            errors = list(errors) + [("revoke", p) for p in gov.problems]
            out("kill switch thrown; %d error(s)" % len(errors))
            config.save_ledger(state, ledger)
            return 1 if errors else 0
        config.save_ledger(state, ledger)
        return 0
    except (CapExceeded, CloudError) as exc:
        if gov is not None:
            config.save_ledger(state, ledger)
        err("gb cloud: %s" % exc)
        return 1
    except cloudinit.CloudInitError as exc:
        err("gb cloud: %s" % exc)
        return 2
