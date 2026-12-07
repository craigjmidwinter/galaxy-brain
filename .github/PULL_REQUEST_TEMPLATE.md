**What this changes, and why**

**Layers touched:** galaxy-brain / brainstem / minds-eye / tools / docs

**How it was tested**

- [ ] The suites for every layer touched pass (CONTRIBUTING.md, "Run the tests")
- [ ] `python3 tools/boundaries.py check . --map docs/BOUNDARIES.md` reports no edge that `main`
      does not already report, or the new edge is explained above
- [ ] Docs changed with the behaviour; `python3 tools/linkcheck.py` and
      `python3 tools/doc_cites_check.py` pass

<!-- A security fix? Coordinate privately first (SECURITY.md) before opening a public pull request. -->
