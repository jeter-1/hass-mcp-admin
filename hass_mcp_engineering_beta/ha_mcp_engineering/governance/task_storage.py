"""Crash-safe versioned persistence for durable execution tasks."""

from __future__ import annotations

import asyncio
from copy import copy
from bisect import insort
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
from fnmatch import filter as matching
from functools import partial
import json
import os
from pathlib import Path
import re
import threading
from typing import Any, Callable

from .storage import (
    NOTHING_SET_ASIDE,
    PlanRecordEvidence,
    SetAsideRecords,
    TerminalRecordMemo,
    _read_record_text,
    file_stamp,
    known_gone,
    move_to_quarantine,
    quarantine_listing,
)
from .task_models import (
    ExecutionTask,
    ExecutionTaskState,
    TERMINAL_TASK_STATES,
)


TASK_NAMESPACE = "execution-tasks-v1"
TASK_ID = re.compile(r"^[a-f0-9]{32}$")
PLAN_ID = re.compile(r"^[a-f0-9]{32}$")
F3_EXECUTION_AUTHORITY = "f3_child_sequence"


class ExecutionTaskStorageError(RuntimeError):
    pass


def listed_names(folder: Path, pattern: str) -> list[str]:
    """HAMCP-878: the names a ``glob`` of this folder gives, in order.

    ``Path.glob`` hides a listing that fails, also one that fails half way: the
    folder then looks empty. Here the ``OSError`` goes to the caller.
    """

    with os.scandir(folder) as entries:
        return sorted(matching([entry.name for entry in entries], pattern))


class TaskHealthSnapshotSuperseded(ExecutionTaskStorageError):
    """A cooperative health read lost its optimistic source fence."""


_TASK_NAVIGATION_FIELDS = (
    "_entries", "_ordered_keys", "_nonterminal_ids", "_nonterminal_keys",
    "_f3_nonterminal_ids", "_f3_nonterminal_keys", "_task_by_plan",
    "_task_by_idempotency", "_expected_nonterminal_count", "_total_event_count",
    "_manual_review_count", "_legacy_task_count", "_legacy_active_task_count",
    "_expected_nonterminal_signature", "_expected_f3_nonterminal_signature",
    "_indexed_names", "_passed_over",
)


@dataclass(frozen=True)
class TaskNavigationEntry:
    """Non-authoritative task metadata for bounded navigation only."""

    task_id: str
    plan_id: str
    idempotency_key: str
    created_at: str
    updated_at: str
    completed_at: str | None
    state: str
    terminal: bool
    event_count: int
    execution_authority: str | None
    terminal_outcome: str | None = None
    # HAMCP-792: (inode, size, mtime_ns, ctime_ns) of the record file, taken
    # before the read this row came from. ``None`` is never current.
    stamp: tuple[int, int, int, int] | None = field(
        default=None, compare=False, repr=False
    )

    @property
    def order_key(self) -> tuple[float, str]:
        try:
            created = datetime.fromisoformat(self.created_at).timestamp()
        except (TypeError, ValueError):
            created = 0.0
        return (-created, self.task_id)


class ExecutionTaskRepository:
    def __init__(
        self,
        root: str | Path,
        *,
        retention_days: int = 90,
        fault_hook: Callable[[str], None] | None = None,
        set_aside: SetAsideRecords = NOTHING_SET_ASIDE,
    ):
        self.governance_root = Path(root)
        self.root = self.governance_root / TASK_NAMESPACE
        self.quarantine = self.root / "quarantine"
        self.transaction_path = self.root / ".transaction.lock"
        self.retention_days = retention_days
        self._set_aside = set_aside
        # HAMCP-777: the (plan, task) of every record this process could not
        # use, or None for a file name that says neither. Only a new start
        # forgets one.
        self._unusable: set[tuple[str, str] | None] = set()
        self._unmoved: set[str] = set()
        self._counted: set[str] = set()
        # HAMCP-830: not usable when last read.
        self._lost: set[str] = set()
        self.corruption_count = len(set_aside.bad_tasks)
        # HAMCP-097: bumped by every quarantine; see ChangePlanRepository.
        self.quarantine_generation = 0
        self.quarantine_outcomes = {"moved": 0, "removed": 0, "failed": 0}
        self.write_failures = 0
        self.event_write_failures = 0
        self.materialization_failures = 0
        self.rehydration_attempts = 0
        self._fault_hook = fault_hook
        self._lock = threading.RLock()
        self._entries: dict[str, TaskNavigationEntry] = {}
        self._ordered_keys: list[tuple[float, str]] = []
        self._nonterminal_ids: set[str] = set()
        self._nonterminal_keys: list[tuple[float, str]] = []
        self._f3_nonterminal_ids: set[str] = set()
        self._f3_nonterminal_keys: list[tuple[float, str]] = []
        self._task_by_plan: dict[str, str] = {}
        self._task_by_idempotency: dict[str, str] = {}
        self._expected_nonterminal_count = 0
        self._expected_nonterminal_signature = (0, 0, 0)
        self._expected_f3_nonterminal_signature = (0, 0, 0)
        self._total_event_count = 0
        self._manual_review_count = 0
        self._legacy_task_count = 0
        self._legacy_active_task_count = 0
        # HAMCP-738 D2-F1: the store-root file name each indexed row was
        # read from or written to.
        self._indexed_names: dict[str, str] = {}
        # HAMCP-829: files left out of the index, with the stamp they had;
        # ``None`` for one that could not be read.
        self._passed_over: dict[str, tuple[int, int, int, int] | None] = {}
        self.name_check_count = 0
        self.generation = 0
        self.index_rebuild_count = 0
        self.index_update_count = 0
        self.index_invalidation_count = 0
        self.records_deserialized = 0
        self.terminal_records_deserialized = 0
        self.full_history_scan_count = 0
        self.health_record_memo = TerminalRecordMemo()
        self._observed_directory_token: tuple[int, int] | None = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.quarantine.mkdir(parents=True, exist_ok=True)
            self.transaction_path.touch(exist_ok=True)
        except OSError as exc:
            raise ExecutionTaskStorageError(
                "Unable to initialize execution-task storage"
            ) from exc
        self.rebuild_navigation_index()

    @staticmethod
    def _navigation_entry(
        task: ExecutionTask,
        stamp: tuple[int, int, int, int] | None = None,
    ) -> TaskNavigationEntry:
        return TaskNavigationEntry(
            task_id=task.task_id,
            plan_id=task.plan_id,
            idempotency_key=task.idempotency_key,
            created_at=task.created_at,
            updated_at=task.updated_at,
            completed_at=task.completed_at,
            state=task.state.value,
            terminal=task.state in TERMINAL_TASK_STATES,
            event_count=len(task.events),
            execution_authority=(
                str(task.legacy_projection.get("execution_authority"))
                if task.legacy_projection.get("execution_authority")
                is not None
                else None
            ),
            terminal_outcome=task.terminal_outcome,
            stamp=stamp,
        )

    @staticmethod
    def _record_stamp(path: Path) -> tuple[int, int, int, int] | None:
        """HAMCP-792: the record file's identity and change stamp, or None."""

        return file_stamp(path)

    @staticmethod
    def _saved_stamp(
        written: os.stat_result | None, path: Path
    ) -> tuple[int, int, int, int] | None:
        """HAMCP-792 R774-06: the stamp of the record ``save`` just wrote.

        Taken right after the replace and kept only when the file at the
        path is still the one written: same inode, size and mtime as the
        temporary file's ``fstat``. Otherwise, or when either stat failed,
        None: the next ``indexed_tasks`` reads the record again. A same-size
        rewrite that restores the mtime between the replace and this stat
        is not detected.
        """

        if written is None:
            return None
        try:
            after = os.stat(path)
        except OSError:
            return None
        if (after.st_ino, after.st_size, after.st_mtime_ns) != (
            written.st_ino, written.st_size, written.st_mtime_ns
        ):
            return None
        return (
            after.st_ino, after.st_size, after.st_mtime_ns,
            after.st_ctime_ns,
        )

    @staticmethod
    def _identifier_signature(values: set[str]) -> tuple[int, int, int]:
        numeric = tuple(int(value, 16) for value in values)
        xor = 0
        for value in numeric:
            xor ^= value
        return (len(numeric), sum(numeric), xor)

    def _refresh_expected_nonterminal_signature(self) -> None:
        self._expected_nonterminal_signature = self._identifier_signature(
            self._nonterminal_ids
        )
        self._expected_f3_nonterminal_signature = (
            self._identifier_signature(self._f3_nonterminal_ids)
        )

    def _remove_entry(self, task_id: str) -> None:
        self._indexed_names.pop(task_id, None)
        entry = self._entries.pop(task_id, None)
        if entry is None:
            return
        try:
            self._ordered_keys.remove(entry.order_key)
        except ValueError:
            self.index_invalidation_count += 1
        self._nonterminal_ids.discard(task_id)
        if not entry.terminal:
            self._expected_nonterminal_count -= 1
            self._nonterminal_keys.remove(entry.order_key)
            if entry.execution_authority == F3_EXECUTION_AUTHORITY:
                self._f3_nonterminal_ids.discard(task_id)
                self._f3_nonterminal_keys.remove(entry.order_key)
        self._total_event_count -= entry.event_count
        if entry.state == ExecutionTaskState.MANUAL_REVIEW_REQUIRED.value:
            self._manual_review_count -= 1
        if entry.execution_authority != F3_EXECUTION_AUTHORITY:
            self._legacy_task_count -= 1
            if not entry.terminal:
                self._legacy_active_task_count -= 1
        if self._task_by_plan.get(entry.plan_id) == task_id:
            self._task_by_plan.pop(entry.plan_id, None)
        if self._task_by_idempotency.get(entry.idempotency_key) == task_id:
            self._task_by_idempotency.pop(entry.idempotency_key, None)
        self._refresh_expected_nonterminal_signature()

    def _put_entry(
        self, task: ExecutionTask, *, count_update: bool = True,
        name: str | None = None,
        stamp: tuple[int, int, int, int] | None = None,
    ) -> None:
        self._remove_entry(task.task_id)
        entry = self._navigation_entry(task, stamp)
        self._entries[task.task_id] = entry
        self._indexed_names[task.task_id] = (
            name or f"{task.plan_id}.{task.task_id}.json"
        )
        self._task_by_plan[task.plan_id] = task.task_id
        self._task_by_idempotency[task.idempotency_key] = task.task_id
        insort(self._ordered_keys, entry.order_key)
        if not entry.terminal:
            self._nonterminal_ids.add(task.task_id)
            insort(self._nonterminal_keys, entry.order_key)
            self._expected_nonterminal_count += 1
            if entry.execution_authority == F3_EXECUTION_AUTHORITY:
                self._f3_nonterminal_ids.add(task.task_id)
                insort(self._f3_nonterminal_keys, entry.order_key)
        self._total_event_count += entry.event_count
        if entry.state == ExecutionTaskState.MANUAL_REVIEW_REQUIRED.value:
            self._manual_review_count += 1
        if entry.execution_authority != F3_EXECUTION_AUTHORITY:
            self._legacy_task_count += 1
            if not entry.terminal:
                self._legacy_active_task_count += 1
        self._refresh_expected_nonterminal_signature()
        if count_update:
            self.generation += 1
            self.index_update_count += 1

    @property
    def set_aside(self) -> SetAsideRecords:
        return self._set_aside

    def unusable_records(self) -> tuple[tuple[str, str] | None, ...]:
        """HAMCP-777: (plan, task) of records not usable since the start.

        ``None`` stands for a file whose name says neither.
        """

        with self._lock:
            return tuple(sorted(
                self._unusable, key=lambda item: item or ("", "")
            ))

    def is_unlisted(self, plan_id: str) -> bool:
        """HAMCP-830: whether this plan's task was not usable when last read."""

        return plan_id in self.unlisted_plan_ids()

    def unlisted_plan_ids(self) -> frozenset[str]:
        """The plans of those records, by file name and by what one holds."""

        with self._lock:
            if not self._lost:
                return frozenset()
            return frozenset(
                stem.partition(".")[0] for stem in self._lost
            ).union(
                self._entries[task_id].plan_id
                for task_id, name in self._indexed_names.items()
                if name.removesuffix(".json") in self._lost
                and task_id in self._entries
            )

    def _note_unusable(self, path: Path) -> None:
        """Note a record that cannot be used, and count it once."""

        self._unusable.add(self._name_ids(path.name))
        self._lost.add(path.stem)
        if path.stem not in self._counted:
            self._counted.add(path.stem)
            self.corruption_count += 1

    def _left_out(self, name: str) -> bool:
        return name.partition(".")[0] in self._set_aside.plan_ids

    def _refuse_set_aside(self, *, plan_id: str = "", task_id: str = "") -> None:
        if (
            plan_id in self._set_aside.plan_ids
            or task_id in self._set_aside.task_ids
        ):
            raise ExecutionTaskStorageError(
                "Execution-task record is set aside"
            )

    def _record_paths(self) -> list[Path]:
        return [
            path for path in sorted(self.root.glob("*.json"))
            if not self._left_out(path.name)
        ]

    def _directory_token(self) -> tuple[int, int]:
        try:
            state = self.root.stat()
        except OSError as exc:
            raise ExecutionTaskStorageError(
                "Unable to inspect execution-task storage generation"
            ) from exc
        return (state.st_mtime_ns, state.st_ctime_ns)

    def _record_names(self) -> set[str]:
        """HAMCP-738 D2-F1: the store root's task file names, names only.

        The same names ``_record_paths`` globs; no record is opened. Counted
        in ``name_check_count``.
        """

        self.name_check_count += 1
        try:
            with os.scandir(self.root) as entries:
                return {
                    entry.name for entry in entries
                    if entry.name.endswith(".json")
                    and not self._left_out(entry.name)
                }
        except OSError as exc:
            raise ExecutionTaskStorageError(
                "Unable to inspect execution-task storage names"
            ) from exc

    def _mark_navigation_current(self) -> None:
        self._observed_directory_token = self._directory_token()

    def _directory_token_current(self) -> bool:
        """HAMCP-875: whether no directory change is unseen.

        As in the plan store (HAMCP-738 D1a): this store may refresh the token
        after its own removal only when the token was current before it.
        Otherwise the refresh would also certify another writer's change that
        the index has never read. A token that cannot be read leaves the index
        stale, also when the removal then does not move the directory times.

        As in the plan store, only this process is kept out between the check
        and the refresh. Retention runs once, while the one add-on process
        starts; a same-name replacement by a second process is not covered.
        """

        try:
            return self._observed_directory_token == self._directory_token()
        except ExecutionTaskStorageError:
            self._observed_directory_token = None
            return False

    def _refresh_after_own_edit(self, current: bool) -> None:
        """Re-mark the index current after an own removal, if it was before.

        A token that cannot be read leaves the index stale, never current.
        """

        if not current:
            return
        try:
            self._mark_navigation_current()
        except ExecutionTaskStorageError:
            self._observed_directory_token = None

    def rebuild_navigation_index(self) -> dict[str, int]:
        """Deep-audit tasks and rebuild navigation from persisted authority.

        HAMCP-738 D2-F1: a record that fails to read and stays in the store
        root is not indexed; a corrupt record leaves for the quarantine.
        HAMCP-829: the one that stays is passed over until it changes (see
        ``_names_moved``).
        """

        with self._lock:
            self._indexed_names.clear()
            self._passed_over.clear()
            self._entries.clear()
            self._ordered_keys.clear()
            self._nonterminal_ids.clear()
            self._nonterminal_keys.clear()
            self._f3_nonterminal_ids.clear()
            self._f3_nonterminal_keys.clear()
            self._task_by_plan.clear()
            self._task_by_idempotency.clear()
            self._expected_nonterminal_count = 0
            self._total_event_count = 0
            self._manual_review_count = 0
            self._legacy_task_count = 0
            self._legacy_active_task_count = 0
            self._refresh_expected_nonterminal_signature()
            before = self.records_deserialized
            paths = self._record_paths()
            misnamed: list[tuple[Path, Any, ExecutionTask]] = []
            for path in paths:
                stamp = self._record_stamp(path)
                try:
                    task = self._load(path, own_identity=False)
                except ExecutionTaskStorageError as exc:
                    if not known_gone(path):
                        self._pass_over(path, stamp, exc)
                    continue
                if task is None:
                    continue
                if path.name != self._record_name(task):
                    misnamed.append((path, stamp, task))
                    continue
                self._put_new_entry(task, path.name, stamp)
            self._put_misnamed(misnamed)
            self.generation += 1
            self.index_rebuild_count += 1
            self._mark_navigation_current()
            return {
                "records_enumerated": len(paths),
                "records_deserialized": self.records_deserialized - before,
                "indexed_records": len(self._entries),
                "nonterminal_records": len(self._nonterminal_ids),
            }

    @staticmethod
    def _record_name(task: ExecutionTask) -> str:
        return f"{task.plan_id}.{task.task_id}.json"

    @staticmethod
    def _name_ids(name: str) -> tuple[str, str] | None:
        """The plan id and task id in a file name, or ``None`` without them."""

        plan_id, _, task_id = name.removesuffix(".json").partition(".")
        if PLAN_ID.fullmatch(plan_id) and TASK_ID.fullmatch(task_id):
            return plan_id, task_id
        return None

    def _pass_over(self, path: Path, stamp: Any, exc: Exception) -> None:
        """Note a file that stays out of the index until it changes."""

        self._passed_over[path.name] = (
            None if isinstance(exc.__cause__, OSError) else stamp
        )

    def _put_new_entry(
        self, task: ExecutionTask, name: str, stamp: Any
    ) -> None:
        """Index one record of a scan; two owners of one thing are refused."""

        if (
            task.task_id in self._entries
            or task.plan_id in self._task_by_plan
            or task.idempotency_key in self._task_by_idempotency
        ):
            raise ExecutionTaskStorageError(
                "Execution-task ownership is ambiguous"
            )
        self._put_entry(task, count_update=False, name=name, stamp=stamp)

    def _put_misnamed(
        self, misnamed: list[tuple[Path, Any, ExecutionTask]]
    ) -> None:
        """HAMCP-829: the files that hold another identity than their name.

        A copy of a record that is also there under its own name owns
        nothing. Any other one still owns the plan and the key inside it, so
        that no second task can start for them.
        """

        for path, stamp, task in misnamed:
            if (
                self._name_ids(path.name) is not None
                and self._indexed_names.get(task.task_id)
                == self._record_name(task)
            ):
                self._passed_over[path.name] = stamp
            else:
                self._put_new_entry(task, path.name, stamp)

    def _navigation_index_stale(self) -> bool:
        return bool(
            self._observed_directory_token != self._directory_token()
            or len(self._ordered_keys) != len(self._entries)
            or len(self._task_by_plan) != len(self._entries)
            or len(self._task_by_idempotency) != len(self._entries)
            or len(self._nonterminal_ids)
            != self._expected_nonterminal_count
            or len(self._nonterminal_keys)
            != self._expected_nonterminal_count
            or self._identifier_signature(self._nonterminal_ids)
            != self._expected_nonterminal_signature
            or self._identifier_signature(
                {task_id for _, task_id in self._nonterminal_keys}
            )
            != self._expected_nonterminal_signature
            or not self._f3_nonterminal_ids.issubset(
                self._nonterminal_ids
            )
            or len(self._f3_nonterminal_keys)
            != len(self._f3_nonterminal_ids)
            or self._identifier_signature(self._f3_nonterminal_ids)
            != self._expected_f3_nonterminal_signature
            or self._identifier_signature(
                {task_id for _, task_id in self._f3_nonterminal_keys}
            )
            != self._expected_f3_nonterminal_signature
            or any(
                task_id not in self._entries
                or self._entries[task_id].terminal
                or self._entries[task_id].execution_authority
                != F3_EXECUTION_AUTHORITY
                for task_id in self._f3_nonterminal_ids
            )
            # HAMCP-738 D2-F1: the directory stamp can be taken after a file
            # the index never read (a failed load, or an external write
            # before a save re-stamps), so the names must match too.
            or len(self._indexed_names) != len(self._entries)
            or self._names_moved()
        )

    def _names_moved(self) -> bool:
        """Whether the files are not the ones that the index was built from.

        HAMCP-829: a file that cannot be used and stays in the store root is
        not indexed. It keeps the index stale only when it changed, or when
        one that could not be read is readable again. One bad file must not
        make every read decode every record again.
        """

        names = self._record_names()
        indexed = set(self._indexed_names.values())
        if names - indexed != set(self._passed_over) or not indexed <= names:
            return True
        for name, stamp in self._passed_over.items():
            path = self.root / name
            if stamp is not None:
                if self._record_stamp(path) != stamp:
                    return True
                continue
            try:
                path.read_bytes()
            except OSError:
                continue
            return True
        return False

    def _ensure_navigation_index(self) -> None:
        if self._navigation_index_stale():
            self.index_invalidation_count += 1
            self.rebuild_navigation_index()

    def nonterminal_task_ids(self) -> tuple[str, ...]:
        with self._lock:
            self._ensure_navigation_index()
            return tuple(task_id for _, task_id in self._nonterminal_keys)

    def manual_review_task_ids(self) -> tuple[str, ...]:
        """HAMCP-253: IDs of manual-review tasks, with no storage side effect.

        A current navigation index answers directly. A stale one is never
        rebuilt here, because a rebuild loads every record with quarantine
        enabled; the records are read as stored instead and an unreadable
        one is left in place and omitted (R1-M1).
        """

        with self._lock:
            if not self._navigation_index_stale():
                return tuple(sorted(
                    task_id for task_id, entry in self._entries.items()
                    if entry.state
                    == ExecutionTaskState.MANUAL_REVIEW_REQUIRED.value
                ))
            task_ids: list[str] = []
            for path in self._record_paths():
                try:
                    task = self._load(
                        path, quarantine_corrupt=False, inspect=True
                    )
                except ExecutionTaskStorageError:
                    continue
                if (
                    task is not None
                    and task.state == ExecutionTaskState.MANUAL_REVIEW_REQUIRED
                ):
                    task_ids.append(task.task_id)
            return tuple(sorted(task_ids))

    def f3_nonterminal_task_ids(self, *, limit: int) -> tuple[str, ...]:
        """Return bounded F3-authority navigation without mixed-task scans.

        The in-memory index is non-authoritative scheduling evidence. Callers
        must reload each task and the corresponding F3 authority before use.
        A namespace larger than its independently reviewed F3 bound fails
        closed instead of silently making tail tasks unreachable.
        """

        if type(limit) is not int or limit < 1:
            raise ExecutionTaskStorageError(
                "F3 nonterminal navigation limit is invalid"
            )
        with self._lock:
            self._ensure_navigation_index()
            if len(self._f3_nonterminal_keys) > limit:
                raise ExecutionTaskStorageError(
                    "F3 nonterminal namespace exceeds navigation bound"
                )
            return tuple(
                task_id for _, task_id in self._f3_nonterminal_keys
            )

    def f3_task_ids(self) -> tuple[str, ...]:
        """HAMCP-738 D2 (D2-3): every F3-authority parent, terminal or not.

        Navigation only, from the index (rebuilt once when stale), in
        ``task_id`` order. Callers reload each task before use.
        """

        with self._lock:
            self._ensure_navigation_index()
            return tuple(sorted(
                task_id for task_id, entry in self._entries.items()
                if entry.execution_authority == F3_EXECUTION_AUTHORITY
            ))

    def indexed_tasks(
        self, *, f3: bool = False, nonterminal: bool = False,
    ) -> list[ExecutionTask]:
        """HAMCP-738 D2: the indexed tasks a ``list()`` caller filtered for.

        Only the rows the filters name are read, in ``task_id`` order. A
        record that no longer reads is skipped as ``list()`` skips it: a
        corrupt one is quarantined, an unreadable or vanished one is left
        out. Callers keep their own filters on the tasks read.

        HAMCP-792: a record rewritten in place moves neither the directory
        stamp nor the file names, so each row the filters exclude is stat-ed
        and read again when its file stamp moved; the row then follows the
        record before filtering. An unchanged excluded row costs one stat.
        HAMCP-814: a record read here whose task or plan identifier is not
        its row's raises, as ``load_listed`` does.
        """

        def wanted(entry: TaskNavigationEntry) -> bool:
            return (
                not f3 or entry.execution_authority == F3_EXECUTION_AUTHORITY
            ) and (not nonterminal or not entry.terminal)

        with self._lock:
            self._ensure_navigation_index()
            tasks: dict[str, ExecutionTask] = {}
            for entry in tuple(self._entries.values()):
                if wanted(entry):
                    continue
                path = self._path(entry.task_id, plan_id=entry.plan_id)
                stamp = self._record_stamp(path)
                if stamp is not None and stamp == entry.stamp:
                    continue
                task = self._read_indexed(entry, path)
                if task is None:
                    continue
                current = self._navigation_entry(task, stamp)
                if current == entry:
                    self._entries[entry.task_id] = current
                else:
                    self._put_entry(task, name=path.name, stamp=stamp)
                    self.index_invalidation_count += 1
                if wanted(current):
                    tasks[task.task_id] = task
            for entry in tuple(self._entries.values()):
                if not wanted(entry) or entry.task_id in tasks:
                    continue
                task = self._read_indexed(
                    entry, self._path(entry.task_id, plan_id=entry.plan_id)
                )
                if task is not None:
                    tasks[task.task_id] = task
            return [tasks[task_id] for task_id in sorted(tasks)]

    def _read_indexed(
        self, entry: TaskNavigationEntry, path: Path
    ) -> ExecutionTask | None:
        self.rehydration_attempts += 1
        try:
            task = self._load(path, own_identity=False)
        except ExecutionTaskStorageError:
            return None
        if task is not None and (
            task.task_id != entry.task_id or task.plan_id != entry.plan_id
        ):
            raise ExecutionTaskStorageError(
                "Execution-task record identity changed"
            )
        return task

    def select_listed(
        self, *, state: str = "", terminal_outcome: str = "",
        plan_id: str = "",
    ) -> tuple[TaskNavigationEntry, ...]:
        """HAMCP-738 D2: the index rows a task list matches, in list order.

        The order is ``list()``'s: the stored ``created_at`` string
        descending, then ``task_id`` ascending. No record is read; a stale
        index is rebuilt first, and that rebuild refuses ambiguous
        ownership as ``list()`` does.
        """

        with self._lock:
            self._ensure_navigation_index()
            rows = [
                entry for entry in self._entries.values()
                if (not state or entry.state == state)
                and (
                    not terminal_outcome
                    or entry.terminal_outcome == terminal_outcome
                )
                and (not plan_id or entry.plan_id == plan_id)
            ]
        rows.sort(key=lambda entry: entry.task_id)
        rows.sort(key=lambda entry: entry.created_at, reverse=True)
        return tuple(rows)

    def load_listed(self, entry: TaskNavigationEntry) -> ExecutionTask | None:
        """HAMCP-738 D2: read one row ``select_listed`` returned.

        ``None`` when the row no longer reads as the task the index named:
        the file is gone, or it is corrupt, in which case it is quarantined
        and dropped from the index exactly as ``list()`` would. The caller
        then selects again.
        """

        with self._lock:
            self.rehydration_attempts += 1
            try:
                task = self._load(
                    self._path(entry.task_id, plan_id=entry.plan_id),
                    own_identity=False,
                )
            except ExecutionTaskStorageError as exc:
                if isinstance(exc.__cause__, OSError):
                    raise
                return None
            if task is None:
                # Gone since the index was read: the next selection must not
                # trust this row again.
                self._remove_entry(entry.task_id)
                self.generation += 1
                self.index_invalidation_count += 1
                return None
            if task.task_id != entry.task_id or task.plan_id != entry.plan_id:
                raise ExecutionTaskStorageError(
                    "Execution-task record identity changed"
                )
            if (task.state.value, task.terminal_outcome, task.created_at) != (
                entry.state, entry.terminal_outcome, entry.created_at
            ):
                # HAMCP-738 D2-F2 (page-filter half): rewritten in place
                # since the index read it, so the row may no longer match
                # the filter or its place. The row follows the record and
                # the caller selects again.
                self._put_entry(task)
                self.index_invalidation_count += 1
                return None
            return task

    def list_nonterminal(self) -> list[ExecutionTask]:
        tasks: list[ExecutionTask] = []
        for task_id in self.nonterminal_task_ids():
            task = self.get(task_id)
            if task is not None and task.state not in TERMINAL_TASK_STATES:
                tasks.append(task)
        return tasks

    def navigation_metrics(self, *, validated: bool = False) -> dict[str, int]:
        with self._lock:
            if not validated:
                self._ensure_navigation_index()
            return {
                "generation": self.generation,
                "record_count": len(self._entries),
                "nonterminal_record_count": len(self._nonterminal_ids),
                "index_rebuild_count": self.index_rebuild_count,
                "index_update_count": self.index_update_count,
                "index_invalidation_count": self.index_invalidation_count,
                "records_deserialized": self.records_deserialized,
                "terminal_records_deserialized": (
                    self.terminal_records_deserialized
                ),
                "full_history_scan_count": self.full_history_scan_count,
                "legacy_task_count": self._legacy_task_count,
                "legacy_active_task_count": self._legacy_active_task_count,
            }

    @contextmanager
    def transaction(self):
        """Serialize task ownership and event appends across processes."""

        try:
            with self._lock:
                with open(self.transaction_path, "a+b") as handle:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                    try:
                        yield
                    finally:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except ExecutionTaskStorageError:
            raise
        except OSError as exc:
            raise ExecutionTaskStorageError(
                "Execution-task transaction failed"
            ) from exc

    def _path(
        self, task_id: str, *, plan_id: str | None = None
    ) -> Path:
        if not TASK_ID.fullmatch(task_id):
            raise ExecutionTaskStorageError(
                "Invalid execution-task identifier"
            )
        if plan_id is not None:
            if not PLAN_ID.fullmatch(plan_id):
                raise ExecutionTaskStorageError(
                    "Invalid execution-task plan identifier"
                )
            return self.root / f"{plan_id}.{task_id}.json"
        matches = sorted(self.root.glob(f"*.{task_id}.json"))
        if len(matches) > 1:
            raise ExecutionTaskStorageError(
                "Execution-task identifier is ambiguous"
            )
        if matches:
            self._refuse_set_aside(plan_id=matches[0].name.partition(".")[0])
        return (
            matches[0]
            if matches
            else self.root / f"missing.{task_id}.json"
        )

    def _inject(self, stage: str) -> None:
        if self._fault_hook is not None:
            self._fault_hook(stage)

    def save(self, task: ExecutionTask) -> None:
        try:
            task.validate()
        except (TypeError, ValueError, KeyError) as exc:
            self.materialization_failures += 1
            raise ExecutionTaskStorageError(
                "Execution-task materialization is invalid"
            ) from exc
        self._refuse_set_aside(plan_id=task.plan_id, task_id=task.task_id)
        path = self._path(task.task_id, plan_id=task.plan_id)
        temporary = path.with_suffix(
            f".tmp-{os.getpid()}-{threading.get_ident()}"
        )
        payload = json.dumps(
            task.to_dict(), sort_keys=True, separators=(",", ":")
        )
        try:
            with self.transaction():
                self._ensure_navigation_index()
                previous = self._load(path, quarantine_corrupt=False)
                if previous is None:
                    # New ownership still receives an authoritative full-store
                    # uniqueness check. Existing task transitions reload their
                    # exact authority and avoid terminal-history enumeration.
                    self._require_unique(task)
                if previous is not None:
                    self._require_append_only(previous, task)
                self._inject("before_task_write")
                with open(temporary, "x", encoding="utf-8") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                    try:
                        written = os.fstat(handle.fileno())
                    except OSError:
                        written = None
                self._inject("before_task_replace")
                os.replace(temporary, path)
                stamp = self._saved_stamp(written, path)
                directory_fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
                self._inject("after_task_replace")
                self._put_entry(task, name=path.name, stamp=stamp)
                self._mark_navigation_current()
        except ExecutionTaskStorageError as exc:
            if isinstance(exc.__cause__, OSError):
                self.write_failures += 1
                self.event_write_failures += 1
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        except OSError as exc:
            self.write_failures += 1
            self.event_write_failures += 1
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise ExecutionTaskStorageError(
                "Atomic execution-task write failed"
            ) from exc

    @classmethod
    def require_continuation(
        cls, earlier: ExecutionTask, stored: ExecutionTask
    ) -> None:
        """HAMCP-913: ``stored`` is ``earlier``, the same or further on."""

        cls._require_append_only(earlier, stored)

    @staticmethod
    def _require_append_only(
        previous: ExecutionTask, task: ExecutionTask
    ) -> None:
        immutable = (
            "task_id",
            "task_schema_version",
            "plan_id",
            "plan_hash",
            "operation",
            "target",
            "created_at",
            "execution_request_id",
            "idempotency_key",
        )
        if any(
            getattr(previous, field) != getattr(task, field)
            for field in immutable
        ):
            raise ExecutionTaskStorageError(
                "Execution-task immutable identity changed"
            )
        prior_events = [
            event.to_dict() for event in previous.events
        ]
        current_prefix = [
            event.to_dict()
            for event in task.events[: len(previous.events)]
        ]
        if prior_events != current_prefix:
            raise ExecutionTaskStorageError(
                "Execution-task event history is not append-only"
            )
        if len(task.events) < len(previous.events):
            raise ExecutionTaskStorageError(
                "Execution-task event history was truncated"
            )
        if (
            previous.maximum_post_dispatch_deadline is not None
            and task.maximum_post_dispatch_deadline
            != previous.maximum_post_dispatch_deadline
        ):
            raise ExecutionTaskStorageError(
                "Execution-task dispatch deadline changed"
            )

    def _require_unique(self, task: ExecutionTask) -> None:
        """New ownership must be unique (HAMCP-738 D2, ruling D2-1).

        The plan-id filename globs over the store root and the quarantine
        always run: a filename reserves its plan even when the payload no
        longer decodes. Beyond them a current index answers from its maps;
        only a stale index falls back to reading every record.
        """

        ownership_paths = sorted(
            self.root.glob(f"{task.plan_id}.*.json")
        ) + sorted(self.quarantine.glob(f"{task.plan_id}.*.corrupt"))
        if any(
            path != self._path(task.task_id, plan_id=task.plan_id)
            for path in ownership_paths
        ):
            # The filename itself durably reserves plan ownership even when a
            # corrupt payload cannot be deserialized safely.
            raise ExecutionTaskStorageError(
                "Execution-task ownership is already reserved"
            )
        if not self._navigation_index_stale():
            if self._task_by_plan.get(task.plan_id, task.task_id) != task.task_id or (
                self._task_by_idempotency.get(task.idempotency_key, task.task_id)
                != task.task_id
            ):
                raise ExecutionTaskStorageError(
                    "Execution-task ownership is not unique"
                )
            return
        for candidate in self._list_unlocked():
            if candidate.task_id == task.task_id:
                continue
            if (
                candidate.plan_id == task.plan_id
                or candidate.idempotency_key == task.idempotency_key
            ):
                raise ExecutionTaskStorageError(
                    "Execution-task ownership is not unique"
                )

    def get(self, task_id: str) -> ExecutionTask | None:
        if not TASK_ID.fullmatch(task_id):
            return None
        self._refuse_set_aside(task_id=task_id)
        with self._lock:
            self._ensure_navigation_index()
            self.rehydration_attempts += 1
            entry = self._entries.get(task_id)
            path = (
                self._path(task_id, plan_id=entry.plan_id)
                if entry is not None
                else self._path(task_id)
            )
            task = self._load(path)
            if task is None and entry is None and any(
                self.quarantine.glob(f"*.{task_id}.*.corrupt")
            ):
                raise ExecutionTaskStorageError(
                    "Execution-task identifier is quarantined"
                )
            if task is not None and entry is None:
                self._put_entry(task, name=path.name)
                self._mark_navigation_current()
            return task

    def read_for_inspection(
        self, task_id: str, *, allow_identity_mismatch: bool = False
    ) -> ExecutionTask | None:
        """HAMCP-253: read one task record as stored, with no side effects.

        Unlike ``get`` this never quarantines a corrupt record and never
        reads, rebuilds or writes the navigation index: the file is resolved
        by name alone, because a navigation rebuild loads every record with
        quarantine enabled (R1-M1). Two files for one identifier are
        ambiguous, and an identifier whose file is already quarantined is
        reported as a storage error, not as missing.

        HAMCP-953: a file whose name is not that of the record inside is
        refused. ``allow_identity_mismatch`` is only for a caller that shows
        the record.
        """
        if not TASK_ID.fullmatch(task_id):
            return None
        self._refuse_set_aside(task_id=task_id)
        with self._lock:
            path = self._path(task_id)
            task = self._load(path, quarantine_corrupt=False, inspect=True)
            if (
                task is not None
                and path.name != self._record_name(task)
                and not allow_identity_mismatch
            ):
                raise ExecutionTaskStorageError(
                    "Execution-task record identity is not its file name"
                )
            if task is None and any(
                self.quarantine.glob(f"*.{task_id}.*.corrupt")
            ):
                raise ExecutionTaskStorageError(
                    "Execution-task identifier is quarantined"
                )
            return task

    def plan_task_for_inspection(self, plan_id: str) -> ExecutionTask | None:
        """HAMCP-760: a plan's task as stored, with no side effects.

        For read-only callers that must establish that a plan owns no task.
        Unlike ``get_for_plan`` this never quarantines a corrupt record and
        never reads, rebuilds or writes the navigation index: the files are
        resolved by the plan-id filename globs over the store root and the
        quarantine. ``None`` means no file names this plan. A quarantined,
        ambiguous, unreadable or mismatched file is a storage error, never
        absence.
        """

        if not PLAN_ID.fullmatch(plan_id):
            return None
        self._refuse_set_aside(plan_id=plan_id)
        with self._lock:
            if any(self.quarantine.glob(f"{plan_id}.*.corrupt")):
                raise ExecutionTaskStorageError(
                    "Execution-task plan ownership is quarantined"
                )
            paths = sorted(self.root.glob(f"{plan_id}.*.json"))
            if not paths:
                return None
            if len(paths) > 1:
                raise ExecutionTaskStorageError(
                    "Execution-task plan ownership is ambiguous"
                )
            task = self._load(
                paths[0], quarantine_corrupt=False, inspect=True
            )
            if (
                task is None
                or task.plan_id != plan_id
                or paths[0] != self._path(task.task_id, plan_id=plan_id)
            ):
                raise ExecutionTaskStorageError(
                    "Execution-task plan ownership is corrupt"
                )
            return task

    def quarantine_listing(self) -> tuple[str, ...] | None:
        """Quarantined task names for health reuse; ``None`` when unknown."""
        with self._lock:
            return quarantine_listing(self.quarantine)

    def quarantined_plan_prefixes(self) -> frozenset[str] | None:
        """Plan identifiers that may own a quarantined task file.

        Health assembly only. The result is a superset of every
        ``get_for_plan`` quarantine match; ``None`` means unknown, and the
        caller then evaluates every plan against storage afresh.
        """

        with self._lock:
            try:
                names = [entry.name for entry in os.scandir(self.quarantine)]
            except FileNotFoundError:
                return frozenset()
            except OSError:
                return None
        return frozenset(
            name.split(".", 1)[0]
            for name in names
            if name.endswith(".corrupt")
        )

    def get_for_plan(self, plan_id: str) -> ExecutionTask | None:
        if not PLAN_ID.fullmatch(plan_id):
            return None
        self._refuse_set_aside(plan_id=plan_id)
        with self._lock:
            self._ensure_navigation_index()
            task_id = self._task_by_plan.get(plan_id)
            paths = (
                sorted(self.root.glob(f"{plan_id}.*.json"))
                if task_id is None
                else [self._path(task_id, plan_id=plan_id)]
            )
            quarantined = sorted(
                self.quarantine.glob(f"{plan_id}.*.corrupt")
            )
            if quarantined:
                raise ExecutionTaskStorageError(
                    "Execution-task plan ownership is quarantined"
                )
            if not paths:
                return None
            task = self._load(paths[0])
            if task is None or task.plan_id != plan_id:
                raise ExecutionTaskStorageError(
                    "Execution-task plan ownership is corrupt"
                )
            if task_id is None:
                self._put_entry(task, name=paths[0].name)
                self._mark_navigation_current()
            return task

    def get_for_idempotency(
        self, idempotency_key: str
    ) -> ExecutionTask | None:
        with self._lock:
            self._ensure_navigation_index()
            task_id = self._task_by_idempotency.get(idempotency_key)
            if task_id is None:
                matches = [
                    task
                    for task in self._list_unlocked()
                    if task.idempotency_key == idempotency_key
                ]
                if len(matches) > 1:
                    raise ExecutionTaskStorageError(
                        "Execution-task idempotency ownership is ambiguous"
                    )
                if not matches:
                    return None
                task = matches[0]
                self._put_entry(task)
                self._mark_navigation_current()
                return task
            entry = self._entries.get(task_id)
            if entry is None:
                raise ExecutionTaskStorageError(
                    "Execution-task idempotency ownership is invalid"
                )
            task = self._load(
                self._path(task_id, plan_id=entry.plan_id)
            )
            if task is None or task.idempotency_key != idempotency_key:
                raise ExecutionTaskStorageError(
                    "Execution-task idempotency ownership is corrupt"
                )
            return task

    def _load(
        self,
        path: Path,
        *,
        quarantine_corrupt: bool = True,
        before_quarantine: Callable[[], None] | None = None,
        evidence: dict[str, PlanRecordEvidence] | None = None,
        reuse_terminal: bool = False,
        own_identity: bool = True,
        inspect: bool = False,
    ) -> ExecutionTask | None:
        """Read one record file.

        HAMCP-777: a record that holds another identity than its file name is
        noted and refused, and the file stays as found (HAMCP-814).
        ``own_identity=False`` is for a reader that refuses it itself or
        indexes what the record owns. ``inspect`` only shows what is stored
        and notes nothing (HAMCP-253).
        """

        try:
            if evidence is None:
                text, observed = path.read_text(encoding="utf-8"), None
            else:
                text, observed = _read_record_text(path)
                reused = (
                    self.health_record_memo.lookup(observed)
                    if reuse_terminal else None
                )
                if reused is not None:
                    self._lost.discard(path.stem)
                    evidence[reused.task_id] = observed
                    return reused
            value = json.loads(text)
            task = ExecutionTask.from_dict(value)
            self.records_deserialized += 1
            if inspect:
                pass
            elif path.name != self._record_name(task):
                self._note_unusable(path)
                observed = None
                if own_identity:
                    raise ExecutionTaskStorageError(
                        "Execution-task record identity is not its file name"
                    )
            else:
                self._lost.discard(path.stem)
            terminal = task.state in TERMINAL_TASK_STATES
            if terminal:
                self.terminal_records_deserialized += 1
            if observed is not None:
                evidence[task.task_id] = observed
                if terminal:
                    self.health_record_memo.store(observed, task)
                else:
                    self.health_record_memo.forget(observed.path)
            return task
        except FileNotFoundError:
            return None
        except OSError as exc:
            if not inspect:
                self._note_unusable(path)
            raise ExecutionTaskStorageError(
                "Execution-task record read failed"
            ) from exc
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            if not inspect:
                self._note_unusable(path)
            if before_quarantine is not None:
                before_quarantine()
            if quarantine_corrupt:
                self._quarantine(path)
            raise ExecutionTaskStorageError(
                "Execution-task record is corrupt"
            ) from exc

    def _list_unlocked(self) -> list[ExecutionTask]:
        tasks: list[ExecutionTask] = []
        for path in self._record_paths():
            try:
                task = self._load(path)
            except ExecutionTaskStorageError:
                continue
            if task is not None:
                tasks.append(task)
        return tasks

    def list(self) -> list[ExecutionTask]:
        with self._lock:
            self.rehydration_attempts += 1
            self.full_history_scan_count += 1
            tasks = self._list_unlocked()
            plan_ids = [task.plan_id for task in tasks]
            keys = [task.idempotency_key for task in tasks]
            if len(plan_ids) != len(set(plan_ids)) or len(keys) != len(
                set(keys)
            ):
                raise ExecutionTaskStorageError(
                    "Execution-task ownership is ambiguous"
                )
            return sorted(
                tasks, key=lambda task: task.created_at, reverse=True
            )

    async def collect_health(
        self, *, checkpoint: Callable[[], None], watch: Callable[[Path], None],
        evidence: dict[str, PlanRecordEvidence] | None = None,
        reuse_terminal: bool = False,
        moved: Callable[[Path], None] | None = None,
    ) -> list[ExecutionTask]:
        """One validated parent read per call, with staged navigation repair.

        Only detached navigation containers are staged. The canonical writer's
        existing metadata projection is reused on the owner loop; no durable
        authority, repository lock or partial index crosses an await.
        ``evidence`` and ``reuse_terminal`` behave as for plan collection
        (HAMCP-097): every record is still read and digested, and only a
        terminal task whose exact bytes were already decoded is reused.
        A record that cannot be used is left out, noted and moved, and
        ``moved`` is called, as for plan collection (HAMCP-829).
        """
        generation, directory = self.generation, self._directory_token()
        def check() -> None:
            checkpoint()
            if (self.generation != generation or self._directory_token() != directory):
                raise TaskHealthSnapshotSuperseded("health_snapshot_superseded")

        staged = copy(self)
        for name in _TASK_NAVIGATION_FIELDS:
            setattr(staged, name, type(getattr(self, name))())
        staged._refresh_expected_nonterminal_signature()
        tasks = []
        corrupt: dict[Path, Any] = {}
        misnamed: list[tuple[Path, Any, ExecutionTask]] = []
        self.rehydration_attempts += 1
        self.full_history_scan_count += 1
        with os.scandir(self.root) as entries:
            for entry in entries:
                await asyncio.sleep(0)
                check()
                if (
                    not entry.name.endswith(".json")
                    or self._left_out(entry.name)
                ):
                    continue
                path = Path(entry.path)
                watch(path)
                stamp = self._record_stamp(path)
                damaged = partial(corrupt.__setitem__, path, stamp)
                try:
                    with self._lock:
                        task = self._load(
                            path, quarantine_corrupt=False,
                            before_quarantine=damaged, evidence=evidence,
                            reuse_terminal=reuse_terminal, own_identity=False,
                        )
                except ExecutionTaskStorageError as exc:
                    check()
                    staged._pass_over(path, stamp, exc)
                    continue
                check()
                if task is None:
                    raise ExecutionTaskStorageError("Execution-task record is missing")
                if entry.name != self._record_name(task):
                    if self._name_ids(entry.name) is None:
                        raise ExecutionTaskStorageError("Execution-task record path is not canonical")
                    misnamed.append((path, stamp, task))
                    continue
                staged._put_new_entry(task, entry.name, stamp)
                tasks.append(task)
        staged._put_misnamed(misnamed)
        if evidence is not None:
            self.health_record_memo.prune(
                {observed.path for observed in evidence.values()}
            )
        changed = self._observed_directory_token != directory
        for name in _TASK_NAVIGATION_FIELDS:
            await asyncio.sleep(0)
            check()
            changed |= getattr(self, name) != getattr(staged, name)
        # No await while publishing the fixed collection of navigation tables.
        with self._lock:
            check()
            for path, stamp in corrupt.items():
                if path.stem in self._unmoved:
                    continue
                if self._record_stamp(path) != stamp:
                    raise TaskHealthSnapshotSuperseded(
                        "health_snapshot_superseded"
                    )
                self._quarantine(path)
                if path.stem not in self._unmoved:
                    staged._passed_over.pop(path.name, None)
                changed = True
                if moved is not None:
                    moved(path)
            if changed:
                for name in _TASK_NAVIGATION_FIELDS:
                    setattr(self, name, getattr(staged, name))
                self.generation += 1
                self.index_rebuild_count += 1
                self.index_invalidation_count += 1
                self._mark_navigation_current()
        return sorted(tasks, key=lambda task: task.created_at, reverse=True)

    def _quarantine(self, path: Path) -> None:
        """Move a record away; one that cannot be moved stays (HAMCP-777)."""

        self._note_unusable(path)
        parts = path.stem.split(".")
        outcome = move_to_quarantine(path, self.quarantine)
        # HAMCP-829: a record that stays again, and is not indexed, changed
        # nothing. A read of it must not make the next health start over.
        if not (
            outcome == "failed" and path.stem in self._unmoved
            and parts[-1] not in self._entries
        ):
            self.quarantine_generation += 1
            if len(parts) == 2:
                self._remove_entry(parts[1])
                self.generation += 1
                self.index_invalidation_count += 1
        if outcome == "failed":
            self._unmoved.add(path.stem)
        else:
            self._unmoved.discard(path.stem)
            self._passed_over.pop(path.name, None)
            # A record that comes back and is damaged again counts again.
            self._counted.discard(path.stem)
        # ``None``: already gone, this call wrote nothing.
        if outcome is not None:
            self.quarantine_outcomes[outcome] += 1

    def aged(self, now: datetime) -> dict[str, tuple[Any, ...]]:
        """The ended records older than the retention period, by plan id.

        HAMCP-878: each with its file's identity, taken before the content
        that proves "ended and too old" was read, as in the plan store.
        """

        with self._lock:
            listed = tuple(self._entries.values())
        found = {}
        for entry in listed:
            if self._past_retention(entry, now):
                files = self.files_of_plan(entry.plan_id)
                path = self._path(entry.task_id, plan_id=entry.plan_id)
                if (
                    files is not None
                    and [item[0] for item in files] == [path]
                    and self._still_ended(entry, path)
                ):
                    found[entry.plan_id] = files
        return found

    def files_of_plan(
        self, plan_id: str
    ) -> tuple[tuple[Path, tuple[int, int, int, int]], ...] | None:
        """HAMCP-878: every task file of one plan, each with its identity.

        No file is opened. None when one of them cannot be inspected, or when
        the folder cannot be listed: that is not "no file".
        """

        try:
            names = listed_names(self.root, f"{plan_id}.*.json")
        except OSError:
            return None
        found = []
        for name in names:
            path = self.root / name
            stamp = self._record_stamp(path)
            if stamp is None:
                return None
            found.append((path, stamp))
        return tuple(found)

    def proven_to_hold_only(
        self, plan_id: str, task: ExecutionTask | None
    ) -> bool:
        """HAMCP-913: this task's one file, or none, and no quarantine copy.

        Both folders are listed for it. A folder that cannot be listed proves
        nothing.
        """

        aside = self.quarantined_plan_prefixes()
        files = self.files_of_plan(plan_id)
        expected = (
            () if task is None else (self._path(task.task_id, plan_id=plan_id),)
        )
        return (
            aside is not None
            and plan_id not in aside
            and files is not None
            and tuple(path for path, _stamp in files) == expected
        )

    def _past_retention(self, entry: TaskNavigationEntry, now: datetime) -> bool:
        if not entry.terminal:
            return False
        try:
            return datetime.fromisoformat(
                entry.completed_at or entry.updated_at
            ) < now - timedelta(days=self.retention_days)
        except ValueError:
            return False

    def _still_ended(self, entry: TaskNavigationEntry, path: Path) -> bool:
        """HAMCP-878: whether the stored record is still the ended one listed."""

        try:
            task = self._load(path, quarantine_corrupt=False)
        except ExecutionTaskStorageError:
            return False
        return task is not None and self._navigation_entry(
            task
        ) == entry

    def cleanup(
        self,
        *,
        now: datetime | None = None,
        keep: frozenset[str] = frozenset(),
        aged: dict[str, tuple[Any, ...]] | None = None,
    ) -> int:
        """Remove aged ended records, except those of the plans in ``keep``.

        ``aged`` is what this store's ``aged`` answered before ``keep`` was
        decided. A record whose file is another one by now stays.
        """

        if aged is None:
            aged = self.aged(now or datetime.now(timezone.utc))
        removed = 0
        for plan_id, files in aged.items():
            if plan_id not in keep:
                try:
                    with self._lock:
                        if self.files_of_plan(plan_id) != files:
                            continue
                        path = files[0][0]
                        current = self._directory_token_current()
                        path.unlink(missing_ok=True)
                        self._remove_entry(path.name.split(".")[1])
                        self.generation += 1
                        self.index_update_count += 1
                        self._refresh_after_own_edit(current)
                    removed += 1
                except OSError:
                    self.write_failures += 1
        return removed

    def health(self, *, validated: bool = False) -> dict[str, object]:
        with self._lock:
            if not validated:
                self._ensure_navigation_index()
            record_count = len(self._entries)
            event_count = self._total_event_count
            manual_review_count = self._manual_review_count
        return {
            "configured": True,
            "status": (
                "degraded"
                if self.corruption_count
                or self.write_failures
                or self.materialization_failures
                else "healthy"
            ),
            "namespace": TASK_NAMESPACE,
            "record_count": record_count,
            "event_count": event_count,
            "corruption_count": self.corruption_count,
            "write_failures": self.write_failures,
            "event_write_failures": self.event_write_failures,
            "materialization_failures": self.materialization_failures,
            "rehydration_attempts": self.rehydration_attempts,
            "retention_days": self.retention_days,
            "manual_review_count": manual_review_count,
            "navigation": self.navigation_metrics(**({"validated": True} if validated else {})),
        }
