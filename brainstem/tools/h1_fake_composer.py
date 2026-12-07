#!/usr/bin/env python3
"""tools/h1_fake_composer.py — a stand-in Claude Code composer for the H1 bench.

    python3 tools/h1_fake_composer.py OUTDIR

Run ONLY inside a pane on a private tmux server (tools/h1_send_bench.sh starts
it as `exec -a claude`, so tmux reports the pane's command as `claude` and
stemd treats it as an agent). It puts the tty in RAW mode, as a real composer
does, and paints the shape stemd's readers parse: a rule, a `❯ ` composer row
holding every byte received so far (wrapped, continuation rows indented), a
rule, and a bypass-permissions footer.

  every byte but CR   appended to the composer, exactly as received. Shown as
                      typed while it is one line of at most CHIP_ROWS rows; a
                      multi-line or longer text shows the way Claude Code shows
                      a paste, as one chip row `[Pasted text #N +M lines]` (the
                      shape of the capture behind 7f73c93), which keeps the
                      `❯` row inside stemd's 40-row read
  CR (Enter)          a SUBMIT: the composer's bytes are written to
                      OUTDIR/sub-<n>.bin (n = 1, 2, ...), the composer clears,
                      and a "turn" spinner with "esc to interrupt" shows for
                      TURN_SECS, then the pane is idle again

So `sub-<n>.bin` existing is the submitted marker, and its bytes are what the
composer held at that Enter: byte-exact receipt is `cmp` against what was sent.
An Enter on an empty composer still writes an (empty) sub file, so a second
Enter cannot hide. Control bytes other than CR, LF and TAB are also logged to
OUTDIR/control.log (offsets and values only), because no H1 send should carry
one. Nothing here reads or writes anything outside OUTDIR.
"""
import os
import select
import shutil
import sys
import time
import tty

TURN_SECS = 3.0         # longer than stemd's VERIFY_AFTER (1.5 s): the turn is seen
TICK = 0.25             # repaint period while a turn runs (a live spinner repaints)
CHIP_ROWS = 8           # a one-line text longer than this many rows becomes a chip


def composer_rows(buf, subs, width):
    """The composer's rows for `buf`: typed text, or one paste chip."""
    text = buf.decode("utf-8", "replace")
    inner = max(8, width - 2)
    if "\n" in text or len(text) > CHIP_ROWS * inner:
        return ["\u276f [Pasted text #%d +%d lines]" % (subs + 1, text.count("\n"))]
    text = text.replace("\t", " ")
    body = [text[i:i + inner] for i in range(0, len(text), inner)] or [""]
    return ["\u276f " + body[0]] + ["  " + b for b in body[1:]]


def paint(buf, busy_since, subs, width, height):
    rule = "\u2500" * max(8, width)
    rows = ["\u25cf h1 bench composer: %d submitted" % subs, ""]
    if busy_since is not None:
        rows.append("\u273b Cooking\u2026 (%ds \u00b7 esc to interrupt)"
                    % int(time.time() - busy_since))
    else:
        rows.append("\u273b Cooked for %ds" % int(TURN_SECS))
    rows.append("")
    footer = [rule, "  \u23f5\u23f5 bypass permissions on (shift+tab to cycle)"]
    out = rows + [rule] + composer_rows(buf, subs, width) + footer
    out = out[-height:]
    sys.stdout.write("\x1b[H\x1b[2J" + "\r\n".join(out))
    sys.stdout.flush()


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("usage: h1_fake_composer.py OUTDIR\n")
        return 2
    out = argv[1]
    os.makedirs(out, exist_ok=True)
    fd = sys.stdin.fileno()
    tty.setraw(fd)
    buf, subs, busy_since, offset = b"", 0, None, 0
    ctl = open(os.path.join(out, "control.log"), "a")
    while True:
        width, height = shutil.get_terminal_size((200, 60))
        paint(buf, busy_since, subs, width, height)
        r, _, _ = select.select([fd], [], [], TICK)
        if busy_since is not None and time.time() - busy_since >= TURN_SECS:
            busy_since = None
        if not r:
            continue
        data = os.read(fd, 65536)
        if not data:
            return 0
        for b in data:
            if b == 0x0d:                           # Enter: submit
                subs += 1
                path = os.path.join(out, "sub-%d.bin" % subs)
                with open(path + ".tmp", "wb") as f:
                    f.write(buf)
                os.replace(path + ".tmp", path)     # whole or absent, never partial
                buf, busy_since = b"", time.time()
            else:
                if b < 0x20 and b not in (0x0a, 0x09) or b == 0x7f:
                    ctl.write("offset %d byte 0x%02x\n" % (offset, b))
                    ctl.flush()
                buf += bytes([b])
            offset += 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
