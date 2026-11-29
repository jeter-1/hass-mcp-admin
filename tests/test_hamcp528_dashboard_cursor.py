"""HAMCP-528: the PC-1 cursor of the ``list_dashboards`` tool.

The tool pages the dashboard inventory in ``url_path`` order through
``UpstreamDashboardProvider.list_dashboards_page``. The provider's
``list_dashboards``, which the governed dashboard preread and the dependency
reader call, is unchanged: its source is pinned below. Every fixture is
synthetic.
"""

from __future__ import annotations

import ast
from dataclasses import replace
import hashlib
import inspect
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering import paging  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CURSOR_TTL_SECONDS, CursorCodec  # noqa: E402
from ha_mcp_engineering.observability import METRICS  # noqa: E402
from ha_mcp_engineering.providers import upstream_dashboard  # noqa: E402
from ha_mcp_engineering.providers.upstream_dashboard import (  # noqa: E402
    RESPONSE_ENVELOPE_RESERVE,
    UPSTREAM_DASHBOARD,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import dashboard as dashboard_tools  # noqa: E402

from test_rc3a_dashboard_provider import (  # noqa: E402
    ACCESS_SECRET,
    FakeTransport,
    settings,
)


# A walk that has not ended by now never will (a mutant guard).
MAX_WALK_PAGES = 1000


# The sha256 of ``UpstreamDashboardProvider.list_dashboards``'s source at
# the 2.12.0 base (release/2.12.0 a8768b28). The preread calls this method.
LIST_DASHBOARDS_SOURCE_SHA256 = (
    "fa719fc97515532cdaad789397401125764ac9d373b8d27232eb7342bcfc8e04"
)
LIST_ARGUMENTS = {"list_only": True, "include_screenshot": False}

# The page warnings, one per reason the page was cut (review
# R1-DASHBOARD-LIMIT-WARNING). The limit sentence is the legacy reply's, byte
# for byte.
LIMIT_WARNING = "The dashboard inventory was bounded by the requested limit."
SIZE_WARNING = (
    "The dashboard inventory page was bounded by the response size limit; "
    "more dashboards remain."
)


def omission_warning(count):
    return f"{count} dashboard(s) too large for any page were omitted and are named in omitted_ids."


def cut_warnings(warnings):
    """The page's warnings that say why it was cut."""
    return [
        item for item in warnings
        if item in (LIMIT_WARNING, SIZE_WARNING) or "too large for any page" in item
    ]


def compact(value):
    return json.dumps(value, separators=(",", ":"), default=str)


def dashboard(index, *, title=None, pad=0):
    return {
        "id": f"synthetic_id_{index:04d}",
        "url_path": f"synthetic-board-{index:04d}",
        "title": (title if title is not None else f"Synthetic {index}") + "p" * pad,
        "show_in_sidebar": bool(index % 2),
        "require_admin": False,
    }


def payload(rows):
    return {"success": True, "action": "list", "dashboards": list(rows), "count": len(rows)}


class DashboardHarness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        METRICS.reset()

    async def asyncTearDown(self):
        UPSTREAM_DASHBOARD.configure(settings(""))

    async def page(self, rows, *, size_limit=None, transport=None, **arguments):
        transport = transport or FakeTransport(payload=payload(rows))
        UPSTREAM_DASHBOARD.configure(settings(), transport=transport)
        tool_settings = dashboard_tools.SETTINGS
        if size_limit is not None:
            tool_settings = replace(tool_settings, response_size_limit=size_limit)
        with patch.object(dashboard_tools, "SETTINGS", tool_settings):
            text = await dashboard_tools.list_dashboards(**arguments)
        self.assertLessEqual(len(text), tool_settings.response_size_limit)
        return json.loads(text), transport

    async def walk(self, rows, *, limit=100, size_limit=None):
        pages, cursor = [], ""
        while True:
            envelope, transport = await self.page(rows, size_limit=size_limit, limit=limit, cursor=cursor)
            self.assertTrue(envelope["success"], envelope)
            # One read per page, with the reviewed arguments only.
            self.assertEqual(transport.tool_dispatch_count, 1)
            self.assertEqual(transport.arguments, [LIST_ARGUMENTS])
            pages.append(envelope)
            self.assertLess(len(pages), MAX_WALK_PAGES, "the walk did not end")
            if not envelope["data"]["has_more"]:
                return pages
            cursor = envelope["data"]["next_cursor"]
            self.assertLess(len(pages), 1000)

    async def refused(self, rows, code, reason, *, dispatched, **arguments):
        envelope, transport = await self.page(rows, **arguments)
        self.assertIs(envelope["success"], False)
        self.assertEqual(envelope["error_code"], code)
        self.assertEqual(envelope["details"]["feature"], "list_dashboards")
        self.assertEqual(envelope["details"]["reason"], reason)
        self.assertIs(envelope["metadata"]["upstream_dispatch_occurred"], dispatched)
        self.assertEqual(transport.tool_dispatch_count, 1 if dispatched else 0)
        cursor = arguments.get("cursor")
        if isinstance(cursor, str) and cursor:
            self.assertNotIn(cursor, compact(envelope))
        return envelope

    async def first_cursor(self, rows, limit=2):
        envelope, _ = await self.page(rows, limit=limit)
        self.assertTrue(envelope["data"]["has_more"])
        return envelope["data"]["next_cursor"]

    @staticmethod
    def paths(pages):
        return [row["url_path"] for page in pages for row in page["data"]["dashboards"]]


class DashboardWalkTests(DashboardHarness):
    async def test_every_dashboard_appears_once_in_url_path_order(self):
        rows = [dashboard(index) for index in (7, 3, 11, 0, 5, 9, 1)]
        expected = sorted(row["url_path"] for row in rows)
        for limit in (1, 2, 3, 100):
            with self.subTest(limit=limit):
                pages = await self.walk(rows, limit=limit)
                self.assertEqual(self.paths(pages), expected)
                for page in pages:
                    data = page["data"]
                    self.assertEqual(data["count"], data["returned"])
                    self.assertEqual(data["count"], len(data["dashboards"]))
                    self.assertEqual(data["total"], len(rows))
                    self.assertEqual(data["truncated"], data["has_more"])
                    self.assertEqual(data["page_limit_reason"], "limit" if data["has_more"] else None)
                    self.assertEqual(
                        page["metadata"]["completeness"], "partial" if data["has_more"] else "complete")
                    bounded = any("bounded by the requested limit" in item for item in page["warnings"])
                    self.assertEqual(bounded, data["has_more"])
                self.assertIsNone(pages[-1]["data"]["next_cursor"])

    async def test_a_small_response_limit_walks_every_row_by_size(self):
        rows = [dashboard(index, pad=240) for index in range(60)]
        size_limit = RESPONSE_ENVELOPE_RESERVE + 4000
        pages = await self.walk(rows, limit=200, size_limit=size_limit)
        self.assertGreater(len(pages), 2)
        self.assertEqual(self.paths(pages), sorted(row["url_path"] for row in rows))
        for page in pages[:-1]:
            self.assertEqual(page["data"]["page_limit_reason"], "response_size_limit")
            self.assertLessEqual(len(compact(page["data"])), 4000)
            self.assertTrue(page["data"]["truncated"])
            # The size budget cut the page, not the limit of 200.
            self.assertEqual(cut_warnings(page["warnings"]), [SIZE_WARNING])
        self.assertEqual(cut_warnings(pages[-1]["warnings"]), [])

    async def test_a_row_too_large_for_any_page_is_named_and_skipped(self):
        rows = [dashboard(index) for index in range(4)]
        rows[1]["title"] = "w" * 256
        rows[1]["id"] = "i" * 256
        # A page budget that holds the small rows but never the wide one.
        size_limit = RESPONSE_ENVELOPE_RESERVE + 900
        pages = await self.walk(rows, limit=200, size_limit=size_limit)
        omitted = [path for page in pages for path in page["data"].get("omitted_ids", [])]
        self.assertEqual(omitted, ["synthetic-board-0001"])
        self.assertEqual(
            self.paths(pages), ["synthetic-board-0000", "synthetic-board-0002", "synthetic-board-0003"])
        holder = next(page for page in pages if page["data"].get("omitted_ids"))
        self.assertEqual(holder["data"]["omitted_oversized"], 1)
        self.assertIs(holder["data"]["truncated"], True)
        self.assertEqual(holder["metadata"]["completeness"], "partial")

    async def test_an_omitted_final_row_marks_the_last_page_truncated(self):
        rows = [dashboard(0), dashboard(1)]
        rows[1]["title"] = "w" * 256
        rows[1]["id"] = "i" * 256
        # A page budget below the wide row's own final page.
        envelope, _ = await self.page(rows, limit=200, size_limit=RESPONSE_ENVELOPE_RESERVE + 600)
        data = envelope["data"]
        self.assertIs(data["has_more"], False)
        self.assertEqual(data["omitted_ids"], ["synthetic-board-0001"])
        self.assertIs(data["truncated"], True)
        self.assertEqual(envelope["metadata"]["completeness"], "partial")
        # Only the omission cut this page: neither the limit nor the size budget.
        self.assertIsNone(data["page_limit_reason"])
        self.assertEqual(cut_warnings(envelope["warnings"]), [omission_warning(1)])

    async def test_the_first_page_keeps_the_legacy_reply(self):
        rows = [dashboard(index) for index in (4, 2, 8)]
        envelope, _ = await self.page(rows, limit=2)
        data = envelope["data"]
        self.assertEqual(
            list(data), ["count", "dashboards", "returned", "total", "truncated", "has_more",
                         "next_cursor", "page_limit_reason"])
        UPSTREAM_DASHBOARD.configure(settings(), transport=FakeTransport(payload=payload(rows)))
        legacy = await UPSTREAM_DASHBOARD.list_dashboards(limit=2, response_limit=60_000)
        self.assertEqual(
            {key: data[key] for key in legacy.data}, legacy.data)
        self.assertEqual(envelope["warnings"], legacy.warnings)
        # The limit-shaped page keeps the legacy sentence byte for byte.
        self.assertEqual(cut_warnings(envelope["warnings"]), [LIMIT_WARNING])
        # The unpaged preread method, pinned above, gives the same sentence.
        self.assertIn(LIMIT_WARNING, legacy.warnings)
        self.assertEqual(envelope["metadata"]["completeness"], legacy.completeness)
        for key, value in legacy.metadata.items():
            if key != "source_timestamp":  # the time of each read
                self.assertEqual(envelope["metadata"][key], value, key)

    async def test_a_title_change_alone_continues_the_walk(self):
        rows = [dashboard(index) for index in range(5)]
        cursor = await self.first_cursor(rows)
        renamed = [dict(row, title=f"Renamed {index}") for index, row in enumerate(rows)]
        envelope, _ = await self.page(renamed, limit=2, cursor=cursor)
        self.assertTrue(envelope["success"])
        self.assertEqual(
            [row["url_path"] for row in envelope["data"]["dashboards"]],
            ["synthetic-board-0002", "synthetic-board-0003"])
        self.assertEqual(envelope["data"]["dashboards"][0]["title"], "Renamed 2")


class DashboardCursorRefusalTests(DashboardHarness):
    async def test_damaged_foreign_and_malformed_cursors_refuse_before_the_read(self):
        rows = [dashboard(index) for index in range(5)]
        good = await self.first_cursor(rows)
        body, signature = good.split(".")
        foreign = CursorCodec("search_services").encode(
            {"v": paging.CURSOR_VERSION, "q": "0" * 32, "o": 2, "s": "0" * 32})
        for name, cursor in (
            ("bit flip", body[:-1] + ("A" if body[-1] != "A" else "B") + "." + signature),
            ("signature swap", body + "." + signature[::-1]),
            ("no separator", body + signature),
            ("foreign feature", foreign),
            ("over length", "a" * (paging.MAX_CURSOR_CHARS + 1)),
            ("garbage", "SyntheticBogusCursorText.SyntheticSignature"),
        ):
            with self.subTest(case=name):
                await self.refused(
                    rows, "invalid_cursor", "integrity_or_format_invalid",
                    dispatched=False, limit=2, cursor=cursor)

    async def test_a_cursor_of_the_wrong_type_refuses_before_the_read(self):
        rows = [dashboard(index) for index in range(3)]
        for cursor in (None, 7, b"x", ["x"]):
            with self.subTest(cursor=cursor):
                await self.refused(
                    rows, "invalid_cursor", "integrity_or_format_invalid",
                    dispatched=False, limit=2, cursor=cursor)

    async def test_an_expired_cursor_is_stale_before_the_read(self):
        rows = [dashboard(index) for index in range(5)]
        cursor = await self.first_cursor(rows)
        codec = upstream_dashboard.DASHBOARD_LIST_CURSORS
        later = codec._clock() + CURSOR_TTL_SECONDS + 5
        with patch.object(codec, "_clock", lambda: later):
            envelope, transport = await self.page(rows, limit=2, cursor=cursor)
        self.assertEqual(envelope["error_code"], "stale_cursor")
        self.assertIs(envelope["metadata"]["upstream_dispatch_occurred"], False)
        self.assertEqual(transport.tool_dispatch_count, 0)

    async def test_a_restart_key_refuses_the_cursor(self):
        rows = [dashboard(index) for index in range(5)]
        cursor = await self.first_cursor(rows)
        with patch.object(upstream_dashboard, "DASHBOARD_LIST_CURSORS", CursorCodec("list_dashboards")):
            await self.refused(
                rows, "invalid_cursor", "integrity_or_format_invalid",
                dispatched=False, limit=2, cursor=cursor)

    async def test_a_changed_dashboard_set_is_stale_after_the_read(self):
        rows = [dashboard(index) for index in range(5)]
        cursor = await self.first_cursor(rows)
        added = rows + [dashboard(9)]
        removed = rows[:-1]
        renamed = [dict(row) for row in rows]
        renamed[4]["url_path"] = "synthetic-board-0099"
        for name, changed in (("added", added), ("removed", removed), ("path renamed", renamed)):
            with self.subTest(case=name):
                envelope = await self.refused(
                    changed, "stale_cursor", "list_continuity_broken",
                    dispatched=True, limit=2, cursor=cursor)
                self.assertTrue(envelope["metadata"]["source_coverage"][0]["upstream_attempted"])

    async def test_a_signed_offset_past_the_end_refuses_after_the_read(self):
        rows = [dashboard(index) for index in range(3)]
        codec = upstream_dashboard.DASHBOARD_LIST_CURSORS
        digest = paging.set_digest(codec, sorted(row["url_path"] for row in rows))
        cursor = codec.encode(
            {"v": paging.CURSOR_VERSION, "q": codec.fingerprint({}), "o": 3, "s": digest})
        await self.refused(
            rows, "invalid_cursor", "integrity_or_format_invalid",
            dispatched=True, limit=2, cursor=cursor)

    async def test_a_refusal_names_no_dashboard(self):
        rows = [dashboard(index) for index in range(5)]
        cursor = await self.first_cursor(rows)
        envelope = await self.refused(
            rows[:-1], "stale_cursor", "list_continuity_broken",
            dispatched=True, limit=2, cursor=cursor)
        self.assertNotIn("synthetic-board", compact(envelope))
        self.assertNotIn("Synthetic ", compact(envelope))


class DashboardPageEvidenceTests(DashboardHarness):
    async def test_a_row_redaction_counts_only_on_its_own_page(self):
        rows = [dashboard(index) for index in range(3)]
        rows[1]["title"] = f"Synthetic {ACCESS_SECRET}"
        pages = await self.walk(rows, limit=1)
        self.assertEqual(len(pages), 3)
        redacted = ["redaction" in page["metadata"] for page in pages]
        self.assertEqual(redacted, [False, True, False])
        self.assertNotIn(ACCESS_SECRET, compact(pages))
        self.assertTrue(any("was redacted" in item for item in pages[1]["warnings"]))
        self.assertFalse(any("was redacted" in item for item in pages[0]["warnings"] + pages[2]["warnings"]))
        self.assertEqual(pages[2]["metadata"]["completeness"], "complete")

    async def test_a_deferred_row_redaction_waits_for_its_page(self):
        rows = [dashboard(index, pad=200) for index in range(12)]
        rows[11]["title"] = f"Synthetic {ACCESS_SECRET}"
        pages = await self.walk(rows, limit=200, size_limit=RESPONSE_ENVELOPE_RESERVE + 2000)
        self.assertGreater(len(pages), 2)
        redacted = ["redaction" in page["metadata"] for page in pages]
        self.assertEqual(redacted, [False] * (len(pages) - 1) + [True])

    async def test_upstream_warning_redactions_mark_every_page(self):
        rows = [dashboard(index) for index in range(3)]
        source = dict(payload(rows), warnings=[f"Synthetic note {ACCESS_SECRET}"])
        pages, cursor = [], ""
        while True:
            envelope, _ = await self.page(
                rows, transport=FakeTransport(payload=source), limit=2, cursor=cursor)
            pages.append(envelope)
            self.assertLess(len(pages), MAX_WALK_PAGES, "the walk did not end")
            if not envelope["data"]["has_more"]:
                break
            cursor = envelope["data"]["next_cursor"]
        self.assertEqual(len(pages), 2)
        for page in pages:
            self.assertIn("redaction", page["metadata"])
            self.assertEqual(page["metadata"]["completeness"], "partial")
            self.assertNotIn(ACCESS_SECRET, compact(page))

    async def test_malformed_items_mark_every_page(self):
        rows = [dashboard(index) for index in range(3)] + [{"url_path": "Not Canonical"}, "not a mapping"]
        pages = await self.walk(rows, limit=2)
        self.assertEqual(len(pages), 2)
        for page in pages:
            self.assertEqual(page["data"]["total"], 3)
            self.assertEqual(page["metadata"]["completeness"], "partial")
            self.assertIn("2 malformed dashboard metadata item(s) were omitted.", page["warnings"])

    async def test_a_collapsed_empty_list_is_partial(self):
        envelope, _ = await self.page([])
        self.assertEqual(envelope["data"]["total"], 0)
        self.assertEqual(envelope["metadata"]["completeness"], "partial")
        self.assertTrue(any("dashboard absence is unavailable" in item for item in envelope["warnings"]))

    async def test_the_collapsed_empty_warning_needs_an_empty_read(self):
        envelope, _ = await self.page([dashboard(0)])
        self.assertEqual(envelope["metadata"]["completeness"], "complete")
        self.assertFalse(any("dashboard absence" in item for item in envelope["warnings"]))


class PrereadUnchangedTests(unittest.IsolatedAsyncioTestCase):
    """The governed preread's provider method is byte-identical (HAMCP-528)."""

    async def asyncTearDown(self):
        UPSTREAM_DASHBOARD.configure(settings(""))

    def test_list_dashboards_source_is_byte_identical(self):
        path = BETA / "ha_mcp_engineering" / "providers" / "upstream_dashboard.py"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        provider = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "UpstreamDashboardProvider")
        method = next(
            node for node in provider.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "list_dashboards")
        segment = ast.get_source_segment(source, method)
        self.assertEqual(hashlib.sha256(segment.encode("utf-8")).hexdigest(), LIST_DASHBOARDS_SOURCE_SHA256)
        self.assertEqual(
            list(inspect.signature(UPSTREAM_DASHBOARD.list_dashboards).parameters),
            ["limit", "response_limit"])

    def test_the_preread_callers_still_call_list_dashboards(self):
        for relative in ("f3_dashboard/gateway.py", "dashboard_analysis/dependency_reader.py"):
            with self.subTest(module=relative):
                text = (BETA / "ha_mcp_engineering" / relative).read_text(encoding="utf-8")
                self.assertIn(".list_dashboards(", text)
                self.assertNotIn("list_dashboards_page", text)

    async def test_list_dashboards_keeps_its_unpaged_reply(self):
        rows = [dashboard(index) for index in (3, 1, 2)]
        UPSTREAM_DASHBOARD.configure(settings(), transport=FakeTransport(payload=payload(rows)))
        result = await UPSTREAM_DASHBOARD.list_dashboards(limit=2, response_limit=60_000)
        self.assertEqual(list(result.data), ["count", "dashboards", "truncated"])
        self.assertEqual(result.data["count"], 2)
        self.assertIs(result.data["truncated"], True)
        self.assertEqual(
            [row["url_path"] for row in result.data["dashboards"]],
            ["synthetic-board-0001", "synthetic-board-0002"])


class DashboardEnvelopeReserveTests(unittest.IsolatedAsyncioTestCase):
    REQUEST_ID = "req-" + "a" * 124

    async def asyncSetUp(self):
        METRICS.reset()
        telemetry, self.token = begin_request(self.REQUEST_ID)
        self.assertEqual(telemetry.request_id, self.REQUEST_ID)

    async def asyncTearDown(self):
        end_request(self.token)
        UPSTREAM_DASHBOARD.configure(settings(""))

    async def test_the_tool_envelope_never_trims_a_full_page(self):
        # The dashboard tools build their own envelope (Engineering-native,
        # not wrapped by the canonical dispatcher).
        rows = [dashboard(index, pad=240) for index in range(200)]
        UPSTREAM_DASHBOARD.configure(settings(), transport=FakeTransport(payload=payload(rows)))
        size_limit = dashboard_tools.SETTINGS.response_size_limit
        text = await dashboard_tools.list_dashboards(limit=200)
        self.assertLessEqual(len(text), size_limit)
        envelope = json.loads(text)
        self.assertIs(envelope["success"], True, envelope)
        self.assertEqual(envelope["request_id"], self.REQUEST_ID)
        self.assertNotIn("response_completeness", envelope)
        data = envelope["data"]
        self.assertEqual(data["page_limit_reason"], "response_size_limit")
        self.assertGreater(len(data["dashboards"]), 0)
        self.assertLessEqual(len(compact(data)), size_limit - RESPONSE_ENVELOPE_RESERVE)
        self.assertFalse(any("exceeded the size limit" in item for item in envelope["warnings"]))
        self.assertEqual(
            [row["url_path"] for row in data["dashboards"]],
            sorted(row["url_path"] for row in rows)[: len(data["dashboards"])])


if __name__ == "__main__":
    unittest.main()
