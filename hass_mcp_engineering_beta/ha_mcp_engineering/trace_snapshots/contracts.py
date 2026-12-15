"""Closed contract for HAMCP-225 automation trace snapshots and watches."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re

from ..errors import ErrorCode, GovernanceError
from ..trace_path_summary import DEFAULT_VIEW, is_view
from ..identifiers import AUTOMATION_CONFIG_ID_PATTERN


MODEL = "trace-snapshots-v1"
RECORD_MODEL = "automation-trace-snapshot-v1"
CAPABILITY = "core.automation_trace_read"
REQUIREMENTS = (CAPABILITY,)

# Decision B (Josh, 2026-10-26): the design note section 2.4 bounds, with
# the overall caps raised by HAMCP-296 (below).
SNAPSHOT_BYTES = 262_144
# HAMCP-296 overall caps (orchestrator default, pending Codex/Josh): above the
# 400-snapshot, 100 MiB watch reservation, so manual captures keep at least
# 500 - 400 = 100 snapshots and 128 - 100 = 28 MiB (>= 100 full-size
# 256 KiB snapshots). Before HAMCP-296 they were 200 and 32 MiB.
MAX_SNAPSHOTS = 500
STORE_BYTES = 128 * 1024 * 1024
# The shipped (2.4.x/2.5.0) v1 index reader marks the whole store
# ``store_invalid`` when ``index.json`` names more than 200 snapshots or more
# than 32 MiB of summed entry bytes (shipped ``store.validate_index``; the
# HAMCP-296 beta.6 fixture provenance records both verdicts). ``index.json``
# therefore never exceeds the shipped bounds: manual captures first, then
# the newest watch captures, stay in it and the rest live in the
# watch sidecar, which shipped code ignores.
V1_INDEX_MAX_SNAPSHOTS = 200
V1_INDEX_MAX_BYTES = 32 * 1024 * 1024
# ``index.json`` size bound (unchanged; the shipped reader uses the same).
# A worst-case snapshot entry is 6,575 canonical bytes (256-character
# automation ID, 128-character run ID, three 160-character text fields of
# astral characters at 12 escaped bytes each), so the 200 v1 entries take
# about 1.32 MB; with 10 worst-case watch rows (15,346 bytes each) and 20
# quarantine stubs (648 bytes each) the index stays under 1.49 MB of the
# 2,097,152 (test ``WorstCaseSizeTests``). A single 500-entry index could
# need about 3.29 MB, one more reason the entries past the v1 bounds live in
# the sidecar.
INDEX_BYTES = 2 * 1024 * 1024
RETENTION_SECONDS = 90 * 24 * 3600
MAX_CAPTURES = 5
NOTE_CHARS = 200
LIST_LIMIT = 50
# HAMCP-446 (C-5): include_path reads one record per row, so its page is smaller.
PATH_LIST_LIMIT = 20
PAGE_BYTES = 40_000
# A damaged record is deleted; the index keeps at most this many content-free
# quarantine stubs (identity, observed length and digest), aged on the same
# retention rule. The oldest stub goes first and is counted as dropped.
QUARANTINE_MAX = 20

# Decision W1 (30 s poll, 168 h term) and HAMCP-296 Q1 (Josh, 2026-11-07:
# raise the cap with a stated bound and add priority). The bound is 20
# watches: at a 30 s poll that is at most 40 ``trace/list`` reads a minute
# (20 at the old cap of 10) and each watch's share of a tick's 16 s read time
# falls from 1.6 s to 0.8 s.
MAX_WATCHES = 20
# The shipped (2.4.x/2.5.0) v1 index reader rejects more than 10 watches and
# would mark the whole store ``store_invalid``. ``index.json`` therefore
# never holds more than 10: the rest live in the watch sidecar, which
# shipped code ignores, so a downgrade keeps the 10 highest-priority watches.
V1_INDEX_MAX_WATCHES = 10
# Decision E2 (Josh, 2026-10-26), kept by Josh on 2026-11-07: each watch
# holds at most 20 snapshots and evicts only its own oldest past that.
WATCH_QUOTA = 20
# The watch-origin reservation (Josh, 2026-11-07: grow it to 20 x 20 = 400
# snapshots, 400 x 256 KiB = 100 MiB): watch captures together (active,
# ended or lapsed watches) never exceed it; a watch capture past it is
# ``store_full`` and nothing is evicted for it (refuse, not evict).
WATCH_STORE_SNAPSHOTS = MAX_WATCHES * WATCH_QUOTA
WATCH_STORE_BYTES = WATCH_STORE_SNAPSHOTS * SNAPSHOT_BYTES
# HAMCP-546 (Josh, release 2.12.0 decisions C3 and Q3, replacing W1's 168 h
# term): a watch lasts up to 2,160 h (90 days, the snapshot retention) and
# 168 h (7 days) unless asked otherwise. A longer value is refused as
# ``invalid_arguments`` before any read, as a value above 168 h was before.
WATCH_MAX_HOURS = 2160
WATCH_DEFAULT_HOURS = 168
POLL_SECONDS = 30.0
TICK_SECONDS = 20.0
MAX_SEEN_RUNS = 100
# HAMCP-750 (C1b, G23): while a watch is behind (it skipped a poll because Core
# authority was unavailable or retired), the poller reads the local route
# status this often until the next tick, and runs one catch-up tick as soon
# as a generation is admitted. The check sends nothing to Core.
CATCH_UP_CHECK_SECONDS = 2.0
# The skip reasons that put a watch behind; running out of tick time does not.
BEHIND_REASONS = ("core_authority_unavailable", "core_authority_retired")
# Share of a tick spent on Core reads; the rest is the local commit reserve.
READ_SHARE = 0.8
WATCH_MODES = ("failures", "executed")
WATCH_ACTIONS = ("add", "remove", "list", "renew", "clear")
WATCH_PRIORITIES = ("high", "normal")

# HAMCP-296 lifecycle: at most 20 lapsed records are kept, each for at most
# 7 days. HAMCP-546 (C3, design D3): a watch warns when its time left is at
# most its warning window, a tenth of its current term held between 48 h and
# 168 h and never more than half the term (``warning_window_ms``).
#
# HAMCP-296 watch sidecar: everything past the v1 index bounds (watches
# 11-20, priority and renewal rows, lapsed records and the snapshot entries
# index.json does not keep) is ONE state, written to one of two slot files
# (``watch-sidecar-a.json`` / ``-b.json``) and bound to the exact index.json
# bytes it was written with (sha256) and a generation. A load uses only the
# slot bound to the index on disk, so a sidecar and an index from different
# transactions are never combined (Codex review F2). Worst case: 500 entries
# of 6,575 bytes plus 20 watch rows of 15,346 bytes, 20 metadata rows and 20
# lapsed records is about 3.61 MB of the 4,194,304 (``WorstCaseSizeTests``).
#
# HAMCP-546 (PR C, Q1): a watch added with include_condition_failures also
# captures failed_conditions runs. Its watch ID goes in the sidecar's
# ``condition_capture`` list (sorted, at most one per active or lapsed watch,
# 40 IDs of 32 characters). The list is written only while it is not empty,
# and then the slot's model is ``SIDECAR_MODEL_CONDITIONS``; otherwise the
# slot is the exact v1 shape, so a store that never set the flag is written
# byte for byte as 2.11.0 wrote it. Shipped 2.11.0 rejects a v2 slot as
# damage: a downgrade resets the sidecar state and keeps the v1 index and
# its snapshots (``tests/test_hamcp546_condition_blocked.py``).
SIDECAR_MODEL = "trace-watch-sidecar-v1"
SIDECAR_MODEL_CONDITIONS = "trace-watch-sidecar-v2"
# HAMCP-750 (release 2.18.0, C1a, design G20): a watch added with a
# ``path_filter`` keeps it in the sidecar's ``watch_filter`` rows (one per
# active or lapsed watch, sorted by watch ID). The rows are written only
# while one exists, and then the slot's model is ``SIDECAR_MODEL_FILTER``
# (with or without the v2 ``condition_capture`` list); otherwise the slot is
# the v2 or v1 shape as before. Shipped beta.22 rejects a v3 slot as damage:
# a downgrade resets the sidecar state (filters and condition flags
# included) and keeps the v1 index and its snapshots
# (``tests/test_hamcp750_beta22_downgrade.py``).
SIDECAR_MODEL_FILTER = "trace-watch-sidecar-v3"
SIDECAR_BYTES = 4 * 1024 * 1024
# The longest warning window (168 h, a term of 1,680 h or more).
EXPIRY_WARNING_HOURS = 168
# HAMCP-610 (Josh, 2026-12-04, sheet A9): 48 h, so a weekend does not hide a warning.
EXPIRY_WARNING_MIN_HOURS = 48
# HAMCP-546 (C6, design f1): the ``watch_notice`` on list_trace_snapshots,
# the watch ``list`` action and health names at most this many watches.
NOTICE_ITEMS = 10
LAPSED_MAX = 20
LAPSED_RETENTION_SECONDS = 7 * 24 * 3600
LAPSE_REASONS = ("expired", "identifier_unavailable", "displaced", "store_recovery")
HEALTH_LIST = 10
RENEW_OUTCOMES = ("renewed", "unchanged", "reinstated", "watch_limit", "identifier_unavailable")

# Core 2026.10 script/automation stop reasons a failure watch captures.
FAILURE_EXECUTIONS = frozenset({
    "error", "aborted", "cancelled", "failed_single", "failed_max_runs",
    "disallowed_recursion_detected",
})
OUTCOMES = ("captured", "already_captured", "trace_not_retained", "run_in_progress",
            "over_size_bound", "store_full", "read_failed", "failures_protected",
            "duplicate_condition_blocked")
# HAMCP-546 (PR C, Q2): on a watch with include_condition_failures, a capture
# of a failed_conditions run without an error field whose path (outcome, last
# step and branches) the watch already holds is not stored
# (``duplicate_condition_blocked``). It is read, marked seen and counted
# (``duplicate_condition_blocked_count``, runtime only); it is not an
# uncaptured run. Executed and failure runs keep their rules.
# HAMCP-546: what each count on a watch row covers. Snapshots also leave a
# watch by the 90-day retention and by quarantine, which neither count, and a
# reinstated watch carries its captured count but starts its eviction count
# again, so ``captured_count - evicted_count`` need not equal
# ``snapshots_held``.
COUNTER_SCOPES = {
    "captured_count": "snapshots stored for this watch ID, carried over a reinstatement",
    "evicted_count": "snapshots removed for the quota since the watch was added or reinstated",
    "unreadable_evicted_count": ("of those, unreadable records removed first; "
                                 "since Engineering started"),
    "snapshots_held": "snapshots for this watch ID in the store now",
    "uncaptured_runs": "matching runs not stored (refused, unreadable or failed reads), lifetime",
    "duplicate_condition_blocked_count": ("failed_conditions runs not stored because the watch "
                                          "held their path; since Engineering started"),
    "recent_protected_count": ("matching runs refused as failures_protected in the last hour; "
                               "since Engineering started"),
    "filtered_out_count": ("matching runs read and not stored because they reached no step "
                           "under the watch's path_filter, in the last hour; since Engineering "
                           "started"),
}

# HAMCP-750 (release 2.18.0, C1a): a watch's ``path_filter`` names 1 to 4
# step paths as Core keys its trace (``trigger/0``, ``action/1/choose/0``,
# ``action/2/else``). A run is captured only when a step it reached is the
# path or under it, segment by segment. A condition a run evaluated is not a
# reached step (design G16), so a path into a condition (``condition``,
# ``conditions``, ``if``, ``while``, ``until``) could never match and is
# refused.
PATH_FILTER_MAX = 4
PATH_FILTER_CHARS = 255
PATH_FILTER = re.compile(r"(?:trigger|action)(?:/[a-z0-9_]+)*")
PATH_FILTER_CONDITION_SEGMENTS = frozenset({"condition", "conditions", "if", "while", "until"})

# HAMCP-524 (release 2.11.0 Lane C GO, 2026-11-27): why a watch poll was
# skipped. The stored ``skipped_polls`` stays the lifetime count; the reasons,
# the recent count and the last skip are runtime only: never written, reset
# when Engineering restarts.
SKIP_REASONS = ("core_authority_unavailable", "core_authority_retired",
                "tick_time_exhausted", "trace_list_failed", "trace_read_deferred")
# The window of the runtime-only recent counts, and the most events kept per
# watch for each kind (a poll adds at most one skip and one eviction event).
RECENT_SECONDS = 3600
RECENT_EVENTS = 256
# HAMCP-389 (same GO): a watch that evicted at least its whole quota inside
# the recent window is churning; a snapshot it holds may be gone within the
# hour. Health names such watches.
CHURN_EVICTIONS = WATCH_QUOTA
# HAMCP-389 (Josh, B6): a watch that holds its whole quota and refused a run
# as ``failures_protected`` inside the recent window is stuck: its snapshots
# are kept until the 90-day retention unless a new failure replaces one.
# HAMCP-595 (B11): a full watch is also stuck when its held snapshots, read
# from the persisted index and records, leave nothing its next novel
# non-failure run could evict, so it stays stuck after a restart;
# ``stuck_basis`` says which. Health names such watches; ``remove`` with
# ``drop_snapshots`` clears them.

RUN_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
# Caller attribution (a 12-hex caller hash, "anonymous" or "trace_watch").
CALLER = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")
SNAPSHOT_ID = re.compile(r"[0-9a-f]{32}\Z")
# An identifier the shared credential screen withholds is stored, audited and
# returned only as this keyed digest (review H2); the form is reserved, so a
# caller can never supply one.
WITHHELD_ID = re.compile(r"withheld_[0-9a-f]{32}\Z")
WATCH_ID = re.compile(r"[0-9a-f]{32}\Z")
# get: <snapshot id>:<page>:<mac>; list: <captured ms>:<snapshot id>:<mac>.
PAGE_CURSOR = re.compile(r"[0-9a-f]{32}:[0-9]{1,4}:[0-9a-f]{64}\Z")
LIST_CURSOR = re.compile(r"[0-9]{1,16}:[0-9a-f]{32}:[0-9a-f]{64}\Z")

REASONS = frozenset({
    "invalid_arguments", "invalid_cursor", "snapshot_not_found", "watch_not_found",
    "watch_limit", "authority_unavailable", "authority_drift", "source_unavailable",
    "store_busy", "store_unavailable", "store_invalid", "audit_unavailable",
})


class TraceSnapshotError(GovernanceError):
    """Fixed reason only; never a stored payload or an exception's text."""

    def __init__(self, reason, *, watches=None, lifecycle=None):
        if reason not in REASONS:
            reason = "store_unavailable"
        code = (ErrorCode.INVALID_REQUEST if reason == "invalid_arguments" else
                ErrorCode.INVALID_CURSOR if reason == "invalid_cursor" else
                ErrorCode.RESOURCE_NOT_FOUND if reason in {"snapshot_not_found", "watch_not_found"} else
                ErrorCode.PROVIDER_UNAVAILABLE if reason in {"authority_unavailable", "authority_drift"} else
                ErrorCode.ANALYSIS_UNAVAILABLE)
        details = {"reason": reason}
        if watches is not None:
            details["watches"] = watches
        if lifecycle is not None:
            details["lifecycle"] = lifecycle
        super().__init__(code, details=details)
        self.reason = reason

    @property
    def retryable(self) -> bool:
        return self.reason in {"store_busy", "source_unavailable", "authority_unavailable"}


def _automation_id(value):
    if (type(value) is not str or not AUTOMATION_CONFIG_ID_PATTERN.fullmatch(value)
            or WITHHELD_ID.fullmatch(value)):
        raise TraceSnapshotError("invalid_arguments")
    return value


def _strict_bool(value):
    if type(value) is not bool:
        raise TraceSnapshotError("invalid_arguments")
    return value


def _closed(arguments, allowed):
    if type(arguments) is not dict or set(arguments) - set(allowed):
        raise TraceSnapshotError("invalid_arguments")


def validate_capture(arguments):
    _closed(arguments, {"automation_id", "run_id", "include_condition_failures", "note"})
    _automation_id(arguments.get("automation_id"))
    run_id = arguments.get("run_id", "")
    if type(run_id) is not str or (run_id and (not RUN_ID.fullmatch(run_id)
                                               or WITHHELD_ID.fullmatch(run_id))):
        raise TraceSnapshotError("invalid_arguments")
    _strict_bool(arguments.get("include_condition_failures", False))
    note = arguments.get("note", "")
    if type(note) is not str or len(note) > NOTE_CHARS:
        raise TraceSnapshotError("invalid_arguments")


def validate_list(arguments):
    _closed(arguments, {"automation_id", "limit", "cursor", "include_path"})
    automation_id = arguments.get("automation_id", "")
    if type(automation_id) is not str:
        raise TraceSnapshotError("invalid_arguments")
    if automation_id:
        _automation_id(automation_id)
    limit = arguments.get("limit", 20)
    if type(limit) is not int or not 1 <= limit <= LIST_LIMIT:
        raise TraceSnapshotError("invalid_arguments")
    cursor = arguments.get("cursor", "")
    if type(cursor) is not str or (cursor and not LIST_CURSOR.fullmatch(cursor)):
        raise TraceSnapshotError("invalid_arguments")
    _strict_bool(arguments.get("include_path", False))


def validate_get(arguments):
    _closed(arguments, {"snapshot_id", "cursor", "view"})
    snapshot_id = arguments.get("snapshot_id")
    if type(snapshot_id) is not str or not SNAPSHOT_ID.fullmatch(snapshot_id):
        raise TraceSnapshotError("invalid_arguments")
    cursor = arguments.get("cursor", "")
    if type(cursor) is not str or (cursor and not PAGE_CURSOR.fullmatch(cursor)):
        raise TraceSnapshotError("invalid_arguments")
    # HAMCP-446: an exact view name; both views page with this cursor form.
    if not is_view(arguments.get("view", DEFAULT_VIEW)):
        raise TraceSnapshotError("invalid_arguments")


def valid_path_filter(value):
    """HAMCP-750: 1 to 4 distinct step paths, each a reachable Core trace key prefix."""

    if type(value) is not list or not 1 <= len(value) <= PATH_FILTER_MAX:
        return False
    if any(type(item) is not str for item in value) or len(set(value)) != len(value):
        return False
    return all(len(item) <= PATH_FILTER_CHARS and PATH_FILTER.fullmatch(item)
               and not PATH_FILTER_CONDITION_SEGMENTS.intersection(item.split("/"))
               for item in value)


def validate_watch(arguments):
    _closed(arguments, {"action", "automation_id", "mode", "duration_hours", "priority",
                        "displace", "include_lapsed", "include_condition_failures",
                        "drop_snapshots", "path_filter", "filter_failures",
                        "older_than_hours"})
    action = arguments.get("action")
    if type(action) is not str or action not in WATCH_ACTIONS:
        raise TraceSnapshotError("invalid_arguments")
    automation_id = arguments.get("automation_id", "")
    mode = arguments.get("mode", "failures")
    hours = arguments.get("duration_hours", WATCH_DEFAULT_HOURS)
    priority = arguments.get("priority")
    if type(mode) is not str or mode not in WATCH_MODES:
        raise TraceSnapshotError("invalid_arguments")
    if type(hours) is not int or not 1 <= hours <= WATCH_MAX_HOURS:
        raise TraceSnapshotError("invalid_arguments")
    if priority is not None and (type(priority) is not str or priority not in WATCH_PRIORITIES):
        raise TraceSnapshotError("invalid_arguments")
    _strict_bool(arguments.get("displace", False))
    _strict_bool(arguments.get("include_condition_failures", False))
    _strict_bool(arguments.get("drop_snapshots", False))
    include_lapsed = _strict_bool(arguments.get("include_lapsed", False))
    present = set(arguments) - {"action"}
    # HAMCP-750: path_filter and filter_failures are add inputs only, and
    # filter_failures needs a filter; older_than_hours is a clear input only.
    if "path_filter" in present and not valid_path_filter(arguments["path_filter"]):
        raise TraceSnapshotError("invalid_arguments")
    if "filter_failures" in present:
        _strict_bool(arguments["filter_failures"])
        if "path_filter" not in present:
            raise TraceSnapshotError("invalid_arguments")
    if action != "add" and present & {"path_filter", "filter_failures"}:
        raise TraceSnapshotError("invalid_arguments")
    if "older_than_hours" in present:
        older = arguments["older_than_hours"]
        if action != "clear" or type(older) is not int or not 1 <= older <= WATCH_MAX_HOURS:
            raise TraceSnapshotError("invalid_arguments")
    # HAMCP-389 (Josh, B6): drop_snapshots is a remove input only; sent on
    # another action, false included, it is refused rather than ignored.
    if action != "remove" and "drop_snapshots" in present:
        raise TraceSnapshotError("invalid_arguments")
    if action == "list":
        if automation_id != "" or present:
            raise TraceSnapshotError("invalid_arguments")
        return
    if action == "renew":
        # ``""`` renews every active watch; include_lapsed only then (Q3 default).
        if present - {"automation_id", "duration_hours", "include_lapsed"}:
            raise TraceSnapshotError("invalid_arguments")
        if type(automation_id) is not str:
            raise TraceSnapshotError("invalid_arguments")
        if automation_id:
            _automation_id(automation_id)
            if include_lapsed:
                raise TraceSnapshotError("invalid_arguments")
        return
    _automation_id(automation_id)
    if action == "clear" and present - {"automation_id", "older_than_hours"}:
        raise TraceSnapshotError("invalid_arguments")
    if action == "remove" and present - {"automation_id", "drop_snapshots"}:
        raise TraceSnapshotError("invalid_arguments")
    if action == "add" and "include_lapsed" in present:
        raise TraceSnapshotError("invalid_arguments")
    # HAMCP-546 (PR C): include_condition_failures is an add input only; the
    # renew branch above already refuses it.


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("utf-8")


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def utc_text(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def warning_window_ms(term_ms):
    """HAMCP-546 (design D3), HAMCP-610: a tenth of the term in [48 h, 168 h], at most half."""

    hour = 3_600_000
    tenth = min(max(term_ms / 10, EXPIRY_WARNING_MIN_HOURS * hour), EXPIRY_WARNING_HOURS * hour)
    return min(tenth, term_ms / 2)
