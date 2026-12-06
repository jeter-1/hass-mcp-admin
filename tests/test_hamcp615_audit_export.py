"""HAMCP-615: get_audit_log export=true reads the whole log as one checksummed export.

An export is one id whose pages chain by cursor. Each page's trailer carries
the sha256 of that page's rows; the last page adds the record count and the
sha256 over every page's rows in order. These tests prove the chain and both
digests end to end, the totals for omitted and undecodable rows, that a page is
taken once and in order, that an unknown or expired export is a stale cursor,
that the live exports are bounded, that a cursor of one mode is refused in the
other, that a refusal registers nothing, and that every call without
``export`` is exactly what it was.
"""

from __future__ import annotations

import base64
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import tests.test_beta_v2  # noqa: F401  (puts the Engineering package on sys.path)
from tests.support.audit_pages import AUDIT_EMPTY_MESSAGES, split_audit_page

from ha_mcp_engineering.errors import ErrorCode
from ha_mcp_engineering.tools import compatibility


def _record(index: int, event: str = "tool_call", pad: int = 0) -> dict:
    return {
        "event": event,
        "tool_name": f"tool_{index}",
        "result_status": "success",
        "timestamp": f"2026-12-05T10:{index // 60:02d}:{index % 60:02d}Z",
        "parameters": {"marker": "hamcp615-record-content-marker", "pad": "x" * pad},
    }


def _write(path: Path, records, mode: str = "w") -> None:
    with path.open(mode, encoding="utf-8") as stream:
        stream.writelines(json.dumps(record, sort_keys=True) + "\n" for record in records)


def _rows(body: str) -> bytes:
    """The bytes a page's digest covers: its rows, never a message or trailer."""

    return b"" if body in AUDIT_EMPTY_MESSAGES else (body + "\n").encode("utf-8")


class _ExportCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "audit.jsonl"
        environment = patch.dict(os.environ, {"AUDIT_PATH": str(self.path)})
        environment.start()
        self.addCleanup(environment.stop)
        compatibility._AUDIT_EXPORTS.clear()
        self.addCleanup(compatibility._AUDIT_EXPORTS.clear)

    def limit(self, response_size_limit: int) -> None:
        limited = patch.object(
            compatibility,
            "SETTINGS",
            replace(compatibility.SETTINGS, response_size_limit=response_size_limit),
        )
        limited.start()
        self.addCleanup(limited.stop)

    async def page(self, **arguments) -> tuple[str, dict, str]:
        rendered = await compatibility.get_audit_log(export=True, **arguments)
        body, trailer = split_audit_page(rendered)
        return rendered, trailer, body

    async def walk(self, **arguments) -> list[tuple[str, dict, str]]:
        pages = []
        cursor = ""
        while True:
            rendered, trailer, body = await self.page(cursor=cursor, **arguments)
            pages.append((rendered, trailer, body))
            cursor = trailer["next_cursor"]
            if cursor is None:
                return pages
            self.assertLess(len(pages), 500)

    async def refusal(self, **arguments) -> dict:
        failure = json.loads(await compatibility.get_audit_log(**arguments))
        self.assertIs(failure["success"], False)
        return failure


class ExportChainTests(_ExportCase):
    async def test_a_single_page_export_carries_its_id_digest_count_and_whole_digest(self):
        _write(self.path, [_record(index) for index in range(5)])
        rendered, trailer, body = await self.page()
        export = trailer["export"]
        self.assertTrue(trailer["complete"])
        self.assertRegex(export["id"], r"^[0-9a-f]{16}$")
        self.assertEqual(export["page"], 1)
        digest = hashlib.sha256(_rows(body)).hexdigest()
        self.assertEqual(export["page_sha256"], digest)
        self.assertEqual(export["export_sha256"], digest)
        self.assertEqual(export["records_total"], 5)
        self.assertNotIn("omitted_oversized_total", export)
        self.assertNotIn("skipped_undecodable_total", export)
        self.assertEqual(compatibility._AUDIT_EXPORTS, {})

    async def test_a_many_page_export_chains_by_cursor_and_verifies_end_to_end(self):
        records = [_record(index, pad=300) for index in range(60)]
        _write(self.path, records)
        self.limit(4096)
        pages = await self.walk(lines=500)
        self.assertGreater(len(pages), 3)
        ids = {trailer["export"]["id"] for _, trailer, _ in pages}
        self.assertEqual(len(ids), 1)
        self.assertEqual(
            [trailer["export"]["page"] for _, trailer, _ in pages], list(range(1, len(pages) + 1))
        )
        whole = hashlib.sha256()
        seen: list[dict] = []
        pages_rows: list[list[dict]] = []
        for rendered, trailer, body in pages:
            self.assertLessEqual(len(rendered.encode("utf-8")), 4096)
            export = trailer["export"]
            self.assertEqual(export["page_sha256"], hashlib.sha256(_rows(body)).hexdigest())
            whole.update(_rows(body))
            final = trailer["next_cursor"] is None
            self.assertEqual("export_sha256" in export, final)
            self.assertEqual("records_total" in export, final)
            page_rows = [json.loads(line) for line in body.splitlines() if line.strip().startswith("{")]
            pages_rows.append(page_rows)
            seen.extend(page_rows)
        last = pages[-1][1]["export"]
        self.assertEqual(last["export_sha256"], whole.hexdigest())
        self.assertEqual(last["records_total"], 60)
        # Every record once; pages run newest to oldest, each page's rows in
        # file order (as a page without export).
        self.assertEqual(sorted(seen, key=lambda row: row["timestamp"]), records)
        stamps = [[row["timestamp"] for row in page] for page in pages_rows]
        self.assertEqual(stamps, sorted(stamps, reverse=True))
        for page_stamps in stamps:
            self.assertEqual(page_stamps, sorted(page_stamps))
        self.assertEqual(compatibility._AUDIT_EXPORTS, {})

    async def test_the_event_filter_counts_and_digests_only_the_matching_rows(self):
        records = [_record(index, "auth_failure" if index % 3 == 0 else "tool_call") for index in range(12)]
        _write(self.path, records)
        pages = await self.walk(event="auth_failure")
        final = pages[-1][1]["export"]
        self.assertEqual(final["records_total"], 4)
        self.assertEqual(
            final["export_sha256"],
            hashlib.sha256(b"".join(_rows(body) for _, _, body in pages)).hexdigest(),
        )

    async def test_an_export_reads_through_the_rotated_file_and_discloses_retention(self):
        _write(self.path, [_record(index) for index in range(3)])
        self.path.replace(self.path.with_name("audit.jsonl.1"))
        _write(self.path, [_record(index) for index in range(3, 8)])
        pages = await self.walk(lines=2)
        last = pages[-1][1]
        self.assertEqual(last["export"]["records_total"], 8)
        self.assertEqual(last["retention"], "older_generations_deleted")
        self.assertEqual(
            last["export"]["export_sha256"],
            hashlib.sha256(b"".join(_rows(body) for _, _, body in pages)).hexdigest(),
        )

    async def test_a_missing_or_empty_log_is_a_complete_export_of_nothing(self):
        rendered, trailer, body = await self.page()
        self.assertEqual(body, "No audit log yet.")
        export = trailer["export"]
        self.assertEqual(export["records_total"], 0)
        self.assertEqual(export["export_sha256"], hashlib.sha256(b"").hexdigest())
        self.assertEqual(export["page_sha256"], hashlib.sha256(b"").hexdigest())
        _write(self.path, [_record(1)])
        rendered, trailer, body = await self.page(event="rate_limited")
        self.assertEqual(body, "No matching entries.")
        self.assertEqual(trailer["export"]["records_total"], 0)

    async def test_omitted_oversized_and_undecodable_rows_are_totalled_on_the_last_page(self):
        self.limit(2048)
        records = [_record(index) for index in range(6)]
        _write(self.path, records[:2])
        with self.path.open("ab") as stream:
            stream.write(b"\xff\xfe not utf8\n")
        _write(self.path, [_record(99, pad=6000)], "a")
        _write(self.path, records[2:], "a")
        pages = await self.walk(lines=500)
        export = pages[-1][1]["export"]
        self.assertEqual(export["records_total"], 6)
        self.assertEqual(export["omitted_oversized_total"], 1)
        self.assertEqual(export["skipped_undecodable_total"], 1)
        for _, trailer, _ in pages[:-1]:
            self.assertNotIn("omitted_oversized_total", trailer["export"])
            self.assertNotIn("skipped_undecodable_total", trailer["export"])
        # The totals agree with the per-page counts.
        self.assertEqual(
            sum(trailer.get("omitted_oversized", 0) for _, trailer, _ in pages), 1
        )
        self.assertEqual(
            sum(trailer.get("skipped_undecodable", 0) for _, trailer, _ in pages), 1
        )


class ExportStateTests(_ExportCase):
    async def start(self, count: int = 40) -> str:
        _write(self.path, [_record(index, pad=300) for index in range(count)])
        self.limit(4096)
        _, trailer, _ = await self.page(lines=500)
        self.assertIsNotNone(trailer["next_cursor"])
        return trailer["next_cursor"]

    async def test_a_page_is_taken_once_and_in_order(self):
        first = await self.start()
        _, second, _ = await self.page(cursor=first, lines=500)
        again = await self.refusal(export=True, cursor=first, lines=500)
        self.assertEqual(again["error_code"], ErrorCode.STALE_CURSOR.value)
        self.assertEqual(again["details"], {"field": "cursor", "reason": "export_page_out_of_order"})
        # The refusal changed nothing: the next page still follows.
        _, third, _ = await self.page(cursor=second["next_cursor"], lines=500)
        self.assertEqual(third["export"]["page"], 3)

    async def test_a_lost_export_is_a_stale_cursor_never_a_silent_restart(self):
        cursor = await self.start()
        compatibility._AUDIT_EXPORTS.clear()
        failure = await self.refusal(export=True, cursor=cursor, lines=500)
        self.assertEqual(failure["error_code"], ErrorCode.STALE_CURSOR.value)
        self.assertEqual(failure["details"], {"field": "cursor", "reason": "export_expired"})
        self.assertEqual(compatibility._AUDIT_EXPORTS, {})

    async def test_an_export_idle_past_its_lifetime_expires(self):
        cursor = await self.start()
        (state,) = compatibility._AUDIT_EXPORTS.values()
        state.expires = 0.0
        failure = await self.refusal(export=True, cursor=cursor, lines=500)
        self.assertEqual(failure["details"]["reason"], "export_expired")
        self.assertEqual(compatibility._AUDIT_EXPORTS, {})

    async def test_each_page_extends_the_lifetime(self):
        cursor = await self.start()
        (state,) = compatibility._AUDIT_EXPORTS.values()
        state.expires = 1.0
        with patch.object(compatibility.time, "monotonic", return_value=0.5):
            _, trailer, _ = await self.page(cursor=cursor, lines=500)
        (state,) = compatibility._AUDIT_EXPORTS.values()
        self.assertEqual(state.expires, 0.5 + compatibility.AUDIT_EXPORT_TTL_SECONDS)
        self.assertIsNotNone(trailer["next_cursor"])

    async def test_live_exports_are_bounded_and_the_oldest_is_dropped(self):
        _write(self.path, [_record(index, pad=300) for index in range(40)])
        self.limit(4096)
        cursors = []
        for _ in range(compatibility.AUDIT_EXPORT_MAX_LIVE + 3):
            _, trailer, _ = await self.page(lines=500)
            cursors.append(trailer["next_cursor"])
        self.assertEqual(len(compatibility._AUDIT_EXPORTS), compatibility.AUDIT_EXPORT_MAX_LIVE)
        failure = await self.refusal(export=True, cursor=cursors[0], lines=500)
        self.assertEqual(failure["details"]["reason"], "export_expired")
        _, trailer, _ = await self.page(cursor=cursors[-1], lines=500)
        self.assertEqual(trailer["export"]["page"], 2)

    async def test_state_holds_counts_and_a_digest_never_record_content(self):
        await self.start()
        (state,) = compatibility._AUDIT_EXPORTS.values()
        self.assertEqual(
            set(vars(state)),
            {"export_id", "digest", "records", "oversized", "undecodable", "next_page", "expires"},
        )
        self.assertNotIn("hamcp615-record-content-marker", repr(vars(state)))

    async def test_a_forged_or_edited_export_cursor_is_invalid(self):
        cursor = await self.start()
        payload, signature = cursor.split(".")
        value = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        self.assertEqual(set(value) - {"v", "file", "event", "before", "prefix"}, {"export", "page"})
        value["page"] = 1
        forged = (
            base64.urlsafe_b64encode(
                json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
            ).decode().rstrip("=")
            + "." + signature
        )
        failure = await self.refusal(export=True, cursor=forged)
        self.assertEqual(failure["error_code"], ErrorCode.INVALID_CURSOR.value)

    async def test_a_signed_export_cursor_with_bad_export_fields_is_invalid(self):
        for export, page in (("", 2), ("abc", 1), ("abc", 0), ("abc", True), (7, 2)):
            cursor = compatibility._encode_audit_cursor(
                file="x", event=compatibility._audit_digest(""), before=0, prefix="p"
            )
            payload = json.loads(
                base64.urlsafe_b64decode(cursor.split(".")[0] + "==")
            )
            payload.update(export=export, page=page)
            body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            import hmac

            signature = hmac.new(compatibility._AUDIT_CURSOR_KEY, body, hashlib.sha256).digest()
            forged = (
                base64.urlsafe_b64encode(body).decode().rstrip("=")
                + "." + base64.urlsafe_b64encode(signature).decode().rstrip("=")
            )
            with self.subTest(export=export, page=page):
                failure = await self.refusal(export=True, cursor=forged)
                self.assertEqual(failure["error_code"], ErrorCode.INVALID_CURSOR.value)


def _resign(cursor: str, **changes) -> str:
    """The export cursor with fields changed and, optionally, re-signed."""

    payload, _, signature = cursor.partition(".")
    value = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    value.update(changes)
    body = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(body).decode().rstrip("=") + "." + signature


class ExportOwnerBoundsTests(_ExportCase):
    """HAMCP615-R1-1..R1-5: the properties the owner fixed, pinned to their literals."""

    async def start(self, count: int = 40) -> str:
        _write(self.path, [_record(index, pad=300) for index in range(count)])
        self.limit(4096)
        _, trailer, _ = await self.page(lines=500)
        self.assertIsNotNone(trailer["next_cursor"])
        return trailer["next_cursor"]

    def test_the_owner_bounds_are_eight_live_exports_and_900_seconds(self):
        self.assertEqual(compatibility.AUDIT_EXPORT_MAX_LIVE, 8)
        self.assertEqual(compatibility.AUDIT_EXPORT_TTL_SECONDS, 900.0)

    async def test_a_tampered_live_export_cursor_is_invalid_and_the_real_one_still_works_once(self):
        first = await self.start()
        _, page_two, _ = await self.page(cursor=first, lines=500)
        live = page_two["next_cursor"]
        (state,) = compatibility._AUDIT_EXPORTS.values()
        expected = state.next_page
        self.assertEqual(expected, 3)
        payload, _, signature = live.partition(".")
        flipped = payload + "." + signature[:-1] + ("A" if signature[-1] != "A" else "B")
        # The first page's cursor (a consumed offset) with the live page number
        # and no new signature: only the signature check can refuse it.
        replay = _resign(first, page=expected)
        self.assertEqual(
            json.loads(base64.urlsafe_b64decode(replay.split(".")[0] + "==="))["page"], expected
        )
        for name, forged in (("signature flip", flipped), ("page bump without re-signing", replay)):
            with self.subTest(name):
                failure = await self.refusal(export=True, cursor=forged, lines=500)
                self.assertEqual(failure["error_code"], ErrorCode.INVALID_CURSOR.value)
                self.assertEqual(
                    failure["details"], {"field": "cursor", "reason": "integrity_or_format_invalid"}
                )
                (state,) = compatibility._AUDIT_EXPORTS.values()
                self.assertEqual(state.next_page, expected)
        _, third, _ = await self.page(cursor=live, lines=500)
        self.assertEqual(third["export"]["page"], expected)
        again = await self.refusal(export=True, cursor=live, lines=500)
        self.assertEqual(again["details"]["reason"], "export_page_out_of_order")

    async def test_an_export_cursor_from_before_a_restart_is_invalid_not_expired(self):
        cursor = await self.start()
        with patch.object(compatibility, "_AUDIT_CURSOR_KEY", b"\x01" * 32):
            failure = await self.refusal(export=True, cursor=cursor, lines=500)
        self.assertEqual(failure["error_code"], ErrorCode.INVALID_CURSOR.value)
        self.assertEqual(
            failure["details"], {"field": "cursor", "reason": "integrity_or_format_invalid"}
        )

    async def test_a_walk_writes_no_file_and_changes_no_byte_of_the_log(self):
        _write(self.path, [_record(index, pad=300) for index in range(60)])
        self.limit(4096)

        def snapshot() -> dict:
            return {
                entry.name: entry.read_bytes() for entry in sorted(self.path.parent.iterdir())
            }

        before = snapshot()
        self.assertEqual(set(before), {"audit.jsonl"})
        pages = await self.walk(lines=500)
        self.assertGreater(len(pages), 3)
        self.assertEqual(snapshot(), before)

    async def test_a_row_that_fits_only_the_ordinary_trailer_is_omitted_and_counted(self):
        _write(self.path, [_record(1, pad=3800)])

        async def ordinary(limit: int) -> dict:
            self.limit(limit)
            return split_audit_page(await compatibility.get_audit_log(lines=500))[1]

        async def exported(limit: int) -> tuple[str, dict]:
            self.limit(limit)
            rendered, trailer, _ = await self.page(lines=500)
            return rendered, trailer

        async def smallest(returns) -> int:
            low, high = 2048, 30000
            self.assertTrue(await returns(high))
            while low < high:
                mid = (low + high) // 2
                low, high = (low, mid) if await returns(mid) else (mid + 1, high)
            return low

        async def ordinary_returns(limit: int) -> bool:
            return (await ordinary(limit))["returned"] == 1

        async def export_returns(limit: int) -> bool:
            return (await exported(limit))[1]["returned"] == 1

        ordinary_floor = await smallest(ordinary_returns)
        export_floor = await smallest(export_returns)
        self.assertGreater(export_floor, ordinary_floor)
        limit = export_floor - 1
        self.assertEqual((await ordinary(limit))["returned"], 1)
        rendered, trailer = await exported(limit)
        self.assertEqual(trailer["returned"], 0)
        self.assertEqual(trailer["omitted_oversized"], 1)
        self.assertEqual(trailer["export"]["omitted_oversized_total"], 1)
        self.assertEqual(trailer["export"]["records_total"], 0)
        self.assertLessEqual(len(rendered.encode("utf-8")), limit)


class ExportRequestTests(_ExportCase):
    async def test_a_cursor_of_one_mode_is_stale_in_the_other(self):
        _write(self.path, [_record(index, pad=300) for index in range(40)])
        self.limit(4096)
        _, export_page, _ = await self.page(lines=500)
        plain = split_audit_page(await compatibility.get_audit_log(lines=500))[1]
        for kwargs in (
            {"cursor": export_page["next_cursor"]},
            {"export": True, "cursor": plain["next_cursor"]},
        ):
            with self.subTest(mode=sorted(kwargs)):
                failure = await self.refusal(lines=500, **kwargs)
                self.assertEqual(failure["error_code"], ErrorCode.STALE_CURSOR.value)
                self.assertEqual(failure["details"], {"field": "cursor", "reason": "query_changed"})
        self.assertEqual(len(compatibility._AUDIT_EXPORTS), 1)

    async def test_an_export_cursor_for_another_event_filter_is_stale(self):
        _write(self.path, [_record(index, pad=300) for index in range(40)])
        self.limit(4096)
        _, trailer, _ = await self.page(lines=500)
        failure = await self.refusal(export=True, event="auth_failure", cursor=trailer["next_cursor"])
        self.assertEqual(failure["details"]["reason"], "query_changed")

    async def test_export_with_summary_is_refused_before_any_read(self):
        failure = await self.refusal(export=True, summary=True)
        self.assertEqual(failure["error_code"], ErrorCode.VALIDATION_FAILURE.value)
        self.assertEqual(failure["details"], {"field": "export", "reason": "not_allowed_with_summary"})
        self.assertEqual(compatibility._AUDIT_EXPORTS, {})

    async def test_a_non_boolean_export_is_refused_and_registers_nothing(self):
        _write(self.path, [_record(1)])
        for value in ("yes", 1, 0, None, [], {}, "true"):
            with self.subTest(value=value):
                failure = await self.refusal(export=value)
                self.assertEqual(failure["error_code"], ErrorCode.VALIDATION_FAILURE.value)
                self.assertEqual(failure["details"], {"field": "export", "reason": "not_a_boolean"})
        self.assertEqual(compatibility._AUDIT_EXPORTS, {})

    async def test_the_schema_declares_export_as_a_boolean_defaulting_to_false(self):
        schema = compatibility.mcp._tool_manager.get_tool("get_audit_log").parameters
        self.assertEqual(schema["properties"]["export"], {"default": False, "title": "Export", "type": "boolean"})
        self.assertNotIn("export", schema.get("required", []))


class ExportDoesNotChangeOtherCallsTests(_ExportCase):
    async def test_a_page_without_export_has_no_export_trailer_cursor_field_or_state(self):
        _write(self.path, [_record(index, pad=300) for index in range(40)])
        self.limit(4096)
        rendered = await compatibility.get_audit_log(lines=500)
        _, trailer = split_audit_page(rendered)
        self.assertNotIn("export", trailer)
        self.assertEqual(
            set(compatibility._decode_audit_cursor(trailer["next_cursor"])),
            {"v", "file", "event", "before", "prefix", "export", "page"},
        )
        payload = trailer["next_cursor"].split(".")[0]
        raw = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        self.assertEqual(set(raw), {"v", "file", "event", "before", "prefix"})
        self.assertEqual(compatibility._AUDIT_EXPORTS, {})

    async def test_an_explicit_false_is_the_default_page(self):
        _write(self.path, [_record(index) for index in range(6)])
        self.assertEqual(
            await compatibility.get_audit_log(export=False),
            await compatibility.get_audit_log(),
        )

    async def test_the_export_rows_are_the_rows_of_the_default_walk(self):
        _write(self.path, [_record(index, pad=200) for index in range(30)])
        self.limit(4096)

        async def rows(**extra) -> bytes:
            cursor, out = "", b""
            while True:
                rendered = await compatibility.get_audit_log(cursor=cursor, lines=500, **extra)
                body, trailer = split_audit_page(rendered)
                out += _rows(body)
                cursor = trailer["next_cursor"]
                if cursor is None:
                    return out

        self.assertEqual(await rows(), await rows(export=True))


class ExportGatewayAuditTests(_ExportCase):
    SECRET = "hamcp615-synthetic-secret-0123456789abcdef"

    def gateway(self, gateway_audit: Path):
        from tests.test_hamcp475_audit_log_paging import GatewayAuditTests

        return GatewayAuditTests.gateway(self, gateway_audit)

    async def call(self, gateway, arguments: dict) -> dict:
        from tests.test_hamcp475_audit_log_paging import GatewayAuditTests

        return await GatewayAuditTests.call(self, gateway, arguments)

    async def test_the_flag_is_audited_as_a_bool_only_when_sent_and_the_cursor_never(self):
        _write(self.path, [_record(index, pad=300) for index in range(40)])
        self.limit(4096)
        gateway_audit = self.path.parent / "gateway-audit.jsonl"
        gateway = self.gateway(gateway_audit)
        first = await self.call(gateway, {"lines": 500, "export": True})
        cursor = split_audit_page(first["text"])[1]["next_cursor"]
        await self.call(gateway, {"lines": 500, "export": True, "cursor": cursor})
        await self.call(gateway, {"lines": 500})
        await self.call(gateway, {"lines": 500, "export": "yes"})
        stored = gateway_audit.read_text(encoding="utf-8")
        records = [json.loads(line) for line in stored.splitlines()]
        tool_records = [record for record in records if record.get("tool_name") == "get_audit_log"]
        audited = [record["parameters"] for record in tool_records]
        self.assertIs(audited[0]["export"], True)
        self.assertIs(audited[1]["export"], True)
        self.assertIs(audited[1]["cursor_present"], True)
        self.assertNotIn("export", audited[2])
        self.assertEqual(audited[3], {"validation": "rejected", "argument_fields": ["export", "lines"]})
        for item in audited:
            self.assertNotIn("cursor", item)
        self.assertNotIn(cursor, stored)
        self.assertNotIn('"yes"', stored)
        self.assertNotIn(self.SECRET, stored)


if __name__ == "__main__":
    unittest.main()
