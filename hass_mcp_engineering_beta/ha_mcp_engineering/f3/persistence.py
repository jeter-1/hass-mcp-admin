"""Durable attempt and dispatch-intent persistence for F3-A."""

from __future__ import annotations

from contextlib import contextmanager
import copy
from dataclasses import dataclass
from datetime import datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, TypeVar

from .models import (
    EXECUTION_RECORD_SCHEMA_VERSION,
    F3_ADAPTER_CONTRACT_MODEL,
    MAX_EXECUTION_EVENTS,
    NORMALIZED_OUTCOME_TO_TASK_STATE,
    ExecutionIdentity,
    ExecutionRecord,
    ExecutorTiming,
    LockHandle,
    append_execution_event,
    bounded_diagnostics,
    parse_timestamp,
    timestamp,
    utc_now,
    validate_identifier,
    validate_sha256,
)
from .observability import EventSink, ExecutorMetrics, null_event_sink


EXECUTION_NAMESPACE = "f3-operation-executions-v1"
EXECUTION_TRANSACTION_FILE = ".transaction.lock"
EXECUTION_TEMP_PREFIX = ".execution.tmp-"
EXECUTION_RETENTION_DAYS = 90


# HAMCP-379 recovery containment (opt-in; see SharedOperationExecutor).
#
# Completed observation: an ``observation_recorded`` event without the
# ``observation_failed`` code. It is written only after the adapter's read
# returned. A read that raised, a pass cancelled during its read and a pass
# that yielded without reading complete no observation.
#
# Counted recovery claims: walking the ``recovery_claimed`` events after the
# most recent completed observation (or the whole record when there is none),
# a claim counts when it is the first of them, or when its ``occurred_at`` is
# at least _RECOVERY_CLAIM_WINDOW_SECONDS from the previous counted claim's, by
# absolute distance so a clock step back cannot make every claim count. A
# claim that does not count does not move that start point.
#
# Under containment a claim that would not count appends no bookkeeping event,
# and ``recovery_locks_transferred`` and ``execution_claim_yielded`` are each
# appended at most once after the latest counted ``recovery_claimed``. The
# claim counters, claim expiry and lock tokens still update every time.
#
# The recovery pass whose claim brings the count to RECOVERY_CLAIM_BOUND
# settles the task to manual review without another read.
RECOVERY_CLAIM_BOUND = 8
# Equal to fan.service.RECOVERY_SWEEP_SECONDS (a test keeps them equal); f3
# does not import the typed write families.
_RECOVERY_CLAIM_WINDOW_SECONDS = 30
# Backstop: a recovery claim that finds this many events settles the task too.
RECOVERY_SETTLE_BOUND = MAX_EXECUTION_EVENTS - 8
# Recovery bookkeeping: these events carry no readback or dispatch evidence.
RECOVERY_BOOKKEEPING_EVENT_TYPES = frozenset(
    {"recovery_claimed", "recovery_locks_transferred", "execution_claim_yielded"}
)
# Room a record already at the event bound needs before it can settle: one
# claim event that names the number of dropped events, and the settlement.
_SETTLEMENT_EVENTS = 2
# Diagnostic code prefix; the suffix is the number of dropped events.
RECOVERY_DROPPED_CODE_PREFIX = "recovery_bookkeeping_dropped_"

# HAMCP-789: the F3 child store only (``settles_at_event_bound``).
#
# A pre-intent claim that finds this many events settles the child instead of
# trying again. One dispatching pass from a reclaim at n ends at n + 8 at most
# and the recovery after it needs 5 more, so n + 7 + 5 <= MAX_EXECUTION_EVENTS
# gives n <= 116; 112 leaves a margin (a test derives both numbers).
PRE_INTENT_SETTLE_BOUND = MAX_EXECUTION_EVENTS - 16
PRE_INTENT_BOUND_REASON = "pre_intent_event_bound"
# The record is full, and events that could make room are not yet in the audit
# log. Nothing was changed; the same step can be tried again later.
RECORD_AUDIT_PENDING_REASON = "execution_record_audit_pending"
# HAMCP-797: on ``execution_claim_yielded``, the claim just before it was given
# back unused, because a Core restart window opened before its read.
CORE_WINDOW_CLAIM_RETURNED = "core_window_claim_returned"
# One whole pre-intent retry: nothing of it is evidence once it was delivered.
_RETRY_CYCLE = ("locks_acquired", "preflight_completed", "pre_intent_retry_required")


def _completed_observation(event: dict[str, Any]) -> bool:
    return (
        event["event_type"] == "observation_recorded"
        and "observation_failed" not in event["diagnostic_codes"]
    )


def _claim_counts(anchor: datetime | None, occurred_at: datetime) -> bool:
    return anchor is None or (
        abs((occurred_at - anchor).total_seconds())
        >= _RECOVERY_CLAIM_WINDOW_SECONDS
    )


def _returned_claims(events: list[dict[str, Any]]) -> dict[int, int]:
    """HAMCP-797: index of each claim given back unused -> index of its mark.

    The mark is written only by the pass that recorded the claim, so it always
    belongs to the latest ``recovery_claimed`` before it.
    """
    returned: dict[int, int] = {}
    claimed: int | None = None
    for index, event in enumerate(events):
        if event["event_type"] == "recovery_claimed":
            claimed = index
        elif (
            claimed is not None
            and event["event_type"] == "execution_claim_yielded"
            and CORE_WINDOW_CLAIM_RETURNED in event["diagnostic_codes"]
        ):
            returned[claimed] = index
    return returned


def _counted_recovery_claims(
    events: list[dict[str, Any]],
) -> tuple[int, datetime | None, int | None]:
    """Walk the record (see above); a claim given back unused never counts.

    Returns the counted claims since the last completed observation, the
    ``occurred_at`` of the latest of them (None when there is none), and the
    index of the latest counted claim in the whole record.
    """
    count = 0
    anchor: datetime | None = None
    latest: int | None = None
    returned = _returned_claims(events)
    for index, event in enumerate(events):
        if _completed_observation(event):
            count, anchor = 0, None
            continue
        if event["event_type"] != "recovery_claimed" or index in returned:
            continue
        occurred_at = parse_timestamp(
            event["occurred_at"], field_name="occurred_at"
        )
        if _claim_counts(anchor, occurred_at):
            count, anchor, latest = count + 1, occurred_at, index
    return count, anchor, latest


def consecutive_recovery_claims(events: list[dict[str, Any]]) -> int:
    """Counted recovery claims since the last completed observation."""
    return _counted_recovery_claims(events)[0]


def recovery_bound_reached(record: ExecutionRecord) -> bool:
    return (
        consecutive_recovery_claims(record.events) >= RECOVERY_CLAIM_BOUND
        or len(record.events) >= RECOVERY_SETTLE_BOUND
    )


def _bookkeeping_suppressed(
    record: ExecutionRecord, event_type: str, occurred_at: str
) -> bool:
    """Under containment: is this bookkeeping event left out (see above)?"""
    _, anchor, latest = _counted_recovery_claims(record.events)
    if event_type == "recovery_claimed":
        return not _claim_counts(
            anchor, parse_timestamp(occurred_at, field_name="occurred_at")
        )
    return latest is not None and any(
        event["event_type"] == event_type
        for event in record.events[latest + 1 :]
    )


def _append_recovery_bookkeeping(
    record: ExecutionRecord,
    *,
    containment: bool,
    event_type: str,
    occurred_at: str,
    diagnostic_codes: tuple[str, ...],
) -> None:
    """Append one bookkeeping event; under containment, only when it counts.

    A task at the recovery bound only waits to settle. Its waiting passes
    append nothing, so the settlement event always fits. Below the bound, a
    claim that does not count, and a repeated lock transfer or yield after the
    latest counted claim, append nothing either (see above).
    """
    if containment and (
        recovery_bound_reached(record)
        or _bookkeeping_suppressed(record, event_type, occurred_at)
    ):
        return
    append_execution_event(
        record,
        event_type=event_type,
        occurred_at=occurred_at,
        diagnostic_codes=diagnostic_codes,
    )


class ExecutionStorageError(RuntimeError):
    pass


class ExecutionRecordCorrupt(ExecutionStorageError):
    pass


def record_audit_pending(error: BaseException) -> bool:
    """Is this the retryable refusal of a full, not fully audited record?"""
    return (
        isinstance(error, ExecutionStorageError)
        and error.args == (RECORD_AUDIT_PENDING_REASON,)
    )


def _trim_steps(record: ExecutionRecord, delivered_through: int):
    """Yield (kept, dropped indexes) for each further event group removed.

    Only recovery bookkeeping, pre-intent reclaims and whole pre-intent retry
    cycles, and only events the audit log already has. The lifecycle validator
    checks every candidate, so a removal that would make the history invalid
    (the oldest reclaim of an interrupted lock acquisition, for example) is
    passed over and a later one is tried. The record itself is not changed.
    A claim that was given back unused goes together with its mark (HAMCP-797):
    without the mark it would count, and the mark alone would hit another claim.
    """
    types = [event["event_type"] for event in record.events[:delivered_through]]
    groups: list[tuple[int, ...]] = []
    returned = _returned_claims(record.events)
    marks = set(returned.values())
    for index, event_type in enumerate(types):
        if index in marks:
            continue
        if index in returned:
            if returned[index] < len(types):
                groups.append((index, returned[index]))
        elif (
            event_type in RECOVERY_BOOKKEEPING_EVENT_TYPES
            or event_type == "execution_reclaimed"
        ):
            groups.append((index,))
        elif tuple(types[index : index + len(_RETRY_CYCLE)]) == _RETRY_CYCLE:
            groups.append(tuple(range(index, index + len(_RETRY_CYCLE))))
    groups.sort(
        key=lambda group: (
            types[group[0]] not in RECOVERY_BOOKKEEPING_EVENT_TYPES,
            group,
        )
    )
    trial = copy.deepcopy(record)
    dropped: set[int] = set()
    for group in groups:
        candidate = dropped | set(group)
        trial.events = [
            {**event, "sequence": sequence}
            for sequence, event in enumerate(
                (
                    event
                    for index, event in enumerate(record.events)
                    if index not in candidate
                ),
                start=1,
            )
        ]
        try:
            trial.validate()
        except ValueError:
            continue
        dropped = candidate
        yield trial.events, tuple(sorted(dropped))


def trim_plan(
    record: ExecutionRecord, need: int, delivered_through: int
) -> tuple[list[dict[str, Any]], tuple[int, ...]] | None:
    """The smallest trim that leaves room for ``need`` events, or None."""
    if len(record.events) + need <= MAX_EXECUTION_EVENTS:
        return list(record.events), ()
    for kept, dropped in _trim_steps(record, delivered_through):
        if len(kept) + need <= MAX_EXECUTION_EVENTS:
            return kept, dropped
    return None


def trimmed_events(
    stored: ExecutionRecord,
    events: list[dict[str, Any]],
    delivered_through: int,
) -> tuple[int, ...] | None:
    """Which stored events does this history lack? None: not a valid trim."""
    if events[: len(stored.events)] == stored.events:
        return ()
    for kept, dropped in _trim_steps(stored, delivered_through):
        if events[: len(kept)] == kept:
            return dropped
    return None


class DuplicateExecutionActive(ExecutionStorageError):
    def __init__(self, record: ExecutionRecord):
        super().__init__("execution task is already active")
        self.record = record


class BlindRedispatchProhibited(ExecutionStorageError):
    pass


class ExecutionClaimLost(ExecutionStorageError):
    pass


@dataclass(frozen=True)
class ExecutionClaim:
    record: ExecutionRecord
    claim_generation: int
    created: bool
    # This claim itself appended a ``recovery_claimed`` event.
    recovery_event: bool = False


FaultHook = Callable[[str], None]
T = TypeVar("T")


class DurableExecutionRepository:
    """Versioned attempt records with a durable one-dispatch boundary."""

    # HAMCP-789: only the F3 child store settles pre-intent work at the event
    # bound and trims a full record. The typed write families, which also use
    # recovery containment, keep their behaviour.
    settles_at_event_bound = False

    def _make_room(self, record: ExecutionRecord, need: int) -> int:
        """Drop events so ``need`` more fit; return how many were dropped.

        Called in the transaction, on the record as it was read, before any
        other change to it. This store drops nothing here.
        """
        del record, need
        return 0

    def __init__(
        self,
        root: str | Path,
        *,
        retention_days: int = EXECUTION_RETENTION_DAYS,
        metrics: ExecutorMetrics | None = None,
        event_sink: EventSink | None = None,
        fault_hook: FaultHook | None = None,
    ):
        if not 1 <= retention_days <= 365:
            raise ValueError("execution retention is invalid")
        self.root = Path(root) / EXECUTION_NAMESPACE
        self.transaction_path = self.root / EXECUTION_TRANSACTION_FILE
        self.retention_days = retention_days
        self.metrics = metrics or ExecutorMetrics()
        self.event_sink = event_sink or null_event_sink
        self._fault_hook = fault_hook
        self._thread_lock = threading.RLock()
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.transaction_path.touch(exist_ok=True)
        except OSError as exc:
            raise ExecutionStorageError(
                "unable to initialize durable execution storage"
            ) from exc

    def _inject(self, stage: str) -> None:
        if self._fault_hook is not None:
            self._fault_hook(stage)

    @staticmethod
    def _record_name(task_id: str) -> str:
        validate_identifier(task_id, field_name="task_id")
        return hashlib.sha256(task_id.encode("utf-8")).hexdigest() + ".json"

    def _path(self, task_id: str) -> Path:
        return self.root / self._record_name(task_id)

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
        except ExecutionStorageError:
            raise
        except OSError as exc:
            raise ExecutionStorageError(
                "durable execution transaction failed"
            ) from exc

    def _read_unlocked(self, task_id: str) -> ExecutionRecord | None:
        path = self._path(task_id)
        try:
            self._inject("before_execution_read")
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ExecutionStorageError("execution record read failed") from exc
        except json.JSONDecodeError as exc:
            raise ExecutionRecordCorrupt("execution record is corrupt") from exc
        try:
            record = ExecutionRecord.from_dict(value)
        except (KeyError, TypeError, ValueError) as exc:
            raise ExecutionRecordCorrupt("execution record is corrupt") from exc
        if record.execution_identity().task_id != task_id:
            raise ExecutionRecordCorrupt("execution record identity is corrupt")
        return record

    def _write_unlocked(self, record: ExecutionRecord) -> None:
        record.validate()
        path = self._path(record.execution_identity().task_id)
        temporary = self.root / (
            f"{EXECUTION_TEMP_PREFIX}{os.getpid()}-{threading.get_ident()}-{time.time_ns()}"
        )
        payload = json.dumps(
            record.to_dict(), sort_keys=True, separators=(",", ":")
        )
        try:
            self._inject("before_execution_write")
            with open(temporary, "x", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            self._inject("before_execution_replace")
            os.replace(temporary, path)
            directory_fd = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            self._inject("after_execution_replace")
        except ExecutionStorageError:
            raise
        except OSError as exc:
            raise ExecutionStorageError(
                "atomic execution-record write failed"
            ) from exc
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _prepared_identity(prepared: object) -> tuple[str, str, str, str, str]:
        try:
            adapter_model = str(getattr(prepared, "contract_model"))
            adapter_id = str(getattr(prepared, "adapter_id"))
            operation = str(getattr(prepared, "operation"))
            target = getattr(prepared, "target")
            target_type = str(getattr(target, "target_type"))
            target_id = str(getattr(target, "target_id"))
            prepared_hash = str(getattr(prepared, "prepared_operation_hash"))
        except AttributeError as exc:
            raise ExecutionStorageError("prepared operation identity is invalid") from exc
        if adapter_model != F3_ADAPTER_CONTRACT_MODEL:
            raise ExecutionStorageError("prepared operation model is invalid")
        validate_identifier(adapter_id, field_name="adapter_id")
        validate_identifier(operation, field_name="operation")
        validate_identifier(target_type, field_name="target_type")
        validate_identifier(target_id, field_name="target_id")
        validate_sha256(prepared_hash, field_name="prepared_operation_hash")
        return adapter_id, operation, target_type, target_id, prepared_hash

    @staticmethod
    def _require_same_operation(
        record: ExecutionRecord,
        identity: ExecutionIdentity,
        prepared: object,
    ) -> None:
        adapter_id, operation, target_type, target_id, prepared_hash = (
            DurableExecutionRepository._prepared_identity(prepared)
        )
        durable = record.execution_identity()
        if (
            durable.task_id != identity.task_id
            or durable.plan_id != identity.plan_id
            or durable.attempt_id != identity.attempt_id
            or record.adapter_id != adapter_id
            or record.operation != operation
            or record.target
            != {"target_type": target_type, "target_id": target_id}
            or record.prepared_operation_hash != prepared_hash
        ):
            raise ExecutionRecordCorrupt(
                "task identity was reused for a different prepared operation"
            )

    def claim(
        self,
        *,
        identity: ExecutionIdentity,
        prepared: object,
        timing: ExecutorTiming,
        now: datetime | None = None,
        recovery_containment: bool = False,
    ) -> ExecutionClaim:
        identity.validate()
        timing.validate()
        instant = now or utc_now()
        now_text = timestamp(instant)
        claim_expiry = timestamp(
            instant + timedelta(seconds=timing.claim_lease_seconds)
        )
        adapter_id, operation, target_type, target_id, prepared_hash = (
            self._prepared_identity(prepared)
        )
        with self._exclusive_transaction():
            record = self._read_unlocked(identity.task_id)
            if record is None:
                record = ExecutionRecord(
                    schema_version=EXECUTION_RECORD_SCHEMA_VERSION,
                    identity={
                        "task_id": identity.task_id,
                        "plan_id": identity.plan_id,
                        "attempt_id": identity.attempt_id,
                        "request_id": identity.request_id,
                        "owner_id": identity.owner_id,
                    },
                    adapter_model=F3_ADAPTER_CONTRACT_MODEL,
                    adapter_id=adapter_id,
                    operation=operation,
                    target={"target_type": target_type, "target_id": target_id},
                    prepared_operation_hash=prepared_hash,
                    state="planning",
                    normalized_outcome=None,
                    task_state="created",
                    terminal=False,
                    created_at=now_text,
                    updated_at=now_text,
                    claim_generation=1,
                    claim_expires_at=claim_expiry,
                )
                append_execution_event(
                    record, event_type="execution_started", occurred_at=now_text
                )
                self._write_unlocked(record)
                return ExecutionClaim(record, 1, True)
            self._require_same_operation(record, identity, prepared)
            if record.terminal:
                return ExecutionClaim(record, record.claim_generation, False)
            durable_identity = record.execution_identity()
            claim_active = (
                parse_timestamp(
                    record.claim_expires_at, field_name="claim_expires_at"
                )
                > instant
            )
            if claim_active:
                raise DuplicateExecutionActive(record)
            if record.dispatch_intent is not None:
                # Claim transfer permits observation-only reconstruction.  It
                # never clears durable intent or the consumed dispatch count.
                record.identity["owner_id"] = identity.owner_id
                record.identity["request_id"] = identity.request_id
                record.claim_generation += 1
                record.claim_expires_at = claim_expiry
                dropped = (
                    self._make_room(record, _SETTLEMENT_EVENTS)
                    if self.settles_at_event_bound
                    and len(record.events) >= MAX_EXECUTION_EVENTS
                    else self._reserve_settlement_events(record)
                    if recovery_containment and not self.settles_at_event_bound
                    else 0
                )
                claimed_after = len(record.events)
                if dropped:
                    # The one event a trimmed record gains before it settles.
                    append_execution_event(
                        record,
                        event_type="recovery_claimed",
                        occurred_at=now_text,
                        diagnostic_codes=(
                            "redispatch_prohibited",
                            f"{RECOVERY_DROPPED_CODE_PREFIX}{dropped}",
                        ),
                    )
                else:
                    _append_recovery_bookkeeping(
                        record,
                        containment=recovery_containment,
                        event_type="recovery_claimed",
                        occurred_at=now_text,
                        diagnostic_codes=("redispatch_prohibited",),
                    )
                self._write_unlocked(record)
                return ExecutionClaim(
                    record,
                    record.claim_generation,
                    False,
                    recovery_event=len(record.events) > claimed_after,
                )
            if (
                self.settles_at_event_bound
                and len(record.events) >= PRE_INTENT_SETTLE_BOUND
            ):
                # Nothing was sent. The caller finds a finished record.
                self._make_room(record, 1)
                record.claim_generation += 1
                self._finish_pre_dispatch(
                    record,
                    outcome="failed_pre_dispatch",
                    occurred_at=now_text,
                    diagnostic_codes=(PRE_INTENT_BOUND_REASON,),
                )
                self._write_unlocked(record)
                return ExecutionClaim(record, record.claim_generation, False)
            record.identity["owner_id"] = identity.owner_id
            record.identity["request_id"] = identity.request_id
            record.claim_generation += 1
            record.claim_expires_at = claim_expiry
            record.state = "planning"
            record.task_state = "preflight"
            record.normalized_outcome = None
            append_execution_event(
                record, event_type="execution_reclaimed", occurred_at=now_text
            )
            self._write_unlocked(record)
            return ExecutionClaim(record, record.claim_generation, False)

    @staticmethod
    def _finish_pre_dispatch(
        record: ExecutionRecord,
        *,
        outcome: str,
        occurred_at: str,
        diagnostic_codes: tuple[str, ...],
    ) -> None:
        record.normalized_outcome = outcome
        record.task_state = NORMALIZED_OUTCOME_TO_TASK_STATE[outcome]
        record.state = "terminal"
        record.terminal = True
        append_execution_event(
            record,
            event_type="pre_dispatch_terminal",
            occurred_at=occurred_at,
            diagnostic_codes=diagnostic_codes,
        )

    @staticmethod
    def _reserve_settlement_events(record: ExecutionRecord) -> int:
        """Make room to settle a record written at the event bound.

        HAMCP-379: releases before containment could fill a record with
        recovery bookkeeping, after which no terminal event fits. Only then,
        drop the newest bookkeeping events (never another event type, never an
        attempt counter) and return how many were dropped. A record that grew
        under containment settles before it can get here.
        """
        if len(record.events) < MAX_EXECUTION_EVENTS:
            return 0
        kept: list[dict[str, Any]] = []
        dropped = 0
        for event in reversed(record.events):
            if (
                dropped < _SETTLEMENT_EVENTS
                and event["event_type"] in RECOVERY_BOOKKEEPING_EVENT_TYPES
            ):
                dropped += 1
                continue
            kept.append(event)
        if dropped < _SETTLEMENT_EVENTS:
            return 0
        record.events = [
            {**event, "sequence": sequence}
            for sequence, event in enumerate(reversed(kept), start=1)
        ]
        return dropped

    @staticmethod
    def _require_claim(
        record: ExecutionRecord,
        *,
        owner_id: str,
        claim_generation: int,
    ) -> None:
        if (
            record.execution_identity().owner_id != owner_id
            or record.claim_generation != claim_generation
        ):
            raise ExecutionClaimLost("execution claim was fenced")

    def mutate_claimed(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        mutator: Callable[[ExecutionRecord], None],
    ) -> ExecutionRecord:
        with self._exclusive_transaction():
            record = self._read_unlocked(task_id)
            if record is None:
                raise ExecutionRecordCorrupt("execution record is missing")
            self._require_claim(
                record,
                owner_id=owner_id,
                claim_generation=claim_generation,
            )
            mutator(record)
            record.validate()
            self._write_unlocked(record)
            return record

    def record_locks(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        handle: LockHandle,
        now: datetime | None = None,
    ) -> ExecutionRecord:
        now_text = timestamp(now or utc_now())
        handle.validate()

        def update(record: ExecutionRecord) -> None:
            if record.terminal:
                raise ExecutionStorageError("terminal execution cannot acquire locks")
            if record.dispatch_intent is not None:
                raise BlindRedispatchProhibited(
                    "locks cannot create a new dispatch after durable intent"
                )
            record.lock_tokens = [
                {
                    "key": token.key,
                    "generation": token.generation,
                    "mode": token.mode,
                    "owner_id": handle.owner.owner_id,
                }
                for token in handle.tokens
            ]
            record.state = "preflight"
            record.task_state = "preflight"
            append_execution_event(
                record, event_type="locks_acquired", occurred_at=now_text
            )

        return self.mutate_claimed(
            task_id,
            owner_id=owner_id,
            claim_generation=claim_generation,
            mutator=update,
        )

    def fail_lock_acquisition(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        cleanup: Callable[[], None] | None,
        now: datetime | None = None,
    ) -> tuple[ExecutionRecord, tuple[str, ...]]:
        """Fence cleanup against claim/intent changes, even if a write fails.

        The execution transaction precedes the lock-store transaction. Cleanup
        never follows a failed authority read, a lost claim or dispatch intent.
        A process loss remains recoverable from the durable stores, not finally.
        """
        now_text = timestamp(now or utc_now())
        codes: tuple[str, ...] = ()
        try:
            with self._exclusive_transaction():
                record = self._read_unlocked(task_id)
                if record is None:
                    raise ExecutionStorageError("failed lock execution is missing")
                self._require_claim(record, owner_id=owner_id, claim_generation=claim_generation)
                if record.dispatch_intent is not None or record.dispatch_count:
                    raise BlindRedispatchProhibited("post-intent locks require recovery")
                if record.terminal:
                    raise ExecutionStorageError("terminal execution cannot be reclassified")
                # Before the cleanup, which must not run for a refused step.
                self._make_room(record, 2)
                record.normalized_outcome = "failed_pre_dispatch"
                record.task_state = "failed_pre_dispatch"
                record.state = "terminal"
                record.terminal = True
                append_execution_event(record, event_type="pre_dispatch_terminal",
                                       occurred_at=now_text, diagnostic_codes=("lock_storage_failure",))
                write_error: Exception | None = None
                try:
                    self._write_unlocked(record)
                except (ExecutionStorageError, ValueError) as exc:
                    write_error = exc
                cleanup_code = "lock_cleanup_not_acquired"
                if cleanup is not None:
                    try:
                        cleanup()
                        cleanup_code = "lock_cleanup_completed"
                    except Exception:
                        # Deliberate process loss (BaseException) is not swallowed.
                        cleanup_code = "lock_cleanup_failed"
                codes = ("lock_storage_failure", cleanup_code)
                if write_error is not None:
                    codes += ("lock_terminalization_failed",)
                if write_error is not None:
                    raise write_error
                append_execution_event(record, event_type="pre_dispatch_terminal",
                                       occurred_at=now_text, diagnostic_codes=codes)
                self._write_unlocked(record)
                return record, codes
        finally:
            if codes:
                try:
                    self.event_sink({"event_type": "lock_failure_cleanup",
                                     "task_id": task_id, "owner_id": owner_id,
                                     "diagnostic_codes": list(codes)})
                except Exception:
                    # Reporting cannot replace the original storage error or
                    # claim that a failed terminal write became durable.
                    pass

    def replace_recovery_locks(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        handle: LockHandle,
        now: datetime | None = None,
        recovery_containment: bool = False,
    ) -> ExecutionRecord:
        now_text = timestamp(now or utc_now())
        handle.validate()

        def update(record: ExecutionRecord) -> None:
            if record.dispatch_intent is None:
                raise ExecutionStorageError(
                    "recovery lock transfer requires durable intent"
                )
            record.lock_tokens = [
                {
                    "key": token.key,
                    "generation": token.generation,
                    "mode": token.mode,
                    "owner_id": handle.owner.owner_id,
                }
                for token in handle.tokens
            ]
            record.dispatch_intent["lock_tokens"] = [
                dict(item) for item in record.lock_tokens
            ]
            _append_recovery_bookkeeping(
                record,
                containment=recovery_containment,
                event_type="recovery_locks_transferred",
                occurred_at=now_text,
                diagnostic_codes=("observation_only",),
            )

        return self.mutate_claimed(
            task_id,
            owner_id=owner_id,
            claim_generation=claim_generation,
            mutator=update,
        )

    def record_preflight(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        now: datetime | None = None,
    ) -> ExecutionRecord:
        now_text = timestamp(now or utc_now())

        def update(record: ExecutionRecord) -> None:
            if not record.lock_tokens or record.dispatch_intent is not None:
                raise ExecutionStorageError("preflight boundary is invalid")
            record.preflight_completed = True
            append_execution_event(
                record, event_type="preflight_completed", occurred_at=now_text
            )

        return self.mutate_claimed(
            task_id,
            owner_id=owner_id,
            claim_generation=claim_generation,
            mutator=update,
        )

    def commit_dispatch_intent(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        request_id: str,
        provider_operation: str,
        provider_arguments_hash: str,
        timing: ExecutorTiming,
        now: datetime | None = None,
        authorize: Callable[[], None] | None = None,
    ) -> ExecutionRecord:
        """Store the intent; ``authorize`` may still refuse it by raising.

        It runs inside the transaction, after the wait for the lock and the
        checks of the record, right before the intent is set.
        """

        validate_identifier(request_id, field_name="request_id")
        validate_identifier(provider_operation, field_name="provider_operation")
        validate_sha256(
            provider_arguments_hash, field_name="provider_arguments_hash"
        )
        timing.validate()
        instant = now or utc_now()
        now_text = timestamp(instant)
        deadline = timestamp(
            instant
            + timedelta(seconds=timing.post_dispatch_evidence_seconds)
        )
        with self._exclusive_transaction():
            record = self._read_unlocked(task_id)
            if record is None:
                raise ExecutionRecordCorrupt("execution record is missing")
            self._require_claim(
                record,
                owner_id=owner_id,
                claim_generation=claim_generation,
            )
            if record.terminal:
                raise ExecutionStorageError(
                    "terminal execution cannot commit dispatch intent"
                )
            if record.dispatch_intent is not None or record.dispatch_count:
                self.metrics.increment("blind_redispatch_preventions")
                raise BlindRedispatchProhibited(
                    "durable intent permanently prohibits another dispatch"
                )
            if not record.preflight_completed or not record.lock_tokens:
                raise ExecutionStorageError(
                    "durable intent requires preflight and held locks"
                )
            self._inject("before_durable_intent_persistence")
            if authorize is not None:
                authorize()
            record.dispatch_intent = {
                "committed_at": now_text,
                "evidence_deadline": deadline,
                "request_id": request_id,
                "provider_operation": provider_operation,
                "provider_arguments_hash": provider_arguments_hash,
                "lock_tokens": [dict(item) for item in record.lock_tokens],
                "possibly_dispatched": True,
            }
            # Reserving the only invocation at intent commit is the durable
            # no-blind-redispatch fence.  A crash before network I/O still
            # consumes the attempt and recovery is observation-only.
            record.dispatch_count = 1
            record.state = "dispatching"
            record.task_state = "dispatching"
            append_execution_event(
                record,
                event_type="dispatch_intent_committed",
                occurred_at=now_text,
                diagnostic_codes=("possibly_dispatched",),
            )
            self._write_unlocked(record)
            self._inject("after_durable_intent_persistence")
            return record

    def record_dispatch_result(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        outcome: str,
        provider_response_received: bool,
        diagnostic_codes: tuple[str, ...] = (),
        now: datetime | None = None,
    ) -> ExecutionRecord:
        if outcome not in {
            "dispatch_failed_confirmed",
            "dispatch_indeterminate",
            "observing",
        }:
            raise ValueError("dispatch outcome is invalid")
        now_text = timestamp(now or utc_now())

        def update(record: ExecutionRecord) -> None:
            if record.dispatch_intent is None or record.dispatch_count != 1:
                raise ExecutionStorageError("dispatch result has no durable intent")
            record.normalized_outcome = outcome
            record.task_state = NORMALIZED_OUTCOME_TO_TASK_STATE[outcome]
            record.state = (
                "terminal" if outcome == "dispatch_failed_confirmed" else "observation"
            )
            record.terminal = outcome == "dispatch_failed_confirmed"
            record.provider_response_received = provider_response_received
            append_execution_event(
                record,
                event_type="dispatch_result_recorded",
                occurred_at=now_text,
                diagnostic_codes=bounded_diagnostics(diagnostic_codes),
            )

        return self.mutate_claimed(
            task_id,
            owner_id=owner_id,
            claim_generation=claim_generation,
            mutator=update,
        )

    def record_observation(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        outcome: str,
        diagnostic_codes: tuple[str, ...] = (),
        now: datetime | None = None,
    ) -> ExecutionRecord:
        if outcome not in {"observing", "verification_mismatch", "manual_review_required"}:
            raise ValueError("observation outcome is invalid")
        now_text = timestamp(now or utc_now())

        def update(record: ExecutionRecord) -> None:
            if record.dispatch_intent is None:
                raise ExecutionStorageError("post-dispatch observation lacks intent")
            record.observation_attempts += 1
            record.normalized_outcome = outcome
            record.task_state = NORMALIZED_OUTCOME_TO_TASK_STATE[outcome]
            record.state = "observation"
            append_execution_event(
                record,
                event_type="observation_recorded",
                occurred_at=now_text,
                diagnostic_codes=bounded_diagnostics(diagnostic_codes),
            )

        return self.mutate_claimed(
            task_id,
            owner_id=owner_id,
            claim_generation=claim_generation,
            mutator=update,
        )

    def record_verification(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        outcome: str,
        terminal: bool,
        diagnostic_codes: tuple[str, ...] = (),
        evidence: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> ExecutionRecord:
        if outcome not in {
            "observing",
            "verification_mismatch",
            "succeeded_verified",
            "failed_post_dispatch",
            "manual_review_required",
        }:
            raise ValueError("verification outcome is invalid")
        if terminal != (outcome != "observing"):
            raise ValueError("verification terminality is invalid")
        now_text = timestamp(now or utc_now())

        def update(record: ExecutionRecord) -> None:
            if record.dispatch_intent is None:
                raise ExecutionStorageError("verification lacks durable intent")
            record.verification_attempts += 1
            record.normalized_outcome = outcome
            record.task_state = NORMALIZED_OUTCOME_TO_TASK_STATE[outcome]
            record.state = "terminal" if terminal else "observation"
            record.terminal = terminal
            record.evidence = self._bounded_evidence(evidence or {})
            append_execution_event(
                record,
                event_type="verification_recorded",
                occurred_at=now_text,
                diagnostic_codes=bounded_diagnostics(diagnostic_codes),
            )

        return self.mutate_claimed(
            task_id,
            owner_id=owner_id,
            claim_generation=claim_generation,
            mutator=update,
        )

    def yield_claim(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        now: datetime | None = None,
        recovery_containment: bool = False,
        returned: bool = False,
    ) -> ExecutionRecord:
        """End an in-process single-flight claim while work remains observable.

        ``returned`` (HAMCP-797): the claim that this pass recorded was never
        used, so it is marked and does not count towards the recovery bound.
        """
        now_text = timestamp(now or utc_now())

        def update(record: ExecutionRecord) -> None:
            if record.terminal:
                raise ExecutionStorageError("terminal execution cannot yield a claim")
            record.claim_expires_at = now_text
            if returned:
                append_execution_event(
                    record,
                    event_type="execution_claim_yielded",
                    occurred_at=now_text,
                    diagnostic_codes=(CORE_WINDOW_CLAIM_RETURNED,),
                )
                return
            _append_recovery_bookkeeping(
                record,
                containment=recovery_containment,
                event_type="execution_claim_yielded",
                occurred_at=now_text,
                diagnostic_codes=("observation_resume_allowed",),
            )

        return self.mutate_claimed(
            task_id,
            owner_id=owner_id,
            claim_generation=claim_generation,
            mutator=update,
        )

    def record_pre_intent_retry(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        diagnostic_code: str,
        now: datetime | None = None,
    ) -> ExecutionRecord:
        """Yield one F3-owned attempt after an irreversible-boundary failure."""
        now_text = timestamp(now or utc_now())
        codes = bounded_diagnostics((diagnostic_code,))

        def update(record: ExecutionRecord) -> None:
            if record.terminal:
                raise ExecutionStorageError(
                    "terminal execution cannot be retried before intent"
                )
            if record.dispatch_intent is not None or record.dispatch_count:
                raise BlindRedispatchProhibited(
                    "post-intent execution cannot return to pre-intent retry"
                )
            if not record.preflight_completed or not record.lock_tokens:
                raise ExecutionStorageError(
                    "pre-intent retry requires completed locked preflight"
                )
            record.normalized_outcome = None
            record.state = "preflight"
            record.task_state = "preflight"
            record.claim_expires_at = now_text
            append_execution_event(
                record,
                event_type="pre_intent_retry_required",
                occurred_at=now_text,
                diagnostic_codes=codes,
            )

        return self.mutate_claimed(
            task_id,
            owner_id=owner_id,
            claim_generation=claim_generation,
            mutator=update,
        )

    def terminalize_pre_dispatch(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        outcome: str,
        diagnostic_codes: tuple[str, ...] = (),
        now: datetime | None = None,
    ) -> ExecutionRecord:
        if outcome not in {
            "preflight_rejected",
            "lock_conflict",
            "provider_unavailable_pre_dispatch",
            "failed_pre_dispatch",
            "cancelled_pre_dispatch",
        }:
            raise ValueError("pre-dispatch outcome is invalid")
        now_text = timestamp(now or utc_now())

        def update(record: ExecutionRecord) -> None:
            if record.dispatch_intent is not None:
                raise BlindRedispatchProhibited(
                    "post-intent work cannot become pre-dispatch"
                )
            self._make_room(record, 1)
            self._finish_pre_dispatch(
                record,
                outcome=outcome,
                occurred_at=now_text,
                diagnostic_codes=bounded_diagnostics(diagnostic_codes),
            )

        return self.mutate_claimed(
            task_id,
            owner_id=owner_id,
            claim_generation=claim_generation,
            mutator=update,
        )

    def terminalize_expired_claim_pre_dispatch(
        self,
        task_id: str,
        *,
        expected_claim_generation: int,
        diagnostic_codes: tuple[str, ...],
        now: datetime | None = None,
    ) -> ExecutionRecord:
        """Reject abandoned pre-intent work whose dispatch authority expired.

        There is no owner to claim through: only an expired claim of the
        expected generation qualifies, so a live owner is never overtaken.
        """

        instant = now or utc_now()
        now_text = timestamp(instant)
        codes = bounded_diagnostics(diagnostic_codes)
        with self._exclusive_transaction():
            record = self._read_unlocked(task_id)
            if record is None:
                raise ExecutionRecordCorrupt("execution record is missing")
            if record.dispatch_intent is not None or record.dispatch_count:
                raise BlindRedispatchProhibited(
                    "post-intent work cannot become pre-dispatch"
                )
            if record.terminal:
                raise ExecutionStorageError(
                    "terminal execution cannot be rejected again"
                )
            if (
                record.claim_generation != expected_claim_generation
                or parse_timestamp(
                    record.claim_expires_at, field_name="claim_expires_at"
                )
                > instant
            ):
                raise ExecutionClaimLost(
                    "execution claim is live or has changed"
                )
            self._make_room(record, 1)
            self._finish_pre_dispatch(
                record,
                outcome="preflight_rejected",
                occurred_at=now_text,
                diagnostic_codes=codes,
            )
            record.validate()
            self._write_unlocked(record)
            return record

    def materialize_expired_pre_dispatch(
        self,
        *,
        identity: ExecutionIdentity,
        adapter_id: str,
        operation: str,
        target_type: str,
        target_id: str,
        prepared_operation_hash: str,
        diagnostic_codes: tuple[str, ...],
        now: datetime | None = None,
    ) -> ExecutionRecord | None:
        """Reject expired declared work that was never claimed.

        The record is created already terminal in the same exclusive
        transaction a first claim uses, so either that claim wins and nothing
        is written here, or the claim finds this terminal record and stops.
        Any existing record is left unchanged and ``None`` is returned.
        """

        identity.validate()
        validate_identifier(adapter_id, field_name="adapter_id")
        validate_identifier(operation, field_name="operation")
        validate_identifier(target_type, field_name="target_type")
        validate_identifier(target_id, field_name="target_id")
        validate_sha256(
            prepared_operation_hash, field_name="prepared_operation_hash"
        )
        now_text = timestamp(now or utc_now())
        codes = bounded_diagnostics(diagnostic_codes)
        with self._exclusive_transaction():
            if self._read_unlocked(identity.task_id) is not None:
                return None
            record = ExecutionRecord(
                schema_version=EXECUTION_RECORD_SCHEMA_VERSION,
                identity={
                    "task_id": identity.task_id,
                    "plan_id": identity.plan_id,
                    "attempt_id": identity.attempt_id,
                    "request_id": identity.request_id,
                    "owner_id": identity.owner_id,
                },
                adapter_model=F3_ADAPTER_CONTRACT_MODEL,
                adapter_id=adapter_id,
                operation=operation,
                target={"target_type": target_type, "target_id": target_id},
                prepared_operation_hash=prepared_operation_hash,
                state="terminal",
                normalized_outcome="preflight_rejected",
                task_state=NORMALIZED_OUTCOME_TO_TASK_STATE[
                    "preflight_rejected"
                ],
                terminal=True,
                created_at=now_text,
                updated_at=now_text,
                claim_generation=1,
                # No owner ever held this claim; it is born expired.
                claim_expires_at=now_text,
            )
            append_execution_event(
                record, event_type="execution_started", occurred_at=now_text
            )
            append_execution_event(
                record,
                event_type="pre_dispatch_terminal",
                occurred_at=now_text,
                diagnostic_codes=codes,
            )
            record.validate()
            self._write_unlocked(record)
            return record

    def terminalize_verified_no_dispatch(
        self,
        task_id: str,
        *,
        owner_id: str,
        claim_generation: int,
        resulting_state_fingerprint: str,
        evidence_hash: str,
        diagnostic_codes: tuple[str, ...] = (),
        now: datetime | None = None,
    ) -> ExecutionRecord:
        """Record exact preflight proof that makes dispatch unnecessary."""

        validate_sha256(
            resulting_state_fingerprint,
            field_name="resulting_state_fingerprint",
        )
        validate_sha256(evidence_hash, field_name="evidence_hash")
        now_text = timestamp(now or utc_now())

        def update(record: ExecutionRecord) -> None:
            if (
                record.dispatch_intent is not None
                or record.dispatch_count
                or not record.lock_tokens
            ):
                raise ExecutionStorageError(
                    "verified no-dispatch boundary is invalid"
                )
            self._make_room(record, 1)
            record.preflight_completed = True
            record.normalized_outcome = "succeeded_verified"
            record.task_state = "succeeded_verified"
            record.state = "terminal"
            record.terminal = True
            record.evidence = self._bounded_evidence(
                {
                    "evidence_hash": evidence_hash,
                    "resulting_state_fingerprint": (
                        resulting_state_fingerprint
                    ),
                }
            )
            append_execution_event(
                record,
                event_type="preflight_noop_verified",
                occurred_at=now_text,
                diagnostic_codes=bounded_diagnostics(diagnostic_codes),
            )

        return self.mutate_claimed(
            task_id,
            owner_id=owner_id,
            claim_generation=claim_generation,
            mutator=update,
        )

    def cancel(
        self,
        task_id: str,
        *,
        now: datetime | None = None,
        diagnostic_codes: tuple[str, ...] = (),
        expected_claim_generation: int | None = None,
        require_expired_claim: bool = False,
    ) -> bool:
        now_text = timestamp(now or utc_now())
        bounded = (
            bounded_diagnostics(diagnostic_codes)
            if diagnostic_codes
            else ()
        )
        with self._exclusive_transaction():
            record = self._read_unlocked(task_id)
            if record is None:
                return False
            if expected_claim_generation is not None and record.claim_generation != expected_claim_generation:
                return False
            if require_expired_claim and parse_timestamp(record.claim_expires_at, field_name="claim_expires_at") > (now or utc_now()):
                return False
            if record.dispatch_intent is not None:
                if (
                    self.settles_at_event_bound
                    and len(record.events) >= RECOVERY_SETTLE_BOUND
                ):
                    # The last events are kept for the settlement: a refused
                    # cancel is never removed again, so it must not fill them.
                    return False
                append_execution_event(
                    record,
                    event_type="cancellation_rejected",
                    occurred_at=now_text,
                    diagnostic_codes=("dispatch_intent_exists",),
                )
                self._write_unlocked(record)
                return False
            if record.terminal:
                return record.normalized_outcome == "cancelled_pre_dispatch"
            self._make_room(record, 1)
            record.normalized_outcome = "cancelled_pre_dispatch"
            record.task_state = "cancelled_pre_dispatch"
            record.state = "terminal"
            record.terminal = True
            append_execution_event(
                record,
                event_type="execution_cancelled",
                occurred_at=now_text,
                diagnostic_codes=bounded,
            )
            self._write_unlocked(record)
            self.metrics.increment("cancellations")
            return True

    @staticmethod
    def _bounded_evidence(value: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "evidence_hash",
            "resulting_state_fingerprint",
            "mismatch_fields",
            "manual_review_reason_code",
        }
        if set(value) - allowed:
            raise ValueError("execution evidence fields are not bounded")
        result: dict[str, Any] = {}
        for key, item in value.items():
            if key in {"evidence_hash", "resulting_state_fingerprint"}:
                result[key] = validate_sha256(item, field_name=key)
            elif key == "mismatch_fields":
                if not isinstance(item, (list, tuple)):
                    raise ValueError("mismatch fields are invalid")
                result[key] = list(bounded_diagnostics(item))
            else:
                result[key] = bounded_diagnostics((item,))[0]
        return result

    def get(self, task_id: str) -> ExecutionRecord | None:
        with self._exclusive_transaction():
            return self._read_unlocked(task_id)

    def list(self) -> tuple[ExecutionRecord, ...]:
        with self._exclusive_transaction():
            records: list[ExecutionRecord] = []
            for path in sorted(self.root.glob("*.json")):
                try:
                    value = json.loads(path.read_text(encoding="utf-8"))
                    records.append(ExecutionRecord.from_dict(value))
                except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
                    raise ExecutionRecordCorrupt(
                        "execution namespace contains a corrupt record"
                    ) from exc
            identifiers = [item.execution_identity().task_id for item in records]
            if len(identifiers) != len(set(identifiers)):
                raise ExecutionRecordCorrupt("execution task identity is duplicated")
            return tuple(sorted(records, key=lambda item: item.created_at))

    def cleanup(self, *, now: datetime | None = None) -> int:
        instant = now or utc_now()
        cutoff = instant - timedelta(days=self.retention_days)
        removed = 0
        with self._exclusive_transaction():
            for path in sorted(self.root.glob("*.json")):
                try:
                    record = ExecutionRecord.from_dict(
                        json.loads(path.read_text(encoding="utf-8"))
                    )
                    updated = parse_timestamp(record.updated_at, field_name="updated_at")
                    if record.terminal and updated < cutoff:
                        path.unlink()
                        removed += 1
                except FileNotFoundError:
                    continue
                except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
                    raise ExecutionRecordCorrupt(
                        "execution cleanup encountered a corrupt record"
                    ) from exc
        return removed
