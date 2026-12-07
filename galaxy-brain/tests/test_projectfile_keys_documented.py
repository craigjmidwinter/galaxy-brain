"""Every key `projectfile.py` accepts is listed in docs/CLI.md's "The project file's keys" table, and every key the table
lists is one the loader accepts. The README once said CLI.md had "every key of the file" while it documented only gb up's flags;
this keeps the claim true when a key is added or removed."""
import os
import re
import unittest

from galaxybrain import projectfile

HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.join(os.path.dirname(HERE), "docs", "CLI.md")


def table_rows():
    """{level: set(keys)} from the table under the heading, read from the markdown, not hard-coded here."""
    with open(CLI, encoding="utf-8") as f:
        text = f.read()
    start = text.index("#### The project file's keys")
    end = text.index("\n### ", start)
    rows = {}
    for line in text[start:end].splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[0] in ("top", "session", "job"):
            rows.setdefault(cells[0], set()).update(re.findall(r"`([a-z_]+)`", cells[1]))
    return rows


class ProjectFileKeysDocumented(unittest.TestCase):

    def test_every_accepted_key_is_listed_and_nothing_else(self):
        rows = table_rows()
        for level, accepted in (("top", projectfile._TOP_KEYS), ("session", projectfile._SESSION_KEYS),
                                ("job", projectfile._JOB_KEYS)):
            self.assertEqual(sorted(accepted), sorted(rows.get(level, ())),
                             "CLI.md's key table for %s keys differs from projectfile.py" % level)

    def test_the_check_reads_a_real_table(self):
        rows = table_rows()
        self.assertIn("project", rows["top"])
        self.assertIn("artifact", rows["job"])


if __name__ == "__main__":
    unittest.main()
