"""HAMCP-779, 761: the longer marker of a wrapped secret pushes no row off a page.

HAMCP-876 fills a page with the rows as the reply shows them. The reply now
also hides a known secret with whitespace inside, and that marker can be longer
than what it replaces. The harness and rows are the synthetic ones of
``test_hamcp876_redacted_pages``.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import paging  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from tests import test_hamcp425_list_cursor as lists  # noqa: E402
from tests import test_hamcp876_redacted_pages as older  # noqa: E402

SECRET, MARKER = older.SECRET, older.MARKER
WRAPPED = SECRET[:4] + " " + SECRET[4:]


class WrappedSecretPages(older.RedactedPages):
    def assert_hidden(self, pages) -> None:
        text = json.dumps(pages)
        self.assertIn(MARKER, text)
        self.assertNotIn(SECRET, "".join(text.split()))

    async def test_every_row_is_on_one_page(self):
        self.assertLess(len(WRAPPED), len(MARKER))
        for tool in older.TOOLS:
            with self.subTest(tool=tool):
                rows, expected = older.source(tool, (WRAPPED + ", ") * 60)
                pages = await self.walk(tool, rows)
                self.assertEqual(self.seen(tool, pages), expected)
                self.assertEqual({page["total"] for page in pages}, {older.ROWS})
                self.assertGreater(len(pages), 1)
                self.assert_hidden(pages)

    async def test_one_row_to_a_page(self):
        for tool in older.TOOLS:
            with self.subTest(tool=tool):
                rows, expected = older.source(tool, WRAPPED, count=3)
                pages = await self.walk(tool, rows, limit=1)
                self.assertEqual(self.seen(tool, pages), expected)
                self.assertEqual(len(pages), 3)
                self.assert_hidden(pages)

    async def test_a_row_too_large_once_shown_is_named(self):
        for tool in older.TOOLS:
            with self.subTest(tool=tool):
                rows, expected = older.source(tool, (WRAPPED + ", ") * 300, count=5)
                (page,) = await self.walk(tool, rows, size_limit=8192)
                self.assertEqual(self.seen(tool, [page]), [])
                self.assertEqual(page["omitted_ids"], expected)

    async def test_the_fixed_keys_are_counted_as_shown(self):
        rows, expected = older.source("list_devices", "p", count=80)
        text = ",".join([WRAPPED] * 25)
        for row in rows:
            row["manufacturer"] = text
        for size_limit in range(20_000, 21_000, 100):
            with self.subTest(size_limit=size_limit):
                pages = await self.walk(
                    "list_devices", rows, manufacturer=text, size_limit=size_limit)
                self.assertEqual(self.seen("list_devices", pages), expected)
                for page in pages:
                    self.assertLessEqual(
                        len(lists.compact(page)), size_limit - paging.ENVELOPE_RESERVE_CHARS)

    async def test_a_row_whose_keys_would_read_alike_is_withheld_whole(self):
        """The rows beside it stay, each once, and the cursor goes past it."""

        for hidden in (("k" + SECRET, "k" + WRAPPED), ("k" + WRAPPED, "k" + MARKER)):
            with self.subTest(hidden=hidden[1]):
                rows, expected = older.source("list_devices", "p", count=5)
                shown = compatibility._as_shown({"id": "d0002", **dict.fromkeys(hidden, 1)}, "id")
                # A row that is no mapping any more is counted as it was read.
                self.assertEqual(shown["id"], "d0002")
                self.assertEqual(json.loads(compatibility.dump(shown)), MARKER)


if __name__ == "__main__":
    unittest.main()
