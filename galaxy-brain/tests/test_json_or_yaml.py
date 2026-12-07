"""`json_or_yaml.parse` — the one door both config readers go through.

A 28-line module with no test file until 2026-08-25, found by asking which package modules have
no dedicated tests. `projectfile` and `envelope` both read through it, so anything it gets
wrong is wrong for `.fabric.yml` AND for every project envelope.

THE ORDERING IS THE CONTRACT. JSON is tried first, then the strict YAML subset. Its docstring
used to explain that as a nicety — JSON being "valid subset-YAML, never mis-parsed" — which is
true only of COMPACT JSON. `yamlsubset` refuses `json.dumps(obj, indent=2)` outright, because a
multi-line flow collection is outside the subset. So pretty-printed JSON, which is how a
program normally emits it, parses ONLY because `json.loads` runs first. Swapping the two would
break every JSON config in the fleet, and the old comment made that look safe.
"""
from __future__ import annotations

import json
import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import json_or_yaml, yamlsubset  # noqa: E402


class ParseTest(unittest.TestCase):

    def test_pretty_printed_json_parses_only_because_json_is_tried_first(self):
        """The load-bearing case, asserted from BOTH sides.

        If this ever fails while the `yamlsubset` assertion below still passes, somebody
        reordered the two attempts.
        """
        text = json.dumps({"sessions": [{"name": "a"}], "n": 1}, indent=2)

        data, error = json_or_yaml.parse(text, "project.json")
        self.assertIsNone(error)
        self.assertEqual({"sessions": [{"name": "a"}], "n": 1}, data)

        with self.assertRaises(yamlsubset.YamlError):
            yamlsubset.load(text)

    def test_compact_json_is_genuinely_subset_yaml(self):
        """The half of the old claim that was true, kept so the nuance is not lost again."""
        text = '{"a": 1, "b": [1, 2]}'
        self.assertEqual({"a": 1, "b": [1, 2]}, yamlsubset.load(text))
        self.assertEqual(({"a": 1, "b": [1, 2]}, None), json_or_yaml.parse(text))

    def test_plain_yaml_falls_through_to_the_subset_loader(self):
        data, error = json_or_yaml.parse("sessions:\n  - name: a\n", "project.yml")
        self.assertIsNone(error)
        self.assertEqual({"sessions": [{"name": "a"}]}, data)

    def test_exactly_one_of_data_and_error_is_truthy(self):
        """The module's own contract sentence, asserted rather than trusted."""
        for text in ('{"a": 1}', "a: 1", "", "   ", "a:\n\tb: 1\n", "&anchor\n"):
            data, error = json_or_yaml.parse(text, "f")
            self.assertNotEqual(bool(data), bool(error),
                                "%r gave data=%r error=%r" % (text, data, error))

    def test_an_empty_file_is_an_error_naming_the_source(self):
        for text in ("", "   ", "\n\n"):
            data, error = json_or_yaml.parse(text, "envelopes/orchard.yml")
            self.assertIsNone(data)
            self.assertIn("empty file", error)
            self.assertIn("envelopes/orchard.yml", error,
                          "the error must name WHICH file was empty")

    def test_a_parse_failure_is_returned_not_raised_and_names_the_source(self):
        """`parse` is total. A raising config reader would take a daemon down on a typo."""
        data, error = json_or_yaml.parse("a:\n\tb: 1\n", "envelopes/orchard.yml")
        self.assertIsNone(data)
        self.assertIn("could not parse", error)
        self.assertIn("envelopes/orchard.yml", error)
        self.assertIn("tab in indentation", error,
                      "the underlying parser's reason must survive, or the operator gets "
                      "'could not parse' with no way to fix it")

    def test_the_source_name_defaults_rather_than_producing_a_bare_error(self):
        data, error = json_or_yaml.parse("")
        self.assertIsNone(data)
        self.assertIn("<text>", error)


if __name__ == "__main__":
    unittest.main()
