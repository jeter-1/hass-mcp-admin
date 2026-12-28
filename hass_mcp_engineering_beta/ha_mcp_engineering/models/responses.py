"""Typed, JSON-serializable response contracts for migrated beta tools."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import re
from typing import Any

from .. import secret_paths, secret_set
from ..f3.models import LOCK_KEY_PATTERN
from ..request_context import current_request_id
from ..sanitization import (
    bare_token_spans,
    joined_spans,
    overlapping_spans,
    spaceless,
    wrapped_forms,
    wrapped_spans,
)

MAX_CHARS = 60_000


@dataclass
class Timing:
    total_ms: float
    tool_ms: float | None = None
    home_assistant_ms: float | None = None
    home_assistant_cumulative_attempt_ms: float | None = None
    home_assistant_wall_clock_span_ms: float | None = None
    home_assistant_request_count: int = 0
    upstream_attempted: bool = False
    upstream_ms: float = 0.0
    upstream_wall_clock_span_ms: float = 0.0
    upstream_request_count: int = 0
    provider_operations_concurrent: bool = False
    retry_count: int = 0
    timeout_occurred: bool = False


@dataclass
class SuccessResponse:
    operation: str
    summary: str
    data: Any = None
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    timing: Timing | dict[str, Any] = field(default_factory=lambda: Timing(total_ms=0.0))
    request_id: str = field(default_factory=current_request_id)
    success: bool = field(default=True, init=False)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, limit: int = MAX_CHARS,
                keep_last: frozenset[tuple] = frozenset()) -> str:
        return dump_json(self.as_dict(), limit=limit, keep_last=keep_last)


@dataclass
class FailureResponse:
    operation: str
    error: str
    error_code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    retryable: bool = False
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    timing: Timing | dict[str, Any] = field(default_factory=lambda: Timing(total_ms=0.0))
    request_id: str = field(default_factory=current_request_id)
    success: bool = field(default=False, init=False)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, limit: int = MAX_CHARS) -> str:
        return dump_json(self.as_dict(), limit=limit)


# Compatibility alias retained for code that imported the scaffold model.
EngineeringResponse = SuccessResponse


# Reconciliation fields are retained only through known response branches.
# Untrusted configuration/evidence dictionaries are not interpreted as receipts.
_RECEIPT_BRANCHES = frozenset({
    "data", "details", "plan", "execution_task", "operational", "dispatch",
    "verification", "verification_summary", "target", "approval", "risk",
    "policy_decision", "canonical_summary", "failure_information", "rollback",
    "provider_attempts", "children", "metadata", "routing",
})
_RECEIPT_FACTS = frozenset({
    "operation", "request_id", "success", "error", "error_code", "retryable",
    "plan_id", "plan_hash", "task_id", "task_state", "state", "status",
    "outcome", "final_outcome", "terminal_outcome", "execution_outcome",
    "provider", "provider_identity", "provider_dispatch_occurred",
    "dispatch_count", "provider_attempt_count", "provider_response_received",
    "response_received", "dispatched", "verified", "verification_status",
    "redispatch_performed", "plan_created", "applied_at", "completed_at",
    "dispatched_at", "expires_at", "approved_at", "consumed_at",
    "bound_plan_hash", "apply_allowed", "execution_eligible",
    "execution_contract_complete", "consequence_evidence_complete",
    "physical_consequence", "level", "policy_class", "fallback",
    "fallback_occurred", "target_id", "target_type", "entity_id",
    "resource_id", "resource_type", "authoritative_lifecycle_field",
    "authoritative_verification_field", "status_is_legacy",
    "execution_request_id", "reason", "reason_code", "failure_category",
    "diagnostic_code", "error_category", "operation_id", "operation_hash",
    "dispatch_intent_recorded", "redispatch_prohibited", "authorization",
    # HAMCP-181 S9: the shared dispatch-facts qualifiers survive budgets.
    "dispatch_phase", "attempt_counts_basis", "attempt_count_scope",
    "intent_recorded", "changed_by_engineering", "dispatch_performed",
    "setter_call_not_sent", "provider_call_not_sent", "outcome_code",
    "result_text", "dispatched_at_basis", "dispatched_at_scope",
})

# HAMCP-181 S9: a dispatch counter is never emitted without its basis.
_DISPATCH_COUNTERS = ("provider_attempt_count", "dispatch_count", "attempt_count")
_COUNTER_BASIS = "attempt_counts_basis"
_MINIMAL_DISPATCH_FACTS = (
    "dispatch_phase", "attempt_counts_basis", "attempt_count_scope",
    "intent_recorded", "changed_by_engineering", "dispatch_performed",
    "setter_call_not_sent", "provider_call_not_sent", "outcome_code",
    "result_text", "dispatched_at_basis", "dispatched_at_scope",
)


def _receipt_paths(value: Any, path: tuple = ()) -> set[tuple]:
    paths = set()
    if isinstance(value, dict):
        for key, item in value.items():
            child = (*path, key)
            if (
                key in _RECEIPT_FACTS or key.endswith(("_hash", "_fingerprint"))
            ) and not isinstance(item, (dict, list)):
                paths.add(child)
            elif key in _RECEIPT_BRANCHES:
                paths.update(_receipt_paths(item, child))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            paths.update(_receipt_paths(item, (*path, index)))
    return paths


def _compact_json(value: Any) -> str:
    # ASCII escaping means the character bound also bounds exported UTF-8 bytes.
    return json.dumps(value, separators=(",", ":"), default=str)


def _retrieval(value: Any) -> list[dict[str, Any]]:
    """Suggest existing read-only operations, never a repeated mutation."""
    identities: dict[str, str] = {}
    for path in sorted(_receipt_paths(value), key=str):
        if path[-1] not in {"plan_id", "task_id"}:
            continue
        item = value
        for key in path:
            item = item[key]
        if isinstance(item, str):
            identities.setdefault(path[-1], item)
    reads = []
    if "task_id" in identities:
        reads.append({"tool": "get_execution_task",
                      "arguments": {"task_id": identities["task_id"]}})
    if "plan_id" in identities:
        reads.append({"tool": "get_change_plan",
                      "arguments": {"plan_id": identities["plan_id"],
                                    "page_size": 1},
                      "detail_sections": ["summary", "obligation_evidence",
                                          "downstream_profiles"]})
    return reads


def _logbook_receipt(value: dict[str, Any], limit: int) -> dict[str, Any]:
    """Minimum logbook envelope shared by admission sizing and final projection."""
    def mapping(item: Any) -> dict:
        return item if isinstance(item, dict) else {}

    receipt = {key: value[key] for key in ("operation", "request_id", "success", "data")
               if key in value}
    metadata = mapping(value.get("metadata"))
    receipt["metadata"] = {key: metadata[key] for key in ("routing", "source_coverage")
                           if key in metadata}
    routing = mapping(receipt["metadata"].get("routing"))
    receipt["metadata"]["routing"] = {key: routing[key] for key in ("provider", "fallback_occurred")
                                      if key in routing}
    coverage = receipt["metadata"].get("source_coverage")
    if isinstance(coverage, list):
        receipt["metadata"]["source_coverage"] = [
            {key: entry[key] for key in ("provider", "completeness", "fallback_occurred") if key in entry}
            for entry in coverage if isinstance(entry, dict)
        ]
    receipt["response_completeness"] = {
        "truncated": True, "reason": "response_size_limit", "limit_chars": limit,
        "notice": f"... [truncated at {limit} chars]",
    }
    return receipt


def logbook_data_limit(limit: int) -> int:
    """Available data bytes for the fixed native route's minimal public receipt.

    This sizes the existing provider envelope; it does not select or admit a
    provider. Complete is the longer possible completeness label. Context is
    propagated into the worker, so custom request-ID lengths are accounted for.
    """
    value = {
        "operation": "get_logbook", "request_id": current_request_id(),
        "success": True, "data": [],
        "metadata": {
            "routing": {"provider": "direct_ha_api", "fallback_occurred": False},
            "source_coverage": [{"provider": "direct_ha_api",
                                 "completeness": "complete", "fallback_occurred": False}],
        },
    }
    return limit - len(_compact_json(_logbook_receipt(value, limit))) + 2


def _shed_result_text(value, facts, reads) -> bool:
    # The prose restates dispatch_phase/outcome_code, which stay.
    return facts.pop("result_text", None) is not None


def _shed_duplicate_verification(value, facts, reads) -> bool:
    # Same rule as terminal_outcome == state: drop only an identical repeat.
    if (
        "verification_status" in facts
        and facts.get("task_verification_status") == facts["verification_status"]
    ):
        del facts["verification_status"]
        return True
    return False


def _shed_duplicate_outcome_code(value, facts, reads) -> bool:
    # HAMCP-181 PR2 (T2): a stored (a)/(b) terminal outcome and its summary
    # outcome_code are one string; drop only the identical repeat.
    if (
        "outcome_code" in facts
        and facts.get("terminal_outcome") == facts["outcome_code"]
    ):
        del facts["outcome_code"]
        return True
    return False


def _shed_duplicate_task_verification(value, facts, reads) -> bool:
    # The task summary status repeats the task state for a terminal failure.
    state = facts.get("task_state", facts.get("state"))
    if state is not None and facts.get("task_verification_status") == state:
        del facts["task_verification_status"]
        return True
    return False


def _shed_self_retrieval(value, facts, reads) -> bool:
    # A hint to re-run the operation that produced this receipt is navigation
    # back to the same truncated response, not disclosure data.
    kept = [read for read in reads if read.get("tool") != value.get("operation")]
    if len(kept) == len(reads):
        return False
    reads[:] = kept
    return True


def _shed_dispatched_at_basis(value, facts, reads) -> bool:
    # dispatched_at itself is a legacy receipt fact and stays; its basis and
    # parent scope leave together.
    scope = facts.pop("dispatched_at_scope", None)
    return facts.pop("dispatched_at_basis", None) is not None or scope is not None


def _shed_dispatch_phase(value, facts, reads) -> bool:
    return facts.pop("dispatch_phase", None) is not None


def _shed_counter_group(value, facts, reads) -> bool:
    # The counter, its basis and the parent scope leave together.
    removed = False
    for key in ("provider_attempt_count", _COUNTER_BASIS, "attempt_count_scope"):
        if key in facts:
            del facts[key]
            removed = True
    return removed


_MINIMAL_SHEDDING = (
    _shed_result_text,
    _shed_duplicate_verification,
    _shed_self_retrieval,
    _shed_dispatched_at_basis,
    _shed_dispatch_phase,
    _shed_counter_group,
    # HAMCP-181 PR2: last, so a receipt that fits under the PR1 rules keeps
    # every value it had (V9 value identity).
    _shed_duplicate_outcome_code,
    _shed_duplicate_task_verification,
)


def _minimal_receipt(value: dict[str, Any], limit: int,
                     original_chars: int = 0) -> str:
    """Project one action's primary receipt for the smallest configured budget."""
    def mapping(item: Any) -> dict:
        return item if isinstance(item, dict) else {}

    # HAMCP-869: a receipt keeps what an earlier bound said it left out. It
    # drops more than that itself, so its list of paths is never complete.
    earlier = earlier_marker(value)
    carried = {}
    if earlier is not None:
        paths = earlier.get("omitted_paths") or [
            earlier[name] for name in ("list_path",) if name in earlier]
        carried = {
            "omitted_paths": paths,
            "omitted_path_count": max(len(paths), earlier.get("omitted_path_count", 0)),
            "omitted_paths_complete": False,
            "omitted_data_only": False,
        }
        if "original_chars" in earlier:
            carried["original_chars"] = max(original_chars, earlier["original_chars"])

    if value.get("operation") == "get_logbook" and value.get("success") is True:
        receipt = _logbook_receipt(value, limit)
        receipt["response_completeness"].update(carried)
        rendered = _compact_json(receipt)
        if len(rendered) > limit:
            rendered = _compact_json(_logbook_receipt(value, limit))
        if len(rendered) > limit:
            raise ValueError("response bound cannot preserve the logbook receipt")
        return rendered

    body_key = "data" if value.get("success") else "details"
    body = mapping(value.get(body_key))
    plan = mapping(body.get("plan"))
    # The task reader returns a flat task; apply returns a nested task. Use
    # either authoritative shape without deriving dispatch from attempt counts.
    task = (
        body if value.get("operation") == "get_execution_task"
        else mapping(body.get("execution_task"))
    )
    operational = mapping(plan.get("operational"))
    verification = mapping(operational.get("verification"))
    receipt = {key: value[key] for key in (
        "operation", "request_id", "success", "error", "error_code", "retryable"
    ) if key in value}
    facts = {key: body[key] for key in (
        "plan_id", "plan_hash", "task_id", "task_state", "status", "outcome",
        "terminal_outcome", "provider_dispatch_occurred", "redispatch_performed",
        "verified", "plan_created", "reason", "provider", "fallback",
        "fallback_occurred", "state", "provider_attempt_count", "dispatched_at",
        "operation_id", "operation_hash", "dispatch_intent_recorded",
        "provider_response_received", "redispatch_prohibited"
    ) if key in body and not isinstance(body[key], (dict, list))}
    for key in ("plan_id", "plan_hash"):
        if key not in facts and key in plan:
            facts[key] = plan[key]
    for key in ("task_id", "terminal_outcome", "provider_attempt_count"):
        if key not in facts and key in task:
            facts[key] = task[key]
    for key in _MINIMAL_DISPATCH_FACTS:
        if key in facts:
            continue
        for source in (body, task):
            if key in source and not isinstance(source[key], (dict, list)):
                facts[key] = source[key]
                break
    if "task_state" not in facts and "state" not in facts and "state" in task:
        facts["task_state"] = task["state"]
    if "status" in verification:
        facts["verification_status"] = verification["status"]
    if "provider" not in facts and "provider" in operational:
        facts["provider"] = operational["provider"]
    original_metadata = mapping(value.get("metadata"))
    routing = mapping(original_metadata.get("routing"))
    for key in ("provider", "fallback", "fallback_occurred", "task_id", "operation_id", "operation_hash"):
        if key not in facts:
            if key in original_metadata:
                facts[key] = original_metadata[key]
            elif key in routing:
                facts[key] = routing[key]
    task_verification = mapping(task.get("verification_summary"))
    if "status" in task_verification:
        facts["task_verification_status"] = task_verification["status"]
    receipt[body_key] = facts
    reads = _retrieval(value)
    completeness = {
        "truncated": True,
        # The existing routing metrics recognize this notice. Keep it inside
        # JSON rather than appending text outside the response envelope.
        "notice": f"... [truncated at {limit} chars]",
    }
    if reads:
        completeness.update({
            "reason": "response_size_limit",
            "projection": "primary_reconciliation_receipt",
            "approval_disclosures_complete": False,
            "retrieval": reads,
        })
    receipt["response_completeness"] = completeness
    completeness.update(carried)
    output = _compact_json(receipt)
    if len(output) > limit and carried:
        # Shed first: the receipt already says it is truncated.
        for name in carried:
            del completeness[name]
        output = _compact_json(receipt)
    if len(output) > limit and reads:
        # These are navigation hints, not disclosure data or tool arguments.
        # The existing reader exposes the supported detail selections itself.
        for read in reads:
            read.pop("detail_sections", None)
        # Keep the authoritative task outcome without repeating its identical
        # terminal label. The notice already explains the size limitation.
        state = facts.get("task_state", facts.get("state"))
        if state is not None and facts.get("terminal_outcome") == state:
            facts.pop("terminal_outcome", None)
        completeness.pop("reason", None)
        output = _compact_json(receipt)
    # HAMCP-181 S9: shed the additive dispatch qualifiers in a fixed order.
    # A counter is never kept without its basis (design section 2.4.3 item 6).
    for shed in _MINIMAL_SHEDDING:
        if len(output) <= limit:
            break
        if shed(value, facts, reads):
            output = _compact_json(receipt)
    if len(output) > limit:
        raise ValueError("response bound cannot contain reconciliation identity")
    return output


# HAMCP-869: the marker keys this bound writes, with the only types it writes.
_MARKER_TYPES = {
    "truncated": bool, "reason": str, "notice": str, "limit_chars": int,
    "original_chars": int, "omitted_paths": list, "omitted_path_count": int,
    "omitted_paths_complete": bool, "omitted_data_only": bool,
    "retrieval": list, "approval_disclosures_complete": bool,
    "projection": str, "list_path": str, "returned_count": int,
    "omitted_count": int, "total_count": int, "completeness": str,
    "count_note": str, "retrieval_note": str,
}
# HAMCP-893: the omitted sections of a reply that have a read of their own.
_SECTION_READS: dict[str, dict[tuple, dict[str, Any]]] = {
    "get_server_health": {
        ("data", "governance", "operational_administration"): {
            "tool": "get_server_health",
            "arguments": {"detail": "operational_administration"},
        },
    },
}
_SECTION_NOTE = (
    "An omitted path that no retrieval entry covers has no separate health read."
)
_SECTION_CUT_NOTE = (
    "This section does not fit the size limit by itself; no other read returns "
    "the omitted paths."
)
_DATA_LOST_WARNING = (
    "The response data could not be split to fit the size limit and was left "
    "out whole; see response_completeness."
)
# Deepest path (counted from the envelope root) whose dictionary is split.
_SPLIT_DEPTH = 3
_SPLIT_KEYS = 64


def _is_envelope(value: Any) -> bool:
    return (isinstance(value, dict) and type(value.get("success")) is bool
            and isinstance(value.get("operation"), str))


def earlier_marker(value: Any) -> dict[str, Any] | None:
    """The truncation marker an earlier bound left on an Engineering envelope.

    Only an envelope's own top level is read: upstream content lives under
    ``data``, and a bare reply's ``response_completeness`` is never ours.
    """
    if not _is_envelope(value):
        return None
    marker = value.get("response_completeness")
    if not isinstance(marker, dict) or marker.get("truncated") is not True:
        return None
    if any(type(item) is not _MARKER_TYPES.get(key) for key, item in marker.items()):
        return None
    paths = marker.get("omitted_paths", [])
    if len(paths) > 16 or any(type(path) is not str for path in paths):
        return None
    if any(type(item) is int and item < 0 for item in marker.values()):
        return None
    if "omitted_paths" in marker and marker.get("omitted_path_count", -1) < len(paths):
        return None
    reads = marker.get("retrieval", [])
    if len(reads) > 2 or any(type(read) is not dict for read in reads):
        return None
    return marker


def _pointer(path: tuple) -> str:
    return "/" + "/".join(
        str(part).replace("~", "~0").replace("/", "~1") for part in path)


def _listed_under_data(marker: dict[str, Any]) -> bool:
    """Whether the marker names a paged list that lies inside ``data``."""
    listed = marker.get("list_path", "")
    return listed == "/data" or listed.startswith("/data/")


def _earlier_omissions(earlier: dict[str, Any], list_path: str | None = None) -> dict[str, Any]:
    """The omission fields a later bound has to keep true.

    A marker without paths (a receipt, or a page of another list) cannot say
    what it left out, so the merged list of paths is not complete.
    """
    kept = {name: earlier[name] for name in (
        "omitted_paths", "omitted_path_count", "omitted_paths_complete",
        "omitted_data_only") if name in earlier}
    listed = earlier.get("list_path")
    same_list = listed is not None and listed == list_path
    paths = list(kept.get("omitted_paths", []))
    count = kept.get("omitted_path_count", 0)
    complete = kept.get("omitted_paths_complete", True)
    if listed is not None and list_path is not None and not same_list:
        # A page of another list: name the list that lost rows before.
        if listed not in paths:
            count += 1
            if len(paths) < 16:
                paths.append(listed)
        complete = False
    elif listed is None and "omitted_paths" not in kept:
        complete = False
    if complete:
        return kept
    data_only = kept.get("omitted_data_only")
    if data_only is None:
        data_only = (kept.get("omitted_paths_complete", True)
                     and _listed_under_data(earlier)
                     and all(path == "/data" or path.startswith("/data/")
                             for path in paths))
    return {"omitted_paths": paths, "omitted_path_count": count,
            "omitted_paths_complete": False, "omitted_data_only": data_only}


def _section_reads(value: dict[str, Any]) -> tuple[dict[tuple, dict[str, Any]], str | None]:
    """The reads for this reply's sections, by path, and the note about them.

    A reply that is itself one section offers no read: that would be the same
    read again. Its note says that the rest cannot be read.
    """
    reads = _SECTION_READS.get(value.get("operation"), {}) if _is_envelope(value) else {}
    data = value.get("data")
    if not reads or value["success"] is not True or not isinstance(data, dict):
        return {}, None
    if "section" in data:
        return {}, _SECTION_CUT_NOTE
    found = {}
    for path, read in reads.items():
        node: Any = value
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        if node is not None:
            found[path] = read
    return found, _SECTION_NOTE


def _hollow(item: Any) -> bool:
    """A dictionary holding nothing but dictionaries that hold nothing."""
    return isinstance(item, dict) and all(map(_hollow, item.values()))


_GOVERNED_IDENTITY = frozenset({"plan_id", "plan_hash", "task_id"})


# HAMCP-432: a bare reply's root-level warnings are disclosures, never rows.
_ROOT_NON_ROW_LISTS = _RECEIPT_BRANCHES | {"warnings"}


def _largest_list(parent: dict[str, Any], excluded: frozenset) -> str | None:
    lists = [(len(_compact_json(item)), key) for key, item in parent.items()
             if isinstance(item, list) and item and key not in excluded]
    if not lists:
        return None
    # The largest list is the one that made the response oversize; ties
    # keep upstream key order.
    return max(lists, key=lambda item: item[0])[1]


def _page_list(value: dict[str, Any], protected: set[tuple]) -> tuple | None:
    """Locate the list a list response is made of: ``data``, ``data.<list>``
    or, for a bare reply with no ``data`` key, its largest root-level list.

    HAMCP-418 (E048): governed receipts, failures and the separately sized
    logbook keep the general projection. HAMCP-432: the bare-reply case
    covers raw compatibility and delegated replies.
    """
    if value.get("success", True) is not True or value.get("operation") == "get_logbook":
        return None
    data = value.get("data")
    if isinstance(data, list) and data:
        path = ("data",)
    elif isinstance(data, dict):
        key = _largest_list(data, _RECEIPT_BRANCHES)
        if key is None:
            return None
        path = ("data", key)
    elif "data" not in value:
        key = _largest_list(value, _ROOT_NON_ROW_LISTS)
        if key is None:
            return None
        path = (key,)
    else:
        return None
    for receipt in protected:
        if receipt[:len(path)] != path and receipt[-1] in _GOVERNED_IDENTITY:
            return None
    return path


def _list_first_page(value: dict[str, Any], protected: set[tuple],
                     original_chars: int, limit: int) -> str | None:
    """Return whole leading rows in the order returned, or None for the general bound.

    HAMCP-418 (E048): the general projection removes the largest optional
    subtree, which is the whole list, so an oversize list returned zero rows.
    Rows are never cut: a first row larger than the bound keeps the general
    projection, which still reports truncation.

    HAMCP-432: the list's parent keeps its counts true. An int ``count`` or
    ``returned`` equal to the rows received becomes the rows kept; a
    ``truncated`` key becomes true; ``total`` and ``total_count`` are
    unchanged. An int that does not match the rows received is the tool's own
    value: it stays, and ``count_note`` says so. This bound cannot re-query,
    so it issues no cursor.
    """
    path = _page_list(value, protected)
    if path is None:
        return None
    previous = value.get("response_completeness")
    earlier = earlier_marker(value) or {}
    parent = value if len(path) == 1 else value["data"]
    key = path[-1]
    rows = parent[key]
    received = len(rows)
    counted = [name for name in ("count", "returned")
               if type(parent.get(name)) is int and parent[name] == received]
    unmatched = [name for name in ("count", "returned")
                 if type(parent.get(name)) is int and parent[name] != received]
    original_parent = {name: parent[name] for name in (*counted, "truncated") if name in parent}
    list_path = "/" + "/".join(
        part.replace("~", "~0").replace("/", "~1") for part in path
    )
    # Rows an earlier page of this same list already left out.
    dropped = earlier.get("omitted_count", 0) if earlier.get("list_path") == list_path else 0
    completeness = {
        "truncated": True,
        "reason": "response_size_limit",
        "completeness": "partial",
        "projection": "list_first_page",
        "list_path": list_path,
        "returned_count": received,
        "omitted_count": received + dropped,
    }
    declared = parent.get("total_count") if path != ("data",) else None
    if declared is None and dropped:
        declared = earlier.get("total_count")
    if type(declared) is int and declared >= received:
        # Only a total the response itself declares is reported; the rows
        # Engineering received may already be an upstream page.
        completeness["total_count"] = declared
    if unmatched:
        completeness["count_note"] = (
            f"{' and '.join(unmatched)} is the tool's own value; "
            "returned_count is the rows in this reply."
        )
    completeness.update({"limit_chars": limit, "original_chars": max(
        original_chars, earlier.get("original_chars", 0))})
    if earlier:
        completeness.update(_earlier_omissions(earlier, list_path))

    def notice(returned: int) -> str:
        # Keep the recognized prefix inside the JSON envelope.
        return (f"... [truncated at {limit} chars] Returned the first {returned} of "
                f"{received + dropped} rows in the order returned; "
                "narrow the query to see the rest.")

    # Size the envelope with the largest possible counts, then add rows.
    completeness["notice"] = notice(received)
    if "truncated" in parent:
        parent["truncated"] = True
    parent[key] = []
    value["response_completeness"] = completeness
    budget = limit - len(_compact_json(value))
    kept = 0
    for row in rows:
        cost = len(_compact_json(row)) + (kept > 0)
        if cost > budget:
            break
        budget -= cost
        kept += 1
    if kept:
        parent[key] = rows[:kept]
        for name in counted:
            parent[name] = kept
        completeness["returned_count"] = kept
        completeness["omitted_count"] = received - kept + dropped
        completeness["notice"] = notice(kept)
        rendered = _compact_json(value)
        if len(rendered) <= limit:
            return rendered
    parent[key] = rows
    parent.update(original_parent)
    if previous is None:
        del value["response_completeness"]
    else:
        value["response_completeness"] = previous
    return None


def _bounded_json(output: str, limit: int,
                  keep_last: frozenset[tuple] = frozenset()) -> str:
    # Work on a decoded copy: projection must not mutate a persisted result or
    # a provider's evidence. Default serialization semantics remain unchanged.
    value = json.loads(output)
    if not isinstance(value, dict):
        value = {"data": value}
    protected = _receipt_paths(value)
    paged = _list_first_page(value, protected, len(output), limit)
    if paged is not None:
        return paged
    if value.get("operation") == "get_logbook" and value.get("success") is True:
        protected.add(("data",))
        protected.add(("metadata", "source_coverage"))
    omission = {
        "truncated": True,
        "reason": "response_size_limit",
        "notice": f"... [truncated at {limit} chars]",
        "limit_chars": limit,
        "original_chars": len(output),
        "omitted_paths": [],
        "omitted_path_count": 0,
        "omitted_paths_complete": True,
        "retrieval": _retrieval(value),
        "approval_disclosures_complete": False,
    }
    earlier = earlier_marker(value)
    if earlier is not None:
        omission.update({key: item for key, item in earlier.items()
                         if key not in omission})
        omission.update(_earlier_omissions(earlier))
        omission["omitted_paths"] = list(omission["omitted_paths"])
        omission["original_chars"] = max(len(output), earlier.get("original_chars", 0))
    section_reads, section_note = _section_reads(value)
    if section_note is not None:
        omission["retrieval_note"] = section_note
        # A section an earlier bound left out is still left out.
        omission["retrieval"].extend(
            read for read in (earlier or {}).get("retrieval", [])
            if read in _SECTION_READS[value["operation"]].values()
        )
        section_reads = {path: read for path, read in section_reads.items()
                         if read not in omission["retrieval"]}
    data_only = omission.get("omitted_data_only", all(
        path == "/data" or path.startswith("/data/") for path in omission["omitted_paths"]))
    envelope = _is_envelope(value)
    # This is response completeness, not provider completeness or action status.
    # Keep original metadata separate, including provider attribution.
    value["response_completeness"] = omission
    protected.add(("response_completeness",))
    size = len(_compact_json(value))
    had_data = envelope and value.get("data") not in (None, {}, [], "") \
        and not _hollow(value.get("data"))
    kept_prefixes = {p[:i] for p in keep_last for i in range(1, len(p))}

    def splits(path: tuple, item: Any, item_size: int, parent_size: int) -> bool:
        # HAMCP-869: an envelope's data is cut inside, never only as a whole.
        if not envelope or not path or path[0] != "data":
            return False
        if not isinstance(item, dict) or not item:
            return False
        if path == ("data",) or path in kept_prefixes:
            return True
        if len(path) == 2 and item_size * 10 >= parent_size * 9:
            return True  # one wrapper holding nearly all of the data
        return (len(path) <= _SPLIT_DEPTH and len(item) <= _SPLIT_KEYS
                and item_size > limit // 4)

    def candidates(node: Any, prefixes: set[tuple], path: tuple = (),
                   node_size: int = 0):
        if isinstance(node, dict):
            for key, item in node.items():
                child = (*path, key)
                if child in protected:
                    continue
                if child in prefixes:
                    yield from candidates(item, prefixes, child,
                                          len(_compact_json(item)))
                    continue
                item_size = len(_compact_json(item))
                if splits(child, item, item_size, node_size):
                    yield from candidates(item, prefixes, child, item_size)
                else:
                    yield item_size, node, key, child
        elif isinstance(node, list):
            # Never change list offsets while traversing it. Whole optional
            # lists are removed by their owning dictionary above.
            for index, item in enumerate(node):
                yield from candidates(item, prefixes, (*path, index))

    def tier(item: tuple) -> int:
        """Removal order: ordinary content, then kept paths, then the envelope."""
        item_size, _, _, path = item
        # HAMCP-869: split data is many small pieces; the envelope's own small
        # entries (warnings, success, metadata) must not be taken before them.
        small = envelope and item_size <= limit // 8
        if small and path[0] != "data":
            return 3
        if any(path[:i] in keep_last for i in range(2, len(path) + 1)):
            return 2
        # The data's own small entries (its limitations, its file name)
        # outlast the entries split out of a wrapper beside them.
        return int(small and len(path) == 2)

    # Candidates are disjoint optional subtrees. Size each once per pass and
    # account for JSON punctuation and bounded omission metadata incrementally.
    # Rebuilding/serializing the remaining tree after every deletion can starve
    # the event loop on ordinary logbook lists with protected entity/state keys.
    for _ in range(2):
        prefixes = {p[:i] for p in protected for i in range(1, len(p))}
        options = sorted(candidates(value, prefixes),
                         key=lambda item: (-tier(item), item[0], str(item[3])),
                         reverse=True)
        for item_size, parent, key, path in options:
            if size <= limit:
                return _compact_json(value)
            if key not in parent or path in protected:
                continue  # removed with its counter basis, or now a warning
            removals = [(item_size, key, path)]
            if key == _COUNTER_BASIS:
                # HAMCP-181 S9: drop sibling counters with their basis.
                removals.extend(
                    (len(_compact_json(parent[name])), name, (*path[:-1], name))
                    for name in _DISPATCH_COUNTERS
                    if name in parent
                )
            for removed_size, removed_key, removed_path in removals:
                size -= (
                    removed_size + len(_compact_json(removed_key)) + 1
                    + (len(parent) > 1)
                )
                del parent[removed_key]
                if data_only and removed_path[0] != "data":
                    data_only = False
                previous = omission["omitted_path_count"]
                count = previous + 1
                size += len(str(count)) - len(str(previous))
                omission["omitted_path_count"] = count
                if len(omission["omitted_paths"]) < 16:
                    pointer = _pointer(removed_path)
                    size += len(_compact_json(pointer)) + bool(omission["omitted_paths"])
                    omission["omitted_paths"].append(pointer)
                elif omission["omitted_paths_complete"]:
                    size += 1  # JSON false is one character longer than true.
                    omission["omitted_paths_complete"] = False
                for section in [
                        section for section in section_reads
                        if section[:len(removed_path)] == removed_path
                        or removed_path[:len(section)] == section]:
                    read = section_reads.pop(section)
                    size += len(_compact_json(read)) + bool(omission["retrieval"])
                    omission["retrieval"].append(read)
            if (not omission["omitted_paths_complete"]
                    or "omitted_data_only" in omission):
                # Readers that rebuild the data need to know all of the cut was
                # inside it, even when the paths are not all listed.
                if "omitted_data_only" in omission:
                    size -= len(_compact_json(omission["omitted_data_only"]))
                else:
                    size += len(',"omitted_data_only":')
                size += len(_compact_json(data_only))
                omission["omitted_data_only"] = data_only
            listed = omission.get("list_path")
            if listed is not None and any(
                    listed == pointer or listed.startswith(pointer + "/")
                    for pointer in (_pointer(entry[2]) for entry in removals)):
                # The paged list itself went: its row counts no longer hold.
                for name in ("projection", "list_path", "returned_count",
                             "omitted_count", "total_count", "count_note"):
                    omission.pop(name, None)
                size = len(_compact_json(value))
            if had_data and (value.get("data") is None or _hollow(value["data"])):
                had_data = False
                if not isinstance(value.get("warnings"), list):
                    value["warnings"] = []
                value["warnings"].append(_DATA_LOST_WARNING)
                protected.add(("warnings",))
                size = len(_compact_json(value))
        if size <= limit:
            return _compact_json(value)
        # One further pass may remove secondary detail, never primary IDs.
        protected = {p for p in protected
                     if len(p) <= 2 or p[-1] in {"plan_id", "plan_hash", "task_id"}}
    return _minimal_receipt(json.loads(output), limit, len(output))


class _ExitMask:
    """What a reply or a page may show of a text, a list or a mapping.

    HAMCP-288, 726, 859: the configured and the generated ha-mcp path and the
    known secrets as written. HAMCP-761, 859: also a known secret with
    whitespace inside and a bare token. The credential rules do not run here:
    the text was screened before, and they would hide the server's own markers
    and help texts.
    """

    def __init__(self) -> None:
        self.generation = secret_set.generation()
        self.marker = secret_set.marker()
        self.known = secret_set.values()
        # In one pass from the left, the longest value first, as ``secret_set``.
        self.literal = re.compile("|".join(
            re.escape(secret) for secret in sorted(self.known, key=len, reverse=True)) or r"(?!)")
        self.forms = wrapped_forms(self.known)
        # One of these stands in the whitespace-free copy of every text that
        # holds a known secret, however it is wrapped.
        self.compact = tuple(dict.fromkeys(
            "".join(secret.split()) for secret in self.known))
        # A lock key is stored in lower case and holds no whitespace (HAMCP-859).
        self.lowered = tuple(dict.fromkeys(form.lower() for form in self.forms))

    def _lock_key_spans(self, text: str) -> list[tuple[int, int]]:
        """The further finds of a whole lock key, behind its prefix.

        The key holds the target id in lower case. So a known secret is found
        without regard to case, and an ``sk-`` token without its capital
        letter. Nothing else is read this way, and only what is shown changes.
        """

        if LOCK_KEY_PATTERN.fullmatch(text) is None:
            return []
        place = text.index(":") + 1
        target = text[place:]
        found = bare_token_spans(target, capital=False)
        for secret in self.lowered:
            found.extend((start, stop) for start, stop in overlapping_spans(target, secret))
        return [(place + start, place + stop) for start, stop in found]

    def both(self, text: str, paths: bool = True) -> tuple[str, str]:
        """``text`` as the mask before HAMCP-761 and 859 left it, and as it is
        shown now. Without ``paths`` the caller knows that it holds none."""

        if len(text) < secret_set.MIN_LENGTH:
            # Too short for a secret or a token, not for a configured path:
            # that one can be short once its percent signs are undone.
            if not paths:
                return text, text
            before = secret_paths.redact_tree(text)
            return before, before
        bare = spaceless(text) if len(text) > 4_096 else "".join(text.split())
        known = False
        for secret in self.compact:
            if secret in bare:
                known = True
                break
        before = secret_paths.redact_tree(text) if paths else text
        found = self._lock_key_spans(text) if ":" in text else []
        if not known and before is text and not found:
            found = bare_token_spans(text)
            if not found:
                return text, text
        if known:
            before = secret_set.redact(before)
            found.extend(wrapped_spans(text, self.forms))
        # Something is hidden: every find is read on the text as it came, and
        # the parts are joined, so that no piece of one is left beside another.
        paths = secret_paths.spans(text) + secret_paths.generated_spans(text)
        for secret in self.known:
            found.extend((start, stop) for start, stop in overlapping_spans(text, secret))
        # A path can end, and a bare token begin, where anything is hidden.
        found.extend(secret_paths.generated_spans(text, joined_spans(found)))
        found.extend(paths)
        found.extend(bare_token_spans(text, joined_spans(found)))
        parts = joined_spans(found)
        if parts == self._parts_before(text, joined_spans(paths)):
            return before, before
        output: list[str] = []
        position = 0
        for start, stop in parts:
            output.append(text[position:start])
            output.append(self.marker)
            position = stop
        output.append(text[position:])
        return before, "".join(output)

    def _parts_before(
        self, text: str, paths: list[tuple[int, int]]
    ) -> list[tuple[int, int]]:
        """What the mask before HAMCP-761 and 859 hides of ``text``."""

        found = list(paths)
        position = 0
        for start, stop in (*paths, (len(text), len(text))):
            found.extend(match.span() for match in self.literal.finditer(text, position, start))
            position = stop
        return joined_spans(found)

    def tree(self, value: Any) -> Any:
        """``value`` with every string and mapping key as it may be shown.
        What holds nothing to hide is returned itself, not a copy."""

        return self._tree(value, 0, secret_paths.may_change(value), {})

    def _tree(
        self, value: Any, depth: int, paths: bool, keys: dict[str, tuple[str, str]]
    ) -> Any:
        if isinstance(value, str):
            # A str subclass renders as its text; replaced only if changed.
            text = value if type(value) is str else str.__getitem__(value, slice(None))
            safe = self.both(text, paths)[1]
            return value if safe == text else safe
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if depth > 200:
            return self.marker
        if isinstance(value, dict):
            items: dict[Any, Any] = {}
            earlier: set[Any] = set()
            same = True
            for key, item in value.items():
                before = safe = key
                if type(key) is str:
                    read = keys.get(key)
                    if read is None:
                        read = self.both(key, paths)
                        if len(keys) < _KEY_MEMO:
                            keys[key] = read
                    before, safe = read
                    # An equal key read before is another object.
                    before = key if before == key else before
                    safe = key if safe == key else safe
                if before is not key or safe is not key:
                    same = False
                if before in earlier or safe in items:
                    # Two keys read alike, now or with the earlier mask: one
                    # would replace the other unseen, or show that there were
                    # two. The whole mapping is withheld instead.
                    return self.marker
                earlier.add(before)
                shown_item = self._tree(item, depth + 1, paths, keys)
                if shown_item is not item:
                    same = False
                items[safe] = shown_item
            return value if same else items
        if isinstance(value, (list, tuple)):
            entries = [self._tree(item, depth + 1, paths, keys) for item in value]
            if all(new is old for new, old in zip(entries, value)):
                return value
            return entries if isinstance(value, list) else tuple(entries)
        # Rendered with ``default=str``: the text it would render, masked.
        text = str(value)
        safe = self.both(text)[1]
        return value if safe == text else safe


# The keys of a reply's rows repeat: how many are read once only.
_KEY_MEMO = 4_096
_EXIT_MASK: _ExitMask | None = None


def shown(value: Any) -> Any:
    """``value`` (a text, a list or a mapping) as a reply or a page may show
    it. For what is displayed only: never for a stored text, a hash, a
    comparison or a verdict."""

    global _EXIT_MASK
    mask = _EXIT_MASK
    if mask is None or mask.generation != secret_set.generation():
        mask = _EXIT_MASK = _ExitMask()
    return mask.tree(value)


def dump_json(data: Any, limit: int = MAX_CHARS,
              keep_last: frozenset[tuple] = frozenset()) -> str:
    return dump_json_with_truncation(data, limit, keep_last)[0]


def dump_json_with_truncation(data: Any, limit: int = MAX_CHARS,
                              keep_last: frozenset[tuple] = frozenset()) -> tuple[str, bool]:
    """Render ``data`` and say structurally whether the size bound cut it.

    HAMCP-191 X1: the flag comes from the branch taken, never from searching
    the rendered text, which upstream data can contain.
    """

    if type(limit) is not int or limit < 2:
        raise ValueError("response bound must be an integer of at least two")
    # HAMCP-288: a secret never leaves in a response, whatever produced it;
    # masked before the size bound. Every string and key is screened before
    # serialization, never only when the serialized text matches:
    # serialization re-escapes a value (a ``\\u`` escape gains a backslash)
    # and moves a scalar's edges.
    data = shown(data)
    output = json.dumps(data, indent=2, default=str)
    if secret_paths.contains(output):
        try:
            data = json.loads(secret_paths.redact(output))
        except ValueError:
            data = secret_paths.MARKER
        output = json.dumps(data, indent=2, default=str)
    if secret_set.rendered_in(output):
        # HAMCP-726: the access secret and the Core token (and an endpoint
        # credential part, already replaced above) never leave in a response,
        # whatever produced it or failed to screen it; matched as written,
        # in the text or its JSON escape. Left in a value the tree pass
        # cannot change (a number), the whole response is withheld.
        data = secret_set.redact_tree(data)
        output = json.dumps(data, indent=2, default=str)
        if secret_set.rendered_in(output):
            data = secret_set.marker()
            output = json.dumps(data, indent=2, default=str)
    if len(output) <= limit:
        return output, False
    compact = _compact_json(data)
    if len(compact) <= limit:
        return compact, False
    return _bounded_json(output, limit, keep_last), True
