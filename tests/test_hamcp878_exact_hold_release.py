"""HAMCP-878: a hold is released only as the exact rows that were shown.

The answer says what is stored afterwards. A release that failed is read
again, and "removed" is said only when the write was confirmed.
"""

from __future__ import annotations

from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.f3 import locks as locks_module  # noqa: E402
from ha_mcp_engineering.f3.locks import (  # noqa: E402
    DurableLockStore,
    HoldReleaseResult,
    LockConflict,
    LockOwnershipError,
)
from ha_mcp_engineering.f3.models import LockRecord  # noqa: E402
from tests.test_f3_lock_manager import (  # noqa: E402
    TIMING,
    FakeClock,
    _owner,
    _request,
)


KEYS = ("dashboard:a", "dashboard:b")
RELEASED = HoldReleaseResult.RELEASED
UNCHANGED = HoldReleaseResult.UNCHANGED
GONE_UNCONFIRMED = HoldReleaseResult.GONE_UNCONFIRMED
UNKNOWN = HoldReleaseResult.UNKNOWN


class ExactHoldReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = temporary.name
        self.now = FakeClock().now()
        self.events: list[dict] = []
        self.store = DurableLockStore(self.root, event_sink=self.events.append)
        self.owner = _owner("a")
        self.handle = self.acquire(self.owner, *KEYS)
        self.store.promote_to_conflict_hold(self.handle, reason_code="unresolved")
        # The locks of two other tasks: one ordinary, one a hold as well.
        self.acquire(_owner("b"), "dashboard:c")
        self.store.promote_to_conflict_hold(
            self.acquire(_owner("d"), "dashboard:d"), reason_code="unresolved")
        self.rows = self.rows_of(self.owner.task_id)
        self.others = self.stored(own=False)
        self.before = self.store.state_path.read_bytes()
        self.events.clear()

    def acquire(self, owner, *keys):
        return self.store.acquire_once(
            tuple(_request(key) for key in keys),
            owner=owner, timing=TIMING, now=self.now)

    def rows_of(self, task_id):
        return tuple(
            item for item in self.store.records() if item.task_id == task_id)

    def state(self):
        return json.loads(self.store.state_path.read_bytes())

    def stored(self, *, own):
        return [
            item for item in self.state()["records"]
            if (item["key"] in KEYS) is own
        ]

    def edit(self, change):
        """Another writer changes the stored state between two transactions."""

        state = self.state()
        change(state["records"])
        self.store.state_path.write_text(json.dumps(state), encoding="utf-8")

    def release(self, **changes):
        values = {"owner": self.owner, "rows": self.rows,
                  "reason_code": "administrator_release"}
        return self.store.release_exact_conflict_hold(**{**values, **changes})

    def fail_at(self, stage, *, then=None, error=OSError):
        """Fail once at ``stage``; ``then`` runs before the second read."""

        seen: list[str] = []

        def hook(name):
            seen.append(name)
            if name == stage and seen.count(stage) == 1:
                raise error("synthetic lock failure")
            if name == "before_state_read" and seen.count(name) == 2 and then:
                then()

        self.store._fault_hook = hook
        return seen

    # The exact hold.

    def test_a_hold_with_two_keys_is_released_and_nothing_else(self):
        self.assertEqual(2, len(self.rows))
        self.assertIs(RELEASED, self.release())
        self.assertEqual([], self.stored(own=True))
        self.assertEqual(self.others, self.stored(own=False))
        self.assertEqual(
            [{"event_type": "conflict_hold_released",
              "task_id": self.owner.task_id,
              "attempt_id": self.owner.attempt_id,
              "owner_id": self.owner.owner_id,
              "reason_code": "administrator_release"}],
            self.events)

    def test_the_keys_are_free_again_with_a_newer_generation(self):
        with self.assertRaises(LockConflict):
            self.acquire(_owner("next"), *KEYS)
        self.release()
        handle = self.acquire(_owner("next"), *KEYS)
        self.assertGreater(min(token.generation for token in handle.tokens),
                           max(row.generation for row in self.rows))

    def test_the_order_of_the_rows_does_not_matter(self):
        self.assertIs(RELEASED, self.release(rows=reversed(self.rows)))

    # Refusals. Nothing is written and no event says otherwise.

    def assert_kept(self, result, expected):
        self.assertIs(expected, result)
        self.assertEqual(self.before, self.store.state_path.read_bytes())
        self.assertEqual([], self.events)

    def test_every_field_of_a_row_is_compared(self):
        first, second = self.rows
        changes = {
            "scopes": ("provider",),
            "mode": "shared",
            "owner_id": "owner-x",
            "task_id": "task-x",
            "plan_id": "plan-x",
            "operation_id": "operation_x",
            "attempt_id": "attempt-x",
            "acquired_at": "2026-08-04T11:59:59Z",
            "lease_expires_at": "2026-08-04T13:00:00Z",
            "last_renewed_at": "2026-08-04T12:00:01Z",
            "generation": first.generation + 50,
            "evidence_references": ("other_reason",),
            "conflict_hold": False,
        }
        self.assertEqual(
            set(LockRecord.__dataclass_fields__) - {"schema_version", "key"},
            set(changes))
        for field, value in changes.items():
            with self.subTest(field=field):
                shown = (replace(first, **{field: value}), second)
                self.assertNotEqual(first, shown[0])
                self.assert_kept(self.release(rows=shown), UNKNOWN)

    def test_fewer_or_more_rows_than_stored_release_nothing(self):
        extra = replace(self.rows[0], key="dashboard:e")
        for name, shown in (
            ("one key not shown", self.rows[:1]),
            ("one key too many", (*self.rows, extra)),
            ("one key twice", (*self.rows, self.rows[0])),
        ):
            with self.subTest(name):
                self.assert_kept(self.release(rows=shown), UNKNOWN)

    def test_one_of_two_keys_already_gone_releases_nothing(self):
        self.edit(lambda records: records.remove(self.stored(own=True)[0]))
        left = self.store.state_path.read_bytes()
        self.assertIs(UNKNOWN, self.release())
        self.assertEqual(left, self.store.state_path.read_bytes())
        self.assertEqual([], self.events)

    def test_a_row_that_moved_to_another_task_is_not_gone(self):
        def move(records):
            for row in records:
                if row["key"] in KEYS:
                    row["task_id"] = "task-x"

        self.edit(move)
        self.before = self.store.state_path.read_bytes()
        self.assert_kept(self.release(), UNKNOWN)

    def test_ordinary_locks_are_not_released(self):
        other = _owner("b")
        self.assert_kept(
            self.release(owner=other, rows=self.rows_of(other.task_id)), UNCHANGED)

    def test_a_hold_beside_an_ordinary_lock_is_not_released(self):
        def loosen(records):
            next(row for row in records if row["key"] == KEYS[1])[
                "conflict_hold"] = False

        self.edit(loosen)
        self.before = self.store.state_path.read_bytes()
        rows = self.rows_of(self.owner.task_id)
        self.assertEqual([True, False], [row.conflict_hold for row in rows])
        self.assert_kept(self.release(rows=rows), UNCHANGED)

    def test_another_owner_releases_nothing(self):
        for field in ("owner_id", "task_id", "plan_id", "operation_id",
                      "attempt_id"):
            with self.subTest(field=field):
                other = replace(self.owner, **{field: "other"})
                self.assert_kept(self.release(owner=other), UNCHANGED)

    def test_an_empty_release_is_an_error_before_any_read(self):
        seen = self.fail_at("never")
        with self.assertRaises(LockOwnershipError):
            self.release(rows=())
        self.assertEqual([], seen)

    # Failures. The rows are read again, in a transaction of its own.

    def test_a_failure_before_the_new_file_leaves_the_hold(self):
        for stage in ("before_state_read", "during_conflict_hold_release",
                      "before_state_write", "before_state_replace"):
            with self.subTest(stage=stage):
                seen = self.fail_at(stage)
                self.assert_kept(self.release(), UNCHANGED)
                self.assertEqual("before_state_read", seen[-1])
        self.store._fault_hook = None
        self.assertIs(RELEASED, self.release())

    def assert_gone_unconfirmed(self, result):
        self.assertIs(GONE_UNCONFIRMED, result)
        self.assertEqual([], self.stored(own=True))
        self.assertEqual(self.others, self.stored(own=False))
        self.assertEqual([], self.events)

    def test_a_failure_after_the_new_file_is_gone_but_not_confirmed(self):
        self.fail_at("after_state_replace")
        self.assert_gone_unconfirmed(self.release())

    def test_an_unexpected_error_is_answered_the_same_way(self):
        for error in (RuntimeError, ValueError):
            for stage, expected in (("before_state_replace", UNCHANGED),
                                    ("after_state_replace", GONE_UNCONFIRMED)):
                with self.subTest(error=error.__name__, stage=stage):
                    self.fail_at(stage, error=error)
                    self.assertIs(expected, self.release())
                    self.assertEqual([], self.events)
                    self.store._fault_hook = None
                    self.store.state_path.write_bytes(self.before)

    def test_both_reads_hold_the_lock_of_the_store(self):
        held = []

        def hook(name):
            if name == "before_state_read":
                with open(self.store.transaction_path, "a+b") as other:
                    try:
                        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        held.append(False)
                    except BlockingIOError:
                        held.append(True)
            if name == "before_state_replace":
                raise OSError("synthetic lock failure")

        self.store._fault_hook = hook
        self.assertIs(UNCHANGED, self.release())
        self.assertEqual([True, True], held)

    def test_a_failed_sync_of_the_folder_is_gone_but_not_confirmed(self):
        real = os.fsync

        def sync(descriptor):
            if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise OSError("synthetic folder sync failure")
            real(descriptor)

        with patch.object(locks_module.os, "fsync", sync):
            self.assert_gone_unconfirmed(self.release())

    def test_a_failed_unlock_is_gone_but_not_confirmed(self):
        real, failed = fcntl.flock, []

        def flock(descriptor, operation):
            real(descriptor, operation)
            if operation == fcntl.LOCK_UN and not failed:
                failed.append(operation)
                raise OSError("synthetic unlock failure")

        with patch.object(locks_module.fcntl, "flock", flock):
            self.assert_gone_unconfirmed(self.release())

    def test_a_second_read_that_fails_is_unknown(self):
        def fail():
            raise OSError("synthetic second read failure")

        for stage in ("before_state_replace", "after_state_replace"):
            with self.subTest(stage=stage):
                self.fail_at(stage, then=fail)
                self.assertIs(UNKNOWN, self.release())
                self.assertEqual([], self.events)
                self.store._fault_hook = None
                self.store.state_path.write_bytes(self.before)

    def test_a_damaged_lock_file_is_unknown(self):
        self.store.state_path.write_text("{", encoding="utf-8")
        self.assertIs(UNKNOWN, self.release())
        self.assertEqual("{", self.store.state_path.read_text(encoding="utf-8"))
        self.assertEqual([], self.events)

    def test_rows_that_changed_before_the_second_read_are_unknown(self):
        def one_gone(records):
            del records[0]

        def one_changed(records):
            records[0]["acquired_at"] = "2026-08-04T11:59:59Z"

        def new_generation(records):
            records[0]["generation"] = max(row["generation"] for row in records) + 1

        for change in (one_gone, one_changed, new_generation):
            with self.subTest(change=change.__name__):
                self.store._fault_hook = None
                self.store.state_path.write_bytes(self.before)
                state = self.state()
                state["next_generation"] += 5
                self.store.state_path.write_text(json.dumps(state), encoding="utf-8")
                self.fail_at("before_state_replace",
                             then=lambda change=change: self.edit(change))
                self.assertIs(UNKNOWN, self.release())
                self.assertEqual([], self.events)

    # The event, a repeated release, and a restart.

    def test_a_failing_event_does_not_change_a_confirmed_release(self):
        def sink(_event):
            raise OSError("synthetic event failure")

        self.store.event_sink = sink
        self.assertIs(RELEASED, self.release())
        self.assertEqual([], self.stored(own=True))

    def test_a_second_release_finds_nothing_and_writes_nothing(self):
        self.release()
        self.events.clear()
        after = self.store.state_path.read_bytes()
        self.assertIs(GONE_UNCONFIRMED, self.release())
        self.assertEqual(after, self.store.state_path.read_bytes())
        self.assertEqual([], self.events)

    def test_after_a_restart_only_the_stored_file_counts(self):
        self.fail_at("after_state_replace")
        self.assertIs(GONE_UNCONFIRMED, self.release())
        new_file = self.store.state_path.read_bytes()
        for name, content, expected in (
            ("the new file stayed", new_file, GONE_UNCONFIRMED),
            ("the old file came back", self.before, RELEASED),
        ):
            with self.subTest(name):
                self.store = DurableLockStore(self.root)
                self.store.state_path.write_bytes(content)
                self.assertIs(expected, self.release())
                self.assertEqual([], self.stored(own=True))
                self.assertEqual(self.others, self.stored(own=False))


if __name__ == "__main__":
    unittest.main()
