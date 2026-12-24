# snapshot/1 test vectors, from the overview

These are copied from the overview's board v1 review package
(`DIFF-board-v1.patch`, sha256 `64d9b582534c9e48…`, matching its SHA256SUMS).
They are the overview's `test/fixtures/boards/`.
One value differs: in `board--valid--every-field.json` an example project name is replaced by `demo-frontend`.

`stem-board-feed --selftest` runs every vector in `index.json` through
`_stem_boardfeed.server_problems()`, the mirror of the server's `ingest()`.
- A valid vector must pass.
- An invalid vector must be refused, at the path it names.

If the server's schema changes, refresh these from the overview's repository. Do not
edit them here.
