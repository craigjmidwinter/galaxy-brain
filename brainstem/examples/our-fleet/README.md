# One way to organise it: the fleet that built Brainstem

Brainstem ships primitives: sessions, projects, asks, the bus, grants, placement and leases. It does
not ship a hierarchy. This folder shows the configuration one real fleet uses, as a worked example.
Copy what fits and rename everything.

| File | Goes to | What it says |
|---|---|---|
| `infra-members` | `$CC_COCKPIT_STATE/infra-members`, mode 0600 | the sessions this fleet's health depends on; a project with one of them as a member needs `stem-project snooze --infra` |
| `lease-relays` | `$CC_COCKPIT_STATE/lease-relays`, mode 0600 | the lease boxes this fleet trusts, and the host that relays each box's lines |
| `waiting-people` | `$CC_COCKPIT_STATE/waiting-people`, mode 0600 | the people and agents a lane may say it is waiting on, one word per line. A turn that ends "waiting on <name>" is then a lane waiting on a person, not on a machine, so the sweep's `lane-waiting-unwatched` stays quiet for it. The operator's own name comes from `operator.json` |
| `operator.json` | `$CC_COCKPIT_STATE/operator.json`, mode 0600 | who the human is: the only `name` that may grant and that `stem-ask --for` takes, the `board_login` whose `board:<login>` is the one resolver `/respond` accepts, and the `overview_actor` written for wire actions. Optional: `s1_fallback_before`, the time of an upgrade, so answers signed over the old one-line text of a question still verify ([docs/API.md](../../docs/API.md#config-files-operatorjson-and-answer-keysjson)). These are placeholders; write your own |
| `answer-keys.json` | `$CC_COCKPIT_STATE/answer-keys.json`, mode 0600 | the trust root of `/respond`: the ed25519 keys an answer may be signed with, and the `keys_url` the daily check compares them with. **The key here is a placeholder**, see below |
| `sweep.env` | `<state>/sweep.env` (stem-sweep reads it; cron has no environment), or export what suits you | this fleet's stem-sweep integration paths (`STEM_GATE_RUNS`, `STEM_WORKER_PANES`, `STEM_WORKER_SESSIONS`, `STEM_PERSONAL_SESSIONS`, `STEM_WIN_PANES`). **Unset by default**: with a variable unset that sweep step is not installed here and is skipped in silence |
| `win-hosts` | `$CC_COCKPIT_STATE/win-hosts`, or export `STEM_WIN_HOSTS` | the Windows hosts your sweep serves (one per line; two placeholders here, put yours in). **Empty by default**: with nothing listed the Windows worker-pane step serves no host and counts every record `host-not-served` |
| `media-hosts.env` | nowhere; export what suits you | this fleet's `STEM_MEDIA_HOSTS` (the ask media allowlist, empty by default), `MINDSEYE_URL`, and the Windows supervisor's variables. Nothing reads the file |
| `ROLES.md` | nowhere; read it | who fills each generic role the docs name ("the infrastructure owner", "the reviewer") in this fleet |

The config files count only when they are owner-only regular files (and the two JSON files only at
`"version": 1`; see [docs/API.md](../../docs/API.md#config-files-operatorjson-and-answer-keysjson)).

**`answer-keys.json` is a shape, not a pin.** Its key and kid are placeholders on purpose: a copied
real key would make this fleet's Overview a trust root on your install, able to answer your asks.
Copied as it is, the placeholder entry is dropped and `/respond` stays closed. Put your own
Overview's public key in, with its kid (the first 16 hex digits of sha256 over the raw 32-byte
key). This fleet's real pin is written by its operator into the state home only, never here. The
`keys_url` is this fleet's value (our Overview's published key list): replace it with your own
Overview's, or leave it out and the daily comparison is skipped with one log line a day.

With no file:

- **no lease box is trusted**, which is the safe default: every lease line is refused until you name the
  boxes you trust;
- **nothing is infrastructure**, which is NOT a protection: `--infra` then guards nothing, and any project
  can be snoozed without it. Write `infra-members` before you rely on that guard;
- **nobody may grant and nobody may answer** (no `operator.json`): every grant, including ones already on
  the bus, folds as refused `granted-by-not-operator`, and `/respond` answers 503
  `operator_not_configured`. Labels read `operator` and `operator-overview` meanwhile;
- **`/respond` is closed** (no `answer-keys.json`, or no valid active key in it): 503
  `answering_not_configured`.

## How this fleet deploys `deploy/` (the cockpit proxy)

This fleet's cockpit proxy does not build from a repository. It runs from an inline Dockerfile stored in its
deployment platform, copied from this repo's `deploy/` (nginx.conf.template, Dockerfile, offline.html) at the commit
recorded there. A change to `deploy/` therefore reaches the live proxy only when the infrastructure owner updates
that inline copy. Changing the files here is not enough. The proxy accepts `X-Forwarded-Proto` only from the
reverse proxy's own address (`TRAEFIK_FROM`). stemd trusts it only from the proxy host listed in
`$CC_COCKPIT_STATE/stemd-trusted-proxies`.
