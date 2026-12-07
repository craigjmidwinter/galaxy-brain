"""An in-memory stand-in for the `doctl compute` command, used as the RUNNER of DoctlProvider in tests. It speaks the part of the CLI the adapter uses:
`droplet create|get|list|delete` and `droplet-action shutdown`, prints JSON arrays on stdout like `doctl --output json`, and answers a missing droplet with the CLI's 404 text
and exit 1.

It records every call (argv and env) so the credential tests can search them, and it can be told to ECHO the environment's secrets into its errors (what a careless CLI does)
to prove the adapter scrubs them. `fail` maps a subcommand ("droplet delete") to the stderr text that command exits 1 with.
"""
import json


class FakeDo(object):

    def __init__(self, echo_env=False, fail=None, boot_gets=0, first_id=1000):
        self.calls = []           # (argv, env)
        self.droplets = {}        # id (int) -> {"id", "name", "status", "tags", "size_slug", "region": {"slug"}}
        self.echo_env = echo_env
        self.fail = fail or {}
        self._n = first_id
        self.boot_gets = boot_gets   # a created droplet reads "new" for this many `get`s, then "active" (0: active at once)
        self._booting = {}

    def _leak(self, env):
        return " [env: %s]" % json.dumps(env, sort_keys=True) if self.echo_env else ""

    def _404(self, did, env):
        return 1, "", "Error: GET https://api.digitalocean.com/v2/droplets/%s: 404 The resource you were accessing could not be found.%s" % (did, self._leak(env))

    def plant(self, tags, status="active", region="nyc3", size="s-1vcpu-1gb"):
        """A droplet that did not come through the adapter (a foreign one, or another fleet's). Returns its id as a string."""
        self._n += 1
        self.droplets[self._n] = {"id": self._n, "name": "planted-%d" % self._n, "status": status, "tags": list(tags), "size_slug": size, "region": {"slug": region}}
        return str(self._n)

    def __call__(self, argv, env):
        self.calls.append((list(argv), dict(env)))
        assert argv[0] == "doctl" and argv[1] == "compute", argv
        assert "--access-token" not in argv and "-t" not in argv, "a token must never be in argv"
        assert argv[-2:] == ["--output", "json"], argv
        sub = "%s %s" % (argv[2], argv[3])
        if sub in self.fail:
            what = self.fail[sub]
            if what.startswith("Error:"):                      # a whole line, as the caller wants it
                return 1, "", "%s%s" % (what, self._leak(env))
            return 1, "", "Error: %s%s" % (what, self._leak(env))
        if sub == "droplet create":
            self._n += 1
            tags = argv[argv.index("--tag-names") + 1].split(",") if "--tag-names" in argv else []
            d = {"id": self._n, "name": argv[4], "status": "new", "tags": tags, "size_slug": argv[argv.index("--size") + 1],
                 "region": {"slug": argv[argv.index("--region") + 1]}}
            self.droplets[self._n] = d
            if self.boot_gets:
                self._booting[self._n] = self.boot_gets
            else:
                d["status"] = "active"
            return 0, json.dumps([dict(d, status="new")]), ""
        if sub == "droplet list":
            tag = argv[argv.index("--tag-name") + 1] if "--tag-name" in argv else None
            return 0, json.dumps([d for d in self.droplets.values() if d["status"] != "archive" and (tag is None or tag in d["tags"])]), ""
        if sub in ("droplet get", "droplet delete", "droplet-action shutdown"):
            did = argv[4]
            d = self.droplets.get(int(did)) if did.isdigit() else None
            if d is None or d["status"] == "archive":
                return self._404(did, env)
            if sub == "droplet get":
                reply = dict(d)
                left = self._booting.get(int(did), 0)
                if left:
                    self._booting[int(did)] = left - 1
                    if left == 1:
                        d["status"] = "active"
                return 0, json.dumps([reply]), ""
            if sub == "droplet delete":
                assert "--force" in argv and "--tag-name" not in argv, argv
                d["status"] = "archive"
                return 0, "", ""
            d["status"] = "off"
            return 0, json.dumps([{"id": 1, "status": "completed", "type": "shutdown"}]), ""
        return 1, "", "Error: unknown command %s" % sub
