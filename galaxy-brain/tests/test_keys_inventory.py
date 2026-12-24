"""`gb keys inventory`: every row kind, names only, in a temp state seeded with fake files."""
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from galaxybrain import keyledger, keyscli, secretstore, transport

KINDS = ("identity", "legacy-token", "peer-cred", "peer-token", "tls-cert", "tls-pin",
         "link-key", "secret", "deploy-key")
#: Inside every seeded secret, token, credential and private key.
SENTINEL = "Zx9SENTINELq7"
PEER_FP = "SHA256:" + "A" * 43
DER = b"not really a certificate, only its bytes"
CERT = ("-----BEGIN CERTIFICATE-----\n%s\n-----END CERTIFICATE-----\n"
        % base64.b64encode(DER).decode("ascii"))


class InventoryTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        bus = os.path.join(self.tmp, "bus.jsonl")
        env = {name: self.state for name in ("GB_STATE", "FABRIC_STATE", "CC_COCKPIT_STATE")}
        env.update(GB_BUS=bus, FABRIC_BUS=bus)
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def put(self, rel, text):
        path = os.path.join(self.state, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(path, 0o600)
        return path

    def seed(self):
        blob = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519 public half").decode("ascii")
        self.put("peer/key", SENTINEL)
        self.put("peer/pub", "ssh-ed25519 %s fabric-peer:x\n" % blob)
        self.put("peer/key.rotated-20260101-000000", SENTINEL)
        self.put("token", SENTINEL)
        self.put("token.retired", "sha256:%s\n" % ("1" * 64))
        self.put("legacy-token-ok", "")
        self.put("runners", "%s farm-a os=linux\n" % PEER_FP)
        self.put(os.path.relpath(transport.peer_creds_path(PEER_FP), self.state), SENTINEL)
        self.put("peer-tokens", "%s farm-a sha256:%s role=runner issued=2026-01-01T00:00:00Z "
                                "via=admit\n%s garbage\n" % (PEER_FP, "2" * 64, SENTINEL))
        self.put("tls/key.pem", SENTINEL)
        self.put("tls/cert.pem", CERT)
        self.put("tls/pins", "farm-a farm-a.example 8789 %s\n%s\n" % ("3" * 64, SENTINEL))
        self.put("links/farm-a.key", SENTINEL)
        secretstore.put("api-token", SENTINEL.encode("ascii"))
        record = keyledger.request("o/r", "node-a", "proj/lane", "tmpl", "0123abcd", "tester")
        keyledger.transition(record["key_id"], "added", "tester", forge_id=7,
                             fingerprint="SHA256:" + "B" * 43)
        keyledger.request("o/requested-only", "node-a", "proj/two", "tmpl", "0123abcd", "tester")
        return record["key_id"]

    def run_inventory(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        rc = keyscli.main(["inventory"] + list(extra), out=out, err=err)
        return rc, out.getvalue(), err.getvalue()

    def rows(self):
        rc, out, err = self.run_inventory("--json")
        self.assertEqual((rc, err), (0, ""))
        return {r["kind"]: r for r in json.loads(out) if r["name"] != "-"}, out

    def test_every_kind_appears_and_no_value_is_printed(self):
        key_id = self.seed()
        rows, as_json = self.rows()
        self.assertEqual(sorted(rows), sorted(KINDS))
        rc, text, err = self.run_inventory()
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(set(line.split()[0] for line in text.splitlines())), sorted(KINDS))
        for output in (as_json, text, err):
            self.assertNotIn(SENTINEL, output)
            self.assertNotIn("2" * 64, output)          # a credential's hash is not a name
        self.assertIn("rotated-predecessor=yes", rows["identity"]["detail"])
        self.assertEqual(rows["legacy-token"]["detail"],
                         "token=present retired-record=yes legacy-switch=on")
        self.assertEqual(rows["peer-cred"]["name"], "farm-a")
        self.assertEqual(rows["peer-token"]["detail"], "role=runner via=admit")
        self.assertIn(hashlib.sha256(DER).hexdigest(), rows["tls-cert"]["detail"])
        self.assertEqual(rows["tls-pin"]["detail"],
                         "host=farm-a.example port=8789 sha256=" + "3" * 64)
        self.assertEqual(rows["secret"]["name"], "api-token")
        self.assertEqual(rows["deploy-key"]["name"], key_id)
        self.assertEqual(rows["deploy-key"]["detail"], "repo=o/r lane=proj/lane state=added")
        self.assertNotIn("requested-only", text)
        self.assertEqual(text.count("malformed-lines=1"), 2)

    def test_missing_tools_give_markers_not_failure(self):
        self.seed()
        with mock.patch.object(keyscli.subprocess, "run", side_effect=FileNotFoundError):
            rows, _ = self.rows()
        self.assertEqual(rows["link-key"]["detail"], "fingerprint-unavailable")
        self.assertIn("not-after=unavailable", rows["tls-cert"]["detail"])

    @unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen")
    def test_link_key_fingerprint_is_ssh_keygens(self):
        key = os.path.join(self.state, "links", "farm-a.key")
        os.makedirs(os.path.dirname(key))
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        with open(key + ".pub", encoding="utf-8") as f:
            expected = transport.fingerprint(transport.ssh_pub_blob(f.read()))
        rows, _ = self.rows()
        self.assertEqual(rows["link-key"]["detail"], expected)

    def test_empty_state_has_no_rows_and_creates_nothing(self):
        self.assertEqual(self.run_inventory("--json"), (0, "[]\n", ""))
        self.assertFalse(os.path.exists(self.state))

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_an_insecure_store_is_reported_and_the_rest_still_listed(self):
        self.seed()
        os.chmod(os.path.join(self.state, "secrets"), 0o755)
        rc, out, err = self.run_inventory()
        self.assertEqual(rc, 1)
        self.assertIn("secret not read (InsecureSecret)", err)
        self.assertIn("deploy-key", out)


if __name__ == "__main__":
    unittest.main()
