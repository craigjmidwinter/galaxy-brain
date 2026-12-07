# galaxy-brain — the stack in one repository

**One repository, three layers, one manager, one roadmap** (the maintainer's rulings,
2026-09-27): galaxy-brain, brainstem and minds-eye, merged into one repository.
The public repository starts from a single snapshot commit.

| layer | directory | what it is | its own agent brief |
|---|---|---|---|
| Galaxy Brain | `galaxy-brain/` | the mechanism: sessions, jobs, placement, federation | `galaxy-brain/AGENTS.md` |
| Brainstem | `brainstem/` | orchestration: the fleet, the bus, asks, board, memory, skills | `brainstem/AGENTS.md` |
| Mind's Eye | `minds-eye/` | the interface: tmux workspace, navigator, panes | `minds-eye/AGENTS.md` |

**Read the layer's own `AGENTS.md` before working in it.** This file only says
what holds across all three:

- **The boundaries are enforced.** `tools/boundaries.py check . --map
  docs/BOUNDARIES.md` runs in CI, whenever `ci.yml` is dispatched by hand or `release.yml` calls it (hosted runners are off since 2026-12-01). A cross-layer import or
  command invocation not in `tools/boundaries.json` fails the build, and every
  allowlist entry quotes the boundary map, `docs/BOUNDARIES.md`: what each
  layer owns and refuses. The map lives in this repository and its sha256 is
  pinned in `tools/boundaries.json`, so an edit to it re-pins in the same
  commit.
- **One roadmap:** `katra/` at the root. Every artifact carries a
  `layer:<name>` tag.
- **Project scope has layers:** `.stem/projects` declares the three
  directories, so `stem-memory` and `stem-skill` key a layer as
  `remote#<layer>` and still see the root.
- **One CI workflow** (`.github/workflows/ci.yml`) runs every layer on every
  cell of the Python matrix. There are no path filters on tests.

The manager's charter is `.stem/MANAGER.md` in the maintainers' own checkout. It is not part of the public
snapshot, so nothing here imports it.
