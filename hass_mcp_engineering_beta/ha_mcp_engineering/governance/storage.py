"""Atomic beta-only change-plan persistence with quarantine and retention."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from typing import Any, Callable, Iterator
from bisect import insort
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
from functools import partial
from heapq import merge
from itertools import islice
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
from ..request_context import current_telemetry
from ..sanitization import ReferenceMarkerRegistry, screen_plan_content
from .models import (
    ApprovalActionKind,
    ApprovalPolicyClass,
    ApprovalState,
    ChangeOperation,
    ChangePlan,
    PhysicalConsequence,
    PlanStatus,
    RiskDelta,
    RiskLevel,
    StepExecutionStatus,
)
from .resources import persistence_safety_errors
from .risk import HELPER_EFFECT_PROJECTION_MODEL


PLAN_ID = re.compile(r"^[a-f0-9]{32}$")
# HAMCP-213 batch 4 (H6): the exact name ``_quarantine`` gives a record,
# identical in beta.27 and later versions.
QUARANTINED_RECORD_NAME = re.compile(r"^([a-f0-9]{32})\.([0-9]{1,20})\.corrupt$")
MAX_QUARANTINE_RESTORE_ENTRIES = 4096
MAX_QUARANTINE_RESTORE_BYTES = 16 * 1024 * 1024
MAX_QUARANTINE_RESTORE_REPORTED = 32
# HAMCP-777: how many later seconds a taken quarantine name may move on to.
MAX_QUARANTINE_NAME_ATTEMPTS = 4096
# A dispatched plan keeps its record until recovery settles it.
EFFECT_UPGRADE_DEFERRED_STATUSES = frozenset(
    {
        PlanStatus.APPLYING.value,
        PlanStatus.VERIFICATION_REQUIRED.value,
        PlanStatus.ROLLBACK_PENDING.value,
    }
)
_EFFECT_PROFILE_TOKEN_FIELDS = ("effect_data", "effect_targets")
_EFFECT_PROFILE_MARKER = b'"effect_projection_model"'
_LOGGER = logging.getLogger(__name__)
OPERATIONAL_NAMESPACE = "operational-administration-v3"
OPERATIONAL_OPERATIONS = frozenset(
    {
        ChangeOperation.CREATE_FULL_BACKUP,
        ChangeOperation.CONTROLLED_RELOAD,
        ChangeOperation.RESTART_ADDON,
        ChangeOperation.RESTART_SELF_ADDON,
        ChangeOperation.START_ADDON,
        ChangeOperation.STOP_ADDON,
        ChangeOperation.UPDATE_ADDON,
        ChangeOperation.SET_ADDON_OPTIONS,
        ChangeOperation.RESTART_HOME_ASSISTANT,
        ChangeOperation.SET_INPUT_BOOLEAN_STATE,
        ChangeOperation.SET_INPUT_SELECT_OPTION,
    }
)
V3_NAMESPACED_OPERATIONS = OPERATIONAL_OPERATIONS | frozenset(
    {ChangeOperation.UPDATE_DASHBOARD}
)
TERMINAL_STATUSES = {
    PlanStatus.VALIDATION_FAILED,
    PlanStatus.APPLIED,
    PlanStatus.FAILED,
    PlanStatus.ROLLED_BACK,
    PlanStatus.ROLLBACK_FAILED,
    PlanStatus.EXPIRED,
    PlanStatus.SUPERSEDED,
    PlanStatus.REJECTED,
}


def is_terminal_plan(plan: ChangePlan) -> bool:
    """Return lifecycle finality without changing contract-v1 semantics."""

    return bool(
        plan.status in TERMINAL_STATUSES
        or (
            plan.policy_decision is not None
            and plan.policy_decision.policy_class
            == ApprovalPolicyClass.PROHIBITED
            and plan.approval.bundle_state == "prohibited"
        )
        or (
            plan.contract_version >= 2
            and plan.status == PlanStatus.VERIFICATION_FAILED
        )
    )


class ChangePlanStorageError(RuntimeError):
    # HAMCP-937: True only when the file itself was found to be no usable
    # record. A file that could not be read may be a good one.
    file_refused = False


class PlanHealthSnapshotSuperseded(ChangePlanStorageError):
    """A cooperative health read lost its optimistic source fence."""


class PlanContentRefused(ChangePlanStorageError):
    """The plan-content chokepoint refused a write; nothing was stored.

    ``creation`` is true when no record for the plan existed yet. The
    exception carries no record content.
    """

    def __init__(self, *, creation: bool) -> None:
        super().__init__("Governance plan content refused")
        self.creation = creation


# HAMCP-191 Direction A: the plan-content chokepoint.
#
# Every write of a governance plan record goes through
# ``ChangePlanRepository.save`` and therefore through
# ``ChangePlanRepository._screen_new_content``. Content equal to the stored
# record at the same JSON path is old and is written back unchanged; all
# other string content, identifiers and keys included, passes the strict
# sanitizer before it reaches disk.
#
# Exempt dispatch/recovery fields are defined by schema path and value
# format, not by text. Each format's alphabet excludes whitespace, brackets,
# quotes, ``=``, ``@`` and ``%``, so an exempt field cannot carry free text,
# an assignment, a URL credential or a marker. An exempt value is never
# rewritten: a value outside its format, or one in which the strict pass or
# a known secret finds anything, refuses the write instead.
_HEX32 = re.compile(r"[a-f0-9]{32}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})?"
)
# request_context.REQUEST_ID_PATTERN, the only accepted caller request id.
_REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{8,128}")
# secrets.token_urlsafe(24) approval challenge identifiers.
_CHALLENGE_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")


def _matches(pattern: re.Pattern[str]) -> Callable[[str], bool]:
    return lambda value: pattern.fullmatch(value) is not None


def _member(*enums: Any) -> Callable[[str], bool]:
    allowed = frozenset(item.value for enum in enums for item in enum)
    return lambda value: value in allowed


EXEMPT_FORMATS: dict[str, Callable[[str], bool]] = {
    "plan_id": _matches(_HEX32),
    "sha256": _matches(_SHA256),
    "timestamp": _matches(_TIMESTAMP),
    "request_id": _matches(_REQUEST_ID),
    "challenge_id": _matches(_CHALLENGE_ID),
    "plan_status": _member(PlanStatus),
    "change_operation": _member(ChangeOperation),
    "risk_level": _member(RiskLevel),
    "approval_state": _member(ApprovalState),
    "policy_class": _member(ApprovalPolicyClass),
    "risk_delta": _member(RiskDelta),
    "physical_consequence": _member(PhysicalConsequence),
    "approval_action_kind": _member(ApprovalActionKind),
    "step_status": _member(StepExecutionStatus),
}

_ACK = ("approval", "elevated_risk_acknowledgement")
_OP = ("operations", "*")
EXEMPT_FIELDS: dict[tuple[str, ...], str] = {
    ("plan_id",): "plan_id",
    ("caller_context", "rollback_source_plan_id"): "plan_id",
    **{
        path: "timestamp"
        for path in (
            ("created_at",), ("updated_at",), ("expires_at",), ("applied_at",),
            ("approval", "approved_at"), ("approval", "consumed_at"),
            ("approval", "approval_expires_at"),
            ("approval", "challenge_requested_at"),
            ("approval", "challenge_expires_at"),
            ("approval", "csrf_issued_at"),
            (*_ACK, "challenge_requested_at"), (*_ACK, "challenge_expires_at"),
            (*_ACK, "granted_at"), (*_ACK, "consumed_at"),
            (*_ACK, "csrf_issued_at"),
            ("snapshot", "captured_at"), ("verification", "checked_at"),
            ("rollback", "requested_at"), ("rollback", "approved_at"),
            ("rollback", "rolled_back_at"), ("events", "*", "timestamp"),
            (*_OP, "snapshot", "captured_at"),
            (*_OP, "verification", "checked_at"),
            ("operational", "verification", "checked_at"),
            (*_OP, "execution_receipt", "provider_response_recorded_at"),
        )
    },
    **{
        path: "sha256"
        for path in (
            ("current_state_fingerprint",), ("proposed_config_hash",),
            ("post_apply_fingerprint",),
            ("approval", "bound_plan_hash"), ("approval", "csrf_digest"),
            ("approval", "policy_decision_hash"),
            (*_ACK, "bound_plan_hash"), (*_ACK, "policy_decision_hash"),
            (*_ACK, "csrf_digest"), (*_ACK, "safety_critical_projection_hash"),
            ("policy_decision", "policy_subject_hash"),
            ("policy_decision", "policy_decision_hash"),
            ("snapshot", "fingerprint"),
            ("verification", "desired_fingerprint"),
            ("verification", "actual_fingerprint"),
            ("rollback", "expected_current_fingerprint"),
            (*_OP, "current_state_fingerprint"), (*_OP, "proposed_config_hash"),
            (*_OP, "semantic_projection_hash"), (*_OP, "post_apply_fingerprint"),
            (*_OP, "snapshot", "fingerprint"),
            (*_OP, "verification", "desired_fingerprint"),
            (*_OP, "verification", "actual_fingerprint"),
            *(
                (*_OP, "execution_receipt", f"{stage}_{side}_fingerprint")
                for stage in ("raw", "normalized", "binding")
                for side in ("approved", "observed")
            ),
            (*_OP, "execution_receipt", "resulting_fingerprint"),
        )
    },
    ("apply_request_id",): "request_id",
    ("rollback", "request_id"): "request_id",
    ("events", "*", "request_id"): "request_id",
    ("approval", "challenge_id"): "challenge_id",
    (*_ACK, "challenge_id"): "challenge_id",
    ("status",): "plan_status",
    ("operation",): "change_operation",
    ("risk", "level"): "risk_level",
    (*_OP, "risk", "level"): "risk_level",
    ("approval", "state"): "approval_state",
    (*_ACK, "state"): "approval_state",
    (*_ACK, "kind"): "approval_action_kind",
    ("policy_decision", "policy_class"): "policy_class",
    ("policy_decision", "risk_delta"): "risk_delta",
    ("policy_decision", "physical_consequence"): "physical_consequence",
    (*_OP, "execution_status"): "step_status",
}

# On an update, a finding on these paths refuses the write: identity,
# hash-bound configuration and the rollback snapshot must stay exact, so a
# redacted copy would not be the same plan. Every other new content field
# (evidence, receipts, failure information, events, notes, verification and
# dispatch text) is redacted in place. On creation every finding refuses.
REFUSE_ON_UPDATE: tuple[tuple[str, ...], ...] = (
    ("target",), ("title",), ("description",), ("requested_by",),
    ("proposed_config",), ("current_config",),
    ("normalized_proposed_config",), ("normalized_current_config",),
    ("snapshot", "config"),
    (*_OP, "operation_id"), (*_OP, "depends_on"), (*_OP, "resource_type"),
    (*_OP, "action"), (*_OP, "target_id"), (*_OP, "helper_type"),
    (*_OP, "proposed_config"), (*_OP, "current_config"),
    (*_OP, "normalized_proposed_config"), (*_OP, "normalized_current_config"),
    (*_OP, "called_scripts"),
    (*_OP, "snapshot", "config"),
    ("operational", "family"), ("operational", "operation"),
    ("operational", "requested_name"), ("operational", "provider"),
)


def exempt_format(pattern: tuple[str, ...]) -> Callable[[str], bool] | None:
    name = EXEMPT_FIELDS.get(pattern)
    return EXEMPT_FORMATS[name] if name is not None else None


def _refuses_on_update(pattern: tuple[str, ...]) -> bool:
    return pattern in EXEMPT_FIELDS or any(
        pattern[: len(prefix)] == prefix for prefix in REFUSE_ON_UPDATE
    )


_PLAN_OUTPUT_REGISTRY: ContextVar[ReferenceMarkerRegistry | None] = ContextVar(
    "plan_output_registry", default=None
)


@contextmanager
def bind_plan_output_registry(
    registry: ReferenceMarkerRegistry,
) -> Iterator[ReferenceMarkerRegistry]:
    """Name the identity record of a producer's own output for its saves.

    Without one, the chokepoint uses the current request's registry.
    """

    token = _PLAN_OUTPUT_REGISTRY.set(registry)
    try:
        yield registry
    finally:
        _PLAN_OUTPUT_REGISTRY.reset(token)


@contextmanager
def plan_output_registry() -> Iterator[ReferenceMarkerRegistry]:
    """A fresh identity record for producer output written in this block.

    A producer that sanitizes new plan content itself passes the yielded
    registry to that pass and saves inside the block, so the chokepoint
    keeps those exact output objects. The request's own record (or an outer
    block's) stays consulted, read-only.
    """

    with bind_plan_output_registry(
        ReferenceMarkerRegistry(inherits=_plan_output_registry())
    ) as registry:
        yield registry


def _plan_output_registry() -> ReferenceMarkerRegistry | None:
    registry = _PLAN_OUTPUT_REGISTRY.get()
    if registry is not None:
        return registry
    telemetry = current_telemetry()
    return telemetry.sanitizer_registry if telemetry is not None else None


_PLAN_NAVIGATION_FIELDS = (
    "_entries", "_unread", "_ordered_keys", "_status_keys", "_active_ids",
    "_approval_candidate_ids", "_recovery_candidate_ids", "_active_keys",
    "_approval_candidate_keys", "_recovery_candidate_keys",
    "_expected_active_count", "_expected_approval_candidate_count",
    "_expected_recovery_candidate_count", "_expected_active_signature",
    "_expected_approval_signature", "_expected_recovery_signature",
)


@dataclass(frozen=True)
class PlanRecordEvidence:
    """Proof of the exact persisted bytes one health collection parsed.

    ``stat`` is ``(st_ino, st_size, st_mtime_ns)`` from ``fstat`` of the
    descriptor that was read, or ``None`` when it could not be established or
    disagreed with the number of bytes read.  ``sha256`` digests exactly those
    bytes.  Evidence is process-memory input to the health verdict cache only;
    it is never persisted and never authorizes anything by itself.

    ``ctime_ns`` (HAMCP-738 D1a, M3) is the same descriptor's ``st_ctime_ns``,
    set exactly when ``stat`` is. It is not part of the health verdict or
    memo key; the projection rebuild's final fence compares it so that an
    in-place rewrite which keeps the size and restores the mtime is still
    seen as movement.
    """

    path: str
    stat: tuple[int, int, int] | None
    sha256: str
    ctime_ns: int | None = None


def _read_record_text(path: Path) -> tuple[str, PlanRecordEvidence]:
    """Read one record exactly as ``Path.read_text`` would, with evidence."""
    with open(path, "rb") as handle:
        try:
            status = os.fstat(handle.fileno())
        except OSError:
            status = None
        raw = handle.read()
    stat = ctime_ns = None
    if status is not None and status.st_size == len(raw):
        stat = (status.st_ino, status.st_size, status.st_mtime_ns)
        ctime_ns = status.st_ctime_ns
    # ``read_text`` uses universal newlines; reproduce that parse exactly.
    text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    return text, PlanRecordEvidence(
        str(path), stat, hashlib.sha256(raw).hexdigest(), ctime_ns
    )


def quarantine_listing(*directories: Path) -> tuple[str, ...] | None:
    """HAMCP-097: names of ``.corrupt`` files in ``directories``, for health.

    Health-derived state only. ``None`` means the listing is unknown, and the
    caller must not reuse anything derived from earlier quarantine state. A
    missing directory holds nothing.
    """
    names: list[str] = []
    for directory in directories:
        try:
            with os.scandir(directory) as entries:
                names.extend(
                    f"{directory.name}/{entry.name}"
                    for entry in entries
                    if entry.name.endswith(".corrupt")
                )
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return tuple(sorted(names))


@dataclass(frozen=True)
class SetAsideRecords:
    """HAMCP-777: the changes the survey of a start took out of use.

    Every record of a plan in ``plan_ids``, and every task in ``task_ids``,
    is left out of listings and refused by id; its files are not touched.
    The steps in ``step_ids`` are only left out of listings.
    ``bad_plans`` and ``bad_tasks`` name the records that are damaged
    themselves, each once.
    """

    plan_ids: frozenset[str] = field(default_factory=frozenset)
    task_ids: frozenset[str] = field(default_factory=frozenset)
    step_ids: frozenset[str] = field(default_factory=frozenset)
    bad_plans: frozenset[str] = field(default_factory=frozenset)
    bad_tasks: frozenset[str] = field(default_factory=frozenset)


NOTHING_SET_ASIDE = SetAsideRecords()


def file_stamp(path: Path) -> tuple[int, int, int, int] | None:
    """A file's identity and change stamp, or ``None`` without one."""

    try:
        status = os.stat(path)
    except OSError:
        return None
    return (
        status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns
    )


def fence_follows(fence: Any, index: int) -> Callable[[Path], None]:
    """HAMCP-829: a health scan's fence takes over the scan's own move.

    Called right after ``collect_health`` moved a corrupt record, with no
    ``await`` in between, so no other writer's change is taken over.
    """

    def moved(path: Path) -> None:
        fence.files.pop(path, None)
        fence.file_codes.pop(path, None)
        tokens = list(fence.tokens)
        tokens[index] = fence.sources[index][1]()
        fence.tokens = tuple(tokens)

    return moved


def name_is_free(path: Path) -> bool:
    """Only "not found" says that nothing is there. Any other error is raised."""

    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    return False


def known_gone(path: Path) -> bool:
    """Whether nothing is there. A name that cannot be looked up may exist."""

    try:
        return name_is_free(path)
    except OSError:
        return False


def move_to_quarantine(path: Path, directory: Path) -> str | None:
    """HAMCP-777: move one record away without losing it or another copy.

    The name is ``<record>.<seconds>.corrupt``; a name in use is never
    replaced, the seconds go up instead. ``moved``, or ``failed`` with the
    record left where it is, or ``None`` when the record was already gone. A
    name that cannot be looked up is not known to be free: ``failed``.
    """

    seconds = int(datetime.now().timestamp())
    try:
        for later in range(MAX_QUARANTINE_NAME_ATTEMPTS):
            destination = directory / f"{path.stem}.{seconds + later}.corrupt"
            if name_is_free(destination):
                os.replace(path, destination)
                return "moved"
    except OSError:
        try:
            if name_is_free(path):
                return None
        except OSError:
            pass
    return "failed"


class TerminalRecordMemo:
    """HAMCP-097: health-only reuse of decoded terminal records.

    Health still reads, stats and digests every record on every call. A
    record is only *decoded* again when the bytes changed: an entry is reused
    solely when the canonical path, ``(st_ino, st_size, st_mtime_ns)`` and
    SHA-256 of the bytes read on this call equal those the entry was decoded
    from (the HAMCP-171 verdict-cache key). Only terminal records are kept,
    nothing is persisted, and authoritative reads never consult the memo.
    """

    def __init__(self) -> None:
        self._entries: dict[str, tuple[tuple[int, int, int], str, Any]] = {}
        self.hits = 0
        self.misses = 0
        self.invalidations = 0
        self.discards = 0

    def lookup(self, observed: PlanRecordEvidence) -> Any | None:
        entry = self._entries.get(observed.path)
        if (
            entry is not None
            and observed.stat is not None
            and entry[0] == observed.stat
            and entry[1] == observed.sha256
        ):
            self.hits += 1
            return entry[2]
        if entry is not None:
            # The bytes behind this path moved: never reuse the old decode.
            del self._entries[observed.path]
            self.invalidations += 1
        self.misses += 1
        return None

    def store(self, observed: PlanRecordEvidence, record: Any) -> None:
        if observed.stat is None:
            self._entries.pop(observed.path, None)
        else:
            self._entries[observed.path] = (
                observed.stat, observed.sha256, record
            )

    def forget(self, path: str) -> None:
        if self._entries.pop(path, None) is not None:
            self.invalidations += 1

    def prune(self, seen: set[str]) -> None:
        for path in [path for path in self._entries if path not in seen]:
            del self._entries[path]
            self.invalidations += 1

    def discard(self) -> None:
        if self._entries:
            self._entries.clear()
            self.discards += 1

    def records(self) -> list[Any]:
        return [entry[2] for entry in self._entries.values()]

    def metrics(self) -> dict[str, int]:
        return {
            "entries": len(self._entries),
            "hits": self.hits,
            "misses": self.misses,
            "invalidations": self.invalidations,
            "discards": self.discards,
        }


@dataclass(frozen=True)
class PlanNavigationEntry:
    """Non-authoritative metadata used only to locate persisted records."""

    plan_id: str
    created_at: str
    updated_at: str
    status: str
    effective_status: str
    terminal: bool
    approval_candidate: bool
    recovery_candidate: bool
    operational: bool

    @property
    def order_key(self) -> tuple[float, str]:
        try:
            created = datetime.fromisoformat(self.created_at).timestamp()
        except (TypeError, ValueError):
            created = 0.0
        return (-created, self.plan_id)


class ChangePlanRepository:
    def __init__(
        self,
        root: str | Path,
        *,
        retention_days: int = 90,
        set_aside: SetAsideRecords = NOTHING_SET_ASIDE,
    ):
        self.root = Path(root)
        self.quarantine = self.root / "quarantine"
        self.operational_root = self.root / OPERATIONAL_NAMESPACE
        self.operational_quarantine = (
            self.operational_root / "quarantine"
        )
        self.retention_days = retention_days
        self._set_aside = set_aside
        # HAMCP-777: the plans whose record this process could not use. Only
        # a new start forgets one.
        self._unusable: set[str] = set()
        self._unmoved: set[str] = set()
        self._counted: set[str] = set()
        # HAMCP-830: not usable when last read.
        self._lost: set[str] = set()
        self.corruption_count = len(set_aside.bad_plans)
        self.write_failures = 0
        self.content_redactions = 0
        self.content_refusals = 0
        self.recovery_refusals = 0
        # HAMCP-097: bumped by every quarantine and restoration, so derived
        # health is never reused across one even when no record proof moved.
        self.quarantine_generation = 0
        # HAMCP-097: what each quarantine actually did to the record file.
        self.quarantine_outcomes = {"moved": 0, "removed": 0, "failed": 0}
        self.quarantine_restoration: dict[str, Any] = {
            "performed": False,
            "restored": 0,
            "retained": 0,
            "scan_truncated": False,
            "retained_records": [],
        }
        self._known_secrets: Callable[[], tuple[str, ...]] = tuple
        self._lock = threading.RLock()
        self._entries: dict[str, PlanNavigationEntry] = {}
        # HAMCP-777: by plan id, the files that a scan could not read and
        # that had no entry before it. The next look tries them again.
        self._unread: dict[str, Path] = {}
        # HAMCP-937: the files the last full scan read and refused, as it
        # found them. A file it could not read is not one of them.
        self._refused: dict[Path, tuple[int, int, int, int] | None] = {}
        self._ordered_keys: list[tuple[float, str]] = []
        self._status_keys: dict[str, list[tuple[float, str]]] = {}
        self._active_ids: set[str] = set()
        self._approval_candidate_ids: set[str] = set()
        self._recovery_candidate_ids: set[str] = set()
        self._active_keys: list[tuple[float, str]] = []
        self._approval_candidate_keys: list[tuple[float, str]] = []
        self._recovery_candidate_keys: list[tuple[float, str]] = []
        self._expected_active_count = 0
        self._expected_approval_candidate_count = 0
        self._expected_recovery_candidate_count = 0
        self._expected_active_signature = (0, 0, 0)
        self._expected_approval_signature = (0, 0, 0)
        self._expected_recovery_signature = (0, 0, 0)
        self.generation = 0
        self.index_rebuild_count = 0
        self.index_update_count = 0
        self.index_invalidation_count = 0
        self.records_deserialized = 0
        self.terminal_records_deserialized = 0
        self.full_history_scan_count = 0
        self.health_record_memo = TerminalRecordMemo()
        self._observed_directory_token: tuple[tuple[int, int], ...] | None = (
            None
        )
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.quarantine.mkdir(parents=True, exist_ok=True)
            self.operational_root.mkdir(parents=True, exist_ok=True)
            self.operational_quarantine.mkdir(
                parents=True, exist_ok=True
            )
        except OSError as exc:
            raise ChangePlanStorageError(
                "Unable to initialize governance storage"
            ) from exc
        self.rebuild_navigation_index()

    @staticmethod
    def _navigation_entry(plan: ChangePlan) -> PlanNavigationEntry:
        terminal = is_terminal_plan(plan)
        prohibited = bool(
            plan.policy_decision is not None
            and plan.policy_decision.policy_class
            == ApprovalPolicyClass.PROHIBITED
        )
        approval_candidate = bool(
            not terminal
            and (
                (
                    plan.approval.challenge_id
                    and plan.approval.state.value == "external_pending"
                )
                or (
                    plan.approval.elevated_risk_acknowledgement
                    is not None
                    and plan.approval.elevated_risk_acknowledgement.challenge_id
                    and plan.approval.elevated_risk_acknowledgement.state.value
                    == "external_pending"
                )
            )
        )
        recovery_candidate = bool(
            not terminal
            and plan.status
            in {PlanStatus.APPLYING, PlanStatus.VERIFICATION_REQUIRED}
        )
        return PlanNavigationEntry(
            plan_id=plan.plan_id,
            created_at=plan.created_at,
            updated_at=plan.updated_at,
            status=plan.status.value,
            effective_status=("prohibited" if prohibited else plan.status.value),
            terminal=terminal,
            approval_candidate=approval_candidate,
            recovery_candidate=recovery_candidate,
            operational=ChangePlanRepository._is_operational(plan),
        )

    @staticmethod
    def _identifier_signature(values: set[str]) -> tuple[int, int, int]:
        numeric = tuple(int(value, 16) for value in values)
        xor = 0
        for value in numeric:
            xor ^= value
        return (len(numeric), sum(numeric), xor)

    def _refresh_expected_active_signatures(self) -> None:
        self._expected_active_signature = self._identifier_signature(
            self._active_ids
        )
        self._expected_approval_signature = self._identifier_signature(
            self._approval_candidate_ids
        )
        self._expected_recovery_signature = self._identifier_signature(
            self._recovery_candidate_ids
        )

    def _remove_entry(self, plan_id: str) -> None:
        self._unread.pop(plan_id, None)
        entry = self._entries.pop(plan_id, None)
        if entry is None:
            return
        try:
            self._ordered_keys.remove(entry.order_key)
        except ValueError:
            self.index_invalidation_count += 1
        bucket = self._status_keys.get(entry.effective_status)
        if bucket is not None:
            try:
                bucket.remove(entry.order_key)
            except ValueError:
                self.index_invalidation_count += 1
            if not bucket:
                self._status_keys.pop(entry.effective_status, None)
        self._active_ids.discard(plan_id)
        self._approval_candidate_ids.discard(plan_id)
        self._recovery_candidate_ids.discard(plan_id)
        if not entry.terminal:
            self._expected_active_count -= 1
            self._active_keys.remove(entry.order_key)
        if entry.approval_candidate:
            self._expected_approval_candidate_count -= 1
            self._approval_candidate_keys.remove(entry.order_key)
        if entry.recovery_candidate:
            self._expected_recovery_candidate_count -= 1
            self._recovery_candidate_keys.remove(entry.order_key)
        self._refresh_expected_active_signatures()

    def _put_entry(self, plan: ChangePlan, *, count_update: bool = True) -> None:
        self._remove_entry(plan.plan_id)
        self._insert_entry(self._navigation_entry(plan))
        if count_update:
            self.generation += 1
            self.index_update_count += 1

    def _keep_unread(
        self, path: Path, earlier: dict[str, PlanNavigationEntry]
    ) -> None:
        """A scan could not read this file: that says nothing about its plan.

        The plan stays indexed as it was. One that had no entry is noted, so
        that the next look tries this one file again.
        """

        if path.stem in self._entries or path.stem in self._unread:
            raise ChangePlanStorageError(
                "Ambiguous governance record identifier"
            )
        entry = earlier.get(path.stem)
        if entry is None:
            self._unread[path.stem] = path
        else:
            self._insert_entry(entry)

    def _read_again(self) -> None:
        """Try the files that no scan could read, up to the first that fails.

        So a look costs one failed read while the disk keeps failing, not one
        for each file. The failed file goes to the end of the line.
        """

        for plan_id, path in tuple(self._unread.items()):
            stamp = file_stamp(path)
            try:
                plan = self._load(path)
            except ChangePlanStorageError as exc:
                self._unread.pop(plan_id, None)
                if not exc.file_refused:
                    self._unread[plan_id] = path
                    return
                self._refused[path] = stamp
                continue
            self._unread.pop(plan_id, None)
            if plan is not None:
                self._put_entry(plan)
                # The list projection was made without this plan.
                self.index_rebuild_count += 1

    def _insert_entry(self, entry: PlanNavigationEntry) -> None:
        self._entries[entry.plan_id] = entry
        insort(self._ordered_keys, entry.order_key)
        insort(
            self._status_keys.setdefault(entry.effective_status, []),
            entry.order_key,
        )
        if not entry.terminal:
            self._active_ids.add(entry.plan_id)
            insort(self._active_keys, entry.order_key)
            self._expected_active_count += 1
        if entry.approval_candidate:
            self._approval_candidate_ids.add(entry.plan_id)
            insort(self._approval_candidate_keys, entry.order_key)
            self._expected_approval_candidate_count += 1
        if entry.recovery_candidate:
            self._recovery_candidate_ids.add(entry.plan_id)
            insort(self._recovery_candidate_keys, entry.order_key)
            self._expected_recovery_candidate_count += 1
        self._refresh_expected_active_signatures()

    @property
    def set_aside(self) -> SetAsideRecords:
        return self._set_aside

    def replace_set_aside(self, records: SetAsideRecords) -> None:
        """HAMCP-777: take the set of a repeated survey, before any use.

        The first survey can name a plan that then returns from quarantine.
        A record that is no longer left out is read; without one the index
        is not built a second time.
        """

        with self._lock:
            before, self._set_aside = self._set_aside, records
            self.corruption_count += (
                len(records.bad_plans) - len(before.bad_plans)
            )
            for plan_id in records.plan_ids:
                self._remove_entry(plan_id)
            self.generation += 1
            if any(
                not known_gone(path)
                for plan_id in before.plan_ids - records.plan_ids
                for path in self._read_paths(plan_id) or ()
            ):
                self.rebuild_navigation_index()

    def unusable_plan_ids(self) -> tuple[str, ...]:
        """HAMCP-777: plans whose record could not be used since the start."""

        with self._lock:
            return tuple(sorted(self._unusable))

    def unlisted_plan_ids(self) -> tuple[str, ...]:
        """HAMCP-830: the plans that have a record but no usable one.

        Set aside at the start, or not usable when last read.
        """

        with self._lock:
            return tuple(sorted(self._set_aside.plan_ids | self._lost))

    def is_listed(self, plan_id: str) -> bool:
        return plan_id in self._entries

    def is_unlisted(self, plan_id: str) -> bool:
        return plan_id in self._set_aside.plan_ids or plan_id in self._lost

    def _note_unusable(self, plan_id: str) -> None:
        """Note a record that cannot be used, and count it once."""

        self._unusable.add(plan_id)
        self._lost.add(plan_id)
        if plan_id not in self._counted:
            self._counted.add(plan_id)
            self.corruption_count += 1

    def _left_out(self, path: Path) -> bool:
        return path.stem in self._set_aside.plan_ids

    def _refuse_set_aside(self, plan_id: str) -> None:
        if plan_id in self._set_aside.plan_ids:
            raise ChangePlanStorageError("Governance record is set aside")

    def _folder_entries(self, root: Path) -> Iterator[os.DirEntry[str]]:
        """HAMCP-920: list one plan folder; a listing that fails is kept in mind.

        It fails for one reader, but the index must not go on answering for the
        others: its mark is withdrawn, so the next look lists the folder again.
        Only the listing itself is meant. What the reader does with an entry,
        such as reading that record, raises in the reader and not in here.
        """

        try:
            with os.scandir(root) as entries:
                yield from entries
        except OSError:
            self._withdraw_navigation_mark()
            raise

    def _listed_records(self, root: Path) -> list[Path]:
        """HAMCP-920: the record files of one folder, as ``glob`` names them.

        ``Path.glob`` hides a listing that fails, also one that fails half
        way: the folder then looks empty. Here that is a storage error.
        """

        try:
            return [
                root / entry.name
                for entry in self._folder_entries(root)
                if entry.name.endswith(".json")
            ]
        except OSError as exc:
            raise ChangePlanStorageError(
                "Unable to list governance storage"
            ) from exc

    def _record_paths(self) -> list[Path]:
        paths = [
            path
            for root in (self.root, self.operational_root)
            for path in sorted(self._listed_records(root))
            if not self._left_out(path)
        ]
        identifiers = [path.stem for path in paths]
        if len(identifiers) != len(set(identifiers)):
            raise ChangePlanStorageError(
                "Ambiguous governance record identifier"
            )
        return paths

    def _directory_token(self) -> tuple[tuple[int, int], ...]:
        try:
            values = []
            for path in (self.root, self.operational_root):
                state = path.stat()
                values.append((state.st_mtime_ns, state.st_ctime_ns))
            return tuple(values)
        except OSError as exc:
            raise ChangePlanStorageError(
                "Unable to inspect governance storage generation"
            ) from exc

    def _mark_navigation_current(self) -> None:
        self._observed_directory_token = self._directory_token()

    def _withdraw_navigation_mark(self) -> None:
        """HAMCP-920: not current until a rebuild has listed both folders.

        The entries stay. Under the lock, so an own edit that is running, and
        that listed nothing, does not set the mark again right afterwards.
        Counted, also when there was no mark, so ``collect_health`` sees that
        its own listing may be older than this failure.
        """

        with self._lock:
            self._observed_directory_token = None
            self.index_invalidation_count += 1

    def _directory_token_current(self) -> bool:
        """HAMCP-738 D1a (G7, G11): whether no directory change is unseen.

        A store's own edit moves the directory token. It may refresh the
        token afterwards only when the token was current before the edit;
        otherwise the refresh would also certify an external change (a record
        dropped in by another writer) that the index has never read.
        """

        try:
            return self._observed_directory_token == self._directory_token()
        except ChangePlanStorageError:
            return False

    def _refresh_after_own_edit(self, current: bool) -> None:
        """Re-mark the index current after an own edit, if it was before.

        A token that cannot be read leaves the index stale, never current.
        """

        if not current:
            return
        try:
            self._mark_navigation_current()
        except ChangePlanStorageError:
            self._observed_directory_token = None

    def _refused_by_last_scan(self, path: Path) -> bool:
        """HAMCP-937: the last full scan read and refused this same file.

        Such a file is not a record that an empty index has missed. Building
        the index again finds nothing more, and made each health start over.
        """

        stamp = self._refused.get(path)
        return stamp is not None and stamp == file_stamp(path)

    def _empty_index_has_persisted_records(self) -> bool:
        if self._entries:
            return False
        return any(
            not self._left_out(path)
            and path.stem not in self._unread
            and not self._refused_by_last_scan(path)
            for root in (self.root, self.operational_root)
            for path in self._listed_records(root)
        )

    def _reset_navigation_index(self) -> None:
        self._entries.clear()
        self._unread.clear()
        self._refused = {}
        self._ordered_keys.clear()
        self._status_keys.clear()
        self._active_ids.clear()
        self._approval_candidate_ids.clear()
        self._recovery_candidate_ids.clear()
        self._active_keys.clear()
        self._approval_candidate_keys.clear()
        self._recovery_candidate_keys.clear()
        self._expected_active_count = 0
        self._expected_approval_candidate_count = 0
        self._expected_recovery_candidate_count = 0
        self._refresh_expected_active_signatures()

    def _scan_and_rebuild(
        self, *, count_full_history_scan: bool
    ) -> tuple[list[ChangePlan], dict[str, int]]:
        with self._lock:
            if count_full_history_scan:
                self.full_history_scan_count += 1
            deserialized_before = self.records_deserialized
            # Listed before the index is emptied: a listing that fails leaves
            # the last good index, and its mark is withdrawn.
            paths = self._record_paths()
            earlier = dict(self._entries)
            self._reset_navigation_index()
            plans: list[ChangePlan] = []
            for path in paths:
                stamp = file_stamp(path)
                try:
                    plan = self._load(path)
                except ChangePlanStorageError as exc:
                    if exc.file_refused:
                        self._refused[path] = stamp
                    else:
                        self._keep_unread(path, earlier)
                    continue
                if plan is not None:
                    plans.append(plan)
                    self._put_entry(plan, count_update=False)
            self.generation += 1
            self.index_rebuild_count += 1
            self._mark_navigation_current()
            return plans, {
                "records_enumerated": len(paths),
                "records_deserialized": (
                    self.records_deserialized - deserialized_before
                ),
                "indexed_records": len(self._entries),
                "active_records": len(self._active_ids),
            }

    def rebuild_navigation_index(self) -> dict[str, int]:
        """Deep-audit storage and rebuild navigation from authoritative files."""

        _plans, evidence = self._scan_and_rebuild(
            count_full_history_scan=False
        )
        return evidence

    def _navigation_stale(self) -> bool:
        return (
            self._observed_directory_token != self._directory_token()
            or self._empty_index_has_persisted_records()
            or len(self._ordered_keys) != len(self._entries)
            or sum(len(value) for value in self._status_keys.values())
            != len(self._entries)
            or len(self._active_ids) != self._expected_active_count
            or len(self._active_keys) != self._expected_active_count
            or len(self._approval_candidate_ids)
            != self._expected_approval_candidate_count
            or len(self._approval_candidate_keys)
            != self._expected_approval_candidate_count
            or len(self._recovery_candidate_ids)
            != self._expected_recovery_candidate_count
            or len(self._recovery_candidate_keys)
            != self._expected_recovery_candidate_count
            or self._identifier_signature(self._active_ids)
            != self._expected_active_signature
            or self._identifier_signature(
                {plan_id for _, plan_id in self._active_keys}
            )
            != self._expected_active_signature
            or self._identifier_signature(self._approval_candidate_ids)
            != self._expected_approval_signature
            or self._identifier_signature(
                {
                    plan_id
                    for _, plan_id in self._approval_candidate_keys
                }
            )
            != self._expected_approval_signature
            or self._identifier_signature(self._recovery_candidate_ids)
            != self._expected_recovery_signature
            or self._identifier_signature(
                {plan_id for _, plan_id in self._recovery_candidate_keys}
            )
            != self._expected_recovery_signature
        )

    def _ensure_navigation_index(self) -> None:
        if self._navigation_stale():
            self.index_invalidation_count += 1
            self.rebuild_navigation_index()
        elif self._unread:
            self._read_again()

    def projection_fence(self) -> tuple[Any, ...]:
        """HAMCP-738 D1a: what a background projection pass must still see
        when it publishes: the generation, the index rebuild count and the
        directory token."""

        with self._lock:
            return (
                self.generation,
                self.index_rebuild_count,
                self._directory_token(),
            )

    def records_unmoved(
        self,
        evidence: dict[str, PlanRecordEvidence],
        fence: tuple[Any, ...],
    ) -> bool:
        """HAMCP-738 D1a (M3): whether nothing moved since ``evidence`` was read.

        True only when ``projection_fence()`` still equals ``fence``, the
        ``*.json`` records in both roots are exactly the paths read, and every
        one still has the read's ``(st_ino, st_size, st_mtime_ns)`` and
        ``st_ctime_ns``. A record without a full stamp counts as moved. This
        is an optimistic fence against supported writers plus per-file
        stamps, not an atomic snapshot against an arbitrary external writer.
        """

        with self._lock:
            try:
                if self.projection_fence() != fence:
                    return False
                paths: set[str] = set()
                for root in (self.root, self.operational_root):
                    paths.update(
                        str(Path(entry.path))
                        for entry in self._folder_entries(root)
                        if entry.name.endswith(".json")
                        and not self._left_out(Path(entry.path))
                        # HAMCP-830: noted as unusable, so not read.
                        and entry.name.removesuffix(".json")
                        not in self._lost
                    )
                if len(paths) != len(evidence) or paths != {
                    observed.path for observed in evidence.values()
                }:
                    return False
                for observed in evidence.values():
                    if observed.stat is None or observed.ctime_ns is None:
                        return False
                    state = os.stat(observed.path)
                    if (
                        (state.st_ino, state.st_size, state.st_mtime_ns)
                        != observed.stat
                        or state.st_ctime_ns != observed.ctime_ns
                    ):
                        return False
            except (OSError, ChangePlanStorageError):
                return False
            return True

    def record_fence(self, plan_id: str) -> tuple[Any, ...] | None:
        """HAMCP-738 D1a: what one listed record must still show after a
        page yields inside its row.

        The store's generation and quarantine generation, the record's path
        and its ``(st_ino, st_size, st_mtime_ns, st_ctime_ns)``. ``None`` when
        the record is missing, ambiguous or cannot be stat'ed; a caller treats
        ``None`` as moved. Like ``records_unmoved`` this is an optimistic fence
        against supported writers plus a per-file stamp, not an atomic
        snapshot against an arbitrary external writer.
        """

        paths = self._read_paths(plan_id)
        if paths is None:
            return None
        with self._lock:
            found = []
            for path in paths:
                try:
                    found.append((path, os.stat(path)))
                except FileNotFoundError:
                    continue
                except OSError:
                    return None
            if len(found) != 1:
                return None
            path, state = found[0]
            return (
                self.generation,
                self.quarantine_generation,
                str(path),
                state.st_ino,
                state.st_size,
                state.st_mtime_ns,
                state.st_ctime_ns,
            )

    def navigation_current(self) -> bool:
        """HAMCP-738 D1a: whether the navigation index is current, without
        rebuilding it (directory stats and in-memory checks only)."""

        with self._lock:
            return not self._navigation_stale()

    def current_navigation_plan_ids(
        self, *, limit: int
    ) -> tuple[str, ...] | None:
        """HAMCP-736: newest-first ids, or None when the index is stale.

        Unlike ``navigation_plan_ids`` this never rebuilds the index, so a
        caller on the event loop never pays a full history scan here.
        """

        with self._lock:
            if self._navigation_stale():
                return None
            keys = self._ordered_keys[: max(0, int(limit))]
            return tuple(key[1] for key in keys)

    def stored_record_size(self, plan_id: str) -> int | None:
        """HAMCP-736: the stored record's size in bytes, or None if absent.

        Stat only: the record is never opened, loaded or indexed, so a caller
        can bound its reads before paying for them. The size is an estimate;
        the file can change before a later load.
        """

        paths = self._read_paths(plan_id)
        if paths is None:
            return None
        with self._lock:
            sizes = []
            for path in paths:
                try:
                    sizes.append(path.stat().st_size)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise ChangePlanStorageError(
                        "Governance record size could not be read"
                    ) from exc
            if len(sizes) > 1:
                raise ChangePlanStorageError(
                    "Ambiguous governance record identifier"
                )
            return sizes[0] if sizes else None

    def navigation_plan_ids(
        self,
        *,
        status: str = "",
        offset: int = 0,
        limit: int | None = None,
    ) -> tuple[str, ...]:
        """Return one bounded ordered page without loading plan authority."""

        with self._lock:
            self._ensure_navigation_index()
            return self._indexed_plan_ids(status, offset, limit)

    def published_navigation_plan_ids(
        self, *, status: str = ""
    ) -> tuple[str, ...]:
        """HAMCP-738 D1a: the last published candidates, never rebuilt.

        The same order and status merge as ``navigation_plan_ids``, read from
        the index as it stands. A caller on the event loop uses this while a
        stale index is rebuilt in the background, and must say so: the ids
        can include a record that has since gone and omit one that is new.
        """

        with self._lock:
            return self._indexed_plan_ids(status, 0, None)

    def _indexed_plan_ids(
        self, status: str, offset: int, limit: int | None
    ) -> tuple[str, ...]:
        with self._lock:
            start = max(0, int(offset))
            stop = None if limit is None else start + max(0, int(limit))
            if not status:
                keys = self._ordered_keys[start:stop]
            else:
                # Active records can change effective lifecycle with time.
                # Merge only that bounded set with the indexed status bucket;
                # filtering active IDs from the bucket prevents duplicates.
                bucket = (
                    key
                    for key in self._status_keys.get(status, ())
                    if key[1] not in self._active_ids
                )
                keys = tuple(
                    islice(
                        merge(bucket, self._active_keys), start, stop
                    )
                )
            return tuple(key[1] for key in keys)

    def active_plan_ids(self) -> tuple[str, ...]:
        """The plans that are open, and those that nobody could read yet.

        One of the latter may be open. Its reader meets the storage error, so
        a new plan is refused rather than stored beside it.
        """

        with self._lock:
            self._ensure_navigation_index()
            return (
                *(plan_id for _, plan_id in self._active_keys),
                *(item for item in self._unread if PLAN_ID.fullmatch(item)),
            )

    def approval_candidate_ids(self) -> tuple[str, ...]:
        with self._lock:
            self._ensure_navigation_index()
            return tuple(
                plan_id for _, plan_id in self._approval_candidate_keys
            )

    def recovery_candidate_ids(self) -> tuple[str, ...]:
        with self._lock:
            self._ensure_navigation_index()
            return tuple(
                plan_id for _, plan_id in self._recovery_candidate_keys
            )

    def navigation_metrics(self, *, validated: bool = False) -> dict[str, int]:
        with self._lock:
            if not validated:
                self._ensure_navigation_index()
            return {
                "generation": self.generation,
                "record_count": len(self._entries),
                "active_record_count": len(self._active_ids),
                "approval_candidate_count": len(
                    self._approval_candidate_ids
                ),
                "recovery_candidate_count": len(
                    self._recovery_candidate_ids
                ),
                "index_rebuild_count": self.index_rebuild_count,
                "index_update_count": self.index_update_count,
                "index_invalidation_count": self.index_invalidation_count,
                "records_deserialized": self.records_deserialized,
                "terminal_records_deserialized": (
                    self.terminal_records_deserialized
                ),
                "full_history_scan_count": self.full_history_scan_count,
            }

    def _path(self, plan_id: str, *, operational: bool = False) -> Path:
        if not PLAN_ID.fullmatch(plan_id):
            raise ChangePlanStorageError("Invalid change plan identifier")
        directory = self.operational_root if operational else self.root
        return directory / f"{plan_id}.json"

    def _read_paths(self, plan_id: str) -> tuple[Path, Path] | None:
        """Return safe legacy and operational record paths.

        Invalid/nonexistent identifiers are lookup misses, not storage health
        failures. Save paths remain strict because generated plan IDs must
        always satisfy the repository format.
        """
        if not PLAN_ID.fullmatch(plan_id):
            return None
        return (
            self._path(plan_id),
            self._path(plan_id, operational=True),
        )

    @staticmethod
    def _is_operational(plan: ChangePlan) -> bool:
        if plan.contract_version != 3 or plan.operational is None:
            return False
        expected_family = (
            "dashboard_update"
            if plan.operation is ChangeOperation.UPDATE_DASHBOARD
            else "operational_administration"
        )
        return bool(
            plan.operation in V3_NAMESPACED_OPERATIONS
            and plan.plan_family == expected_family
            and plan.operational.family == expected_family
            and plan.operational.operation == plan.operation.value
        )

    def _path_for_plan(self, plan: ChangePlan) -> Path:
        if self._is_operational(plan):
            return self._path(plan.plan_id, operational=True)
        if plan.contract_version >= 3:
            raise ChangePlanStorageError(
                "Unsupported governance storage contract"
            )
        return self._path(plan.plan_id)

    def bind_known_secrets(
        self, known_secrets: Callable[[], tuple[str, ...]]
    ) -> None:
        """Give the chokepoint the governance service's known secrets."""

        self._known_secrets = known_secrets

    def _stored_record(self, path: Path) -> dict[str, Any] | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            # An unreadable baseline proves nothing old: all content is new.
            return None
        return value if isinstance(value, dict) else None

    def _screen_new_content(
        self, plan: ChangePlan, path: Path
    ) -> dict[str, Any]:
        """HAMCP-191 Direction A: the one plan-persistence chokepoint.

        Strict-sanitizes all new string content of the record about to be
        stored and returns the record to write. On creation any finding
        refuses the write; on an update a finding on an identity,
        configuration, snapshot or exempt dispatch path refuses it and any
        other finding is redacted in place, with ``plan`` rebuilt from the
        stored form so a caller's response equals the record. After the
        strict pass, every record (any contract version, HAMCP-191 L3) must
        also pass the D11 stored-plan check over its whole content, which
        only old content can need.
        Raises ``PlanContentRefused``; never returns content in an error.
        """

        record = plan.to_dict()
        baseline = self._stored_record(path)
        creation = baseline is None
        known_secrets = tuple(
            value for value in self._known_secrets() if value
        )
        registry = _plan_output_registry()
        screen = screen_plan_content(
            record,
            baseline=baseline,
            source=asdict(plan) if registry is not None else None,
            known_secrets=known_secrets,
            registry=registry,
            exempt=exempt_format,
            refuse=(lambda pattern: True) if creation else _refuses_on_update,
        )
        if screen.refused:
            self.content_refusals += 1
            raise PlanContentRefused(creation=creation)
        value = screen.value
        try:
            # Stored-plan re-scan: D11 exception (HAMCP-207). New content is
            # strict-clean here; only old content can rely on D11. It runs
            # for every contract version (HAMCP-191 L3).
            unsafe = bool(
                persistence_safety_errors(
                    value, known_secrets, stored_plan=True
                )
            )
        except Exception:
            unsafe = True
        if unsafe:
            self.content_refusals += 1
            raise PlanContentRefused(creation=creation)
        if screen.redaction_applied:
            try:
                rebuilt = ChangePlan.from_dict(value)
            except Exception as exc:
                self.content_refusals += 1
                raise PlanContentRefused(creation=creation) from exc
            for item in fields(ChangePlan):
                setattr(plan, item.name, getattr(rebuilt, item.name))
            value = plan.to_dict()
            self.content_redactions += 1
        return value

    def save(self, plan: ChangePlan) -> None:
        self._refuse_set_aside(plan.plan_id)
        path = self._path_for_plan(plan)
        other = (
            self._path(plan.plan_id)
            if path.parent == self.operational_root
            else self._path(plan.plan_id, operational=True)
        )
        temporary = path.with_suffix(
            f".tmp-{os.getpid()}-{threading.get_ident()}"
        )
        try:
            with self._lock:
                self._ensure_navigation_index()
                if other.exists():
                    raise ChangePlanStorageError(
                        "Ambiguous governance record identifier"
                    )
                payload = json.dumps(
                    self._screen_new_content(plan, path),
                    sort_keys=True,
                    separators=(",", ":"),
                )
                with open(temporary, "x", encoding="utf-8") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, path)
                self._put_entry(plan)
                self._mark_navigation_current()
        except ChangePlanStorageError:
            raise
        except OSError as exc:
            self.write_failures += 1
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise ChangePlanStorageError(
                "Atomic governance storage write failed"
            ) from exc

    def get(self, plan_id: str) -> ChangePlan | None:
        paths = self._read_paths(plan_id)
        if paths is None:
            return None
        self._refuse_set_aside(plan_id)
        with self._lock:
            existing = [path for path in paths if path.exists()]
            if len(existing) > 1:
                raise ChangePlanStorageError(
                    "Ambiguous governance record identifier"
                )
            if not existing:
                return self._load(paths[0])
            # HAMCP-738 D1a (G11): refreshing the entry may re-mark the index
            # current only if it was current before; otherwise an external
            # drop the index has not read would be hidden until a rebuild.
            current = self._directory_token_current()
            plan = self._load(existing[0])
            if plan is not None:
                entry = self._navigation_entry(plan)
                if self._entries.get(plan.plan_id) != entry:
                    self._put_entry(plan)
                    if current:
                        self._mark_navigation_current()
            return plan

    def read_for_inspection(
        self, plan_id: str, *, allow_identity_mismatch: bool = False
    ) -> ChangePlan | None:
        """HAMCP-253: read one plan record as stored, with no side effects.

        Unlike ``get`` this never quarantines a corrupt record and never
        updates the navigation index, so a corrupt record stays in place and
        reads as unreadable on every inspection. An identifier whose file is
        already quarantined is reported as a storage error, not as missing.

        HAMCP-953: a file that holds the record of another plan is refused,
        because the caller would decide about the wrong plan or save it.
        ``allow_identity_mismatch`` is only for a caller that shows the
        record.
        """
        paths = self._read_paths(plan_id)
        if paths is None:
            return None
        self._refuse_set_aside(plan_id)
        with self._lock:
            existing = [path for path in paths if path.exists()]
            if len(existing) > 1:
                raise ChangePlanStorageError(
                    "Ambiguous governance record identifier"
                )
            if not existing:
                if any(
                    any(directory.glob(f"{plan_id}.*.corrupt"))
                    for directory in (
                        self.quarantine, self.operational_quarantine
                    )
                ):
                    raise ChangePlanStorageError(
                        "Governance record identifier is quarantined"
                    )
                return None
            plan = self._load(
                existing[0], quarantine_corrupt=False, inspect=True
            )
            if (
                plan is not None
                and plan.plan_id != plan_id
                and not allow_identity_mismatch
            ):
                refusal = ChangePlanStorageError(
                    "Governance record identity is not its file name"
                )
                refusal.file_refused = True
                raise refusal
            return plan

    def read_all_for_inspection(self) -> list[ChangePlan]:
        """HAMCP-253: every readable plan as stored, with no side effects.

        For the acknowledgement view when the projection index is stale: a
        navigation rebuild would quarantine corrupt records (R1-M1), so this
        reads each record without quarantine and leaves an unreadable one in
        place. Only a folder that cannot be listed has an effect: it withdraws
        the index's mark, as for each reader (HAMCP-920).
        """
        with self._lock:
            plans: list[ChangePlan] = []
            for path in self._record_paths():
                try:
                    plan = self._load(
                        path, quarantine_corrupt=False, inspect=True
                    )
                except ChangePlanStorageError:
                    continue
                if plan is not None:
                    plans.append(plan)
            return plans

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
    ) -> ChangePlan | None:
        """Read one record file.

        HAMCP-777: a record that holds another identity than its file name is
        noted and refused, because its writer would save it back under the id
        inside, over that other plan. It is not a corrupt one: the file stays
        as found. ``own_identity=False`` is for a reader that refuses it
        itself. ``inspect`` only shows what is stored and notes nothing
        (HAMCP-253).
        """

        try:
            with self._lock:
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
                        evidence[reused.plan_id] = observed
                        return reused
                value = json.loads(text)
            plan = ChangePlan.from_dict(value)
            self.records_deserialized += 1
            if inspect:
                pass
            elif plan.plan_id != path.stem:
                self._note_unusable(path.stem)
                if own_identity:
                    refusal = ChangePlanStorageError(
                        "Governance record identity is not its file name"
                    )
                    refusal.file_refused = True
                    raise refusal
            else:
                self._lost.discard(path.stem)
            terminal = is_terminal_plan(plan)
            if terminal:
                self.terminal_records_deserialized += 1
            if observed is not None:
                evidence[plan.plan_id] = observed
                if terminal:
                    self.health_record_memo.store(observed, plan)
                else:
                    self.health_record_memo.forget(observed.path)
            return plan
        except FileNotFoundError:
            return None
        except OSError as exc:
            if not inspect:
                self._note_unusable(path.stem)
            refusal = ChangePlanStorageError("Governance record read failed")
            refusal.file_refused = isinstance(exc, IsADirectoryError)
            raise refusal from exc
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            if not inspect:
                self._note_unusable(path.stem)
            if before_quarantine is not None:
                before_quarantine()
            if quarantine_corrupt:
                self._quarantine(path)
            refusal = ChangePlanStorageError("Governance record is corrupt")
            refusal.file_refused = True
            raise refusal from exc

    def list(self) -> list[ChangePlan]:
        plans, _evidence = self._scan_and_rebuild(
            count_full_history_scan=True
        )
        return sorted(plans, key=lambda plan: plan.created_at, reverse=True)

    async def collect_health(
        self,
        *,
        checkpoint: Callable[[], None],
        watch: Callable[[Path], None],
        evidence: dict[str, PlanRecordEvidence] | None = None,
        reuse_terminal: bool = False,
        moved: Callable[[Path], None] | None = None,
    ) -> list[ChangePlan]:
        """Validate once and stage the existing navigation projection cooperatively.

        Synchronous readers/writers keep their existing APIs. No lock, partial
        navigation table or mutable repository is handed to an async worker.
        When ``evidence`` is supplied it receives, per plan id, the stat and
        SHA-256 of the exact bytes this collection read. With
        ``reuse_terminal`` a terminal record whose exact bytes were already
        decoded in this process is returned from the health memo instead of
        being decoded again (HAMCP-097); every record is still read.

        HAMCP-829: a record that cannot be used is left out and noted, and
        the others are returned. A corrupt one is moved to quarantine at the
        very end, with no ``await`` between the last check and the publish;
        ``moved`` then lets the caller take its own fence along. One that
        could not be moved before is not tried again here.
        """
        generation, directory = self.generation, self._directory_token()
        invalidations = self.index_invalidation_count

        def check() -> None:
            checkpoint()
            if (
                self.generation != generation
                or self._directory_token() != directory
                # HAMCP-920: a listing failed for another reader meanwhile. The
                # one of this collection may be older, so it proves nothing.
                or self.index_invalidation_count != invalidations
            ):
                raise PlanHealthSnapshotSuperseded("health_snapshot_superseded")

        staged = copy(self)
        for name in _PLAN_NAVIGATION_FIELDS:
            setattr(staged, name, type(getattr(self, name))())
        staged._refresh_expected_active_signatures()
        plans = []
        corrupt: dict[Path, Any] = {}
        refused: dict[Path, Any] = {}
        self.full_history_scan_count += 1
        for root in (self.root, self.operational_root):
            for entry in self._folder_entries(root):
                await asyncio.sleep(0)
                check()
                path = Path(entry.path)
                if not entry.name.endswith(".json") or self._left_out(path):
                    continue
                watch(path)
                stamp = file_stamp(path)
                damaged = partial(corrupt.__setitem__, path, stamp)
                try:
                    with self._lock:
                        plan = self._load(
                            path, quarantine_corrupt=False,
                            before_quarantine=damaged, evidence=evidence,
                            reuse_terminal=reuse_terminal,
                        )
                except ChangePlanStorageError as exc:
                    check()
                    if exc.file_refused:
                        refused[path] = stamp
                    else:
                        staged._keep_unread(path, self._entries)
                    continue
                check()
                if plan is None:
                    raise ChangePlanStorageError("Governance record is missing")
                if (plan.plan_id in staged._entries
                        or plan.plan_id in staged._unread
                        or path != self._path_for_plan(plan)):
                    raise ChangePlanStorageError("Ambiguous governance record identifier")
                staged._put_entry(plan, count_update=False)
                plans.append(plan)
        if evidence is not None:
            self.health_record_memo.prune(
                {observed.path for observed in evidence.values()}
            )
        changed = self._observed_directory_token != directory
        for name in _PLAN_NAVIGATION_FIELDS:
            await asyncio.sleep(0)
            check()
            changed |= getattr(self, name) != getattr(staged, name)
        with self._lock:
            check()
            for path, stamp in corrupt.items():
                if path.stem in self._unmoved:
                    continue
                if file_stamp(path) != stamp:
                    raise PlanHealthSnapshotSuperseded(
                        "health_snapshot_superseded"
                    )
                self._quarantine(path)
                changed = True
                if moved is not None:
                    moved(path)
            if changed:
                for name in _PLAN_NAVIGATION_FIELDS:
                    setattr(self, name, getattr(staged, name))
                self.generation += 1
                self.index_rebuild_count += 1
                self.index_invalidation_count += 1
                self._mark_navigation_current()
            self._refused = refused
        return sorted(plans, key=lambda plan: plan.created_at, reverse=True)

    def _quarantine(self, path: Path, *, remove: bool = False) -> None:
        with self._lock:
            # HAMCP-738 D1a (G7): the move is this store's own edit.
            current = self._directory_token_current()
            try:
                self._quarantine_record(path, remove=remove)
            finally:
                self._refresh_after_own_edit(current)

    def _quarantine_record(self, path: Path, *, remove: bool) -> None:
        """Move a record away; ``remove`` deletes one that cannot be moved.

        HAMCP-777: only the HAMCP-542 pass removes. Any other record stays
        where it is when the move fails.
        """

        self._note_unusable(path.stem)
        known = path.stem in self._unmoved and path.stem not in self._entries
        outcome = move_to_quarantine(
            path,
            self.operational_quarantine
            if path.parent == self.operational_root
            else self.quarantine,
        )
        if outcome == "failed" and remove:
            try:
                path.unlink()
            except FileNotFoundError:
                outcome = None
            except OSError:
                pass
            else:
                outcome = "removed"
        # HAMCP-829: a record that stays again, and is not indexed, changed
        # nothing. A read of it must not make the next health start over.
        if not (known and outcome == "failed"):
            self.quarantine_generation += 1
            self._remove_entry(path.stem)
            self.generation += 1
            self.index_invalidation_count += 1
        if outcome == "failed":
            self._unmoved.add(path.stem)
        else:
            self._unmoved.discard(path.stem)
            # A record that comes back and is damaged again counts again.
            self._counted.discard(path.stem)
        # ``None``: already gone, this call wrote nothing.
        if outcome is not None:
            self.quarantine_outcomes[outcome] += 1

    def restore_quarantined_records(self) -> dict[str, Any]:
        """HAMCP-213 batch 4 (H6): return rollback-quarantined plans to service.

        A version that cannot parse a record moves it, byte for byte, to
        ``quarantine/<plan_id>.<seconds>.corrupt`` (beta.27 rejects every
        f2-v3 record this way). On startup each such file is restored to its
        normal path only when its integrity is verified: strict UTF-8 JSON
        that this version parses, whose bytes equal this version's canonical
        record serialization, whose identifier matches its name, whose
        namespace matches the quarantine it sits in, and which passes the
        stored-plan content screen. A restoration never replaces a record:
        an existing record with that identifier, another differing
        quarantined copy, or any other doubt keeps the file quarantined and
        reports it in health. A quarantined copy byte-identical to the
        restored record (an interrupted earlier restoration) is removed, so
        the operation is idempotent. Call after ``bind_known_secrets``.
        """

        restored: list[str] = []
        retained: list[dict[str, str]] = []
        truncated = False
        with self._lock:
            for quarantine, root in (
                (self.quarantine, self.root),
                (self.operational_quarantine, self.operational_root),
            ):
                candidates, namespace_truncated = self._quarantine_candidates(
                    quarantine, retained
                )
                truncated |= namespace_truncated
                for plan_id, paths in candidates.items():
                    self._restore_quarantined_plan(
                        plan_id, paths, root, restored, retained
                    )
            if restored:
                self.generation += 1
                self.index_invalidation_count += 1
                self.rebuild_navigation_index()
            self.quarantine_generation += 1
            self.quarantine_restoration = {
                "performed": True,
                "restored": len(restored),
                "retained": len(retained),
                "scan_truncated": truncated,
                "retained_records": retained[:MAX_QUARANTINE_RESTORE_REPORTED],
            }
        for plan_id in restored:
            _LOGGER.warning(
                "Restored quarantined governance plan record %s", plan_id
            )
        for item in retained:
            _LOGGER.warning(
                "Governance plan record remains quarantined: %s (%s)",
                item["record"],
                item["reason"],
            )
        if truncated:
            _LOGGER.warning(
                "Quarantine restoration scan stopped at %d entries",
                MAX_QUARANTINE_RESTORE_ENTRIES,
            )
        return dict(self.quarantine_restoration)

    def quarantine_listing(self) -> tuple[str, ...] | None:
        """Quarantined plan names for health reuse; ``None`` when unknown."""
        with self._lock:
            return quarantine_listing(self.quarantine, self.operational_quarantine)

    @staticmethod
    def _quarantine_candidates(
        quarantine: Path, retained: list[dict[str, str]]
    ) -> tuple[dict[str, list[Path]], bool]:
        candidates: dict[str, list[Path]] = {}
        try:
            with os.scandir(quarantine) as entries:
                for count, entry in enumerate(entries):
                    if count >= MAX_QUARANTINE_RESTORE_ENTRIES:
                        return candidates, True
                    match = QUARANTINED_RECORD_NAME.fullmatch(entry.name)
                    if match is None:
                        retained.append(
                            {"record": "unrecognized_entry", "reason": "unrecognized_name"}
                        )
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        retained.append(
                            {"record": entry.name, "reason": "not_regular_file"}
                        )
                        continue
                    candidates.setdefault(match.group(1), []).append(
                        Path(entry.path)
                    )
        except FileNotFoundError:
            return candidates, False
        except OSError:
            retained.append(
                {"record": quarantine.name, "reason": "quarantine_unreadable"}
            )
        return candidates, False

    def _verified_quarantined_bytes(
        self, plan_id: str, path: Path, root: Path
    ) -> tuple[bytes | None, str | None]:
        """Return ``(record bytes, None)`` or ``(None, retention reason)``."""

        try:
            with open(path, "rb", buffering=0) as handle:
                status = os.fstat(handle.fileno())
                if status.st_size > MAX_QUARANTINE_RESTORE_BYTES:
                    return None, "oversized"
                raw = handle.read(MAX_QUARANTINE_RESTORE_BYTES + 1)
        except OSError:
            return None, "unreadable"
        if len(raw) > MAX_QUARANTINE_RESTORE_BYTES:
            return None, "oversized"
        try:
            value = json.loads(raw.decode("utf-8"))
            plan = ChangePlan.from_dict(value)
        except Exception:  # noqa: BLE001 - every parse failure is unverifiable
            return None, "unsupported_or_corrupt"
        try:
            canonical = json.dumps(
                plan.to_dict(), sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        except Exception:  # noqa: BLE001
            return None, "unsupported_or_corrupt"
        if canonical != raw:
            return None, "not_canonical"
        if plan.plan_id != plan_id:
            return None, "identifier_mismatch"
        try:
            expected = self._path_for_plan(plan)
        except ChangePlanStorageError:
            return None, "unsupported_or_corrupt"
        if expected.parent != root:
            return None, "namespace_mismatch"
        known_secrets = tuple(value for value in self._known_secrets() if value)
        try:
            unsafe = bool(
                persistence_safety_errors(value, known_secrets, stored_plan=True)
            )
        except Exception:  # noqa: BLE001 - an unscreenable record is unsafe
            unsafe = True
        if unsafe:
            return None, "content_refused"
        return raw, None

    def _restore_quarantined_plan(
        self,
        plan_id: str,
        paths: list[Path],
        root: Path,
        restored: list[str],
        retained: list[dict[str, str]],
    ) -> None:
        verified: list[tuple[Path, bytes]] = []
        for path in sorted(paths):
            raw, reason = self._verified_quarantined_bytes(plan_id, path, root)
            if reason is not None:
                retained.append({"record": path.name, "reason": reason})
            else:
                verified.append((path, raw))
        if not verified:
            return
        if plan_id in self._set_aside.plan_ids:
            # HAMCP-777: this change is out of use until the next start.
            retained.extend(
                {"record": path.name, "reason": "change_set_aside"}
                for path, _raw in verified
            )
            return
        destination = root / f"{plan_id}.json"
        other = (
            self._path(plan_id)
            if root == self.operational_root
            else self._path(plan_id, operational=True)
        )

        def keep(reason: str) -> None:
            retained.extend(
                {"record": path.name, "reason": reason} for path, _raw in verified
            )

        if other.exists():
            keep("conflicting_record")
            return
        if destination.exists() or destination.is_symlink():
            try:
                existing = (
                    None if destination.is_symlink() else destination.read_bytes()
                )
            except OSError:
                existing = None
            duplicates = [path for path, raw in verified if raw == existing]
            for path in duplicates:
                # An earlier restoration linked this record and stopped before
                # removing the quarantined name; the bytes are already live.
                try:
                    path.unlink()
                except OSError:
                    retained.append({"record": path.name, "reason": "restore_failed"})
            verified = [item for item in verified if item[0] not in duplicates]
            keep("conflicting_record")
            return
        if len({raw for _path, raw in verified}) != 1:
            keep("ambiguous_candidates")
            return
        source = verified[0][0]
        try:
            # ``link`` never replaces an existing name; the bytes are moved
            # only after the restored name exists.
            os.link(source, destination)
        except FileExistsError:
            keep("conflicting_record")
            return
        except OSError:
            keep("restore_failed")
            return
        for path, _raw in verified:
            try:
                path.unlink()
            except OSError:
                # The record is live; the identical copy is removed on the
                # next startup.
                pass
        restored.append(plan_id)

    def aged(self, now: datetime) -> dict[str, tuple[Any, ...]]:
        """The ended records older than the retention period, by plan id.

        HAMCP-878: each with its file's identity, taken before the content
        that proves "ended and too old" was read. ``cleanup`` removes only a
        file that still has it; every save makes a new file.
        """

        with self._lock:
            listed = tuple(self._entries.values())
        found = {}
        for entry in listed:
            if self._past_retention(entry, now):
                identity = self._file_identity(entry.plan_id)
                if identity is not None and self._still_ended(entry):
                    found[entry.plan_id] = identity
        return found

    def _file_identity(self, plan_id: str) -> tuple[Any, ...] | None:
        """``record_fence`` without the counters that each removal moves."""

        fence = self.record_fence(plan_id)
        return None if fence is None else fence[2:]

    def _past_retention(self, entry: PlanNavigationEntry, now: datetime) -> bool:
        if not entry.terminal:
            return False
        try:
            return datetime.fromisoformat(
                entry.updated_at
            ) < now - timedelta(days=self.retention_days)
        except ValueError:
            return False

    def _still_ended(self, entry: PlanNavigationEntry) -> bool:
        """HAMCP-878: whether the stored record is still the ended one listed."""

        path = self._path(entry.plan_id, operational=entry.operational)
        try:
            plan = self._load(path, quarantine_corrupt=False)
        except ChangePlanStorageError:
            return False
        return plan is not None and self._navigation_entry(
            plan
        ) == entry

    def cleanup(
        self,
        *,
        now: datetime | None = None,
        keep: frozenset[str] = frozenset(),
        aged: dict[str, tuple[Any, ...]] | None = None,
        unchanged: Callable[[str], bool] = lambda _plan_id: True,
    ) -> int:
        """Remove aged ended records, except those of the plans in ``keep``.

        ``aged`` is what this store's ``aged`` answered before ``keep`` was
        decided. A record whose file is another one by now stays, and so does
        one for which ``unchanged`` says no.
        """

        if aged is None:
            aged = self.aged(now or datetime.now(timezone.utc))
        removed = 0
        for plan_id, identity in aged.items():
            if plan_id not in keep:
                try:
                    with self._lock:
                        if self._file_identity(
                            plan_id
                        ) != identity or not unchanged(plan_id):
                            continue
                        # HAMCP-738 D1a (G7): refresh the token after this
                        # store's own removal only if it was current before.
                        current = self._directory_token_current()
                        Path(identity[0]).unlink(missing_ok=True)
                        self._remove_entry(plan_id)
                        self.generation += 1
                        self.index_update_count += 1
                        self._refresh_after_own_edit(current)
                    removed += 1
                except OSError:
                    self.write_failures += 1
        return removed

    @staticmethod
    def _holds_pre_fix_effect_tokens(value: Any) -> bool:
        """HAMCP-542: whether a parsed record holds a pre-fix effect token.

        A consequence profile written before the credential fix carries
        effect tokens under an older ``effect_projection_model``; such a token
        can be a verbatim code or an unkeyed digest of one.
        """

        stack = [value]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if node.get(
                    "effect_projection_model", HELPER_EFFECT_PROJECTION_MODEL
                ) != HELPER_EFFECT_PROJECTION_MODEL and any(
                    node.get(field) for field in _EFFECT_PROFILE_TOKEN_FIELDS
                ):
                    return True
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
        return False

    def retire_pre_fix_effect_records(self) -> dict[str, int]:
        """HAMCP-542: remove records written before the effect-data fix.

        Such a record can hold a verbatim credential or an unkeyed digest of
        one. It cannot be rewritten in place, because its plan hash, which
        approvals, receipts and audit bind, covers the stored baseline. So
        the record is removed, and a pending or approved plan must be made
        again. A plan in dispatch or recovery is deferred until a later
        startup; a pre-fix plan fails closed at dispatch either way. A record
        that cannot be parsed or removed is quarantined. Parseable pre-fix
        copies in quarantine are removed; unparseable ones stay. The pass is
        idempotent: a later run finds nothing to do. It returns counts only.

        Every live record is read, one at a time, as the navigation index
        rebuild already does, so no prefix of unaffected or deferred records
        can keep a later one from being reached. A quarantine copy larger
        than the restoration bound is never restored or served; it is left
        in place and counted as retained.
        """

        counts = {
            "scanned": 0,
            "removed": 0,
            "quarantined": 0,
            "quarantine_removed": 0,
            "quarantine_retained": 0,
            "deferred": 0,
            "failed": 0,
        }
        with self._lock:
            live = [(path, True) for path in self._record_paths()]
            held = []
            for quarantine in (self.quarantine, self.operational_quarantine):
                try:
                    held.extend(
                        (path, False)
                        for path in sorted(quarantine.glob("*.corrupt"))
                    )
                except OSError:
                    counts["failed"] += 1
            for path, is_live in live + held:
                try:
                    with open(path, "rb", buffering=0) as handle:
                        if is_live:
                            raw = handle.read()
                        else:
                            size = os.fstat(handle.fileno()).st_size
                            raw = handle.read(MAX_QUARANTINE_RESTORE_BYTES + 1)
                            if max(size, len(raw)) > MAX_QUARANTINE_RESTORE_BYTES:
                                counts["quarantine_retained"] += 1
                                continue
                except FileNotFoundError:
                    continue
                except OSError:
                    counts["failed"] += 1
                    continue
                counts["scanned"] += 1
                if _EFFECT_PROFILE_MARKER not in raw:
                    continue
                try:
                    value = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    if is_live:
                        self._quarantine_effect_record(path, counts)
                    continue
                if not self._holds_pre_fix_effect_tokens(value):
                    continue
                if not is_live:
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        continue
                    except OSError:
                        counts["failed"] += 1
                        continue
                    counts["quarantine_removed"] += 1
                    continue
                if (
                    isinstance(value, dict)
                    and value.get("status") in EFFECT_UPGRADE_DEFERRED_STATUSES
                ):
                    counts["deferred"] += 1
                    continue
                # HAMCP-738 D1a (G7): as in ``cleanup``.
                current = self._directory_token_current()
                try:
                    path.unlink()
                except FileNotFoundError:
                    continue
                except OSError:
                    self._quarantine_effect_record(path, counts)
                    continue
                self._refresh_after_own_edit(current)
                self._remove_entry(path.stem)
                self.health_record_memo.forget(str(path))
                self.generation += 1
                self.index_update_count += 1
                counts["removed"] += 1
        return counts

    def _quarantine_effect_record(
        self, path: Path, counts: dict[str, int]
    ) -> None:
        failed = self.quarantine_outcomes["failed"]
        self._quarantine(path, remove=True)
        self.health_record_memo.forget(str(path))
        if self.quarantine_outcomes["failed"] != failed:
            counts["failed"] += 1
        else:
            counts["quarantined"] += 1

    def recover_incomplete(self, timestamp: str) -> int:
        recovered = 0
        for plan_id in self.active_plan_ids():
            if plan_id in self._unread:
                continue
            plan = self.get(plan_id)
            if plan is None:
                continue
            if plan.status not in {PlanStatus.APPLYING}:
                continue
            if (
                plan.contract_version == 3
                and plan.operation in OPERATIONAL_OPERATIONS
                and plan.operational is not None
            ):
                dispatch = plan.operational.dispatch
                if dispatch.get("attempt_count") == 1:
                    plan.status = PlanStatus.VERIFICATION_REQUIRED
                    plan.execution_outcome = "indeterminate"
                    plan.operational.final_outcome = "verification_required"
                    plan.operational.verification.status = (
                        "verification_required"
                    )
                    plan.operational.verification.evidence = {
                        "reason": "server_restart_after_dispatch",
                        "redispatch_performed": False,
                    }
                    plan.failure_information = {
                        "error_code": (
                            "backup_dispatch_indeterminate"
                            if plan.operation
                            == ChangeOperation.CREATE_FULL_BACKUP
                            else "operational_dispatch_indeterminate"
                        ),
                        "reason": (
                            "A dispatched operational apply was recovered after "
                            "restart and requires read-only verification."
                        ),
                    }
                else:
                    plan.status = PlanStatus.FAILED
                    plan.execution_outcome = "not_applied"
                    plan.failure_information = {
                        "error_code": (
                            "backup_creation_failed"
                            if plan.operation
                            == ChangeOperation.CREATE_FULL_BACKUP
                            else "operational_provider_unavailable"
                        ),
                        "reason": (
                            "An operational apply was interrupted before "
                            "provider dispatch."
                        ),
                    }
                plan.updated_at = timestamp
                if self._recovery_save(plan):
                    recovered += 1
                continue
            if plan.contract_version >= 2:
                attempted_write_count = 0
                successful_write_count = 0
                verified_write_count = 0
                ambiguous_write_count = 0
                interrupted_write_count = 0
                completed_operation_count = 0
                interrupted_operation_id: str | None = None
                blocking_operation_id: str | None = None
                no_mutation_error_code: str | None = None
                no_mutation_failure_reason: str | None = None
                for operation in sorted(
                    plan.operations, key=lambda item: item.order
                ):
                    receipt = dict(operation.execution_receipt or {})
                    original_status = operation.execution_status
                    write_attempted = (
                        receipt.get("write_attempted") is True
                        or original_status == StepExecutionStatus.APPLYING
                    )
                    write_completed = (
                        receipt.get("write_completed") is True
                    )
                    outcome = receipt.get("outcome")
                    ambiguous = outcome in {
                        "state_proven_desired_after_ambiguous_write",
                        "write_and_resulting_state_unconfirmed",
                        "interrupted_before_exact_verification",
                    } or (
                        write_attempted
                        and not write_completed
                        and original_status
                        in {
                            StepExecutionStatus.APPLYING,
                            StepExecutionStatus.FAILED,
                        }
                    )
                    mutation_completed = bool(
                        write_completed
                        or outcome
                        == "state_proven_desired_after_ambiguous_write"
                    )

                    if write_attempted:
                        attempted_write_count += 1
                    if write_completed:
                        successful_write_count += 1
                    if ambiguous:
                        ambiguous_write_count += 1
                    if (
                        original_status
                        == StepExecutionStatus.APPLIED_VERIFIED
                    ):
                        if mutation_completed:
                            verified_write_count += 1
                            completed_operation_count += 1
                        continue
                    if (
                        original_status
                        == StepExecutionStatus.APPLYING
                    ):
                        interrupted_operation_id = (
                            interrupted_operation_id
                            or operation.operation_id
                        )
                        blocking_operation_id = (
                            blocking_operation_id
                            or operation.operation_id
                        )
                        interrupted_write_count += 1
                        operation.execution_status = (
                            StepExecutionStatus.FAILED
                        )
                        receipt.setdefault("write_attempted", True)
                        receipt.setdefault("write_completed", False)
                        receipt.setdefault("readback_completed", False)
                        receipt["outcome"] = (
                            "interrupted_before_exact_verification"
                        )
                        receipt["recovery_detected_at"] = timestamp
                        operation.execution_receipt = receipt
                        operation.failure_information = {
                            **(operation.failure_information or {}),
                            "error_code": "configuration_apply_failed",
                            "reason": "server_restart_during_apply",
                        }
                        continue
                    if (
                        original_status
                        in {
                            StepExecutionStatus.FAILED,
                            StepExecutionStatus.VERIFICATION_FAILED,
                        }
                    ):
                        blocking_operation_id = (
                            blocking_operation_id
                            or operation.operation_id
                        )
                        if mutation_completed:
                            completed_operation_count += 1
                        elif not write_attempted and not ambiguous:
                            candidate_code = (
                                operation.failure_information or {}
                            ).get("error_code")
                            if candidate_code in {
                                "configuration_apply_failed",
                                "configuration_conflict",
                                "configuration_verification_failed",
                                "stale_target_state",
                            }:
                                no_mutation_error_code = (
                                    no_mutation_error_code
                                    or candidate_code
                                )
                            candidate_reason = (
                                operation.failure_information or {}
                            ).get("reason")
                            if isinstance(candidate_reason, str):
                                no_mutation_failure_reason = (
                                    no_mutation_failure_reason
                                    or candidate_reason[:160]
                                )
                        if ambiguous:
                            receipt.setdefault(
                                "recovery_detected_at", timestamp
                            )
                            operation.execution_receipt = receipt

                for operation in sorted(
                    plan.operations, key=lambda item: item.order
                ):
                    if (
                        operation.execution_status
                        != StepExecutionStatus.PENDING
                    ):
                        continue
                    receipt = dict(operation.execution_receipt or {})
                    operation.execution_status = (
                        StepExecutionStatus.NOT_ATTEMPTED_DEPENDENCY_FAILURE
                    )
                    receipt.setdefault("write_attempted", False)
                    receipt["reason"] = (
                        "server_restart_after_incomplete_apply"
                    )
                    if blocking_operation_id:
                        receipt["blocked_by_operation_id"] = (
                            blocking_operation_id
                        )
                    operation.execution_receipt = receipt

                partial_or_uncertain = bool(
                    attempted_write_count
                    or successful_write_count
                    or ambiguous_write_count
                )
                plan.status = PlanStatus.FAILED
                plan.execution_outcome = (
                    "partial_failure"
                    if partial_or_uncertain
                    else "not_applied"
                )
                if plan.configuration_check_status in {None, "not_run"}:
                    plan.configuration_check_status = (
                        "not_run_after_restart"
                    )
                failure_code = (
                    "configuration_partial_failure"
                    if partial_or_uncertain
                    else (
                        no_mutation_error_code
                        or "configuration_apply_failed"
                    )
                )
                plan.failure_information = {
                    "error_code": failure_code,
                    "reason": (
                        "An incomplete ordered apply was detected after "
                        "server restart; execution was not resumed."
                        if partial_or_uncertain
                        else (
                            no_mutation_failure_reason
                            or (
                                "A non-mutating operation failure was "
                                "recovered after server restart; execution "
                                "was not resumed."
                            )
                        )
                    ),
                    "interrupted_operation_id": interrupted_operation_id,
                    "attempted_write_count": attempted_write_count,
                    "successful_write_count": successful_write_count,
                    "verified_write_count": verified_write_count,
                    "ambiguous_write_count": ambiguous_write_count,
                    "interrupted_write_count": interrupted_write_count,
                    "completed_operation_count": completed_operation_count,
                }
                plan.updated_at = timestamp
                if self._recovery_save(plan):
                    recovered += 1
                continue

            # Contract-v1 restart recovery is intentionally unchanged.
            plan.status = PlanStatus.FAILED
            plan.updated_at = timestamp
            plan.failure_information = {
                "error_code": "automation_apply_failed",
                "reason": "An incomplete apply was detected after server restart.",
            }
            if self._recovery_save(plan):
                recovered += 1
        return recovered

    def _recovery_save(self, plan: ChangePlan) -> bool:
        """A refused recovery write leaves that record as stored; startup
        continues with the next record."""

        try:
            self.save(plan)
        except PlanContentRefused:
            self.recovery_refusals += 1
            return False
        return True

    def health(self, *, validated: bool = False) -> dict[str, int | str | bool]:
        with self._lock:
            if not validated:
                self._ensure_navigation_index()
            unlisted = self.unlisted_plan_ids()
            plan_count = len(set(self._entries).union(unlisted))
            damaged = unlisted or self._unusable
        return {
            "configured": True,
            "status": "degraded" if damaged else "healthy",
            "total_plans": plan_count,
            "corruption_count": self.corruption_count,
            "write_failures": self.write_failures,
            "retention_days": self.retention_days,
            "quarantine_restoration": {
                **self.quarantine_restoration,
                "retained_records": [
                    dict(item)
                    for item in self.quarantine_restoration["retained_records"]
                ],
            },
            "navigation": self.navigation_metrics(**({"validated": True} if validated else {})),
        }
