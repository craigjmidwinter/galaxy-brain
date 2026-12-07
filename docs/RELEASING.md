# Releasing

One version for all three layers (galaxy-brain, brainstem, minds-eye), tagged `v<VERSION>`.
The release path is `tools/release.py` plus `.github/workflows/release.yml`; this page is
the checklist around them. Every step names the command that proves it.

## Before the tag

1. **Blockers are clear.** No tag while any of these is open:
   - the root licence (D2) is decided and `LICENSE` exists at the root. Set
     `MANIFEST.json` `licence` to it in the same commit;
   - the g9 secrets scan is clean over the FULL HISTORY of every layer, not only the tree
     being tagged. History is published unrewritten, so a secret that was committed and later
     deleted still ships. Exactly one hit is allowed: the old SSH **public** key from the
     Windows bootstrap scripts, ED25519 `SHA256:Saba8YIDP84TLAe+pCGwylTCnJtpfZkou97XfFj2Kds`
     (`ssh-keygen -lf` of the key line). By ruling on card 20261122-dc819a, history is NOT
     rewritten for it: a public key is not a secret, and a rewrite breaks every clone and
     branch. Any other hit blocks, a second key included;
   - fix/windows-bootstrap-no-fixed-key (galaxy-brain ab7d407, from the private development history) is merged. Until it is, that same
     key is still in three files under `galaxy-brain/install/`, so it is in the tree as well as
     the history;
   - M6 is done.
2. **VERSION says the new version**, a SemVer with no `v`:
   `cat VERSION`.
3. **Every declared version agrees with it.** If this fails, fix the named file, never the
   check:
   `python3 tools/release.py versions`.
4. **MANIFEST.json is complete.** Every shipped `<layer>/bin/*` is listed and every named path
   exists:
   `python3 tools/release.py manifest`.
5. **CHANGELOG.md has a `## <VERSION>` section** saying what changed for a user, not a commit
   list. Each layer's own changelog keeps its detail.
6. **CI is green on the commit you will tag**, every cell (the release re-runs the whole
   matrix anyway, but a red cell found after tagging means a second tag).
7. **The tag would pass**, checked locally before you push it:
   `git tag -a v<VERSION> -m v<VERSION>` and then `python3 tools/release.py check v<VERSION>`.
   If it refuses, delete the local tag (`git tag -d v<VERSION>`), fix, and repeat.

## The tag

8. **Push the tag**: `git push origin v<VERSION>`. Never move or re-push a published tag. A
   mistake is a new patch version.
9. **release.yml runs on its own:**
   - `check` (the tag against VERSION, CHANGELOG.md and MANIFEST.json);
   - the whole `ci.yml` matrix;
   - `build`: `git archive` gives `galaxy-brain-<VERSION>.tar.gz` plus `SHA256SUMS`;
   - `sha256sum -c`;
   - `gh release create`.

## After the tag

10. **Verify the published artifact**, not the local one. Download the release's tarball and
    `SHA256SUMS`, then run `sha256sum -c SHA256SUMS`.
11. **The installed version reports it.** From a fresh install of the tarball, these must each
    print `<VERSION>`:
    - `gb --version`
    - `gbd --version`
    - `gb-mcp --version`

    The installer stamps VERSION into the package.
12. **Open the next version.** Bump `VERSION` and the declarations `release.py versions`
    names, in one commit, so `versions` stays green between releases.

## What this does not cover

- Signing tags or artifacts. Nothing signs today, and `SHA256SUMS` is the only integrity
  reference.
- Publishing to a package index. There is none; the release is the source tarball.
