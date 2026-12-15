"""Capture, list, read and watch sanitized automation trace snapshots (HAMCP-225).

Every Core read is ``trace/list`` or ``trace/get`` with ``domain:
"automation"``. Nothing unscreened reaches the store: the ``trace/get``
result passes the shared trace exit (the shared credential screen, then the
strict sanitizer), the complete record passes it again with the same
registry, and the stored bytes are the last pass's output plus the
record's own sanitization counts (design note section 2.3). Every read
response passes the same exit once more without a registry (decision R1),
so a string partly withheld at capture is withheld whole on read.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future, TimeoutError as FutureTimeout
import contextvars
from dataclasses import replace
import hashlib
import hmac
import logging
import re
import secrets
import time

from ..configuration_definitions import credentials
from ..errors import EngineeringServerError, HomeAssistantApiError
from ..logging_config import get_logger, log_event
from ..reliability.timestamps import parse_timestamp
from ..request_context import current_caller_id, current_request_id, current_telemetry
from ..trace_normalization import (
    fetch_normalized_trace_list,
    sanitize_trace_detail,
    trace_sanitization_partial,
)
from ..sanitization import ReferenceMarkerRegistry
from .. import trace_path_summary
from . import contracts as c
from .store import CONDITION_KEY, FILTER_KEY, StoreError, TraceSnapshotStore


_RECORD_PASSES = 3
_RUN_TEXT = ("state", "script_execution", "last_step")
_EVIDENCE_COUNTS = ("redacted_field_count", "category_count", "marker_collision_count",
                    "truncated_field_count")
_CATEGORY = re.compile(r"[a-z][a-z_]{0,39}")
_MAX_CATEGORIES = 32
_NO_EVIDENCE = object()
# HAMCP-503 TB-3: Core 2026.11.3 DEFAULT_STORED_TRACES (``trace/const.py:19``).
CORE_DEFAULT_STORED_TRACES = 5
# HAMCP-546 (D11 F1): where a watch's ring size came from.
RING_FROM_CONFIG = "trace_config"
RING_ASSUMED = "assumed_default"
LOGGER = get_logger("trace_watch")
_NO_RETENTION_GAP = {"polls": 0, "last_at_ms": None, "listed_at_ms": None}
# HAMCP-595: the branch signature of a run no held snapshot shares, for
# asking ``_victims`` whether the next novel run would be refused.
_NOVEL = object()
# The longest the store worker waits for the event loop to answer the
# post-lock authority check; no answer refuses the commit.
_GUARD_SECONDS = 5.0


def _ms(epoch):
    return int(epoch * 1000)


def _ended_after(header, boundary_ms):
    """Whether a run finished (or, without a finish time, started) after ``boundary_ms``."""

    instant = parse_timestamp(header.finished_at) or header.started_instant
    return instant.timestamp() * 1000 > boundary_ms


def _short(value, limit=160):
    return value if type(value) is str and 0 < len(value) <= limit else None


def _evidence_total(results):
    """Summed counts and the union of categories over every pass."""

    categories = sorted({name for result in results for name in result.redaction_categories})
    return {
        "redacted_field_count": sum(result.redacted_field_count for result in results),
        "categories": categories,
        "category_count": len(categories),
        "marker_collision_count": sum(result.marker_collision_count for result in results),
        "truncated_field_count": sum(result.truncated_field_count for result in results),
        "failed_closed": any(result.failed_closed for result in results),
    }


def _stored_evidence(value, known_secrets):
    """A record's capture evidence when it has exactly Engineering's shape, else ``None``.

    The evidence is set after the record's scan, since category names such
    as ``token`` are what the labelled screen withholds. On read it is
    checked against a closed shape instead: four counts, a flag, and
    category names, each a short snake_case word the default screen clears.
    """

    if type(value) is not dict or set(value) != {*_EVIDENCE_COUNTS, "categories", "failed_closed"}:
        return None
    if any(type(value[key]) is not int or value[key] < 0 for key in _EVIDENCE_COUNTS):
        return None
    categories = value["categories"]
    if (type(value["failed_closed"]) is not bool or type(categories) is not list
            or len(categories) > _MAX_CATEGORIES
            or not all(type(name) is str and _CATEGORY.fullmatch(name)
                       and credentials.screen(name, known_secrets) is None for name in categories)):
        return None
    return {**value, "categories": list(categories)}


def identifier_cleared(value, known_secrets):
    """Whether the shared trace screen leaves an identifier unchanged (review H2).

    Read as Home Assistant's own identifier (``IDENTITY_KEYS``, the default
    mode; correction batch 2), exactly as the record and response passes
    read it, so metadata, audit decisions, capture and readback agree.
    """

    result = sanitize_trace_detail({"automation_id": value}, known_secrets=known_secrets)
    return result.value == {"automation_id": value} and not trace_sanitization_partial(result)


def _caller():
    """The stored attribution; an unexpected shape is never persisted."""

    caller = current_caller_id()
    return caller if type(caller) is str and c.CALLER.fullmatch(caller) else "unattributed"


def header_matches(mode, header, conditions=False):
    """Whether a stopped run is one the watch's mode captures.

    ``conditions`` (HAMCP-546 PR C, include_condition_failures) adds
    failed_conditions runs to either mode; not-triggered runs never match.
    """

    if conditions and header.script_execution == "failed_conditions" and not header.not_triggered:
        return True
    if mode == "failures":
        return (header.script_execution in c.FAILURE_EXECUTIONS
                or header.error not in (None, ""))
    return header.script_execution != "failed_conditions" and not header.not_triggered


def is_failure(header):
    """HAMCP-750 (G17): a failure stop, an error field or a failed_conditions run."""

    return (header.script_execution in c.FAILURE_EXECUTIONS or header.error not in (None, "")
            or header.script_execution == "failed_conditions")


def record_signature(record, entry):
    """HAMCP-546 (C4): ``(branch signature, is failure)`` of one stored record.

    The signature is the summary's outcome, last step and every branch
    taken (``trace_path_summary.branch_signature``), as canonical bytes. A
    run is a failure when it stopped with a failure reason or carries an
    error (an error-only failure counts, design option e).
    """

    summary = trace_path_summary.summarize_record(
        record, snapshot_id=entry["snapshot_id"],
        captured_at=c.utc_text(entry["captured_at_ms"] / 1000),
        partial=entry["completeness"] == "partial")
    run = record.get("run") if isinstance(record, dict) and isinstance(record.get("run"), dict) else {}
    failure = (run.get("script_execution") in c.FAILURE_EXECUTIONS
               or run.get("error") not in (None, ""))
    return c.canonical(list(trace_path_summary.branch_signature(summary))), failure


def capture_order(entry):
    """HAMCP-546 (C4): oldest first, for eviction.

    Captures from one poll share a capture time; they keep the order the
    poll took them in (run start, then run ID), not the random snapshot ID.
    """

    started = parse_timestamp(entry["started_at"])
    return (entry["captured_at_ms"], started is None,
            started.timestamp() if started is not None else 0.0, entry["run_id"],
            entry["snapshot_id"])


def ring_size(record):
    """HAMCP-546 (D11 F1): ``(size, source)`` of the run ring a record's config states.

    The trace's ``config`` is the automation's own; ``trace: stored_traces``
    sets its ring and an absent key means Core's default of 5. A config this
    cannot read says nothing, so the default is assumed and said so.
    """

    trace = record.get("trace") if isinstance(record, dict) else None
    config = trace.get("config") if isinstance(trace, dict) else None
    if not isinstance(config, dict):
        return CORE_DEFAULT_STORED_TRACES, RING_ASSUMED
    options = config.get("trace")
    if options is None:
        return CORE_DEFAULT_STORED_TRACES, RING_FROM_CONFIG
    size = options.get("stored_traces") if isinstance(options, dict) else None
    if size is None and isinstance(options, dict):
        return CORE_DEFAULT_STORED_TRACES, RING_FROM_CONFIG
    if type(size) is int and size > 0:
        return size, RING_FROM_CONFIG
    return CORE_DEFAULT_STORED_TRACES, RING_ASSUMED


class Prepared:
    """One sanitized record ready to store, or the outcome that stopped it."""

    __slots__ = ("run_id", "outcome", "record", "raw", "entry")

    def __init__(self, run_id, outcome, record=None, raw=None, entry=None):
        self.run_id, self.outcome = run_id, outcome
        self.record, self.raw, self.entry = record, raw, entry


class TraceSnapshotService:
    def __init__(self, store_root, command, core_runtime, audit, *, known_secrets=(),
                 clock=time.time):
        self.store = TraceSnapshotStore(store_root)
        self.command = command
        self.core_runtime = core_runtime
        self.audit = audit
        self.known_secrets = tuple(secret for secret in known_secrets if secret)
        self.clock = clock
        # One store owner inside this process; flock covers other processes.
        self.lock = asyncio.Lock()
        self.secret = secrets.token_bytes(32)
        # Set by the poller: Core authority was unavailable at the last tick.
        self.paused = False
        # The watch polled first; advanced every authorized tick (review M2).
        self.rotation = 0
        # HAMCP-750 (C1b): watches that skipped a poll for want of Core
        # authority; polled first, and the poller's catch-up signal. Runtime only.
        self.behind = set()
        # Withheld automation ID digest -> the ID Core is read with, for this
        # process's watches and lapsed records only (review H2); never written.
        self.watch_sources = {}
        # HAMCP-296: the trace-watch health summary, refreshed by every store
        # transaction; health reads it without disk I/O or the store lock.
        self.summary = None
        # HAMCP-610: the optional advisory push (a notification manager),
        # attached at startup; ``None`` pushes nothing.
        self.notifier = None
        # HAMCP-503 TB-3: watch ID -> {"polls", "last_at_ms", "listed_at_ms"}
        # for polls whose Core run ring may have evicted runs since the
        # previous listing. In process only, never written: it resets on
        # restart, and the store's watch row format is unchanged.
        self.retention_gaps = {}
        # HAMCP-524 / HAMCP-389 (release 2.11.0 Lane C GO, 2026-11-27): watch
        # ID -> recent skipped polls ``((at_ms, reason), ...)``, the last skip
        # ``(at_ms, reason)`` and recent evictions ``((at_ms, count), ...)``.
        # Kept like ``retention_gaps``: in process only, never written, reset
        # on restart. Each value is an immutable tuple replaced whole on the
        # event loop, so a store worker reading it never sees it change.
        self.recent_skips = {}
        self.last_skips = {}
        self.recent_evictions = {}
        # HAMCP-389 (B6), kept the same way: watch ID -> recent
        # ``failures_protected`` refusals ``((at_ms, count), ...)``.
        self.recent_protections = {}
        # HAMCP-750 (C1a), kept the same way: watch ID -> runs read and not
        # stored because they reached no step under the path_filter
        # ``((at_ms, count), ...)``.
        self.recent_filtered = {}
        # HAMCP-546 (C4): snapshot ID -> ``record_signature`` of a watch
        # snapshot, set at capture and, after a restart, read again from the
        # record when an eviction first needs it. Used only inside store
        # transactions; never written.
        self.signatures = {}
        # HAMCP-546, kept like ``retention_gaps``: watch ID -> unreadable
        # records evicted first (C-2) and ``(ring size, source)`` from the
        # newest detail the watch fetched (D11 F1).
        self.unreadable_evictions = {}
        self.ring_sizes = {}
        # HAMCP-611 (R2): stored automation ID -> watch ID of the watches the
        # last index refresh held, ``None`` until the index was first
        # observed. In process only, replaced whole; read without I/O.
        self.watched_ids = None
        # HAMCP-546 (PR C, Q2), kept the same way: watch ID -> failed_conditions
        # runs not stored because the watch held their path.
        self.duplicate_blocked = {}
        # HAMCP-546 (design f2): ``(watch ID, term start)`` pairs whose
        # ``trace_watch_expiring`` row is written. Runtime only, so a restart
        # may repeat one row; used only inside store work.
        self.announced = frozenset()

    # ------------------------------------------------------------------
    # Authority, Core reads and record construction

    def _persisted(self, value):
        """The form of an identifier that is stored, audited and returned (review H2).

        An identifier the shared trace screen clears is kept; any other is
        replaced by ``withheld_`` and a digest keyed by this process's secret,
        so the raw value is never persisted and a stored digest cannot be
        tested against a guess. The digest is stable for the process's life.
        """

        if identifier_cleared(value, self.known_secrets):
            return value
        mac = hmac.new(self.secret, b"identifier:" + value.encode("utf-8", "surrogatepass"),
                       hashlib.sha256)
        return "withheld_" + mac.hexdigest()[:32]

    def _source(self, automation_id):
        """The ID Core is read with for a stored automation ID; ``None`` when lost."""

        if c.WITHHELD_ID.fullmatch(automation_id):
            return self.watch_sources.get(automation_id)
        return automation_id

    def authority(self):
        """The request's admitted Core generation and version, or refusal."""

        runtime = self.core_runtime
        if runtime is None:
            raise c.TraceSnapshotError("authority_unavailable")
        status = runtime.route_status(c.REQUIREMENTS)
        observation = runtime.current_observation
        telemetry = current_telemetry()
        if (status.get("available") is not True or observation is None or telemetry is None
                or telemetry.core_dispatch_authorizer is None
                or not telemetry.authorize_core_dispatch()):
            raise c.TraceSnapshotError("authority_unavailable")
        return status["generation"], observation.version

    async def list_runs(self, automation_id, *, command=None):
        try:
            return await fetch_normalized_trace_list(
                command or self.command, automation_id, known_secrets=self.known_secrets)
        except (EngineeringServerError, TypeError, ValueError):
            raise c.TraceSnapshotError("source_unavailable") from None

    async def read_detail(self, automation_id, run_id, *, command=None):
        """``(outcome, detail)``; the detail is raw and must be sanitized next."""

        try:
            detail = await (command or self.command)({
                "type": "trace/get", "domain": "automation",
                "item_id": automation_id, "run_id": run_id})
        except HomeAssistantApiError as exc:
            status = exc.details.get("status") if isinstance(exc.details, dict) else None
            return ("trace_not_retained" if status == 404 else "read_failed"), None
        except EngineeringServerError:
            return "source_unavailable", None
        if not isinstance(detail, dict):
            return "read_failed", None
        return "captured", detail

    def prepare(self, detail, *, automation_id, run_id, origin, watch_id, caller,
                request_id, authority, note, now):
        """Sanitize at capture, before storage (design note section 2.3)."""

        registry = ReferenceMarkerRegistry()
        first = sanitize_trace_detail(detail, known_secrets=self.known_secrets, registry=registry)
        del detail
        value = first.value
        if not isinstance(value, dict):
            return Prepared(run_id, "read_failed")
        if value.get("state") == "running":
            return Prepared(run_id, "run_in_progress")
        snapshot_id = secrets.token_hex(16)
        timestamp = value.get("timestamp") if isinstance(value.get("timestamp"), dict) else {}
        trace = value.get("trace")
        steps = [[path, entries] for path, entries in trace.items()] if isinstance(trace, dict) else []
        passes = [first]
        record = {
            "model": c.RECORD_MODEL,
            "snapshot_id": snapshot_id,
            "automation_id": automation_id,
            "run_id": run_id,
            "origin": origin,
            "watch_id": watch_id,
            "captured_at": c.utc_text(now),
            "captured_by": caller,
            "request_id": request_id,
            "core": {"version": authority[1], "generation": authority[0]},
            "note": note or None,
            "run": {
                **{key: value.get(key) for key in _RUN_TEXT},
                "started_at": timestamp.get("start"),
                "finished_at": timestamp.get("finish"),
                "error": value.get("error"),
                "trigger": value.get("trigger"),
                "not_triggered": value.get("not_triggered") is True,
            },
            "completeness": "partial" if trace_sanitization_partial(first) else "complete",
            "trace": {
                "config": value.get("config"),
                "blueprint_inputs": value.get("blueprint_inputs"),
                "context": value.get("context"),
                "steps": steps,
            },
        }
        # One strict pass over the complete record. A pass that changes
        # anything is tallied, the record is rebuilt from its output and
        # scanned again; only a pass that changes nothing is stored. (A value
        # under a credential-named key is re-counted on every pass even when
        # it is already the marker, so "changed" is judged by the value.)
        for _ in range(_RECORD_PASSES):
            result = sanitize_trace_detail(record, known_secrets=self.known_secrets,
                                           registry=registry)
            if result.value == record and not result.failed_closed:
                record = result.value
                break
            passes.append(result)
            record = result.value
            if not isinstance(record, dict) or record.get("snapshot_id") != snapshot_id:
                return Prepared(run_id, "read_failed")
            record["completeness"] = "partial"
        else:
            return Prepared(run_id, "read_failed")
        # Engineering's own counts and category names, added after the scan
        # (``_stored_evidence`` checks their shape on read).
        record["sanitization"] = _evidence_total(passes)
        try:
            raw = c.canonical(record)
        except (TypeError, ValueError, RecursionError):
            return Prepared(run_id, "read_failed")
        if len(raw) > c.SNAPSHOT_BYTES:
            return Prepared(run_id, "over_size_bound")
        run = record["run"]
        entry = {
            "snapshot_id": snapshot_id, "automation_id": automation_id, "run_id": run_id,
            "origin": origin, "watch_id": watch_id, "captured_at_ms": _ms(now),
            "captured_by": caller, "completeness": record["completeness"],
            "bytes": len(raw), "sha256": c.sha256(raw),
            "state": _short(run.get("state")), "script_execution": _short(run.get("script_execution")),
            "started_at": _short(run.get("started_at")),
        }
        return Prepared(run_id, "captured", record, raw, entry)

    # ------------------------------------------------------------------
    # Store transactions (run in a worker thread under ``self.lock``)

    def _sweep(self, index, now_ms):
        """Drop expired snapshots, quarantine stubs and watches; return what went.

        An aged quarantine stub is reported with the removed snapshots so the
        index is rewritten; its record file was deleted when it was damaged.
        """

        cutoff = now_ms - c.RETENTION_SECONDS * 1000
        removed = [e["snapshot_id"] for e in index["snapshots"] if e["captured_at_ms"] <= cutoff]
        expired = [w for w in index["watches"] if w["expires_at_ms"] <= now_ms]
        quarantine = index["quarantine"]
        aged = [q["snapshot_id"] for q in quarantine["entries"] if q["quarantined_at_ms"] <= cutoff]
        if removed:
            gone = set(removed)
            index["snapshots"] = [e for e in index["snapshots"] if e["snapshot_id"] not in gone]
        if aged:
            quarantine["entries"] = [q for q in quarantine["entries"]
                                     if q["quarantined_at_ms"] > cutoff]
        if expired:
            ended = {w["watch_id"] for w in expired}
            index["watches"] = [w for w in index["watches"] if w["watch_id"] not in ended]
        lifecycle = index["lifecycle"]
        for watch in expired:
            # A lapse while the server was down keeps its original expiry.
            self._record_lapse(index, watch, "expired", watch["expires_at_ms"])
        for watch in lifecycle.pop("recovered", []):
            self._record_lapse(index, watch, "store_recovery", now_ms)
        lapsed_cutoff = now_ms - c.LAPSED_RETENTION_SECONDS * 1000
        kept = [r for r in lifecycle["lapsed"] if r["expired_at_ms"] > lapsed_cutoff]
        if len(kept) != len(lifecycle["lapsed"]):
            lifecycle["lapsed"] = kept
            lifecycle["dirty"] = True
        self._refresh_summary(index, now_ms)
        return removed + aged, expired

    # ------------------------------------------------------------------
    # HAMCP-296 lifecycle: priority, renewal metadata and lapsed records

    @staticmethod
    def _meta(index, watch_id):
        return next((m for m in index["lifecycle"]["watch_meta"] if m["watch_id"] == watch_id),
                    {"watch_id": watch_id, "priority": "normal", "renewed_at_ms": None})

    @staticmethod
    def _set_meta(index, watch_id, *, priority=None, renewed_at_ms=None):
        """Keep a metadata row only when it says more than the defaults."""

        lifecycle = index["lifecycle"]
        current = TraceSnapshotService._meta(index, watch_id)
        row = {"watch_id": watch_id, "priority": priority or current["priority"],
               "renewed_at_ms": current["renewed_at_ms"] if renewed_at_ms is None else renewed_at_ms}
        rows = [m for m in lifecycle["watch_meta"] if m["watch_id"] != watch_id]
        if row["priority"] != "normal" or row["renewed_at_ms"] is not None:
            rows.append(row)
        if rows != lifecycle["watch_meta"]:
            lifecycle["watch_meta"] = rows
            lifecycle["dirty"] = True

    @staticmethod
    def _conditions(index, watch_id):
        """HAMCP-546 (PR C): whether the watch also captures failed_conditions runs."""

        return watch_id in index["lifecycle"].get(CONDITION_KEY, ())

    @staticmethod
    def _set_conditions(index, watch_id, flag):
        """Set the flag; a lapsed watch keeps it, so a reinstatement keeps it too."""

        lifecycle = index["lifecycle"]
        current = list(lifecycle.get(CONDITION_KEY, []))
        rows = sorted((set(current) - {watch_id}) | ({watch_id} if flag else set()))
        if rows != current:
            lifecycle[CONDITION_KEY] = rows
            lifecycle["dirty"] = True

    @staticmethod
    def _filter(index, watch_id):
        """HAMCP-750 (C1a): the watch's ``(path_filter, filter_failures)``, or ``None``."""

        for row in index["lifecycle"].get(FILTER_KEY, ()):
            if row["watch_id"] == watch_id:
                return list(row["path_filter"]), row["filter_failures"]
        return None

    @staticmethod
    def _set_filter(index, watch_id, path_filter, filter_failures):
        """Set or clear the filter; a lapsed watch keeps it, as it keeps the condition flag."""

        lifecycle = index["lifecycle"]
        current = list(lifecycle.get(FILTER_KEY, []))
        rows = [r for r in current if r["watch_id"] != watch_id]
        if path_filter is not None:
            rows.append({"watch_id": watch_id, "path_filter": list(path_filter),
                         "filter_failures": filter_failures})
        rows.sort(key=lambda r: r["watch_id"])
        if rows != current:
            lifecycle[FILTER_KEY] = rows
            lifecycle["dirty"] = True

    @classmethod
    def _filter_fields(cls, index, watch_id):
        found = cls._filter(index, watch_id)
        return {"path_filter": None if found is None else found[0],
                "filter_failures": False if found is None else found[1]}

    @classmethod
    def _record_lapse(cls, index, watch, reason, at_ms):
        """Record an ended watch once (idempotent by ``watch_id``); one per automation."""

        lifecycle = index["lifecycle"]
        priority = cls._meta(index, watch["watch_id"])["priority"]
        lifecycle["watch_meta"] = [m for m in lifecycle["watch_meta"]
                                   if m["watch_id"] != watch["watch_id"]]
        lifecycle["dirty"] = True
        if any(r["watch_id"] == watch["watch_id"] for r in lifecycle["lapsed"]):
            return
        records = [r for r in lifecycle["lapsed"] if r["automation_id"] != watch["automation_id"]]
        records.append({
            "watch_id": watch["watch_id"], "automation_id": watch["automation_id"],
            "mode": watch["mode"], "priority": priority, "created_at_ms": watch["created_at_ms"],
            "expired_at_ms": at_ms, "reason": reason, "captured_count": watch["captured_count"],
        })
        records.sort(key=lambda r: (r["expired_at_ms"], r["watch_id"]))
        overflow = len(records) - c.LAPSED_MAX
        if overflow > 0:
            records = records[overflow:]
            lifecycle["lapsed_dropped"] += overflow
        lifecycle["lapsed"] = records

    @staticmethod
    def _clear_lapse(index, automation_id):
        lifecycle = index["lifecycle"]
        kept = [r for r in lifecycle["lapsed"] if r["automation_id"] != automation_id]
        if len(kept) != len(lifecycle["lapsed"]):
            lifecycle["lapsed"] = kept
            lifecycle["dirty"] = True

    def _term_start(self, watch, index):
        renewed = self._meta(index, watch["watch_id"])["renewed_at_ms"]
        return max(watch["created_at_ms"], renewed or 0)

    def _window_ms(self, watch, index):
        """HAMCP-546 (C3): the warning window scales with the current term."""

        return c.warning_window_ms(watch["expires_at_ms"] - self._term_start(watch, index))

    def _expiring_soon(self, watch, index, now_ms):
        return watch["expires_at_ms"] - now_ms <= self._window_ms(watch, index)

    def _notice(self, index, now_ms):
        """HAMCP-546 (C6, design f1): the ``watch_notice``; ``None`` when nothing is due.

        Carried in the response data of list_trace_snapshots and the watch
        ``list`` action, in health, and (HAMCP-610) in the reply of the other
        trace-family tools through ``trace_notice``. Built from the index
        already loaded: no Core call and no store write.
        """

        soon = sorted((w for w in index["watches"] if self._expiring_soon(w, index, now_ms)),
                      key=lambda w: (w["expires_at_ms"], w["watch_id"]))
        lapsed = sorted(index["lifecycle"]["lapsed"],
                        key=lambda r: (r["expired_at_ms"], r["watch_id"]), reverse=True)
        if not soon and not lapsed:
            return None
        items = [{"automation_id": w["automation_id"], "status": "expiring",
                  "expires_at": c.utc_text(w["expires_at_ms"] / 1000),
                  "hours_left": round(max(0, w["expires_at_ms"] - now_ms) / 3_600_000, 1),
                  "window_hours": round(self._window_ms(w, index) / 3_600_000, 1)}
                 for w in soon]
        items += [{"automation_id": r["automation_id"], "status": "lapsed",
                   "reason": r["reason"], "expired_at": c.utc_text(r["expired_at_ms"] / 1000)}
                  for r in lapsed]
        return {
            "expiring_count": len(soon),
            "soonest_hours_left": items[0]["hours_left"] if soon else None,
            "lapsed_count": len(lapsed),
            "items": items[:c.NOTICE_ITEMS],
            "items_total": len(items),
            "renew_with": "set_automation_trace_watch(action=\"renew\")",
        }

    def _announce_expiring(self, index, now_ms):
        """HAMCP-546 (design f2): one ``trace_watch_expiring`` row per watch per term.

        Written after the transaction, best effort like ``trace_watch_expired``;
        a row that is not written is tried again on the next tick.
        """

        active = {(w["watch_id"], self._term_start(w, index)): w for w in index["watches"]}
        announced = {key for key in self.announced if key in active}
        for key, watch in sorted(active.items(), key=lambda pair: pair[0]):
            if key in announced or not self._expiring_soon(watch, index, now_ms):
                continue
            window_hours = round(self._window_ms(watch, index) / 3_600_000, 1)
            self._push("expiring", watch)
            if self._write_audit({
                "event": "trace_watch_expiring", "tool_name": "set_automation_trace_watch",
                "request_id": watch["request_id"], "result_status": "expiring",
                "caller_id": watch["caller_id"], "watch_id": watch["watch_id"],
                "automation_id": watch["automation_id"],
                "expires_at": c.utc_text(watch["expires_at_ms"] / 1000),
                "window_hours": window_hours,
            }, required=False):
                announced.add(key)
                log_event(LOGGER, logging.INFO, "trace_watch_expiring",
                          "A trace watch entered its warning window.",
                          context={"watch_id": watch["watch_id"], "window_hours": window_hours,
                                   "expires_at": c.utc_text(watch["expires_at_ms"] / 1000)})
        self.announced = frozenset(announced)

    def _lifecycle(self, index, now_ms):
        lifecycle = index["lifecycle"]
        expiries = [w["expires_at_ms"] for w in index["watches"]]
        return {
            "expiring_soon_count": sum(1 for w in index["watches"]
                                       if self._expiring_soon(w, index, now_ms)),
            "next_expiry_at": c.utc_text(min(expiries) / 1000) if expiries else None,
            "lapsed_count": len(lifecycle["lapsed"]),
            "lapsed_dropped": lifecycle["lapsed_dropped"],
            "warning_window_hours": c.EXPIRY_WARNING_HOURS,
            "lifecycle_store": "reset" if self.store.lifecycle_reset else "ok",
        }

    @classmethod
    def _public_lapsed(cls, index):
        held = {}
        for entry in index["snapshots"]:
            held[entry["watch_id"]] = held.get(entry["watch_id"], 0) + 1
        return [{
            "watch_id": r["watch_id"], "automation_id": r["automation_id"], "mode": r["mode"],
            "priority": r["priority"], "created_at": c.utc_text(r["created_at_ms"] / 1000),
            "expired_at": c.utc_text(r["expired_at_ms"] / 1000), "reason": r["reason"],
            "captured_count": r["captured_count"], "snapshots_held": held.get(r["watch_id"], 0),
            "include_condition_failures": r["watch_id"] in index["lifecycle"].get(CONDITION_KEY, ()),
            **cls._filter_fields(index, r["watch_id"]),
        } for r in sorted(index["lifecycle"]["lapsed"],
                          key=lambda r: (r["expired_at_ms"], r["watch_id"]), reverse=True)]

    def _refresh_summary(self, index, now_ms):
        """The in-memory health summary (design note 3.4); bounded lists only."""

        soon = sorted((w for w in index["watches"] if self._expiring_soon(w, index, now_ms)),
                      key=lambda w: (w["expires_at_ms"], w["watch_id"]))
        lapsed = sorted(index["lifecycle"]["lapsed"],
                        key=lambda r: (r["expired_at_ms"], r["watch_id"]), reverse=True)
        # HAMCP-389: watches that evicted at least their quota in the last
        # hour, most evictions first (counted when their commits returned).
        churning = sorted(((self._recent_evicted(w["watch_id"], now_ms), w)
                           for w in index["watches"]),
                          key=lambda pair: (-pair[0], pair[1]["watch_id"]))
        churning = [pair for pair in churning if pair[0] >= c.CHURN_EVICTIONS]
        stuck = [(self._recent_protected(w["watch_id"], now_ms), basis, w)
                 for w in sorted(index["watches"], key=lambda w: w["watch_id"])
                 for basis in (self._stuck_basis(w, index, now_ms),) if basis is not None]
        stuck.sort(key=lambda row: (-row[0], row[2]["watch_id"]))
        self.watched_ids = {w["automation_id"]: w["watch_id"] for w in index["watches"]}
        self.summary = {
            "status": "observed", "active": len(index["watches"]), "limit": c.MAX_WATCHES,
            **{key: value for key, value in self._lifecycle(index, now_ms).items()
               if key != "warning_window_hours"},
            "expiring_soon": [{"automation_id": w["automation_id"],
                               "at": c.utc_text(w["expires_at_ms"] / 1000)}
                              for w in soon[:c.HEALTH_LIST]],
            "lapsed": [{"automation_id": r["automation_id"], "reason": r["reason"],
                        "at": c.utc_text(r["expired_at_ms"] / 1000)}
                       for r in lapsed[:c.HEALTH_LIST]],
            "churning": [{"automation_id": w["automation_id"], "recent_evicted_count": count}
                         for count, w in churning[:c.HEALTH_LIST]],
            "churning_count": len(churning),
            "stuck": [{"automation_id": w["automation_id"], "recent_protected_count": count,
                       "stuck_basis": basis}
                      for count, basis, w in stuck[:c.HEALTH_LIST]],
            "stuck_count": len(stuck),
            "as_of": c.utc_text(now_ms / 1000),
        }
        notice = self._notice(index, now_ms)
        if notice is not None:
            self.summary["watch_notice"] = notice

    def watch_health(self):
        """The screened summary; no disk I/O, no store lock, no Core call."""

        summary = self.summary
        if summary is None:
            return {"status": "not_yet_observed"}
        return sanitize_trace_detail(summary, known_secrets=self.known_secrets).value

    def watch_state(self, automation_id):
        """HAMCP-611 (R2): whether an automation is watched, from memory only.

        No disk I/O, store lock or Core call. ``None`` before the watch list
        was first observed (the caller must not read that as unwatched).
        Otherwise ``watched`` and, for a watch, the run ring size its newest
        fetched detail states (``ring_size_source`` says whether that is the
        automation's config or Core's assumed default).
        """

        watched = self.watched_ids
        if watched is None or type(automation_id) is not str:
            return None
        watch_id = watched.get(self._persisted(automation_id))
        if watch_id is None:
            return {"watched": False}
        size, source = self.ring_sizes.get(watch_id, (CORE_DEFAULT_STORED_TRACES, RING_ASSUMED))
        return {"watched": True, "ring_size": size, "ring_size_source": source}

    @staticmethod
    def _dirty(index):
        return index["lifecycle"].get("dirty") is True

    def _save(self, index):
        self.store.write_index(index)
        index["lifecycle"]["dirty"] = False
        self._refresh_summary(index, _ms(self.clock()))

    @staticmethod
    def _quarantine(index, entry, damage, now_ms):
        """Replace a damaged entry by a content-free stub; the file goes in ``_tidy``."""

        index["snapshots"] = [e for e in index["snapshots"] if e["snapshot_id"] != entry["snapshot_id"]]
        quarantine = index["quarantine"]
        quarantine["entries"].append({
            "snapshot_id": entry["snapshot_id"], "automation_id": entry["automation_id"],
            "run_id": entry["run_id"], "quarantined_at_ms": now_ms, **damage})
        overflow = len(quarantine["entries"]) - c.QUARANTINE_MAX
        if overflow > 0:
            quarantine["entries"] = quarantine["entries"][overflow:]
            quarantine["dropped"] += overflow

    def _tidy(self, index, removed):
        """After the index commit: unlink removed, orphaned and pending files."""

        committed, pending = self.store.record_files()
        known = {e["snapshot_id"] for e in index["snapshots"]}
        for snapshot_id in set(removed) | (committed - known):
            self.store.remove_record(snapshot_id)
        for name in pending:
            self.store.remove_pending(name)

    def _tidy_audited(self, index, removed, expired):
        """``_tidy`` after a save that committed ``expired``; a raise still audits it.

        The lapse is already on disk, so a failing unlink must not lose its
        audit row and push (HAMCP-610 R1-2). The normal path audits once, at
        the caller, after this returns.
        """

        try:
            self._tidy(index, removed)
        except BaseException:
            self._audit_watch_expiry(expired)
            raise

    def _push(self, kind, watch):
        """HAMCP-610: ask the notifier for one fixed-text push; never raises."""

        notifier = self.notifier
        if notifier is None:
            return
        try:
            notifier.notify_trace_watch(kind, watch["watch_id"], watch["expires_at_ms"])
        except Exception:
            pass

    def trace_notice(self):
        """HAMCP-610 (N1): the bounded ``watch_notice`` for a trace-family reply.

        From the in-memory summary only: no Core call, no store write, no
        lock. ``None`` when nothing is due or the summary is not yet built;
        any failure also gives ``None``, so a read never fails on it.
        """

        try:
            summary = self.summary
            notice = summary.get("watch_notice") if isinstance(summary, dict) else None
            if notice is None:
                return None
            return sanitize_trace_detail(notice, known_secrets=self.known_secrets).value
        except Exception:
            return None

    def _audit_watch_expiry(self, expired):
        for watch in expired:
            self._push("expired", watch)
            self._write_audit({
                "event": "trace_watch_expired", "tool_name": "set_automation_trace_watch",
                "request_id": watch["request_id"], "result_status": "expired",
                "caller_id": watch["caller_id"], "watch_id": watch["watch_id"],
                "automation_id": watch["automation_id"],
                "captured_count": watch["captured_count"],
            }, required=False)

    def _write_audit(self, entry, *, required=True):
        audit = self.audit
        entry = {**entry, "audit_event_id": c.sha256(c.canonical(
            {"model": "trace-snapshot-audit-v1", "body": entry, "nonce": secrets.token_hex(16)}))}
        if audit is None or not audit.enabled:
            if required:
                raise c.TraceSnapshotError("audit_unavailable")
            return False
        try:
            written = audit.write(entry) is True
        except Exception:
            written = False
        if not written and required:
            raise c.TraceSnapshotError("audit_unavailable")
        return written

    def _maintain(self, now_ms):
        """Sweep, commit when something expired, tidy; return the index."""

        with self.store.transaction():
            index = self.store.load_index()
            removed, expired = self._sweep(index, now_ms)
            if removed or expired or self._dirty(index):
                self._save(index)
            self._tidy_audited(index, removed, expired)
        self._audit_watch_expiry(expired)
        self._announce_expiring(index, now_ms)
        return index

    def _held_signature(self, entry, pending=None):
        """A held snapshot's ``record_signature``, or ``None`` when its record is unreadable.

        ``pending`` holds the signatures of captures this commit has taken
        but not yet written; their record files do not exist yet, so they
        are never read. Read from the record on a cache miss (after a
        restart), inside the caller's transaction; an I/O failure raises
        ``StoreError`` and the commit fails closed.
        """

        if pending and entry["snapshot_id"] in pending:
            return pending[entry["snapshot_id"]]
        known = self.signatures.get(entry["snapshot_id"])
        if known is not None:
            return known
        record, damage = self.store.read_record(entry)
        if damage is not None:
            return None
        known = self.signatures[entry["snapshot_id"]] = record_signature(record, entry)
        return known

    def _victims(self, own, excess, new, mode, pending=None, blocked=False):
        """HAMCP-546 (C4): the snapshots one capture evicts, or ``None`` to refuse it.

        ``own`` is the watch's snapshots oldest first and ``new`` the
        capture's ``record_signature``. One at a time: an unreadable record
        first, then the oldest duplicate (a signature held more than once,
        counting the new capture; both classes, by capture time), then, in
        ``executed`` mode, the oldest non-failure. With only distinct
        failures left, a new failure evicts the oldest failure (Josh, C4:
        as 2.11.0 did, replacing the design's refusal) and anything else is
        refused as ``failures_protected`` (HAMCP-389, unchanged). In
        ``failures`` mode the oldest goes last, except for a ``blocked``
        capture (PR C: a condition-blocked run without an error, on a flagged
        watch), which follows the ``executed`` rule in either mode and so never evicts a
        distinct failure. ``pending`` is as for ``_held_signature``.
        Returns ``(victims, unreadable IDs)``.
        """

        remaining = list(own)
        known = {e["snapshot_id"]: self._held_signature(e, pending) for e in remaining}
        victims, unreadable = [], []
        while len(victims) < excess and remaining:
            broken = [e for e in remaining if known[e["snapshot_id"]] is None]
            if broken:
                pick = broken[0]
                unreadable.append(pick["snapshot_id"])
            else:
                counts = {new[0]: 1}
                for e in remaining:
                    signature = known[e["snapshot_id"]][0]
                    counts[signature] = counts.get(signature, 0) + 1
                duplicates = [e for e in remaining if counts[known[e["snapshot_id"]][0]] > 1]
                spare = [e for e in remaining if not known[e["snapshot_id"]][1]]
                if duplicates:
                    pick = duplicates[0]
                elif mode != "executed" and not blocked:
                    pick = remaining[0]
                elif spare:
                    pick = spare[0]
                elif new[1]:
                    pick = remaining[0]
                else:
                    return None
            remaining.remove(pick)
            victims.append(pick)
        return victims, unreadable

    def _commit(self, prepared, now_ms, *, watch_id=None, update_watch=None, audit=None,
                authorized=None):
        """Store ``prepared`` records in one transaction; return outcomes.

        A manual capture is refused at capacity (E1). A watch capture evicts
        only its own oldest snapshot past the watch quota (E2, 20 per watch);
        the global bounds (500 snapshots, 128 MiB) and the watch-origin
        reservation (400 snapshots, 100 MiB) still refuse, never evict. Where
        the entries live on disk (``index.json`` or the watch sidecar) is
        the store's concern (``store.write_index``); a failed write leaves
        the prior index and sidecar pair, so the watch's poll state is not
        advanced for records this commit then removes. ``update_watch(watch)`` applies poll state to
        the current watch row, which may have been replaced or removed since
        the poll began.

        ``authorized()`` is the Core authority the records were read under,
        checked again inside the store lock immediately before the first
        write (correction batch 2). When it no longer holds, nothing is
        written, not even the watch's poll state, and ``None`` is returned.
        """

        outcomes = {}
        stored, evicted, unreadable = [], [], []
        # Signatures of this commit's captures, by snapshot ID: a later
        # capture in the same poll must not read their unwritten records.
        pending = {}
        with self.store.transaction():
            index = self.store.load_index()
            removed, expired = self._sweep(index, now_ms)
            watch = None
            if watch_id is not None:
                watch = next((w for w in index["watches"] if w["watch_id"] == watch_id), None)
                if watch is None:
                    # Removed or expired while the poll ran: store nothing.
                    self._tidy_after(index, removed, expired)
                    return {item.run_id: "watch_removed" for item in prepared}, [], [], []
            runs = {(e["automation_id"], e["run_id"]) for e in index["snapshots"]}
            for item in prepared:
                if item.outcome != "captured":
                    outcomes[item.run_id] = item.outcome
                    continue
                entry = item.entry
                if (entry["automation_id"], entry["run_id"]) in runs:
                    outcomes[item.run_id] = "already_captured"
                    continue
                victims, broken = [], []
                if watch is not None:
                    signature = record_signature(item.record, entry)
                    own = sorted((e for e in index["snapshots"] if e["watch_id"] == watch_id),
                                 key=capture_order)
                    # HAMCP-546 (PR C): a blocked run is one only the flag
                    # stores, never a failure (an error field); an unflagged
                    # watch keeps today's rules exactly.
                    blocked = (entry["script_execution"] == "failed_conditions"
                               and not signature[1] and self._conditions(index, watch_id))
                    if blocked and any(
                            held is not None and held[0] == signature[0]
                            for held in (self._held_signature(e, pending) for e in own)):
                        # Q2: a blocked run whose path the watch already holds
                        # is not stored and evicts nothing.
                        outcomes[item.run_id] = "duplicate_condition_blocked"
                        continue
                    excess = max(0, len(own) - c.WATCH_QUOTA + 1)
                    if excess:
                        chosen = self._victims(own, excess, signature, watch["mode"], pending,
                                               blocked=blocked)
                        if chosen is None:
                            outcomes[item.run_id] = "failures_protected"
                            continue
                        victims, broken = chosen
                count = len(index["snapshots"]) - len(victims) + 1
                size = (sum(e["bytes"] for e in index["snapshots"])
                        - sum(e["bytes"] for e in victims) + entry["bytes"])
                if count > c.MAX_SNAPSHOTS or size > c.STORE_BYTES:
                    outcomes[item.run_id] = "store_full"
                    continue
                if watch is not None:
                    # HAMCP-296: watch captures stay inside their reservation,
                    # so they can never take the room kept for manual captures.
                    origin = [e for e in index["snapshots"] if e["origin"] == "trace_watch"]
                    if (len(origin) - len(victims) + 1 > c.WATCH_STORE_SNAPSHOTS
                            or sum(e["bytes"] for e in origin) - sum(e["bytes"] for e in victims)
                            + entry["bytes"] > c.WATCH_STORE_BYTES):
                        outcomes[item.run_id] = "store_full"
                        continue
                gone = {e["snapshot_id"] for e in victims}
                index["snapshots"] = [e for e in index["snapshots"] if e["snapshot_id"] not in gone]
                index["snapshots"].append(entry)
                if watch is not None:
                    pending[entry["snapshot_id"]] = signature
                runs.add((entry["automation_id"], entry["run_id"]))
                evicted.extend(sorted(gone))
                unreadable.extend(broken)
                stored.append(item)
                outcomes[item.run_id] = "captured"
            if watch is not None:
                watch["captured_count"] += len(stored)
                watch["evicted_count"] += len(evicted)
                if update_watch is not None:
                    update_watch(watch, outcomes)
            if authorized is not None and not authorized():
                # Retired while this commit waited for the lock: write nothing.
                return None
            if not stored and watch is None:
                if removed or expired or self._dirty(index):
                    self._save(index)
                self._tidy_audited(index, removed, expired)
                self._audit_watch_expiry(expired)
                return outcomes, [], [], []
            if audit is not None and (stored or evicted):
                # Written before the commit; a failed row stores nothing.
                # HAMCP-566: a capture that a later capture of this same
                # commit evicts is listed once, as evicted, never as kept.
                gone_now = set(evicted)
                kept = [item.entry["snapshot_id"] for item in stored
                        if item.entry["snapshot_id"] not in gone_now]
                self._write_audit(audit(kept, evicted, len(stored) - len(kept)))
            written = []
            try:
                for item in stored:
                    self.store.write_record(item.entry["snapshot_id"], item.raw)
                    written.append(item.entry["snapshot_id"])
                self._save(index)
            except StoreError:
                if not self.store.commit_unknown:
                    for snapshot_id in written:
                        try:
                            self.store.remove_record(snapshot_id)
                        except StoreError:
                            pass
                raise
            # Evicted and swept files go only after the index no longer names them.
            self._tidy_audited(index, [*removed, *evicted], expired)
            self.signatures.update(pending)
            held = {e["snapshot_id"] for e in index["snapshots"]}
            self.signatures = {k: v for k, v in self.signatures.items() if k in held}
        self._audit_watch_expiry(expired)
        return outcomes, [item.entry for item in stored], evicted, unreadable

    def _tidy_after(self, index, removed, expired):
        """Save and tidy a sweep on a path that then returns or refuses early.

        Those paths never reach the caller's own ``_audit_watch_expiry``, so a
        lapse saved here is audited and pushed here, once (HAMCP-610 R1-2).
        """

        if removed or expired or self._dirty(index):
            self._save(index)
        self._tidy_audited(index, removed, expired)
        self._audit_watch_expiry(expired)

    @staticmethod
    def _on_loop(check):
        """``check`` as a callable the store worker runs on the event loop.

        Core authority is the runtime's, which the loop owns; the worker
        thread asks the loop and waits. An unanswered or failed check is a
        refusal.
        """

        loop = asyncio.get_running_loop()
        context = contextvars.copy_context()

        def ask():
            answer = Future()

            def run():
                try:
                    answer.set_result(check() is True)
                except Exception:
                    answer.set_result(False)

            try:
                loop.call_soon_threadsafe(run, context=context)
                return answer.result(timeout=_GUARD_SECONDS)
            except (RuntimeError, FutureTimeout):
                return False

        return ask

    def _authority_holds(self, authority):
        """A request's authority is still the exact ``authority`` it captured under."""

        try:
            return self.authority() == authority
        except c.TraceSnapshotError:
            return False

    async def _run(self, function, *args, **kwargs):
        async with self.lock:
            # A started local transaction is never abandoned: a cancelled
            # caller (a timed-out tick) waits for it to finish before the lock
            # is released, so the next caller does not meet a held file lock.
            work = asyncio.ensure_future(asyncio.to_thread(function, *args, **kwargs))
            try:
                return await asyncio.shield(work)
            except asyncio.CancelledError:
                await asyncio.wait({work})
                if not work.cancelled():
                    work.exception()
                raise
            except StoreError as exc:
                raise c.TraceSnapshotError(exc.reason) from None

    # ------------------------------------------------------------------
    # Tools

    async def capture(self, *, automation_id, run_id="", include_condition_failures=False, note=""):
        c.validate_capture({"automation_id": automation_id, "run_id": run_id,
                            "include_condition_failures": include_condition_failures, "note": note})
        caller, request_id = _caller(), current_request_id()
        stored_id = self._persisted(automation_id)
        authority = self.authority()
        listing = await self.list_runs(automation_id)
        excluded = {"not_triggered": 0, "failed_conditions": 0}
        omitted = 0
        if run_id:
            selected = [run_id]
        else:
            eligible = []
            for header in listing.headers:
                if header.not_triggered:
                    excluded["not_triggered"] += 1
                elif header.script_execution == "failed_conditions" and not include_condition_failures:
                    excluded["failed_conditions"] += 1
                else:
                    eligible.append(header.run_id)
            selected, omitted = eligible[:c.MAX_CAPTURES], max(0, len(eligible) - c.MAX_CAPTURES)
        states = {header.run_id: header.state for header in listing.headers}
        prepared = []
        now = self.clock()
        for selected_id in selected:
            # Listed run IDs already passed the HAMCP-191 screen; the stored
            # and returned form is screened again (review H2).
            if not c.RUN_ID.fullmatch(selected_id):
                prepared.append(Prepared(self._persisted(selected_id), "read_failed"))
                continue
            stored_run = self._persisted(selected_id)
            if states.get(selected_id) == "running":
                prepared.append(Prepared(stored_run, "run_in_progress"))
                continue
            if self.authority() != authority:
                raise c.TraceSnapshotError("authority_drift")
            outcome, detail = await self.read_detail(automation_id, selected_id)
            if outcome != "captured":
                prepared.append(Prepared(stored_run, "read_failed" if outcome == "source_unavailable" else outcome))
                continue
            prepared.append(await asyncio.to_thread(
                self.prepare, detail, automation_id=stored_id, run_id=stored_run,
                origin="manual", watch_id=None, caller=caller, request_id=request_id,
                authority=authority, note=note, now=now))
            del detail
        if self.authority() != authority:
            raise c.TraceSnapshotError("authority_drift")
        committed = await self._run(self._commit, prepared, _ms(now), authorized=self._on_loop(
            lambda: self._authority_holds(authority)))
        if committed is None:
            raise c.TraceSnapshotError("authority_drift")
        outcomes, stored, _, _ = committed
        runs = [{"run_id": item.run_id, "outcome": outcomes[item.run_id],
                 **({"snapshot_id": item.entry["snapshot_id"], "completeness": item.entry["completeness"],
                     "bytes": item.entry["bytes"]} if outcomes[item.run_id] == "captured" else {})}
                for item in prepared]
        index = await self._run(self.store.load_index)
        result = {
            "automation_id": stored_id,
            "requested_run_id": self._persisted(run_id) if run_id else None,
            "runs": runs,
            "selection": {
                "retained_runs_listed": len(listing.headers),
                "excluded": excluded,
                "omitted_by_capture_bound": omitted,
                "capture_bound": c.MAX_CAPTURES,
                "source_truncated": listing.source_truncated,
            },
            "core": {"version": authority[1], "generation": authority[0]},
            "store": self._usage(index),
        }
        if "store_full" in outcomes.values():
            oldest = min((e["captured_at_ms"] for e in index["snapshots"]), default=None)
            result["store"]["oldest_snapshot_age_seconds"] = (
                None if oldest is None else max(0, int(now - oldest / 1000)))
        captured = [item for item in runs if item["outcome"] == "captured"]
        held = sum(1 for item in runs if item["outcome"] in {"captured", "already_captured"})
        partial = (not selected or held != len(selected) or omitted
                   or any(item["completeness"] == "partial" for item in captured)
                   or listing.source_truncated or listing.sanitization_failed_closed)
        return self._exit(result, partial, audit={
            "automation_id": stored_id,
            "snapshot_ids": [item["snapshot_id"] for item in captured],
            "outcomes": sorted({item["outcome"] for item in runs})})

    def _usage(self, index):
        return {
            "snapshots": len(index["snapshots"]),
            "bytes": sum(e["bytes"] for e in index["snapshots"]),
            "watches": len(index["watches"]),
            "quarantined": len(index["quarantine"]["entries"]),
            "quarantine_dropped": index["quarantine"]["dropped"],
            "limits": {"snapshots": c.MAX_SNAPSHOTS, "bytes": c.STORE_BYTES,
                       "snapshot_bytes": c.SNAPSHOT_BYTES, "retention_days": c.RETENTION_SECONDS // 86400,
                       "watches": c.MAX_WATCHES, "watch_quota": c.WATCH_QUOTA,
                       "watch_snapshots": c.WATCH_STORE_SNAPSHOTS,
                       "watch_bytes": c.WATCH_STORE_BYTES,
                       "quarantine": c.QUARANTINE_MAX},
        }

    def _exit(self, value, partial, *, audit=None, evidence=_NO_EVIDENCE):
        """One strict exit for every response (R1).

        Nothing is added after it but a read's ``capture_sanitization``
        (``evidence``), which only ``_stored_evidence``'s closed shape passes.
        """

        result = sanitize_trace_detail(value, known_secrets=self.known_secrets)
        partial = bool(partial or trace_sanitization_partial(result))
        if evidence is not _NO_EVIDENCE:
            checked = _stored_evidence(evidence, self.known_secrets)
            partial = partial or checked is None
            result = replace(result, value={**result.value, "capture_sanitization": checked})
        telemetry = current_telemetry()
        if telemetry is not None:
            telemetry.completeness = "partial" if partial else "complete"
            telemetry.result_status = "partial" if partial else "success"
            if audit:
                telemetry.audit_context.update(audit)
        return result.value, partial

    @staticmethod
    def _public_entry(entry):
        return {
            **{key: entry[key] for key in ("snapshot_id", "automation_id", "run_id", "origin", "watch_id",
                                           "captured_by", "completeness", "bytes", "state",
                                           "script_execution", "started_at")},
            "captured_at": c.utc_text(entry["captured_at_ms"] / 1000),
            "expires_at": c.utc_text(entry["captured_at_ms"] / 1000 + c.RETENTION_SECONDS),
        }

    def _mac(self, value, caller):
        return hmac.new(self.secret, (value + ":" + caller).encode(), hashlib.sha256).hexdigest()

    async def list(self, *, automation_id="", limit=20, cursor="", include_path=False):
        c.validate_list({"automation_id": automation_id, "limit": limit, "cursor": cursor,
                         "include_path": include_path})
        if include_path:
            # HAMCP-446 (C-5): each row costs a record read, so the page is smaller.
            limit = min(limit, c.PATH_LIST_LIMIT)
        caller = current_caller_id()
        after = None
        if cursor:
            captured_ms, snapshot_id, mac = cursor.split(":")
            expected = self._mac(f"list:{captured_ms}:{snapshot_id}:{automation_id}", caller)
            if not hmac.compare_digest(mac, expected):
                raise c.TraceSnapshotError("invalid_cursor")
            after = (int(captured_ms), snapshot_id)
        now_ms = _ms(self.clock())
        index = await self._run(self._maintain, now_ms)
        notice = self._notice(index, now_ms)
        stored_id = self._persisted(automation_id) if automation_id else ""
        entries = sorted((e for e in index["snapshots"]
                          if not stored_id or e["automation_id"] == stored_id),
                         key=lambda e: (e["captured_at_ms"], e["snapshot_id"]), reverse=True)
        if after is not None:
            entries = [e for e in entries if (e["captured_at_ms"], e["snapshot_id"]) < after]
        page, more = entries[:limit], len(entries) > limit
        rows = [self._public_entry(e) for e in page]
        if include_path:
            paths = await self._run(self._paths, page)
            rows = [{**row, **path} for row, path in zip(rows, paths)]
        while True:
            next_cursor = None
            if more:
                last = page[len(rows) - 1]
                key = f"{last['captured_at_ms']}:{last['snapshot_id']}"
                next_cursor = key + ":" + self._mac(f"list:{key}:{automation_id}", caller)
            result = {
                "snapshots": rows,
                "next_cursor": next_cursor,
                "store": self._usage(index),
            }
            if notice is not None:
                result["watch_notice"] = notice
            # HAMCP-446 (C-5): a path page is trimmed from its end to the page
            # bound; the cursor continues after the last row kept.
            if not include_path or len(rows) <= 1 or len(c.canonical(result)) <= c.PAGE_BYTES:
                break
            rows = rows[:-1]
            more = True
        return self._exit(result, False, audit={"returned_snapshots": len(rows),
                                                "continuation": bool(cursor),
                                                "include_path": bool(include_path)})

    def _paths(self, entries):
        """Each entry's path digest from its own record, read and digest-checked."""

        paths = []
        with self.store.transaction():
            for entry in entries:
                record, damage = self.store.read_record(entry)
                if damage is not None:
                    # The damaged bytes are never parsed; only the fixed reason.
                    paths.append({"path": None, "path_unavailable": damage["reason"]})
                    continue
                summary = trace_path_summary.summarize_record(
                    record, snapshot_id=entry["snapshot_id"],
                    captured_at=c.utc_text(entry["captured_at_ms"] / 1000),
                    partial=entry["completeness"] == "partial")
                paths.append({"path": trace_path_summary.path_digest(summary)})
        return paths

    @staticmethod
    def _units(record):
        trace = record.get("trace") if isinstance(record.get("trace"), dict) else {}
        units = [{"kind": kind, "value": trace.get(kind)}
                 for kind in ("config", "blueprint_inputs", "context")]
        for path, entries in trace.get("steps") or []:
            for position, element in enumerate(entries if isinstance(entries, list) else [entries]):
                units.append({"kind": "step", "path": path, "index": position, "value": element})
        return units

    @staticmethod
    def _pages(units):
        """Deterministic greedy pages; an oversized unit is named, not sent."""

        pages, current, used = [], [], 0
        for unit in units:
            size = len(c.canonical(unit)) + 1
            if size > c.PAGE_BYTES:
                current.append({"kind": unit["kind"], "path": unit.get("path"),
                                "index": unit.get("index"), "omitted_bytes": size})
                continue
            if current and used + size > c.PAGE_BYTES:
                pages.append(current)
                current, used = [], 0
            current.append(unit)
            used += size
        pages.append(current)
        return pages

    def _read(self, snapshot_id, now_ms):
        with self.store.transaction():
            index = self.store.load_index()
            removed, expired = self._sweep(index, now_ms)
            entry = next((e for e in index["snapshots"] if e["snapshot_id"] == snapshot_id), None)
            record, damage = self.store.read_record(entry) if entry is not None else (None, None)
            damaged = damage is not None
            if damaged:
                self._quarantine(index, entry, damage, now_ms)
            if removed or expired or damaged or self._dirty(index):
                self._save(index)
            # A damaged file is unlinked only after the index no longer names it.
            self._tidy_audited(index, removed, expired)
        self._audit_watch_expiry(expired)
        if entry is None:
            raise c.TraceSnapshotError("snapshot_not_found")
        if damaged:
            raise c.TraceSnapshotError("store_invalid")
        return entry, record

    async def get(self, *, snapshot_id, cursor="", view=trace_path_summary.DEFAULT_VIEW):
        c.validate_get({"snapshot_id": snapshot_id, "cursor": cursor, "view": view})
        caller = current_caller_id()
        entry, record = await self._run(self._read, snapshot_id, _ms(self.clock()))
        if view == "summary":
            return await self._get_summary(snapshot_id, cursor, caller, entry, record)
        page_index = 0
        if cursor:
            cursor_id, raw_page, mac = cursor.split(":")
            page_index = int(raw_page)
            expected = self._mac(f"get:{cursor_id}:{page_index}:{entry['sha256']}", caller)
            if cursor_id != snapshot_id or page_index == 0 or not hmac.compare_digest(mac, expected):
                raise c.TraceSnapshotError("invalid_cursor")
        pages = await asyncio.to_thread(self._pages, self._units(record))
        if page_index >= len(pages):
            raise c.TraceSnapshotError("invalid_cursor")
        units = [unit for unit in pages[page_index] if "omitted_bytes" not in unit]
        omitted = [unit for unit in pages[page_index] if "omitted_bytes" in unit]
        following = page_index + 1
        next_cursor = None
        if following < len(pages):
            next_cursor = f"{snapshot_id}:{following}:" + self._mac(
                f"get:{snapshot_id}:{following}:{entry['sha256']}", caller)
        result = {
            "snapshot": self._public_entry(entry),
            "run": record.get("run"),
            "core": record.get("core"),
            "note": record.get("note"),
            "page": {"index": page_index, "count": len(pages), "next_cursor": next_cursor,
                     "omitted_units": omitted, "page_bytes_bound": c.PAGE_BYTES},
            "units": units,
        }
        partial = entry["completeness"] == "partial" or bool(omitted)
        return self._exit(result, partial, audit={"snapshot_id": snapshot_id, "page": page_index},
                          evidence=record.get("sanitization"))

    async def _get_summary(self, snapshot_id, cursor, caller, entry, record):
        """HAMCP-446 (C-4): the path summary of a held record, paged.

        The cursor keeps the full view's text form, but its MAC covers
        ``get:summary:``, so a cursor of one view never opens the other.
        """

        page_index = 0
        if cursor:
            cursor_id, raw_page, mac = cursor.split(":")
            page_index = int(raw_page)
            expected = self._mac(f"get:summary:{cursor_id}:{page_index}:{entry['sha256']}", caller)
            if cursor_id != snapshot_id or page_index == 0 or not hmac.compare_digest(mac, expected):
                raise c.TraceSnapshotError("invalid_cursor")
        public = self._public_entry(entry)
        partial = entry["completeness"] == "partial"
        summary = await asyncio.to_thread(
            trace_path_summary.summarize_record, record, snapshot_id=snapshot_id,
            captured_at=public["captured_at"], partial=partial)

        def cursor_for(index):
            return f"{snapshot_id}:{index}:" + self._mac(
                f"get:summary:{snapshot_id}:{index}:{entry['sha256']}", caller)

        chosen = await asyncio.to_thread(
            trace_path_summary.page, summary, page_index,
            reserve=len(cursor_for(9999)), cursor_for=cursor_for)
        if chosen is None:
            raise c.TraceSnapshotError("invalid_cursor")
        result = {"snapshot": public, "core": record.get("core"), "note": record.get("note"), **chosen}
        return self._exit(result, partial, audit={"snapshot_id": snapshot_id, "page": page_index,
                                                  "view": "summary"},
                          evidence=record.get("sanitization"))

    # ------------------------------------------------------------------
    # Watch list (no plan or approval; audited and bounded)

    def _public_watch(self, watch, index, now_ms):
        own = [e["captured_at_ms"] for e in index["snapshots"] if e["watch_id"] == watch["watch_id"]]
        held = len(own)
        gap = self.retention_gaps.get(watch["watch_id"], _NO_RETENTION_GAP)
        ring = self.ring_sizes.get(watch["watch_id"], (CORE_DEFAULT_STORED_TRACES, RING_ASSUMED))
        status = ("paused_core_unavailable" if self.paused and watch["baseline_done"] else
                  "watching" if watch["baseline_done"] else "awaiting_first_poll")
        meta = self._meta(index, watch["watch_id"])
        return {
            "watch_id": watch["watch_id"], "automation_id": watch["automation_id"],
            "mode": watch["mode"], "priority": meta["priority"],
            "include_condition_failures": self._conditions(index, watch["watch_id"]),
            **self._filter_fields(index, watch["watch_id"]),
            "created_by": watch["caller_id"],
            "created_at": c.utc_text(watch["created_at_ms"] / 1000),
            "expires_at": c.utc_text(watch["expires_at_ms"] / 1000),
            "expires_in_seconds": max(0, (watch["expires_at_ms"] - now_ms) // 1000),
            "expiring_soon": self._expiring_soon(watch, index, now_ms),
            "renewed_at": (None if meta["renewed_at_ms"] is None
                           else c.utc_text(meta["renewed_at_ms"] / 1000)),
            "status": status, "snapshots_held": held, "snapshot_quota": c.WATCH_QUOTA,
            # HAMCP-389: how old the held snapshots are, from the index.
            "oldest_held_at": c.utc_text(min(own) / 1000) if own else None,
            "captured_count": watch["captured_count"], "evicted_count": watch["evicted_count"],
            "skipped_polls": watch["skipped_polls"], "uncaptured_runs": watch["uncaptured_runs"],
            "last_poll_at": (None if watch["last_poll_at_ms"] is None
                             else c.utc_text(watch["last_poll_at_ms"] / 1000)),
            "retention_gap_polls": gap["polls"],
            "last_retention_gap_at": (None if gap["last_at_ms"] is None
                                      else c.utc_text(gap["last_at_ms"] / 1000)),
            "ring_size": ring[0], "ring_size_source": ring[1],
            "unreadable_evicted_count": self.unreadable_evictions.get(watch["watch_id"], 0),
            "duplicate_condition_blocked_count": self.duplicate_blocked.get(watch["watch_id"], 0),
            "warning_window_hours": round(self._window_ms(watch, index) / 3_600_000, 1),
            **self._recent_fields(watch["watch_id"], now_ms),
            **self._stuck_fields(watch, index, now_ms),
        }

    def _recent_fields(self, watch_id, now_ms):
        """HAMCP-524 / HAMCP-389 runtime-only fields of one public watch row."""

        floor = now_ms - c.RECENT_SECONDS * 1000
        skips = [reason for at_ms, reason in self.recent_skips.get(watch_id, ()) if at_ms > floor]
        last = self.last_skips.get(watch_id)
        evicted = self._recent_evicted(watch_id, now_ms)
        return {
            "recent_skipped_polls": len(skips),
            "recent_skip_reasons": {reason: skips.count(reason) for reason in c.SKIP_REASONS},
            "last_skipped_at": None if last is None else c.utc_text(last[0] / 1000),
            "last_skip_reason": None if last is None else last[1],
            "recent_evicted_count": evicted,
            "churning": evicted >= c.CHURN_EVICTIONS,
            "recent_protected_count": self._recent_protected(watch_id, now_ms),
            "filtered_out_count": self._recent_filtered(watch_id, now_ms),
        }

    def _recent_evicted(self, watch_id, now_ms):
        floor = now_ms - c.RECENT_SECONDS * 1000
        return sum(count for at_ms, count in self.recent_evictions.get(watch_id, ())
                   if at_ms > floor)

    def _recent_filtered(self, watch_id, now_ms):
        floor = now_ms - c.RECENT_SECONDS * 1000
        return sum(count for at_ms, count in self.recent_filtered.get(watch_id, ())
                   if at_ms > floor)

    def _recent_protected(self, watch_id, now_ms):
        floor = now_ms - c.RECENT_SECONDS * 1000
        return sum(count for at_ms, count in self.recent_protections.get(watch_id, ())
                   if at_ms > floor)

    def _stuck_fields(self, watch, index, now_ms):
        basis = self._stuck_basis(watch, index, now_ms)
        return {"stuck": basis is not None, "stuck_basis": basis}

    def _stuck_basis(self, watch, index, now_ms):
        """Why a watch is stuck, or ``None`` (HAMCP-389 B6; HAMCP-595).

        ``observed_refusal``: at quota and refused a run as
        ``failures_protected`` in the last hour (runtime only, so it ends at
        a restart). ``quota_full_unevictable``: otherwise, the held
        snapshots read from the persisted index leave nothing the next novel
        run it would store could evict, so that run would be refused. Never
        stored.
        """

        own = sorted((e for e in index["snapshots"] if e["watch_id"] == watch["watch_id"]),
                     key=capture_order)
        if len(own) < c.WATCH_QUOTA:
            return None
        if self._recent_protected(watch["watch_id"], now_ms) > 0:
            return "observed_refusal"
        if self._unevictable(watch, own, index):
            return "quota_full_unevictable"
        return None

    def _unevictable(self, watch, own, index):
        """HAMCP-595: whether ``_victims`` would refuse the watch's next novel run.

        The run asked about is the one a refusal can hit: a non-failure with
        a path the watch does not hold (on a ``failures`` watch, only a
        condition-blocked run the flag stores; a ``failures`` watch without
        the flag evicts its oldest for every run it stores). Held signatures
        come from the cache, or from the records on a miss (after a
        restart); an unreadable record is evictable. A store failure while
        reading answers ``False``: no basis is claimed that was not read.
        """

        flagged = self._conditions(index, watch["watch_id"])
        if watch["mode"] != "executed" and not flagged:
            return False
        try:
            chosen = self._victims(own, len(own) - c.WATCH_QUOTA + 1, (_NOVEL, False),
                                   watch["mode"], blocked=watch["mode"] != "executed")
        except StoreError:
            return False
        return chosen is None

    @staticmethod
    def _recent_add(events, event):
        """``events`` plus ``event``, inside the window and the event bound."""

        floor = event[0] - c.RECENT_SECONDS * 1000
        return tuple(e for e in events if e[0] > floor)[-(c.RECENT_EVENTS - 1):] + (event,)

    def _note_skips(self, watch_ids, reason, at_ms):
        """Count skipped polls in the runtime-only recent view (on the loop)."""

        if reason not in c.SKIP_REASONS:
            raise ValueError("unknown skip reason")
        for watch_id in watch_ids:
            self.recent_skips[watch_id] = self._recent_add(
                self.recent_skips.get(watch_id, ()), (at_ms, reason))
            self.last_skips[watch_id] = (at_ms, reason)

    def _note_evictions(self, watch_id, count, at_ms):
        if count:
            self.recent_evictions[watch_id] = self._recent_add(
                self.recent_evictions.get(watch_id, ()), (at_ms, count))

    def _note_protections(self, watch_id, count, at_ms):
        if count:
            self.recent_protections[watch_id] = self._recent_add(
                self.recent_protections.get(watch_id, ()), (at_ms, count))

    def _note_filtered(self, watch_id, count, at_ms):
        if count:
            self.recent_filtered[watch_id] = self._recent_add(
                self.recent_filtered.get(watch_id, ()), (at_ms, count))

    def _keep_recent(self, keep):
        """Drop the runtime-only counts of watches not in ``keep`` (on the loop)."""

        self.retention_gaps = {k: v for k, v in self.retention_gaps.items() if k in keep}
        self.recent_skips = {k: v for k, v in self.recent_skips.items() if k in keep}
        self.last_skips = {k: v for k, v in self.last_skips.items() if k in keep}
        self.recent_evictions = {k: v for k, v in self.recent_evictions.items() if k in keep}
        self.recent_protections = {k: v for k, v in self.recent_protections.items() if k in keep}
        self.recent_filtered = {k: v for k, v in self.recent_filtered.items() if k in keep}
        self.unreadable_evictions = {k: v for k, v in self.unreadable_evictions.items() if k in keep}
        self.ring_sizes = {k: v for k, v in self.ring_sizes.items() if k in keep}
        self.duplicate_blocked = {k: v for k, v in self.duplicate_blocked.items() if k in keep}

    def _watch_list(self, index, now_ms):
        return [self._public_watch(w, index, now_ms)
                for w in sorted(index["watches"], key=lambda w: (w["created_at_ms"], w["watch_id"]))]

    def _refusal(self, reason, index, now_ms):
        return c.TraceSnapshotError(reason, watches=self._watch_list(index, now_ms),
                                    lifecycle={**self._lifecycle(index, now_ms),
                                               "lapsed": self._public_lapsed(index)})

    def _audit_failed(self, now_ms):
        """``audit_unavailable`` with the list as stored (nothing was committed)."""

        try:
            index = self.store.load_index()
        except StoreError:
            return c.TraceSnapshotError("audit_unavailable")
        return self._refusal("audit_unavailable", index, now_ms)

    @staticmethod
    def _new_watch(watch_id, automation_id, mode, now_ms, hours, caller, request_id):
        return {
            "watch_id": watch_id, "automation_id": automation_id,
            "mode": mode, "created_at_ms": now_ms,
            "expires_at_ms": now_ms + hours * 3_600_000, "caller_id": caller,
            "request_id": request_id, "seen_run_ids": [], "baseline_done": False,
            "skipped_polls": 0, "uncaptured_runs": 0, "captured_count": 0,
            "evicted_count": 0, "last_poll_at_ms": None,
        }

    def _change_audit(self, status, watch, caller, request_id, **extra):
        return {
            "event": "trace_watch_change", "tool_name": "set_automation_trace_watch",
            "request_id": request_id, "result_status": status, "caller_id": caller,
            "watch_id": watch["watch_id"], "automation_id": watch["automation_id"],
            "mode": watch["mode"], "expires_at": c.utc_text(watch["expires_at_ms"] / 1000),
            **extra,
        }

    def _change_watch(self, action, automation_id, mode, hours, caller, request_id, now,
                      priority=None, displace=False, conditions=False, drop=False,
                      path_filter=None, filter_failures=False, older_than_hours=None):
        now_ms = _ms(now)
        with self.store.transaction():
            index = self.store.load_index()
            removed, expired = self._sweep(index, now_ms)
            existing = next((w for w in index["watches"] if w["automation_id"] == automation_id), None)
            changed, displaced, rows, dropped = None, None, [], []
            if action == "add":
                if existing is not None:
                    existing["mode"] = mode
                    existing["expires_at_ms"] = now_ms + hours * 3_600_000
                    changed = existing
                else:
                    if len(index["watches"]) >= c.MAX_WATCHES:
                        normal = [w for w in index["watches"]
                                  if self._meta(index, w["watch_id"])["priority"] == "normal"]
                        if not displace or not normal:
                            # A high watch is never displaced; nothing moves without
                            # an explicit displace (Josh, 2026-11-07, Q1).
                            self._tidy_after(index, removed, expired)
                            raise self._refusal("watch_limit", index, now_ms)
                        displaced = min(normal, key=lambda w: (w["expires_at_ms"], w["created_at_ms"],
                                                               w["watch_id"]))
                        index["watches"] = [w for w in index["watches"] if w is not displaced]
                        self._record_lapse(index, displaced, "displaced", now_ms)
                    changed = self._new_watch(secrets.token_hex(16), automation_id, mode, now_ms,
                                              hours, caller, request_id)
                    index["watches"].append(changed)
                # A replacing add starts a new term, as a renewal does.
                self._set_meta(index, changed["watch_id"], priority=priority,
                               renewed_at_ms=now_ms if existing is not None else None)
                # HAMCP-546 (PR C): a replacing add sets the flag, as it sets the mode.
                self._set_conditions(index, changed["watch_id"], conditions)
                # HAMCP-750 (C1a): and sets or clears the filter.
                self._set_filter(index, changed["watch_id"], path_filter, filter_failures)
                self._clear_lapse(index, automation_id)
                if displaced is not None:
                    rows.append(self._change_audit(
                        "displace", displaced, caller, request_id,
                        displaced_by_watch_id=changed["watch_id"]))
                rows.append(self._change_audit(
                    "add", changed, caller, request_id, replaced=existing is not None,
                    priority=self._meta(index, changed["watch_id"])["priority"],
                    include_condition_failures=conditions, path_filter=path_filter,
                    filter_failures=filter_failures))
            elif action == "clear":
                if existing is None:
                    self._tidy_after(index, removed, expired)
                    raise self._refusal("watch_not_found", index, now_ms)
                changed = existing
                # HAMCP-750 (Josh, D50): only this watch's own Engineering-local
                # snapshots older than the cutoff, oldest first, at most the
                # quota per call. The watch row, its counters, priority,
                # filter and seen runs stay as they are.
                cutoff = (None if older_than_hours is None
                          else now_ms - older_than_hours * 3_600_000)
                own = sorted((e for e in index["snapshots"]
                              if e["origin"] == "trace_watch"
                              and e["watch_id"] == existing["watch_id"]
                              and (cutoff is None or e["captured_at_ms"] < cutoff)),
                             key=capture_order)
                dropped = sorted(e["snapshot_id"] for e in own[:c.WATCH_QUOTA])
                gone = set(dropped)
                index["snapshots"] = [e for e in index["snapshots"] if e["snapshot_id"] not in gone]
                rows.append(self._change_audit("clear", changed, caller, request_id,
                                               older_than_hours=older_than_hours,
                                               cleared_snapshot_ids=dropped))
            elif action == "remove":
                if existing is None:
                    self._tidy_after(index, removed, expired)
                    raise self._refusal("watch_not_found", index, now_ms)
                index["watches"] = [w for w in index["watches"] if w is not existing]
                changed = existing
                if drop:
                    # HAMCP-389 (Josh, B6): only this watch's own Engineering-local
                    # snapshots; never a manual one, another watch's or Home
                    # Assistant data. Without the flag remove keeps them.
                    dropped = sorted(e["snapshot_id"] for e in index["snapshots"]
                                     if e["origin"] == "trace_watch"
                                     and e["watch_id"] == existing["watch_id"])
                    gone = set(dropped)
                    index["snapshots"] = [e for e in index["snapshots"]
                                          if e["snapshot_id"] not in gone]
                rows.append(self._change_audit("remove", changed, caller, request_id,
                                               replaced=False, drop_snapshots=drop,
                                               dropped_snapshot_ids=dropped))
            try:
                # The owner-visible audit rows precede the commit (W1 addition).
                for row in rows:
                    self._write_audit(row)
            except c.TraceSnapshotError:
                raise self._audit_failed(now_ms) from None
            if changed is not None or removed or expired or self._dirty(index):
                self._save(index)
            # Dropped files go only after the index no longer names them.
            self._tidy_audited(index, [*removed, *dropped], expired)
            gone = set(dropped)
            self.signatures = {k: v for k, v in self.signatures.items() if k not in gone}
        self._audit_watch_expiry(expired)
        return index, changed, displaced, dropped

    def _renew(self, automation_id, hours, include_lapsed, caller, request_id, now):
        """Extend active watches and reinstate lapsed ones in one transaction.

        A renewal never shortens a watch and never passes now +
        ``WATCH_MAX_HOURS`` (2,160 h, HAMCP-546). A
        reinstated watch keeps its ``watch_id``, mode and priority and starts
        a fresh baseline (no backfill, HAMCP-225 M1).
        """

        now_ms = _ms(now)
        cap_ms = now_ms + c.WATCH_MAX_HOURS * 3_600_000
        wanted_ms = min(now_ms + hours * 3_600_000, cap_ms)
        with self.store.transaction():
            index = self.store.load_index()
            removed, expired = self._sweep(index, now_ms)
            lifecycle = index["lifecycle"]
            results, rows = [], []

            def renew(watch):
                target = min(max(watch["expires_at_ms"], wanted_ms), cap_ms)
                if target == watch["expires_at_ms"]:
                    results.append({"automation_id": watch["automation_id"],
                                    "watch_id": watch["watch_id"], "outcome": "unchanged",
                                    "expires_at": c.utc_text(target / 1000),
                                    "lapse_gap_seconds": None})
                    return
                watch["expires_at_ms"] = target
                self._set_meta(index, watch["watch_id"], renewed_at_ms=now_ms)
                rows.append(self._change_audit("renew", watch, caller, request_id))
                results.append({"automation_id": watch["automation_id"],
                                "watch_id": watch["watch_id"], "outcome": "renewed",
                                "expires_at": c.utc_text(target / 1000), "lapse_gap_seconds": None})

            def reinstate(record, named=False):
                outcome = None
                if len(index["watches"]) >= c.MAX_WATCHES:
                    outcome = "watch_limit"
                elif not named and self._source(record["automation_id"]) is None:
                    outcome = "identifier_unavailable"
                if outcome is not None:
                    results.append({"automation_id": record["automation_id"],
                                    "watch_id": record["watch_id"], "outcome": outcome,
                                    "expires_at": None, "lapse_gap_seconds": None})
                    return
                watch = self._new_watch(record["watch_id"], record["automation_id"], record["mode"],
                                        now_ms, hours, caller, request_id)
                watch["captured_count"] = record["captured_count"]
                index["watches"].append(watch)
                self._clear_lapse(index, record["automation_id"])
                self._set_meta(index, watch["watch_id"], priority=record["priority"])
                gap = max(0, (now_ms - record["expired_at_ms"]) // 1000)
                rows.append(self._change_audit("reinstate", watch, caller, request_id,
                                               lapse_gap_seconds=gap))
                results.append({"automation_id": watch["automation_id"],
                                "watch_id": watch["watch_id"], "outcome": "reinstated",
                                "expires_at": c.utc_text(watch["expires_at_ms"] / 1000),
                                "lapse_gap_seconds": gap})

            if automation_id:
                existing = next((w for w in index["watches"]
                                 if w["automation_id"] == automation_id), None)
                record = next((r for r in lifecycle["lapsed"]
                               if r["automation_id"] == automation_id), None)
                if existing is not None:
                    renew(existing)
                elif record is None:
                    self._tidy_after(index, removed, expired)
                    raise self._refusal("watch_not_found", index, now_ms)
                elif len(index["watches"]) >= c.MAX_WATCHES:
                    self._tidy_after(index, removed, expired)
                    raise self._refusal("watch_limit", index, now_ms)
                else:
                    # The caller named the automation, so its ID is known here.
                    reinstate(record, named=True)
            else:
                for watch in sorted(index["watches"], key=lambda w: (w["created_at_ms"], w["watch_id"])):
                    renew(watch)
                if include_lapsed:
                    for record in sorted(lifecycle["lapsed"], reverse=True,
                                         key=lambda r: (r["expired_at_ms"], r["watch_id"])):
                        reinstate(record)
            try:
                for row in rows:
                    self._write_audit(row)
            except c.TraceSnapshotError:
                raise self._audit_failed(now_ms) from None
            if rows or removed or expired or self._dirty(index):
                self._save(index)
            self._tidy_audited(index, removed, expired)
        self._audit_watch_expiry(expired)
        return index, results

    async def watch(self, *, action, automation_id="", mode="failures",
                    duration_hours=c.WATCH_DEFAULT_HOURS,
                    priority=None, displace=False, include_lapsed=False,
                    include_condition_failures=False, drop_snapshots=False,
                    path_filter=None, filter_failures=False, older_than_hours=None):
        arguments = {"action": action}
        if action != "list" or automation_id:
            arguments["automation_id"] = automation_id
        if action == "add":
            arguments.update(mode=mode, duration_hours=duration_hours, displace=displace,
                             include_condition_failures=include_condition_failures)
            if priority is not None:
                arguments["priority"] = priority
        elif action == "renew":
            arguments.update(duration_hours=duration_hours, include_lapsed=include_lapsed)
        if action != "add" and include_condition_failures is not False:
            # HAMCP-546 (PR C): an add input only; set on another action it
            # is refused rather than ignored.
            arguments["include_condition_failures"] = include_condition_failures
        if action == "remove" or drop_snapshots is not False:
            # HAMCP-389 (B6): a remove input only; refused on another action.
            arguments["drop_snapshots"] = drop_snapshots
        # HAMCP-750 (C1a): passed only when set, so every other call keeps
        # its exact argument set; validation refuses them off their action.
        if path_filter is not None:
            arguments["path_filter"] = path_filter
        if filter_failures is not False:
            arguments["filter_failures"] = filter_failures
        if older_than_hours is not None:
            arguments["older_than_hours"] = older_than_hours
        c.validate_watch(arguments)
        caller, request_id = _caller(), current_request_id()
        stored_id = self._persisted(automation_id) if automation_id else ""
        now = self.clock()
        renewed, displaced, dropped = None, None, []
        if action == "renew":
            index, renewed = await self._run(self._renew, stored_id, duration_hours,
                                             include_lapsed, caller, request_id, now)
            changed = None
        else:
            index, changed, displaced, dropped = await self._run(
                self._change_watch, action, stored_id, mode, duration_hours, caller,
                request_id, now, priority, displace, include_condition_failures,
                drop_snapshots, path_filter, filter_failures, older_than_hours)
        if stored_id != automation_id and action in {"add", "renew"}:
            # Known only after success; pruned below to held and lapsed IDs.
            self.watch_sources[stored_id] = automation_id
        held = ({w["automation_id"] for w in index["watches"]}
                | {r["automation_id"] for r in index["lifecycle"]["lapsed"]})
        self.watch_sources = {key: raw for key, raw in self.watch_sources.items() if key in held}
        # HAMCP-503 TB-3: an ended watch's gap count goes with it, and a
        # reinstated watch keeps its ID but starts a fresh baseline, so its
        # count starts again at zero (review M1).
        # HAMCP-524 / HAMCP-389: the recent skip and eviction counts follow
        # the same rule; a reinstated row starts its stored counts at zero.
        active = {w["watch_id"] for w in index["watches"]}
        fresh = {item["watch_id"] for item in renewed or () if item["outcome"] == "reinstated"}
        self._keep_recent(active - fresh)
        now_ms = _ms(now)
        result = {
            "action": action,
            "changed": (bool(dropped) if action == "clear" else
                        changed is not None or any(item["outcome"] in {"renewed", "reinstated"}
                                                   for item in renewed or ())),
            "watch": None if changed is None else self._public_watch(changed, index, now_ms),
            "watches": self._watch_list(index, now_ms),
            "lifecycle": self._lifecycle(index, now_ms),
            "lapsed": self._public_lapsed(index),
            "poll_seconds": c.POLL_SECONDS,
            "counter_scopes": c.COUNTER_SCOPES,
            "limits": {"watches": c.MAX_WATCHES, "duration_hours": c.WATCH_MAX_HOURS,
                       "default_duration_hours": c.WATCH_DEFAULT_HOURS,
                       "snapshot_quota": c.WATCH_QUOTA,
                       "lapsed_records": c.LAPSED_MAX,
                       "lapsed_retention_days": c.LAPSED_RETENTION_SECONDS // 86400},
        }
        if action == "list":
            notice = self._notice(index, now_ms)
            if notice is not None:
                result["watch_notice"] = notice
        if action == "renew":
            result["renewed"] = renewed
        if action == "remove":
            result["dropped_snapshot_count"] = len(dropped)
        if action == "clear":
            result["cleared_snapshot_count"] = len(dropped)
        if action == "add":
            result["displaced"] = (None if displaced is None else
                                   {"watch_id": displaced["watch_id"],
                                    "automation_id": displaced["automation_id"],
                                    "reason": "displaced"})
        return self._exit(result, False, audit={"watch_action": action,
                                                "watch_count": len(index["watches"])})

    # ------------------------------------------------------------------
    # Poller tick (W1); see ``poller.py`` for the authority it runs under

    async def poll_once(self, *, authority, deadline=None, command=None):
        """One bounded tick: at most one ``trace/list`` per watch.

        ``authority`` is the tick's own admitted ``(generation, version)``,
        or ``None`` when Core authority was unavailable (the tick pauses).
        ``deadline`` (``time.monotonic``) ends the tick's Core reads. Each
        watch gets an equal share of the time left when its turn comes, and
        the first watch rotates every tick, so one slow automation cannot
        starve the others (review M2). ``command`` is the tick's Core
        transport (HAMCP-431: the poller's held connection); without one the
        service's own is used. Returns whether any watch is active.
        """

        authorized = authority is not None
        now = self.clock()
        index = await self._run(self._maintain, _ms(now))
        self._keep_recent({w["watch_id"] for w in index["watches"]})
        lost = [w["watch_id"] for w in index["watches"] if self._source(w["automation_id"]) is None]
        if lost:
            index = await self._run(self._end_watches, lost, _ms(now))
        self.behind &= {w["watch_id"] for w in index["watches"]}
        if not index["watches"]:
            self.paused = not authorized
            return False
        if not authorized:
            self.paused = True
            await self._skip(index["watches"], "core_authority_unavailable", _ms(now))
            return True
        self.paused = False
        if deadline is None:
            deadline = time.monotonic() + c.TICK_SECONDS * c.READ_SHARE
        # HAMCP-296: high-priority watches are polled first when time runs
        # short; each group keeps its own rotation (review M2).
        # HAMCP-750 (C1b, G23): watches behind come before all others.
        order = []
        for behind in (True, False):
            for high in (True, False):
                group = sorted((w for w in index["watches"]
                                if (w["watch_id"] in self.behind) is behind
                                and (self._meta(index, w["watch_id"])["priority"] == "high") is high),
                               key=lambda w: (w["created_at_ms"], w["watch_id"]))
                if group:
                    first = self.rotation % len(group)
                    order += group[first:] + group[:first]
        self.rotation += 1
        for position, watch in enumerate(order):
            share = (deadline - time.monotonic()) / (len(order) - position)
            if share <= 0 or not await self._poll_watch(
                    watch, authority, time.monotonic() + share, command=command,
                    conditions=self._conditions(index, watch["watch_id"]),
                    path_filter=self._filter(index, watch["watch_id"])):
                # Out of time, or Core authority retired: nothing more is read
                # or stored this tick; every watch not polled counts a skip.
                rest = order[position + (0 if share <= 0 else 1):]
                if rest:
                    await self._skip(rest, ("tick_time_exhausted" if share <= 0
                                            else "core_authority_retired"), _ms(self.clock()))
                return True
            self.behind.discard(watch["watch_id"])
        return True

    def _end_watches(self, watch_ids, now_ms):
        """End watches whose withheld automation ID this process cannot read.

        Only the digest of such an ID is stored, and its key is per process,
        so after a restart the watch cannot be polled; it ends with an audit
        row and frees its slot (review H2). The caller may add it again.
        """

        with self.store.transaction():
            index = self.store.load_index()
            ended = [w for w in index["watches"] if w["watch_id"] in watch_ids]
            index["watches"] = [w for w in index["watches"] if w["watch_id"] not in watch_ids]
            for watch in ended:
                self._record_lapse(index, watch, "identifier_unavailable", now_ms)
            if ended:
                self._save(index)
        for watch in ended:
            self._write_audit({
                "event": "trace_watch_expired", "tool_name": "set_automation_trace_watch",
                "request_id": watch["request_id"], "result_status": "identifier_unavailable",
                "caller_id": watch["caller_id"], "watch_id": watch["watch_id"],
                "automation_id": watch["automation_id"],
                "captured_count": watch["captured_count"],
            }, required=False)
        return index

    async def _skip(self, watches, reason, now_ms):
        """Count one skipped poll for each watch, stored and (HAMCP-524) recent."""

        watch_ids = [w["watch_id"] for w in watches]
        await self._run(self._skip_all, watch_ids, now_ms)
        self._note_skips(watch_ids, reason, now_ms)
        if reason in c.BEHIND_REASONS:
            self.behind.update(watch_ids)

    def _skip_all(self, watch_ids, now_ms):
        with self.store.transaction():
            index = self.store.load_index()
            for watch in index["watches"]:
                if watch["watch_id"] in watch_ids:
                    watch["skipped_polls"] += 1
                    watch["last_poll_at_ms"] = now_ms
            self._save(index)

    def _still_authorized(self, authority):
        """The tick's lease and its exact generation still hold (review M3)."""

        telemetry = current_telemetry()
        if (telemetry is None or telemetry.core_dispatch_authorizer is None
                or not telemetry.authorize_core_dispatch()):
            return False
        runtime = self.core_runtime
        status = runtime.route_status(c.REQUIREMENTS) if runtime is not None else {}
        return status.get("available") is True and status.get("generation") == authority[0]

    async def _poll_watch(self, watch, authority, watch_deadline=None, *, command=None,
                          conditions=False, path_filter=None):
        """Poll one watch until ``watch_deadline``; ``False`` when authority retired.

        Reads finished before the deadline are kept, so a watch slower than
        its share still makes bounded progress; the rest is read next tick.
        Before anything read from Core is committed, the tick's authority is
        checked again; after retirement nothing from this watch is stored.
        """

        if watch_deadline is None:
            watch_deadline = time.monotonic() + c.TICK_SECONDS * c.READ_SHARE
        watch_id, automation_id = watch["watch_id"], watch["automation_id"]
        source = self._source(automation_id)
        listed_at_ms = _ms(self.clock())
        try:
            async with asyncio.timeout_at(self._loop_deadline(watch_deadline)):
                listing = await self.list_runs(source, command=command)
        except (c.TraceSnapshotError, TimeoutError):
            if not self._still_authorized(authority):
                self.paused = True
                await self._skip([watch], "core_authority_retired", _ms(self.clock()))
                return False
            await self._skip([watch], "trace_list_failed", _ms(self.clock()))
            return True
        listed = [h for h in listing.headers if c.RUN_ID.fullmatch(h.run_id)]
        # Seen and stored run IDs are the persisted form (review H2).
        stored = {h.run_id: self._persisted(h.run_id) for h in listed}
        seen = set(watch["seen_run_ids"])
        settled = {stored[h.run_id] for h in listed if h.state != "running"}
        if watch["baseline_done"]:
            fresh = [h for h in listed if stored[h.run_id] not in seen and h.state != "running"]
            handled = set()
        else:
            # First poll: runs before the watch existed are history, not
            # captured; runs that finished after its creation are (review M1).
            fresh = [h for h in listed if h.state != "running"
                     and _ended_after(h, watch["created_at_ms"])]
            handled = settled - {stored[h.run_id] for h in fresh}
        fresh.sort(key=lambda h: (h.started_instant, h.run_id))
        matching = [h for h in fresh if header_matches(watch["mode"], h, conditions)]
        handled |= {stored[h.run_id] for h in fresh
                    if not header_matches(watch["mode"], h, conditions)}
        prepared, failed, deferred, filtered = [], 0, False, 0
        now = self.clock()
        for header in matching[:c.MAX_CAPTURES]:
            try:
                async with asyncio.timeout_at(self._loop_deadline(watch_deadline)):
                    outcome, detail = await self.read_detail(source, header.run_id,
                                                             command=command)
            except TimeoutError:
                outcome, detail = "source_unavailable", None
            if outcome == "source_unavailable":
                # Authority, transport or time loss: retried next tick, not a gap.
                deferred = True
                break
            handled.add(stored[header.run_id])
            if outcome != "captured":
                failed += 1
                continue
            # HAMCP-750 (C1a): a run that reached no step under the filter is
            # seen and counted, never sanitized or stored. A failure stays
            # off the filter unless filter_failures (G17). The key scan runs
            # off the event loop.
            if path_filter is not None and (path_filter[1] or not is_failure(header)):
                trace = detail.get("trace") if isinstance(detail, dict) else None
                if not await asyncio.to_thread(trace_path_summary.reaches, trace, path_filter[0]):
                    filtered += 1
                    del detail, trace
                    continue
                del trace
            prepared.append(await asyncio.to_thread(
                self.prepare, detail, automation_id=automation_id, run_id=stored[header.run_id],
                origin="trace_watch", watch_id=watch_id, caller=watch["caller_id"],
                request_id=current_request_id(), authority=authority,
                note=None, now=now))
            del detail
        if not self._still_authorized(authority):
            self.paused = True
            await self._skip([watch], "core_authority_retired", _ms(self.clock()))
            return False
        counted = []

        def update(row, outcomes):
            bad = failed + sum(1 for value in outcomes.values()
                               if value in {"over_size_bound", "store_full", "read_failed",
                                            "trace_not_retained", "failures_protected"})
            row["uncaptured_runs"] += bad
            if deferred:
                row["skipped_polls"] += 1
                counted[:] = [True]
            # Seen IDs are pruned to runs Core still lists; never more than its list.
            kept = [r for r in row["seen_run_ids"] if r in settled or r in handled]
            row["seen_run_ids"] = sorted(set(kept) | handled)[-c.MAX_SEEN_RUNS:]
            row["baseline_done"] = True
            row["last_poll_at_ms"] = _ms(self.clock())

        def audit(snapshot_ids, evicted, same_poll):
            row = {
                "event": "trace_watch_capture", "tool_name": "set_automation_trace_watch",
                "request_id": current_request_id(), "result_status": "captured",
                "caller_id": watch["caller_id"], "watch_id": watch_id,
                "automation_id": automation_id, "snapshot_ids": snapshot_ids,
                "evicted_snapshot_ids": evicted,
            }
            if same_poll:
                # HAMCP-566: how many of evicted_snapshot_ids this poll stored.
                row["same_poll_store_evict_count"] = same_poll
            return row

        # Checked again inside the store lock, immediately before writing:
        # the commit may have waited behind another store operation while
        # the generation retired (correction batch 2).
        authorized = self._on_loop(lambda: self._still_authorized(authority))
        try:
            committed = await self._run(self._commit, prepared, _ms(self.clock()),
                                        watch_id=watch_id, update_watch=update, audit=audit,
                                        authorized=authorized)
        except c.TraceSnapshotError as exc:
            if exc.reason != "audit_unavailable":
                raise
            # Nothing was stored; the runs count as a gap and are not retried.
            for item in prepared:
                item.outcome = "read_failed"
            counted.clear()
            committed = await self._run(self._commit, prepared, _ms(self.clock()),
                                        watch_id=watch_id, update_watch=update,
                                        authorized=authorized)
        if committed is None:
            # Retired while queued: nothing written; the runs are read next time.
            self.paused = True
            return False
        # HAMCP-524 / HAMCP-389: counted only once the commit stored them.
        at_ms = _ms(self.clock())
        if counted:
            self._note_skips([watch_id], "trace_read_deferred", at_ms)
        self._note_evictions(watch_id, len(committed[2]), at_ms)
        self._note_protections(watch_id, sum(1 for value in committed[0].values()
                                             if value == "failures_protected"), at_ms)
        self._note_filtered(watch_id, filtered, at_ms)
        if committed[3]:
            self.unreadable_evictions[watch_id] = (self.unreadable_evictions.get(watch_id, 0)
                                                   + len(committed[3]))
        duplicates = sum(1 for value in committed[0].values()
                         if value == "duplicate_condition_blocked")
        if duplicates:
            self.duplicate_blocked[watch_id] = self.duplicate_blocked.get(watch_id, 0) + duplicates
        # HAMCP-546 (D11 F1): the ring size the newest fetched detail states.
        newest = [item.record for item in prepared if item.record is not None]
        if newest:
            self.ring_sizes[watch_id] = ring_size(newest[-1])
        self._note_retention_gap(watch, listing.headers, listed_at_ms)
        return True

    def _note_retention_gap(self, watch, headers, listed_at_ms):
        """Count a poll whose run ring may have evicted runs (HAMCP-503 TB-3).

        Core keeps only the newest ``stored_traces`` run traces per
        automation, oldest evicted first. When this listing's run ring is
        full and its oldest run started after the previous successful
        listing, runs between the two may never have been listed. The ring's
        size is the one the newest fetched detail's config states (HAMCP-546,
        D11 F1); before the first fetched detail Core's default of 5 is
        assumed, and the watch row says which (``ring_size_source``). Not-triggered traces
        are not watched, so only the runs ring is checked.
        """

        gap = self.retention_gaps.setdefault(watch["watch_id"], dict(_NO_RETENTION_GAP))
        # Before this process's first listing of the watch: the stored last
        # poll (a skipped poll also sets it, so this can only under-report),
        # else the watch's creation, from which its runs are captured.
        since_ms = gap["listed_at_ms"]
        if since_ms is None:
            since_ms = (watch["last_poll_at_ms"] if watch["baseline_done"]
                        and watch["last_poll_at_ms"] is not None else watch["created_at_ms"])
        gap["listed_at_ms"] = listed_at_ms
        ring = [h for h in headers if not h.not_triggered]
        size, _ = self.ring_sizes.get(watch["watch_id"], (CORE_DEFAULT_STORED_TRACES, RING_ASSUMED))
        if (len(ring) >= size
                and min(_ms(h.started_instant.timestamp()) for h in ring) > since_ms):
            gap["polls"] += 1
            gap["last_at_ms"] = _ms(self.clock())

    @staticmethod
    def _loop_deadline(monotonic_deadline):
        """``time.monotonic`` deadline to the running loop's clock."""

        loop = asyncio.get_running_loop()
        return loop.time() + (monotonic_deadline - time.monotonic())
