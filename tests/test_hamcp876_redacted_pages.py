"""HAMCP-876: redaction never pushes rows off a page that already has a cursor.

A page was filled with the rows as read. ``dump`` then replaced each secret
with the longer marker, the reply passed the response limit and its last rows
were cut, while ``next_cursor`` already pointed past them. Synthetic data only.
"""

from __future__ import annotations

from dataclasses import replace
import inspect
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering import paging, secret_paths, secret_set  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from tests import test_hamcp425_list_cursor as lists  # noqa: E402
from tests import test_hamcp528_dashboard_cursor as dashboards  # noqa: E402
from tests import test_hamcp528_list_cursor as entities  # noqa: E402

SECRET = "Zq" + "7x" + "Kp" + "4w"
MARKER = "[REDACTED:token]"
PATH_TOKEN = "Ab3" * 7 + "Q"
ROWS = 300
TOOLS = (*lists.TOOLS, "search_services")
ROW_KEYS = {**{tool: spec[1] for tool, spec in lists.TOOLS.items()}, "search_services": "results"}
IDENTITIES = {**{tool: spec[2] for tool, spec in lists.TOOLS.items()}, "search_services": "service"}


def source(tool, text, count=ROWS):
    """``count`` rows whose longest field holds ``text``, and their names in order."""
    if tool == "search_services":
        services = {f"s{index:04d}": {"name": "Synthetic", "fields": {text: {}}} for index in range(count)}
        return ([{"domain": "synthetic", "services": services}],
                [f"synthetic.{name}" for name in services])
    rows = lists.TOOLS[tool][3](count)
    for row in rows:
        lists.rename(tool, row, text)
    return rows, sorted(lists.source_id(tool, row) for row in rows)


class RedactedPages(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.addCleanup(secret_paths.reset)
        self.addCleanup(secret_set.reset)
        secret_paths.reset()
        secret_set.configure([SECRET])

    async def page(self, tool, rows, *, size_limit=None, **arguments):
        settings = compatibility.SETTINGS
        if size_limit is not None:
            settings = replace(settings, response_size_limit=size_limit)
        call = "rest" if tool == "search_services" else lists.TOOLS[tool][0]
        with patch.object(compatibility, call, new=AsyncMock(return_value=rows)), \
                patch.object(compatibility, "SETTINGS", settings):
            text = await inspect.unwrap(getattr(compatibility, tool))(
                **{"query": "", "limit": 100, **arguments})
        self.assertLessEqual(len(text), settings.response_size_limit)
        self.assertNotIn(SECRET, text)
        return json.loads(text)

    async def walk(self, tool, rows, **arguments):
        pages, cursor = [], ""
        while True:
            page = await self.page(tool, rows, cursor=cursor, **arguments)
            self.assertNotIn("response_completeness", page)
            pages.append(page)
            if not page["has_more"]:
                return pages
            cursor = page["next_cursor"]
            self.assertLess(len(pages), ROWS + 1)

    def seen(self, tool, pages):
        return [row[IDENTITIES[tool]] for page in pages for row in page[ROW_KEYS[tool]]]


class WalkTests(RedactedPages):
    async def test_every_row_is_on_one_page(self):
        for tool in TOOLS:
            with self.subTest(tool=tool):
                rows, expected = source(tool, SECRET * 60)
                pages = await self.walk(tool, rows)
                self.assertEqual(self.seen(tool, pages), expected)
                self.assertEqual({page["total"] for page in pages}, {ROWS})
                self.assertIn(MARKER, json.dumps(pages))

    async def test_every_row_is_on_one_page_with_a_configured_path(self):
        secret_set.reset()
        # The shortest form that is replaced, so that the marker is longer.
        short = PATH_TOKEN[:secret_paths.MIN_FRAGMENT]
        secret_paths.configure("http://synthetic.invalid:9583/" + short)
        self.assertIn(MARKER, secret_paths.redact("/" + short))
        for tool in TOOLS:
            with self.subTest(tool=tool):
                rows, expected = source(tool, ("/" + short + " ") * 60)
                pages = await self.walk(tool, rows)
                self.assertEqual(self.seen(tool, pages), expected)
                self.assertNotIn(short, json.dumps(pages))

    async def test_a_page_is_as_full_as_the_limit_allows(self):
        size_limit = 20_000
        budget = size_limit - paging.ENVELOPE_RESERVE_CHARS
        for tool in TOOLS:
            with self.subTest(tool=tool):
                rows, _expected = source(tool, SECRET * 60, count=60)
                pages = await self.walk(tool, rows, size_limit=size_limit)
                for page, following in zip(pages, pages[1:]):
                    self.assertEqual(page["page_limit_reason"], "response_size_limit")
                    self.assertLessEqual(len(lists.compact(page)), budget)
                    self.assertGreater(
                        len(lists.compact(page)) + len(lists.compact(following[ROW_KEYS[tool]][0])) + 1,
                        budget - 16)

    async def test_a_row_too_large_once_redacted_is_named(self):
        size_limit = 8192
        for tool in TOOLS:
            with self.subTest(tool=tool):
                # 2,400 characters fit a page of 4,096; 4,800 do not.
                rows, expected = source(tool, SECRET * 300, count=5)
                pages = await self.walk(tool, rows, size_limit=size_limit)
                named = [name for page in pages for name in page.get("omitted_ids", [])]
                self.assertEqual(self.seen(tool, pages), [])
                self.assertEqual(named, expected)
                # Such a row costs the page its name only, so one page names them all.
                self.assertEqual(len(pages), 1)


class HelperTests(RedactedPages):
    async def test_a_secret_in_the_row_name_reads_as_the_marker(self):
        rows, _ = source("list_devices", "synthetic", count=3)
        rows[1]["id"] = "d1" + SECRET
        page = await self.page("list_devices", rows)
        self.assertEqual(sorted(self.seen("list_devices", [page])), ["d0000", "d0002", "d1" + MARKER])

    async def test_a_secret_in_a_fixed_reply_value_is_counted(self):
        rows, expected = source("list_devices", "p", count=80)
        for row in rows:
            row["manufacturer"] = SECRET * 30
        # Several limits: at some of them a page is nearly full.
        for size_limit in range(20_000, 21_000, 100):
            with self.subTest(size_limit=size_limit):
                pages = await self.walk(
                    "list_devices", rows, manufacturer=SECRET * 30, size_limit=size_limit)
                self.assertEqual(self.seen("list_devices", pages), expected)
                for page in pages:
                    self.assertLessEqual(
                        len(lists.compact(page)), size_limit - paging.ENVELOPE_RESERVE_CHARS)

    async def test_a_large_fixed_value_does_not_end_a_page_of_named_rows(self):
        """agy PR826-R1-04: a row that fits no page costs its name only, however
        much of the page the fixed keys take."""
        window = [{"id": f"d{index:04d}", "name": "n" * 6_000} for index in range(10)]
        budget, extra = 15_904, {"missing": ["m" * 80] * 135}
        self.assertGreater(len(lists.compact(extra)), budget // 2)
        rows = compatibility._shown_rows(window, "id", budget, extra)
        self.assertEqual(len(rows), 10)
        # Without them the same rows fit, and the third one passes the budget.
        self.assertEqual(len(compatibility._shown_rows(window, "id", budget)), 3)

    async def test_the_fixed_keys_are_counted_as_they_are_shown(self):
        """agy PR826-R2-02: the marker is longer than the secret, so the fixed keys
        take more of the page than they do as read."""
        window = [{"id": f"d{index:04d}", "name": "n" * 9_300} for index in range(10)]
        extra = {"missing": [SECRET * 10] * 52}
        shown = json.loads(json.dumps(extra).replace(SECRET, MARKER))
        size = len(lists.compact(window[0]))
        room = 15_904 - compatibility._PAGE_KEYS_RESERVE - size
        # As read a row fits beside them; as shown it does not, and costs its name only.
        self.assertLess(len(lists.compact(extra)), room)
        self.assertGreater(len(lists.compact(shown)), room)
        codec = compatibility.LIST_ENTITY_REGISTRY_CURSORS
        query = codec.fingerprint({})
        settings = replace(compatibility.SETTINGS,
                           response_size_limit=15_904 + paging.ENVELOPE_RESERVE_CHARS)
        with patch.object(compatibility, "SETTINGS", settings):
            page = json.loads(compatibility._list_page(
                codec, query, paging.open_cursor(codec, "", query), window, limit=100,
                row_key="entities", identity="id", category="synthetic", extra=extra))
        self.assertEqual(page["missing"], shown["missing"])
        self.assertEqual(page["omitted_ids"], [row["id"] for row in window])
        self.assertFalse(page["has_more"])
        self.assertIsNone(page["page_limit_reason"])

    async def test_a_row_costs_its_full_size_up_to_the_reserve(self):
        for extra in ({}, {"missing": ["m" * 80] * 60}):
            room = 15_904 - len(lists.compact(extra))
            edge = room - compatibility._PAGE_KEYS_RESERVE
            for size, count in ((edge, 2), (edge + 1, 10), (edge // 3, 4)):
                with self.subTest(size=size, fixed_keys=len(extra)):
                    row = {"id": "d0000", "name": ""}
                    row["name"] = "n" * (size - len(lists.compact(row)))
                    self.assertEqual(
                        len(compatibility._shown_rows([row] * 10, "id", 15_904, extra)), count)

    async def test_every_missing_entity_and_large_row_is_on_the_page(self):
        missing = [f"sensor.missing_{index:03d}_" + "m" * 100 for index in range(85)]
        found = [f"sensor.found_{index:02d}" for index in range(10)]

        async def registry(command):
            if command["type"] != "config/entity_registry/get_entries":
                return []
            return {entity_id: {"entity_id": entity_id, "platform": "demo", "name": "n" * 6_000}
                    if entity_id in found else None for entity_id in command["entity_ids"]}

        settings = replace(compatibility.SETTINGS, response_size_limit=20_000)
        with patch.object(compatibility, "ws_command", new=registry), \
                patch.object(compatibility, "SETTINGS", settings):
            text = await inspect.unwrap(compatibility.list_entity_registry)(
                entity_ids=missing + found, limit=100)
        page = json.loads(text)
        self.assertEqual(page["omitted_ids"], found)
        self.assertFalse(page["has_more"])
        self.assertIsNone(page["page_limit_reason"])

    async def test_the_reserve_covers_the_keys_of_every_page(self):
        """A row counted at its full size is one ``fill_page`` would not skip."""
        for tool in TOOLS:
            with self.subTest(tool=tool):
                rows, _expected = source(tool, "p", count=ROWS)
                page = (await self.walk(tool, rows, size_limit=20_000))[0]
                self.assertTrue(page["has_more"])
                # search_services gives its few fixed keys to the page only.
                fixed = {} if tool == "search_services" else {
                    key: value for key, value in page.items()
                    if key not in {*paging._PAGE_KEYS, ROW_KEYS[tool]}}
                page[ROW_KEYS[tool]] = []
                self.assertLess(len(lists.compact(page)) - len(lists.compact(fixed)),
                                compatibility._PAGE_KEYS_RESERVE)

    def test_a_value_that_is_a_key_name_leaves_the_row_readable(self):
        secret_set.configure(["entity_id"])
        row = {"entity_id": "sensor.synthetic", "name": "n"}
        self.assertEqual(compatibility._shown_rows([row], "entity_id", 4_000), [row])

    def test_nothing_is_copied_when_no_secret_is_configured(self):
        secret_set.reset()
        window = [{"id": "a"}]
        with patch.object(secret_paths, "configured", return_value=False):
            self.assertIs(compatibility._shown_rows(window, "id", 4_000), window)

    def test_only_the_rows_a_page_can_reach_are_redacted(self):
        window = [{"id": f"d{index:05d}", "name": "n" * 90} for index in range(20_000)]
        with patch.object(compatibility, "_as_shown", wraps=compatibility._as_shown) as shown:
            rows = compatibility._shown_rows(window, "id", 56_000)
        self.assertLess(shown.call_count, 600)
        self.assertGreater(len(json.dumps(rows)), 56_000)


class DashboardListTests(dashboards.DashboardHarness):
    """``list_dashboards`` fills its page with rows that are already sanitized."""

    async def test_every_dashboard_is_on_one_page(self):
        self.addCleanup(secret_set.reset)
        secret_set.configure([SECRET])
        rows = [dashboards.dashboard(index) for index in range(90)]
        for row in rows:
            row["title"] = SECRET * 25
        pages = await self.walk(rows, size_limit=20_000)
        self.assertGreater(len(pages), 2)
        self.assertEqual(self.paths(pages), sorted(row["url_path"] for row in rows))
        self.assertNotIn(SECRET, json.dumps(pages))


class UnregisteredEntityListTests(entities.EntitiesHarness):
    """``get_unregistered_entities`` rebuilds its page and cursor after sanitizing."""

    async def test_every_entity_is_on_one_page(self):
        self.addCleanup(secret_set.reset)
        secret = SECRET.lower()
        secret_set.configure([secret])
        pages = await self.walk(
            entities.corpus(*(f"sensor.a{index:04d}_" + secret * 20 for index in range(400))), limit=500)
        self.assertGreater(len(pages), 1)
        rows = [row["entity_id"] for page, *_ in pages for row in page["entities"]]
        self.assertEqual([row[:12] for row in rows], [f"sensor.a{index:04d}" for index in range(400)])
        self.assertNotIn(secret, json.dumps(rows))


if __name__ == "__main__":
    unittest.main()
