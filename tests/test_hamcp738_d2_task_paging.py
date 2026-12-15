"""HAMCP-738 D2 (T1-T3): ``list_execution_tasks`` pages from the task index.

Today every call deserializes every task record (``task_repository.list()``)
and filters in memory. D2 pages from the navigation index, which gains
``terminal_outcome`` (architect ruling D2-2), and deserializes only the
returned rows. The public reply must not change: the same rows, order
(``created_at`` descending as stored, then ``task_id`` ascending), totals,
set digest and cursors. ``reference_list`` below is the pre-D2 method body,
kept verbatim as the differential oracle.

Fixtures: synthetic tasks built here with fixed identifiers and times, and
one synthetic damaged file, each named where it is written. Offline; no
Home Assistant entry point is reached.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import itertools
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import paging  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import ChangePlanRepository  # noqa: E402
from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    ExecutionTaskState,
    new_execution_task,
)
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskStorageError,
    TaskHealthSnapshotSuperseded,
)
from tests import test_beta34_historical_policy_projection as historical_tests  # noqa: E402

State = ExecutionTaskState
# (created_at, final state, terminal_outcome). Equal times exercise the
# task_id tiebreak; the +02:00 rows sort by the stored string, which is the
# current order (13:00+02:00 is 11:00 UTC but sorts above 12:00+00:00).
SHAPES = (
    ("2026-08-01T12:00:00+00:00", State.CREATED, None),
    ("2026-08-01T12:00:00+00:00", State.PREFLIGHT, None),
    ("2026-08-01T12:00:00+00:00", State.FAILED_PRE_DISPATCH, "rejected"),
    ("2026-08-01T13:00:00+02:00", State.CANCELLED_PRE_DISPATCH, "cancelled"),
    ("2026-08-01T11:30:00+00:00", State.SUCCEEDED_VERIFIED, "verified"),
    ("2026-08-01T11:30:00.250000+00:00", State.FAILED_PRE_DISPATCH, "expired"),
    ("2026-07-31T23:59:59+00:00", State.SUCCEEDED_VERIFIED, "verified"),
    ("2026-08-01T14:00:00+02:00", State.FAILED_PRE_DISPATCH, "rejected"),
)
ROUNDS = 4  # 32 tasks


def build_task(index: int, shape=None):
    # ``shape`` replaces the row's (created_at, final state, outcome) and
    # keeps its identifiers: the same task as stored in another shape.
    created_at, final, outcome = shape or SHAPES[index % len(SHAPES)]
    item = new_execution_task(
        task_id=f"{index + 1:032x}",
        plan_id=f"{0xA0000 + index:032x}",
        plan_hash="a" * 64,
        operation="controlled_reload",
        target={"target_type": "reload_domain", "target_id": "automation"},
        timestamp=created_at,
        execution_request_id=f"{0xB0000 + index:032x}",
        idempotency_key=f"{0xC0000 + index:064x}",
        approval_reference={
            "approval_kind": "apply",
            "authority_version": 2,
            "bound_plan_hash": "a" * 64,
        },
        legacy_projection={
            "plan_status": "approved",
            "execution_outcome": "not_applied",
        },
    )
    advance(item, final, outcome, created_at)
    return item


def advance(item, final, outcome, at) -> None:
    if final is State.CREATED:
        return
    if final in {State.PREFLIGHT, State.SUCCEEDED_VERIFIED}:
        item.append_event(
            "preflight_started", at, new_state=State.PREFLIGHT,
            changes={"started_at": at},
        )
    if final is State.PREFLIGHT:
        return
    item.append_event(
        "task_finished", at, new_state=final,
        changes={"completed_at": at, "terminal_outcome": outcome},
    )


def reference_list(
    service,
    *,
    state: str = "",
    terminal_outcome: str = "",
    plan_id: str = "",
    limit: int = 20,
    cursor: str = "",
    page_budget_chars: int | None = None,
) -> dict:
    """The pre-D2 ``list_execution_tasks`` body (service.py at 18f4a43c)."""

    if state:
        try:
            ExecutionTaskState(state)
        except ValueError as exc:
            raise GovernanceError(ErrorCode.INVALID_REQUEST) from exc
    codec = service_module.EXECUTION_TASK_CURSORS
    fingerprint = codec.fingerprint(
        {"state": state, "terminal_outcome": terminal_outcome, "plan_id": plan_id}
    )
    position = paging.open_cursor(codec, cursor, fingerprint)
    try:
        tasks = service.task_repository.list()
    except ExecutionTaskStorageError as exc:
        raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR) from exc
    matched = []
    for task in tasks:
        if state and task.state.value != state:
            continue
        if terminal_outcome and task.terminal_outcome != terminal_outcome:
            continue
        if plan_id and task.plan_id != plan_id:
            continue
        matched.append(task)
    matched.sort(key=lambda task: task.task_id)
    matched.sort(key=lambda task: task.created_at, reverse=True)
    digest = paging.set_digest(codec, [task.task_id for task in matched])
    offset = position.require_set(codec, digest, len(matched))
    summaries = []
    for task in matched[offset : offset + max(1, min(int(limit), 100))]:
        facts = service._dispatch_facts(task)
        summary = service._public_task(task, include_events=False)
        summary.update(facts.public_fields())
        summaries.append(service_module.dispatch_qualify_counters(summary, facts))
    return paging.fill_page(
        summaries,
        codec=codec,
        query=fingerprint,
        digest=digest,
        offset=offset,
        total=len(matched),
        row_key="tasks",
        identity="task_id",
        budget=page_budget_chars,
        legacy_truncated=False,
    )


def walk(read, **query) -> list[dict]:
    """Every page of one query. A cursor carries its expiry time, so each
    ``next_cursor`` is compared by its signed payload without that field."""

    pages, cursor = [], ""
    while True:
        page = read(cursor=cursor, **query)
        cursor = page.get("next_cursor") or ""
        if cursor:
            payload = service_module.EXECUTION_TASK_CURSORS.decode(cursor)
            payload.pop("x")
            page = dict(page, next_cursor=payload)
        pages.append(page)
        if not page.get("has_more"):
            return pages
        if len(pages) > 50:
            raise AssertionError("cursor walk did not end")


class TaskPagingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.service = self.make_service(self.base / "a")
        self.tasks = self.service.task_repository
        self.items = [build_task(index) for index in range(len(SHAPES) * ROUNDS)]
        for item in self.items:
            self.tasks.save(item)

    def make_service(self, root: Path) -> ChangeGovernanceService:
        return ChangeGovernanceService(
            ChangePlanRepository(root / "plans"),
            historical_tests._NoWriteGateway(),
            now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc),
        )

    def twin(self, name: str) -> ChangeGovernanceService:
        # A byte-identical copy of the store, for a read that may quarantine.
        shutil.copytree(self.base / "a", self.base / name)
        return self.make_service(self.base / name)

    def queries(self):
        states = ["", *sorted({shape[1].value for shape in SHAPES})]
        outcomes = ["", *sorted({o for _, _, o in SHAPES if o}), "no-such-outcome"]
        plans = ["", self.items[5].plan_id, "f" * 32]
        for state, outcome, plan in itertools.product(states, outcomes, plans):
            yield {"state": state, "terminal_outcome": outcome, "plan_id": plan}

    # T2 ---------------------------------------------------------------

    def test_every_filter_and_cursor_walk_matches_the_full_scan(self):
        checked = 0
        for query in self.queries():
            for limit in (1, 3, 100):
                with self.subTest(limit=limit, **query):
                    expected = walk(
                        lambda **kw: reference_list(self.service, **kw),
                        limit=limit, **query,
                    )
                    actual = walk(
                        self.service.list_execution_tasks, limit=limit, **query
                    )
                    self.assertEqual(actual, expected)
                    checked += 1
        self.assertGreater(checked, 100)

    def test_order_is_the_stored_created_at_string_then_task_id(self):
        page = self.service.list_execution_tasks(limit=100)
        rows = [(row["created_at"], row["task_id"]) for row in page["tasks"]]
        self.assertEqual(
            rows, sorted(rows, key=lambda row: (_desc(row[0]), row[1]))
        )
        # The +02:00 row is above the later UTC instant, as today.
        first = [row[0] for row in rows]
        self.assertLess(
            first.index("2026-08-01T13:00:00+02:00"),
            first.index("2026-08-01T12:00:00+00:00"),
        )

    def test_a_cursor_from_another_filter_is_refused(self):
        page = self.service.list_execution_tasks(limit=2)
        with self.assertRaises(GovernanceError) as raised:
            self.service.list_execution_tasks(
                limit=2, cursor=page["next_cursor"], state="created"
            )
        with self.assertRaises(GovernanceError) as reference:
            reference_list(
                self.service, limit=2, cursor=page["next_cursor"], state="created"
            )
        self.assertEqual(raised.exception.code, reference.exception.code)

    def test_an_invalid_state_is_refused_before_any_read(self):
        before = self.tasks.records_deserialized
        with self.assertRaises(GovernanceError) as raised:
            self.service.list_execution_tasks(state="not-a-state")
        self.assertEqual(raised.exception.code, ErrorCode.INVALID_REQUEST)
        self.assertEqual(self.tasks.records_deserialized, before)

    def damage(self, victim, *services) -> None:
        # Provenance: one stored task overwritten in place with bytes that no
        # longer decode. An in-place write leaves the directory unchanged,
        # so the index is still current when the page reaches the row.
        for service in services:
            path = service.task_repository.root / (
                f"{victim.plan_id}.{victim.task_id}.json"
            )
            path.write_text("{not json", encoding="utf-8")

    def assert_quarantined_once(self, *services) -> None:
        for service in services:
            self.assertEqual(
                len(list(service.task_repository.quarantine.glob("*.corrupt"))), 1
            )

    def test_a_damaged_row_on_the_first_page_is_skipped_and_quarantined_as_today(self):
        # items[7] (14:00+02:00, lowest task_id of that time) is the first row.
        new, old = self.twin("new"), self.twin("old")
        self.damage(self.items[7], new, old)
        self.assertEqual(
            walk(new.list_execution_tasks, limit=3),
            walk(lambda **kw: reference_list(old, **kw), limit=3),
        )
        self.assert_quarantined_once(new, old)

    def test_a_damaged_row_on_a_later_page_breaks_that_walk_then_matches(self):
        # The full scan saw the damage on the first page; the index sees it
        # only when a page reaches the row (row 9 here: items[0] is the
        # lowest task_id at 12:00+00:00, after eight +02:00 rows). The row is
        # quarantined as today and the cursor issued over the old set fails
        # its set check, as after any change between pages. A restarted walk
        # equals the full-scan walk.
        new, old = self.twin("new"), self.twin("old")
        self.damage(self.items[0], new, old)
        first = new.list_execution_tasks(limit=3)
        second = new.list_execution_tasks(limit=3, cursor=first["next_cursor"])
        with self.assertRaises(GovernanceError) as raised:
            new.list_execution_tasks(limit=3, cursor=second["next_cursor"])
        self.assertEqual(raised.exception.code, ErrorCode.STALE_CURSOR)
        self.assertEqual(
            walk(new.list_execution_tasks, limit=3),
            walk(lambda **kw: reference_list(old, **kw), limit=3),
        )
        self.assert_quarantined_once(new, old)

    def test_ambiguous_ownership_is_a_storage_error_as_today(self):
        # Provenance: a second, valid record for an existing plan written by
        # another process, the external form of a duplicate owner.
        twin = build_task(0)
        twin.task_id = "f" * 32
        twin.events[0].changes["task_id"] = "f" * 32
        (self.tasks.root / f"{twin.plan_id}.{twin.task_id}.json").write_text(
            json.dumps(twin.to_dict(), sort_keys=True), encoding="utf-8"
        )
        with self.assertRaises(GovernanceError) as raised:
            self.service.list_execution_tasks()
        self.assertEqual(
            raised.exception.code, ErrorCode.EXECUTION_TASK_STORAGE_ERROR
        )

    def test_an_unreadable_page_row_is_a_storage_error_left_in_place(self):
        # Accepted behaviour change (architect, D2): the full scan skipped a
        # record it could not read; a page that reaches one now reports
        # EXECUTION_TASK_STORAGE_ERROR. Nothing is quarantined or removed,
        # and the walk serves the row once it reads again.
        victim = self.items[7]  # the first row of the unfiltered list
        path = self.tasks.root / f"{victim.plan_id}.{victim.task_id}.json"
        expected = walk(self.service.list_execution_tasks, limit=3)
        real = Path.read_text

        def read_text(self_path, *args, **kwargs):
            if self_path == path:
                raise PermissionError("synthetic unreadable record")
            return real(self_path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", read_text):
            with self.assertRaises(GovernanceError) as raised:
                self.service.list_execution_tasks(limit=3)
        self.assertEqual(
            raised.exception.code, ErrorCode.EXECUTION_TASK_STORAGE_ERROR
        )
        # The read failure itself is the error, on the first selection; the
        # page does not retry the row until its retries run out.
        storage_error = raised.exception.__cause__
        self.assertIsInstance(storage_error, ExecutionTaskStorageError)
        self.assertIsInstance(storage_error.__cause__, PermissionError)
        self.assertTrue(path.exists())
        self.assertEqual(list(self.tasks.quarantine.glob("*.corrupt")), [])
        self.assertEqual(walk(self.service.list_execution_tasks, limit=3), expected)

    def test_equal_times_list_by_task_id_whatever_the_save_order(self):
        # The index keeps its rows in save order. The same tasks saved in
        # reverse task_id order still list equal created_at strings by
        # task_id, as the full scan does.
        service = self.make_service(self.base / "r")
        for item in reversed(
            [build_task(index) for index in range(len(SHAPES) * ROUNDS)]
        ):
            service.task_repository.save(item)
        saved = list(service.task_repository._entries)
        self.assertEqual(saved, sorted(saved, reverse=True))
        for limit in (1, 3, 100):
            with self.subTest(limit=limit):
                self.assertEqual(
                    walk(service.list_execution_tasks, limit=limit),
                    walk(
                        lambda **kw: reference_list(service, **kw),
                        limit=limit,
                    ),
                )

    def test_a_vanished_page_row_leaves_the_index_when_it_is_read(self):
        # The row is dropped by the read that found it gone, not only by
        # the directory stamp: here the stamp is held still, as on a file
        # system whose directory times do not move within one tick.
        entry = self.tasks.select_listed()[0]
        path = self.tasks.root / f"{entry.plan_id}.{entry.task_id}.json"
        token = self.tasks._directory_token()
        path.unlink()
        with mock.patch.object(
            self.tasks, "_directory_token", return_value=token
        ):
            self.assertIsNone(self.tasks.load_listed(entry))
            self.assertNotIn(
                entry.task_id,
                [row.task_id for row in self.tasks.select_listed()],
            )

    def test_a_vanished_row_dropped_mid_health_read_supersedes_that_read(self):
        # The index generation is the only signal a running health read has
        # that a page read dropped a row while the directory stamp held
        # still. Without it the health read would republish the dropped row.
        paths = sorted(self.tasks.root.glob("*.json"))
        rows = {
            f"{entry.plan_id}.{entry.task_id}.json": entry
            for entry in self.tasks.select_listed()
        }
        watched = []
        generation = self.tasks.generation

        def watch(path):
            watched.append(path)
            if len(watched) == len(paths):
                gone = watched[0]
                gone.unlink()
                self.assertIsNone(self.tasks.load_listed(rows[gone.name]))

        token = self.tasks._directory_token()
        with mock.patch.object(
            self.tasks, "_directory_token", return_value=token
        ):
            with self.assertRaises(TaskHealthSnapshotSuperseded):
                asyncio.run(
                    self.tasks.collect_health(checkpoint=lambda: None, watch=watch)
                )
            self.assertGreater(self.tasks.generation, generation)
            self.assertNotIn(
                rows[watched[0].name].task_id,
                [row.task_id for row in self.tasks.select_listed()],
            )

    def test_a_page_row_rewritten_as_another_task_is_a_storage_error(self):
        # Provenance: another listed task's record bytes copied over a page
        # row's file in place, as an external writer would. The directory
        # stamp does not move, so the index still names the first task.
        victim, other = self.items[7], self.items[6]
        path = self.tasks.root / f"{victim.plan_id}.{victim.task_id}.json"
        source = self.tasks.root / f"{other.plan_id}.{other.task_id}.json"
        token = self.tasks._directory_token()
        path.write_bytes(source.read_bytes())
        self.assertEqual(self.tasks._directory_token(), token)
        with self.assertRaises(GovernanceError) as raised:
            self.service.list_execution_tasks(limit=3)
        self.assertEqual(
            raised.exception.code, ErrorCode.EXECUTION_TASK_STORAGE_ERROR
        )
        self.assertTrue(path.exists())
        self.assertEqual(list(self.tasks.quarantine.glob("*.corrupt")), [])

    # T1 ---------------------------------------------------------------

    def test_a_page_deserializes_only_its_rows(self):
        for query in self.queries():
            for limit in (1, 5):
                with self.subTest(limit=limit, **query):
                    before = (
                        self.tasks.records_deserialized,
                        self.tasks.full_history_scan_count,
                    )
                    page = self.service.list_execution_tasks(limit=limit, **query)
                    self.assertLessEqual(
                        self.tasks.records_deserialized - before[0],
                        len(page["tasks"]),
                    )
                    self.assertEqual(self.tasks.full_history_scan_count, before[1])

    # T3 ---------------------------------------------------------------

    def test_terminal_outcome_in_the_index_follows_every_save(self):
        item = build_task(1)  # preflight, no outcome yet
        item.task_id, item.plan_id = "9" * 32, "8" * 32
        item.idempotency_key = "7" * 64
        for event in item.events:
            event.changes.update(
                {key: value for key, value in (
                    ("task_id", item.task_id), ("plan_id", item.plan_id),
                    ("idempotency_key", item.idempotency_key),
                ) if key in event.changes}
            )
        self.tasks.save(item)
        self.assertIsNone(self.tasks._entries[item.task_id].terminal_outcome)
        at = "2026-08-01T12:05:00+00:00"
        item.append_event(
            "task_finished", at, new_state=State.SUCCEEDED_VERIFIED,
            changes={"completed_at": at, "terminal_outcome": "verified"},
        )
        self.tasks.save(item)
        self.assertEqual(
            self.tasks._entries[item.task_id].terminal_outcome, "verified"
        )
        page = self.service.list_execution_tasks(
            terminal_outcome="verified", plan_id=item.plan_id
        )
        self.assertEqual([row["task_id"] for row in page["tasks"]], [item.task_id])

    def test_a_rebuild_agrees_with_the_records(self):
        live = {
            task_id: entry.terminal_outcome
            for task_id, entry in self.tasks._entries.items()
        }
        self.tasks.rebuild_navigation_index()
        rebuilt = {
            task_id: entry.terminal_outcome
            for task_id, entry in self.tasks._entries.items()
        }
        stored = {item.task_id: item.terminal_outcome for item in self.items}
        self.assertEqual(live, stored)
        self.assertEqual(rebuilt, stored)

    def test_a_row_rewritten_in_place_is_listed_as_its_record_now_reads(self):
        # HAMCP-738 D2-F2, page-filter half (Cursor r1; architect ruling
        # 2026-12-15). Provenance: a row's record rewritten in place with the
        # bytes ``save`` writes for the same task in another shape, as an
        # external writer would. The directory stamp and the file names do
        # not move, so the index still holds the saved shape. A page lists
        # the row only as its record now reads: state, terminal outcome and
        # order key.
        cases = (
            # Cursor's case: a cancelled task back to its created bytes.
            ("state", 3, (SHAPES[3][0], State.CREATED, None),
             {"state": State.CANCELLED_PRE_DISPATCH.value}),
            ("outcome", 2, (SHAPES[2][0], State.FAILED_PRE_DISPATCH, "expired"),
             {"terminal_outcome": "rejected"}),
            # A nonterminal state move with no outcome either side: only the
            # state differs from the index.
            ("nonterminal state", 1, (SHAPES[1][0], State.CREATED, None),
             {"state": State.PREFLIGHT.value}),
            ("order", 6,
             ("2026-08-01T15:00:00+02:00", State.SUCCEEDED_VERIFIED, "verified"),
             {}),
        )
        for name, index, shape, query in cases:
            with self.subTest(name):
                service = self.twin(name)
                tasks = service.task_repository
                victim = build_task(index, shape)
                self.assertEqual(victim.task_id, self.items[index].task_id)
                path = tasks.root / f"{victim.plan_id}.{victim.task_id}.json"
                token = tasks._directory_token()
                path.write_text(
                    json.dumps(
                        victim.to_dict(), sort_keys=True, separators=(",", ":")
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(tasks._directory_token(), token)
                self.assertFalse(tasks._navigation_index_stale())
                # The first page after the rewrite, then every walk.
                self.assertEqual(
                    service.list_execution_tasks(limit=100, **query),
                    reference_list(service, limit=100, **query),
                )
                for other in self.queries():
                    self.assertEqual(
                        walk(service.list_execution_tasks, limit=3, **other),
                        walk(
                            lambda **kw: reference_list(service, **kw),
                            limit=3, **other,
                        ),
                        other,
                    )
                self.assertEqual(list(tasks.quarantine.glob("*.corrupt")), [])


def _desc(value: str) -> tuple[int, ...]:
    # Descending string order as a sort key.
    return tuple(-ord(character) for character in value) + (0,)


if __name__ == "__main__":
    unittest.main()
