"""Native Windows bootstrap for Mind's Eye's psmux workspace.

The workspace core deliberately speaks tmux. psmux implements that protocol
on Windows, so this module finds the native binary and makes its ``tmux.exe``
alias visible before the platform-neutral composer runs.
"""
from __future__ import annotations

import glob
import os
import shutil


class WindowsEyeError(Exception):
    pass


def psmux_bin():
    """Return the configured psmux/tmux executable, or an empty string."""
    explicit = os.environ.get("MINDSEYE_TMUX") or os.environ.get("GB_TMUX")
    if explicit and os.path.isfile(explicit):
        return os.path.abspath(explicit)
    for name in ("tmux.exe", "psmux.exe", "pmux.exe"):
        found = shutil.which(name)
        if found:
            return os.path.abspath(found)
    local = os.environ.get("LOCALAPPDATA") or ""
    for name in ("tmux.exe", "psmux.exe"):
        pattern = os.path.join(local, "Microsoft", "WinGet", "Packages",
                               "marlocarlo.psmux_*", name)
        matches = sorted(glob.glob(pattern))
        if matches:
            return os.path.abspath(matches[-1])
    return ""


def configure():
    """Expose psmux under the ``tmux`` name used by the shared workspace core."""
    binary = psmux_bin()
    if not binary:
        raise WindowsEyeError(
            "psmux is required on Windows; install it with: "
            "winget install --id marlocarlo.psmux --exact")
    directory = os.path.dirname(binary)
    entries = os.environ.get("PATH", "").split(os.pathsep)
    if directory.lower() not in {entry.lower() for entry in entries if entry}:
        os.environ["PATH"] = directory + os.pathsep + os.environ.get("PATH", "")
    os.environ.setdefault("MINDSEYE_TMUX", binary)
    os.environ.setdefault("GB_TMUX", binary)
    return binary


def main(argv):
    if argv == ["--browser"]:
        url = os.environ.get("MINDSEYE_URL") or ""
        if not url:
            import sys
            sys.stderr.write("eye: --browser needs MINDSEYE_URL (the stemd address, "
                             "e.g. http://127.0.0.1:7431/)\n")
            return 1
        os.startfile(url)  # type: ignore[attr-defined]
        return 0
    try:
        configure()
    except WindowsEyeError as exc:
        import sys
        sys.stderr.write("eye: %s\n" % exc)
        return 1
    # Continue into the ordinary tmux composer. psmux is the Windows tmux.
    return None
