"""HAMCP-893: a full health reply that is cut names the read for its largest part.

``governance.operational_administration`` was left out of an oversized full
answer with an empty ``retrieval``, so nobody could get it. The section now has
a read of its own, and the cut reply names it. Synthetic data only.
"""

from __future__ import annotations

import copy
import inspect
import json
from pathlib import Path
import sys
import typing
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.health import HEALTH_SECTIONS, health_section  # noqa: E402
from ha_mcp_engineering.models import responses  # noqa: E402
from ha_mcp_engineering.models.responses import dump_json_with_truncation, earlier_marker  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

SECTION = "operational_administration"
READ = {"tool": "get_server_health", "arguments": {"detail": SECTION}}
LIMIT = compatibility.SETTINGS.response_size_limit
NOTE = "no separate health read"
CUT_NOTE = "no other read returns"


def section(chars):
    """A made-up section of about ``chars`` characters in many small operations."""
    entry = {"tasks": 1, "outcomes": {"succeeded": 1, "failed": 0}, "text": "o" * 60}
    count = max(1, chars // (len(json.dumps(entry)) + 20))
    return {"enabled": True, "operations": {f"operation_{i:04d}": dict(entry) for i in range(count)}}


def snapshot(section_chars=LIMIT * 2 // 3, other_chars=LIMIT // 2):
    return {
        "server": {"name": "synthetic"},
        "diagnostics": {"blob": "d" * other_chars},
        "governance": {"enabled": True, "status": "ready", SECTION: section(section_chars)},
    }


def envelope(data, **extra):
    return {"operation": "get_server_health", "success": True, "data": data,
            "warnings": [], "metadata": {}, "request_id": "r1", **extra}


def bound(value, limit=8_000):
    rendered, truncated = dump_json_with_truncation(value, limit)
    assert truncated and len(rendered) <= limit
    return json.loads(rendered)


def entries(reply):
    return reply["response_completeness"]["retrieval"]


class HealthRead(unittest.IsolatedAsyncioTestCase):
    async def read(self, source, **arguments):
        async def fake(*_, **__):
            return copy.deepcopy(source)

        with patch.object(compatibility.HEALTH, "async_snapshot", fake):
            text = await compatibility.get_server_health(check_ha=False, **arguments)
        self.assertLessEqual(len(text), LIMIT)
        return json.loads(text)


class SectionReadTests(HealthRead):
    async def test_the_named_read_returns_the_section_that_was_left_out(self):
        source = snapshot()
        full = await self.read(source)
        self.assertNotIn("operations", full["data"]["governance"].get(SECTION, {}))
        self.assertEqual(entries(full), [READ])
        self.assertIn(NOTE, full["response_completeness"]["retrieval_note"])
        self.assertTrue(full["response_completeness"]["omitted_paths"])

        followed = await self.read(source, **entries(full)[0]["arguments"])
        self.assertTrue(followed["success"])
        self.assertNotIn("response_completeness", followed)
        data = followed["data"]
        self.assertEqual(data["governance"][SECTION], source["governance"][SECTION])
        self.assertEqual((data["section"], data["available"], data["full_detail_available"]),
                         (SECTION, True, True))
        self.assertEqual(data["governance"]["status"], "ready")
        self.assertEqual(set(data), {"section", "available", "governance", "full_detail_available"})
        self.assertNotIn("enabled", data["governance"])

    async def test_a_section_that_was_not_left_out_is_not_named(self):
        source = snapshot(section_chars=300, other_chars=LIMIT * 2)
        full = await self.read(source)
        self.assertEqual(full["data"]["governance"][SECTION], source["governance"][SECTION])
        self.assertEqual(entries(full), [])
        self.assertIn(NOTE, full["response_completeness"]["retrieval_note"])

    async def test_a_reply_that_fits_is_unchanged(self):
        reply = await self.read(snapshot(section_chars=300, other_chars=10))
        self.assertNotIn("response_completeness", reply)
        self.assertNotIn("section", reply["data"])

    async def test_a_section_too_large_by_itself_says_so_and_names_no_read(self):
        reply = await self.read(snapshot(section_chars=LIMIT * 2), detail=SECTION)
        marker = reply["response_completeness"]
        self.assertIs(marker["truncated"], True)
        self.assertEqual(marker["retrieval"], [])
        self.assertIn(CUT_NOTE, marker["retrieval_note"])
        self.assertTrue(marker["omitted_paths"])

    async def test_a_section_that_is_missing_is_reported_as_not_available(self):
        for governance in ({"status": "disabled"}, None):
            with self.subTest(governance=governance):
                source = {"server": {"name": "synthetic"}}
                if governance is not None:
                    source["governance"] = governance
                reply = await self.read(source, detail=SECTION)
                self.assertTrue(reply["success"])
                self.assertIs(reply["data"]["available"], False)

    async def test_a_pending_governance_keeps_its_reason(self):
        governance = {"status": "pending", "pending_reason": "synthetic", "pending_fields": [SECTION],
                      "f3": {"x": 1}}
        reply = await self.read({"governance": governance}, detail=SECTION)
        self.assertIs(reply["data"]["available"], False)
        self.assertEqual(reply["data"]["governance"],
                         {key: governance[key] for key in ("status", "pending_reason", "pending_fields")})

    async def test_a_name_that_is_not_a_section_is_refused_before_any_read(self):
        for detail in ("governance", SECTION.upper(), SECTION + " ", "f3", [SECTION]):
            with self.subTest(detail=detail), \
                    patch.object(compatibility.HEALTH, "async_snapshot", new=AsyncMock()) as read:
                reply = json.loads(await compatibility.get_server_health(check_ha=False, detail=detail))
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], "invalid_request")
                read.assert_not_called()

    def test_every_section_has_an_input_value_and_a_retrieval_entry(self):
        handler = inspect.unwrap(compatibility.get_server_health)
        accepted = set(typing.get_args(typing.get_type_hints(handler)["detail"]))
        self.assertEqual(accepted, {"full", "compact", *HEALTH_SECTIONS})
        for name in HEALTH_SECTIONS:
            source = {"filler": "f" * 5_000, "governance": {name: section(7_000)}}
            self.assertEqual(entries(bound(envelope(source))),
                             [{"tool": "get_server_health", "arguments": {"detail": name}}])
            self.assertIs(health_section(source, name)["available"], True)


class NamedReadTests(unittest.TestCase):
    """The shared bound: when the entry is there, and when it is not."""

    def test_a_cut_inside_the_section_names_the_read_once(self):
        governance = {"enabled": True, SECTION: {"kept": 1, "blob_a": "a" * 5_000, "blob_b": "b" * 5_000}}
        reply = bound(envelope({"governance": governance}), 4_000)
        self.assertIn(SECTION, reply["data"]["governance"])
        self.assertEqual(reply["response_completeness"]["omitted_path_count"], 2)
        self.assertEqual(entries(reply), [READ])

    def test_a_cut_above_the_section_names_the_read(self):
        many = {f"part_{index:03d}": "p" * 90 for index in range(200)}
        reply = bound(envelope({"small": 1, "other": "o" * 20_000,
                                "governance": {**many, SECTION: {"a": 1}}}), 4_000)
        self.assertIn("/data/governance", reply["response_completeness"]["omitted_paths"])
        self.assertNotIn("governance", reply["data"])
        self.assertEqual(entries(reply), [READ])

    def test_a_second_bound_keeps_one_entry(self):
        first = bound(envelope({"first": "f" * 9_000, "second": "s" * 3_000,
                                "governance": {SECTION: section(8_000)}}), 8_000)
        self.assertEqual(entries(first), [READ])
        self.assertIn("second", first["data"])
        self.assertIsNotNone(earlier_marker(first))
        self.assertEqual(entries(bound(first, 3_000)), [READ])

    def test_a_second_cut_inside_the_section_does_not_name_it_twice(self):
        parts = {f"blob_{index}": str(index) * 3_000 for index in range(4)}
        first = bound(envelope({"governance": {"enabled": True, SECTION: parts}}), 8_000)
        self.assertIn(SECTION, first["data"]["governance"])
        self.assertEqual(entries(first), [READ])
        self.assertEqual(entries(bound(first, 3_000)), [READ])

    def test_the_reply_is_as_full_as_its_limit_allows(self):
        # The entry is counted against the limit, so it never passes it.
        for limit in range(2_000, 2_400):
            bound(envelope({f"k{index:02d}": "v" * 30 for index in range(40)}
                           | {"governance": {SECTION: section(1_500)}}), limit)

    def test_only_a_successful_full_health_reply_names_it(self):
        big = {"filler": "f" * 9_000, "governance": {SECTION: section(9_000)}}
        failure = {"operation": "get_server_health", "success": False, "error_code": "provider_error",
                   "details": big, "request_id": "r1"}
        for name, value in {
            "another tool": envelope(big, operation="get_history"),
            "a bare value": {"data": big},
            "a failure": failure,
            "a failure that holds data": envelope(big, success=False),
        }.items():
            with self.subTest(name):
                marker = bound(value)["response_completeness"]
                self.assertEqual(marker["retrieval"], [])
                self.assertNotIn("retrieval_note", marker)

    def test_a_section_the_answer_never_had_is_not_named(self):
        many = {f"part_{index:03d}": "p" * 90 for index in range(200)}
        reply = bound(envelope({"small": 1, "other": "o" * 20_000, "governance": many}), 4_000)
        self.assertNotIn("governance", reply["data"])
        self.assertEqual(entries(reply), [])
        self.assertIn(NOTE, reply["response_completeness"]["retrieval_note"])

    def test_two_sections_are_both_counted_against_the_limit(self):
        other = {"tool": "get_server_health", "arguments": {"detail": "synthetic_section"}}
        reads = responses._SECTION_READS["get_server_health"]
        with patch.dict(reads, {("data", "governance", "synthetic_section"): other}):
            for limit in range(2_000, 2_400):
                reply = bound(envelope(
                    {f"k{index:02d}": "v" * 30 for index in range(40)}
                    | {"governance": {SECTION: section(1_500), "synthetic_section": section(1_500)}}), limit)
            self.assertCountEqual(entries(reply), [READ, other])

    def test_an_entry_that_is_no_section_read_is_not_carried_over(self):
        first = bound(envelope({"first": "f" * 9_000, "second": "s" * 3_000,
                                "governance": {SECTION: section(8_000)}}), 8_000)
        first["response_completeness"]["retrieval"].append({"tool": "made_up_tool", "arguments": {}})
        self.assertIsNotNone(earlier_marker(first))
        self.assertEqual(entries(bound(first, 3_000)), [READ])

    def test_a_note_that_is_not_text_makes_the_marker_foreign(self):
        first = bound(envelope({"filler": "f" * 9_000, "governance": {SECTION: section(9_000)}}))
        self.assertIsNotNone(earlier_marker(first))
        first["response_completeness"]["retrieval_note"] = 1
        self.assertIsNone(earlier_marker(first))


if __name__ == "__main__":
    unittest.main()
