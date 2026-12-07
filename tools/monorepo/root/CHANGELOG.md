# Changelog

The galaxy-brain monorepo: **one version for all three layers**, tagged
`v<VERSION>`. `tools/release.py check` refuses a tag with no section here.
Each layer's history before the merge stays in its own changelog:
`galaxy-brain/CHANGELOG.md`, `brainstem/CHANGELOG.md` and
`minds-eye/CHANGELOG.md`.

## 0.1.0

The first release of the stack, and the first tag any of its three
repositories has carried.

- **One repository.** galaxy-brain, brainstem and minds-eye were merged with
  every original commit kept and unchanged.
- **One roadmap.** `katra/` at the root, every artifact tagged `layer:<name>`.
- **Enforced boundaries.** `tools/boundaries.py` checks every cross-layer
  import and command invocation against the vendored, hash-pinned
  `STACK-BOUNDARIES.md`, on every push.
- **One CI matrix.** Python 3.8, 3.12 and 3.14 on Ubuntu and macOS, every layer
  in every cell.
- **One release path.** `VERSION`, this file, `tools/release.py`, and a
  checksummed source tarball per tag.
