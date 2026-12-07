#!/usr/bin/env python3
"""_stem.cmd_payload round-trips every argument through the Windows C runtime's command-line rules, and no cmd
metacharacter is ever outside quotes.

A .cmd tmux wrapper is run as `cmd.exe /d /s /c "<payload>"` (see _stem.cmd_payload). Two parsers read that line:
cmd.exe, which flips a quote state on every `"` and treats `| & < > ^` outside it as operators; and the C runtime
(msvcrt, the post-2008 rules), which splits it into argv: 2n backslashes then a quote are n backslashes and a
delimiter, 2n+1 are n backslashes and a literal quote, and inside quotes a doubled quote is one literal quote.
`crt_split` below is that second parser, written out; the test feeds the payload through it and wants the original
argv back, for the arguments that have gone wrong before (a trailing backslash: ["-c", "C:\\\\", "x"]).

usage: cmd_quote_test.py            exit 0 / 1
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bin"))
import _stem as C  # noqa: E402


def crt_split(line):
    """The Microsoft C runtime's argv rules for one command line (arguments after the program name too)."""
    args, i, n = [], 0, len(line)
    while True:
        while i < n and line[i] in " \t":
            i += 1
        if i >= n:
            return args
        arg, in_q = [], False
        while i < n:
            bs = 0
            while i < n and line[i] == "\\":
                bs += 1
                i += 1
            if i < n and line[i] == '"':
                arg.append("\\" * (bs // 2))
                if bs % 2:
                    arg.append('"')
                    i += 1
                elif in_q and i + 1 < n and line[i + 1] == '"':
                    arg.append('"')
                    i += 2
                else:
                    in_q = not in_q
                    i += 1
                continue
            arg.append("\\" * bs)
            if i >= n:
                break
            if line[i] in " \t" and not in_q:
                break
            arg.append(line[i])
            i += 1
        args.append("".join(arg))


def bare_metachars(line):
    """cmd's view: the metacharacters that sit outside quotes (every `"` flips the state; backslash means nothing)."""
    state, bare = False, []
    for ch in line:
        if ch == '"':
            state = not state
        elif not state and ch in "|&<>^":
            bare.append(ch)
    return bare


CASES = [
    ["-c", "C:\\", "x"],                       # the trailing backslash a reviewer found
    ["a\\\\", "b"], ["\\"], ["\\\\\\"], ["x\\\"y"], ["\\\"\\"], ["a\\\\\"b"], ["a\\\\\\\"b"],
    ["C:\\Program Files\\psmux\\tmux.exe", "list-windows"],
    [C.WIN_FMT], [C.PANE_FMT], ["-F", C.WIN_FMT, "-t", "sess:0.1"],
    ['say "hi" & more | less > out < in ^ caret'],
    ["", "empty first"], ["tab\there"], ["a b", "c  d"], ["%1", "%PATH%x"],
    ["\u2014 dash", "caf\u00e9"], ['"'], ['""'], ['"x"'], ["x\\"], ["x\\\\", ""],
]


def main():
    bad = 0
    for argv in CASES:
        payload = C.cmd_payload(argv)
        got = crt_split(payload)
        extra = bare_metachars(payload)
        if got != argv or extra:
            bad += 1
            print("FAIL  %r -> %s\n      the runtime reads %r%s" % (argv, payload, got,
                  ("; metacharacters outside quotes: %r" % extra) if extra else ""))
    # the whole command line cmd receives: the quote pair after /c is cmd's own boundary, and strips cleanly
    cl = C.cmd_argv(["t.cmd", "-F", C.WIN_FMT], comspec="cmd.exe")
    if not (cl[4].startswith('"') and cl[4].endswith('"') and cl[4][1:-1] == C.cmd_payload(["t.cmd", "-F", C.WIN_FMT])):
        bad += 1
        print("FAIL  cmd_argv does not wrap the payload in cmd's /s /c quote pair: %r" % (cl,))
    # the control: the old rule (only doubling quotes) mangles a trailing backslash, so this test would have caught it
    old = " ".join('"' + a.replace('"', '""') + '"' for a in ["-c", "C:\\", "x"])
    if crt_split(old) == ["-c", "C:\\", "x"]:
        bad += 1
        print("FAIL  the parser did not reproduce the trailing-backslash bug under the old rule: it proves nothing")
    if bad:
        print("cmd_quote_test: %d failure(s)" % bad)
        return 1
    print("cmd_quote_test: ok (%d argv round-trip the C runtime, none has a metacharacter outside quotes, and the "
          "old rule is shown to fail)" % len(CASES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
