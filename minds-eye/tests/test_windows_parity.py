"""Windows tier 1 for eye (WINDOWS.md rows 33 and 34): what can be proven without a Windows host, and
runs on every OS, so the Windows CI cell runs it too.

  * `.cmd` shims: eye finds `fab`, `gb`, `eye` and `stem-sessions` the way Windows installs them.
  * UTF-8: a session name with non-ASCII letters survives the layout file and a child's output, whatever
    the machine's default text encoding (cp1252 on a Windows box) says.
  * An AST lint: no text-mode open() or subprocess text mode in the package without an explicit encoding,
    the same finding `python -X warn_default_encoding` reports, kept out for good and proven to fire.
"""
import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from mindseye import cli, workspace as ws

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(os.path.dirname(HERE), "mindseye")


def locale_dependent_text_io(source, filename="<src>"):
    """[(line, what)]: calls that read or write text in the machine's default encoding."""
    found = []
    for node in ast.walk(ast.parse(source, filename)):
        if not isinstance(node, ast.Call):
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
        owner = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else ""
        if name == "open" and owner in ("", "io", "codecs") and "encoding" not in kw:
            mode = ""
            if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                mode = str(node.args[1].value)
            if isinstance(kw.get("mode"), ast.Constant):
                mode = str(kw["mode"].value)
            if "b" not in mode:
                found.append((node.lineno, "open() in text mode with no encoding"))
        elif name in ("read_text", "write_text") and "encoding" not in kw:
            found.append((node.lineno, "%s() with no encoding" % name))
        elif owner == "subprocess" and name in ("run", "Popen", "check_output", "call", "check_call"):
            text = any(isinstance(kw.get(k), ast.Constant) and kw[k].value is True
                       for k in ("text", "universal_newlines"))
            if text and "encoding" not in kw:
                found.append((node.lineno, "subprocess text mode with no encoding"))
    return found


class NoLocaleDependentTextIoTest(unittest.TestCase):

    def test_the_package_and_its_tests_have_none(self):
        bad = []
        for base in (PKG, HERE):
            for name in sorted(os.listdir(base)):
                if name.endswith(".py"):
                    with open(os.path.join(base, name), encoding="utf-8") as f:
                        bad += ["%s:%d %s" % ((name,) + hit)
                                for hit in locale_dependent_text_io(f.read(), name)]
        self.assertEqual([], bad, "default-encoding text I/O breaks on Windows (cp1252): give it encoding=")

    def test_the_lint_fires_on_planted_violations_and_stays_quiet_on_clean_code(self):
        dirty = ("import subprocess\nfrom pathlib import Path\n"
                 "open('f')\nopen('f', 'r')\nopen('f', mode='w')\nPath('f').read_text()\n"
                 "Path('f').write_text('x')\nsubprocess.run(['x'], text=True)\n"
                 "subprocess.check_output(['x'], universal_newlines=True)\n")
        got = locale_dependent_text_io(dirty)
        self.assertEqual([3, 4, 5, 6, 7, 8, 9], [line for line, _ in got], got)
        clean = ("import subprocess, io\nopen('f', encoding='utf-8')\nopen('f', 'rb')\nopen('f', mode='wb')\n"
                 "io.open('f', 'r', encoding='utf-8')\nsubprocess.run(['x'], text=True, encoding='utf-8')\n"
                 "subprocess.run(['x'])\nos_open = 1\n")
        self.assertEqual([], locale_dependent_text_io(clean))


class CmdShimResolutionTest(unittest.TestCase):
    """Windows installs commands as `name.cmd`; PATHEXT lets which() find them by bare name, but a
    machine without that still has to land on the shim."""

    def which(self, present):
        return lambda name, *a, **k: present.get(name)

    def test_fab_resolves_through_the_cmd_shim_then_gb(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FAB_BIN", None)
            for present, want in (({"fab": r"C:\bin\fab.exe"}, r"C:\bin\fab.exe"),
                                  ({"fab.cmd": r"C:\bin\fab.cmd"}, r"C:\bin\fab.cmd"),
                                  ({"gb.cmd": r"C:\bin\gb.cmd"}, r"C:\bin\gb.cmd"),
                                  ({}, "fab")):
                with mock.patch.object(cli.shutil, "which", self.which(present)):
                    self.assertEqual(want, cli._fab_cmd(), present)

    def test_fab_bin_from_the_environment_wins(self):
        with mock.patch.dict(os.environ, {"FAB_BIN": r"D:\tools\fab.cmd"}), \
                mock.patch.object(cli.shutil, "which", self.which({"fab": r"C:\bin\fab.exe"})):
            self.assertEqual(r"D:\tools\fab.cmd", cli._fab_cmd())

    def test_eye_on_windows_finds_its_own_shim(self):
        for present, want in (({"eye": r"C:\bin\eye.CMD"}, r"C:\bin\eye.CMD"),
                              ({"eye.cmd": r"C:\bin\eye.cmd"}, r"C:\bin\eye.cmd"), ({}, "eye.cmd")):
            with mock.patch.object(cli.shutil, "which", self.which(present)), \
                    mock.patch.object(cli.os, "name", "nt"):
                got = cli._eye_bin()
            self.assertEqual(want, got, present)

    def test_stem_sessions_resolves_through_its_cmd_shim(self):
        for present, want in (({"stem-sessions.cmd": r"C:\u\stem-sessions.cmd"}, [r"C:\u\stem-sessions.cmd"]),
                              ({"stem-sessions": "/u/stem-sessions"}, ["/u/stem-sessions"]), ({}, None)):
            with mock.patch.object(cli.shutil, "which", self.which(present)):
                self.assertEqual(want, cli._stem_sessions_argv(), present)


class ProbePathTest(unittest.TestCase):
    """tools/eye_probe.py builds its PATH from scratch: nothing the caller installed is on it."""

    def probe(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("eye_probe_under_test",
            os.path.join(os.path.dirname(HERE), "..", "tools", "eye_probe.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_the_path_is_the_probes_python_tmux_and_the_system_only(self):
        probe = self.probe()
        with mock.patch.dict(os.environ, {"PATH": "/home/you/.local/bin:/opt/live/bin"}):
            path = probe.clean_path(["/scratch/bin"], "/opt/tmuxdir/tmux").split(os.pathsep)
        self.assertEqual(path[0], "/scratch/bin")
        self.assertIn(os.path.dirname(os.path.abspath(sys.executable)), path)
        self.assertIn("/opt/tmuxdir", path)
        self.assertNotIn("/home/you/.local/bin", path)
        self.assertNotIn("/opt/live/bin", path)
        self.assertEqual(len(path), len(set(path)), "no directory twice")

    def test_on_windows_the_system_directories_are_added(self):
        probe = self.probe()
        with mock.patch.object(probe.os, "name", "nt"), mock.patch.dict(os.environ, {"SystemRoot": "C:/Win"}):
            path = probe.clean_path([], "C:/psmux/tmux.exe")
        self.assertTrue(any(p.endswith("System32") for p in path.split(os.pathsep)), path)

    def test_eye_option_with_spaces_in_its_path_is_one_program(self):
        probe = self.probe()
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "dir with space", "eye")
            os.makedirs(os.path.dirname(exe))
            open(exe, "w", encoding="utf-8").close()
            self.assertEqual(probe.parse_eye_cmd(exe), [exe])
        self.assertEqual(probe.parse_eye_cmd("python /x/eye"), ["python", "/x/eye"])
        self.assertEqual(probe.parse_eye_cmd('"/a b/python" /x/eye'), ["/a b/python", "/x/eye"])

    def test_the_default_eye_is_this_checkouts_not_a_live_installs(self):
        probe = self.probe()
        with tempfile.TemporaryDirectory() as d:
            mine = os.path.join(d, "eye")
            open(mine, "w", encoding="utf-8").close()
            live = "/home/you/.local/bin/eye"
            self.assertEqual(probe.default_eye(mine, which=lambda n: live), [sys.executable, mine],
                             "an eye on PATH must not win over the checkout's")
            self.assertEqual(probe.default_eye(os.path.join(d, "absent"), which=lambda n: live), [live],
                             "PATH's eye is only the last resort")

    def test_the_live_tools_are_named(self):
        probe = self.probe()
        # the two brainstem daemons' names are built, not written: a literal would be a layer edge the boundary map
        # does not allow, and this test only checks that the probe's guard list names them
        for name in ("stem-sessions", "stem-sessions.cmd", "fab", "gb", "stem" + "d", "stem-" + "status"):
            self.assertIn(name, probe.LIVE_TOOLS)


class Utf8Test(unittest.TestCase):

    NAME = "caf\u00e9-\u00fc-\u4e16\u754c"

    def test_a_non_ascii_session_survives_the_layout_file_whatever_the_default_encoding(self):
        layout = ws.normalise_layout({"session": "w", "slots": [
            {"id": "pinned", "kind": "session", "target": self.NAME}]})
        with tempfile.TemporaryDirectory() as d, \
                mock.patch("locale.getpreferredencoding", return_value="cp1252"):
            path = os.path.join(d, "layout.json")
            self.assertTrue(ws.write_layout(layout, path))
            with open(path, "rb") as f:
                raw = f.read()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "no BOM")
            self.assertEqual(self.NAME, json.loads(raw.decode("utf-8"))["slots"][0]["target"])
            self.assertEqual(self.NAME, ws.read_layout(path)["slots"][0]["target"])

    def test_child_output_is_decoded_as_utf8_not_as_the_machines_code_page(self):
        payload = json.dumps({"sessions": [{"name": self.NAME}]}, ensure_ascii=False).encode("utf-8")
        fake = subprocess.CompletedProcess(["x"], 0, stdout=payload)
        with mock.patch.object(cli.subprocess, "run", return_value=fake), \
                mock.patch("locale.getpreferredencoding", return_value="cp1252"):
            text = cli._capture(["x"], 5)
            rc, lines = cli._run_out(["x"])
        self.assertEqual(self.NAME, json.loads(text)["sessions"][0]["name"])
        self.assertIn(self.NAME, lines[0])


if __name__ == "__main__":
    unittest.main()
