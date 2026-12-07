#!/usr/bin/env python3
"""Run the REAL guard methods against doctored input, to see each one actually FAIL.

    python3 tests/prove_guards.py        # every case must be DETECTED; exit 1 if any is not

WHY THIS EXISTS. The guards in `test_doc_links.py` and `test_published_claims.py` assert that
docs match code. Several were written while the repo was already clean, so they had only ever
been observed GREEN — and green is exactly what a broken guard looks like. Three separate ones
this week passed while the defect they targeted was present: one matched substrings (a renamed
row still contained the old name), one skipped a whole file if a wildcard appeared anywhere in
it, and one was satisfied by `fab` the payload key rather than `fab` the binary.

Worse, a proof can be wrong even when the guard is right: an injected defect proves nothing
unless it landed where you think. A `replace(..., 1)` into an unfamiliar file is a coin flip
about which occurrence you hit — that mistake produced a published, incorrect claim about
`render_json` (corrected in 5c24a4d).

So this harness patches the module-level `read`/`read_site` the guards already use and runs
the SHIPPED assertion — not a reimplementation, and nothing on disk is touched. Add a case
here whenever you add a guard, and watch it say DETECTED before trusting it.

A guard that has never been observed failing is a guard trusted on faith. Eight of the
twenty-one added on 2026-08-25 had only ever been seen green; all eight detect, which is the
outcome this file exists to establish rather than assume.
"""
import os
import sys
import unittest

sys.path.insert(0, os.getcwd())

import tests.test_doc_links as dl
import tests.test_published_claims as pc
import tests.test_powershell_scripts as ps


def expect_failure(label, case_cls, method, patches):
    """Run one real test method with `patches` applied; report whether it fails."""
    saved = [(mod, name, getattr(mod, name)) for mod, name, _ in patches]
    for mod, name, value in patches:
        setattr(mod, name, value)
    try:
        case = case_cls(method)
        result = unittest.TestResult()
        case.run(result)
        caught = bool(result.failures or result.errors)
        print("%-46s %s" % (label, "DETECTED" if caught else "*** MISSED ***"))
        return caught
    finally:
        for mod, name, value in saved:
            setattr(mod, name, value)


def doctor(real, path_frag, transform):
    """A `read` that rewrites only files whose path contains `path_frag`."""
    def fake(path):
        text = real(path)
        return transform(text) if path_frag in path else text
    return fake


real_read = dl.read
real_site = pc.read_site
ok = []

# 3. site deep links resolve
ok.append(expect_failure(
    "site deep link to a missing file", pc.PublishedSiteMatchesTheRepoTest,
    "test_every_deep_link_into_the_repo_resolves",
    [(pc, "read_site", lambda: real_site().replace(
        "blob/main/docs/CONCEPTS.md", "blob/main/docs/NO_SUCH_FILE.md"))]))

# 4. site -> README anchors
ok.append(expect_failure(
    "site anchor to a nonexistent heading", pc.PublishedSiteMatchesTheRepoTest,
    "test_every_readme_anchor_it_links_is_a_real_heading",
    [(pc, "read_site", lambda: real_site().replace("galaxy-brain#status",
                                                   "galaxy-brain#no-such-heading"))]))

# 9. every served route in API.md
ok.append(expect_failure(
    "a route missing from API.md", dl.PublishedInterfaceIsDocumentedTest,
    "test_every_served_route_appears_in_the_api_reference",
    [(dl, "read", doctor(real_read, "API.md",
                         lambda t: t.replace("/api/sessions", "/api/REMOVED")))]))

# 12. every MCP tool in MCP.md
ok.append(expect_failure(
    "an MCP tool missing from MCP.md", dl.PublishedInterfaceIsDocumentedTest,
    "test_every_mcp_tool_appears_in_the_mcp_reference",
    [(dl, "read", doctor(real_read, "MCP.md",
                         lambda t: t.replace("fabric_session_output", "gone_tool")))]))

# 16. the allowed-unpaired list is still accurate
ok.append(expect_failure(
    "FABRIC_SESSION no longer read (stale excuse)", dl.LegacyEnvNamesAreAlwaysPairedTest,
    "test_the_allowed_list_is_still_accurate",
    [(dl, "read", doctor(real_read, os.path.join("bin", "gb"),
                         lambda t: t.replace("FABRIC_SESSION", "SOMETHING_ELSE")))]))

# 20. state-layout exclusions still real
ok.append(expect_failure(
    "agents.py no longer references ~/.codex", dl.StateDirectoryLayoutIsDocumentedTest,
    "test_the_exclusions_are_still_real",
    [(dl, "read", doctor(real_read, "agents.py", lambda t: t.replace(".codex", ".GONE")))]))

# 19. state file missing from the layout (proved before, re-proved via predicate)
ok.append(expect_failure(
    "a state file missing from INSTALL.md", dl.StateDirectoryLayoutIsDocumentedTest,
    "test_every_state_file_the_code_names_is_in_the_layout",
    [(dl, "read", doctor(real_read, "INSTALL.md",
                         lambda t: t.replace("admission.lock", "somethingelse.lock")))]))

# 13. a state family defined but left out of ALL_STATES. Not doctorable through `read` — it
# imports the module directly — so the patch target is the module attribute instead.
from galaxybrain import events as _events  # noqa: E402

_real_envelope = _events.ENVELOPE_STATES
ok.append(expect_failure(
    "a state family missing from ALL_STATES", dl.PublishedInterfaceIsDocumentedTest,
    "test_the_state_families_are_all_reachable_from_ALL_STATES",
    [(_events, "ENVELOPE_STATES", _real_envelope + ("envelope-orphaned",))]))

# 22/23. the Windows installer: ASCII, and its refusals quoted accurately.
ok.append(expect_failure(
    "an em dash pasted into install.ps1", dl.WindowsInstallerIsAsciiAndDocumentedTest,
    "test_the_windows_installer_is_pure_ascii",
    [(dl, "read", doctor(real_read, "install.ps1",
                         lambda t: t.replace("- this checkout", "\u2014 this checkout")))]))

ok.append(expect_failure(
    "ERRORS.md quoting a refusal the script lost", dl.WindowsInstallerIsAsciiAndDocumentedTest,
    "test_every_documented_refusal_is_really_in_the_script",
    [(dl, "read", doctor(real_read, "install.ps1",
                         lambda t: t.replace("no python on PATH.", "no python found.")))]))

# 24. a die() in install.sh with no row in ERRORS.md 9.2
ok.append(expect_failure(
    "an install.sh refusal missing from ERRORS.md", dl.ShellInstallerRefusalsAreDocumentedTest,
    "test_every_die_message_has_a_row_in_the_errors_reference",
    [(dl, "read", doctor(real_read, "ERRORS.md",
                         lambda t: t.replace("would REGRESS binaries", "would xxxxxxx binaries")))]))

# 25. a YamlError with no row in ERRORS.md 9.4
ok.append(expect_failure(
    "a .fabric.yml parse error undocumented", dl.ProjectFileParseErrorsAreDocumentedTest,
    "test_every_yaml_error_message_has_a_row",
    [(dl, "read", doctor(real_read, "ERRORS.md",
                         lambda t: t.replace("unterminated quoted string", "xxx")))]))

# 26/27. published brand assets vs the masters they are copied from.
_real_read = pc.PublishedBrandAssetsMatchTheMastersTest._read


def _drifted(path):
    data = _real_read(path)
    return data + b"x" if "site/assets/brand" in path.replace(os.sep, "/") else data


ok.append(expect_failure(
    "a published brand asset drifted", pc.PublishedBrandAssetsMatchTheMastersTest,
    "test_every_derived_asset_is_mirrored_byte_for_byte",
    [(pc.PublishedBrandAssetsMatchTheMastersTest, "_read", staticmethod(_drifted))]))

_real_listdir = os.listdir


def _with_orphan(path):
    out = _real_listdir(path)
    if path.endswith(os.path.join("site", "assets", "brand")):
        return out + ["orphan.png"]
    return out


ok.append(expect_failure(
    "an orphan asset in the published mirror", pc.PublishedBrandAssetsMatchTheMastersTest,
    "test_the_site_ships_no_orphan_brand_asset",
    [(os, "listdir", _with_orphan)]))

# 28. a tuned constant that ATTACH.md still quotes at the old value.
from galaxybrain import sessions as _sessions  # noqa: E402

ok.append(expect_failure(
    "ring buffer resized, ATTACH.md not", dl.DocumentedConstantsMatchTheCodeTest,
    "test_attach_md_quotes_the_real_constants",
    [(_sessions, "RING_BYTES", 128 * 1024)]))

# 29-31. the PowerShell guards. These do not read a file through `read` -- they shell out to
# a real parser -- so the patched seam is `_report`, which is the same seam: the function that
# supplies the assertion's input. The shipped assertions run unmodified.
#
# Case 31 is the one worth having. A linter pointed at nothing reports nothing and passes,
# which is precisely how `tests/install_guard.sh` has been green against another repository
# (gap 5c). The emptiness check is a guard on the guard, and it needs proving most of all.

ok.append(expect_failure(
    "a .ps1 that does not parse", ps.PowerShellScriptsParseTest,
    "test_every_powershell_script_parses",
    [(ps, "_report", lambda: {"install.ps1": {
        "parse_errors": ["line 1 col 1: Unexpected token"], "nonascii_strings": []}})]))

ok.append(expect_failure(
    "an em dash inside a printed string", ps.PowerShellScriptsParseTest,
    "test_no_printable_string_leaves_ascii",
    [(ps, "_report", lambda: {"install.ps1": {
        "parse_errors": [], "nonascii_strings": ["line 78: \u2014 in 'a refusal'"]}})]))

ok.append(expect_failure(
    "a linter that checked no files at all", ps.PowerShellScriptsParseTest,
    "test_the_linter_actually_found_the_scripts",
    [(ps, "_report", lambda: {})]))

print("\n%d/%d detected" % (sum(ok), len(ok)))
sys.exit(0 if all(ok) else 1)
