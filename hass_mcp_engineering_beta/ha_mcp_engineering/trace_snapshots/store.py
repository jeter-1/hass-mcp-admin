"""Durable, bounded, Engineering-local trace snapshot store (HAMCP-225).

It follows the ``governance/reverification_storage.py`` precedent: a
nonblocking ``flock``, ``O_NOFOLLOW`` reads of regular files only, mode 0600,
temporary file plus ``fsync`` plus ``rename``, fixed diagnostics with no
payload reflection. A damaged record is deleted, never retained: the index
keeps a bounded, content-free quarantine stub for it (HAMCP-225 review H3).
Hashes detect accidental damage, not an attacker able to rewrite both a
record and the index.

HAMCP-296 keeps ``index.json`` inside the shipped v1 reader's bounds (10
watches, 200 snapshots, 32 MiB of entry bytes) and keeps the rest (watches
11-20, priority, renewal and lapsed records, snapshot entries past the v1
bounds) in ONE closed-schema sidecar state that shipped code never reads.
The state is written to one of two slot files, never the committed one, and
names the sha256 of the exact ``index.json`` bytes written with it and a
generation; a load uses only the newest slot bound to the index on disk.
The index and its sidecar state therefore commit, or fail, as one
transaction (Codex review F2): a failed write leaves the prior pair, and the
new slot is ignored. Damage to either slot resets the sidecar state only.

HAMCP-546 (PR C) adds one optional state key, ``condition_capture``: the
watch IDs that capture failed_conditions runs. It is written only while not
empty, under the v2 slot model; without it the slot is the exact v1 shape,
so default-mode stores are written as 2.11.0 wrote them. Shipped 2.11.0
treats a v2 slot as damage and resets the sidecar state; its v1 index and
snapshots stay readable.
"""

from __future__ import annotations

from contextlib import contextmanager
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import uuid

from ..identifiers import AUTOMATION_CONFIG_ID_PATTERN
from . import contracts as c


SNAPSHOT_KEYS = frozenset({
    "snapshot_id", "automation_id", "run_id", "origin", "watch_id", "captured_at_ms",
    "captured_by", "completeness", "bytes", "sha256", "state", "script_execution",
    "started_at",
})
WATCH_KEYS = frozenset({
    "watch_id", "automation_id", "mode", "created_at_ms", "expires_at_ms", "caller_id",
    "request_id", "seen_run_ids", "baseline_done", "skipped_polls", "uncaptured_runs",
    "captured_count", "evicted_count", "last_poll_at_ms",
})
_COUNTERS = ("skipped_polls", "uncaptured_runs", "captured_count", "evicted_count")
QUARANTINE_KEYS = frozenset({
    "snapshot_id", "automation_id", "run_id", "quarantined_at_ms", "reason",
    "observed_bytes", "observed_sha256",
})
DAMAGE_REASONS = frozenset({"missing", "unreadable", "digest_mismatch", "invalid_record"})
# HAMCP-296 watch sidecar slots. Shipped 2.4.x and 2.5.0 code opens only
# ``index.json``, ``records/`` and the lock file, so nothing in a slot can
# make their v1 reader fail.
SIDECAR_SLOTS = ("watch-sidecar-a.json", "watch-sidecar-b.json")
STATE_KEYS = frozenset({"overflow", "watch_meta", "lapsed", "lapsed_dropped", "snapshots"})
SIDECAR_KEYS = STATE_KEYS | {"model", "generation", "index_sha256"}
# HAMCP-546 (PR C): present only in a v2 slot, and then never empty.
CONDITION_KEY = "condition_capture"
CONDITION_MAX = c.MAX_WATCHES + c.LAPSED_MAX
# HAMCP-750 (C1a, design G20): present only in a v3 slot, and then never
# empty; one row per active or lapsed watch with a path_filter, by watch ID.
FILTER_KEY = "watch_filter"
FILTER_ROW_KEYS = frozenset({"watch_id", "path_filter", "filter_failures"})
META_KEYS = frozenset({"watch_id", "priority", "renewed_at_ms"})
_SHA256 = re.compile(r"[0-9a-f]{64}")
LAPSED_KEYS = frozenset({
    "watch_id", "automation_id", "mode", "priority", "created_at_ms", "expired_at_ms",
    "reason", "captured_count",
})


class StoreError(RuntimeError):
    """Fixed diagnostic only; no storage payload or exception reflection."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def empty_index():
    return {"model": c.MODEL, "snapshots": [], "watches": [],
            "quarantine": {"entries": [], "dropped": 0}}


def empty_state():
    return {"overflow": [], "watch_meta": [], "lapsed": [], "lapsed_dropped": 0, "snapshots": []}


def empty_lifecycle():
    return {"watch_meta": [], "lapsed": [], "lapsed_dropped": 0, CONDITION_KEY: [], FILTER_KEY: []}


def _text(value, limit, *, optional=False):
    if value is None and optional:
        return True
    return type(value) is str and 0 < len(value) <= limit


def _count(value):
    # Counters and millisecond epochs (2026 is about 1.8e12 ms).
    return type(value) is int and 0 <= value <= 10**15


def _match(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def _valid_snapshot(entry):
    return (type(entry) is dict and set(entry) == SNAPSHOT_KEYS
            and type(entry["snapshot_id"]) is str and c.SNAPSHOT_ID.fullmatch(entry["snapshot_id"])
            and _match(AUTOMATION_CONFIG_ID_PATTERN, entry["automation_id"])
            and _match(c.RUN_ID, entry["run_id"])
            and entry["origin"] in {"manual", "trace_watch"}
            and ((entry["origin"] == "manual" and entry["watch_id"] is None)
                 or (entry["origin"] == "trace_watch" and type(entry["watch_id"]) is str
                     and c.WATCH_ID.fullmatch(entry["watch_id"])))
            and _count(entry["captured_at_ms"]) and _match(c.CALLER, entry["captured_by"])
            and entry["completeness"] in {"complete", "partial"}
            and type(entry["bytes"]) is int and 0 < entry["bytes"] <= c.SNAPSHOT_BYTES
            and type(entry["sha256"]) is str and len(entry["sha256"]) == 64
            and all(_text(entry[k], 160, optional=True)
                    for k in ("state", "script_execution", "started_at")))


def _valid_watch(watch):
    return (type(watch) is dict and set(watch) == WATCH_KEYS
            and type(watch["watch_id"]) is str and c.WATCH_ID.fullmatch(watch["watch_id"])
            and _match(AUTOMATION_CONFIG_ID_PATTERN, watch["automation_id"])
            and watch["mode"] in c.WATCH_MODES
            and _count(watch["created_at_ms"]) and _count(watch["expires_at_ms"])
            # Identity fields are pattern-bound: a refusal returns the watch
            # list in error details, outside the strict response exit.
            and _match(c.CALLER, watch["caller_id"]) and _text(watch["request_id"], 128)
            and type(watch["seen_run_ids"]) is list and len(watch["seen_run_ids"]) <= c.MAX_SEEN_RUNS
            and all(type(r) is str and c.RUN_ID.fullmatch(r) for r in watch["seen_run_ids"])
            and type(watch["baseline_done"]) is bool
            and all(_count(watch[k]) for k in _COUNTERS)
            and (watch["last_poll_at_ms"] is None or _count(watch["last_poll_at_ms"])))


def _valid_stub(stub):
    return (type(stub) is dict and set(stub) == QUARANTINE_KEYS
            and type(stub["snapshot_id"]) is str and c.SNAPSHOT_ID.fullmatch(stub["snapshot_id"])
            and _match(AUTOMATION_CONFIG_ID_PATTERN, stub["automation_id"])
            and _match(c.RUN_ID, stub["run_id"])
            and _count(stub["quarantined_at_ms"]) and stub["reason"] in DAMAGE_REASONS
            and (stub["observed_bytes"] is None or _count(stub["observed_bytes"]))
            and (stub["observed_sha256"] is None
                 or (type(stub["observed_sha256"]) is str and len(stub["observed_sha256"]) == 64)))


def _valid_quarantine(value):
    return (type(value) is dict and set(value) == {"entries", "dropped"}
            and type(value["entries"]) is list and len(value["entries"]) <= c.QUARANTINE_MAX
            and all(_valid_stub(stub) for stub in value["entries"]) and _count(value["dropped"]))


def _valid_meta(meta):
    return (type(meta) is dict and set(meta) == META_KEYS
            and _match(c.WATCH_ID, meta["watch_id"]) and meta["priority"] in c.WATCH_PRIORITIES
            and (meta["renewed_at_ms"] is None or _count(meta["renewed_at_ms"])))


def _valid_lapsed(record):
    return (type(record) is dict and set(record) == LAPSED_KEYS
            and _match(c.WATCH_ID, record["watch_id"])
            and _match(AUTOMATION_CONFIG_ID_PATTERN, record["automation_id"])
            and record["mode"] in c.WATCH_MODES and record["priority"] in c.WATCH_PRIORITIES
            and _count(record["created_at_ms"]) and _count(record["expired_at_ms"])
            and record["reason"] in c.LAPSE_REASONS and _count(record["captured_count"]))


def _unique_snapshots(entries):
    ids = [e["snapshot_id"] for e in entries]
    runs = [(e["automation_id"], e["run_id"]) for e in entries]
    return len(set(ids)) == len(ids) and len(set(runs)) == len(runs)


def keep_order(entries):
    """Most valuable first: manual captures, then newest; ties by snapshot id."""

    return sorted(entries, key=lambda e: (e["origin"] != "manual", -e["captured_at_ms"],
                                          e["snapshot_id"]))


def v1_snapshot_ids(entries):
    """The entries ``index.json`` keeps: ``keep_order`` inside the v1 bounds.

    An entry that would pass the byte bound is skipped and a later, smaller
    one may still fit; the rule is deterministic for a given entry set.
    """

    kept, total = set(), 0
    for entry in keep_order(entries):
        if len(kept) >= c.V1_INDEX_MAX_SNAPSHOTS:
            break
        if total + entry["bytes"] <= c.V1_INDEX_MAX_BYTES:
            kept.add(entry["snapshot_id"])
            total += entry["bytes"]
    return kept


def _valid_filter_row(row):
    return (type(row) is dict and set(row) == FILTER_ROW_KEYS and _match(c.WATCH_ID, row["watch_id"])
            and c.valid_path_filter(row["path_filter"]) and type(row["filter_failures"]) is bool)


def validate_sidecar(value):
    """The closed slot shape; any other value is damage (reset, never trusted)."""

    if type(value) is dict and FILTER_KEY in value:
        rows = value[FILTER_KEY]
        if (value.get("model") != c.SIDECAR_MODEL_FILTER
                or type(rows) is not list or not 0 < len(rows) <= CONDITION_MAX
                or not all(_valid_filter_row(r) for r in rows)
                or [r["watch_id"] for r in rows] != sorted({r["watch_id"] for r in rows})):
            raise StoreError("store_invalid")
        inner = c.SIDECAR_MODEL_CONDITIONS if CONDITION_KEY in value else c.SIDECAR_MODEL
        validate_sidecar({key: (inner if key == "model" else item)
                          for key, item in value.items() if key != FILTER_KEY})
        return value
    if type(value) is dict and CONDITION_KEY in value:
        ids = value[CONDITION_KEY]
        if (set(value) != SIDECAR_KEYS | {CONDITION_KEY}
                or value["model"] != c.SIDECAR_MODEL_CONDITIONS
                or type(ids) is not list or not 0 < len(ids) <= CONDITION_MAX
                or not all(_match(c.WATCH_ID, i) for i in ids)
                or ids != sorted(set(ids))):
            raise StoreError("store_invalid")
        validate_sidecar({key: (c.SIDECAR_MODEL if key == "model" else item)
                          for key, item in value.items() if key != CONDITION_KEY})
        return value
    if (type(value) is not dict or set(value) != SIDECAR_KEYS
            or value["model"] != c.SIDECAR_MODEL
            or type(value["generation"]) is not int or not 0 < value["generation"] <= 10**15
            or type(value["index_sha256"]) is not str
            or _SHA256.fullmatch(value["index_sha256"]) is None
            or type(value["snapshots"]) is not list
            or len(value["snapshots"]) > c.MAX_SNAPSHOTS
            or not all(_valid_snapshot(e) for e in value["snapshots"])
            or not _unique_snapshots(value["snapshots"])
            or sum(e["bytes"] for e in value["snapshots"]) > c.STORE_BYTES
            or type(value["overflow"]) is not list or len(value["overflow"]) > c.MAX_WATCHES
            or not all(_valid_watch(w) for w in value["overflow"])
            or type(value["watch_meta"]) is not list or len(value["watch_meta"]) > c.MAX_WATCHES
            or not all(_valid_meta(m) for m in value["watch_meta"])
            or type(value["lapsed"]) is not list or len(value["lapsed"]) > c.LAPSED_MAX
            or not all(_valid_lapsed(r) for r in value["lapsed"])
            or not _count(value["lapsed_dropped"])):
        raise StoreError("store_invalid")
    for key in ("overflow", "watch_meta", "lapsed"):
        ids = [item["watch_id"] for item in value[key]]
        if len(set(ids)) != len(ids):
            raise StoreError("store_invalid")
    return value


def watch_order(watches, meta):
    """High priority first, then oldest; the first ten stay in the v1 index."""

    priority = {m["watch_id"]: m["priority"] for m in meta}
    return sorted(watches, key=lambda w: (priority.get(w["watch_id"], "normal") != "high",
                                          w["created_at_ms"], w["watch_id"]))


def validate_index(value):
    """The shipped v1 ``index.json`` rule, unchanged: at most 10 watches,
    200 snapshots and 32 MiB of summed entry bytes.

    HAMCP-296 keeps this the on-disk rule so that every index the new code
    writes is one the shipped reader accepts.
    """

    if (type(value) is not dict or set(value) != {"model", "snapshots", "watches", "quarantine"}
            or value["model"] != c.MODEL or type(value["snapshots"]) is not list
            or type(value["watches"]) is not list
            or len(value["snapshots"]) > c.V1_INDEX_MAX_SNAPSHOTS
            or len(value["watches"]) > c.V1_INDEX_MAX_WATCHES
            or not all(_valid_snapshot(e) for e in value["snapshots"])
            or not all(_valid_watch(w) for w in value["watches"])
            or not _valid_quarantine(value["quarantine"])):
        raise StoreError("store_invalid")
    ids = [e["snapshot_id"] for e in value["snapshots"]]
    runs = [(e["automation_id"], e["run_id"]) for e in value["snapshots"]]
    watched = [w["automation_id"] for w in value["watches"]]
    if (len(set(ids)) != len(ids) or len(set(runs)) != len(runs)
            or len(set(watched)) != len(watched)
            or sum(e["bytes"] for e in value["snapshots"]) > c.V1_INDEX_MAX_BYTES):
        raise StoreError("store_invalid")
    return value


class TraceSnapshotStore:
    """One namespace under the governance disk boundary; one writer at a time."""

    def __init__(self, root):
        self.root = Path(root) / c.MODEL
        self.records = self.root / "records"
        self.quarantine_root = self.root / "quarantine"
        self.index_path = self.root / "index.json"
        self.slot_paths = tuple(self.root / name for name in SIDECAR_SLOTS)
        self.fault_hook = None
        self.commit_unknown = False
        # What the last load or successful write left on disk: the index
        # bytes, the committed slot, the highest generation and the
        # committed state. ``None`` after a failed write: reread before
        # the next one.
        self._disk = None
        # Set when a damaged or unbound sidecar slot was ignored (process life).
        self.lifecycle_reset = False

    def _inject(self, stage):
        if self.fault_hook is not None:
            self.fault_hook(stage)

    def _check_namespace(self):
        for path in (self.root, self.records, self.quarantine_root):
            if path.is_symlink():
                raise StoreError("store_invalid")

    @contextmanager
    def transaction(self):
        """Nonblocking exclusive ownership; a second owner is refused, not queued."""

        fd = None
        try:
            if self.commit_unknown:
                raise StoreError("store_unavailable")
            if self.root.parent.is_symlink():
                raise StoreError("store_invalid")
            self._check_namespace()
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.records.mkdir(exist_ok=True, mode=0o700)
            self._check_namespace()
            fd = os.open(self.root / ".transaction.lock",
                         os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StoreError("store_busy") from None
        except StoreError:
            if fd is not None:
                os.close(fd)
            raise
        except (OSError, ValueError, RecursionError):
            if fd is not None:
                os.close(fd)
            raise StoreError("store_unavailable") from None
        # Another owner may have written since: reread under the lock.
        self._disk = None
        try:
            yield self
        finally:
            os.close(fd)

    def _read_regular(self, path, limit):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise StoreError("store_invalid") from None
            raise
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise StoreError("store_invalid")
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise StoreError("store_invalid")
        return raw

    def _load_v1_index(self):
        """``(index, raw)``; ``raw`` is ``None`` when there is no index file."""

        try:
            raw = self._read_regular(self.index_path, c.INDEX_BYTES)
            if raw is None:
                return empty_index(), None
            return validate_index(json.loads(raw)), raw
        except StoreError:
            raise
        except (ValueError, TypeError, RecursionError, OverflowError):
            raise StoreError("store_invalid") from None
        except OSError:
            raise StoreError("store_unavailable") from None

    def _read_slots(self, index_raw):
        """The committed sidecar slot for ``index_raw``, or none.

        A slot counts only when it is valid and names the sha256 of the
        index bytes on disk; of two such slots the higher generation wins. A
        slot written by a transaction whose index write never happened names
        other bytes and is ignored, so its state is never combined with the
        prior index. Damage, or slots none of which is bound to the index
        (a downgraded server rewrote it), resets the sidecar state, never
        blocks the store; an I/O error refuses. Damage to either slot resets
        even when the other is valid and bound (Codex D1): a sidecar-only
        commit binds both slots to the same index bytes, so the damaged slot
        may hold the newer state, and loading the other would undo a
        completed watch change.
        """

        digest = c.sha256(index_raw or b"")
        valid, present, damaged = {}, False, False
        for slot, path in enumerate(self.slot_paths):
            try:
                raw = self._read_regular(path, c.SIDECAR_BYTES)
            except StoreError:
                present = damaged = True
                continue
            except OSError:
                raise StoreError("store_unavailable") from None
            if raw is None:
                continue
            present = True
            try:
                valid[slot] = validate_sidecar(json.loads(raw))
            except (StoreError, ValueError, TypeError, RecursionError, OverflowError):
                damaged = True
        bound = [(value["generation"], slot) for slot, value in valid.items()
                 if value["index_sha256"] == digest]
        committed = max(bound)[1] if bound and not damaged else None
        if damaged or (present and committed is None):
            self.lifecycle_reset = True
        state = empty_state()
        if committed is not None:
            state = {key: valid[committed][key] for key in STATE_KEYS}
            for key in (CONDITION_KEY, FILTER_KEY):
                if key in valid[committed]:
                    state[key] = valid[committed][key]
        return state, {
            "index_raw": index_raw, "committed": committed, "present": present,
            "generation": max((value["generation"] for value in valid.values()), default=0),
            "state_raw": c.canonical(state) if committed is not None else None,
        }

    def _merge_overflow(self, index, entries):
        """Append sidecar snapshot entries the v1 index does not name; True if any was dropped.

        The v1 entries win over a sidecar entry with the same snapshot or
        run (only possible after outside damage). A sidecar entry whose
        record file is absent is dropped; past the overall caps the least
        valuable sidecar entries in ``keep_order`` are dropped and their
        files go at the next tidy.
        """

        snapshots = index["snapshots"]
        ids = {e["snapshot_id"] for e in snapshots}
        ids.update(q["snapshot_id"] for q in index["quarantine"]["entries"])
        runs = {(e["automation_id"], e["run_id"]) for e in snapshots}
        candidates = [e for e in entries
                      if e["snapshot_id"] not in ids and (e["automation_id"], e["run_id"]) not in runs]
        dropped = len(candidates) != len(entries)
        if not candidates:
            return dropped
        committed, _ = self.record_files()
        present = [e for e in candidates if e["snapshot_id"] in committed]
        dropped = dropped or len(present) != len(candidates)
        count, size = len(snapshots), sum(e["bytes"] for e in snapshots)
        kept = set()
        for entry in keep_order(present):
            if count < c.MAX_SNAPSHOTS and size + entry["bytes"] <= c.STORE_BYTES:
                kept.add(entry["snapshot_id"])
                count += 1
                size += entry["bytes"]
            else:
                dropped = True
        snapshots.extend(e for e in present if e["snapshot_id"] in kept)
        return dropped

    def load_index(self):
        """The merged in-memory index: v1 watches, then sidecar overflow watches.

        ``index["lifecycle"]`` carries priority, renewal and lapsed records.
        The sidecar state is the one committed with the index on disk
        (``_read_slots``), so the two always come from one transaction. The
        v1 rows still win over a sidecar copy of the same watch, automation
        or snapshot, and rows past the cap are recorded as lapsed; both are
        only possible after outside damage.
        """

        index, raw = self._load_v1_index()
        state, self._disk = self._read_slots(raw)
        dropped = self._merge_overflow(index, state["snapshots"])
        watches = list(index["watches"])
        ids = {w["watch_id"] for w in watches}
        automations = {w["automation_id"] for w in watches}
        recovered = []
        for row in state["overflow"]:
            if row["watch_id"] in ids or row["automation_id"] in automations:
                dropped = True
                continue
            if len(watches) >= c.MAX_WATCHES:
                recovered.append(row)
                continue
            watches.append(row)
            ids.add(row["watch_id"])
            automations.add(row["automation_id"])
        index["watches"] = watches
        lifecycle = {key: state[key] for key in ("watch_meta", "lapsed", "lapsed_dropped")}
        lifecycle["watch_meta"] = [m for m in lifecycle["watch_meta"] if m["watch_id"] in ids]
        known = ids | {r["watch_id"] for r in lifecycle["lapsed"]}
        lifecycle[CONDITION_KEY] = [i for i in state.get(CONDITION_KEY, []) if i in known]
        lifecycle[FILTER_KEY] = [r for r in state.get(FILTER_KEY, []) if r["watch_id"] in known]
        lifecycle["recovered"] = recovered
        if dropped:
            # Rewrite the sidecar without the dropped entries.
            lifecycle["dirty"] = True
        index["lifecycle"] = lifecycle
        return index

    def _replace(self, raw, target, stage, *, commit_point=False):
        """Write ``raw`` to ``target`` atomically.

        Past the rename of a commit point (``commit_point``) a failure
        leaves the outcome unknown: the store refuses every later
        transaction (``commit_unknown``) until a restart reloads it.
        """

        temporary = target.parent / (".pending-" + uuid.uuid4().hex)
        replaced = False
        try:
            self._inject("before_" + stage)
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            replaced = True
            self._inject("after_" + stage)
            directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except (OSError, ValueError, RecursionError):
            if replaced and commit_point:
                self.commit_unknown = True
            raise StoreError("store_unavailable") from None
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def _slot_raw(self, generation, index_raw, state):
        model = (c.SIDECAR_MODEL_FILTER if FILTER_KEY in state
                 else c.SIDECAR_MODEL_CONDITIONS if CONDITION_KEY in state else c.SIDECAR_MODEL)
        value = validate_sidecar({"model": model, "generation": generation,
                                  "index_sha256": c.sha256(index_raw or b""), **state})
        raw = c.canonical(value)
        if len(raw) > c.SIDECAR_BYTES:
            raise StoreError("store_invalid")
        return raw

    def write_index(self, index):
        """Commit the index and its sidecar state as one transaction.

        ``index.json`` gets the ten first watches in ``watch_order`` and the
        snapshot entries ``v1_snapshot_ids`` selects (at most 200 and 32 MiB);
        the sidecar state gets everything else. The state goes to the slot
        that does not hold the committed state, bound to the new index
        bytes, and then the index is replaced: the index rename is the
        commit point. Before it, a load still pairs the old index with the
        old slot; after it, the new index with the new slot. When the index
        bytes do not change, the slot rename is the commit point. With no
        committed slot yet, an empty state bound to the current index is
        written first, so a failed first write never reads as a reset.
        """

        lifecycle = index.get("lifecycle") or empty_lifecycle()
        watches = index["watches"]
        snapshots = index["snapshots"]
        if (len(watches) > c.MAX_WATCHES
                or len({w["automation_id"] for w in watches}) != len(watches)
                or len(snapshots) > c.MAX_SNAPSHOTS
                or sum(e["bytes"] for e in snapshots) > c.STORE_BYTES
                or not _unique_snapshots(snapshots)):
            raise StoreError("store_invalid")
        ids = {w["watch_id"] for w in watches}
        meta = [m for m in lifecycle.get("watch_meta", []) if m["watch_id"] in ids]
        ordered = watch_order(watches, meta)
        keep = v1_snapshot_ids(snapshots)
        v1 = {key: index[key] for key in ("model", "quarantine")}
        v1["snapshots"] = [e for e in snapshots if e["snapshot_id"] in keep]
        v1["watches"] = ordered[:c.V1_INDEX_MAX_WATCHES]
        raw = c.canonical(validate_index(v1))
        if len(raw) > c.INDEX_BYTES:
            raise StoreError("store_invalid")
        state = {"overflow": ordered[c.V1_INDEX_MAX_WATCHES:], "watch_meta": meta,
                 "lapsed": list(lifecycle.get("lapsed", [])),
                 "lapsed_dropped": lifecycle.get("lapsed_dropped", 0),
                 "snapshots": [e for e in snapshots if e["snapshot_id"] not in keep]}
        # HAMCP-546 (PR C): only flags of watches this state still names, and
        # the key only when one is left, so a default-mode state is v1 bytes.
        known = ids | {r["watch_id"] for r in state["lapsed"]}
        flagged = sorted({i for i in lifecycle.get(CONDITION_KEY, []) if i in known})
        if flagged:
            state[CONDITION_KEY] = flagged
        # HAMCP-750 (C1a): the same for filters, so a state with none is v2 or v1 bytes.
        filters = sorted((r for r in lifecycle.get(FILTER_KEY, []) if r["watch_id"] in known),
                         key=lambda r: r["watch_id"])
        if filters:
            state[FILTER_KEY] = filters
        state_raw = c.canonical(state)
        disk = self._disk
        if disk is None:
            _, disk = self._read_slots(self._load_v1_index()[1])
        self._disk = None
        committed, generation = disk["committed"], disk["generation"]
        index_changed = raw != disk["index_raw"]
        if (disk["present"] or state_raw != c.canonical(empty_state())) and (
                index_changed or state_raw != disk["state_raw"]):
            base = None
            if committed is None:
                base, generation = 0, generation + 1
                base_raw = self._slot_raw(generation, disk["index_raw"], empty_state())
            target, generation = 1 - (base if committed is None else committed), generation + 1
            slot_raw = self._slot_raw(generation, raw, state)
            if base is not None:
                self._replace(base_raw, self.slot_paths[base], "sidecar_base")
            self._replace(slot_raw, self.slot_paths[target], "sidecar",
                          commit_point=not index_changed)
            disk = {**disk, "committed": target, "generation": generation,
                    "present": True, "state_raw": state_raw}
            if not index_changed:
                self._disk = disk
                return
        self._replace(raw, self.index_path, "index", commit_point=True)
        self._disk = {**disk, "index_raw": raw}

    def write_record(self, snapshot_id, raw):
        if not c.SNAPSHOT_ID.fullmatch(snapshot_id) or len(raw) > c.SNAPSHOT_BYTES:
            raise StoreError("store_invalid")
        self._replace(raw, self.records / (snapshot_id + ".json"), "record")

    def read_record(self, entry):
        """``(record, None)``, or ``(None, damage)`` for a damaged record.

        ``damage`` holds only the fixed reason and the observed length and
        digest; the damaged bytes are never parsed into a response or kept.
        """

        path = self.records / (entry["snapshot_id"] + ".json")
        try:
            raw = self._read_regular(path, c.SNAPSHOT_BYTES)
        except StoreError:
            return None, {"reason": "unreadable", "observed_bytes": None, "observed_sha256": None}
        except OSError:
            raise StoreError("store_unavailable") from None
        if raw is None:
            return None, {"reason": "missing", "observed_bytes": None, "observed_sha256": None}
        observed = {"observed_bytes": len(raw), "observed_sha256": c.sha256(raw)}
        if len(raw) != entry["bytes"] or observed["observed_sha256"] != entry["sha256"]:
            return None, {"reason": "digest_mismatch", **observed}
        try:
            record = json.loads(raw)
        except (ValueError, RecursionError):
            return None, {"reason": "invalid_record", **observed}
        if (type(record) is not dict or record.get("model") != c.RECORD_MODEL
                or record.get("snapshot_id") != entry["snapshot_id"]):
            return None, {"reason": "invalid_record", **observed}
        return record, None

    def remove_record(self, snapshot_id):
        try:
            (self.records / (snapshot_id + ".json")).unlink(missing_ok=True)
        except OSError:
            raise StoreError("store_unavailable") from None

    def record_files(self):
        """Committed record names and abandoned temporaries, for the sweep."""

        try:
            names = os.listdir(self.records)
        except FileNotFoundError:
            return set(), []
        except OSError:
            raise StoreError("store_unavailable") from None
        committed = {name[:-5] for name in names
                     if name.endswith(".json") and c.SNAPSHOT_ID.fullmatch(name[:-5])}
        pending = [name for name in names if name.startswith(".pending-")]
        return committed, pending

    def remove_pending(self, name):
        try:
            (self.records / name).unlink(missing_ok=True)
        except OSError:
            raise StoreError("store_unavailable") from None
