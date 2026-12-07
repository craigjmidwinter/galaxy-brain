#!/usr/bin/env python3
"""tools/h1_fake_composer_win.py: the H1 stand-in composer for a Windows pane (msvcrt, no termios).

    claude.exe tools\\h1_fake_composer_win.py OUTDIR      (tools/h1_send_win.py starts it)

The same contract as tools/h1_fake_composer.py, which needs termios and cannot run on Windows:
every character but Enter is appended to the composer exactly as received; Enter (CR) is a SUBMIT
that writes the composer's UTF-8 bytes to OUTDIR/sub-<n>.bin (whole or absent), clears it and shows a
"turn" spinner with "esc to interrupt" for TURN_SECS. Control characters other than LF and TAB are
logged (offset and value only) to OUTDIR/control.log: no H1 send should carry one. It also paints the
shape stemd's readers parse (a rule, a composer row, a bypass-permissions footer).

It reads with msvcrt.getwch, which hands over one UTF-16 code unit at a time: a surrogate pair is
joined before it is encoded, so a character outside the BMP is still received byte-exact.
Run it ONLY in a pane on a private psmux server. Nothing here reads or writes outside OUTDIR.
"""
import os
import shutil
import sys
import time

try:
    import msvcrt
except ImportError:                                   # the driver's Linux dry run never reaches here
    msvcrt = None

TURN_SECS = 3.0
TICK = 0.25
CHIP_ROWS = 8


def composer_rows(text, subs, width):
    inner = max(8, width - 2)
    if "\n" in text or len(text) > CHIP_ROWS * inner:
        return ["❯ [Pasted text #%d +%d lines]" % (subs + 1, text.count("\n"))]
    text = text.replace("\t", " ")
    body = [text[i:i + inner] for i in range(0, len(text), inner)] or [""]
    return ["❯ " + body[0]] + ["  " + b for b in body[1:]]


def paint(text, busy_since, subs, width, height):
    rule = "─" * max(8, width)
    rows = ["● h1 bench composer: %d submitted" % subs, ""]
    if busy_since is not None:
        rows.append("✻ Cooking… (%ds · esc to interrupt)" % int(time.time() - busy_since))
    else:
        rows.append("✻ Cooked for %ds" % int(TURN_SECS))
    rows.append("")
    out = (rows + [rule] + composer_rows(text, subs, width)
           + [rule, "  ⏵⏵ bypass permissions on (shift+tab to cycle)"])[-height:]
    sys.stdout.write("\x1b[H\x1b[2J" + "\r\n".join(out))
    sys.stdout.flush()


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("usage: h1_fake_composer_win.py OUTDIR\n")
        return 2
    if msvcrt is None:
        sys.stderr.write("h1_fake_composer_win: Windows only (msvcrt)\n")
        return 2
    out = argv[1]
    os.makedirs(out, exist_ok=True)
    text, subs, busy_since, offset, high = "", 0, None, 0, ""
    ctl = open(os.path.join(out, "control.log"), "a")
    last_paint = 0.0
    while True:
        now = time.time()
        if busy_since is not None and now - busy_since >= TURN_SECS:
            busy_since = None
        if now - last_paint >= TICK:
            width, height = shutil.get_terminal_size((200, 60))
            paint(text, busy_since, subs, width, height)
            last_paint = now
        if not msvcrt.kbhit():
            time.sleep(0.02)
            continue
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):                    # a special key: its second code is not text
            msvcrt.getwch()
            continue
        if "\ud800" <= ch <= "\udbff":                # the first half of a surrogate pair
            high = ch
            continue
        if "\udc00" <= ch <= "\udfff" and high:
            ch, high = (high + ch).encode("utf-16", "surrogatepass").decode("utf-16"), ""
        if ch == "\r":                                # Enter: submit
            subs += 1
            path = os.path.join(out, "sub-%d.bin" % subs)
            with open(path + ".tmp", "wb") as f:
                f.write(text.encode("utf-8"))
            os.replace(path + ".tmp", path)
            text, busy_since = "", time.time()
            last_paint = 0.0
        else:
            if (ord(ch[0]) < 0x20 and ch not in ("\n", "\t")) or ch == "\x7f":
                ctl.write("offset %d char 0x%02x\n" % (offset, ord(ch[0])))
                ctl.flush()
            text += ch
        offset += 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
