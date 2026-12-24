"""`gb link`: the links between this node and its peers.

    gb link add PEER --mode M [--ssh user@host[:port]] [--forward L:LPORT:THOST:TPORT]... [--probe-port N]
    gb link keygen PEER      make the tunnel's own key; print the far side's authorized_keys line
    gb link trust-host PEER --line "<known_hosts line>"   pin one host key (never scanned)
    gb link list [--json]
    gb link show PEER
    gb link up PEER          start the ssh tunnel, detached
    gb link down PEER
    gb link rm PEER          delete the declaration and its key (refused while up)
    gb link status [--json]  probe every link once
    gb link watch [--interval 60] [--once]   emit link events and keep this side's tunnels alive

`tls-init`, `pin` and `unpin` are designed and not built in this version.

Exit codes: 0 done, 2 refused (bad argument, bad or missing declaration, not allowed now).
`status` exits 0 when every probed link is up and 1 otherwise; a tunnel running while
`loopback-trusted` is honoured reads `refused (loopback-trusted)` and counts as not up.
`watch --once` exits 2 when such a tunnel could not be stopped.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import links, linkwatch, transport

TLS_VERBS = ("tls-init", "pin", "unpin")


def _parser():
    ap = argparse.ArgumentParser(prog="gb link", description="links between this node and its peers")
    sub = ap.add_subparsers(dest="verb")
    p = sub.add_parser("add")
    p.add_argument("peer")
    p.add_argument("--mode", required=True, choices=links.MODES)
    p.add_argument("--ssh", metavar="user@host[:port]")
    p.add_argument("--forward", action="append", metavar="L:LPORT:THOST:TPORT")
    p.add_argument("--probe-port", type=int, help="remote-tunnel: the port the far side's -R listens on here")
    for name in ("keygen", "show", "up", "down", "rm"):
        sub.add_parser(name).add_argument("peer")
    p = sub.add_parser("trust-host")
    p.add_argument("peer")
    p.add_argument("--line", required=True)
    sub.add_parser("list").add_argument("--json", action="store_true")
    sub.add_parser("status").add_argument("--json", action="store_true")
    p = sub.add_parser("watch")
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--once", action="store_true")
    return ap


def _parse_ssh(text):
    user, at, rest = text.partition("@")
    host, colon, port = rest.partition(":")
    if not at or (colon and not port.isdigit()):
        raise links.LinkError("--ssh wants user@host[:port]")
    return {"user": user, "host": host, "port": int(port) if colon else 22}


def _parse_forward(text):
    parts = text.split(":")
    if len(parts) != 4 or not parts[1].isdigit() or not parts[3].isdigit():
        raise links.LinkError("--forward wants L|R:LPORT:THOST:TPORT")
    return {"dir": parts[0], "listen_port": int(parts[1]), "target_host": parts[2],
            "target_port": int(parts[3])}


def _add(args):
    links.check_peer(args.peer)
    if args.peer in links.names():
        raise links.LinkError("%s is already declared (gb link rm %s first)" % (args.peer, args.peer))
    decl = {"peer": args.peer, "mode": args.mode}
    # Whatever was passed goes in, so `problems` refuses what the mode does not take.
    if args.ssh is not None:
        decl["ssh"] = _parse_ssh(args.ssh)
    if args.forward:
        decl["forwards"] = [_parse_forward(f) for f in args.forward]
    if args.probe_port is not None:
        decl["probe_port"] = args.probe_port
    links.save(decl)
    print("declared %s (%s)" % (args.peer, args.mode))


def _keygen(args):
    decl = links.require_tunnel(args.peer)
    key = links.keygen(args.peer)
    print(links.authorized_keys_line(decl, key["pub"]))
    print("fingerprint: %s" % key["fingerprint"])
    print(links.FAR_SIDE_WARNING)


def _list(args):
    decls = links.list_all()
    good = set(d["peer"] for d in decls)
    for peer in links.names():
        if peer not in good:
            print("gb link: %s has an invalid declaration (gb link show %s)" % (peer, peer),
                  file=sys.stderr)
    if args.json:
        print(json.dumps(decls, sort_keys=True))
        return
    for decl in decls:
        print("%s\t%s" % (decl["peer"], decl["mode"]))


def _show(args):
    print(json.dumps(links.require(args.peer), indent=2, sort_keys=True))


def _trust_host(args):
    links.trust_host(args.peer, args.line)
    print("host key pinned in %s" % links.known_hosts_path())


def _up(args):
    pid = links.up(args.peer)
    print("started %s, pid %d, log %s" % (args.peer, pid, links.log_path(args.peer)))


def _down(args):
    print("stopped %s" % args.peer if links.down(args.peer) else "%s was not running" % args.peer)


def _rm(args):
    links.remove(args.peer)
    print("removed %s" % args.peer)


def _shown(value):
    return value if isinstance(value, str) else ("yes" if value else "no")


def _status(args):
    decls = links.list_all()
    good = set(d["peer"] for d in decls)
    invalid = [p for p in links.names() if p not in good]
    for peer in invalid:
        print("gb link: %s has an invalid declaration (gb link show %s)" % (peer, peer),
              file=sys.stderr)
    trusted = transport.loopback_trusted()
    rows = [linkwatch.probe(d) for d in decls]
    if trusted:
        for row in rows:
            if row["mode"] == "ssh-tunnel" and links.is_up(row["peer"]):
                row["refused"] = linkwatch.TRUSTED
    if args.json:
        print(json.dumps(rows, sort_keys=True))
    else:
        if trusted:
            print("note: loopback-trusted is honoured on this node: no tunnel may run here")
        for row in rows:
            print("%s\t%s\t%s\tprocess: %s\tlistener: %s\thttp: %s\tidentity: %s"
                  % (row["peer"], row["mode"],
                     "refused (%s)" % row["refused"] if "refused" in row else row["state"], _shown(row["process"]),
                     _shown(row["listener"]), _shown(row["http"]), row["identity"]))
    down = any("refused" in row or row["state"] not in ("up", linkwatch.NA) for row in rows)
    return 1 if down or invalid else 0


def _watch(args):
    if args.interval < 1:
        raise links.LinkError("--interval must be at least 1 second")
    try:
        return linkwatch.watch(interval=args.interval, once=args.once)
    except KeyboardInterrupt:
        return 0


_HANDLERS = {"add": _add, "keygen": _keygen, "list": _list, "show": _show,
             "trust-host": _trust_host, "up": _up, "down": _down, "rm": _rm,
             "status": _status, "watch": _watch}


def main(argv):
    """`argv` is what follows `gb link`. Returns the exit code."""
    argv = list(argv)
    if argv and argv[0] in TLS_VERBS:        # before parsing: refused whatever follows
        print("gb link %s: pinned TLS is designed and not built in this version" % argv[0],
              file=sys.stderr)
        return 2
    ap = _parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if not args.verb:
        print("gb link: a verb is required (%s)" % ", ".join(sorted(_HANDLERS)), file=sys.stderr)
        return 2
    try:
        code = _HANDLERS[args.verb](args)
    except (links.LinkError, OSError) as exc:
        print("gb link %s: %s" % (args.verb, exc), file=sys.stderr)
        return 2
    return code or 0
