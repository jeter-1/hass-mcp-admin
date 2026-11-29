"""HAMCP-528: the PC-1 cursor of ``get_backup_inventory``.

The inventory pages its backup listing newest first. The cursor is checked
before the first read and the backup set after the reads; the summary,
schedule, failures and signals stay on the first page. Every fixture is
synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering import paging  # noqa: E402
from ha_mcp_engineering.backup_inventory import contracts as c  # noqa: E402
from ha_mcp_engineering.backup_inventory import service as service_module  # noqa: E402
from ha_mcp_engineering.backup_inventory.service import BACKUP_INVENTORY  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CURSOR_TTL_SECONDS, CursorCodec  # noqa: E402
from ha_mcp_engineering.request_context import end_request  # noqa: E402
from ha_mcp_engineering.tools import backup_inventory as public  # noqa: E402

from test_hamcp130_backup_inventory import (  # noqa: E402
    backup,
    healthy,
    key_bearing_info,
    key_unknown_configs,
    settings,
    setup,
)


PAGE_KEYS = ("backups", "returned", "total", "has_more", "next_cursor", "page_limit_reason")
# Every walk loop is bounded so a broken cursor fails the test instead of hanging it.
MAX_WALK_PAGES = 1000


def compact(value):
    return json.dumps(value, separators=(",", ":"), default=str)


def five():
    values = healthy()
    values["backup/info"]["backups"] = [backup(f"b{i}", i + 1) for i in range(5)]
    return values


class Harness(unittest.IsolatedAsyncioTestCase):
    async def inventory(self, values, limit=2, cursor=""):
        service, client, _core, telemetry, token = setup(values)
        try:
            report = await service.inventory(limit, cursor)
        finally:
            end_request(token)
        self.client, self.telemetry = client, telemetry
        return report

    async def refused(self, values, code, reason, *, reads, **arguments):
        service, client, _core, _telemetry, token = setup(values)
        try:
            with self.assertRaises(GovernanceError) as caught:
                await service.inventory(**arguments)
        finally:
            end_request(token)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.details["reason"], reason)
        self.assertEqual(len(client.calls), reads)
        return caught.exception


class BackupInventoryWalkTests(Harness):
    async def test_a_walk_lists_every_backup_once_newest_first(self):
        values = five()
        page = await self.inventory(values)
        self.assertEqual(page["summary"]["listed_count"], 2)
        self.assertEqual(page["summary"]["more_backups_not_listed"], 3)
        self.assertEqual(page["summary"]["backup_count"], 5)
        self.assertEqual(page["page_limit_reason"], "limit")
        listed, pages = [b["backup_id"] for b in page["backups"]], 1
        while page["has_more"]:
            self.assertLess(pages, MAX_WALK_PAGES, "the walk did not end")
            page = await self.inventory(values, cursor=page["next_cursor"])
            pages += 1
            self.assertEqual(len(self.client.calls), 2)
            # A continuation keeps the whole-read facts, not the summary.
            self.assertEqual(set(page), set(service_module.LATER_PAGE_KEYS) | set(PAGE_KEYS))
            listed.extend(b["backup_id"] for b in page["backups"])
        self.assertEqual(listed, ["b0", "b1", "b2", "b3", "b4"])
        self.assertIsNone(page["next_cursor"])
        self.assertIsNone(page["page_limit_reason"])
        self.assertEqual(page["total"], 5)

    async def test_the_first_page_keeps_the_report_key_order(self):
        report = await self.inventory(five())
        keys = list(report)
        at = keys.index("backups")
        self.assertEqual(tuple(keys[at:at + len(PAGE_KEYS)]), PAGE_KEYS)
        self.assertEqual(keys[at + len(PAGE_KEYS):], ["observed_at"])
        self.assertEqual(keys[:3], ["schema", "completeness", "omissions"])

    async def test_one_page_holds_everything_when_it_fits(self):
        report = await self.inventory(five(), limit=c.MAX_LIMIT)
        self.assertEqual((report["returned"], report["total"], report["has_more"]), (5, 5, False))
        self.assertIsNone(report["next_cursor"])
        self.assertEqual(report["summary"]["more_backups_not_listed"], 0)

    async def test_a_key_unknown_walk_pages_by_date(self):
        # Withheld-mode ids are per-response aliases; the set binds the date
        # as well, and the walk still reaches every backup.
        for label, config_value in key_unknown_configs():
            with self.subTest(config=label):
                values = {"backup/config/info": config_value, "backup/info": key_bearing_info()}
                whole = await self.inventory(values, limit=c.MAX_LIMIT)
                page = await self.inventory(values, limit=1)
                dates, pages = [b["date"] for b in page["backups"]], 1
                while page["has_more"]:
                    self.assertLess(pages, MAX_WALK_PAGES, "the walk did not end")
                    pages += 1
                    page = await self.inventory(values, limit=1, cursor=page["next_cursor"])
                    self.assertTrue(all(b["backup_id"].startswith("withheld#") for b in page["backups"]))
                    dates.extend(b["date"] for b in page["backups"])
                self.assertEqual(dates, [b["date"] for b in whole["backups"]])
                self.assertEqual(page["completeness"], "partial")

    async def test_telemetry_counts_the_whole_set(self):
        await self.inventory(five())
        self.assertEqual(self.telemetry.audit_context["backup_count"], 5)
        values = five()
        values["backup/info"] = HomeAssistantApiError("synthetic")
        await self.inventory(values)
        self.assertIsNone(self.telemetry.audit_context["backup_count"])


class BackupInventoryRefusalTests(Harness):
    async def first_cursor(self, values):
        return (await self.inventory(values))["next_cursor"]

    async def test_damaged_foreign_and_over_length_cursors_refuse_before_any_read(self):
        values = five()
        good = await self.first_cursor(values)
        body, signature = good.split(".")
        foreign = CursorCodec("list_dashboards").encode(
            {"v": paging.CURSOR_VERSION, "q": "0" * 32, "o": 2, "s": "0" * 32})
        for name, cursor in (
            ("bit flip", body[:-1] + ("A" if body[-1] != "A" else "B") + "." + signature),
            ("signature swap", body + "." + signature[::-1]),
            ("no separator", body + signature),
            ("foreign feature", foreign),
            ("garbage", "SyntheticBogusCursorText.SyntheticSignature"),
        ):
            with self.subTest(case=name):
                await self.refused(values, ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid",
                                   reads=0, limit=2, cursor=cursor)

    async def test_a_cursor_of_the_wrong_type_or_length_is_an_invalid_argument(self):
        for cursor in (None, 7, True, b"x", ["x"], {"x": 1}, "a" * (paging.MAX_CURSOR_CHARS + 1)):
            with self.subTest(cursor=type(cursor).__name__):
                service, client, _core, _telemetry, token = setup(five())
                try:
                    with self.assertRaises(ValueError):
                        await service.inventory(2, cursor)
                finally:
                    end_request(token)
                self.assertEqual(client.calls, [])

    async def test_an_expired_cursor_is_stale_before_any_read(self):
        values = five()
        cursor = await self.first_cursor(values)
        codec = c.BACKUP_INVENTORY_CURSORS
        later = codec._clock() + CURSOR_TTL_SECONDS + 5
        with patch.object(codec, "_clock", lambda: later):
            await self.refused(values, ErrorCode.STALE_CURSOR, "cursor_expired", reads=0, limit=2, cursor=cursor)

    async def test_a_restart_key_refuses_the_cursor(self):
        values = five()
        cursor = await self.first_cursor(values)
        with patch.object(c, "BACKUP_INVENTORY_CURSORS", CursorCodec("get_backup_inventory")):
            await self.refused(values, ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid",
                               reads=0, limit=2, cursor=cursor)

    async def test_a_changed_backup_set_is_stale_after_the_reads(self):
        values = five()
        cursor = await self.first_cursor(values)
        added = five()
        added["backup/info"]["backups"].append(backup("b9", 9))
        removed = five()
        removed["backup/info"]["backups"].pop()
        redated = five()
        redated["backup/info"]["backups"][4] = backup("b4", 7)
        unread = five()
        unread["backup/info"] = HomeAssistantApiError("synthetic")
        for name, changed in (("added", added), ("removed", removed), ("redated", redated),
                              ("info unreadable", unread)):
            with self.subTest(case=name):
                await self.refused(changed, ErrorCode.STALE_CURSOR, "list_continuity_broken",
                                   reads=2, limit=2, cursor=cursor)

    async def test_the_served_tool_refuses_without_reading(self):
        values = five()
        service, client, _core, _telemetry, token = setup(values)
        try:
            with patch.object(BACKUP_INVENTORY, "service", service), \
                    patch.object(public, "SETTINGS", settings()):
                rendered = json.loads(await public.get_backup_inventory(limit=2, cursor="Synthetic.Bogus"))
        finally:
            end_request(token)
        self.assertFalse(rendered["success"])
        self.assertEqual(rendered["error_code"], ErrorCode.INVALID_CURSOR.value)
        self.assertNotIn("Synthetic.Bogus", json.dumps(rendered))
        self.assertEqual(client.calls, [])


class BackupInventoryBudgetTests(Harness):
    async def test_a_row_too_large_for_any_page_is_an_omission(self):
        values = five()
        first = await self.inventory(values)
        rest = {key: value for key, value in first.items() if key not in PAGE_KEYS}
        row = len(compact(first["backups"][0]))
        # Room for an empty page but not for one row beside the report.
        slack = c.RESPONSE_BUDGET - len(compact(rest)) - row
        with patch.object(service_module, "PAGE_SLACK_CHARS", slack):
            report = await self.inventory(values)
        self.assertEqual(report["backups"], [])
        self.assertEqual(report["omitted_ids"], ["b0", "b1"])
        self.assertEqual(report["omitted_oversized"], 2)
        self.assertTrue(report["has_more"])
        reasons = {o["reason"]: o["count"] for o in report["omissions"]}
        self.assertEqual(reasons["backups_not_listed_response_bytes"], len(report["omitted_ids"]))
        self.assertEqual(report["completeness"], "partial")

    async def test_no_room_for_a_page_lists_none_and_says_so(self):
        def no_room(*_args, **_kwargs):
            raise paging.page_exceeds_limit("get_backup_inventory")

        with patch.object(service_module.paging, "fill_page", no_room):
            report = await self.inventory(five())
        self.assertEqual((report["backups"], report["returned"], report["has_more"]), ([], 0, False))
        self.assertIsNone(report["next_cursor"])
        reasons = {o["reason"]: o["count"] for o in report["omissions"]}
        self.assertEqual(reasons["backups_not_listed_response_bytes"], 2)
        self.assertEqual(report["summary"]["listed_count"], 0)
        self.assertEqual(report["summary"]["more_backups_not_listed"], 5)
        self.assertEqual(report["completeness"], "partial")

    async def test_another_paging_refusal_is_not_swallowed(self):
        def refuse(*_args, **_kwargs):
            raise GovernanceError(ErrorCode.INVALID_CURSOR, details={"reason": "synthetic"})

        with patch.object(service_module.paging, "fill_page", refuse):
            service, _client, _core, _telemetry, token = setup(five())
            try:
                with self.assertRaises(GovernanceError):
                    await service.inventory(2)
            finally:
                end_request(token)


if __name__ == "__main__":
    unittest.main()
