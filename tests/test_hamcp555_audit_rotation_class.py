"""HAMCP-555: get_audit_log walks and summarizes both kept audit generations.

The writer keeps one rotated generation, ``audit.jsonl.1``, and a rotation
deletes the one before it. A walk reads the current file newest first, then
the rotated one; ``complete`` is true only when every kept generation was
covered, and its trailer then discloses (``retention``) that any older
generation was deleted. A cursor names its file by identity, so it survives
the one rotation that moves its file to ``.1`` and goes stale on the next. A
summary counts both files. A rotation racing the two opens is detected and
retried, then refused as ``READ_BUSY`` (architect ANSWER, option B; Josh's
2.13.0 decision sheet, item A10).

Offline; every record is synthetic.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import random
import unittest
from unittest.mock import patch

import tests.test_beta_v2  # noqa: F401  (puts the Engineering package on sys.path)
from tests.support.audit_pages import audit_page_message, audit_page_rows, split_audit_page
from tests.test_hamcp475_audit_log_paging import EVENTS, _AuditLogCase, _record

from ha_mcp_engineering.errors import ErrorCode
from ha_mcp_engineering.tools import compatibility

RETENTION = "older_generations_deleted"
UNDECODABLE = b'{"event": "tool_call", "bad": "\xff"}\n'


def _line(index: int, pad: int = 120) -> bytes:
    record = {**_record(index, pad), "timestamp": f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}"}
    return (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")


def _cursor_fields(cursor: str) -> dict:
    payload = cursor.split(".", 1)[0]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


class _RotationCase(_AuditLogCase):
    @property
    def rotated(self) -> Path:
        return self.path.with_name("audit.jsonl.1")

    def put(self, path: Path, entries, partial: bool = False) -> None:
        """Write ``entries`` (record indexes, or None for a non-UTF-8 row)."""

        with path.open("wb") as stream:
            for entry in entries:
                stream.write(UNDECODABLE if entry is None else _line(entry))
            if partial:
                stream.write(_line(9_999)[:40])

    def rotate(self, entries) -> None:
        """The writer's rotation: current becomes .1, a new current is written."""

        os.replace(self.path, self.rotated)
        self.put(self.path, entries)

    async def page(self, **arguments) -> tuple[list[dict], dict, str]:
        rendered = await compatibility.get_audit_log(**{"lines": 500, **arguments})
        self.assert_within_limit(rendered)
        return audit_page_rows(rendered), split_audit_page(rendered)[1], rendered

    async def refused(self, **arguments) -> dict:
        failure = json.loads(await compatibility.get_audit_log(**arguments))
        self.assertIs(failure["success"], False)
        return failure

    def kept_rows(self) -> int:
        """Rows on disk in both generations, a partial trailing row included."""

        return sum(
            path.read_bytes().count(b"\n") + 1 for path in (self.path, self.rotated) if path.exists()
        )

    async def walk(self, *, lines: int = 500, event: str = "", cursor: str = "",
                   max_pages: int | None = None):
        """Every page of one walk, newest first, as ``(rendered, rows, page)``.

        The walk must end within one page per row on disk plus three
        (handover and trailer-only pages). Each next cursor must move strictly
        back through its file, or into a file the walk has not left: no
        generation hands over to itself or to a file already walked.
        """

        if max_pages is None:
            max_pages = self.kept_rows() + 3
        pages = []
        left: list[str] = []
        file = before = None
        if cursor:
            fields = _cursor_fields(cursor)
            file, before = fields["file"], fields["before"]
        for _ in range(max_pages):
            rendered = await compatibility.get_audit_log(lines=lines, event=event, cursor=cursor)
            rows = audit_page_rows(rendered)
            _, page = split_audit_page(rendered)
            pages.append((rendered, rows, page))
            if page["complete"]:
                return pages
            cursor = page["next_cursor"]
            fields = _cursor_fields(cursor)
            if fields["file"] == file:
                self.assertLess(fields["before"], before, "a cursor did not move back")
            else:
                self.assertNotIn(fields["file"], left, "a walk returned to a file it left")
                if file is not None:
                    left.append(file)
            file, before = fields["file"], fields["before"]
        self.fail(f"walk did not complete within {max_pages} pages")

    def walked(self, pages) -> list[int]:
        return [row["index"] for _, rows, _ in reversed(pages) for row in rows]


class WalkClassTests(_RotationCase):
    async def test_a_walk_covers_every_kept_generation_once_in_order(self):
        chooser = random.Random(555)
        reached = set()
        for rotated_shape in ("missing", "empty", "rows", "partial"):
            for current_shape in ("missing", "empty", "rows"):
                for lines, limit in ((500, 60_000), (3, 60_000), (1, 1_024), (7, 4_096)):
                    for event in ("", "auth_failure"):
                        with self.subTest(rotated=rotated_shape, current=current_shape,
                                          lines=lines, limit=limit, event=event):
                            for path in (self.path, self.rotated):
                                if path.exists():
                                    path.unlink()
                            self.limit(limit)
                            generations = []
                            index = 0
                            for path, shape in ((self.rotated, rotated_shape),
                                                (self.path, current_shape)):
                                entries = []
                                if shape in ("rows", "partial"):
                                    for _ in range(chooser.randrange(1, 30)):
                                        if chooser.random() < 0.1:
                                            entries.append(None)
                                        else:
                                            entries.append(index)
                                            index += 1
                                if shape != "missing":
                                    self.put(path, entries, partial=shape == "partial")
                                generations.append(entries)
                            expected = [
                                entry for entries in generations for entry in entries
                                if entry is not None
                                and (not event or EVENTS[entry % len(EVENTS)] == event)
                            ]
                            pages = await self.walk(lines=lines, event=event)
                            self.assertEqual(self.walked(pages), expected)
                            undecodable = sum(entries.count(None) for entries in generations)
                            self.assertEqual(
                                sum(page.get("skipped_undecodable", 0) for _, _, page in pages),
                                undecodable,
                            )
                            for rendered, _, page in pages:
                                self.assert_within_limit(rendered)
                                if page is not pages[-1][2]:
                                    self.assertNotIn("retention", page)
                            last = pages[-1][2]
                            self.assertTrue(last["complete"])
                            self.assertEqual(
                                last.get("retention"),
                                RETENTION if rotated_shape != "missing" else None,
                            )
                            if rotated_shape == current_shape == "missing":
                                self.assertEqual(audit_page_message(pages[0][0]), "No audit log yet.")
                            rotated_rows = any(
                                entry is not None and entry in expected for entry in generations[0]
                            )
                            current_rows = any(
                                entry is not None and entry in expected for entry in generations[1]
                            )
                            reached.add((rotated_rows, current_rows))
        # Walks with rows in neither, either, and both generations.
        self.assertEqual(reached, {(False, False), (False, True), (True, False), (True, True)})


class GenerationBoundaryTests(_RotationCase):
    async def test_the_last_current_page_carries_a_cursor_into_the_rotated_file(self):
        self.put(self.rotated, range(0, 3))
        self.put(self.path, range(3, 6))
        rows, page, _ = await self.page()
        self.assertEqual([row["index"] for row in rows], [3, 4, 5])
        self.assertFalse(page["complete"])
        self.assertNotIn("retention", page)
        rows, page, _ = await self.page(cursor=page["next_cursor"])
        self.assertEqual([row["index"] for row in rows], [0, 1, 2])
        self.assertTrue(page["complete"])
        self.assertEqual(page["retention"], RETENTION)

    async def test_no_rotated_file_means_no_retention_and_one_generation(self):
        self.put(self.path, range(3))
        rows, page, _ = await self.page()
        self.assertEqual(len(rows), 3)
        self.assertEqual(page, {"returned": 3, "next_cursor": None, "complete": True})

    async def test_an_empty_current_file_hands_over_with_a_trailer_only_page(self):
        self.put(self.rotated, range(2))
        self.put(self.path, [])
        rows, page, rendered = await self.page()
        self.assertEqual(rows, [])
        self.assertTrue(rendered.startswith('{"_page"'))
        self.assertFalse(page["complete"])
        rows, page, _ = await self.page(cursor=page["next_cursor"])
        self.assertEqual([row["index"] for row in rows], [0, 1])
        self.assertEqual(page["retention"], RETENTION)

    async def test_a_missing_current_file_reads_the_rotated_file(self):
        self.put(self.rotated, range(2))
        rows, page, _ = await self.page()
        self.assertEqual([row["index"] for row in rows], [0, 1])
        self.assertTrue(page["complete"])
        self.assertEqual(page["retention"], RETENTION)

    async def test_an_empty_rotated_file_ends_the_walk_in_the_current_file(self):
        self.put(self.rotated, [])
        self.put(self.path, range(2))
        rows, page, _ = await self.page()
        self.assertEqual(len(rows), 2)
        self.assertTrue(page["complete"])
        self.assertEqual(page["retention"], RETENTION)

    async def test_a_filter_matching_only_the_rotated_file_still_reaches_it(self):
        self.put(self.rotated, [1])  # auth_failure
        self.put(self.path, [0, 4])  # tool_call
        rows, page, rendered = await self.page(event="auth_failure")
        self.assertEqual(rows, [])
        self.assertFalse(page["complete"])
        rows, page, _ = await self.page(event="auth_failure", cursor=page["next_cursor"])
        self.assertEqual([row["index"] for row in rows], [1])
        self.assertEqual(page["retention"], RETENTION)

    async def test_an_oversized_only_current_row_hands_over_to_the_rotated_file(self):
        self.limit(1_024)
        self.put(self.rotated, [0])
        with self.path.open("wb") as stream:
            stream.write(_line(1, pad=2_000))
        rows, page, _ = await self.page()
        self.assertEqual(rows, [])
        self.assertEqual(page["omitted_oversized"], 1)
        self.assertFalse(page["complete"])
        rows, page, _ = await self.page(cursor=page["next_cursor"])
        self.assertEqual([row["index"] for row in rows], [0])
        self.assertEqual(page["retention"], RETENTION)

    async def test_a_partial_trailing_row_in_the_rotated_file_is_not_returned(self):
        self.put(self.rotated, range(2), partial=True)
        self.put(self.path, [2])
        pages = await self.walk()
        self.assertEqual(self.walked(pages), [0, 1, 2])

    async def test_the_handover_cursor_carries_only_the_cursor_fields(self):
        self.put(self.rotated, range(2))
        self.put(self.path, [])
        _, page, _ = await self.page()
        payload = page["next_cursor"].split(".", 1)[0]
        decoded = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        self.assertEqual(set(decoded), {"v", "file", "event", "before", "prefix"})
        self.assertEqual(decoded["before"], self.rotated.stat().st_size)
        for forbidden in ("record-content-marker", str(self.path)):
            self.assertNotIn(forbidden, json.dumps(decoded))


class CursorAcrossRotationTests(_RotationCase):
    async def mid_walk_cursor(self) -> str:
        self.limit(4_096)
        self.put(self.path, range(100))
        _, page, _ = await self.page()
        self.assertFalse(page["complete"])
        return page["next_cursor"]

    async def test_a_cursor_continues_after_its_file_rotates_to_dot_one(self):
        cursor = await self.mid_walk_cursor()
        before = await self.page(cursor=cursor)
        self.rotate(range(100, 110))
        after = await self.page(cursor=cursor)
        self.assertEqual(after[0], before[0])
        self.assertEqual(after[1]["next_cursor"] is None, before[1]["next_cursor"] is None)
        pages = [(None, after[0], after[1])]
        if not after[1]["complete"]:
            pages += await self.walk(cursor=after[1]["next_cursor"])
        indexes = self.walked(pages)
        self.assertEqual(indexes, list(range(indexes[0], indexes[0] + len(indexes))))
        self.assertEqual(indexes[0], 0)
        # The walk ends in .1: it is complete and discloses retention.
        self.assertEqual(pages[-1][2]["retention"], RETENTION)

    async def test_a_cursor_is_stale_after_a_second_rotation_deletes_its_file(self):
        cursor = await self.mid_walk_cursor()
        self.rotate(range(100, 110))
        self.rotate(range(110, 120))
        failure = await self.refused(lines=500, cursor=cursor)
        self.assertEqual(failure["error_code"], ErrorCode.STALE_CURSOR.value)
        self.assertEqual(failure["details"], {"field": "cursor", "reason": "audit_log_rotated"})

    async def test_a_handover_cursor_is_stale_after_the_next_rotation(self):
        self.put(self.rotated, range(2))
        self.put(self.path, [])
        _, page, _ = await self.page()
        self.rotate([5])
        failure = await self.refused(lines=500, cursor=page["next_cursor"])
        self.assertEqual(failure["details"], {"field": "cursor", "reason": "audit_log_rotated"})

    async def test_a_rotated_file_rewritten_in_place_is_stale(self):
        self.put(self.rotated, range(3))
        self.put(self.path, [])
        _, page, _ = await self.page()
        with self.rotated.open("r+b") as stream:
            stream.seek(0)
            stream.write(_line(0).replace(b"record-content", b"rewritten-xxxxx"))
        failure = await self.refused(lines=500, cursor=page["next_cursor"])
        self.assertEqual(failure["details"], {"field": "cursor", "reason": "audit_log_rewritten"})


class RotationRaceTests(_RotationCase):
    async def test_a_rotation_between_the_opens_reopens_a_consistent_pair(self):
        self.put(self.rotated, range(0, 2))
        self.put(self.path, range(2, 4))
        real = compatibility._audit_open_or_none
        raced = []

        def open_then_rotate(path):
            handle = real(path)
            if not raced and path.endswith(".1"):
                # The writer rotates after the rotated file was opened and
                # before the current one is: the opened .1 is deleted.
                raced.append(path)
                self.rotate(range(4, 6))
            return handle

        with patch.object(compatibility, "_audit_open_or_none", side_effect=open_then_rotate):
            pages = await self.walk()
        self.assertEqual(raced, [str(self.rotated)])
        # The deleted generation (0, 1) is not mixed into the new pair.
        self.assertEqual(self.walked(pages), [2, 3, 4, 5])
        self.assertEqual(pages[-1][2]["retention"], RETENTION)

    async def test_a_rotation_after_either_open_never_pairs_one_file_with_itself(self):
        # The rotation lands after the first or the second open, whichever
        # name that open used. Opened in the other order, a rotation after
        # the first open moves the opened current file to .1, the .1 open
        # finds it again and the pair check passes: one file read twice.
        for position in (1, 2):
            for summary in (False, True):
                with self.subTest(position=position, summary=summary):
                    self.put(self.rotated, range(0, 2))
                    self.put(self.path, range(2, 4))
                    real = compatibility._audit_open_or_none
                    opened = []

                    def open_then_rotate(path):
                        handle = real(path)
                        opened.append(path)
                        if len(opened) == position:
                            self.rotate(range(4, 6))
                        return handle

                    with patch.object(compatibility, "_audit_open_or_none", side_effect=open_then_rotate):
                        if summary:
                            rendered = await compatibility.get_audit_log(summary=True)
                            counted = json.loads(rendered)[compatibility.AUDIT_SUMMARY_KEY]
                            self.assertEqual(counted["records"], 4)
                            self.assertEqual(counted["first_timestamp"], json.loads(_line(2))["timestamp"])
                        else:
                            self.assertEqual(self.walked(await self.walk()), [2, 3, 4, 5])
                    # The first attempt's pair was refused, so it opened again.
                    self.assertGreaterEqual(len(opened), 4)

    async def test_a_rotation_racing_every_attempt_is_read_busy(self):
        self.put(self.rotated, range(2))
        self.put(self.path, range(2, 4))
        busy = {"field": "audit_log", "reason": "audit_log_rotating"}
        for arguments in ({"lines": 5}, {"summary": True}):
            with self.subTest(arguments=arguments):
                opened = []
                real = compatibility._audit_open_or_none

                def counted(path):
                    opened.append(path)
                    return real(path)

                with patch.object(compatibility, "_audit_identity_at", return_value="moved"), \
                        patch.object(compatibility, "_audit_open_or_none", side_effect=counted):
                    failure = await self.refused(**arguments)
                self.assertEqual(failure["error_code"], ErrorCode.READ_BUSY.value)
                self.assertEqual(failure["details"], busy)
                self.assertIs(failure["retryable"], True)
                # The sentence names the rotation, not a busy read slot
                # (Cursor r1 HAMCP555-R1-2).
                self.assertEqual(failure["message"],
                                 "The audit log rotated while it was being opened. Retry the call.")
                self.assertEqual(len(opened), 2 * compatibility.AUDIT_OPEN_ATTEMPTS)
                self.assertNotIn("record-content-marker", json.dumps(failure))

    async def test_a_race_that_settles_before_the_last_attempt_is_served(self):
        self.put(self.rotated, range(2))
        self.put(self.path, range(2, 4))
        real = compatibility._audit_identity_at
        calls = []

        def settles(path):
            calls.append(path)
            return "moved" if len(calls) < compatibility.AUDIT_OPEN_ATTEMPTS else real(path)

        with patch.object(compatibility, "_audit_identity_at", side_effect=settles):
            rows, page, _ = await self.page()
        self.assertEqual([row["index"] for row in rows], [2, 3])
        self.assertEqual(len(calls), compatibility.AUDIT_OPEN_ATTEMPTS)


class WalkBoundTests(_RotationCase):
    """Every walk ends with no next cursor within its page bound."""

    async def test_every_generation_shape_ends_within_the_bound(self):
        for rotated_shape in ("missing", "empty", "rows", "partial"):
            for current_shape in ("missing", "empty", "rows"):
                for lines in (1, 3, 500):
                    for event in ("", "auth_failure"):
                        with self.subTest(rotated=rotated_shape, current=current_shape,
                                          lines=lines, event=event):
                            for path in (self.path, self.rotated):
                                if path.exists():
                                    path.unlink()
                            if rotated_shape != "missing":
                                self.put(self.rotated,
                                         range(0, 5) if rotated_shape != "empty" else [],
                                         partial=rotated_shape == "partial")
                            if current_shape != "missing":
                                self.put(self.path, range(5, 9) if current_shape == "rows" else [])
                            bound = self.kept_rows() + 3
                            pages = await self.walk(lines=lines, event=event)
                            self.assertLessEqual(len(pages), bound)
                            self.assertTrue(pages[-1][2]["complete"])
                            self.assertIsNone(pages[-1][2]["next_cursor"])

    async def test_a_walk_continued_after_a_rotation_ends_in_the_rotated_file(self):
        for lines in (1, 7, 500):
            with self.subTest(lines=lines):
                for path in (self.path, self.rotated):
                    if path.exists():
                        path.unlink()
                self.limit(4_096)
                self.put(self.path, range(100))
                _, page, _ = await self.page(lines=lines)
                self.rotate(range(100, 110))
                pages = await self.walk(lines=lines, cursor=page["next_cursor"])
                self.assertIsNone(pages[-1][2]["next_cursor"])
                self.assertEqual(pages[-1][2]["retention"], RETENTION)
                self.assertEqual(self.walked(pages)[0], 0)

    async def test_the_walk_refuses_a_rotated_file_handing_over_to_itself(self):
        self.put(self.rotated, range(2))
        self.put(self.path, [])
        rendered = await compatibility.get_audit_log(lines=500)
        self.assertFalse(split_audit_page(rendered)[1]["complete"])

        async def handover_again(**arguments):
            return rendered

        with patch.object(compatibility, "get_audit_log", side_effect=handover_again):
            with self.assertRaisesRegex(AssertionError, "did not move back"):
                await self.walk()

    async def test_the_walk_refuses_a_walk_past_its_bound(self):
        self.put(self.rotated, range(2))
        self.put(self.path, range(2, 4))
        with self.assertRaisesRegex(AssertionError, "within 1 pages"):
            await self.walk(max_pages=1)


class SummaryTests(_RotationCase):
    async def summary(self, event: str = "") -> dict:
        rendered = await compatibility.get_audit_log(event=event, summary=True)
        return json.loads(rendered)[compatibility.AUDIT_SUMMARY_KEY]

    async def test_a_summary_counts_both_generations_oldest_first(self):
        self.put(self.rotated, [0, None, 1])
        self.put(self.path, [2, None, 3, 4], )
        summary = await self.summary()
        self.assertEqual(summary["scope"], "retained_audit_files")
        self.assertEqual(summary["records"], 5)
        self.assertEqual(summary["skipped_undecodable"], 2)
        self.assertEqual(summary["first_timestamp"], json.loads(_line(0))["timestamp"])
        self.assertEqual(summary["last_timestamp"], json.loads(_line(4))["timestamp"])
        self.assertEqual(summary["retention"], RETENTION)
        filtered = await self.summary("auth_failure")
        self.assertEqual(filtered["records"], 1)  # index 1

    async def test_retention_only_when_a_rotated_file_is_kept(self):
        self.put(self.path, [0])
        self.assertNotIn("retention", await self.summary())
        self.put(self.rotated, [])
        self.assertEqual((await self.summary())["retention"], RETENTION)
        self.path.unlink()
        summary = await self.summary()
        self.assertEqual(summary["records"], 0)
        self.assertEqual(summary["retention"], RETENTION)

    async def test_a_partial_row_in_either_file_is_not_counted(self):
        self.put(self.rotated, [0], partial=True)
        self.put(self.path, [1], partial=True)
        self.assertEqual((await self.summary())["records"], 2)

    async def test_the_summary_matches_the_walk(self):
        chooser = random.Random(5550)
        entries = [chooser.randrange(1_000) for _ in range(60)]
        self.put(self.rotated, entries[:25])
        self.put(self.path, entries[25:])
        pages = await self.walk(lines=7)
        summary = await self.summary()
        self.assertEqual(summary["records"], len(self.walked(pages)))
        self.assertEqual(summary["events"], {
            name: sum(1 for entry in entries if EVENTS[entry % len(EVENTS)] == name)
            for name in EVENTS if any(EVENTS[entry % len(EVENTS)] == name for entry in entries)
        })


class SameFileTests(_RotationCase):
    """Both names are one file: each record is read once (Cursor r1 HAMCP555-R1-1).

    The writer never makes this layout; a hard link or a symlink can.
    """

    def link(self, how: str) -> None:
        if how == "hardlink":
            os.link(self.path, self.rotated)
        else:
            os.symlink(self.path.name, self.rotated)

    async def test_a_walk_reads_each_record_once(self):
        for how in ("hardlink", "symlink"):
            with self.subTest(how=how):
                self.put(self.path, range(6))
                self.link(how)
                pages = await self.walk(lines=2)
                self.assertEqual(self.walked(pages), list(range(6)))
                self.assertNotIn("retention", pages[-1][2])
                self.rotated.unlink()

    async def test_a_summary_counts_each_record_once(self):
        for how in ("hardlink", "symlink"):
            with self.subTest(how=how):
                self.put(self.path, range(4))
                self.link(how)
                rendered = await compatibility.get_audit_log(summary=True)
                summary = json.loads(rendered)[compatibility.AUDIT_SUMMARY_KEY]
                self.assertEqual(summary["records"], 4)
                self.assertNotIn("retention", summary)
                self.rotated.unlink()

    async def test_only_the_current_handle_stays_open(self):
        self.put(self.path, range(2))
        os.link(self.path, self.rotated)
        current, rotated = compatibility._open_audit_generations(str(self.path))
        try:
            self.assertIsNone(rotated)
            self.assertEqual(current.name, str(self.path))
        finally:
            current.close()


class TrailerOracleTests(unittest.TestCase):
    """The shared page parser accepts retention only as the closed value on a complete page."""

    def test_retention_is_checked(self):
        good = {"returned": 0, "next_cursor": None, "complete": True, "retention": RETENTION}
        split_audit_page("x\n" + json.dumps({"_page": good}) + "\n")
        for page in (
            {**good, "retention": "other"},
            {**good, "retention": True},
            {"returned": 0, "next_cursor": "abc.def", "complete": False, "retention": RETENTION},
        ):
            with self.subTest(page=page), self.assertRaises(AssertionError):
                split_audit_page("x\n" + json.dumps({"_page": page}) + "\n")


if __name__ == "__main__":
    unittest.main()
