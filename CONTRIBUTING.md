# Contributing

Thanks for looking. This repository holds three layers, and each has its own guide with the conventions that will get
a change landed. Read the one for the layer you are changing:

| Layer | What it is | Guide |
|---|---|---|
| galaxy-brain | jobs, runners, placement, the bus, federation | [galaxy-brain/CONTRIBUTING.md](galaxy-brain/CONTRIBUTING.md) |
| brainstem | sessions, the daemon, asks, the sweep | [brainstem/CONTRIBUTING.md](brainstem/CONTRIBUTING.md) |
| minds-eye | the `eye` workspace | [minds-eye/CONTRIBUTING.md](minds-eye/CONTRIBUTING.md) |

What holds across all three is in [AGENTS.md](AGENTS.md).

## Run the tests

Everything is stdlib-only Python 3.8 or newer. You need `git` and `python3`; brainstem's suite also needs `tmux`.
None of it needs a network, a live fleet or an install.

```sh
(cd galaxy-brain && python3 -m unittest discover -s tests -q)
(cd brainstem && ./run-tests.sh)
(cd minds-eye && python3 -m unittest discover -s tests -q)
python3 tools/boundaries.py check . --map docs/BOUNDARIES.md
python3 tools/linkcheck.py
python3 tools/doc_cites_check.py
```

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the same commands for every layer in every cell, with
no path filters, so a change passes only if the layers it could break were tested too. [docs/CI.md](docs/CI.md) lists every cell, which steps do not block, why, and what would make each block.

## Three rules that cross layers

- **The layers do not reach into each other.** `tools/boundaries.py` checks every import and command one layer uses
  from another against an allowlist. A new edge is a design change: say why in the pull request. The gate is not
  green yet: it reports seven older edges from before the allowlist, which are being resolved. A pull request must
  not add to them.
- **Docs make claims a stranger can check.** No stale counts, no dead links, and no URL of the old standalone
  repositories in a current doc. `tools/linkcheck.py` checks that every relative link resolves,
  and `tools/doc_cites_check.py` that every `path:line` citation names an existing file and lines inside it (it does not read
  the cited words: when you move code, re-read the citations that point at it).
- **A public surface changes on purpose.** `docs/SURFACE.json` lists every entry point, flag, subcommand and route,
  generated from the code. If you add, remove or change one, run `python3 tools/stability.py generate` and commit the
  result. CI's `surface` job fails on a stale file and prints the diff, so the reviewer sees the change.
  [STABILITY.md](STABILITY.md) says what a surface change needs.

## What belongs in gb

**gb builds for itself, not for one consumer outside it.** A feature whose only consumer lives outside this
repository is built on that consumer's side, against the documented read routes ([STABILITY.md](STABILITY.md)). If
those routes are not enough, ask for a generic route. Do not add:
- a push from gb to an outside surface;
- a read of a file such a surface writes;
- that surface's name in a stable key, payload value or help text.

A review asks who consumes the change, not only whether it is safe. Ratified by the project's operator on 2026-12-23,
after an outside dashboard had grown into gb one small step at a time.

## Pull requests

- One change per pull request, with the tests that prove it.
- Say which layer or layers it touches, and how you tested it.
- By contributing, you agree that your contributions are licensed under the [MIT License](LICENSE), like the rest of the
  repository.

Everyone taking part is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Security problems go through
[SECURITY.md](SECURITY.md), never a public issue.
