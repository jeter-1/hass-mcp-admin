"""HAMCP-777: find damaged plan and task records at the start.

One damaged record takes its own change out of use, and only when it is proven
which locks that change can still need. Everything here reads; no file is
written, moved or deleted. What cannot be proven raises
``ExecutionTaskStorageError``, and the server then opens with all governed
changes off.

Import this module lazily from ``governance.runtime``: it reads the step
records of the F3 runtime, which itself imports this package.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any

from ..f3.contracts import LockMode, LockRequest, LockScope
from ..f3.locks import (
    LockReservation,
    SetAsideLocks,
    SetAsideStep,
    normalize_lock_requests,
)
from ..f3.models import LockRecord
from ..f3_runtime.repository import (
    CHILD_EXECUTION_NAMESPACE,
    ChildExecutionRepository,
    canonical_hash,
    declared_record_operation,
)
from ..sanitization import SegmentMemo
from .models import ChangePlan
from .normalize import stable_hash
from .resources import persistence_safety_errors
from .storage import (
    OPERATIONAL_NAMESPACE,
    PLAN_ID,
    QUARANTINED_RECORD_NAME,
    SetAsideRecords,
    is_terminal_plan,
)
from .task_models import TERMINAL_TASK_STATES, ExecutionTask
from .task_storage import TASK_NAMESPACE, ExecutionTaskStorageError, listed_names


_TASK_FILE = re.compile(r"([a-f0-9]{32})\.([a-f0-9]{32})\.json")
_QUARANTINED_TASK = re.compile(r"([a-f0-9]{32})\.([a-f0-9]{32})\.[0-9]{1,20}\.corrupt")
_CORE_KEY = "home_assistant:core"
# A step of the newest contract with a Core provider key can also hold a
# shared lock on one of these two add-ons.
_CORE_PROVIDER_KEYS = ("addon:home-assistant-core", "addon:home-assistant-supervisor")
# What a damaged file can raise while it is read. A record nested too deep or
# of another JSON type is damaged as well.
_UNREADABLE = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RecursionError,
)


@dataclass(frozen=True)
class SetAsideChange:
    """One change with a damaged plan or task record."""

    plan_id: str
    plan_bad: bool = False
    task_bad: bool = False
    # The halves that can still be read. A plan with text that is now known to
    # be a secret is bad, but it can still say which locks it needs.
    plan: ChangePlan | None = None
    task: ExecutionTask | None = None
    task_id: str | None = None
    manifest: Mapping[str, Any] | None = None

    @property
    def declarations(self) -> tuple[Mapping[str, Any], ...]:
        return () if self.manifest is None else tuple(self.manifest["declarations"])

    @property
    def readable_half_ended(self) -> bool:
        if self.plan is not None:
            return is_terminal_plan(self.plan)
        return self.task is not None and self.task.state in TERMINAL_TASK_STATES


@dataclass(frozen=True)
class StartSurvey:
    """What the record files said before a store was built on them."""

    changes: Mapping[str, SetAsideChange] = field(default_factory=dict)
    # Bad plans of which only a quarantine copy is left.
    only_quarantined: frozenset[str] = frozenset()
    # File names only: the plan of every live task, and every live plan.
    task_plans: Mapping[str, str] = field(default_factory=dict)
    plan_ids: frozenset[str] = frozenset()

    @property
    def records(self) -> SetAsideRecords:
        changes = self.changes.values()
        return SetAsideRecords(
            plan_ids=frozenset(self.changes),
            task_ids=frozenset(
                item.task_id for item in changes if item.task_id is not None
            ),
            step_ids=frozenset(
                step["child_id"] for item in changes for step in item.declarations
            ),
            bad_plans=frozenset(item.plan_id for item in changes if item.plan_bad),
            bad_tasks=frozenset(
                item.task_id
                for item in changes
                if item.task_bad and item.task_id is not None
            ),
        )


def _json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _there(path: Path) -> bool:
    """Whether something has this name; an ``OSError`` when that is not known."""

    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _files(folder: Path, pattern: str) -> list[Path]:
    """The files of a folder; none when it does not exist.

    A folder that cannot be listed raises: it is never "nothing damaged".
    """

    if not _there(folder):
        return []
    return [folder / name for name in listed_names(folder, pattern)]


def _holds_a_known_secret(
    value: Any, sensitive_values: tuple[str, ...], memo: SegmentMemo
) -> bool:
    """The check that ``ChangePlanRepository.save`` would refuse this plan by.

    The secret set must be complete before the survey and stay the same during it.
    """

    if not sensitive_values:
        return False
    try:
        return bool(
            persistence_safety_errors(
                value, sensitive_values, segment_memo=memo, stored_plan=True
            )
        )
    except Exception:
        return True


@dataclass
class _Findings:
    plans: dict[str, Path] = field(default_factory=dict)
    readable_plans: dict[str, ChangePlan] = field(default_factory=dict)
    bad_plans: set[str] = field(default_factory=set)
    only_quarantined: set[str] = field(default_factory=set)
    tasks: dict[str, set[str]] = field(default_factory=dict)
    live_tasks: dict[str, str] = field(default_factory=dict)
    readable_tasks: dict[str, ExecutionTask] = field(default_factory=dict)
    bad_tasks: set[str] = field(default_factory=set)


def _read_plans(root: Path, found: _Findings, sensitive: tuple[str, ...]) -> None:
    folders = (root, root / OPERATIONAL_NAMESPACE)
    # Scans of equal text, for this one reading and these secrets only.
    memo = SegmentMemo(sensitive)
    for folder in folders:
        for path in _files(folder, "*.json"):
            plan_id = path.stem
            if PLAN_ID.fullmatch(plan_id) is None:
                raise ExecutionTaskStorageError("a plan record has no valid file name")
            if plan_id in found.plans:
                raise ExecutionTaskStorageError("a plan is stored in two places")
            found.plans[plan_id] = path
            try:
                value = _json_file(path)
                plan = ChangePlan.from_dict(value)
                if plan.plan_id != plan_id:
                    raise ValueError
                ended = is_terminal_plan(plan)
            except _UNREADABLE:
                found.bad_plans.add(plan_id)
                continue
            found.readable_plans[plan_id] = plan
            if not ended and _holds_a_known_secret(value, sensitive, memo):
                found.bad_plans.add(plan_id)
    for folder in folders:
        for path in _files(folder / "quarantine", "*.corrupt"):
            named = QUARANTINED_RECORD_NAME.fullmatch(path.name)
            # A copy of an effect record has no plan id as its name. Beside a
            # live plan the store itself compares and reports the copy.
            if named is not None and named[1] not in found.plans:
                found.bad_plans.add(named[1])
                found.only_quarantined.add(named[1])


def _read_tasks(root: Path, found: _Findings) -> None:
    folder = root / TASK_NAMESPACE
    for path in _files(folder, "*.json"):
        named = _TASK_FILE.fullmatch(path.name)
        if named is None:
            raise ExecutionTaskStorageError("a task record has no valid file name")
        plan_id, task_id = named.groups()
        found.tasks.setdefault(plan_id, set()).add(task_id)
        found.live_tasks[task_id] = plan_id
        try:
            task = ExecutionTask.from_dict(_json_file(path))
            if (task.plan_id, task.task_id) != (plan_id, task_id):
                raise ValueError
        except _UNREADABLE:
            found.bad_tasks.add(plan_id)
        else:
            found.readable_tasks[plan_id] = task
    for path in _files(folder / "quarantine", "*.corrupt"):
        named = _QUARANTINED_TASK.fullmatch(path.name)
        if named is None:
            raise ExecutionTaskStorageError("a quarantined task record has no valid name")
        # Also beside a live file: every read of the task refuses it by then.
        plan_id, task_id = named.groups()
        found.tasks.setdefault(plan_id, set()).add(task_id)
        found.bad_tasks.add(plan_id)
        found.readable_tasks.pop(plan_id, None)


def _hashed(path: Path) -> dict[str, Any]:
    value = _json_file(path)
    base = dict(value)
    if base.pop("manifest_hash") != canonical_hash(base):
        raise ValueError
    return value


def _plan_ids_of(manifest: Mapping[str, Any]) -> set[str]:
    return {manifest["public_task"]["plan_id"]} | {
        step["plan_id"] for step in manifest["declarations"]
    }


def _read_manifests(root: Path, bad: set[str]) -> dict[str, list[dict[str, Any]]]:
    """The manifests of the damaged changes. Every manifest must read: one that
    does not may belong to any of them."""

    folder = root / CHILD_EXECUTION_NAMESPACE
    manifests: dict[str, list[dict[str, Any]]] = {}
    for path in _files(folder, "*.manifest.json"):
        try:
            manifest = _hashed(path)
            plan_ids = _plan_ids_of(manifest)
            if path.name != f"{manifest['public_task']['task_id']}.manifest.json":
                raise ValueError
        except _UNREADABLE:
            raise ExecutionTaskStorageError("an execution manifest cannot be read") from None
        if plan_ids & bad:
            if len(plan_ids) != 1:
                raise ExecutionTaskStorageError("an execution manifest names two plans")
            manifests.setdefault(plan_ids.pop(), []).append(manifest)
    journal = folder / ".initialization.json"
    if _there(journal):
        try:
            started = _hashed(journal)
            plan_ids = _plan_ids_of(started)
        except _UNREADABLE:
            raise ExecutionTaskStorageError("the initialization journal cannot be read") from None
        # With the same manifest in place the set-up is finished: the journal
        # holds nothing more, and the start only removes it (HAMCP-913).
        finished = any(
            manifest["manifest_hash"] == started["manifest_hash"]
            for plan_id in plan_ids & bad
            for manifest in manifests.get(plan_id, ())
        )
        if plan_ids & bad and not finished:
            raise ExecutionTaskStorageError("the initialization journal names a damaged change")
    return manifests


def survey_records(
    root: str | Path, *, sensitive_values: Iterable[str] = ()
) -> StartSurvey:
    """Read every plan and task record; raise when a damaged one stays unclear."""

    folder = Path(root)
    found = _Findings()
    try:
        _read_plans(folder, found, tuple(item for item in sensitive_values if item))
        _read_tasks(folder, found)
        bad = found.bad_plans | found.bad_tasks
        manifests = _read_manifests(folder, bad) if bad else {}
    except OSError as exc:
        raise ExecutionTaskStorageError("a record folder cannot be read") from exc
    changes = {
        plan_id: _damaged_change(plan_id, found, manifests.get(plan_id, []))
        for plan_id in sorted(bad)
    }
    return StartSurvey(
        changes=changes,
        only_quarantined=frozenset(found.only_quarantined),
        task_plans=found.live_tasks,
        plan_ids=frozenset(found.plans),
    )


def _damaged_change(
    plan_id: str, found: _Findings, manifests: list[dict[str, Any]]
) -> SetAsideChange:
    task_ids = found.tasks.get(plan_id, set())
    if len(task_ids) > 1 or len(manifests) > 1:
        raise ExecutionTaskStorageError("a damaged change has two tasks")
    if task_ids and not manifests:
        raise ExecutionTaskStorageError("a damaged change has a task and no manifest")
    if manifests:
        task_id = manifests[0]["public_task"]["task_id"]
        if not task_ids:
            raise ExecutionTaskStorageError("a damaged change has lost its task")
        if task_ids != {task_id}:
            raise ExecutionTaskStorageError("task and manifest of a damaged change differ")
        if plan_id not in found.bad_plans and plan_id not in found.plans:
            raise ExecutionTaskStorageError("a damaged change has lost its plan")
    return SetAsideChange(
        plan_id=plan_id,
        plan_bad=plan_id in found.bad_plans,
        task_bad=plan_id in found.bad_tasks,
        plan=found.readable_plans.get(plan_id),
        task=found.readable_tasks.get(plan_id),
        task_id=next(iter(task_ids), None),
        manifest=manifests[0] if manifests else None,
    )


def stored_lock_hash(contract_version: int, rows: Iterable[LockRecord]) -> str:
    """The complete lock request hash of the locks that ``rows`` store."""

    ordered = sorted(rows, key=lambda item: item.key.encode("utf-8"))
    if contract_version in {1, 2}:
        return stable_hash(
            [
                {
                    "key": item.key,
                    "scopes": list(item.scopes),
                    "mode": item.mode,
                    "reason_codes": list(item.evidence_references),
                }
                for item in ordered
            ]
        )
    return canonical_hash([{"key": item.key, "mode": item.mode} for item in ordered])


def _finished(change: SetAsideChange, children: ChildExecutionRepository) -> bool:
    steps = change.declarations
    records = [
        record
        for record in (children.get(step["child_id"]) for step in steps)
        if record is not None
    ]
    if not all(record.terminal for record in records):
        return False
    return change.readable_half_ended or bool(
        records
        and (
            len(records) == len(steps)
            or records[-1].normalized_outcome != "succeeded_verified"
        )
    )


def _declared_locks(step: Mapping[str, Any]) -> Iterable[dict[str, str]]:
    """What a one-step change of the newest contract can have asked for.

    Only candidates: the stored hash decides which one it was, if any.
    """

    def request(key: str, mode: LockMode) -> LockRequest:
        return LockRequest(key, (LockScope.RESOURCE,), mode, ("declared",))

    held = tuple(step["selective_hold_keys"])
    core = LockMode.EXCLUSIVE if _CORE_KEY in held else LockMode.SHARED
    base = [request(_CORE_KEY, core)]
    base += [request(key, LockMode.EXCLUSIVE) for key in held if key != _CORE_KEY]
    provider = step["provider_dependency_key"]
    shared = (provider,) if provider != _CORE_KEY else _CORE_PROVIDER_KEYS
    for extra in ((), *((key,) for key in shared)):
        yield {
            item.key: item.mode
            for item in normalize_lock_requests(
                (*base, *(request(key, LockMode.SHARED) for key in extra))
            )
        }


Rebuild = Callable[[SetAsideChange], Mapping[str, str] | None]


def _proven_locks(
    change: SetAsideChange,
    children: ChildExecutionRepository,
    rows: tuple[LockRecord, ...],
    rebuild: Rebuild,
) -> Mapping[str, str]:
    """``{key: mode}`` that the change can still need; empty when it ended."""

    steps = change.declarations
    hashes = {step["complete_lock_request_hash"] for step in steps}
    if len(hashes) != 1:
        raise ExecutionTaskStorageError("the steps of a damaged change name different locks")
    if _finished(change, children):
        return {}
    expected = hashes.pop()
    contract = steps[0]["plan_contract_version"]
    if change.plan is not None:
        locks = rebuild(change)
        if locks is not None:
            return locks
    for step in steps:
        own = [row for row in rows if row.task_id == step["child_id"]]
        if own and stored_lock_hash(contract, own) == expected:
            return {row.key: row.mode for row in own}
    if contract == 3 and len(steps) == 1:
        for locks in _declared_locks(steps[0]):
            if (
                canonical_hash(
                    [{"key": key, "mode": mode} for key, mode in locks.items()]
                )
                == expected
            ):
                return locks
    raise ExecutionTaskStorageError("the locks of a damaged change are not proven")


def prove_locks(
    survey: StartSurvey,
    *,
    children: ChildExecutionRepository,
    rows: Iterable[LockRecord],
    rebuild: Rebuild,
    ends_after_send: Callable[[Mapping[str, Any], Any], bool],
) -> SetAsideLocks | None:
    """The locks to keep for the damaged changes, or raise when one is unclear.

    ``rebuild`` answers with the locks the readable plan asks for, and only
    when they hash to what the declaration stores; ``None`` otherwise.
    """

    stored = tuple(rows)
    reservations: list[LockReservation] = []
    owners: set[tuple[str, str, str, str]] = set()
    named: dict[str, SetAsideStep] = {}
    for change in survey.changes.values():
        own = tuple(row for row in stored if row.plan_id == change.plan_id)
        steps = change.declarations
        by_id = {step["child_id"]: step for step in steps}
        if any(row.task_id not in by_id for row in own):
            raise ExecutionTaskStorageError("a stored lock belongs to no known step")
        if not steps:
            continue
        for step in steps:
            if children.declaration(step["child_id"]) != step:
                raise ExecutionTaskStorageError("a step of a damaged change differs")
        locks = _proven_locks(change, children, own, rebuild)
        records = {child_id: children.get(child_id) for child_id in by_id}
        for child_id, step in by_id.items():
            named[child_id] = SetAsideStep(
                plan_id=change.plan_id,
                ends_after_send=ends_after_send(step, records[child_id]),
            )
            step_rows = [row for row in own if row.task_id == child_id]
            if locks or (
                step_rows
                and stored_lock_hash(step["plan_contract_version"], step_rows)
                == step["complete_lock_request_hash"]
            ):
                owners.add(
                    (
                        child_id,
                        change.plan_id,
                        declared_record_operation(dict(step)),
                        step["attempt_id"],
                    )
                )
        open_step = next(
            (
                child_id
                for child_id in by_id
                if records[child_id] is None or not records[child_id].terminal
            ),
            steps[-1]["child_id"],
        )
        holders = {row.key: row.task_id for row in own}
        reservations += [
            LockReservation(key, mode, holders.get(key, open_step), change.plan_id)
            for key, mode in sorted(locks.items())
        ]
    if not named:
        return None
    return SetAsideLocks(tuple(reservations), frozenset(owners), named)


@dataclass(frozen=True)
class MissingRecord:
    """An unfinished change of which one record, or both, no longer exist."""

    plan_id: str
    plan_missing: bool
    task_missing: bool


def changes_with_a_missing_record(
    root: str | Path,
    survey: StartSurvey,
    *,
    children: ChildExecutionRepository,
    rows: Iterable[LockRecord],
) -> tuple[MissingRecord, ...]:
    """A plan or task that is cleanly gone, with its manifest still there.

    The server opens with such a change as before, but only when every step
    reads and a step that was sent and has not ended still has all its locks.
    """

    folder = Path(root)
    stored = tuple(rows)
    missing: list[MissingRecord] = []
    for task_id in sorted(children.manifest_task_ids(strict=True)):
        if survey.task_plans.get(task_id) in survey.plan_ids:
            continue
        manifest = children.manifest_for_task(task_id)
        if manifest is None:
            continue
        plan_id = manifest["public_task"]["plan_id"]
        if plan_id in survey.changes:
            continue
        name = f"{plan_id}.json"
        try:
            plan_there = any(
                _there(place / name)
                for place in (folder, folder / OPERATIONAL_NAMESPACE)
            )
            task_there = _there(folder / TASK_NAMESPACE / f"{plan_id}.{task_id}.json")
        except OSError as exc:
            raise ExecutionTaskStorageError("a record cannot be looked up") from exc
        if plan_there and task_there:
            continue
        records = []
        for step in manifest["declarations"]:
            # Raises when the step file is gone or does not read.
            children.declaration(step["child_id"])
            record = children.get(step["child_id"])
            records.append(record)
            if record is None or record.terminal or record.dispatch_intent is None:
                continue
            own = [row for row in stored if row.task_id == step["child_id"]]
            if (
                stored_lock_hash(step["plan_contract_version"], own)
                != step["complete_lock_request_hash"]
            ):
                raise ExecutionTaskStorageError("a sent step has lost its record and its locks")
        stopped = any(
            record is not None
            and record.terminal
            and record.normalized_outcome != "succeeded_verified"
            for record in records
        )
        ended = all(record is None or record.terminal for record in records) and (
            None not in records or stopped
        )
        if not ended:
            missing.append(
                MissingRecord(
                    plan_id=plan_id,
                    plan_missing=not plan_there,
                    task_missing=not task_there,
                )
            )
    return tuple(missing)
