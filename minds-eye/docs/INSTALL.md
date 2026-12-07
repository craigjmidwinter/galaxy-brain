# Mind's Eye — install

```sh
sh install.sh                 # ~/.local by default
sh install.sh --prefix DIR
sh install.sh --uninstall     # never removes your layout
```

Installs `bin/eye` (plus a deprecated `bin/perch` symlink) and `lib/mindseye/` (`bin/`, `docs/` and the `mindseye/` package),
the `lib/perch` compatibility link described next, and the stamp files under "Three sources, one prefix". Nothing else
is written. Measured 2026-11-30 by running it into a scratch `--prefix` with an empty `$HOME`: the links are **absolute**
(`bin/eye -> <prefix>/lib/mindseye/bin/eye`), and it warns, without failing, that `<prefix>/bin` is not on your PATH and that Galaxy
Brain's `fab` is not.

`lib/perch` is left behind as a **symlink** to `lib/mindseye` — the pre-migration path, kept
resolvable for one release because tmux bindings and sibling defaults on a live machine already
point through it. A real `lib/perch` directory from an older install of ours is migrated to the
link; one that is not ours is left alone and reported.

## Three sources, one prefix

Galaxy Brain's binaries, Galaxy Brain's library and eye all deploy into one prefix. That
already caused one
silent incident: a whole-tree install from one repo deleted another's work from the PATH with no
warning, and it was found by accident. Both installers now follow the same discipline:

* **own only your own paths.** eye never writes `bin/fab`, `bin/fabric*`, `bin/gb*` or Galaxy Brain's
  library (`lib/galaxybrain/`). Galaxy Brain deploys with `--only <its binaries>` and never writes
  `lib/mindseye/` (nor the `lib/perch` compat link into it).
* **stamp what you deployed** — commit, branch, time, and the checkout it came from (`source=`). eye's stamps (`mindseye`, and the legacy `perch`) go
  under `lib/agentfabric/.install-stamps/`, the stamp directory of Galaxy Brain's former library path, and that
  directory is the one thing eye writes there. They were placed beside Galaxy Brain's on purpose, but Galaxy Brain
  now stamps under its own `lib/galaxybrain/.install-stamps/`, so the two are no longer side by side: look in
  both.
* **refuse to regress.** An install whose tree does not CONTAIN the deployed commit is refused by
  name. `--force` overrides.

Ancestry decides, not timestamps or branch names — only ancestry answers *"does my tree contain
what is deployed"*, and a clock or a name can both look right while the code is thrown away.

**Unknown is not "not an ancestor."** If the deployed commit is absent from this checkout (a
branch never fetched), `merge-base --is-ancestor` exits non-zero for *cannot look it up*, which
is indistinguishable from its *no*. That case refuses and tells you to fetch, because fetching
and rebasing are different problems.

**A branch rebasing itself is a rewrite, not a clobber.** Rebasing replaces every commit, so the
deployed one stops being an ancestor of anything — and a literal reading blocks you from
deploying your own work. Same branch warns and proceeds; cross-branch refuses.

## Galaxy Brain

eye depends on Galaxy Brain for session enumeration and runs without it. The binary looks for
Galaxy Brain's library at `$GALAXY_BRAIN_LIB`, then `$SKEIN_LIB`, then `galaxy-brain/` beside eye's own root (the
monorepo), then `~/.local/lib/galaxybrain`, and last the pre-rename paths (`agentfabric/` beside the root,
`~/.local/lib/agentfabric`). Without
it the layout still loads, saves and renders and command slots still work; only session-aware
panels go quiet.

## Pointing eye at a private tmux server

`MINDSEYE_TMUX_SOCKET=<label>` makes every tmux command eye runs use `-L <label>`: its own sessions, slots, hops
and pickers all live on that one server and never touch the default one. The label is a plain name (letters,
digits, `.`, `_`, `-`); anything else is refused with exit 2, never ignored.

It exists because the other ways do not work on Windows: `MINDSEYE_TMUX` only puts the binary's directory on PATH,
the core runs a bare `tmux` (which finds the real `tmux.exe`, never a `tmux.cmd` wrapper), and an environment
variable cannot move psmux to another server. On Linux and macOS it does the same job as a `tmux -L` wrapper
without needing one. A call that already names its own socket (a remote slot's `-L`) keeps it.
