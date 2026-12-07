"""`GET /api/jobs` pages, and a page costs the page, not the store.

Measured on a Windows runner on 2026-12-01: 4,117 jobs, about 20,000 file opens per call,
8 to 87 s, and `?limit=` ignored. These tests pin the fix: `limit`, the `before` cursor,
newest-first order, `next` going null at the end, and a store of 2,000+ synthetic jobs
where a page of N opens about 4N files (the four per-row records) and never the store.
"""
from __future__ import annotations

import builtins
import json
import os
import unittest

from galaxybrain import api, jobs_dir
from tests.test_api import ApiTestCase, raw_request


def job_id(i):
    """A real-shaped id whose order is `i`'s: seconds since midnight, then a hex tag."""
    return "20261201-%02d%02d%02d-%06x" % (i // 3600 % 24, i // 60 % 60, i % 60, i)


def write_store(n, finished_every=3):
    """`n` jobs written directly (no fsync), every `finished_every`-th one still running."""
    directory = jobs_dir()
    os.makedirs(directory, exist_ok=True)
    ids = []
    for i in range(n):
        jid = job_id(i)
        ids.append(jid)
        with open(os.path.join(directory, jid + ".claim"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"job_id": jid, "pid": None, "started_at": 1}) + "\n")
        if i % finished_every:
            with open(os.path.join(directory, jid + ".done"), "w", encoding="utf-8") as f:
                f.write(json.dumps({"job_id": jid, "outcome": "done", "ended_at": 2}) + "\n")
    return ids


class Paging(ApiTestCase):

    def get(self, port_host, path):
        host, port = port_host
        status, _headers, body = raw_request(host, port, "GET", path)
        return status, json.loads(body)

    def test_limit_cursor_newest_first_and_next_null_at_the_end(self):
        ids = write_store(7)
        _ctx, host, port = self.start()
        hp = (host, port)
        seen = []
        path = "/api/jobs?limit=3"
        pages = 0
        while True:
            status, body = self.get(hp, path)
            self.assertEqual(200, status)
            self.assertEqual(7, body["total"])
            self.assertEqual(3, body["limit"])
            self.assertEqual(len(body["jobs"]), body["count"])
            seen.extend(row["job_id"] for row in body["jobs"])
            pages += 1
            if body["next"] is None:
                break
            self.assertEqual(body["jobs"][-1]["job_id"], body["next"])
            path = "/api/jobs?limit=3&before=" + body["next"]
        self.assertEqual(3, pages)
        self.assertEqual(sorted(ids, reverse=True), seen, "newest first, every job exactly once")

    def test_an_exact_fit_page_still_ends_with_next_null(self):
        write_store(4)
        _ctx, host, port = self.start()
        _s, first = self.get((host, port), "/api/jobs?limit=2")
        _s, second = self.get((host, port), "/api/jobs?limit=2&before=" + first["next"])
        self.assertEqual(2, second["count"])
        self.assertIsNone(second["next"])

    def test_default_and_maximum_limit(self):
        write_store(api.JOBS_LIMIT_DEFAULT + 5)
        _ctx, host, port = self.start()
        _s, body = self.get((host, port), "/api/jobs")
        self.assertEqual(api.JOBS_LIMIT_DEFAULT, body["count"])
        self.assertEqual(api.JOBS_LIMIT_DEFAULT, body["limit"])
        self.assertIsNotNone(body["next"])
        _s, body = self.get((host, port), "/api/jobs?limit=999999")
        self.assertEqual(api.JOBS_LIMIT_MAX, body["limit"])
        self.assertEqual(api.JOBS_LIMIT_DEFAULT + 5, body["count"])
        self.assertIsNone(body["next"])

    def test_a_bad_limit_or_cursor_is_400_not_a_silent_default(self):
        write_store(2)
        _ctx, host, port = self.start()
        for path in ("/api/jobs?limit=0", "/api/jobs?limit=-3", "/api/jobs?limit=ten",
                     "/api/jobs?before=..", "/api/jobs?before=a%2Fb"):
            status, _body = self.get((host, port), path)
            self.assertEqual(400, status, path)

    def test_a_cursor_that_names_no_job_still_pages(self):
        ids = write_store(5)
        between = ids[2][:-1] + "z"          # sorts just above ids[2], names nothing
        rows = api.jobs_payload(limit=10, before=between)["jobs"]
        self.assertEqual(sorted(ids[:3], reverse=True), [r["job_id"] for r in rows])

    def test_a_page_of_a_large_store_opens_the_page_not_the_store(self):
        """2,100 jobs; a page of 50 must open about 4 x 50 files (claim, done, child, spec),
        never one per job in the store. The open counter is a seam on builtins.open."""
        write_store(2100)
        real_open = builtins.open
        opened = []

        def counting(path, *args, **kwargs):
            opened.append(path)
            return real_open(path, *args, **kwargs)
        builtins.open = counting
        try:
            page = api.jobs_payload(limit=50)
            first = len(opened)
            del opened[:]
            api.jobs_payload(limit=50, before=page["next"])
            second = len(opened)
        finally:
            builtins.open = real_open
        self.assertEqual(2100, page["total"])
        self.assertEqual(50, page["count"])
        self.assertLessEqual(first, 4 * 50)
        self.assertLessEqual(second, 4 * 50)
        # The control: the unpaged call does open every job, so the counter can see it.
        builtins.open = counting
        del opened[:]
        try:
            api.jobs_payload()
        finally:
            builtins.open = real_open
        self.assertGreater(len(opened), 2100)


if __name__ == "__main__":
    unittest.main()
