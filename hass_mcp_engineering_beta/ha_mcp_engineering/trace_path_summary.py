"""HAMCP-446: a bounded path summary of an already-sanitized trace.

The three trace gets (``get_automation_trace``, ``get_trace_snapshot`` and
``get_script_trace``) answer ``view="summary"`` by default and keep the 2.11.0
body under ``view="full"``. This module is the summary: a pure projection of
the value ``trace_normalization.sanitize_trace_detail`` returned, so it adds no
sanitization rule and needs no stored field (design section 2.1).

What it keeps is a closed allowlist of structural keys with fixed value types
(design section 2.2). A value of the wrong type is dropped and counted in
``integrity.rejected_values``; a key outside the allowlist is counted, never
named; a string longer than its bound is shortened and counted. Values that
can carry personal data or rendered text (changed variable VALUES, service
data, event data, wait variables, stop text, condition details, config,
blueprint inputs, context) stay in the full view only (section 2.3).

Core shapes cited at Home Assistant 2026.11.3 (``92da9f15``):
``helpers/trace.py`` ``TraceElement.as_dict`` (element keys) and
``trace_append_element`` (one list per path, oldest dropped at the cap);
``helpers/script.py`` (result keys, ``ACTION_TRACE_NODE_MAX_LEN`` 20);
``helpers/condition/tracing.py`` (condition results, no cap);
``components/automation/entity.py`` (trigger variables, not-triggered result);
``helpers/trigger/models.py`` (``{"reason", "data"}``).
"""

from __future__ import annotations

from datetime import datetime
import json
from typing import Any, Callable, Iterable

from . import paging
from .errors import ErrorCode, GovernanceError
from .incident_logs.cursor import CursorCodec


VIEWS = ("summary", "full")
DEFAULT_VIEW = "summary"
ERROR_CHARS = 500
TEXT_CHARS = 200
PATH_CHARS = 255
NAME_CHARS = 64
TIMESTAMP_CHARS = 64
MAX_VARIABLE_NAMES = 10
# Past this many stored entries for one path, the first and last
# ``COLLAPSE_KEEP`` are listed and the rest reported as ``collapsed``.
COLLAPSE_AFTER = 6
COLLAPSE_KEEP = 3
# Core keeps only the newest 20 elements of an action path
# (``helpers/script.py`` ``ACTION_TRACE_NODE_MAX_LEN``); condition paths are
# not capped (``helpers/condition/tracing.py`` ``condition_trace_append``).
ACTION_ELEMENT_CAP = 20
PAGE_BYTES = 40_000
# Every not-triggered reason Core reports (``helpers/trigger/entity_trigger.py``
# and the numeric-state trigger); any other value reads "unrecognized".
NOT_TRIGGERED_REASONS = frozenset({
    "threshold_entity_not_found", "threshold_unit_not_supported",
    "threshold_value_not_numeric", "entity_unit_not_supported",
    "entity_value_not_numeric",
})
CHOICE_WORDS = frozenset({"default", "then", "else"})
# ``TraceElement.as_dict`` keys.
ELEMENT_KEYS = frozenset({"path", "timestamp", "child_id", "changed_variables", "error",
                          "template_errors", "result"})
# Every ``trace_set_result`` / ``trace_update_result`` key ``helpers/script.py``
# writes. Those not projected (``running_script``, ``event_data``,
# ``conversation_response``) are full view only.
ACTION_RESULT_KEYS = frozenset({"choice", "result", "enabled", "delay", "done", "wait", "timeout",
                                "stop", "error", "params", "running_script", "event", "event_data",
                                "scene", "conversation_response"})
TRIGGER_RESULT_KEYS = frozenset({"reason", "data"})
_CONDITION_SEGMENTS = frozenset({"condition", "conditions", "while", "until"})
_CHOOSE_SEGMENTS = ("choose", "default")
_IF_SEGMENTS = ("if", "then", "else")


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def _size(value: Any) -> int:
    # The tools render with json.dumps defaults (ensure_ascii, ", " and ": "),
    # so this counts the bytes a client receives for the page.
    return len(json.dumps(value, ensure_ascii=True, default=str))


def is_view(value: Any) -> bool:
    return type(value) is str and value in VIEWS


class _Tally:
    def __init__(self) -> None:
        self.counts = {"unknown_result_keys": 0, "unknown_element_keys": 0, "unknown_kinds": 0,
                       "rejected_values": 0, "truncated_strings": 0}

    def add(self, key: str, amount: int = 1) -> None:
        self.counts[key] += amount

    def text(self, value: Any, limit: int) -> str | None:
        """A bounded string; any other non-null type is rejected and counted."""

        if value is None:
            return None
        if type(value) is not str:
            self.add("rejected_values")
            return None
        if len(value) > limit:
            self.add("truncated_strings")
            return value[:limit]
        return value

    def flag(self, value: Any) -> bool | None:
        if value is None or type(value) is bool:
            return value
        self.add("rejected_values")
        return None


def _instant(value: Any) -> datetime | None:
    if type(value) is not str or len(value) > TIMESTAMP_CHARS:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _millis(start: datetime | None, end: datetime | None) -> int | None:
    if start is None or end is None:
        return None
    return round((end - start).total_seconds() * 1000)


def kind_of(path: str) -> str:
    """``trigger``, ``condition``, ``action`` or ``unknown`` from a Core path.

    Roots: ``trigger`` (``trigger/<idx>``, or bare ``trigger`` for a trigger
    with no index), ``condition`` (an automation's own conditions), and
    ``action`` (automation) or ``sequence`` (script) for the action tree. A
    segment ``condition``/``conditions``/``while``/``until`` followed by an
    index puts the element in a condition (choose options, if, repeat).
    """

    segments = path.split("/")
    root = segments[0]
    if root == "trigger":
        return "trigger"
    if root == "condition":
        return "condition"
    if root not in ("action", "sequence"):
        return "unknown"
    for position, segment in enumerate(segments[1:-1], start=1):
        if segment in _CONDITION_SEGMENTS and segments[position + 1].isdigit():
            return "condition"
    return "action"


def _test_result(key: str) -> bool:
    """Whether ``key`` is where Core records the result of a branch test.

    Core 2026.12.2 ``helpers/script.py`` ``_test_conditions`` appends the
    test's own element at the current path: ``choose/<idx>`` for every option
    tested, taken or not, ``if``, and ``repeat`` for a while or until.
    """

    segments = key.split("/")
    if segments[-1] in ("if", "repeat"):
        return True
    return len(segments) > 2 and segments[-2] == "choose" and segments[-1].isdigit()


def reached_keys(trace: Any) -> list[str]:
    """HAMCP-750 (C1a): the trace keys of steps a run reached, in Core's order.

    ``trace`` is Core's path-to-elements mapping. A condition key (a choose
    option's or an if's conditions, a repeat's while or until, the
    automation's own conditions) is a test the run evaluated, not a step it
    reached, so it is left out (design G16); so is the key holding that
    test's result (a choose option, ``if``, ``repeat``; HAMCP750-R1-01), and
    a key of no known root. A taken branch whose sequence is empty leaves no
    key under it. Anything but a mapping reached nothing.
    """

    if not isinstance(trace, dict):
        return []
    return [key for key in trace if isinstance(key, str)
            and kind_of(key) in ("trigger", "action") and not _test_result(key)]


def reaches(trace: Any, path_filter: Iterable[str]) -> bool:
    """HAMCP-750 (C1a): whether a reached step is a filter path or under it, by whole segments."""

    paths = tuple(path_filter)
    return any(key == path or key.startswith(path + "/")
               for key in reached_keys(trace) for path in paths)


def _structure(paths: Iterable[str]) -> dict[str, str]:
    """Each path that has choose or if children: ``choose`` or ``if``."""

    found: dict[str, str] = {}
    for path in paths:
        segments = path.split("/")
        for position in range(1, len(segments)):
            segment = segments[position]
            if segment in _CHOOSE_SEGMENTS or segment in _IF_SEGMENTS:
                parent = "/".join(segments[:position])
                found.setdefault(parent, "choose" if segment in _CHOOSE_SEGMENTS else "if")
    return found


def _choice(value: Any, tally: _Tally) -> int | str | None:
    if value is None:
        return None
    if type(value) is int and value >= 0:
        return value
    if type(value) is str and value in CHOICE_WORDS:
        return value
    tally.add("rejected_values")
    return None


def _number(value: Any, tally: _Tally) -> float | int | None:
    if value is None:
        return None
    if type(value) in (int, float):
        return value
    tally.add("rejected_values")
    return None


def _action_fields(result: dict[str, Any], tally: _Tally) -> dict[str, Any]:
    tally.add("unknown_result_keys", sum(1 for key in result if key not in ACTION_RESULT_KEYS))
    row: dict[str, Any] = {}
    if "choice" in result:
        choice = _choice(result["choice"], tally)
        if choice is not None:
            row["choice"] = choice
    if "result" in result:
        row["result"] = tally.flag(result["result"])
    if "enabled" in result:
        enabled = tally.flag(result["enabled"])
        if enabled is False:
            row["enabled"] = False
    if "delay" in result:
        row["delay"] = {"seconds": _number(result["delay"], tally),
                        "done": tally.flag(result.get("done"))}
    if "wait" in result:
        # A wait without a timeout key never timed out or was not marked (C-7a).
        row["wait"] = {"timeout": tally.flag(result.get("timeout"))}
    if "stop" in result:
        row["stop"] = {"error": tally.flag(result.get("error"))}
    params = result.get("params")
    if params is not None:
        if isinstance(params, dict) and type(params.get("domain")) is str and type(params.get("service")) is str:
            row["service"] = tally.text(f"{params['domain']}.{params['service']}", TEXT_CHARS)
        else:
            tally.add("rejected_values")
    if "event" in result:
        row["event"] = tally.text(result["event"], TEXT_CHARS)
    if "scene" in result:
        row["scene"] = tally.text(result["scene"], PATH_CHARS)
    return row


def _row(path: str, kind: str, element: Any, start: datetime | None, tally: _Tally) -> dict[str, Any]:
    row: dict[str, Any] = {"path": tally.text(path, PATH_CHARS), "kind": kind}
    if not isinstance(element, dict):
        tally.add("rejected_values")
        return row
    tally.add("unknown_element_keys", sum(1 for key in element if key not in ELEMENT_KEYS))
    stamp = tally.text(element.get("timestamp"), TIMESTAMP_CHARS)
    row["at"] = stamp
    row["offset_ms"] = _millis(start, _instant(stamp))
    result = element.get("result")
    if result is not None and not isinstance(result, dict):
        tally.add("rejected_values")
        result = None
    if kind == "condition" and result is not None:
        # Core's other condition keys (state, wanted_state, entities, ...) are
        # full view only and expected, so not counted as unknown.
        if "result" in result:
            row["result"] = tally.flag(result["result"])
    elif kind == "action" and result is not None:
        row.update(_action_fields(result, tally))
    elif kind == "trigger" and result is not None:
        tally.add("unknown_result_keys", sum(1 for key in result if key not in TRIGGER_RESULT_KEYS))
        if "reason" in result:
            reason = result["reason"]
            row["not_triggered_reason"] = (reason if type(reason) is str and reason in NOT_TRIGGERED_REASONS
                                           else "unrecognized")
    elif result is not None:
        tally.add("unknown_result_keys", len(result))
    child = element.get("child_id")
    if child is not None:
        if isinstance(child, dict):
            row["child"] = {"domain": tally.text(child.get("domain"), NAME_CHARS),
                            "item_id": tally.text(child.get("item_id"), PATH_CHARS)}
        else:
            tally.add("rejected_values")
    if "error" in element:
        row["error"] = tally.text(element["error"], ERROR_CHARS)
    errors = element.get("template_errors")
    if errors is not None:
        if isinstance(errors, list):
            row["template_error_count"] = len(errors)
        else:
            tally.add("rejected_values")
    changed = element.get("changed_variables")
    if changed is not None:
        if isinstance(changed, dict):
            names = [name for name in changed if type(name) is str]
            tally.add("rejected_values", len(changed) - len(names))
            row["changed_variable_names"] = [tally.text(name, NAME_CHARS)
                                             for name in names[:MAX_VARIABLE_NAMES]]
            if len(names) > MAX_VARIABLE_NAMES:
                row["changed_variable_count"] = len(names)
        else:
            tally.add("rejected_values")
    return row


def _trigger(steps: list[tuple[str, list[Any]]], fallback: Any, tally: _Tally) -> dict[str, Any] | None:
    """The trigger that fired: from the trigger element's variables, else Core's description."""

    for path, entries in steps:
        if kind_of(path) != "trigger" or not entries:
            continue
        element = entries[-1]
        changed = element.get("changed_variables") if isinstance(element, dict) else None
        variables = changed.get("trigger") if isinstance(changed, dict) else None
        trigger = {"path": tally.text(path, PATH_CHARS)}
        if isinstance(variables, dict):
            for key in ("idx", "id", "alias", "description"):
                trigger[key] = tally.text(variables.get(key), TEXT_CHARS)
        else:
            trigger.update(idx=None, id=None, alias=None, description=None)
        if trigger["description"] is None:
            trigger["description"] = tally.text(fallback, TEXT_CHARS)
        return trigger
    if fallback is None:
        return None
    return {"path": None, "idx": None, "id": None, "alias": None,
            "description": tally.text(fallback, TEXT_CHARS)}


def _branch(row: dict[str, Any], structure: dict[str, str]) -> dict[str, Any] | None:
    shape = structure.get(row.get("path"))
    choice = row.get("choice")
    if shape is None and choice is None:
        return None
    if shape is None:
        shape = "if" if choice in ("then", "else") else "choose"
    branch = {"path": row["path"], "kind": shape, "choice": choice, "offset_ms": row.get("offset_ms")}
    if "entry" in row:
        branch["entry"] = row["entry"]
    return branch


def steps_from_detail(detail: Any) -> list[tuple[str, list[Any]]]:
    """Core's ``trace`` mapping (path to elements) from a sanitized extended dict."""

    trace = detail.get("trace") if isinstance(detail, dict) else None
    if not isinstance(trace, dict):
        return []
    return [(path, entries if isinstance(entries, list) else [entries]) for path, entries in trace.items()]


def steps_from_record(record: Any) -> list[tuple[str, list[Any]]]:
    """A snapshot record's ``trace.steps`` (``[[path, entries], ...]``)."""

    trace = record.get("trace") if isinstance(record, dict) else None
    steps = trace.get("steps") if isinstance(trace, dict) else None
    found = []
    for item in steps if isinstance(steps, list) else []:
        if isinstance(item, list) and len(item) == 2:
            path, entries = item
            found.append((path, entries if isinstance(entries, list) else [entries]))
    return found


def summarize(*, steps: list[tuple[str, list[Any]]], run: dict[str, Any], trigger_text: Any,
              partial: bool, with_trigger: bool = True) -> dict[str, Any]:
    """The whole (unpaged) summary of one run.

    ``run`` holds the identity and outcome fields already read from the
    trace header (strings are bounded here); ``trigger_text`` is Core's
    top-level trigger description, used when no trigger element names one.
    """

    tally = _Tally()
    start = _instant(run.get("started_at"))
    finish = _instant(run.get("finished_at"))
    run_view: dict[str, Any] = {}
    for key, value in run.items():
        if key in ("error",):
            run_view[key] = tally.text(value, ERROR_CHARS)
        elif key == "not_triggered":
            run_view[key] = value is True
        elif key in ("source", "snapshot_id", "captured_at") or value is None or type(value) is str:
            run_view[key] = tally.text(value, PATH_CHARS) if key != "source" else value
        else:
            tally.add("rejected_values")
            run_view[key] = None
    run_view["duration_ms"] = _millis(start, finish)
    valid = [(path, entries) for path, entries in steps if type(path) is str]
    tally.add("rejected_values", len(steps) - len(valid))
    structure = _structure(path for path, _ in valid)
    rows: list[dict[str, Any]] = []
    elements = shown = 0
    for path, entries in valid:
        kind = kind_of(path)
        if kind == "unknown":
            tally.add("unknown_kinds", len(entries))
        count = len(entries)
        elements += count
        if count > COLLAPSE_AFTER:
            positions = list(range(COLLAPSE_KEEP)) + [None] + list(range(count - COLLAPSE_KEEP, count))
        else:
            positions = list(range(count))
        for position in positions:
            if position is None:
                rows.append({"path": tally.text(path, PATH_CHARS), "kind": kind,
                             "collapsed": count - 2 * COLLAPSE_KEEP})
                continue
            row = _row(path, kind, entries[position], start, tally)
            if count > 1:
                multi = {"entry": position, "n": count}
                if kind == "action":
                    multi["capped"] = count >= ACTION_ELEMENT_CAP
                row = {**{key: row[key] for key in ("path", "kind")}, **multi,
                       **{key: value for key, value in row.items() if key not in ("path", "kind")}}
            rows.append(row)
            shown += 1
    branches = [branch for row in rows if row.get("kind") == "action" and "collapsed" not in row
                if (branch := _branch(row, structure)) is not None]
    summary: dict[str, Any] = {"view": "summary", "run": run_view}
    if with_trigger:
        summary["trigger"] = _trigger(valid, trigger_text, tally)
    summary["branches"] = branches
    summary["steps"] = rows
    summary["integrity"] = {"elements": elements, "elements_shown": shown, **tally.counts,
                            "partial": bool(partial)}
    return summary


def run_from_detail(detail: Any, *, id_key: str, item_id: Any, run_id: Any) -> dict[str, Any]:
    """The run fields of a sanitized Core extended dict (native and script gets).

    ``item_id`` and ``run_id`` must come from screened output, never from
    the caller's raw arguments.
    """

    detail = detail if isinstance(detail, dict) else {}
    timestamp = detail.get("timestamp") if isinstance(detail.get("timestamp"), dict) else {}
    return {id_key: item_id, "run_id": run_id, "state": detail.get("state"),
            "script_execution": detail.get("script_execution"),
            "started_at": timestamp.get("start"), "finished_at": timestamp.get("finish"),
            "last_step": detail.get("last_step"), "error": detail.get("error"),
            "not_triggered": detail.get("not_triggered") is True, "source": "core"}


def run_from_record(record: Any, *, snapshot_id: str, captured_at: str) -> dict[str, Any]:
    """The run fields of a stored snapshot record."""

    record = record if isinstance(record, dict) else {}
    run = record.get("run") if isinstance(record.get("run"), dict) else {}
    return {"automation_id": record.get("automation_id"), "run_id": record.get("run_id"),
            "state": run.get("state"), "script_execution": run.get("script_execution"),
            "started_at": run.get("started_at"), "finished_at": run.get("finished_at"),
            "last_step": run.get("last_step"), "error": run.get("error"),
            "not_triggered": run.get("not_triggered") is True, "source": "snapshot",
            "snapshot_id": snapshot_id, "captured_at": captured_at}


def summarize_detail(detail: Any, *, id_key: str, item_id: Any, run_id: Any, partial: bool,
                     with_trigger: bool = True) -> dict[str, Any]:
    return summarize(steps=steps_from_detail(detail),
                     run=run_from_detail(detail, id_key=id_key, item_id=item_id, run_id=run_id),
                     trigger_text=detail.get("trigger") if isinstance(detail, dict) else None,
                     partial=partial, with_trigger=with_trigger)


def summarize_record(record: Any, *, snapshot_id: str, captured_at: str, partial: bool) -> dict[str, Any]:
    run = record.get("run") if isinstance(record, dict) and isinstance(record.get("run"), dict) else {}
    return summarize(steps=steps_from_record(record),
                     run=run_from_record(record, snapshot_id=snapshot_id, captured_at=captured_at),
                     trigger_text=run.get("trigger"), partial=partial)


def paginate(summary: dict[str, Any], *, reserve: int, budget: int = PAGE_BYTES) -> list[dict[str, Any]]:
    """Deterministic greedy pages: branches first, then steps.

    Every page repeats ``view``, ``run``, ``trigger`` and ``integrity`` and
    fits ``budget`` bytes with ``reserve`` characters kept for its
    ``next_cursor``. Each page holds at least one row; every row is bounded
    far below a page, so a row that cannot fit an empty page is a defect.
    """

    head = {key: value for key, value in summary.items() if key not in ("branches", "steps", "integrity")}
    items = [("branches", row) for row in summary["branches"]] + [("steps", row) for row in summary["steps"]]

    def shell() -> dict[str, Any]:
        return {**head, "branches": [], "steps": [],
                "integrity": {**summary["integrity"], "page": {"index": 9999, "count": 9999},
                              "next_cursor": None}}

    base = _size(shell()) + reserve
    if base > budget:
        raise ValueError("trace summary page header exceeds the page bound")
    pages: list[dict[str, Any]] = []
    current, used = shell(), 0
    for field, row in items:
        size = _size(row) + 2  # the row and its ", " separator
        if base + size > budget:
            raise ValueError("trace summary row exceeds the page bound")
        if used and base + used + size > budget:
            pages.append(current)
            current, used = shell(), 0
        current[field].append(row)
        used += size
    pages.append(current)
    for index, page in enumerate(pages):
        page["integrity"]["page"] = {"index": index, "count": len(pages)}
    return pages


def page(summary: dict[str, Any], index: int, *, reserve: int,
         cursor_for: Callable[[int], str]) -> dict[str, Any] | None:
    """Page ``index`` with its ``next_cursor``; ``None`` when no such page exists."""

    pages = paginate(summary, reserve=reserve)
    if not 0 <= index < len(pages):
        return None
    chosen = pages[index]
    if index + 1 < len(pages):
        chosen["integrity"]["next_cursor"] = cursor_for(index + 1)
    if _size(chosen) > PAGE_BYTES:
        raise ValueError("trace summary page exceeds the page bound")
    return chosen


def page_count(summary: dict[str, Any], *, reserve: int) -> int:
    return len(paginate(summary, reserve=reserve))


def branch_signature(summary: dict[str, Any]) -> tuple[Any, ...]:
    """What makes two runs the same path: outcome, last step and every branch taken."""

    run = summary.get("run") or {}
    return (run.get("script_execution"), run.get("last_step"),
            tuple((branch.get("path"), branch.get("choice")) for branch in summary.get("branches") or []))


MAX_PATH_CHOICES = 10


def path_digest(summary: dict[str, Any]) -> dict[str, Any]:
    """The per-row ``path`` of ``list_trace_snapshots(include_path=true)`` (D10, C-5)."""

    run = summary.get("run") or {}
    branches = summary.get("branches") or []
    digest = {"script_execution": run.get("script_execution"), "last_step": run.get("last_step"),
              "choices": [{"path": branch.get("path"), "choice": branch.get("choice")}
                          for branch in branches[:MAX_PATH_CHOICES]]}
    if len(branches) > MAX_PATH_CHOICES:
        digest["choices_total"] = len(branches)
    return digest


# ---------------------------------------------------------------------------
# Signed summary pages for the two live gets (C-3)
# ---------------------------------------------------------------------------


def summary_query(codec: CursorCodec, *, tool: str, item_id: str, run_id: str) -> str:
    """The cursor's ``q``: the run it walks and the view, keyed."""

    return codec.fingerprint({"tool": tool, "item_id": item_id, "run_id": run_id, "view": "summary"})


def open_summary_cursor(codec: CursorCodec, cursor: str, query: str) -> paging.ListPosition:
    """``paging.open_cursor`` unchanged: integrity, expiry, fields, then the query."""

    return paging.open_cursor(codec, cursor, query)


def signed_page(codec: CursorCodec, summary: dict[str, Any], *, query: str,
                position: paging.ListPosition) -> dict[str, Any]:
    """The page ``position`` names, bound to this summary's keyed digest.

    The digest is ``s``: a continuation re-reads the trace, rebuilds the
    summary and is refused ``STALE_CURSOR`` when any byte of it differs
    (the run was evicted, replaced or re-sanitized differently), so pages of
    two different summaries are never joined. ``o`` is the page index.
    """

    digest = codec.digest("summary", canonical(summary).encode("ascii"))

    def encode(index: int) -> str:
        return codec.encode({"v": paging.CURSOR_VERSION, "q": query, "o": index, "s": digest})

    reserve = len(encode(9999))
    index = position.require_set(codec, digest, page_count(summary, reserve=reserve))
    chosen = page(summary, index, reserve=reserve, cursor_for=encode)
    if chosen is None:  # require_set bounded the index; a first page always exists
        raise GovernanceError(ErrorCode.INVALID_CURSOR, details={
            "feature": codec.feature, "reason": "integrity_or_format_invalid"})
    return chosen
