"""Cross-process atomic durable locks for the isolated F3 execution core."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
import fcntl
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, ClassVar, TypeVar

from .models import (
    LOCK_RECORD_SCHEMA_VERSION,
    LOCK_STATE_SCHEMA_VERSION,
    MAX_LOCK_TOKENS,
    LockHandle,
    LockOwner,
    LockRecord,
    LockTiming,
    LockToken,
    NormalizedLockRequest,
    bounded_codes,
    enum_value,
    parse_timestamp,
    timestamp,
    utc_now,
    validate_lock_key,
    validate_sha256,
)
from .observability import EventSink, LockMetrics, null_event_sink


LOCK_NAMESPACE = "f3-operation-locks-v1"
LOCK_STATE_FILE = "state.json"
LOCK_TRANSACTION_FILE = ".transaction.lock"
LOCK_TEMP_PREFIX = ".state.tmp-"
ORPHAN_TEMP_RETENTION_SECONDS = 86400


class DurableLockError(RuntimeError):
    """Base class for fail-closed durable lock errors."""


class LockStorageError(DurableLockError):
    pass


class LockRecordCorrupt(LockStorageError):
    pass


class LockConflict(DurableLockError):
    def __init__(self, keys: tuple[str, ...]):
        super().__init__("required durable lock is held by an incompatible owner")
        self.keys = keys


class LockWaitTimeout(DurableLockError):
    pass


class LockWaitCancelled(DurableLockError):
    pass


class LockOwnershipError(DurableLockError):
    pass


class LockLeaseExpired(DurableLockError):
    pass


class StaleRecoveryAction(str, Enum):
    RELEASE = "release"
    TRANSFER_FOR_OBSERVATION = "transfer_for_observation"
    CONFLICT_HOLD = "conflict_hold"


@dataclass(frozen=True)
class StaleRecoveryDecision:
    action: StaleRecoveryAction
    reason_code: str

    def validate(self) -> None:
        if bounded_codes((self.reason_code,)) != (self.reason_code,):
            raise ValueError("stale recovery reason is invalid")


@dataclass(frozen=True)
class StaleRecoveryResult:
    released: tuple[LockToken, ...]
    held: tuple[LockToken, ...]
    transferred_handle: LockHandle | None


class HoldReleaseResult(str, Enum):
    """HAMCP-878: what is known about a hold after its release was tried."""

    RELEASED = "released"  # removed, and the write was confirmed
    UNCHANGED = "unchanged"  # every expected row is still there
    GONE_UNCONFIRMED = "gone_unconfirmed"  # no row is left, no confirmed write
    UNKNOWN = "unknown"  # partly changed, or the rows cannot be read


def _bytewise(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(values), key=lambda item: item.encode("utf-8")))


def normalize_lock_requests(
    requests: Iterable[object],
) -> tuple[NormalizedLockRequest, ...]:
    """Merge duplicates and return one bytewise-sorted request per key."""

    merged: dict[str, dict[str, Any]] = {}
    saw_request = False
    for request in requests:
        saw_request = True
        try:
            key = validate_lock_key(getattr(request, "key"))
            scopes = tuple(
                enum_value(item) for item in getattr(request, "scopes")
            )
            mode = enum_value(getattr(request, "mode"))
            reasons = tuple(str(item) for item in getattr(request, "reason_codes"))
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("lock request is invalid") from exc
        if not scopes or set(scopes) - {"resource", "provider"}:
            raise ValueError("lock request scopes are invalid")
        canonical_reasons = bounded_codes(reasons)
        if mode not in {"shared", "exclusive"}:
            raise ValueError("lock request mode is invalid")
        entry = merged.setdefault(
            key,
            {"scopes": set(), "mode": "shared", "reasons": set()},
        )
        if len(merged) > MAX_LOCK_TOKENS:
            raise ValueError("complete lock set exceeds the lock-token limit")
        entry["scopes"].update(scopes)
        entry["reasons"].update(canonical_reasons)
        if mode == "exclusive":
            entry["mode"] = "exclusive"
    if not saw_request:
        raise ValueError("at least one lock request is required")
    normalized: list[NormalizedLockRequest] = []
    for key in sorted(merged, key=lambda item: item.encode("utf-8")):
        entry = merged[key]
        request = NormalizedLockRequest(
            key=key,
            scopes=_bytewise(entry["scopes"]),
            mode=entry["mode"],
            reason_codes=_bytewise(entry["reasons"]),
        )
        request.validate()
        normalized.append(request)
    return tuple(normalized)


@dataclass(frozen=True)
class LockReservation:
    """A lock that a set-aside change needs, whether or not a row is stored."""

    key: str
    mode: str
    task_id: str
    plan_id: str
    conflict_hold: ClassVar[bool] = False

    def __post_init__(self) -> None:
        validate_lock_key(self.key)
        if self.mode not in {"shared", "exclusive"}:
            raise ValueError("lock reservation mode is invalid")


@dataclass(frozen=True)
class SetAsideStep:
    """One step of a set-aside change, as a refusal may name it."""

    plan_id: str
    ends_after_send: bool


@dataclass(frozen=True)
class SetAsideBlocker:
    """A set-aside change that is in the way of a request."""

    key: str
    task_id: str
    plan_id: str
    conflict_hold: bool
    ends_after_send: bool


@dataclass(frozen=True)
class SetAsideLocks:
    """What one lock folder must respect for the changes set aside at start.

    ``proven_owners`` are the exact owners (task, plan, operation, attempt) of
    ordinary rows whose complete lock set was proven. Nobody renews those rows
    any more, so for them alone the mode decides and not the lease.
    """

    reservations: tuple[LockReservation, ...] = ()
    proven_owners: frozenset[tuple[str, str, str, str]] = frozenset()
    steps: Mapping[str, SetAsideStep] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if any(item.task_id not in self.steps for item in self.reservations):
            raise ValueError("a lock reservation names no set-aside step")


_NOTHING_SET_ASIDE = SetAsideLocks()
# In memory only, by resolved lock folder: every store on the same folder sees
# the same value. It is replaced as a whole and never changed in place.
_SET_ASIDE: dict[str, SetAsideLocks] = {}


def _lock_folder(root: str | Path) -> str:
    return str((Path(root) / LOCK_NAMESPACE).resolve())


def publish_set_aside_locks(root: str | Path, value: SetAsideLocks | None) -> None:
    """Replace what the lock folder under ``root`` knows of set-aside changes."""

    folder = _lock_folder(root)
    if value is None:
        _SET_ASIDE.pop(folder, None)
    else:
        _SET_ASIDE[folder] = value


T = TypeVar("T")
StateMutator = Callable[[dict[str, Any]], tuple[T, bool]]
FaultHook = Callable[[str], None]


class DurableLockStore:
    """Versioned JSON lock state serialized by a stable ``flock`` inode.

    The transaction file is created once and never replaced.  Every operation
    holds an exclusive advisory lock on that inode across state read,
    validation, conflict evaluation, and atomic state replacement.  The local
    re-entrant lock adds deterministic same-process thread exclusion because
    ``flock`` ownership alone is process-oriented.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        metrics: LockMetrics | None = None,
        event_sink: EventSink | None = None,
        fault_hook: FaultHook | None = None,
    ):
        self.root = Path(root) / LOCK_NAMESPACE
        self._set_aside_folder = _lock_folder(root)
        self.state_path = self.root / LOCK_STATE_FILE
        self.transaction_path = self.root / LOCK_TRANSACTION_FILE
        self.metrics = metrics or LockMetrics()
        self.event_sink = event_sink or null_event_sink
        self._fault_hook = fault_hook
        self._thread_lock = threading.RLock()
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.transaction_path.touch(exist_ok=True)
        except OSError as exc:
            raise LockStorageError("unable to initialize durable lock storage") from exc

    def _inject(self, stage: str) -> None:
        if self._fault_hook is not None:
            self._fault_hook(stage)

    @contextmanager
    def _exclusive_transaction(self):
        try:
            with self._thread_lock:
                with open(self.transaction_path, "a+b") as handle:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                    try:
                        yield
                    finally:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except DurableLockError:
            raise
        except OSError as exc:
            raise LockStorageError("durable lock transaction failed") from exc

    @staticmethod
    def _empty_state() -> dict[str, Any]:
        return {
            "schema_version": LOCK_STATE_SCHEMA_VERSION,
            "next_generation": 1,
            "records": [],
        }

    def _read_state(self) -> dict[str, Any]:
        try:
            self._inject("before_state_read")
            raw = self.state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._empty_state()
        except OSError as exc:
            raise LockStorageError("durable lock state read failed") from exc
        except ValueError as exc:  # Text that is no UTF-8.
            self.metrics.increment("corrupted_records")
            raise LockRecordCorrupt("durable lock state is corrupt") from exc
        try:
            state = json.loads(raw)
            if not isinstance(state, dict):
                raise ValueError("state is not an object")
            if set(state) != {"schema_version", "next_generation", "records"}:
                raise ValueError("state fields are invalid")
            if type(state["schema_version"]) is not int:
                raise ValueError("lock-state schema version is invalid")
            if state["schema_version"] != LOCK_STATE_SCHEMA_VERSION:
                raise ValueError("unsupported lock-state schema")
            if type(state["next_generation"]) is not int:
                raise ValueError("lock-state generation is invalid")
            next_generation = state["next_generation"]
            records = [LockRecord.from_dict(item) for item in state["records"]]
            ordered = sorted(records, key=lambda item: (item.key.encode("utf-8"), item.generation))
            if records != ordered:
                raise ValueError("lock records are not canonical")
            identities = [(item.key, item.generation) for item in records]
            if len(identities) != len(set(identities)):
                raise ValueError("lock record identity is duplicated")
            if next_generation < 1 or any(
                item.generation >= next_generation for item in records
            ):
                raise ValueError("lock generation state is contradictory")
            return {
                "schema_version": LOCK_STATE_SCHEMA_VERSION,
                "next_generation": next_generation,
                "records": records,
            }
        except (KeyError, TypeError, ValueError, RecursionError) as exc:
            self.metrics.increment("corrupted_records")
            raise LockRecordCorrupt("durable lock state is corrupt") from exc

    def _write_state(self, state: dict[str, Any]) -> None:
        records = sorted(
            state["records"],
            key=lambda item: (item.key.encode("utf-8"), item.generation),
        )
        payload = json.dumps(
            {
                "schema_version": LOCK_STATE_SCHEMA_VERSION,
                "next_generation": state["next_generation"],
                "records": [item.to_dict() for item in records],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        temporary = self.root / (
            f"{LOCK_TEMP_PREFIX}{os.getpid()}-{threading.get_ident()}-{time.time_ns()}"
        )
        try:
            self._inject("before_state_write")
            with open(temporary, "x", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            self._inject("before_state_replace")
            os.replace(temporary, self.state_path)
            directory_fd = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            self._inject("after_state_replace")
        except DurableLockError:
            raise
        except OSError as exc:
            raise LockStorageError("atomic durable lock state write failed") from exc
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def _transact(self, mutator: StateMutator[T]) -> T:
        with self._exclusive_transaction():
            state = self._read_state()
            result, changed = mutator(state)
            if changed:
                self._write_state(state)
            return result

    def confirm_written(
        self, holds: Callable[[tuple[LockRecord, ...]], bool]
    ) -> bool:
        """Store the rows once more, unchanged, when ``holds`` accepts them.

        A read can show the rows of a write that failed at the folder sync; a
        power loss can still bring the older ones back. Rows are only proven
        by a write that succeeded. A missing file is no answer, and none is
        made here.
        """

        def mutate(state: dict[str, Any]) -> tuple[bool, bool]:
            if not self.state_path.exists():
                raise LockStorageError("durable lock state is missing")
            accepted = holds(tuple(state["records"]))
            return accepted, accepted

        return self._transact(mutate)

    @staticmethod
    def _same_owner(record: LockRecord, owner: LockOwner) -> bool:
        return (
            record.owner_id == owner.owner_id
            and record.task_id == owner.task_id
            and record.plan_id == owner.plan_id
            and record.operation_id == owner.operation_id
            and record.attempt_id == owner.attempt_id
        )

    @staticmethod
    def _record_active(record: LockRecord, now: datetime) -> bool:
        return record.conflict_hold or (
            parse_timestamp(record.lease_expires_at, field_name="lease_expires_at")
            > now
        )

    def _held_by_set_aside_step(self, holder: LockRecord) -> bool:
        """The proof of this store's own folder; another folder's says nothing."""

        return (
            holder.task_id, holder.plan_id, holder.operation_id, holder.attempt_id
        ) in self.set_aside_locks().proven_owners

    def holder_blocks(
        self,
        holder: LockRecord | LockReservation,
        request_mode: object,
        now: datetime,
    ) -> bool:
        """Whether ``holder`` refuses a new owner's request for its key.

        The one acquisition predicate; receipts that name blockers use it too.
        Expired leases remain conflicts until task-aware stale recovery
        explicitly releases, transfers, or holds them: expiry alone never
        frees a key, even between shared holders.

        A set-aside change blocks by its mode alone: as a reservation, and by
        an ordinary row whose complete lock set was proven at the start. Its
        lease is never renewed, so an expired one says nothing.
        """
        if isinstance(holder, LockReservation) or (
            not holder.conflict_hold and self._held_by_set_aside_step(holder)
        ):
            return request_mode == "exclusive" or holder.mode == "exclusive"
        return (
            holder.conflict_hold
            or request_mode == "exclusive"
            or holder.mode == "exclusive"
            or not self._record_active(holder, now)
        )

    def set_aside_locks(self) -> SetAsideLocks:
        return _SET_ASIDE.get(self._set_aside_folder, _NOTHING_SET_ASIDE)

    def set_aside_blockers(
        self, requests: Iterable[object], *, now: datetime
    ) -> tuple[SetAsideBlocker, ...]:
        """Name the set-aside changes that refuse ``requests``, one per step and key."""

        aside = self.set_aside_locks()
        if not aside.steps:
            return ()
        requested = {item.key: item.mode for item in normalize_lock_requests(requests)}
        rows = {
            (item.key, item.task_id): item
            for item in self.records()
            if item.task_id in aside.steps and item.key in requested
        }
        found = {
            (item.key, item.task_id)
            for item in (*aside.reservations, *rows.values())
            if item.key in requested
            and self.holder_blocks(item, requested[item.key], now)
        }
        return tuple(
            SetAsideBlocker(
                key=key,
                task_id=task_id,
                plan_id=aside.steps[task_id].plan_id,
                conflict_hold=(
                    (key, task_id) in rows and rows[key, task_id].conflict_hold
                ),
                ends_after_send=aside.steps[task_id].ends_after_send,
            )
            for key, task_id in sorted(found)
        )

    def acquire_once(
        self,
        requests: Iterable[object],
        *,
        owner: LockOwner,
        timing: LockTiming,
        now: datetime | None = None,
    ) -> LockHandle:
        owner.validate()
        timing.validate()
        normalized = normalize_lock_requests(requests)
        instant = now or utc_now()
        acquired_at = timestamp(instant)
        lease_expires_at = timestamp(
            instant + timedelta(seconds=timing.lease_seconds)
        )
        self.metrics.increment("acquisition_attempts")

        def mutate(state: dict[str, Any]) -> tuple[LockHandle, bool]:
            records: list[LockRecord] = state["records"]
            existing_for_owner = [
                record for record in records if self._same_owner(record, owner)
            ]
            requested_keys = tuple(item.key for item in normalized)
            if existing_for_owner:
                by_key = {record.key: record for record in existing_for_owner}
                if tuple(sorted(by_key, key=lambda item: item.encode("utf-8"))) != requested_keys:
                    raise LockOwnershipError(
                        "owner already holds a different durable lock set"
                    )
                if any(
                    not self._record_active(by_key[item.key], instant)
                    or by_key[item.key].mode != item.mode
                    or by_key[item.key].scopes != item.scopes
                    or by_key[item.key].evidence_references != item.reason_codes
                    for item in normalized
                ):
                    raise LockOwnershipError(
                        "owner lock set does not match the requested contract"
                    )
                handle = LockHandle(
                    owner=owner,
                    tokens=tuple(
                        LockToken(item.key, by_key[item.key].generation, item.mode)
                        for item in normalized
                    ),
                    acquired_at=min(record.acquired_at for record in existing_for_owner),
                    lease_expires_at=min(
                        existing_for_owner,
                        key=lambda item: parse_timestamp(
                            item.lease_expires_at, field_name="lease_expires_at"
                        ),
                    ).lease_expires_at,
                    timing=timing,
                )
                handle.validate()
                return handle, False

            conflicts: set[str] = set()
            reservations = self.set_aside_locks().reservations
            for request in normalized:
                holders = [
                    holder
                    for holder in (*records, *reservations)
                    if holder.key == request.key
                ]
                for holder in holders:
                    if self.holder_blocks(holder, request.mode, instant):
                        conflicts.add(request.key)
            if conflicts:
                keys = _bytewise(conflicts)
                self.metrics.increment("conflicts")
                raise LockConflict(keys)

            tokens: list[LockToken] = []
            for request in normalized:
                generation = state["next_generation"]
                state["next_generation"] += 1
                record = LockRecord(
                    schema_version=LOCK_RECORD_SCHEMA_VERSION,
                    key=request.key,
                    scopes=request.scopes,
                    mode=request.mode,
                    owner_id=owner.owner_id,
                    task_id=owner.task_id,
                    plan_id=owner.plan_id,
                    operation_id=owner.operation_id,
                    attempt_id=owner.attempt_id,
                    acquired_at=acquired_at,
                    lease_expires_at=lease_expires_at,
                    last_renewed_at=acquired_at,
                    generation=generation,
                    evidence_references=request.reason_codes,
                )
                record.validate()
                records.append(record)
                tokens.append(LockToken(request.key, generation, request.mode))
            handle = LockHandle(
                owner=owner,
                tokens=tuple(tokens),
                acquired_at=acquired_at,
                lease_expires_at=lease_expires_at,
                timing=timing,
            )
            handle.validate()
            return handle, True

        try:
            handle = self._transact(mutate)
        except LockConflict as exc:
            # Audit may read execution authority. Never call it while holding
            # the lock store: recovery orders execution before lock storage.
            for key in exc.keys:
                try:
                    self.event_sink({
                        "event_type": "lock_conflict", "task_id": owner.task_id,
                        "attempt_id": owner.attempt_id, "owner_id": owner.owner_id,
                        "lock_key": key,
                    })
                except Exception:
                    # An audit failure cannot change the refusal or its keys.
                    pass
            raise
        self.metrics.increment("acquisitions")
        for token in handle.tokens:
            self.event_sink(
                {
                    "event_type": "lock_acquired",
                    "task_id": owner.task_id,
                    "attempt_id": owner.attempt_id,
                    "owner_id": owner.owner_id,
                    "lock_key": token.key,
                    "generation": token.generation,
                }
            )
        return handle

    def transfer_complete(
        self,
        requests: Iterable[object],
        *,
        predecessor: LockHandle,
        expected_records: tuple[LockRecord, ...],
        owner: LockOwner,
        timing: LockTiming,
        now: datetime | Callable[[], datetime] | None = None,
        valid_until: datetime | None = None,
    ) -> LockHandle:
        """Atomically fence an exact complete owner set into its successor.

        The caller establishes durable sequence/receipt authority. This primitive
        never grants it, refreshes expired authority, or resolves conflict holds.
        Compare the entire observation, including lease/reasons, before mutation;
        an old owner's extra lock or any changed generation refuses the whole set.
        """
        predecessor.validate()
        owner.validate()
        timing.validate()
        normalized = normalize_lock_requests(requests)
        clock = now if callable(now) else (lambda: now) if now is not None else utc_now
        if (owner.task_id == predecessor.owner.task_id
                or owner.attempt_id == predecessor.owner.attempt_id
                or owner.plan_id != predecessor.owner.plan_id):
            raise LockOwnershipError("invalid sequence successor")
        if not expected_records or len(expected_records) > MAX_LOCK_TOKENS:
            raise LockOwnershipError("incomplete transfer observation")
        expected = tuple(sorted(expected_records, key=lambda item: item.key.encode("utf-8")))
        for item in expected:
            item.validate()
        if (len({item.key for item in expected}) != len(expected)
                or tuple(LockToken(item.key, item.generation, item.mode) for item in expected)
                != predecessor.tokens):
            raise LockOwnershipError("transfer tokens are incomplete or duplicated")
        contract = tuple((item.key, item.scopes, item.mode, item.reason_codes) for item in normalized)
        if contract != tuple((item.key, item.scopes, item.mode, item.evidence_references) for item in expected):
            raise LockOwnershipError("complete transfer contract changed")

        def mutate(state: dict[str, Any]) -> tuple[LockHandle, bool]:
            # Sample after waiting for the transaction and reading storage.
            # Proof work/lock contention must not refresh an already expired
            # predecessor lease or successor claim using a stale timestamp.
            instant = clock()
            if valid_until is not None and instant >= valid_until:
                raise LockLeaseExpired("sequence successor claim expired before transfer")
            records = state["records"]
            selected = tuple(item for item in records if self._same_owner(item, predecessor.owner))
            if (selected != expected or any(self._same_owner(item, owner) for item in records)
                    or any(item.conflict_hold for item in selected)):
                raise LockOwnershipError("complete transfer observation changed")
            holders = (*records, *self.set_aside_locks().reservations)
            if any(other.key == item.key and other not in selected
                   and self.holder_blocks(other, item.mode, instant)
                   for item in selected for other in holders):
                raise LockOwnershipError("transfer set has conflicting ownership")
            if any(not self._record_active(item, instant) for item in selected):
                raise LockLeaseExpired("sequence transfer requires live predecessor leases")
            acquired = timestamp(instant)
            expires = timestamp(instant + timedelta(seconds=timing.lease_seconds))
            tokens = []
            for item in selected:
                item.owner_id, item.task_id = owner.owner_id, owner.task_id
                item.plan_id, item.operation_id = owner.plan_id, owner.operation_id
                item.attempt_id = owner.attempt_id
                item.generation = state["next_generation"]
                state["next_generation"] += 1
                item.acquired_at = item.last_renewed_at = acquired
                item.lease_expires_at = expires
                tokens.append(LockToken(item.key, item.generation, item.mode))
            handle = LockHandle(owner, tuple(tokens), acquired, expires, timing)
            handle.validate()
            return handle, True

        return self._transact(mutate)

    async def acquire(
        self,
        requests: Iterable[object],
        *,
        owner: LockOwner,
        timing: LockTiming,
        now: Callable[[], datetime] = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        cancelled: Callable[[], bool] | None = None,
    ) -> LockHandle:
        timing.validate()
        started = monotonic()
        while True:
            if cancelled is not None and cancelled():
                raise LockWaitCancelled("durable lock wait was cancelled")
            try:
                return self.acquire_once(
                    requests,
                    owner=owner,
                    timing=timing,
                    now=now(),
                )
            except LockConflict:
                elapsed = monotonic() - started
                if timing.wait_timeout_seconds == 0:
                    raise
                if elapsed >= timing.wait_timeout_seconds:
                    self.metrics.increment("wait_timeouts")
                    raise LockWaitTimeout("durable lock wait timed out")
                await sleep(
                    min(
                        timing.poll_interval_seconds,
                        timing.wait_timeout_seconds - elapsed,
                    )
                )

    def validate_handle(
        self,
        handle: LockHandle,
        *,
        now: datetime | None = None,
        allow_conflict_hold: bool = False,
    ) -> None:
        handle.validate()
        instant = now or utc_now()

        def read(state: dict[str, Any]) -> tuple[None, bool]:
            records: list[LockRecord] = state["records"]
            for token in handle.tokens:
                matches = [
                    record
                    for record in records
                    if record.key == token.key and record.generation == token.generation
                ]
                if len(matches) != 1 or not self._same_owner(matches[0], handle.owner):
                    self.metrics.increment("fencing_rejections")
                    raise LockOwnershipError("durable lock fencing token is stale")
                record = matches[0]
                if record.conflict_hold and not allow_conflict_hold:
                    raise LockOwnershipError("durable lock is a conflict hold")
                if not record.conflict_hold and not self._record_active(record, instant):
                    raise LockLeaseExpired("durable lock lease expired")
            return None, False

        self._transact(read)

    def renew(
        self,
        handle: LockHandle,
        *,
        now: datetime | None = None,
    ) -> LockHandle:
        handle.validate()
        instant = now or utc_now()
        renewed_at = timestamp(instant)
        expires_at = timestamp(
            instant + timedelta(seconds=handle.timing.lease_seconds)
        )

        def mutate(state: dict[str, Any]) -> tuple[LockHandle, bool]:
            records: list[LockRecord] = state["records"]
            selected: list[LockRecord] = []
            for token in handle.tokens:
                matches = [
                    item for item in records
                    if item.key == token.key and item.generation == token.generation
                ]
                if len(matches) != 1 or not self._same_owner(matches[0], handle.owner):
                    raise LockOwnershipError("durable lock fencing token is stale")
                record = matches[0]
                if record.conflict_hold:
                    raise LockOwnershipError("conflict hold cannot be renewed")
                if not self._record_active(record, instant):
                    raise LockLeaseExpired("durable lock lease expired before renewal")
                selected.append(record)
            self._inject("during_lock_renewal")
            for record in selected:
                record.last_renewed_at = renewed_at
                record.lease_expires_at = expires_at
            renewed = LockHandle(
                owner=handle.owner,
                tokens=handle.tokens,
                acquired_at=handle.acquired_at,
                lease_expires_at=expires_at,
                timing=handle.timing,
            )
            renewed.validate()
            return renewed, True

        try:
            result = self._transact(mutate)
        except DurableLockError:
            self.metrics.increment("renewal_failures")
            self.metrics.increment("fencing_rejections")
            raise
        self.metrics.increment("renewals")
        return result

    def release(
        self, handle: LockHandle, *, pre_dispatch_cleanup: bool = False
    ) -> tuple[str, ...]:
        handle.validate()
        reverse_tokens = tuple(reversed(handle.tokens))

        def mutate(state: dict[str, Any]) -> tuple[tuple[str, ...], bool]:
            records: list[LockRecord] = state["records"]
            selected: list[LockRecord] = []
            for token in reverse_tokens:
                matches = [
                    item for item in records
                    if item.key == token.key and item.generation == token.generation
                ]
                if len(matches) != 1 or not self._same_owner(matches[0], handle.owner):
                    raise LockOwnershipError("durable lock release was fenced")
                if pre_dispatch_cleanup and (matches[0].conflict_hold or matches[0].mode != token.mode):
                    raise LockOwnershipError("pre-dispatch cleanup authority changed")
                selected.append(matches[0])
            self._inject("during_lock_release")
            for record in selected:
                records.remove(record)
            return tuple(token.key for token in reverse_tokens), True

        try:
            released = self._transact(mutate)
        except DurableLockError:
            self.metrics.increment("release_failures")
            self.metrics.increment("fencing_rejections")
            raise
        self.metrics.increment("releases")
        # Cleanup is audited by the durable execution event after the caller
        # leaves its execution transaction; callbacks here would re-enter it.
        for key in (() if pre_dispatch_cleanup else released):
            self.event_sink(
                {
                    "event_type": "lock_released",
                    "task_id": handle.owner.task_id,
                    "attempt_id": handle.owner.attempt_id,
                    "owner_id": handle.owner.owner_id,
                    "lock_key": key,
                }
            )
        return released

    def settle_unrecorded(
        self,
        *,
        owner: LockOwner,
        expected_records: tuple[LockRecord, ...],
        complete_request_hash: str,
        plan_contract_version: int,
        execution_created_at: str,
        execution_updated_at: str,
        persist_tokens: Callable[[LockHandle], None],
        timing: LockTiming,
        now: datetime,
    ) -> int:
        """Bind then release one complete pre-intent acquisition atomically.

        Caller holds the execution transaction and proves terminal zero-dispatch
        authority from the immutable configuration child declaration. Only the
        exact observed, expired, never-renewed, non-held acquisition is eligible.
        A partial set, newer snapshot or any ownership mismatch is not repaired.
        """
        owner.validate()
        timing.validate()
        validate_sha256(complete_request_hash, field_name="complete lock hash")
        if not expected_records or len(expected_records) > MAX_LOCK_TOKENS:
            raise LockOwnershipError("unrecorded lock proof is incomplete")
        created = parse_timestamp(execution_created_at, field_name="created_at")
        updated = parse_timestamp(execution_updated_at, field_name="updated_at")

        def mutate(state: dict[str, Any]) -> tuple[int, bool]:
            selected = sorted(
                (item for item in state["records"] if item.task_id == owner.task_id),
                key=lambda item: item.key.encode("utf-8"),
            )
            expected = sorted(expected_records, key=lambda item: item.key.encode("utf-8"))
            if selected != expected or any(
                not self._same_owner(item, owner)
                or item.conflict_hold
                or self._record_active(item, now)
                or item.last_renewed_at != item.acquired_at
                or not created <= parse_timestamp(item.acquired_at, field_name="acquired_at") <= updated
                for item in selected
            ):
                raise LockOwnershipError("unrecorded lock authority changed")
            # One atomic acquisition has a single timestamp and consecutive
            # byte-sorted generations. The immutable hash proves the full set.
            if len({item.acquired_at for item in selected}) != 1 or any(
                right.generation != left.generation + 1
                for left, right in zip(selected, selected[1:])
            ):
                raise LockOwnershipError("unrecorded acquisition is inconsistent")
            payload = [{"key": item.key, "scopes": list(item.scopes),
                        "mode": item.mode, "reason_codes": list(item.evidence_references)}
                       for item in selected]
            if plan_contract_version == 3:
                # HAMCP-880: contract 3 declares its set by key and mode only.
                payload = [
                    {"key": item["key"], "mode": item["mode"]} for item in payload
                ]
            elif plan_contract_version not in {1, 2}:
                raise LockOwnershipError("unrecorded contract is not known")
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True,
                                    separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
            if digest != complete_request_hash:
                raise LockOwnershipError("unrecorded complete lock hash mismatched")
            handle = LockHandle(
                owner=owner,
                tokens=tuple(LockToken(item.key, item.generation, item.mode) for item in selected),
                acquired_at=selected[0].acquired_at,
                lease_expires_at=selected[0].lease_expires_at,
                timing=timing,
            )
            handle.validate()
            # If this durable write fails, no lock changes. If process loss
            # occurs afterward, the original generation tokens are recoverable.
            persist_tokens(handle)
            self._inject("after_unrecorded_token_binding_before_release")
            for item in selected:
                state["records"].remove(item)
            return len(selected), True

        count = self._transact(mutate)
        self.metrics.increment("releases")
        # The bound durable child event and existing orphan-reconciliation
        # event are audited outside the enclosing execution transaction.
        return count

    def promote_to_conflict_hold(
        self,
        handle: LockHandle,
        *,
        reason_code: str,
    ) -> None:
        self.promote_selective_conflict_hold(
            handle,
            retained_keys=tuple(token.key for token in handle.tokens),
            reason_code=reason_code,
        )

    def promote_selective_conflict_hold(
        self,
        handle: LockHandle,
        *,
        retained_keys: Iterable[str],
        reason_code: str,
        require_expired_non_hold: Callable[[], datetime] | None = None,
    ) -> tuple[LockToken, ...]:
        """Atomically retain exact unresolved targets and release dependencies.

        Conflict holds never expire.  The unchanged fencing generations bind
        every later reconciliation decision to the exact acquired lock set.

        ``require_expired_non_hold`` (a clock) is for a caller that rebuilt the
        owner from stored rows rather than holding the lease: inside the
        transaction, if any of the task's rows that is not yet a conflict hold
        has a lease later than the clock, nothing changes, no event is
        emitted, and ``()`` is returned. A renewal committed before this
        transaction therefore wins; one committed after it is fenced.
        """

        reason = bounded_codes((reason_code,))[0]
        retained = _bytewise(validate_lock_key(key) for key in retained_keys)
        handle_keys = tuple(token.key for token in handle.tokens)
        if not retained or any(key not in handle_keys for key in retained):
            raise LockOwnershipError("selective conflict-hold keys are invalid")

        def mutate(state: dict[str, Any]) -> tuple[tuple[LockToken, ...], bool]:
            records: list[LockRecord] = state["records"]
            selected: list[LockRecord] = []
            for token in handle.tokens:
                matches = [
                    item for item in records
                    if item.key == token.key and item.generation == token.generation
                ]
                if len(matches) != 1 or not self._same_owner(matches[0], handle.owner):
                    raise LockOwnershipError("conflict-hold promotion was fenced")
                selected.append(matches[0])
            if require_expired_non_hold is not None:
                # Sampled after waiting for the transaction and reading storage.
                instant = require_expired_non_hold()
                if any(
                    item.task_id == handle.owner.task_id
                    and not item.conflict_hold
                    and self._record_active(item, instant)
                    for item in records
                ):
                    return (), False
            self._inject("during_selective_hold_promotion")
            held: list[LockToken] = []
            for token, record in zip(handle.tokens, selected, strict=True):
                if token.key not in retained:
                    records.remove(record)
                    continue
                record.conflict_hold = True
                record.evidence_references = _bytewise(
                    (*record.evidence_references, reason)
                )
                if len(record.evidence_references) > 16:
                    raise LockOwnershipError("conflict-hold evidence bound exceeded")
                held.append(token)
            return tuple(held), True

        held = self._transact(mutate)
        if not held:
            return held
        self.event_sink(
            {
                "event_type": "conflict_hold_created",
                "task_id": handle.owner.task_id,
                "attempt_id": handle.owner.attempt_id,
                "owner_id": handle.owner.owner_id,
                "reason_code": reason,
                "conflict_hold": True,
            }
        )
        return held

    def release_conflict_hold(
        self,
        *,
        owner: LockOwner,
        tokens: Iterable[LockToken],
        reason_code: str,
    ) -> tuple[str, ...]:
        """Release an exact, fencing-safe hold after governed reconciliation."""

        owner.validate()
        reason = bounded_codes((reason_code,))[0]
        selected_tokens = tuple(tokens)
        if not selected_tokens:
            raise LockOwnershipError("conflict-hold release is empty")
        for token in selected_tokens:
            token.validate()

        def mutate(state: dict[str, Any]) -> tuple[tuple[str, ...], bool]:
            records: list[LockRecord] = state["records"]
            selected: list[LockRecord] = []
            for token in selected_tokens:
                matches = [
                    item
                    for item in records
                    if item.key == token.key
                    and item.generation == token.generation
                ]
                if (
                    len(matches) != 1
                    or not self._same_owner(matches[0], owner)
                    or not matches[0].conflict_hold
                ):
                    raise LockOwnershipError("conflict-hold release was fenced")
                selected.append(matches[0])
            self._inject("during_conflict_hold_release")
            for record in selected:
                records.remove(record)
            return tuple(token.key for token in selected_tokens), True

        released = self._transact(mutate)
        self.event_sink(
            {
                "event_type": "conflict_hold_released",
                "task_id": owner.task_id,
                "attempt_id": owner.attempt_id,
                "owner_id": owner.owner_id,
                "reason_code": reason,
            }
        )
        return released

    @staticmethod
    def _stored_hold_rows(
        state: Mapping[str, Any],
        owner: LockOwner,
        expected: list[dict[str, Any]],
    ) -> list[LockRecord]:
        """Every row of the task, and every expected row under any task."""

        identities = {(row["key"], row["generation"]) for row in expected}
        return [
            item
            for item in state["records"]
            if item.task_id == owner.task_id
            or (item.key, item.generation) in identities
        ]

    def release_exact_conflict_hold(
        self,
        *,
        owner: LockOwner,
        rows: Iterable[LockRecord],
        reason_code: str,
    ) -> HoldReleaseResult:
        """HAMCP-878: release a hold that is exactly the rows the caller saw.

        ``rows`` are all rows of the task. They are compared in full, in the
        transaction that removes them. A release that was refused or failed is
        read again, so the answer says what is stored and not what was tried.
        """

        owner.validate()
        reason = bounded_codes((reason_code,))[0]
        expected = sorted(
            (row.to_dict() for row in rows),
            key=lambda row: (row["key"].encode("utf-8"), row["generation"]),
        )
        if not expected:
            raise LockOwnershipError("conflict-hold release is empty")

        def mutate(state: dict[str, Any]) -> tuple[None, bool]:
            stored = self._stored_hold_rows(state, owner, expected)
            if [item.to_dict() for item in stored] != expected or not all(
                item.conflict_hold and self._same_owner(item, owner)
                for item in stored
            ):
                raise LockOwnershipError("conflict-hold release was fenced")
            self._inject("during_conflict_hold_release")
            for item in stored:
                state["records"].remove(item)
            return None, True

        try:
            self._transact(mutate)
        except Exception:
            return self._hold_after_failed_release(owner, expected)
        try:
            self.event_sink(
                {
                    "event_type": "conflict_hold_released",
                    "task_id": owner.task_id,
                    "attempt_id": owner.attempt_id,
                    "owner_id": owner.owner_id,
                    "reason_code": reason,
                }
            )
        except Exception:
            pass  # The confirmed release stands without its event.
        return HoldReleaseResult.RELEASED

    def _hold_after_failed_release(
        self, owner: LockOwner, expected: list[dict[str, Any]]
    ) -> HoldReleaseResult:
        """Read the rows again in a transaction of its own; write nothing.

        A missing lock file reads as an empty one. That is no sign of this
        release, which always leaves a file, so nothing is concluded from it.
        """

        def read(
            state: dict[str, Any],
        ) -> tuple[list[dict[str, Any]] | None, bool]:
            if not self.state_path.exists():
                return None, False
            stored = self._stored_hold_rows(state, owner, expected)
            return [item.to_dict() for item in stored], False

        try:
            left = self._transact(read)
        except Exception:
            return HoldReleaseResult.UNKNOWN
        if left is None:
            return HoldReleaseResult.UNKNOWN
        if left == expected:
            return HoldReleaseResult.UNCHANGED
        return (
            HoldReleaseResult.UNKNOWN if left else HoldReleaseResult.GONE_UNCONFIRMED
        )

    def expired_records(self, *, now: datetime | None = None) -> tuple[LockRecord, ...]:
        instant = now or utc_now()

        def read(state: dict[str, Any]) -> tuple[tuple[LockRecord, ...], bool]:
            records = tuple(
                LockRecord.from_dict(item.to_dict())
                for item in state["records"]
                if not item.conflict_hold
                and parse_timestamp(item.lease_expires_at, field_name="lease_expires_at")
                <= instant
            )
            return records, False

        return self._transact(read)

    def recover_expired(
        self,
        decisions: Mapping[tuple[str, int], StaleRecoveryDecision],
        *,
        transfer_owner: LockOwner | None = None,
        transfer_timing: LockTiming | None = None,
        now: datetime | None = None,
    ) -> StaleRecoveryResult:
        for decision in decisions.values():
            decision.validate()
        if transfer_owner is not None:
            transfer_owner.validate()
        if transfer_timing is not None:
            transfer_timing.validate()
        instant = now or utc_now()

        def mutate(state: dict[str, Any]) -> tuple[StaleRecoveryResult, bool]:
            records: list[LockRecord] = state["records"]
            released: list[LockToken] = []
            held: list[LockToken] = []
            transferred: list[LockToken] = []
            transferred_at = timestamp(instant)
            transferred_expiry = (
                timestamp(instant + timedelta(seconds=transfer_timing.lease_seconds))
                if transfer_timing is not None
                else None
            )
            changed = False
            for identity, decision in sorted(decisions.items()):
                key, generation = identity
                matches = [
                    item for item in records
                    if item.key == key and item.generation == generation
                ]
                if len(matches) != 1:
                    raise LockOwnershipError("stale recovery generation changed")
                record = matches[0]
                if record.conflict_hold or self._record_active(record, instant):
                    raise LockOwnershipError("stale recovery requires an expired lease")
                token = LockToken(record.key, record.generation, record.mode)
                if decision.action == StaleRecoveryAction.RELEASE:
                    records.remove(record)
                    released.append(token)
                elif decision.action == StaleRecoveryAction.CONFLICT_HOLD:
                    record.conflict_hold = True
                    record.evidence_references = _bytewise(
                        (*record.evidence_references, decision.reason_code)
                    )
                    held.append(token)
                else:
                    if transfer_owner is None or transfer_timing is None or transferred_expiry is None:
                        raise LockOwnershipError("stale transfer requires an owner and timing")
                    if (
                        transfer_owner.task_id != record.task_id
                        or transfer_owner.plan_id != record.plan_id
                        or transfer_owner.operation_id != record.operation_id
                        or transfer_owner.attempt_id != record.attempt_id
                    ):
                        raise LockOwnershipError("stale transfer changed durable task identity")
                    new_generation = state["next_generation"]
                    state["next_generation"] += 1
                    record.owner_id = transfer_owner.owner_id
                    record.acquired_at = transferred_at
                    record.last_renewed_at = transferred_at
                    record.lease_expires_at = transferred_expiry
                    record.generation = new_generation
                    record.evidence_references = _bytewise(
                        (*record.evidence_references, decision.reason_code)
                    )
                    transferred.append(
                        LockToken(record.key, new_generation, record.mode)
                    )
                changed = True
            handle = None
            if transferred:
                handle = LockHandle(
                    owner=transfer_owner,
                    tokens=tuple(sorted(transferred, key=lambda item: item.key.encode("utf-8"))),
                    acquired_at=transferred_at,
                    lease_expires_at=str(transferred_expiry),
                    timing=transfer_timing,
                )
                handle.validate()
            return (
                StaleRecoveryResult(
                    released=tuple(released),
                    held=tuple(held),
                    transferred_handle=handle,
                ),
                changed,
            )

        result = self._transact(mutate)
        recovered_count = len(result.released) + len(result.held)
        if result.transferred_handle is not None:
            recovered_count += len(result.transferred_handle.tokens)
        self.metrics.increment("stale_recoveries", recovered_count)
        return result

    def records(self) -> tuple[LockRecord, ...]:
        def read(state: dict[str, Any]) -> tuple[tuple[LockRecord, ...], bool]:
            return (
                tuple(LockRecord.from_dict(item.to_dict()) for item in state["records"]),
                False,
            )

        return self._transact(read)

    def snapshot(self, *, now: datetime | None = None) -> dict[str, int]:
        instant = now or utc_now()
        records = self.records()
        active = sum(self._record_active(item, instant) for item in records)
        holds = sum(item.conflict_hold for item in records)
        expired = len(records) - active
        return self.metrics.snapshot(
            current_active_lock_count=active,
            current_conflict_hold_count=holds,
            current_expired_lease_count=expired,
        )

    def cleanup_orphaned_temporary_files(
        self,
        *,
        now_epoch: float | None = None,
    ) -> int:
        cutoff = (now_epoch if now_epoch is not None else time.time()) - (
            ORPHAN_TEMP_RETENTION_SECONDS
        )
        removed = 0
        with self._exclusive_transaction():
            for path in sorted(self.root.glob(f"{LOCK_TEMP_PREFIX}*")):
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                        removed += 1
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise LockStorageError(
                        "durable lock temporary cleanup failed"
                    ) from exc
        return removed
