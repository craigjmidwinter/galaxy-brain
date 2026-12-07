@AGENTS.md

<!-- Claude-Code-specific notes only; everything harness-neutral lives in AGENTS.md above. -->

- A headless Claude Code session cannot answer a signing key that needs a hardware touch. If yours
  does, commit with `git -c commit.gpgsign=false commit`. That `-c` covers `commit` only:
  `rebase`, `cherry-pick`, `merge` and `revert` commit internally and need their `--no-gpg-sign` flag.
- Headless `claude -p` writes files only under `--permission-mode acceptEdits`; that mode is how a
  dispatched Claude job produces its artifact (plain `claude -p` cannot write).
