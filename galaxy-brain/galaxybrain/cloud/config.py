"""The operator's cloud file, in the state directory, and the ledger.

`gb cloud` is DEFAULT OFF, and the switch is the file: every subcommand refuses, with exit 2 and before any provider is built or any credential is read, unless
`<state>/cloud.json` exists and is safe (a regular file, not a symlink, owned by the user running `gb`, not writable by group or other). There are NO built-in values:
every field below is required, and a missing one is a refusal that names it.

  provider         "aws", "digitalocean" or "docker" (PROVIDERS below: each has its own required fields and formats, and none has a default)
  region           the one region machines are started in (aws: us-east-1; digitalocean: nyc3; docker: the lane host's own name)
  cap_usd          the spend cap, in dollars, over the rolling window
  window_hours     the length of that window: what ended machines cost longer ago than this no longer counts
  max_instances    the most machines that may carry the owner tag at once (counted from the provider's own listing, not only the ledger)
  max_ttl_hours    the longest any machine may be asked to live
  allowed_types    the instance types that may be started; any other is refused before a provider call
  owner_tag        "key=value", the tag every machine carries (it must match the operator's IAM policy condition, e.g. gb=testbox): how a machine is found, counted,
                   reaped, and the ONLY thing that lets `destroy` terminate one
  image            the machine image (aws: an ami-... id; digitalocean: an image slug or numeric id; docker: gb-runner:<ref>, the lane image built from `ref`)
  repo_url, ref    what the machine installs: an https URL and a full 40-hex commit
  user             the unprivileged account the install runs as. aws: optional (default ubuntu). digitalocean: REQUIRED, no default: a DigitalOcean image
                   has root and no such account unless the image you name holds it, and the cloud-init that installs as it does not create it
  join             optional: turns on `create --join` (docs/CLOUD.md, "First-class nodes"): {enabled: true, ssh_user, ssh_key (the operator's private key FILE), gb_port, local_port[, conductor_port, labels]}.
                   Absent means `--join` is refused. Every listed field is required: there are no built-in ports.
  claude_code_version  optional: a pinned x.y.z of the Claude Code package, REQUIRED by `build-image` only (the image installs it and never logs in)
  autoscale        optional: the autoscaler's block (autoscale.py says each field); absent means autoscale is off, present means every field in it is required

  cloud-ledger.json  what this fleet created and spent (written by `gb cloud`, 0600; not an operator file)

No credential is ever stored in these files: the provider's own credentials come from the environment and the provider's own CLI configuration.
"""
from __future__ import annotations

import json
import os
import re
import stat
import tempfile

from .. import proc as _proc
from .autoscale import check_config as _check_autoscale
from .budget import Budget, Ledger

CONFIG, LEDGER = "cloud.json", "cloud-ledger.json"
_COMMON = ("provider", "cap_usd", "window_hours", "max_instances", "max_ttl_hours", "allowed_types", "owner_tag", "repo_url", "ref")
#: What each provider adds to _COMMON as REQUIRED, and the format of its values. A provider's own words for a region and an image are its own: nothing is shared by default.
PROVIDERS = {
    "aws": {"required": ("region", "image"),
            "region": re.compile(r"\A[a-z]{2}(-[a-z]+)+-[0-9]\Z"), "region_hint": "one region name such as us-east-1",
            "image": re.compile(r"\Aami-[0-9a-f]{1,40}\Z"), "image_hint": "an image id such as ami-0123456789abcdef0",
            "owner": re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,62}\Z")},
    # DigitalOcean stores a tag as ONE string of letters, digits, - and _ (the adapter writes key:value), so a `.` cannot be in the owner tag
    "digitalocean": {"required": ("region", "image", "user"),
                     "region": re.compile(r"\A[a-z]{3}[0-9]\Z"), "region_hint": "one region slug such as nyc3",
                     "image": re.compile(r"\A(?:[0-9]{1,15}|[a-z0-9][a-z0-9-]{1,62})\Z"), "image_hint": "an image slug such as ubuntu-24-04-x64, or a numeric image id",
                     "owner": re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,62}\Z")},
    # Lane containers on ONE host (docker.py): the region is that host's own name and the image is the lane image built from `ref`, named gb-runner:<ref>
    # (checked equal below). Default off like the others: nothing docker runs unless cloud.json names it.
    "docker": {"required": ("region", "image"),
               "region": re.compile(r"\A[a-z0-9][a-z0-9-]{0,62}\Z"), "region_hint": "the lane host's own name, such as lanehost",
               "image": re.compile(r"\Agb-runner:[0-9a-f]{40}\Z"), "image_hint": "gb-runner:<40 hex>, the lane image built from ref",
               "owner": re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,62}\Z")},
}
_USER = re.compile(r"\A[a-z_][a-z0-9_-]{0,31}\Z")
_OPTIONAL = {"user", "claude_code_version", "autoscale", "join"}
_CONFIG_KEYS = set(_COMMON) | {k for p in PROVIDERS.values() for k in p["required"]} | _OPTIONAL

_JOIN_REQUIRED = ("enabled", "ssh_user", "ssh_key", "gb_port", "local_port")
_JOIN_KEYS = set(_JOIN_REQUIRED) | {"conductor_port", "labels"}


def required_for(provider):
    """Every field cloud.json must carry for `provider` (a KeyError for a provider this build has no adapter for)."""
    return _COMMON + PROVIDERS[provider]["required"]
_MAX = 64 * 1024


class ConfigError(Exception):
    """A missing, unsafe or malformed file: said with its name, never guessed past."""


def _safe_file(path, what):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise ConfigError("%s is missing: %s" % (what, path))
    except OSError as exc:
        raise ConfigError("%s cannot be read (%s): %s" % (what, exc.strerror or exc, path))
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ConfigError("%s is not a regular file (a symlink or something else): %s" % (what, path))
    if os.name != "nt" and st.st_mode & 0o022:
        raise ConfigError("%s is writable by group or other: %s" % (what, path))
    if os.name != "nt" and hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise ConfigError("%s is owned by another user: %s" % (what, path))
    return st


def _json(state, name, what):
    path = os.path.join(state, name)
    st = _safe_file(path, what)
    if st.st_size > _MAX:
        raise ConfigError("%s is over %d bytes: %s" % (what, _MAX, path))
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except ValueError as exc:
        raise ConfigError("%s is not valid JSON (%s): %s" % (what, exc, path))
    if not isinstance(data, dict):
        raise ConfigError("%s must be a JSON object: %s" % (what, path))
    return data


def load_config(state):
    """(cfg, Budget, window_s) from `<state>/cloud.json`, or a ConfigError that names the file or the field. No field has a default."""
    cfg = _json(state, CONFIG, "the cloud file")
    extra = sorted(set(cfg) - _CONFIG_KEYS)
    if extra:
        raise ConfigError("cloud.json has unknown keys %s (allowed: %s)" % (extra, sorted(_CONFIG_KEYS)))
    if "provider" not in cfg:
        raise ConfigError("cloud.json needs 'provider' (there are no built-in values): one of %s" % ", ".join(sorted(PROVIDERS)))
    provider = cfg["provider"]
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise ConfigError("cloud.json provider must be one of %s, got %r" % (", ".join(sorted(PROVIDERS)), provider))
    fmt = PROVIDERS[provider]
    for key in required_for(provider):
        if key not in cfg:
            raise ConfigError("cloud.json needs %r for provider %s (there are no built-in values)" % (key, provider))
    if not (isinstance(cfg["region"], str) and fmt["region"].match(cfg["region"])):
        raise ConfigError("cloud.json region for provider %s must be %s, got %r" % (provider, fmt["region_hint"], cfg["region"]))
    if not (isinstance(cfg["image"], str) and fmt["image"].match(cfg["image"])):
        raise ConfigError("cloud.json image for provider %s must be %s, got %r" % (provider, fmt["image_hint"], cfg["image"]))
    if provider == "docker" and cfg["image"] != "gb-runner:%s" % (cfg["ref"],):
        raise ConfigError("cloud.json image for provider docker must be gb-runner:<ref>, the lane image built from ref %r, got %r" % (cfg["ref"], cfg["image"]))
    if "user" in cfg and not (isinstance(cfg["user"], str) and _USER.match(cfg["user"])):
        raise ConfigError("cloud.json user must be a plain account name, got %r" % (cfg["user"],))
    for key in ("window_hours", "max_ttl_hours"):
        v = cfg[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
            raise ConfigError("cloud.json %s must be a positive number of hours, got %r" % (key, v))
    key, value = owner_of(cfg)
    if not (fmt["owner"].match(key) and fmt["owner"].match(value)):
        raise ConfigError("cloud.json owner_tag for provider %s may hold only %s, got %r" % (provider, "letters, digits, - and _" if provider == "digitalocean" else "plain names", cfg["owner_tag"]))
    if "autoscale" in cfg:
        bad = _check_autoscale(cfg)
        if bad:
            raise ConfigError("cloud.json: " + "; ".join(bad))
    try:
        budget = Budget(cfg["cap_usd"], int(cfg["max_ttl_hours"] * 3600), cfg["max_instances"], cfg["allowed_types"])
    except ValueError as exc:
        raise ConfigError("cloud.json: %s" % exc)
    return cfg, budget, int(cfg["window_hours"] * 3600)


def join_of(cfg):
    """The `join` object of cloud.json as a `join.JoinConfig`, or a ConfigError that names the field. `--join` is refused unless it is there and `enabled` is true."""
    from .join import JoinConfig
    raw = cfg.get("join")
    if not isinstance(raw, dict):
        raise ConfigError("cloud.json has no 'join' object: `create --join` is off (docs/CLOUD.md, First-class nodes)")
    extra = sorted(set(raw) - _JOIN_KEYS)
    if extra:
        raise ConfigError("cloud.json join has unknown keys %s" % extra)
    for key in _JOIN_REQUIRED:
        if key not in raw:
            raise ConfigError("cloud.json join needs %r (there are no built-in values)" % key)
    if raw["enabled"] is not True:
        raise ConfigError("cloud.json join.enabled is not true: `create --join` is off")
    try:
        return JoinConfig(raw["ssh_user"], raw["ssh_key"], raw["gb_port"], raw["local_port"], raw.get("conductor_port"), raw.get("labels", "cloud=aws"))
    except ValueError as exc:
        raise ConfigError("cloud.json join: %s" % exc)


def owner_of(cfg):
    """The (key, value) ownership tag from cloud.json's `owner_tag` ("key=value", plain names), or a ConfigError."""
    raw = cfg.get("owner_tag")
    m = re.match(r"\A([A-Za-z0-9][A-Za-z0-9._-]{0,62})=([A-Za-z0-9][A-Za-z0-9._-]{0,62})\Z", raw if isinstance(raw, str) else "")
    if not m:
        raise ConfigError("cloud.json owner_tag must be \"key=value\" (plain names, e.g. gb=testbox), got %r" % (raw,))
    return m.group(1), m.group(2)


def load_ledger(state):
    path = os.path.join(state, LEDGER)
    if not os.path.lexists(path):
        return Ledger()
    return Ledger.from_dict(_json(state, LEDGER, "the cloud ledger"))


def save_ledger(state, ledger):
    """Atomic, 0600: a torn ledger would forget what is running."""
    os.makedirs(state, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cloud-ledger.", dir=state)
    try:
        if os.name == "nt" and not _proc.restrict_windows_acl(tmp):      # 0600's twin, before any bytes land: owner, SYSTEM, Administrators
            raise OSError("could not protect the temporary Windows cloud-ledger ACL")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(ledger.to_dict(), f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, os.path.join(state, LEDGER))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
