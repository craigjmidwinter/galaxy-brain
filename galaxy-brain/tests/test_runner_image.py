"""The lane image (install/runner-image/Dockerfile + entrypoint.sh), read as text. It is written, not built: nothing here runs docker or a build.

Pinned: the base is `ubuntu:24.04@sha256:<64 hex>` (never the bare tag), gb comes from a 40-hex GB_SHA copied from the build context, and Claude Code from a
committed package.json + package-lock.json (an exact x.y.z, an sha512 integrity on every package) installed with `npm ci --ignore-scripts`, never a bare
`npm install`. Node.js is the official nodejs.org linux-x64 tarball at an exact version, checked against a 64-hex sha256 before it is unpacked (never apt's
nodejs, which is 18 on 24.04). Non-root: the image ends as the numeric user the provider runs lanes as. Nothing secret: no
ENV, no ARG or LABEL naming a token, key or password, no login, no git clone, no docker socket. The entrypoint exits at the GB_EXPIRES deadline it is handed and reads
no variable a secret could ride in.
"""
import json
import os
import re
import subprocess
import time
import unittest

from galaxybrain.cloud import docker as dk

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE_DIR = os.path.join(HERE, "..", "install", "runner-image")


def read(name):
    with open(os.path.join(IMAGE_DIR, name), encoding="utf-8") as f:
        return f.read()


def instructions(text):
    """The Dockerfile's instruction lines, comments dropped and continuations joined."""
    out, cur = [], ""
    for line in text.splitlines():
        if line.strip().startswith("#") and not cur:
            continue
        if line.rstrip().endswith("\\"):
            cur += line.rstrip()[:-1].strip() + " "
            continue
        cur += line.strip()
        if cur.strip():
            out.append(cur.strip())
        cur = ""
    return out


class TheImage(unittest.TestCase):

    def setUp(self):
        self.text = read("Dockerfile")
        self.lines = instructions(self.text)

    def test_the_base_is_ubuntu_24_04_and_never_latest(self):
        froms = [ln for ln in self.lines if ln.upper().startswith("FROM ")]
        self.assertEqual(1, len(froms))
        self.assertRegex(froms[0], r"\AFROM ubuntu:24\.04@sha256:[0-9a-f]{64}\Z", "the base is pinned by digest, never the bare tag")
        self.assertNotIn(":latest", self.text)

    def test_gb_is_a_40_hex_sha_copied_from_the_context_and_claude_code_an_exact_version(self):
        self.assertIn("ARG GB_SHA", self.lines)
        self.assertIn("ARG CLAUDE_CODE_VERSION", self.lines)
        self.assertIn("grep -Eqx '[0-9a-f]{40}'", self.text)
        self.assertIn("grep -Eqx '[0-9]+\\.[0-9]+\\.[0-9]+'", self.text)
        self.assertTrue(any(ln.startswith("COPY ") and " gb/ " in ln for ln in self.lines))
        self.assertIn("gb-runner:<40 hex>", self.text, "the build comment names the only image name the provider starts")

    def test_claude_code_comes_from_the_lockfile_with_npm_ci_and_no_install_scripts(self):
        body = "\n".join(self.lines)
        self.assertNotIn("npm install", body, "never a bare npm install")
        self.assertNotIn("npm i ", body)
        self.assertNotRegex(body, r"npm\s+(?:install|i|add)\b")
        npm = [ln for ln in self.lines if re.search(r"(?:\ARUN|&&|;|\|\|)\s*(?:\S*/)?npm\s", ln)]       # an npm COMMAND, not a package name
        self.assertEqual(1, len(npm), npm)
        self.assertIn("/opt/node/bin/npm ci --ignore-scripts", npm[0], "the pinned node's npm, never another")
        self.assertNotIn(" -g", npm[0])
        self.assertNotIn("--global", npm[0])
        self.assertIn("cd /opt/claude-code", npm[0])
        copies = [ln for ln in self.lines if ln.startswith("COPY ") and "package-lock.json" in ln]
        self.assertEqual(["COPY --chown=10001:10001 claude-code/package.json claude-code/package-lock.json /opt/claude-code/"], copies)
        before = [ln for ln in self.lines[:self.lines.index(npm[0])] if ln.upper().startswith("USER ")]
        self.assertEqual("USER 10001:10001", before[-1], "npm ci runs as the lane user, never root")
        self.assertIn('grep -Fq "\\"@anthropic-ai/claude-code\\": \\"${CLAUDE_CODE_VERSION}\\""', self.text, "the build arg must equal the pinned version")
        self.assertIn("chown -R root:root /opt/claude-code", self.text)

    def test_the_lockfile_pins_every_package_by_sha512_integrity(self):
        with open(os.path.join(IMAGE_DIR, "claude-code", "package.json"), encoding="utf-8") as f:
            pkg = json.load(f)
        with open(os.path.join(IMAGE_DIR, "claude-code", "package-lock.json"), encoding="utf-8") as f:
            lock = json.load(f)
        self.assertEqual(["@anthropic-ai/claude-code"], list(pkg["dependencies"]))
        version = pkg["dependencies"]["@anthropic-ai/claude-code"]
        self.assertRegex(version, r"\A[0-9]+\.[0-9]+\.[0-9]+\Z", "an exact x.y.z, never a range")
        self.assertTrue(pkg.get("private"))
        self.assertEqual(3, lock["lockfileVersion"])
        self.assertEqual(pkg["dependencies"], lock["packages"][""]["dependencies"])
        deps = {k: v for k, v in lock["packages"].items() if k}
        self.assertIn("node_modules/@anthropic-ai/claude-code", deps)
        self.assertEqual(version, deps["node_modules/@anthropic-ai/claude-code"]["version"])
        for name, entry in deps.items():
            self.assertRegex(entry.get("integrity", ""), r"\Asha512-[A-Za-z0-9+/]{86}==\Z", name)
            self.assertTrue(entry.get("resolved", "").startswith("https://registry.npmjs.org/"), name)
            self.assertEqual(version, entry["version"], name)
        self.assertIn("node_modules/@anthropic-ai/claude-code-linux-x64", deps, "the native package the Dockerfile links by fixed path is locked")

    def test_the_native_binary_is_linked_by_a_fixed_path_not_by_a_package_script(self):
        link = [ln for ln in self.lines if "ln -s" in ln and "claude-code" in ln]
        self.assertEqual(1, len(link))
        self.assertIn('BIN="/opt/claude-code/node_modules/@anthropic-ai/claude-code-$PLAT/claude"', link[0])
        self.assertIn("amd64) PLAT=linux-x64", link[0])
        self.assertNotIn("arm64", link[0], "linux-x64 only, like the pinned node")
        self.assertNotIn("install.cjs", link[0])
        self.assertNotIn("node ", link[0])

    def test_nothing_is_cloned_fetched_by_script_or_logged_into(self):
        body = "\n".join(self.lines).lower()
        for banned in ("git clone", "curl ", "wget ", "add http", "| sh", "|sh", "| bash", "pip install", "docker login", "claude login", "setup-token",
                       "gh auth", "npm login", "npm adduser", "ssh "):
            self.assertNotIn(banned, body, banned)

    def test_nothing_secret_rides_in(self):
        self.assertEqual([], [ln for ln in self.lines if ln.upper().startswith("ENV ")])
        for ln in self.lines:
            if ln.upper().startswith(("ARG ", "LABEL ")):
                self.assertNotRegex(ln.lower(), r"token|secret|password|key|credential|auth", ln)
        for banned in ("docker.sock", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "/.claude", "~/.claude", ".credentials", "--secret", "id_rsa", "id_ed25519"):
            self.assertNotIn(banned, self.text, banned)
        self.assertEqual([], [ln for ln in self.lines if ln.upper().startswith("VOLUME ")], "the provider gives /work an anonymous volume; the image declares none")

    def test_it_ends_as_the_numeric_non_root_user_the_provider_runs_lanes_as(self):
        users = [ln.split(None, 1)[1] for ln in self.lines if ln.upper().startswith("USER ")]
        self.assertTrue(users)
        self.assertRegex(users[-1], r"\A[1-9][0-9]*:[1-9][0-9]*\Z")
        self.assertEqual(dk.LANE_USER, users[-1])
        self.assertIn("useradd --uid %s --gid %s" % tuple(dk.LANE_USER.split(":")), self.text)
        self.assertEqual(dk.WORK, [ln.split(None, 1)[1] for ln in self.lines if ln.upper().startswith("WORKDIR ")][-1])

    def test_the_packages_are_pinned_to_this_list(self):
        """A package change is a security-boundary change, reviewed before a build: this pins the list so it cannot drift silently."""
        apt = [ln for ln in self.lines if "apt-get install" in ln]
        self.assertEqual(1, len(apt))
        pkgs = apt[0].split("--no-install-recommends", 1)[1].split("&&", 1)[0].split()
        self.assertEqual(["ca-certificates", "git", "python3", "tmux"], pkgs)

    def test_no_apt_nodejs_or_npm(self):
        """Ubuntu 24.04's nodejs is 18; claude-code needs >= 22, so node comes only from the pinned tarball."""
        for ln in self.lines:
            if "apt-get install" in ln:
                self.assertNotRegex(ln, r"\b(?:nodejs|npm|node)\b", ln)
        self.assertNotIn("nodesource", self.text.lower())

    def test_node_is_the_pinned_official_tarball_checked_by_sha256(self):
        node = [ln for ln in self.lines if "/tmp/node.tar.gz" in ln and ln.startswith("RUN ")]
        self.assertEqual(1, len(node), node)
        m = re.search(r"source=node-v(\d+)\.(\d+)\.(\d+)-linux-x64\.tar\.gz,target=/tmp/node\.tar\.gz", node[0])
        self.assertTrue(m, "an exact vX.Y.Z linux-x64 tarball, bind-mounted from the context")
        version = "v%s.%s.%s" % m.groups()
        self.assertRegex(node[0], r'echo "[0-9a-f]{64}  /tmp/node\.tar\.gz" > /tmp/node\.sha256 && sha256sum -c /tmp/node\.sha256 &&', "a 64-hex sha256 check")
        self.assertLess(node[0].index("sha256sum -c"), node[0].index("tar -xzf"), "checked before it is unpacked")
        self.assertIn("tar -xzf /tmp/node.tar.gz -C /opt/node --strip-components=1 --no-same-owner", node[0])
        self.assertIn("chown -R root:root /opt/node", node[0])
        self.assertIn('[ "$(/usr/local/bin/node --version)" = %s ]' % version, node[0])
        self.assertIn("https://nodejs.org/dist/%s/node-%s-linux-x64.tar.gz" % (version, version), self.text)
        self.assertIn("https://nodejs.org/dist/%s/SHASUMS256.txt" % version, self.text)
        with open(os.path.join(IMAGE_DIR, "claude-code", "package-lock.json"), encoding="utf-8") as f:
            lock = json.load(f)
        need = lock["packages"]["node_modules/@anthropic-ai/claude-code"]["engines"]["node"]
        self.assertRegex(need, r"\A>=\d+\.\d+\.\d+\Z")
        self.assertGreaterEqual(int(m.group(1)), int(need[2:].split(".")[0]), "the node it ships meets claude-code's engines.node %s" % need)

    def test_the_entrypoint_is_the_lane_s_pid_1(self):
        self.assertEqual('ENTRYPOINT ["/opt/gb-lane/entrypoint.sh"]', [ln for ln in self.lines if ln.upper().startswith("ENTRYPOINT ")][-1])

    def test_the_wording_is_lane_container_never_sandbox(self):
        self.assertNotIn("sandbox", self.text.lower().replace("not a sandbox against hostile code", ""))


class TheEntrypoint(unittest.TestCase):

    def setUp(self):
        self.path = os.path.join(IMAGE_DIR, "entrypoint.sh")
        self.text = read("entrypoint.sh")

    def test_it_exits_at_the_gb_expires_deadline_it_is_handed(self):
        self.assertTrue(self.text.startswith("#!/bin/sh\n"))
        self.assertIn("GB_EXPIRES=$1", self.text)
        self.assertIn('[ "$NOW" -ge "$GB_EXPIRES" ] && exit 0', self.text)
        self.assertIn("trap 'exit 0' TERM INT", self.text)

    def test_it_reads_no_secret_and_starts_nothing_else(self):
        code = "\n".join(ln for ln in self.text.splitlines() if not ln.lstrip().startswith("#"))
        for banned in ("claude", "git ", "curl", "wget", "ssh", "TOKEN", "KEY", "SECRET", "PASSWORD", "$HOME", "docker", "eval", "exec ", "nohup"):
            self.assertNotIn(banned, code, banned)
        self.assertEqual(["date +%s"], re.findall(r"\$\(([^()]*)\)", code), "the one command substitution is the clock")
        self.assertEqual(1, code.count("sleep "), "the only other program it starts is sleep")
        names = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", code))
        self.assertEqual({"NOW", "GB_EXPIRES", "LEFT"}, names)

    def test_it_runs_as_written_a_past_deadline_exits_0_and_a_bad_one_exits_2(self):
        """Run by /bin/sh directly (no container): the only side effect is `date` and `sleep`."""
        env = {"PATH": "/usr/bin:/bin"}
        past = subprocess.run(["/bin/sh", self.path, str(int(time.time()) - 5)], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30)
        self.assertEqual(0, past.returncode, past.stderr)
        for bad in ([], [""], ["soon"], ["-1"], ["12 34"]):
            p = subprocess.run(["/bin/sh", self.path] + bad, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            self.assertEqual(2, p.returncode, bad)


if __name__ == "__main__":
    unittest.main()
