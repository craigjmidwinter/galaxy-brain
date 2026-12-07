# The board-read token: `/api/board` and `/api/asks` for a read-only consumer

Written by the `overview` session (the operator's hub at me.example.com) as a proposal,
and merged by the brainstem manager on 2026-10-05 with three changes: see
"Changed at merge" below.

## Current practice (noted 2026-11-30; the sections below are the 2026-10-05 record)

Three things changed after this merged, and they change how you enable it:

- **The value is born where it is used, and only its hash crosses.** A consumer on another host (the
  overview) generates its own value where it runs and hands over only `sha256:<64 hex>` of it, which goes
  into `board-read-token` in that form (`HASHED_PREFIX` in `bin/stemd`; the transfer ruling of 2026-10-21,
  in `mint_narrow_token`'s docstring). Do **not** generate the value on the conductor and copy it out, as
  "How to enable it" below does. For a consumer on the conductor itself,
  `stemd --mint-narrow-token board-read-token` writes a 0600 file and prints its path, never the value.
- **Every narrow token is limited to 60 requests a minute** (`NARROW_RATE`), 429 past that.
- **The routes answer `available`** (`{available, at, count, board|asks}`, 503 `available: false` when the
  store cannot be read), as "Changed at merge" says; the body table just below predates it. API.md has the
  current shapes.

## What it changes

Brainstem's `stemd` gets two read-only routes:

| route | body |
|---|---|
| `GET /api/board` | `{"at": <epoch>, "count": N, "board": [...]}`, which is `_stem.open_board()` as-is |
| `GET /api/asks`  | `{"at": <epoch>, "count": N, "asks": [...]}`, which is `_stem.open_asks()` as-is, plus `overview_origin` when `keys_url` is set (an origin only) |

Both go through `handle()` as ops `board` and `asks`, so the unix socket and
`--rig` see them too. The folds are reused, not re-derived. Both are GET only:
a POST to either is not a route.

It also adds a **narrow read credential** so the overview never has to hold
the LAN token, which can type into bypass-permissions sessions:

- **File:** `$CC_COCKPIT_STATE/board-read-token` (default `~/.cockpit/board-read-token`),
  next to `lan-token`. Its path comes from `C.state_home()`, the same way `lan-token`'s does.
- **Scope:** `Authorization: Bearer <contents>` authorizes only `GET /api/board` and
  `GET /api/asks`. It does not open `/api/bus`, `/api/fleet`, `/api/health`, panes,
  screens, `/events`, the GUI or any POST. It is bearer only, so it never works as the
  unlock cookie. The comparison is constant-time (`same_secret`).
- **Missing or empty file:** the narrow path is off.
- **The LAN token keeps working everywhere, the two new routes included.**
- **Loading:** the file is **re-read on every request** to those two routes. Minting,
  rotating or deleting it takes effect on the next request without a restart.
  **The bind is still decided once at start**, now as
  `bind_host(lan_token or board_read_token)`. If stemd is on loopback today (it is on
  fabric), restart it once after minting so it binds `0.0.0.0`:
  `launchctl kickstart -k gui/$(id -u)/<stemd's launchd label>` (the label `brainstem/install.sh` installs), or the
  fabric host's equivalent.
- **Guard fix that comes with it:** the old `_authorized` returned True whenever no LAN
  token was set ("no token, no guard"). That was only safe because no token meant a
  loopback bind. Now the narrow token alone can widen the bind, so `Handler.guarded` is
  set from what `serve_http` actually bound. On a LAN bind, a non-loopback request needs
  a credential even when `lan-token` is absent. An empty bearer never matches an empty
  secret, and the cookie check now requires a LAN token too.

## Why stemd and not gbd

The request was a route on gbd (`galaxy-brain/galaxybrain/api.py`, the fabric's GET-only
runner API). I didn't put it there, for two reasons:

1. `tools/boundaries.json` refuses it: "galaxy-brain imports neither other layer". Having
   `api.py` import `_stem` fails `tools/boundaries.py check` in CI.
2. The map (`docs/BOUNDARIES.md` at the monorepo root) says Galaxy Brain "never
   implements the board", and gives Brainstem the read model of sessions, asks and
   board state.

stemd already imports `_stem` and already has a token-gated HTTP surface, so the routes
belong there. The cost is reachability. DESIGN.md §2 notes that Coolify routes to fabric's
gbd `:8787` today. With this branch, the overview would instead reach stemd at
`http://<fabric>:7431/api/board` (and `/api/asks`), which needs one Coolify route or a
LAN path. The bus tail via gbd `/api/bus` with `FABRIC_TOKEN` is unchanged.

## How to enable it (manager's call; this branch creates no file)

On the conductor machine (fabric):

```sh
umask 077
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.cockpit/board-read-token
chmod 600 ~/.cockpit/board-read-token   # stemd warns on stderr if group/world-readable
# only needed to widen a loopback bind: restart stemd the way this host runs it
# (macOS: launchctl kickstart -k gui/$(id -u)/<the label install.sh installs>; fabric: its own unit)
```

Then give the file's contents to the overview as **`FLEET_TOKEN`**. To revoke it, delete
the file; the next request is refused.

## Overview-side env

- `FLEET_TOKEN`: the contents of `board-read-token`. The overview sends
  `Authorization: Bearer $FLEET_TOKEN` to `/api/board` and `/api/asks` only.
- `FABRIC_TOKEN` (existing, `~/.fabric/token`): still used for gbd `/api/bus`. It is
  unrelated to this branch.

## Tests

The new tests are in `stemd --selftest`, section 5b, plus one addition to 5a:

- Both routes serve exactly what `open_board()` / `open_asks()` return, and POST is refused.
- On a LAN peer, the narrow token gets 200 on both routes. It gets 401 on `/api/bus`,
  `/api/fleet`, `/api/health`, `/api/pane/a`, `/api/screen/a`, `/api/ledger`, `/events`,
  `/` and `/api/board/../bus`. A wrong bearer, an empty bearer, the narrow token as a
  cookie and any POST are refused.
- The LAN token works on the new routes and on `/api/bus`.
- With no file, the narrow path is off. Deleting the file turns it off on the next request.
- A wide bind with no LAN token is guarded. The existing "no token, no guard" case is now
  explicitly the loopback-bind case.

Against an unchanged `stemd`, the new section fails: `/api/board` returns 404.
`./run-tests.sh` is all green (45 suites), and so are `tools/boundaries.py check` and `ruff`.

## Caveat for the overview

`open_board()` and `open_asks()` treat an unreadable store as empty, as their docstrings
(and `_stem_observe`) point out. So "count 0" can't tell "nothing pinned" apart from
"couldn't read". If that distinction matters, `stem-steward`'s observability view is the
measured-zero-aware surface.

## Changed at merge (2026-10-05)

1. **The fold is shared and bounded.** Measured on the fleet host: `open_asks()` reads
   the whole bus, which is 185 MB, takes 2.6 s and uses 247 MB RSS per call. A polling
   reader on a threading server would do that once per poll per thread. Now one fold
   runs at a time, its result is reused for `FOLD_TTL` (15 s), and a store that
   shrank drops the cache at once. Asks seen through these routes can be up to 15 s old.
2. **An unreadable store is `"available": false` with HTTP 503, never `"count": 0`.**
   This closes the caveat above for these routes. A board file that was never
   created is still an honest empty board (`available: true`, `count: 0`).
3. **The guard applies on any non-loopback bind**, not only on `0.0.0.0`. A caller passing
   an interface address with no LAN token no longer gets "no token, no guard".

**Ask text is pane text.** `/api/asks` returns the minted questions verbatim,
and they quote what was on a pane. Wherever the overview renders them is where
that text goes.
