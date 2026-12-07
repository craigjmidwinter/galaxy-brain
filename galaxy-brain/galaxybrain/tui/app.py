"""The Fabric TUI entry point — the thin launcher around the screen.

WHY THIS IS THIN. The run loop, the one-stack, the layout, and every fact-deciding line live in
`screen.py`, split so the logic is testable without a terminal. This module is only the front
door: it resolves what the user asked for and hands off. `bin/fab` calls `run_screen`; keeping
that one call here means the binary stays a resolver of the package and nothing more, exactly
like the sibling `bin/gb`/`bin/gbd`.

WHAT LAUNCHES THE SCREEN. `fab` with no resource (or `fab top`) opens the live screen on the
current fabric, landing on `runners`. `fab <resource>` with no `--once/--json` opens it on that
resource. The non-interactive `fab <resource> --once/--json` paths are wave 1 and stay in
`bin/fab` unchanged. A non-tty is refused with a clear message and a non-zero exit, never a
traceback (the screen's own guard, in `screen.run_on_fabric`).

READ-ONLY (handoff §6). There is nothing here — or anywhere the screen reaches — that posts,
cancels, admits, requests, or ends anything on the fabric. The TUI is a witness.
"""
from __future__ import annotations

from . import screen


def run_screen(resource_name=None):
    """Launch the live curses screen on the current fabric, starting on `resource_name` (or the
    landing `runners` view when None/unknown). Returns a process exit code; the non-tty case is
    handled inside with a clear message rather than a crash."""
    return screen.run_on_fabric(resource_name)
