"""The Fabric TUI — k9s for the agent fabric (CONTRACT.md, docs/notes/PROPOSALS-FABRIC-TUI.md).

A generic, full-screen terminal client of the fabric's own surface: live tables folded from the
local `events.jsonl` (no network, no token — cc-cockpit HANDOFF §2), a k9s-grade curses screen,
TUI-owned embedded PTY panes (no tmux nesting), and pinned sessions. Standard library only,
Python 3.8 (CONTRACT §0.1): curses + pty + selectors + urllib, nothing from pip.

Module map (each built against this package's internal contract):
  busfold.py  — fold events.jsonl -> resource rows (runners/sessions/jobs/peers). No network.
  model.py    — the resource registry: table schema + row builder per resource.
  vt.py       — a small, cell-exact VT emulator for shells the TUI FORKS (bytes -> grid).
  sgrpane.py  — an SGR-only renderer for EXISTING tmux sessions via `capture-pane -peN`.
  panes.py    — the PTY/pane manager (forked shells) + the capture-pane poller.
  screen.py   — the curses screen: one stack (crumbs/title/hints/esc), tables, filter, freshness.
  pins.py     — the pins file (generic {runner,name}) + the side panel.
  app.py      — the run loop wiring it together.
"""
from __future__ import annotations

__all__ = []
