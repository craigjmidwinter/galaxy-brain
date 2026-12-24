"""`gb secret put | list | rm | expose | drift | mirror`: the operator's door into `secretstore`.

No verb prints a value. A value is taken from stdin only, never from argv, and no error echoes
an argument that was not accepted: the likeliest mistake is a value typed on the command line.

Exit codes: 0 done, 1 the store is unsafe or unreadable, 2 bad usage, name or size,
3 the secret exists (`put` without `--replace`), 4 unknown secret (`rm`, `expose`).
`drift` has its own: 0 no drift, 1 drift, 2 scan error or bad usage.
`mirror` has its own: 0 all done, 1 any failure, 2 not configured, bad config or bad usage,
6 failed closed (no `age`; no secret was read).
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import warnings

from . import creds, secretdrift, secretmirror, secretstore

_DRIFT_HELP = """\
Scan this node for credential-shaped files (names and hashes; never content).
ok-store: equals a stored secret. ok-known: gb's own key material, or a glob in
<GB_STATE>/secret-known (one `<glob>  # reason` per line). drift: anything else.
Files over 70000 bytes are skipped; symlinks are not followed.

exit status: 0 no drift, 1 drift, 2 scan error

Another node: run the same verb there as a command job,
  gb post --select node=<n> --repo REPO --ref SHA --artifact drift.txt \\
      -- sh -c 'gb secret drift > drift.txt'
"""

_MIRROR_HELP = """\
Copy stored secrets, age-encrypted, to the sink named in <GB_STATE>/secret-mirror.json.
Without that file nothing happens. The default is a dry run: it prints the plan, sends
nothing and does not run `command`, but it does run `list_command` to ask what the sink has.

config (mode 0600): {"adapter": "exec", "recipient": "age1...", "command": [argv],
                     "list_command": [argv] or null, "exclude": [globs]}

exit status: 0 done, 1 a failure, 2 not configured or bad config, 6 no `age` binary
"""


class _Usage(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    """argparse's own messages quote the offending argument, so none of them is shown."""

    def error(self, message):
        raise _Usage(self.format_usage())

    def print_help(self, file=None):
        argparse.ArgumentParser.print_help(self, file or self.out)

    def exit(self, status=0, message=None):
        raise SystemExit(status)


def _parser(out):
    class Parser(_Parser):
        pass
    Parser.out = out
    top = Parser(prog="gb secret", description="Store secrets as private files.")
    sub = top.add_subparsers(dest="verb", parser_class=Parser)
    put = sub.add_parser("put", prog="gb secret put",
                         help="store a value read from stdin (no echo on a terminal)")
    put.add_argument("name")
    put.add_argument("--replace", action="store_true")
    ls = sub.add_parser("list", prog="gb secret list", help="names, sizes, hashes; no values")
    ls.add_argument("--json", action="store_true")
    rm = sub.add_parser("rm", prog="gb secret rm", help="delete a secret")
    rm.add_argument("name")
    exp = sub.add_parser("expose", prog="gb secret expose",
                         help="set which projects' jobs may receive a secret (replaces the list)")
    exp.add_argument("name")
    who = exp.add_mutually_exclusive_group(required=True)
    who.add_argument("--project", action="append", help="repeatable")
    who.add_argument("--all", action="store_true")
    who.add_argument("--none", action="store_true")
    dr = sub.add_parser("drift", prog="gb secret drift",
                        help="find credential files that are neither stored nor known",
                        description=_DRIFT_HELP,
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    dr.add_argument("--json", action="store_true")
    dr.add_argument("--home", metavar="DIR", help="scan this home directory (default: yours)")
    mi = sub.add_parser("mirror", prog="gb secret mirror",
                        help="send age-encrypted copies to a configured sink (optional)",
                        description=_MIRROR_HELP,
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    mi.add_argument("--apply", action="store_true", help="send (default: dry run)")
    mi.add_argument("--only", action="append", metavar="NAME", help="repeatable")
    return top


def _read_value(name, stdin):
    if stdin.isatty():
        with warnings.catch_warnings():
            # getpass falls back to an echoing read with only a warning. Refuse that.
            warnings.simplefilter("error", getpass.GetPassWarning)
            typed = getpass.getpass("value for {0}: ".format(name))
        return typed.encode("utf-8", "surrogateescape")
    data = getattr(stdin, "buffer", stdin).read(secretstore.MAX_BYTES + 1)
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogateescape")
    return data


def _exposed_text(projects):
    if projects == [secretstore.ALL_PROJECTS]:
        return "all"
    return ",".join(projects) or "-"


def _list(args, out):
    rows = secretstore.names()
    for row in rows:
        row["exposed"] = secretstore.exposure(row["name"])
    if args.json:
        out.write(json.dumps(rows, sort_keys=True) + "\n")
        return 0
    fmt = "{0:<32} {1:>7} {2:<8} {3}\n"
    out.write(fmt.format("NAME", "BYTES", "SHA8", "EXPOSED"))
    for row in rows:
        out.write(fmt.format(row["name"], row["bytes"], row["sha8"] or "INSECURE",
                             _exposed_text(row["exposed"])))
    return 0


def _printable(path):
    # A file name is not trusted: a newline in one must not forge a row.
    return path if path.isprintable() else path.encode("unicode_escape").decode("ascii")


def _drift(args, out, err):
    errors = []
    try:
        rows = secretdrift.drift(args.home or os.path.expanduser("~"), errors=errors)
    except (secretdrift.ScanError, creds.CredentialError) as exc:
        err.write("gb secret drift: scan error: {0}\n".format(_printable(str(exc))))
        return 2
    except OSError as exc:
        err.write("gb secret drift: scan error: errno {0}\n".format(exc.errno))
        return 2
    found = sum(1 for r in rows if r["status"] == "drift")
    if args.json:
        out.write(json.dumps(rows, sort_keys=True) + "\n")
    else:
        fmt = "{0:<8} {1:>7} {2:<8} {3}\n"
        out.write(fmt.format("STATUS", "BYTES", "SHA8", "PATH"))
        for row in rows:
            out.write(fmt.format(row["status"], row["bytes"], row["sha8"] or "-",
                                 _printable(row["path"])))
        out.write("drift={0} ok={1}\n".format(found, len(rows) - found))
    for path in errors:
        err.write("gb secret drift: scan error: cannot examine {0}\n".format(_printable(path)))
    if errors:
        return 2
    return 1 if found else 0


def _mirror(args, out, err):
    try:
        config = secretmirror.load_config()
    except secretmirror.NotConfigured:
        err.write("no mirror configured\n")
        return 2
    except secretmirror.BadConfig as exc:
        err.write("gb secret mirror: bad config: {0}\n".format(_printable(str(exc))))
        return 2
    age = None
    if args.apply:
        # Before anything opens a secret: `names` hashes each one.
        age = secretmirror.find_age()
        if age is None:
            err.write("gb secret mirror: no `age` binary on PATH; nothing read or sent\n")
            return 6
    rows = secretstore.names()
    if args.only:
        wanted = set(args.only)
        if wanted - {r["name"] for r in rows}:
            # Not echoed: it may be a value typed where a name belongs.
            err.write("gb secret mirror: --only names an unknown secret; nothing sent\n")
            return 2
        rows = [r for r in rows if r["name"] in wanted]
    try:
        have = secretmirror.sink_names(config)
    except secretmirror.SinkListError as exc:
        err.write("gb secret mirror: list_command failed:{0}; nothing sent\n".format(exc))
        return 1
    fmt = "{0:<32} {1:>7} {2:<8} {3}\n"
    out.write(fmt.format("NAME", "BYTES", "SHA8", "RESULT" if args.apply else "ACTION"))
    failed = 0
    for row in secretmirror.plan(rows, have, config["exclude"]):
        result = row["action"]
        if args.apply and result == "drop":
            result = secretmirror.drop(row["name"], config, age)
            failed += result != "dropped"
        out.write(fmt.format(row["name"], row["bytes"], row["sha8"] or "INSECURE", result))
    if not args.apply:
        out.write("dry run: nothing sent (--apply to send)\n")
    return 1 if failed else 0


def _run(args, out, err, stdin):
    if args.verb == "list":
        return _list(args, out)
    if args.verb == "drift":
        return _drift(args, out, err)
    if args.verb == "mirror":
        return _mirror(args, out, err)
    if not secretstore.valid_name(args.name):
        err.write("gb secret: invalid secret name (^[a-z0-9][a-z0-9._-]{0,63}$, "
                  "not ending in .expose)\n")
        return 2
    if args.verb == "put":
        info = secretstore.put(args.name, _read_value(args.name, stdin), replace=args.replace)
        out.write("stored {name} {bytes} bytes sha8 {sha8}\n".format(**info))
    elif args.verb == "rm":
        secretstore.remove(args.name)
        out.write("removed {0}\n".format(args.name))
    else:
        if args.all:
            projects = [secretstore.ALL_PROJECTS]
        elif args.none:
            projects = []
        else:
            if not all(secretstore.PROJECT_RE.match(p) for p in args.project):
                err.write("gb secret: invalid project id\n")
                return 2
            projects = args.project
        secretstore.expose(args.name, projects)
        out.write("{0} exposed to {1}\n".format(
            args.name, _exposed_text(secretstore.exposure(args.name))))
    return 0


def main(argv=None, out=None, err=None, stdin=None):
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    stdin = sys.stdin if stdin is None else stdin
    parser = _parser(out)
    try:
        args = parser.parse_args(sys.argv[1:] if argv is None else list(argv))
        if not args.verb:
            raise _Usage(parser.format_usage())
    except _Usage as exc:
        err.write("{0}gb secret: invalid arguments (values are read from stdin only)\n".format(exc))
        return 2
    except SystemExit as exc:           # --help
        return exc.code
    try:
        return _run(args, out, err, stdin)
    except secretstore.SecretExists:
        err.write("gb secret: {0} exists (use --replace)\n".format(args.name))
        return 3
    except KeyError:
        err.write("gb secret: unknown secret\n")
        return 4
    except secretstore.InsecureSecret as exc:
        err.write("gb secret: {0}\n".format(exc))
        return 1
    except ValueError as exc:
        # Only secretstore's own fixed messages; a codec error would quote the value.
        text = "unreadable input" if isinstance(exc, UnicodeError) else str(exc)
        err.write("gb secret: {0}\n".format(text))
        return 2
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        err.write("gb secret: no value read\n")
        return 2
    except OSError as exc:
        err.write("gb secret: the store failed: errno {0}\n".format(exc.errno))
        return 1
