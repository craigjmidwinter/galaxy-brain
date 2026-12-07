"""The ONE edge eye has on skein, gathered into one file so it can be seen and audited.

eye depends on skein; skein never depends on eye. That direction is the whole reason the
split is cheap, and it is easy to erode by accident — an import added in passing deep inside a
module is invisible until someone tries to build one repo without the other. So every symbol
eye borrows is re-exported here, and nothing else in `mindseye` imports from skein directly.
The surface is then a file you can read in ten seconds:

    state_home()   where fab keeps its state; eye puts its layout beside it
    ensure_dir()   the same 0700 directory discipline skein uses
    observe        session enumeration — what sessions exist, on which node, how to reach them
    host_for()     a runner name's `host=` label (with its ssh user), for a remote slot
    navigator_min_cols()  the narrowest pane `fab` renders in, asked rather than copied

That last one is the interesting dependency and the correct one. eye composes arrangements of
sessions; knowing which sessions EXIST is the fabric's job, not the composer's, and duplicating
skein's observer here would mean two things that could disagree about the fleet.

IF SKEIN IS ABSENT, eye degrades rather than crashes: the layout still loads, saves and
renders, and only the parts that need to know about sessions go quiet. That matters because a
workspace whose command slots are an editor and a log tail is perfectly useful on a machine with
no fabric on it, and refusing to start there would be a self-inflicted coupling.
"""
from __future__ import annotations

import os

#: What the navigator needs to render at all, when skein cannot be asked. `fab` measures its own
#: minimum against the USABLE width, after the column it reserves against terminal autowrap, so
#: the pane must be one wider than that number.
FALLBACK_NAVIGATOR_MIN = 49

try:
    from galaxybrain import ensure_dir as _ensure_dir
    from galaxybrain import state_home as _state_home
    from galaxybrain import labels as _labels
    from galaxybrain.tui import observe as _observe
    from galaxybrain.tui.screen import MIN_COLS as _MIN_COLS
    SKEIN = True
except ImportError:
    try:
        # Compatibility with installations from before the Galaxy Brain rename.
        from agentfabric import ensure_dir as _ensure_dir
        from agentfabric import state_home as _state_home
        from agentfabric import labels as _labels
        from agentfabric.tui import observe as _observe
        from agentfabric.tui.screen import MIN_COLS as _MIN_COLS
        SKEIN = True
    except ImportError:                                 # pragma: no cover - exercised by hand
        SKEIN = False
        _observe = None
        _labels = None
        _MIN_COLS = FALLBACK_NAVIGATOR_MIN - 1

        def _state_home():
            """Use the fabric's default state location when it is not installed."""
            return os.path.abspath(os.path.expanduser(
                os.environ.get("GB_STATE") or os.environ.get("FABRIC_STATE") or "~/.fabric"))

        def _ensure_dir(path, mode=0o700):
            try:
                os.makedirs(path, mode=mode, exist_ok=True)
            except OSError:
                pass
            return path

if not SKEIN:
    _labels = None


def state_home():
    return _state_home()


def ensure_dir(path, mode=0o700):
    return _ensure_dir(path, mode)


class _NoObserver(object):
    """Stands in for skein's observer when skein is absent: no sessions, no local node name.

    Every caller already handles an empty result — a workspace with nothing to point a session
    slot at is the same situation as a fresh machine before anything has started — so the absent
    case needs no special branch anywhere else.
    """

    @staticmethod
    def observe(*_args, **_kwargs):
        return []

    @staticmethod
    def local_node_name():
        return "local"


observe = _observe if _observe is not None else _NoObserver()


def host_for(node):
    """Resolve a runner name to its ``host=`` inventory label."""
    if not node or _labels is None:
        return ""
    try:
        for _fingerprint, record in (_labels.read_inventory() or {}).items():
            if record.get("name") == node:
                labels = record.get("labels") or {}
                host = labels.get("host", "")
                user = labels.get("ssh_user", "") or labels.get("user", "")
                return ("%s@%s" % (user, host)) if user and host else host
    except Exception:
        pass
    return ""


def navigator_min_cols():
    """The narrowest pane `fab` will render in, ASKED rather than assumed.

    eye's default layout once gave the navigator 44 columns while fab's minimum is 49, so a
    first run opened onto fab's own too-small card. The degradation was correct; the default that
    triggered it was not. Copying the number here would have made the same drift possible again
    the next time fab's layout changes, so it is read from fab and only guessed when skein is
    absent.

    `+ 1` because fab measures its minimum against the USABLE width — it reserves the last column
    against a terminal autowrap quirk — so the PANE has to be one wider than the number it
    reports.
    """
    try:
        return int(_MIN_COLS) + 1
    except (TypeError, ValueError):
        return FALLBACK_NAVIGATOR_MIN
