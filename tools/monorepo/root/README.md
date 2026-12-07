# galaxy-brain

The Galaxy Brain stack in one repository: **galaxy-brain** (the mechanism),
**brainstem** (orchestration) and **minds-eye** (the interface). Each layer
keeps its own README, install path, docs and history under its directory. This
page only says where things are.

- [`galaxy-brain/`](galaxy-brain/README.md)
- [`brainstem/`](brainstem/README.md)
- [`minds-eye/`](minds-eye/README.md)
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — what is planned, by horizon
- [`tools/boundaries.py`](tools/boundaries.py) — the import-boundary gate
- [`AGENTS.md`](AGENTS.md) — what holds across all three layers

**History is whole.** Each layer's commits are ancestors of `main`, unchanged,
so a SHA cited anywhere before the merge still resolves. `git log --follow
<layer>/<path>` crosses the move commit; plain `git log -- <layer>/<path>`
stops at it.
