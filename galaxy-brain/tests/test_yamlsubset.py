"""Tests for the strict YAML-subset loader (`galaxybrain/yamlsubset.py`).

It parses exactly what `.fabric.yml` needs and refuses everything else by name. These assert both
halves: the shapes it must accept, and the constructs it must reject rather than mis-parse.
"""
from __future__ import annotations

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain.yamlsubset import YamlError, load


class Scalars(unittest.TestCase):
    def test_types(self):
        self.assertEqual({"a": 1}, load("a: 1"))
        self.assertEqual({"a": 1.5}, load("a: 1.5"))
        self.assertEqual({"a": True, "b": False}, load("a: true\nb: false"))
        self.assertEqual({"a": None, "b": None}, load("a: null\nb: ~"))
        self.assertEqual({"a": "hello world"}, load("a: hello world"))

    def test_quoted_strings_keep_type(self):
        self.assertEqual({"a": "1"}, load('a: "1"'))
        self.assertEqual({"a": "true"}, load("a: 'true'"))

    def test_double_quote_escapes(self):
        self.assertEqual({"a": 'x"y'}, load('a: "x\\"y"'))

    def test_empty_is_none(self):
        self.assertIsNone(load(""))
        self.assertIsNone(load("\n# only a comment\n"))


class Collections(unittest.TestCase):
    def test_flow_list_and_map(self):
        self.assertEqual({"a": [1, 2, 3]}, load("a: [1, 2, 3]"))
        self.assertEqual({"a": {"os": "linux"}}, load("a: {os: linux}"))

    def test_block_sequence(self):
        self.assertEqual({"items": ["x", "y"]}, load("items:\n  - x\n  - y"))

    def test_block_sequence_of_mappings(self):
        doc = ("jobs:\n"
               "  - name: a\n"
               "    ref: HEAD\n"
               "  - name: b\n"
               "    ref: deadbeef\n")
        self.assertEqual(
            {"jobs": [{"name": "a", "ref": "HEAD"}, {"name": "b", "ref": "deadbeef"}]},
            load(doc))

    def test_nested_block_mapping(self):
        self.assertEqual({"a": {"b": {"c": 1}}}, load("a:\n  b:\n    c: 1"))

    def test_flow_list_of_strings_with_spaces(self):
        self.assertEqual({"cmd": ["npm", "run", "test:engine"]},
                         load('cmd: ["npm", "run", "test:engine"]'))

    def test_document_markers_and_comments(self):
        doc = "---\n# a comment\nversion: 1  # trailing\nproject: p\n...\n"
        self.assertEqual({"version": 1, "project": "p"}, load(doc))

    def test_hash_inside_quotes_is_not_a_comment(self):
        self.assertEqual({"a": "x #y"}, load('a: "x #y"'))


class Refusals(unittest.TestCase):
    def _err(self, text):
        with self.assertRaises(YamlError):
            load(text)

    def test_tab_indentation(self):
        self._err("a:\n\t- x")

    def test_block_scalar(self):
        self._err("a: |\n  line")

    def test_anchor(self):
        self._err("a: &anchor 1")

    def test_missing_colon(self):
        self._err("just a bare line")

    def test_unterminated_quote(self):
        self._err('a: "unclosed')

    def test_bad_flow(self):
        self._err("a: [1, 2")

    def test_unexpected_indent(self):
        self._err("a: 1\n    b: 2")


class RoundTripsWithJson(unittest.TestCase):
    def test_agrees_with_json_on_shared_shape(self):
        import json
        shape = {"version": 1, "project": "p",
                 "jobs": [{"name": "s", "artifact": "a", "command": ["x", "y"]}]}
        # JSON is valid subset-YAML, so the loader must agree with json on it.
        self.assertEqual(shape, load(json.dumps(shape)))


class SilentMisparseTest(unittest.TestCase):
    """Two constructs this module's docstring REFUSES BY NAME were parsing silently.

    The module exists because "an unsupported construct that parsed close enough is how a
    config silently means something other than it says". Both of these were exactly that, in
    `.fabric.yml` — a file a human hand-edits.

    Found 2026-08-25 by diffing the docstring's "Refused, by name" list against what `load`
    actually did.
    """

    def test_a_tab_indented_line_is_refused_not_absorbed_into_the_key(self):
        """`a:\n\tb: 1` used to parse as `{"a": None, "\tb": 1}`.

        Nesting flattened, parent key silently nulled, no error — from a tab, which is what
        half the editors in the world insert by default.

        The guard existed and was UNREACHABLE: `indent` counted leading SPACES, so
        `content[:indent]` was by construction all spaces and could never contain a tab.
        Enumerating every leading-whitespace shape up to length 3 fired it 0 times out of 15.
        """
        with self.assertRaises(YamlError) as caught:
            load("a:\n\tb: 1\n")
        self.assertIn("tab in indentation", str(caught.exception))

        # Mixed indent — spaces then a tab — must be refused too, and was the only shape the
        # old check could even have been aiming at.
        with self.assertRaises(YamlError):
            load("a:\n  \tb: 1\n")

    def test_space_indentation_is_untouched_by_that_fix(self):
        """The fix must not make ordinary nesting stricter."""
        self.assertEqual({"a": {"b": 1}}, load("a:\n  b: 1\n"))
        self.assertEqual({"a": {"b": [1, 2]}},
                         load("a:\n  b:\n    - 1\n    - 2\n"))

    def test_a_block_scalar_written_the_normal_way_is_refused_by_name(self):
        """`prompt: |` used to report `unexpected indent`, blaming correct indentation.

        The specific refusal existed but tested whether the LINE started with `|` — and a block
        scalar is a mapping VALUE, so it never fired for the only form anyone writes. Third
        unreachable guard found in this module: the test was written against a position the
        construct does not occupy.
        """
        for text in ("prompt: |\n  a line\n", "prompt: >\n  folded\n", "a: |-\n  x\n"):
            with self.assertRaises(YamlError) as caught:
                load(text)
            self.assertIn("block scalars", str(caught.exception),
                          "%r reported %s" % (text, caught.exception))

    def test_a_pipe_inside_a_value_is_not_mistaken_for_a_block_scalar(self):
        """The other direction: refusing too much would be its own bug."""
        self.assertEqual({"a": "a|b"}, load('a: "a|b"\n'))
        self.assertEqual({"a": "http://x/y"}, load("a: http://x/y\n"))
        self.assertEqual({"a": {"b": 1}}, load("a:\n  b: 1\n"))

    def test_a_second_document_is_refused_not_merged(self):
        """`a: 1 / --- / b: 2` used to parse as `{"a": 1, "b": 2}`.

        The separator was skipped and both documents' keys merged into one mapping. Two
        `sessions:` blocks across a `---` meant the second silently won.
        """
        with self.assertRaises(YamlError) as caught:
            load("a: 1\n---\nb: 2\n")
        self.assertIn("multiple documents", str(caught.exception))

    def test_the_document_markers_that_are_legal_still_are(self):
        """A LEADING `---` opens the one supported document; `...` closes it."""
        self.assertEqual({"a": 1}, load("---\na: 1\n"))
        self.assertEqual({"a": 1}, load("a: 1\n...\n"))
        self.assertEqual({"a": 1}, load("---\na: 1\n...\n"))


class EveryRefusalIsReachedTest(unittest.TestCase):
    """One test per `raise` in the parser, with an input that really triggers it.

    WHY, and it is not tidiness. Three refusals in this module turned out to be UNREACHABLE —
    written against a position the construct does not occupy (`0c10e2a`, `f7ad0ce`). Asking
    "which raises does the suite never execute?" is how you find the next one, and the answer
    was seven. Chasing each: six needed a shape I had guessed wrong, one needed a root line
    indented deeper than a later line. **All seven are reachable.** The unreachable ones were
    the three already fixed, and this class is what keeps that answer true.

    Each input below was run against the parser and produced the message asserted — none is
    reasoned from the source.
    """

    def assert_refuses(self, text, fragment):
        with self.assertRaises(YamlError) as caught:
            value = load(text)
            self.fail("%r parsed as %r instead of refusing" % (text, value))
        self.assertIn(fragment, str(caught.exception),
                      "%r produced %s" % (text, caught.exception))

    def test_unexpected_content_after_the_root_node(self):
        """A root indented deeper than a later line leaves lines nobody can own."""
        self.assert_refuses("  a: 1\nb: 2\n", "unexpected content")

    def test_explicit_key(self):
        self.assert_refuses("? a\n", "explicit-keys are not supported")

    def test_a_sequence_item_where_a_mapping_key_belongs(self):
        self.assert_refuses("a: 1\n- x\n", "a sequence item where a mapping key was expected")
        self.assert_refuses("a:\n  b: 1\n  - x\n",
                            "a sequence item where a mapping key was expected")

    def test_unexpected_indent_in_a_sequence(self):
        self.assert_refuses("- 1\n    - 2\n", "unexpected indent in sequence")

    def test_trailing_characters_after_a_complete_value(self):
        self.assert_refuses("a: [1] junk\n", "trailing characters after value")

    def test_flow_mapping_entry_with_no_colon(self):
        self.assert_refuses("a: {b}\n", "expected ':' in flow mapping")

    def test_unterminated_flow_mapping(self):
        self.assert_refuses("a: {b: 1\n", "expected ',' or '}' in flow mapping")

    def test_unterminated_flow_sequence(self):
        self.assert_refuses("a: [1\n", "expected ',' or ']' in flow sequence")

    def test_a_plain_scalar_may_contain_spaces_inside_flow(self):
        """The other direction, so the tests above are not read as 'refuse more'.

        `{b: 1 2}` is `{'b': '1 2'}`, not an error: a plain scalar can contain spaces, which is
        ordinary YAML. Pinned because two of the assertions above are about flow punctuation
        and it would be easy to "fix" this into a refusal.
        """
        self.assertEqual({"a": {"b": "1 2"}}, load("a: {b: 1 2}\n"))
        self.assertEqual({"a": ["1 2"]}, load("a: [1 2]\n"))


if __name__ == "__main__":
    unittest.main()
