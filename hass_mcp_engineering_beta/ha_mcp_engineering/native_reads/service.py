"""Native read-only list reports (HAMCP-591).

One ``CoreReadSession`` under the request's Core lease reads a list's fixed
sources; nothing else is dispatched. Every page re-reads its sources (PC-1):
the cursor is checked before any read, and the set digest after it.

Untrusted Core text passes the shared sanitizer before it is returned. Each
row's identity is sanitized on its own, so the digest, the order and
``omitted_ids`` never carry text the sanitizer withheld, and two identities
the sanitizer makes equal are both dropped. The rest of a row is projected
and sanitized only for the page's window. Sanitizer counts and a row's own
reasons (``field_drift``, ``member_list_truncated``) are kept per row, so a
page reports only the rows it returns or names in ``omitted_ids``
(HAMCP-543). Reasons about a whole source (dropped rows, an unreadable
source) are request-wide.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import copy
import json
import time
from typing import Any, Callable, Iterable

from ..bulk_executor import run_bulk
from .. import paging
from ..errors import GovernanceError
from ..incident_logs.cursor import CursorCodec
from ..sanitization import MAX_REDACTION_CATEGORIES, TRUNCATION_SUFFIX, ReferenceMarkerRegistry, sanitize_untrusted_data
from ..search import core_contracts as core
from ..search.core_reads import INVALID, iso, project_scene_config
from ..search.entities import effective_device_area_id, effective_entity_area_id
from ..tools.compatibility import stored_config_hash
from . import contracts as c
from . import radio_health
from .options_reader import WITHHELD, OptionsRead
from .projections import (
    calendar_event_identity, project_calendar_event,
    project_category, project_config_entry, project_config_flow, project_subentries, project_dead_entity, project_group,
    project_helper, project_label, project_person, project_repair, project_resource, project_scene,
    project_todo_item, project_todo_list, project_yaml_helpers, project_yaml_scenes, project_zone, todo_item_identity,
)


_FIT_MARGIN = 64  # a longer window's count digits and comma, beyond the probe's

def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=str)


class _Tally:
    """Sanitizer counts for one row, so a page reports only its own rows."""

    def __init__(self) -> None:
        self.redacted = 0
        self.truncated = 0
        self.categories: set[str] = set()

    def add(self, other: "_Tally") -> None:
        self.redacted += other.redacted
        self.truncated += other.truncated
        self.categories |= other.categories


class _Cleaner:
    def __init__(self, known_secrets: tuple, max_text: int = c.MAX_TEXT) -> None:
        self.known_secrets = tuple(known_secrets)
        self.max_text = max_text
        self.registry = ReferenceMarkerRegistry()

    def __call__(self, value: Any, kind: type, tally: _Tally) -> Any:
        result = sanitize_untrusted_data(value, known_secrets=self.known_secrets,
                                         max_string=self.max_text, registry=self.registry)
        if result.failed_closed or type(result.value) is not kind:
            raise c.refusal("sanitization_failed")
        tally.redacted += result.redacted_field_count
        tally.truncated += result.truncated_field_count
        tally.categories.update(result.redaction_categories)
        return result.value


def _identities(clean: _Cleaner, rows: Iterable[tuple[str, Any]], reasons: set[str]) -> list[tuple]:
    """``(clean_id, raw_id, row, id_tally)`` in sanitized-id order.

    Two ids the sanitizer makes equal are both dropped: never a guess
    between them.
    """

    by_key: dict[str, list] = {}
    for raw_id, row in rows:
        tally = _Tally()
        by_key.setdefault(clean(raw_id, str, tally), []).append((raw_id, row, tally))
    entries = []
    for key in sorted(by_key):
        claims = by_key[key]
        if len(claims) > 1:
            reasons.add("duplicate_rows")
            continue
        entries.append((key, *claims[0]))
    return entries


def _head(contract: c.ListContract, session, reasons: set[str], tallies: dict[str, tuple[_Tally, ...]],
          row_reasons: dict[str, set[str]], kept, omitted=(), extra: tuple[dict, _Tally] | None = None) -> dict:
    """A page head counting the ``kept`` rows' tallies and reasons.

    A kept row counts its id and fields; an oversized row omitted from the
    page shows only its sanitized id in ``omitted_ids``. Both keep their own
    reasons: an omitted row never reaches a later page.
    """

    counted = _Tally()
    page_reasons = set(reasons)
    for key in kept:
        for tally in tallies[key]:
            counted.add(tally)
        page_reasons |= row_reasons[key]
    for key in omitted:
        counted.add(tallies[key][0])
        page_reasons |= row_reasons[key]
    if extra:
        counted.add(extra[1])
    if counted.redacted:
        page_reasons.add("redacted_by_policy")
    if counted.truncated:
        page_reasons.add("truncated_text")
    page_reasons &= contract.partial_reasons
    return {
        "schema": contract.schema,
        "completeness": "partial" if page_reasons else "complete",
        "partial_reasons": sorted(page_reasons),
        "redaction": {
            "redacted_field_count": counted.redacted,
            "categories": sorted(counted.categories),
            "truncated_field_count": counted.truncated,
        },
        "sources": [dict(source) for source in session.sources],
        **(extra[0] if extra else {}),
    }


def _page(
    contract: c.ListContract,
    window: list[dict],
    tallies: dict[str, tuple[_Tally, ...]],
    row_reasons: dict[str, set[str]],
    reasons: set[str],
    session,
    *,
    codec: CursorCodec,
    fingerprint: str,
    digest: str,
    offset: int,
    total: int,
    budget: int,
    extra: tuple[dict, _Tally] | None = None,
) -> dict:
    """One page of ``window``, its head counting only the rows it shows."""

    # The page is sized against the whole window's head; the returned head
    # counts only what the page shows, so it is never longer.
    page = paging.fill_page(
        window, codec=codec, query=fingerprint, digest=digest, offset=offset, total=total,
        row_key=contract.row_key, identity=contract.identity,
        budget=budget - len(_compact(_head(contract, session, reasons, tallies, row_reasons, tallies, extra=extra))),
    )
    kept = [row[contract.identity] for row in page[contract.row_key]]
    reply = {**_head(contract, session, reasons, tallies, row_reasons, kept, page.get("omitted_ids", ()), extra),
             **page}
    if len(_compact(reply)) > budget:
        raise paging.page_exceeds_limit(codec.feature)
    return reply


def _platform(entity_id: str, registry, invalid: list[str]) -> tuple[str | None, str]:
    if registry.status == core.UNAVAILABLE:
        return None, "unresolved"
    row = registry.value.get(entity_id)
    if row is None:
        # A registry that dropped rows cannot show this one is absent.
        return None, "unresolved" if registry.dropped else "not_registered"
    platform = row.get("platform")
    if platform is INVALID or type(platform) is not str:
        invalid.append("platform")
        return None, "unresolved"
    return platform, "resolved"


def _listing(rows: Iterable[tuple[str, Any]], reasons: set[str], position, *,
             known_secrets: tuple, codec: CursorCodec, max_text: int = c.MAX_TEXT) -> tuple:
    """``(clean, entries, digest, offset)``: the sanitized identities and the
    cursor's checked position in them."""

    clean = _Cleaner(known_secrets, max_text)
    entries = _identities(clean, rows, reasons)
    digest = paging.set_digest(codec, [entry[0] for entry in entries])
    offset = position.require_set(codec, digest, len(entries))
    return clean, entries, digest, offset


def _fit_row(contract: c.ListContract, row: dict, gate: Callable[[dict], bool],
             fits: Callable[[dict], bool], tally: _Tally, reasons: set[str]) -> dict:
    """``row``, or its longest disclosed prefix when it cannot fit a page alone.

    A member list is cut to the longest common count that fits and says so
    (``<list>_truncated`` and ``member_list_truncated``); then a text field
    is cut to the longest common length that fits and is counted as
    truncated. A row nothing can make fit is returned unchanged, and the
    pager names it in ``omitted_ids``. ``gate`` says the row already fits the
    page as it will be built, and is then returned unchanged; ``fits`` leaves
    room for the head the cut itself lengthens.
    """

    if gate(row):
        return row
    row = dict(row)
    lists = [key for key, value in row.items()
             if type(value) is list and type(row.get(f"{key}_truncated")) is bool
             and all(type(item) is str for item in value)]
    if lists:
        source = {key: row[key] for key in lists}

        def with_count(count: int) -> dict:
            return {**row, **{key: items[:count] for key, items in source.items()}}

        low, high = 0, max(len(items) for items in source.values())  # high does not fit
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (middle, high) if fits(with_count(middle)) else (low, middle)
        row = with_count(low)
        for key, items in source.items():
            if len(items) > low:
                row[f"{key}_truncated"] = True
                reasons.add("member_list_truncated")
        if fits(row):
            return row
    texts = [key for key, value in row.items() if type(value) is str and key != contract.identity]
    if not texts:
        return row
    source = {key: row[key] for key in texts}

    def with_length(length: int) -> dict:
        return {**row, **{key: text if len(text) <= length else text[:length] + TRUNCATION_SUFFIX
                          for key, text in source.items()}}

    low, high = 0, max(len(text) for text in source.values())
    if not fits(with_length(low)):
        return row
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if fits(with_length(middle)) else (low, middle)
    row = with_length(low)
    tally.truncated += sum(1 for text in source.values() if len(text) > low)
    return row


def _extra(contract: c.ListContract, extra: dict | None, clean: "_Cleaner") -> tuple[dict, _Tally] | None:
    """The sanitized reply-level fields of a contract that declares
    ``extra_fields`` and their sanitizer counts; ``None`` for every other
    list, so its reply is unchanged. Only the declared keys are accepted."""

    if not contract.extra_fields:
        if extra:
            raise AssertionError(contract.name)
        return None
    if set(extra or ()) != set(contract.extra_fields):
        raise AssertionError(contract.name)
    tally = _Tally()
    shown = {key: None if extra[key] is None else clean(extra[key], str, tally) for key in contract.extra_fields}
    return shown, tally


def _list(
    contract: c.ListContract,
    request: c.ListRequest,
    rows: Iterable[tuple[str, Any]],
    project: Callable[[str, Any], tuple[dict, list[str], set[str]]],
    reasons: set[str],
    session,
    *,
    position,
    fingerprint: str,
    known_secrets: tuple,
    codec: CursorCodec,
    budget: int,
    listing: tuple | None = None,
    extra: dict | None = None,
    head: tuple[dict, _Tally] | None = None,
) -> dict:
    """One page of ``rows`` (``(raw_id, row)``), each projected only when
    it falls in the page's window.

    ``project`` returns a row's fields, its sorted invalid field names and
    its own reasons beside ``field_drift``. ``listing`` is ``_listing``'s
    result when the caller needed the window before projecting. ``extra``
    holds the reply-level fields of a contract that declares
    ``extra_fields``: exactly those keys, never another. ``head`` is
    reply-level fields already sanitized by ``listing``'s cleaner, with
    their counts (HAMCP-684: the overview body above its entity rows).
    """

    clean, entries, digest, offset = listing or _listing(rows, reasons, position, known_secrets=known_secrets,
                                                         codec=codec, max_text=contract.max_text)
    if head is not None and (extra is not None or listing is None):
        raise AssertionError(contract.name)
    head_extra = head if head is not None else _extra(contract, extra, clean)

    # A row the pager would drop for its size alone is cut to a disclosed
    # prefix instead. The pager sizes the page against the head of the whole
    # window (every row's redaction and truncation tallies), so a row is judged
    # against that head, not an empty one. A cut adds a truncation to the head,
    # so the head is sized as if every row that needs a cut had been cut.
    def probe(room: int) -> Callable[[dict, int], bool]:
        def fits(row: dict, at: int) -> bool:
            try:
                page = paging.fill_page(
                    [row], codec=codec, query=fingerprint, digest=digest, offset=at,
                    total=len(entries), row_key=contract.row_key, identity=contract.identity,
                    budget=room)
            except GovernanceError:
                return True  # not a row's size: the pager's own refusal follows
            return not page.get("omitted_ids") and bool(page[contract.row_key])
        return fits

    projected, tallies, row_reasons = [], {}, {}
    for at, (key, raw_id, row, id_tally) in enumerate(entries[offset: offset + request.limit], offset):
        fields, invalid, own = project(raw_id, row)
        row_reasons[key] = ({"field_drift"} if invalid else set()) | own
        field_tally = _Tally()
        fields = clean(fields, dict, field_tally)
        tallies[key] = (id_tally, field_tally)
        projected.append((at, key, {contract.identity: key, **fields, "invalid_fields": invalid}, field_tally))

    def head_room(cut: set[str]) -> int:
        counted, cut_reasons = dict(tallies), dict(row_reasons)
        for key in cut:
            own_tally = _Tally()
            own_tally.add(tallies[key][1])
            own_tally.truncated += 1
            counted[key] = (tallies[key][0], own_tally)
            cut_reasons[key] = row_reasons[key] | {"truncated_text", "member_list_truncated"}
        return budget - len(_compact(_head(contract, session, reasons, counted, cut_reasons, counted,
                                           extra=head_extra)))

    cut: set[str] = set()
    while True:
        gate = probe(head_room(cut))
        more = {key for at, key, shown, _ in projected if key not in cut and not gate(shown, at)}
        if not more:
            break
        cut |= more
    aimed = probe(head_room(cut) - _FIT_MARGIN)

    window = []
    for at, key, shown, field_tally in projected:
        if key in cut:
            shown = _fit_row(contract, shown, lambda r: False, lambda r, at=at: aimed(r, at),
                             field_tally, row_reasons[key])
        window.append(shown)
    return _page(contract, window, tallies, row_reasons, reasons, session, codec=codec,
                 fingerprint=fingerprint, digest=digest, offset=offset, total=len(entries), budget=budget,
                 extra=head_extra)


async def _read(contract: c.ListContract, session_factory, reader, *,
                reads: tuple | None = None) -> tuple[Any, Any]:
    """``(session, primary)``; the primary source unreadable refuses.

    ``reads`` (HAMCP-747) opens the session for more than the contract's
    own reads; the first is still the primary.
    """

    try:
        session = session_factory(contract.reads if reads is None else reads)
        primary = await reader(session)
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None
    if primary.status == core.UNAVAILABLE:
        raise c.refusal("sources_unavailable")
    return session, primary


def _source_reasons(result) -> set[str]:
    # Dropped rows are request-wide; drift is judged per row by its
    # projection, never from another row.
    return set(result.partial) - {"field_drift"}


async def list_labels(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                      known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of labels, or a closed ``contracts.refusal``."""

    contract = c.LABELS
    fingerprint = codec.fingerprint(dict(request.filters))
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, labels = await _read(contract, session_factory,
                                  lambda session: session.inventory("label_rows"))
    wanted = request.get("label_id")
    rows = ((label_id, row) for label_id, row in labels.value.items()
            if wanted is None or label_id == wanted)

    def project(_label_id, row):
        fields, invalid = project_label(row)
        return fields, invalid, set()

    return _list(contract, request, rows, project, _source_reasons(labels), session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


async def list_categories(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                          known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of one scope's categories, or a closed ``contracts.refusal``."""

    contract = c.CATEGORIES
    scope = request.get("scope")
    fingerprint = codec.fingerprint(dict(request.filters))
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, categories = await _read(
        contract, session_factory, lambda session: session.scoped_inventory("category_rows", scope))
    wanted = request.get("category_id")
    rows = ((category_id, row) for category_id, row in categories.value.items()
            if wanted is None or category_id == wanted)

    def project(_category_id, row):
        fields, invalid = project_category(row, scope)
        return fields, invalid, set()

    return _list(contract, request, rows, project, _source_reasons(categories), session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


async def list_groups(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                      known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of ``group.*`` entities, or a closed ``contracts.refusal``."""

    contract = c.GROUPS
    fingerprint = codec.fingerprint({})
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, states = await _read(contract, session_factory,
                                  lambda session: session.inventory("state_rows"))
    rows = ((entity_id, row) for entity_id, row in states.value.items() if entity_id.startswith("group."))

    def project(entity_id, row):
        fields, invalid, truncated = project_group(entity_id, row)
        return fields, invalid, {"member_list_truncated"} if truncated else set()

    return _list(contract, request, rows, project, _source_reasons(states), session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


async def list_scenes(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                      known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of scenes, or a closed ``contracts.refusal``.

    ``budget`` is the characters the whole reply may take.
    """

    contract = c.SCENES
    fingerprint = codec.fingerprint({})
    position = paging.open_cursor(codec, request.cursor, fingerprint)

    try:
        session = session_factory(contract.reads)
        states = await session.inventory("states")
        registry = await session.inventory("entity_registry")
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None
    if states.status == core.UNAVAILABLE:
        raise c.refusal("sources_unavailable")

    # A dropped state row may have been a scene.
    reasons = _source_reasons(states)
    if registry.status == core.UNAVAILABLE:
        reasons.add("entity_registry_unavailable")
    else:
        # Registry drift counts only through a scene's own platform.
        reasons |= _source_reasons(registry)
    rows = ((entity_id, row) for entity_id, row in states.value.items() if entity_id.startswith("scene."))

    def project(entity_id, row):
        fields, invalid, truncated = project_scene(row)
        platform, status = _platform(entity_id, registry, invalid)
        return ({"name": fields["name"], "icon": fields["icon"], "scene_id": fields["scene_id"],
                 "platform": platform, "platform_status": status,
                 "member_count": fields["member_count"], "entity_ids": fields["entity_ids"],
                 "entity_ids_truncated": fields["entity_ids_truncated"]},
                sorted(invalid), {"member_list_truncated"} if truncated else set())

    return _list(contract, request, rows, project, reasons, session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


@dataclass(slots=True)
class _HelperIndex:
    """Registry rows that may be one helper type's entities.

    ``matches``: ``unique_id`` to ``(entity_id, row)`` claims. A row whose
    platform is not text may be any type's, so its ``unique_id`` is
    uncertain; a row of this platform or an unknown one whose ``unique_id``
    is not text may be any helper's, so every helper without a single
    certain claim is uncertain.
    """

    matches: dict[str, list[tuple[str, dict]]] = field(default_factory=dict)
    uncertain_ids: set[str] = field(default_factory=set)
    uncertain_all: bool = False


def _helper_index(registry, helper_type: str) -> _HelperIndex:
    index = _HelperIndex()
    for entity_id, row in registry.value.items():
        platform, unique_id = row.get("platform"), row.get("unique_id")
        if type(platform) is str and platform != helper_type:
            continue  # another platform's row, drifted or not, is never a claim
        if type(unique_id) is not str:
            index.uncertain_all = True
        elif type(platform) is not str:
            index.uncertain_ids.add(unique_id)
        else:
            index.matches.setdefault(unique_id, []).append((entity_id, row))
    return index


def _registry_name(row: dict, stored_name: str | None, invalid: set[str]) -> str | None:
    # ha-mcp 9.2.0: the registry name, else its original name, else the
    # stored name; a drifted name before a usable one is withheld.
    for key in ("name", "original_name"):
        value = row.get(key)
        if value is not None and type(value) is not str:
            invalid.add("name")
            return None
        if value:
            return value
    return stored_name


_YAML_SOURCE = "configuration_files"
_OPTIONS_SOURCE = "stored_options"


def _yaml_failure(outcome: Any) -> str:
    """The ``configuration_files`` source reason of an unread outcome: the
    reader's closed ``error_code``, else ``read_failed``."""

    code = outcome.get("error_code") if type(outcome) is dict else None
    return code if type(code) is str and c.YAML_READ_FAILURE.fullmatch(code) else "read_failed"


def _yaml_helpers(results, session) -> tuple[dict[str, list], set[str]]:
    """The YAML helpers of each read domain and their reasons, recorded in
    ``session.sources`` as the ``configuration_files`` source. A failed
    domain's reason is the reader's closed ``error_code``."""

    items: dict[str, list] = {}
    reasons: set[str] = set()
    failed = []
    for helper_type, outcome in results:
        found, own = project_yaml_helpers(helper_type, outcome)
        if "configuration_files_unavailable" in own:
            failed.append(_yaml_failure(outcome))
        items[helper_type] = found
        reasons |= own
    status = (core.UNAVAILABLE if results and len(failed) == len(results)
              else core.PARTIAL if reasons else core.COMPLETE)
    session.sources.append({
        "source": _YAML_SOURCE, "status": status, "reason": failed[0] if failed else None,
        "partial": sorted(reasons), "observed": sum(len(found) for found in items.values()),
        "observed_at": iso(session.clock()),
    })
    return items, reasons


_YAML_PHASE_DEADLINE = {"success": False, "error_code": "yaml_phase_deadline"}


def _drop_late(task: asyncio.Task) -> None:
    """Retrieve an abandoned read's outcome so it is never logged; the
    result itself is discarded."""

    if not task.cancelled():
        task.exception()


async def _read_yaml(yaml_reader, helper_types, known_secrets: tuple,
                     clock: Callable[[], float]) -> list[tuple[str, Any]]:
    """``(type, outcome)`` for each YAML domain, read one after another
    through ``yaml_reader`` (``search.config_files.read_native_yaml_path``).
    The domains share ``contracts.YAML_PHASE_SECONDS``: no read starts after
    it, and a read still running when it ends is abandoned (HAMCP-676 Codex
    R1-01; the reader's own deadline is checked cooperatively in its worker
    thread, so it does not bound the wait). A domain not read, or abandoned,
    is the failure ``yaml_phase_deadline``, and a late result is discarded.
    A domain whose read raised has no outcome."""

    results: list[tuple[str, Any]] = []
    began = clock()
    expired = False
    for helper_type in helper_types:
        remaining = c.YAML_PHASE_SECONDS - (clock() - began)
        if expired or remaining <= 0:
            results.append((helper_type, dict(_YAML_PHASE_DEADLINE)))
            continue
        task = asyncio.ensure_future(yaml_reader(helper_type, known_secrets))
        done, _ = await asyncio.wait((task,), timeout=remaining)
        if not done:
            task.cancel()
            task.add_done_callback(_drop_late)
            results.append((helper_type, dict(_YAML_PHASE_DEADLINE)))
            expired = True
            continue
        try:
            reply = task.result()
        except Exception:  # noqa: BLE001 - fail closed; the reader logs its causes.
            reply = None
        results.append((helper_type, reply[0] if type(reply) is tuple and len(reply) == 3 else None))
    return results


async def _read_entry_options(options_reader, session) -> OptionsRead | None:
    """The stored config-entry options (D29), recorded in ``session.sources``
    as ``stored_options`` (``observed_at`` is the file's modification time);
    ``None`` when the read failed."""

    try:
        result = await run_bulk(options_reader)
    except Exception:  # noqa: BLE001 - fail closed; the reader logs its causes.
        result = None
    read = type(result) is OptionsRead and result.status == "read"
    observed_at = iso(session.clock())
    if read:
        try:
            observed_at = iso(datetime.fromtimestamp(result.mtime, timezone.utc))
        except (TypeError, ValueError, OverflowError, OSError):
            read = False
    cause = result.cause if type(result) is OptionsRead and type(result.cause) is str else "storage_unreadable"
    session.sources.append({
        "source": _OPTIONS_SOURCE, "status": core.COMPLETE if read else core.UNAVAILABLE,
        "reason": None if read else cause, "partial": [],
        "observed": len(result.entries) if read else 0, "observed_at": observed_at,
    })
    return result if read else None


def _shown_options(tree: Any) -> Any:
    # A withheld or cut node stays as null, so the shape is visible.
    if tree is WITHHELD:
        return None
    if type(tree) is dict:
        return {key: _shown_options(value) for key, value in tree.items()}
    if type(tree) is list:
        return [_shown_options(value) for value in tree]
    return tree


def _options_fields(entry_id: str | None, options: OptionsRead | None, own: set[str]) -> dict:
    """``include_options`` fields of one row: a flow helper's stored options
    (D29), or ``not_applicable`` on another source's row."""

    if entry_id is None:
        return {"options": None, "options_redacted": None, "options_truncated": None,
                "options_status": "not_applicable"}
    if options is None:
        return {"options": None, "options_redacted": None, "options_truncated": None,
                "options_status": "not_read"}
    stored_entry = options.entries.get(entry_id)
    if stored_entry is None:
        return {"options": None, "options_redacted": None, "options_truncated": None,
                "options_status": "not_stored"}
    if stored_entry.redacted:
        own.add("redacted_by_policy")
    if stored_entry.truncated or stored_entry.omitted:
        own.add("truncated_text")
    return {"options": None if stored_entry.omitted else _shown_options(stored_entry.options),
            "options_redacted": stored_entry.redacted, "options_truncated": stored_entry.truncated,
            "options_status": "omitted" if stored_entry.omitted else "read"}


@dataclass(frozen=True, slots=True)
class _Helper:
    source: str  # storage, yaml or config_entry
    helper_type: str
    helper_id: str
    name: str | None
    name_state: str  # ok, withheld or invalid


def _flow_index(registry) -> tuple[dict[str, list[str]], bool]:
    """Registry entity ids by ``config_entry_id``, and whether any row's
    ``config_entry_id`` is not text or null (every flow helper is then
    uncertain)."""

    by_entry: dict[str, list[str]] = {}
    uncertain = False
    for entity_id, row in registry.value.items():
        entry_id = row.get("config_entry_id")
        if entry_id is None:
            continue
        if type(entry_id) is not str:
            uncertain = True
            continue
        by_entry.setdefault(entry_id, []).append(entity_id)
    return by_entry, uncertain


async def list_helpers(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                       known_secrets: tuple, codec: CursorCodec, budget: int,
                       yaml_reader: Callable[..., Any], options_reader: Callable[[], Any] | None,
                       yaml_clock: Callable[[], float] = time.monotonic) -> dict:
    """One page of one helper type, of ``all``, or a closed ``contracts.refusal``.

    The session declares only ``contracts.helper_reads(helper_type)``. A
    single type's list is read first, and an unreadable one refuses before
    the registry is read; under ``all`` an unreadable list is the partial
    reason ``helper_source_unavailable`` and only every list unreadable
    refuses. A storage type's YAML helpers come from ``yaml_reader``
    (``search.config_files.read_native_yaml_path``) per domain, within
    ``contracts.YAML_PHASE_SECONDS`` (no read starts after it on
    ``yaml_clock``, and one still running when it ends is abandoned); a flow
    helper's stored options from ``options_reader`` (D29) only with
    ``include_options``.
    """

    contract = c.HELPERS
    helper_type = request.get("helper_type")
    include_options = request.get("include_options") == "true"
    fingerprint = codec.fingerprint(dict(request.filters))
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    every = helper_type == c.ALL_HELPERS
    reads = c.helper_reads(helper_type)
    lists, registry_read = reads[:-1], reads[-1]
    reasons: set[str] = set()
    helpers: list[_Helper] = []
    entries: dict[str, Any] = {}
    try:
        session = session_factory(reads)
        available = 0
        for name in lists:
            result = await (session.person_rows() if name == "persons" else session.inventory(name))
            if result.status == core.UNAVAILABLE:
                # A single type has one list, so it refuses below.
                reasons.add("helper_source_unavailable")
                continue
            available += 1
            reasons |= _source_reasons(result)
            if name == "persons":
                for person_id, row in result.value.items():
                    stored_name = row.get("name")
                    helpers.append(_Helper("storage" if row.get("source") == "storage" else "yaml", "person",
                                           person_id, None if stored_name is INVALID else stored_name,
                                           "invalid" if stored_name is INVALID else "ok"))
            elif name == "helper_config_entries":
                for entry_id, row in result.value.items():
                    domain, title = row.get("domain"), row.get("title")
                    if type(domain) is not str or c.INTEGRATION_DOMAIN.fullmatch(domain) is None:
                        reasons.add("malformed_rows")
                        continue
                    if not every and domain != helper_type:
                        continue
                    entries[entry_id] = row
                    helpers.append(_Helper("config_entry", domain, entry_id,
                                           title if type(title) is str else None,
                                           "ok" if type(title) is str else "invalid"))
            else:
                stored_type = name.removesuffix("_list")
                for helper_id, row in result.value.items():
                    stored_name, drifted = project_helper(row)
                    helpers.append(_Helper("storage", stored_type, helper_id, stored_name,
                                           "invalid" if drifted else "ok"))
        if not available:
            raise c.refusal("sources_unavailable")
        registry = await session.inventory(registry_read)
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None

    yaml_types = c.YAML_HELPER_TYPES if every else tuple(t for t in c.YAML_HELPER_TYPES if t == helper_type)
    if yaml_types:
        found, yaml_reasons = _yaml_helpers(await _read_yaml(yaml_reader, yaml_types, known_secrets, yaml_clock), session)
        reasons |= yaml_reasons
        for yaml_type in yaml_types:
            helpers.extend(_Helper("yaml", yaml_type, item_id, name, state)
                           for item_id, name, state in found[yaml_type])
    options = None
    if include_options and entries and options_reader is not None:
        options = await _read_entry_options(options_reader, session)
    if include_options and entries and options is None:
        reasons.add("options_unavailable")

    if registry.status == core.UNAVAILABLE:
        reasons.add("entity_registry_unavailable")
    else:
        # Registry drift counts only through a helper's own claims.
        reasons |= _source_reasons(registry)
    # Home Assistant keeps a YAML and a storage item that share an id: neither is joined.
    by_source: dict[str, set] = {}
    for helper in helpers:
        if helper.source in ("storage", "yaml") and helper.helper_type != "person":
            by_source.setdefault(helper.source, set()).add((helper.helper_type, helper.helper_id))
    clashes = by_source.get("storage", set()) & by_source.get("yaml", set())
    indexes: dict[str, _HelperIndex] = {}
    flow_index = None

    def join_unique(helper: _Helper, invalid: set[str]) -> tuple:
        """``(entity_id, entity_ids, name, original_name, status)`` by ``unique_id``."""

        name = helper.name
        if registry.status == core.UNAVAILABLE:
            return None, None, name, None, "unresolved"
        if (helper.helper_type, helper.helper_id) in clashes:
            invalid.add("entity_id")
            return None, None, name, None, "unresolved"
        if helper.helper_type not in indexes:
            indexes[helper.helper_type] = _helper_index(registry, helper.helper_type)
        index = indexes[helper.helper_type]
        claims = index.matches.get(helper.helper_id, ())
        if len(claims) == 1 and helper.helper_id not in index.uncertain_ids:
            entity_id, entry = claims[0]
            return entity_id, [entity_id], _registry_name(entry, name, invalid), name, "resolved"
        if claims or helper.helper_id in index.uncertain_ids or index.uncertain_all:
            invalid.add("entity_id")  # never a guess between claims
            return None, None, name, None, "unresolved"
        if registry.dropped:
            return None, None, name, None, "unresolved"
        return None, [], name, None, "not_registered"

    def join_entry(helper: _Helper, invalid: set[str]) -> tuple:
        """The same by ``config_entry_id``: one entity is joined as above;
        several are all listed and the helper keeps its title."""

        nonlocal flow_index
        name = helper.name
        if registry.status == core.UNAVAILABLE:
            return None, None, name, None, "unresolved"
        if flow_index is None:
            flow_index = _flow_index(registry)
        by_entry, uncertain = flow_index
        if uncertain:
            invalid.add("entity_id")
            return None, None, name, None, "unresolved"
        entity_ids = sorted(by_entry.get(helper.helper_id, ()))
        if len(entity_ids) == 1:
            entry = registry.value[entity_ids[0]]
            return entity_ids[0], entity_ids, _registry_name(entry, name, invalid), name, "resolved"
        if entity_ids:
            return None, entity_ids, name, None, "resolved"
        if registry.dropped:
            return None, None, name, None, "unresolved"
        return None, [], name, None, "not_registered"

    def project(_key, helper: _Helper):
        invalid: set[str] = set()
        own: set[str] = set()
        if helper.name_state == "invalid":
            invalid.add("name")
        elif helper.name_state == "withheld":
            own.add("redacted_by_policy")
        flow = helper.source == "config_entry"
        entity_id, entity_ids, name, original_name, status = (
            join_entry if flow else join_unique)(helper, invalid)
        truncated = entity_ids is not None and len(entity_ids) > c.MAX_MEMBERS
        if truncated:
            entity_ids = entity_ids[:c.MAX_MEMBERS]
            own.add("member_list_truncated")
        fields = {"id": helper.helper_id, "helper_type": helper.helper_type, "source": helper.source,
                  "entry_id": helper.helper_id if flow else None, "entity_id": entity_id,
                  "entity_ids": entity_ids, "entity_ids_truncated": truncated, "name": name,
                  "original_name": original_name, "entity_status": status}
        if include_options:
            fields.update(_options_fields(helper.helper_id if flow else None, options, own))
        return fields, sorted(invalid), own

    return _list(contract, request,
                 ((f"{helper.source}:{helper.helper_type}:{helper.helper_id}", helper) for helper in helpers),
                 project, reasons, session, position=position, fingerprint=fingerprint,
                 known_secrets=known_secrets, codec=codec, budget=budget)


def _resource_identities(resources, mode: str | None, reasons: set[str]) -> list[tuple[str, dict]]:
    """``(resource_id, row)`` in Core's order. A stored resource keeps
    Core's ``id``; a row without one is named by its 1-based position only
    when the mode is known to be ``yaml`` (Core's YAML resources have no
    id), else it is dropped as malformed. Positions count every row Core
    sent, so a dropped row never renumbers the rest."""

    rows = []
    for position, row in enumerate(resources.value, start=1):
        if row is None:
            continue  # dropped by the projection; already malformed_rows
        resource_id = row.get("id")
        if resource_id is None and mode == "yaml":
            rows.append((f"position-{position:05d}", {**row, "id_kind": "position"}))
        elif type(resource_id) is str and core.ROW_ID.fullmatch(resource_id):
            rows.append((resource_id, {**row, "id_kind": "stored"}))
        else:
            reasons.add("malformed_rows")
    return rows


async def list_dashboard_resources(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                                   known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of dashboard resources, or a closed ``contracts.refusal``.

    The resources are read first; an unreadable list refuses before the
    mode is read. An unreadable or drifted mode leaves ``resource_mode``
    null and the result partial.
    """

    contract = c.DASHBOARD_RESOURCES
    fingerprint = codec.fingerprint({})
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    try:
        session = session_factory(contract.reads)
        resources = await session.listed("dashboard_resources")
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None
    if resources.status == core.UNAVAILABLE:
        raise c.refusal("sources_unavailable")
    try:
        info = await session.info("dashboard_resource_mode")
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None

    reasons = _source_reasons(resources)
    mode = None if info.status == core.UNAVAILABLE else info.value.get("resource_mode")
    if mode not in c.RESOURCE_MODES:
        reasons.add("resource_mode_unavailable")
        mode = None
    rows = _resource_identities(resources, mode, reasons)

    def project(_resource_id, row):
        fields, invalid = project_resource(row)
        return {"id_kind": row["id_kind"], **fields}, invalid, set()

    head = {"resource_mode": mode}
    page = _list(contract, request, rows, project, reasons, session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget - len(_compact(head)))
    return {**head, **page}


class _Places:
    """HAMCP-683: an entity's ``friendly_name``, ``state``, effective area,
    floor and labels from sources each read at most once per call
    (HAMCP-634: never one request per row).

    The area is the entity's own, else its device's, else the device's main
    parent's (``effective_entity_area_id``); the labels are the entity's and
    its device's (ha-mcp 9.2.0 ``_effective_labels_for_entry``), sorted by
    id. A source that could not be read nulls only the fields it feeds and
    sets ``unavailable``; a value of the wrong kind is withheld and named.
    """

    def __init__(self) -> None:
        self.states = self.devices = self.areas = self.floors = self.labels = None
        self.device_areas: dict[str, str | None] = {}
        self.unavailable = False

    @staticmethod
    def _usable(result) -> bool:
        return result is not None and result.status != core.UNAVAILABLE

    async def read(self, session, ids, placements) -> "_Places":
        placements = [place for place in placements if place is not None]
        if ids:
            self.states = await session.inventory("states")
        device_ids = {place["device_id"] for place in placements if type(place["device_id"]) is str}
        if device_ids:
            self.devices = await session.inventory("device_registry")
        if self._usable(self.devices):
            self.device_areas = {device_id: effective_device_area_id(self.devices.value[device_id],
                                                                     self.devices.value)
                                 for device_id in device_ids if device_id in self.devices.value}
        area_ids = ({place["area_id"] for place in placements if type(place["area_id"]) is str}
                    | {area for area in self.device_areas.values() if type(area) is str})
        if area_ids:
            self.areas = await session.inventory("area_registry")
        floor_ids = ({self.areas.value[area]["floor_id"] for area in area_ids if area in self.areas.value}
                     if self._usable(self.areas) else set())
        if {floor for floor in floor_ids if type(floor) is str}:
            self.floors = await session.inventory("floor_registry")
        label_ids = {label for place in placements if type(place["labels"]) is tuple for label in place["labels"]}
        if self._usable(self.devices):
            for device_id in device_ids:
                labels = self.devices.value.get(device_id, {}).get("labels")
                label_ids |= set(labels) if type(labels) is tuple else set()
        if label_ids:
            self.labels = await session.inventory("label_registry")
        self.unavailable = any(result is not None and result.status == core.UNAVAILABLE
                               for result in (self.states, self.devices, self.areas, self.floors, self.labels))
        return self

    @staticmethod
    def _named(result, key: str, item_id: str, invalid: set[str], field_name: str) -> dict:
        row = result.value.get(item_id)
        name = None if row is None else row.get("name")
        if name is INVALID:
            invalid.add(field_name)
            name = None
        return {key: item_id, "name": name}

    def fields(self, entity_id: str, place, invalid: set[str]) -> dict:
        name = state = None
        if self._usable(self.states):
            row = self.states.value.get(entity_id)
            if row is not None:
                state, attributes = row["state"], row["attributes"]
                if state is INVALID:
                    invalid.add("state")
                    state = None
                if attributes is INVALID:
                    invalid.add("friendly_name")
                else:
                    name = attributes.get("friendly_name")
                    if name is not None and type(name) is not str:
                        invalid.add("friendly_name")
                        name = None
        area = floor = None
        labels: list[dict] | None = []
        if place is not None:
            area, floor = self._area(place, invalid)
            labels = self._labels(place, invalid)
        return {"friendly_name": name, "state": state, "area": area, "floor": floor, "labels": labels}

    def _device(self, place):
        device_id = place["device_id"]
        if type(device_id) is not str:
            return None, False
        if not self._usable(self.devices):
            return None, True
        return self.devices.value.get(device_id), False

    def _area(self, place, invalid: set[str]) -> tuple[dict | None, dict | None]:
        if place["area_id"] is INVALID or place["device_id"] is INVALID:
            invalid.add("area")
            return None, None
        area_id = place["area_id"]
        if area_id is None:
            device, unknown = self._device(place)
            if unknown:
                return None, None
            if device is not None and INVALID in (device["area_id"], device["parent_device_id"]):
                invalid.add("area")
                return None, None
            area_id = self.device_areas.get(place["device_id"]) if device is not None else None
        if area_id is None or not self._usable(self.areas):
            return None, None
        area = self._named(self.areas, "area_id", area_id, invalid, "area")
        row = self.areas.value.get(area_id)
        floor_id = None if row is None else row["floor_id"]
        if floor_id is INVALID:
            invalid.add("floor")
            return area, None
        if floor_id is None or not self._usable(self.floors):
            return area, None
        return area, self._named(self.floors, "floor_id", floor_id, invalid, "floor")

    def _labels(self, place, invalid: set[str]) -> list[dict] | None:
        device, unknown = self._device(place)
        own = place["labels"]
        theirs = () if device is None else device["labels"]
        if own is INVALID or theirs is INVALID:
            invalid.add("labels")
            return None
        label_ids = sorted({*own, *theirs})
        if unknown or (label_ids and not self._usable(self.labels)):
            return None
        return [self._named(self.labels, "label_id", label_id, invalid, "labels") for label_id in label_ids]


def _exposed_to(values) -> tuple[dict, list[str], Any]:
    """Each known assistant's value, the assistants withheld as invalid and
    ``is_exposed_anywhere``."""

    exposed_to, invalid = {}, []
    for assistant in core.EXPOSURE_ASSISTANTS:
        value = None if values is None else values[assistant]
        if value is INVALID:
            invalid.append(assistant)
            value = None
        exposed_to[assistant] = value
    found = list(exposed_to.values())
    anywhere = True if True in found else False if all(value is False for value in found) else None
    return exposed_to, invalid, anywhere


def _legacy_reason(legacy) -> str:
    # Core's ``require_admin`` refusal is the only classified permission failure.
    return ("legacy_exposure_admin_required" if legacy.reason == "permission_failure"
            else "legacy_exposure_unavailable")


async def get_assistant_exposure(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                                 known_secrets: tuple, budget: int) -> dict:
    """One entity's assistant exposure with its name, state, area, floor and
    labels, or a closed ``contracts.refusal``.

    A registered entity's values are its registry entry's stored
    ``should_expose`` (``None`` when nothing is stored), as in Core. For an
    entity without a registry entry, Core's admin-only exposure list
    (HAMCP-683) gives the legacy true values; the rest stay ``None``, since
    Core lists true values only, and the reply stays partial.
    """

    contract = c.ASSISTANT_EXPOSURE
    entity_id = request.get("entity_id")
    session, entry = await _read(contract, session_factory,
                                 lambda session: session.exposure_entry(entity_id))
    # One entry: its drift is the reply's own, never another row's.
    reasons = set(entry.partial)
    invalid: list[str] = []
    try:
        if entry.value is None:
            status, place = "not_registered", None
            reasons.add("not_in_entity_registry")
            legacy = await session.exposed_entities()
            if legacy.status == core.UNAVAILABLE:
                reasons.add(_legacy_reason(legacy))
                values = None
            else:
                # The list's drift (an unknown assistant or key) is this reply's too.
                reasons.update(legacy.partial)
                values = legacy.value.get(entity_id)
        else:
            status, place, values = "registered", entry.placement, entry.value
        places = await _Places().read(session, (entity_id,), [place])
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None
    exposed_to, invalid, anywhere = _exposed_to(values)
    drifted: set[str] = set()
    enrichment = places.fields(entity_id, place, drifted)
    invalid = sorted({*invalid, *drifted})
    if invalid:
        reasons.add("field_drift")
    if places.unavailable:
        reasons.add("enrichment_unavailable")

    tally = _Tally()
    clean = _Cleaner(known_secrets)
    clean_id = clean(entity_id, str, tally)
    enrichment = clean(enrichment, dict, tally)
    if tally.redacted:
        reasons.add("redacted_by_policy")
    if tally.truncated:
        reasons.add("truncated_text")
    reasons &= contract.partial_reasons
    reply = {
        "schema": contract.schema,
        "completeness": "partial" if reasons else "complete",
        "partial_reasons": sorted(reasons),
        "redaction": {"redacted_field_count": tally.redacted, "categories": sorted(tally.categories),
                      "truncated_field_count": tally.truncated},
        "sources": [dict(source) for source in session.sources],
        "entity_id": clean_id,
        "entity_status": status,
        "exposed_to": exposed_to,
        "is_exposed_anywhere": anywhere,
        "invalid_fields": invalid,
        **enrichment,
    }
    if len(_compact(reply)) > budget:
        raise c.refusal("sources_unavailable")
    return reply


def _merge_exposure_sources(session, name: str = "entity_exposure_entries") -> None:
    """One source record for a page's per-entity exposure reads: the
    worst status, the union of partial reasons and the read count."""

    mine = [source for source in session.sources if source["source"] == name]
    if len(mine) < 2:
        return
    rank = {core.COMPLETE: 0, core.PARTIAL: 1, core.UNAVAILABLE: 2}
    worst = max(mine, key=lambda source: rank[source["status"]])
    merged = {**worst, "partial": sorted({reason for source in mine for reason in source["partial"]}),
              "observed": len(mine)}
    first = session.sources.index(mine[0])
    session.sources[:] = [source for source in session.sources if source["source"] != name]
    session.sources.insert(first, merged)


_LEGACY_ONLY = object()  # a list row Core reports exposed that has no registry entry


async def list_assistant_exposure(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                                  known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of assistant exposure, or a closed ``contracts.refusal``.

    The rows are the registry's entities and (HAMCP-683) each entity without
    a registry entry that Core's admin-only exposure list reports exposed,
    in entity id order. The registry and the list are read and the cursor
    checked first; the stored exposure is read, one ``get_entries`` per 50
    entities, only for the page's registered entities, and the names,
    states and registries once for the page. An entity whose read fails has
    every value ``None`` and the result is partial. A refused list keeps
    every registry row, is partial (``legacy_exposure_admin_required``) and
    its coverage says the legacy list was not read.
    """

    contract = c.ASSISTANT_EXPOSURE_LIST
    fingerprint = codec.fingerprint({})
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, entities = await _read(contract, session_factory,
                                    lambda session: session.inventory("entity_registry"))
    reasons = _source_reasons(entities)
    try:
        legacy = await session.exposed_entities()
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None
    legacy_only: dict[str, Any] = {}
    coverage = c.EXPOSURE_COVERAGE
    if legacy.status == core.UNAVAILABLE:
        reasons.add(_legacy_reason(legacy))
        coverage = c.EXPOSURE_COVERAGE_LEGACY_UNREAD
    else:
        # Drift: a key that is not an entity id (never listed), an unknown
        # assistant or an unknown top-level key (never echoed).
        reasons.update(legacy.partial)
        legacy_only = {entity_id: values for entity_id, values in legacy.value.items()
                       if entity_id not in entities.value and any(value is not None for value in values.values())}
    rows = [*entities.value.items(), *((entity_id, _LEGACY_ONLY) for entity_id in legacy_only)]
    listing = _listing(rows, reasons, position, known_secrets=known_secrets, codec=codec)
    _clean, entries, _digest, offset = listing
    window = [entry[1:3] for entry in entries[offset: offset + request.limit]]
    ids = tuple(dict.fromkeys(entity_id for entity_id, row in window
                              if row is not _LEGACY_ONLY and type(entity_id) is str
                              and core.STRICT_ENTITY_ID.fullmatch(entity_id)))

    def placement(row):
        return None if row is _LEGACY_ONLY else {key: row.get(key, INVALID) for key in ("area_id", "device_id", "labels")}

    outcomes: dict[str, Any] = {}
    try:
        if ids:
            outcomes = await session.exposure_entries(ids)
        places = await _Places().read(session, [entity_id for entity_id, _row in window],
                                      [placement(row) for _entity_id, row in window])
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None
    _merge_exposure_sources(session)
    if places.unavailable:
        reasons.add("enrichment_unavailable")
    # A registry that dropped rows cannot show that a listed entity is absent.
    unregistered = "unresolved" if entities.dropped else "not_registered"

    def project(entity_id, row):
        drifted: set[str] = set()
        enrichment = places.fields(entity_id, placement(row), drifted)
        if row is _LEGACY_ONLY:
            exposed_to, invalid, anywhere = _exposed_to(legacy_only[entity_id])
            fields = {"entity_status": unregistered, "exposed_to": exposed_to, "is_exposed_anywhere": anywhere}
            return {**fields, **enrichment}, sorted({*invalid, *drifted}), set()
        outcome = outcomes.get(entity_id)
        if outcome is None or outcome.status == core.UNAVAILABLE or outcome.value is None:
            exposed_to, _invalid, anywhere = _exposed_to(None)
            fields = {"entity_status": "registered", "exposed_to": exposed_to, "is_exposed_anywhere": anywhere}
            return {**fields, **enrichment}, sorted(drifted), {"exposure_unavailable"}
        exposed_to, invalid, anywhere = _exposed_to(outcome.value)
        own = {"field_drift"} if outcome.status == core.PARTIAL and not invalid else set()
        fields = {"entity_status": "registered", "exposed_to": exposed_to, "is_exposed_anywhere": anywhere}
        return {**fields, **enrichment}, sorted({*invalid, *drifted}), own

    head = {"coverage": dict(coverage)}
    page = _list(contract, request, rows, project, reasons, session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget - len(_compact(head)), listing=listing)
    return {**head, **page}


# HAMCP-707: what this read does not carry, and why, stated in every reply.
# HAMCP-747 (ruling E1): the radios are in this read, on request.
SYSTEM_HEALTH_WITHHELD = (
    {
        "section": "radio_networks",
        "domains": ["matter", "thread", "zha", "zwave_js"],
        "reason": "opt_in_include_radios",
        "detail": "Thread, Matter, Z-Wave and Zigbee health: include_radios=true",
    },
)
# HAMCP-747: the reads behind each radio, in the order they are sent, and
# the domain each radio covers in SYSTEM_HEALTH_WITHHELD. ``detail="nodes"``
# with ``radio="matter"`` adds MATTER_NODE_READS. HAMCP-675 (A3): Z-Wave and
# Zigbee share one ``config_entries`` read, sent once.
RADIO_READS = {"thread": ("thread_datasets", "otbr_info", "thread_routers"), "matter": ("matter_topology",),
               "zwave": ("config_entries", "zwave_network_status"), "zigbee": ("config_entries", "zha_devices")}
RADIO_DOMAINS = {"thread": "thread", "matter": "matter", "zwave": "zwave_js", "zigbee": "zha"}
MATTER_NODE_READS = ("matter_node_diagnostics",)
MATTER_NODES_QUERY = {"radio": "matter", "detail": "nodes"}


@dataclass
class _RadioPage:
    """One page of a radio's rows before it is fitted to the reply: Matter's
    ``detail="nodes"``, or a Z-Wave or Zigbee radio named alone."""

    radio: str
    rows: list
    offset: int
    total: int
    digest: str


def _withheld(read_radios) -> list[dict]:
    """SYSTEM_HEALTH_WITHHELD less the domains of the radios read; an entry
    left with no domain is not stated."""

    read = {RADIO_DOMAINS[radio] for radio in read_radios}
    entries = []
    for entry in copy.deepcopy(list(SYSTEM_HEALTH_WITHHELD)):
        entry["domains"] = [domain for domain in entry["domains"] if domain not in read]
        if entry["domains"]:
            entries.append(entry)
    return entries


async def _read_matter(session, known_secrets: tuple, *, position, codec, monotonic):
    """The Matter section, its screen summary and, for ``detail="nodes"``
    (``position`` set), the page of node rows.

    The topology frame is parsed off the loop by the client and projected
    here in a worker thread. Diagnostics are read one node at a time, only
    for the page's nodes with a device id, while the deadline allows.
    """

    started = monotonic()
    result = await session.matter_topology()
    read_at = session.sources[-1]["observed_at"]
    graph = await run_bulk(radio_health.prepare_matter, result)
    window: list = []
    diagnostics: dict = {}
    deadline = False
    page = None
    if position is not None and graph.status == "ok":
        total = len(graph.identities)
        digest = paging.set_digest(codec, graph.identities)
        offset = position.require_set(codec, digest, total)
        window = graph.projection["nodes"][offset:offset + radio_health.MATTER_PAGE_NODES]
        for node in window:
            if node["ha_device_id"] is None:
                continue
            if monotonic() - started >= radio_health.MATTER_DEADLINE_SECONDS:
                deadline = True
                break
            # The raw identifiers are observed before projection (#750/HAMCP750-R1-01).
            diagnostics[node["id"]] = await session.matter_node_diagnostics(
                node["ha_device_id"], observe=graph.aliases.observe)
        page = (offset, total, digest)
    section, summary, rows = radio_health.matter_section(
        graph, read_at=read_at, known_secrets=known_secrets, window=window,
        diagnostics=diagnostics, deadline=deadline)
    if page is not None:
        page = _RadioPage("matter", rows, *page)
    return section, summary, page


async def _read_entry_radio(session, radio: str, choice, known_secrets: tuple, *, position, codec,
                            nodes: bool):
    """HAMCP-675 (A3): the Z-Wave or Zigbee section, its screen summary and,
    with ``position`` set (the radio named alone), the page of rows. No
    command is sent unless ``choice`` selected a loaded entry; the reply is
    projected in a worker thread."""

    if choice.outcome is not None:
        read_at = session.sources[-1]["observed_at"]
        return radio_health.unread_section(radio, choice, read_at=read_at), None, None
    if radio == "zwave":
        result = await session.zwave_network_status(choice.entry_id)
        read = radio_health.failed_read(result) or await run_bulk(radio_health.prepare_zwave, result)
    else:
        result = await session.zha_network_devices()
        read = (radio_health.failed_read(result)
                or await run_bulk(radio_health.prepare_zigbee, result, nodes))
    read_at = session.sources[-1]["observed_at"]
    window = page = None
    if position is not None and read.status == "ok":
        # The page is bound to the entry and the set of row ids, not their values.
        digest = paging.set_digest(codec, (choice.entry_id, *read.identities))
        offset = position.require_set(codec, digest, len(read.rows))
        window = read.rows[offset:offset + radio_health.RADIO_PAGE_ROWS]
        page = (offset, len(read.rows), digest)
    section, summary, rows = radio_health.entry_radio_section(
        radio, read, choice, read_at=read_at, known_secrets=known_secrets, window=window)
    if page is not None:
        page = _RadioPage(radio, rows, *page)
    return section, summary, page


async def _read_radios(session, wanted: tuple[str, ...], known_secrets: tuple, *, position=None,
                       codec=None, monotonic=time.monotonic, entry_id: str | None = None,
                       nodes: bool = False) -> tuple[dict, Any, Any]:
    """Each wanted radio's section, read one command at a time, the
    sanitizer summaries of their kept text, and the page of rows (Matter
    nodes, or a Z-Wave or Zigbee radio named alone)."""

    sections: dict[str, dict] = {}
    summaries = []
    page = None
    entries = None
    requested = tuple(RADIO_DOMAINS[radio] for radio in wanted if radio in radio_health.ENTRY_RADIOS)
    for radio in wanted:
        if radio == "thread":
            datasets = await session.thread_datasets()
            otbr = await session.otbr_info()
            routers = await session.thread_routers()
            read_at = session.sources[-1]["observed_at"]
            sections[radio], summary = radio_health.thread_section(
                datasets, otbr, routers, read_at=read_at, known_secrets=known_secrets)
            summaries.append(summary)
        elif radio == "matter":
            sections[radio], summary, page = await _read_matter(
                session, known_secrets, position=position, codec=codec, monotonic=monotonic)
            summaries.append(summary)
        else:
            if entries is None:
                entries = await session.inventory("config_entries")
            choice = radio_health.choose_entry(entries, RADIO_DOMAINS[radio], entry_id, requested)
            sections[radio], summary, radio_page = await _read_entry_radio(
                session, radio, choice, known_secrets, position=position, codec=codec, nodes=nodes)
            if summary is not None:
                summaries.append(summary)
            page = radio_page or page
    return sections, summaries, page


async def get_system_health(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                            known_secrets: tuple, budget: int, codec: CursorCodec,
                            monotonic: Callable[[], float] = time.monotonic) -> dict:
    """Core's system health in ``ha_get_system_health``'s ``platform``
    shape, or a closed ``contracts.refusal``.

    ``domain_status`` is each kept domain's status (``ok``, ``failed`` or
    ``invalid``); a failed or invalid domain has no values. A value of an
    unexpected kind is omitted and named in ``invalid_fields``.
    """

    contract = c.SYSTEM_HEALTH
    include_radios = request.get("include_radios") == "true"
    radio, detail, cursor = request.get("radio"), request.get("detail"), request.cursor
    entry_id = request.get("entry_id")
    # HAMCP-747 (ruling E1, A2): every combination is checked before any read.
    if (radio is not None or detail is not None or cursor or entry_id is not None) and not include_radios:
        raise c.refusal("invalid_arguments")
    nodes = detail == "nodes"
    # HAMCP-675 (A3): a Z-Wave or Zigbee radio named alone returns a page of
    # rows; ``entry_id`` picks a config entry and only those radios have one.
    paged = radio in radio_health.ENTRY_RADIOS
    if ((nodes and radio != "matter" and not paged) or (cursor and not (paged or nodes))
            or (entry_id is not None and radio in ("thread", "matter"))):
        raise c.refusal("invalid_arguments")
    if paged:
        query = codec.fingerprint({"radio": radio, "detail": detail or "summary", "entry_id": entry_id})
    else:
        query = codec.fingerprint(MATTER_NODES_QUERY)
    position = paging.open_cursor(codec, cursor, query) if paged or nodes else None
    wanted = (radio,) if radio else radio_health.RADIOS
    reads = contract.reads + (tuple(dict.fromkeys(name for radio in wanted for name in RADIO_READS[radio]))
                              + (MATTER_NODE_READS if nodes and radio == "matter" else ())
                              if include_radios else ())
    session, health = await _read(contract, session_factory, lambda session: session.system_health(),
                                  reads=reads)
    reasons = {"malformed_domains" if reason == "malformed_rows" else reason for reason in health.partial}
    value = health.value
    platform: dict[str, Any] = {}
    invalid: list[str] = []
    for domain, values in value["platform"].items():
        kept = {}
        for key, item in values.items():
            if item is INVALID:
                invalid.append(f"{domain}.{key}")
            else:
                kept[key] = item
        platform[domain] = kept
    statuses = dict(value["domains"])
    invalid.extend(domain for domain, status in statuses.items() if status == "invalid")
    if any(status == "failed" for status in statuses.values()):
        reasons.add("domain_failed")
    if any(item == "pending" for kept in platform.values() for item in kept.values()):
        reasons.add("values_pending")
    if not value["finished"]:
        reasons.add("stream_unfinished")
    if invalid:
        reasons.add("field_drift")
    other = list(value["other"])
    platform["other_domains"] = other[:c.MAX_OTHER_DOMAINS]
    platform["other_domains_total_count"] = len(other)
    platform["other_domains_truncated"] = len(other) > c.MAX_OTHER_DOMAINS
    if platform["other_domains_truncated"]:
        reasons.add("other_domains_truncated")

    tally = _Tally()
    platform = _Cleaner(known_secrets)(platform, dict, tally)
    radios = None
    page = None
    if include_radios:
        try:
            sections, summaries, page = await _read_radios(
                session, wanted, known_secrets, position=position, codec=codec, monotonic=monotonic,
                entry_id=entry_id, nodes=nodes)
        except core.CoreReadError:
            # The authority moved between reads: nothing read so far returns.
            raise c.refusal("authority_unavailable") from None
        for summary in summaries:
            if summary.failed_closed:
                raise c.refusal("sanitization_failed")
            tally.redacted += summary.redacted_field_count
            tally.truncated += summary.truncated_field_count
            tally.categories |= set(summary.redaction_categories)
        radios = radio_health.radios(sections)
        if radios["outcome"] == "radios_admin_required":
            reasons.add("radios_admin_required")
        elif radios["outcome"] != "ok":
            reasons.add("radios_partial")
    if tally.redacted:
        reasons.add("redacted_by_policy")
    if tally.truncated:
        reasons.add("truncated_text")

    def reply_for(reasons: set[str]) -> dict:
        reasons = reasons & contract.partial_reasons
        reply = {
            "schema": contract.schema,
            "completeness": "partial" if reasons else "complete",
            "partial_reasons": sorted(reasons),
            "redaction": {"redacted_field_count": tally.redacted, "categories": sorted(tally.categories),
                          "truncated_field_count": tally.truncated},
            "sources": [dict(source) for source in session.sources],
            "stream": "finished" if value["finished"] else "unfinished",
            "platform": platform,
            "domain_status": statuses,
            "invalid_fields": sorted(invalid),
            "withheld_sections": _withheld(wanted if include_radios else ()),
        }
        if radios is not None:
            reply["radios"] = radios
        return reply

    reply = reply_for(reasons)
    # HAMCP-747: border routers, then Matter partitions, are cut from the end
    # before the reply refuses.
    for name, part in (("thread", "border_routers"), ("matter", "topology")):
        holder = (radios or {}).get(name, {}).get(part, {})
        if name == "matter":
            holder = holder.get("partitions", {})
        while len(_compact(reply)) > budget and holder.get("items"):
            holder["items"].pop()
            holder["truncated"] = True
            section = radios[name]
            section["complete"] = False
            if section["outcome"] == "ok":
                section["outcome"] = "partial"
            radios["outcome"] = radio_health.radios_outcome(
                {radio: radios[radio] for radio in radios["requested"]})
            reasons.add("radios_truncated")
            reply = reply_for(reasons)
    if page is not None:
        # HAMCP-747 (A2, ruling E4): the page takes the room left. HAMCP-675
        # (A3): a Z-Wave or Zigbee section with more to come is not complete,
        # one character more ("false" for "true").
        section = radios[page.radio]
        if page.radio == "matter":
            key, identity, flip = "nodes", "id", 0
            extra = {"diagnostics_withheld": list(radio_health.DIAGNOSTICS_WITHHELD)}
        else:
            (key, identity), flip, extra = radio_health.RADIO_ROWS[page.radio], 1, {}
        section[key] = None
        room = budget - len(_compact(reply_for(reasons))) + len("null") - flip
        section[key] = paging.fill_page(
            page.rows, codec=codec, query=query, digest=page.digest, offset=page.offset,
            total=page.total, row_key="items", identity=identity, budget=room, legacy_count=False,
            legacy_truncated=False, extra=extra)
        if flip and section[key]["has_more"]:
            section["complete"] = False
        reply = reply_for(reasons)
    if len(_compact(reply)) > budget:
        raise c.refusal("sources_unavailable")
    return reply


# HAMCP-681: a stored read that ends in one of these looks the id up in the
# configuration files; any other failure refuses.
_SCENE_YAML_FALLBACK = frozenset({"not_found", "permission_failure"})


def _scene_hash_withheld(body: Any, known_secrets: tuple) -> str | None:
    """HAMCP-681 (Codex R1-02): why a stored scene body may not be hashed,
    or ``None``. The whole body Core returned is checked, the fields the
    projection drops or withholds as invalid included, under the strict
    sanitizer with ``known_secrets``: a body it would change in any way
    (a known secret, a credential-shaped value or key, a marker
    collision) is ``redacted``, and one it cannot check is ``unhashable``.
    A hash of such a body would let a caller test guesses of a value the
    reply never shows."""

    try:
        result = sanitize_untrusted_data(body, known_secrets=known_secrets)
    except Exception:  # noqa: BLE001 - fail closed: never hash a body not checked.
        return "unhashable"
    if result.failed_closed:
        return "unhashable"
    if result.redacted_field_count or result.value != body:
        return "redacted"
    return None


async def _yaml_scene(yaml_reader, config_id: str, known_secrets: tuple, session, stored_reason: str):
    """HAMCP-681: the scene of ``config_id`` from the configuration files'
    ``scene:`` items, its projection and its reasons, recorded in
    ``session.sources`` as the ``configuration_files`` source; a closed
    refusal when there is no single such scene."""

    [(_, outcome)] = await _read_yaml(yaml_reader, ("scene",), known_secrets, time.monotonic)
    matches, reasons = project_yaml_scenes(outcome, config_id)
    unavailable = "configuration_files_unavailable" in reasons
    session.sources.append({
        "source": _YAML_SOURCE, "status": core.UNAVAILABLE if unavailable else
        core.PARTIAL if reasons else core.COMPLETE,
        "reason": _yaml_failure(outcome) if unavailable else None,
        "partial": sorted(reasons), "observed": len(matches), "observed_at": iso(session.clock()),
    })
    if len(matches) == 1:
        found = project_scene_config({**matches[0], "id": config_id}, config_id)
        if found.status != core.UNAVAILABLE:
            return found, reasons
    elif not matches and not reasons and stored_reason == "permission_failure":
        # Only a complete read with no scene says the files hold none
        # (Cursor r1 C1-01); an unfinished read falls through.
        raise c.refusal("admin_required")
    elif not matches and not reasons:
        raise c.refusal("not_found")
    # Unreadable, incomplete, more than one scene of the id, or a scene
    # whose shape Core would not load: never a guess.
    raise c.refusal("sources_unavailable")


async def get_scene_config(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                           known_secrets: tuple, budget: int, yaml_reader=None) -> dict:
    """One scene's configuration, or a closed ``contracts.refusal``.

    The stored configuration (``source: stored``) comes from Core, which
    allows this read to an administrator only. HAMCP-681: when Core has no
    stored scene of the id (404) or refuses the token (401), the id is
    looked up in the configuration files' ``scene:`` items, includes and
    packages too, on the read-only mount (``source: configuration_files``).
    Found nowhere is ``not_found``; a refused token with no YAML scene, every
    file read, is ``admin_required``; a YAML scene found while the stored
    read was refused is partial (``stored_config_admin_required``). Every
    key of the body is returned: keys outside the scene schema in
    ``other_keys``. A value of an unexpected kind is omitted and named in
    ``invalid_fields``.

    ``config_hash`` is the automation rule (``tools.compatibility.stored_config_hash``), over a stored
    body only, withheld when the reply redacts anything or the whole body,
    fields not returned included, holds a value the sanitizer would redact.
    """

    contract = c.SCENE_CONFIG
    config_id = request.get("config_id")
    try:
        session = session_factory(contract.reads)
        found = await session.scene_config(config_id)
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None
    source, reasons = "stored", set()
    if found.status == core.UNAVAILABLE:
        if found.reason not in _SCENE_YAML_FALLBACK or yaml_reader is None:
            raise c.refusal("sources_unavailable")
        stored_reason = found.reason
        found, reasons = await _yaml_scene(yaml_reader, config_id, known_secrets, session, stored_reason)
        source = "configuration_files"
        if stored_reason == "permission_failure":
            reasons.add("stored_config_admin_required")
    value = found.value
    reasons |= set(found.partial)
    invalid = sorted(key for key in ("name", "icon", "metadata") if value[key] is INVALID)
    if invalid:
        reasons.add("field_drift")
    # A configuration-file string that carries the reader's redaction marker
    # is withheld whole by the shared sanitizer (marker collision): it
    # counts and names that category, never the reader's own.
    tally = _Tally()
    config = _Cleaner(known_secrets)({
        "name": None if value["name"] is INVALID else value["name"],
        "icon": None if value["icon"] is INVALID else value["icon"],
        "entities": dict(sorted(value["entities"].items())),
        "metadata": None if value["metadata"] is INVALID else value["metadata"],
        "other_keys": value["other_keys"],
    }, dict, tally)
    if tally.redacted:
        reasons.add("redacted_by_policy")
    if tally.truncated:
        reasons.add("truncated_text")
    reasons &= contract.partial_reasons
    if source != "stored":
        config_hash, hash_reason = None, "configuration_files"
    elif tally.redacted:
        config_hash, hash_reason = None, "redacted"
    elif withheld := _scene_hash_withheld(value["body"], known_secrets):
        config_hash, hash_reason = None, withheld
    else:
        config_hash, hash_reason = stored_config_hash(value["body"])
    reply = {
        "schema": contract.schema,
        "completeness": "partial" if reasons else "complete",
        "partial_reasons": sorted(reasons),
        "redaction": {"redacted_field_count": tally.redacted, "categories": sorted(tally.categories),
                      "truncated_field_count": tally.truncated},
        "sources": [dict(source_row) for source_row in session.sources],
        "config_id": config_id,
        "source": source,
        **config,
        "entity_count": len(config["entities"]),
        "config_hash": config_hash,
        "config_hash_unavailable_reason": hash_reason,
        "invalid_fields": invalid,
    }
    if len(_compact(reply)) > budget:
        raise c.refusal("sources_unavailable")
    return reply


async def list_zones(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                     known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of zones, or a closed ``contracts.refusal``.

    A zone's ``source`` is ``storage`` when its entity is registered on the
    ``zone`` platform (its stored id is the ``unique_id``), ``not_stored``
    when it is not registered or is another platform's (a YAML zone,
    ``zone.home``), and ``None`` when the registry cannot say.
    """

    contract = c.ZONES
    fingerprint = codec.fingerprint({})
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, zone_states = await _read(contract, session_factory,
                                       lambda session: session.inventory("states"))
    try:
        entities = await session.inventory("entity_registry")
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None

    # A dropped state row may have been a zone.
    reasons = _source_reasons(zone_states)
    if entities.status == core.UNAVAILABLE:
        reasons.add("entity_registry_unavailable")
    else:
        # Registry drift counts only through a zone's own source.
        reasons |= _source_reasons(entities)
    rows = ((entity_id, row) for entity_id, row in zone_states.value.items() if entity_id.startswith("zone."))

    def project(entity_id, row):
        fields, drifted, own = project_zone(row)
        invalid = set(drifted)
        drift: list[str] = []
        platform, status = _platform(entity_id, entities, drift)
        source = zone_id = None
        if drift:
            invalid.add("source")
        elif status == "not_registered" or (status == "resolved" and platform != "zone"):
            source = "not_stored"
        elif status == "resolved":
            unique_id = entities.value[entity_id].get("unique_id")
            if type(unique_id) is str:
                source, zone_id = "storage", unique_id
            else:
                invalid.add("zone_id")
        return {"zone_id": zone_id, "source": source, **fields}, sorted(invalid), own

    return _list(contract, request, rows, project, reasons, session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


async def list_todo_lists(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                          known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of to-do lists with their item counts by status and first
    items, or a closed ``contracts.refusal``.

    Items are read only for the page's window, one ``todo/item/list`` read
    per list, after the cursor is checked. A list whose read fails has
    ``item_counts`` and ``items`` null and the result is partial. HAMCP-599
    (sheet B1, "your data to your own AI clients"): each list returns its
    first ``TODO_ITEMS_KEPT`` items' summary, status, due date and
    description; the rest are counted (``items_truncated``,
    ``todo_items_truncated``). HAMCP-679: each item also returns its ``uid``
    and ``completed`` time, and each list its open-count ``state`` with a
    ``state_reason`` for Core's ``unknown`` or ``unavailable``.
    """

    contract = c.TODO_LISTS
    fingerprint = codec.fingerprint({})
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, todo_states = await _read(contract, session_factory,
                                       lambda session: session.inventory("states"))
    # A dropped state row may have been a to-do list.
    reasons = _source_reasons(todo_states)
    rows = [(entity_id, row) for entity_id, row in todo_states.value.items() if entity_id.startswith("todo.")]
    listing = _listing(rows, reasons, position, known_secrets=known_secrets, codec=codec)
    _clean, entries, _digest, offset = listing
    try:
        counts = await session.todo_item_counts([entry[1] for entry in entries[offset: offset + request.limit]])
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None

    def project(entity_id, row):
        fields, invalid = project_todo_list(row)
        outcome = None if counts.status == core.UNAVAILABLE else counts.items.get(entity_id)
        if outcome is None or outcome.status == core.UNAVAILABLE:
            return ({**fields, "item_counts": None, "items": None, "items_truncated": False}, invalid,
                    {"item_counts_unavailable"})
        own = set()
        if outcome.value["unrecognized"]:
            own.add("unrecognized_item_status")
        elif outcome.status == core.PARTIAL:
            own.add("field_drift")
        for _fields, withheld in outcome.entries:
            if withheld:
                invalid = sorted({*invalid, *withheld})
        if outcome.dropped:
            own.add("todo_items_truncated")
        return ({**fields, "item_counts": dict(outcome.value), "items": [dict(entry) for entry, _ in outcome.entries],
                 "items_truncated": bool(outcome.dropped)}, invalid, own)

    return _list(contract, request, rows, project, reasons, session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget, listing=listing)


def _query_matches(row: Any, query: str) -> bool:
    # ha-mcp 9.2.0 ``_filter_by_query`` with ``exact_match``: the stripped,
    # lower-cased query is a substring of the lower-cased domain or title. A
    # blank query is a substring of every text, so it keeps every entry.
    return any(query in (text.lower() if type(text) is str else "")
               for text in (row.get("domain"), row.get("title")))


async def list_config_entries(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                              known_secrets: tuple, codec: CursorCodec, budget: int,
                              options_reader: Callable[[], Any] | None = None) -> dict:
    """One page of config entries with their state, reason and log level,
    or a closed ``contracts.refusal`` (HAMCP-645).

    Every entry is listed, whatever its state. ``domain``, ``state`` and
    ``entry_id`` narrow the listing after one ``config_entries/get`` read; an
    entry's data and unique id are never returned, its options only with
    ``include_options``. ``log_level`` is
    the integration domain's effective level from ``logger/log_info``: null
    for a domain Core does not list, and null on every row (with
    ``log_levels_unavailable``) when that read fails.

    ``include_subentries`` (HAMCP-601; requires ``entry_id``, as ha-mcp's
    ``ha_get_integration``) adds that one entry's subentries from one
    ``config_entries/subentries/list`` read (admin only in Core). A failed read
    leaves ``subentries`` null and names ``subentries_unavailable``.

    HAMCP-685: ``query`` keeps the entries whose domain or title holds it,
    case-insensitively, as ha-mcp's ``ha_get_integration`` (a blank query
    keeps every entry). HAMCP-669: ``include_options`` adds each listed
    entry's stored options from ``options_reader`` (D29), recorded as the
    ``stored_options`` source; an unread file leaves every row's options
    null and names ``options_unavailable``.
    """

    contract = c.CONFIG_ENTRIES
    wanted_entry, include_subentries = request.get("entry_id"), request.get("include_subentries") == "true"
    if include_subentries and wanted_entry is None:
        raise c.refusal("invalid_arguments")
    fingerprint = codec.fingerprint(dict(request.filters))
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, entries = await _read(contract, session_factory,
                                   lambda session: session.inventory("config_entries"))
    reasons = _source_reasons(entries)
    try:
        levels = await session.inventory("log_levels")
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None
    if levels.status == core.UNAVAILABLE:
        reasons.add("log_levels_unavailable")
        level_rows = None
    else:
        reasons |= _source_reasons(levels)
        level_rows = levels.value
    domain, wanted_state = request.get("domain"), request.get("state")
    query = (request.get("query") or "").strip().lower()
    include_options = request.get("include_options") == "true"
    rows = [(entry_id, row) for entry_id, row in entries.value.items()
            if (domain is None or row.get("domain") == domain)
            and (wanted_state is None or row.get("state") == wanted_state)
            and (wanted_entry is None or entry_id == wanted_entry)
            and _query_matches(row, query)]
    options = None
    if include_options and rows and options_reader is not None:
        options = await _read_entry_options(options_reader, session)
    if include_options and rows and options is None:
        reasons.add("options_unavailable")
    subentries = None
    if include_subentries and rows:
        try:
            listed = await session.config_entry_subentries(wanted_entry)
        except core.CoreReadError:
            raise c.refusal("authority_unavailable") from None
        if listed.status == core.UNAVAILABLE:
            reasons.add("subentries_unavailable")
        else:
            reasons |= _source_reasons(listed)
            fields_, invalid_, own_ = project_subentries(listed.value)
            # A key outside Core's four on any subentry is drift on this entry.
            subentries = (fields_, invalid_, own_ | ({"field_drift"} if "field_drift" in listed.partial else set()))

    def project(entry_id, row):
        fields, invalid = project_config_entry(row, level_rows)
        own: set[str] = set()
        if include_subentries:
            if subentries is None:
                fields.update(subentry_count=None, subentries=None, subentries_truncated=None)
            else:
                extra, extra_invalid, own = subentries
                fields.update(extra)
                invalid = sorted({*invalid, *extra_invalid})
        if include_options:
            # include_subentries needs entry_id, so ``own`` is one row's set.
            fields.update(_options_fields(entry_id, options, own))
        return fields, invalid, own

    return _list(contract, request, rows, project, reasons, session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


async def list_repairs(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                       known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of repair issues, or a closed ``contracts.refusal``
    (HAMCP-645).

    Active issues by default; ``include_dismissed`` adds the dismissed
    (``ignored``) ones. An issue is identified by ``repair_id``
    (``domain/issue_id``): two domains may use one ``issue_id``. Only
    ha-mcp 9.2.0's projection fields are returned, so an issue's
    translation placeholders and learn-more URL never are.
    """

    contract = c.REPAIRS
    fingerprint = codec.fingerprint(dict(request.filters))
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, issues = await _read(contract, session_factory, lambda session: session.repair_issues())
    include_dismissed = request.get("include_dismissed") == "true"
    rows = []
    for issue in issues.value:
        # An issue whose ``ignored`` is unreadable is kept: never hide one.
        if issue["ignored"] is True and not include_dismissed:
            continue
        rows.append((f"{issue['domain']}/{issue['issue_id']}", issue))

    def project(_repair_id, issue):
        fields, invalid = project_repair(issue)
        return fields, invalid, set()

    return _list(contract, request, rows, project, _source_reasons(issues), session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


async def list_dead_entities(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                             known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of dead entities, or a closed ``contracts.refusal``
    (HAMCP-645).

    ``stale_restored``: a state Core restored and left ``unavailable``
    (``attributes.restored`` is true). ``orphan``: a registered entity that
    is not disabled and has no state. An unreadable registry lists the
    stale states only and is partial (``entity_registry_unavailable``).
    """

    contract = c.DEAD_ENTITIES
    fingerprint = codec.fingerprint({})
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, states = await _read(contract, session_factory,
                                  lambda session: session.inventory("state_rows"))
    try:
        registry = await session.inventory("entity_registry_rows")
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None
    reasons = _source_reasons(states)
    registered = None
    if registry.status == core.UNAVAILABLE:
        reasons.add("entity_registry_unavailable")
    else:
        reasons |= _source_reasons(registry)
        registered = registry.value
    rows = []
    for entity_id, state in states.value.items():
        attributes = state.get("attributes")
        if (state.get("state") == "unavailable" and type(attributes) is dict
                and attributes.get("restored") is True):
            rows.append((entity_id, ("stale_restored", state)))
    if registered is not None:
        for entity_id, entry in registered.items():
            if entity_id not in states.value and entry.get("disabled_by") is None:
                rows.append((entity_id, ("orphan", None)))

    def project(entity_id, row):
        kind, state = row
        entry = None if registered is None else registered.get(entity_id)
        fields, invalid = project_dead_entity(entity_id, kind, state, entry)
        return fields, invalid, set()

    return _list(contract, request, rows, project, reasons, session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


async def list_config_flows(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                            known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of in-progress config flows, or a closed
    ``contracts.refusal`` (HAMCP-645).

    One ``config_entries/flow/progress`` read, which Core allows an
    administrator only: a non-administrator token is refused with
    ``sources_unavailable``. Only each flow's integration, source and step
    are returned.
    """

    contract = c.CONFIG_FLOWS
    fingerprint = codec.fingerprint({})
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, flows = await _read(contract, session_factory, lambda session: session.inventory("config_flows"))

    def project(_flow_id, row):
        fields, invalid = project_config_flow(row)
        return fields, invalid, set()

    return _list(contract, request, list(flows.value.items()), project, _source_reasons(flows), session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


async def list_themes(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                      known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of theme names, or a closed ``contracts.refusal``
    (HAMCP-621).

    One ``frontend/get_themes`` read. A theme's CSS variables are never
    read into a row: a row is its name. The reply also carries
    ``default_theme`` and ``default_dark_theme`` (``null`` when Core sends
    none). Core replies an empty ``themes`` with no ``default_dark_theme``
    key in safe or recovery mode; that is partial (``themes_not_loaded``),
    never read as "no themes", while a real empty set stays complete.
    """

    contract = c.THEMES
    fingerprint = codec.fingerprint({})
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, themes = await _read(contract, session_factory, lambda session: session.theme_names())
    value = themes.value
    reasons = set(themes.partial)
    if not value["loaded"]:
        reasons.add("themes_not_loaded")

    return _list(contract, request, [(name, None) for name in value["names"]], lambda _name, _row: ({}, [], set()),
                 reasons, session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget,
                 extra={key: value[key] for key in contract.extra_fields})


async def list_persons(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                       known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of people, or a closed ``contracts.refusal`` (HAMCP-645).

    One ``person/list`` read: the storage and YAML people merged and
    tagged with their ``source``. A person's linked user id and picture
    path are never returned.
    """

    contract = c.PERSONS
    fingerprint = codec.fingerprint({})
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, people = await _read(contract, session_factory, lambda session: session.person_rows())

    return _list(contract, request, list(people.value.items()), lambda _id, row: project_person(row),
                 _source_reasons(people), session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


async def get_todo_items(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                         known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of one to-do list's items, or a closed
    ``contracts.refusal`` (HAMCP-645).

    One ``todo/item/list`` read of ``entity_id`` (a ``todo.*`` entity; Core
    refuses another or an unknown one, so the read refuses with
    ``sources_unavailable``). ``status`` keeps the items with that status
    after the read. Items stay in Core's order: ``item_id`` is the zero-padded
    position and a short hash of the item's ``uid``. HAMCP-679: Core's
    ``uid`` and ``completed`` time are also returned as their own fields.
    """

    contract = c.TODO_ITEMS
    entity_id = request.get("entity_id")
    fingerprint = codec.fingerprint(dict(request.filters))
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, listed = await _read(contract, session_factory,
                                  lambda session: session.todo_item_rows(entity_id))
    wanted = request.get("status")
    rows = []
    for index, item in enumerate(listed.value):
        status = item.get("status") if item is not INVALID else None
        if wanted is not None and status != wanted:
            continue
        rows.append((todo_item_identity(index, item), item))

    return _list(contract, request, rows, lambda _id, item: project_todo_item(item),
                 _source_reasons(listed), session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)



async def get_calendar_events(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                              known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of one calendar's events in one window, or a closed
    ``contracts.refusal`` (HAMCP-645).

    One read of Core's calendar events route in Core's order: each event's
    summary, start, end, all-day flag, description, location and whether it
    recurs, and (HAMCP-678) Core's uid, rrule, recurrence_id and status. A
    window whose end is not after its
    start, a bound without an offset or an entity that is not a calendar is
    ``invalid_arguments`` before any read.
    """

    contract = c.CALENDAR_EVENTS
    entity_id, start, end = (request.get(key) for key in ("entity_id", "start", "end"))
    try:
        core.calendar_events_arguments(entity_id, start, end)
    except core.CoreReadError:
        raise c.refusal("invalid_arguments") from None
    fingerprint = codec.fingerprint(dict(request.filters))
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, listed = await _read(contract, session_factory,
                                  lambda session: session.calendar_events(entity_id, start, end))
    rows = [(calendar_event_identity(index, event), event) for index, event in enumerate(listed.value)]

    return _list(contract, request, rows, lambda _id, event: project_calendar_event(event),
                 _source_reasons(listed), session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


def _area_counts(state_ids, entities, devices, areas, invalid: set[str]) -> tuple[dict, int]:
    """Entity counts by effective registry area, and the entities counted
    in none (ha-mcp 9.2.0 ``_record_entity_area``). An invalid ``area_id``,
    ``device_id`` or ``parent_device_id`` counts as absent and is named."""

    for device in devices.values():
        for field_name in ("area_id", "parent_device_id"):
            if device.get(field_name) is INVALID:
                invalid.add(f"device_registry.{field_name}")
    device_areas = {device_id: effective_device_area_id(row, devices) for device_id, row in devices.items()}
    counts = dict.fromkeys(areas, 0)
    unassigned = 0
    for entity_id in state_ids:
        entity = entities.get(entity_id)
        area_id = None
        if entity is not None:
            for field_name in ("area_id", "device_id"):
                if entity.get(field_name) is INVALID:
                    invalid.add(f"entity_registry.{field_name}")
            area_id = effective_entity_area_id(entity, device_areas)
        if area_id in counts:
            counts[area_id] += 1
        else:
            unassigned += 1
    return counts, unassigned


def _repairs(issues, invalid: set[str]) -> tuple[list[dict], int]:
    """The issues that are not ignored, in Core's order, each in the twin's
    field order with invalid values withheld; and the ignored count."""

    active: list[dict] = []
    dismissed = 0
    for issue in issues:
        ignored = issue["ignored"]
        if ignored is INVALID:
            invalid.add("repair_issues.ignored")
            continue
        if ignored:
            dismissed += 1
            continue
        position = len(active)
        kept = {}
        for field_name, value in issue.items():
            if value is INVALID or (field_name == "severity" and value is not None
                                    and value not in c.REPAIR_SEVERITIES) or (
                    field_name == "translation_placeholders" and not _placeholders_valid(value)):
                if position < c.MAX_REPAIRS:
                    # Only a returned issue's fields are named.
                    invalid.add(f"repairs[{position}].{field_name}")
            else:
                kept[field_name] = value
        active.append(kept)
    return active, dismissed


def _placeholders_valid(value) -> bool:
    """HAMCP-684: null, or at most ``MAX_REPAIR_PLACEHOLDERS`` text-to-text
    entries within ``MAX_REPAIR_PLACEHOLDER_CHARS`` of compact JSON."""

    if value is None:
        return True
    return (len(value) <= c.MAX_REPAIR_PLACEHOLDERS
            and all(type(key) is str and type(item) is str for key, item in value.items())
            and len(_compact(value)) <= c.MAX_REPAIR_PLACEHOLDER_CHARS)


def _bound_total(rows: list[dict], field_name: str, total: int, tally: _Tally) -> None:
    """HAMCP-684: the rows' non-null ``field_name`` values share ``total``
    characters of compact JSON, in row order; from the first past it on,
    each is omitted and counted as truncated text."""

    used = 0
    for row in rows:
        value = row.get(field_name)
        if value is None:
            continue
        used += len(_compact(value))
        if used > total:
            del row[field_name]
            tally.truncated += 1


def _overview_entity(_entity_id: str, row) -> tuple[dict, list[str], set[str]]:
    """HAMCP-684: one opt-in ``get_overview`` entity row, ha-mcp 9.2.0
    ``_overview`` ``entity_data``: the ``friendly_name`` attribute (null
    when it has none) and the state."""

    invalid = []
    state = row["state"]
    if state is INVALID:
        invalid.append("state")
        state = None
    name = None
    attributes = row["attributes"]
    if attributes is INVALID:
        invalid.append("attributes")
    else:
        name = attributes.get("friendly_name")
        if name is not None and type(name) is not str:
            invalid.append("friendly_name")
            name = None
    return {"friendly_name": name, "state": state}, invalid, set()


async def get_overview(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                       known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """The cautious system overview (sheet C8), or a closed
    ``contracts.refusal``. HAMCP-599 (sheet B1, "your data to your own AI
    clients"): ``system_info`` also returns Core's ``location_name``,
    ``time_zone`` and ``language``; ``base_url`` is still not returned.
    HAMCP-684: also each area's name, Core's ``state``, a repair's
    ``learn_more_url`` and, with ``include_entities``, one page of entity
    rows (of the ``domains`` given, else all) in entity_id order, the
    overview repeated above each page. The area names, the
    ``learn_more_url`` values and the placeholders each share a total; past
    it each is omitted and counted as truncated text. An overview too large
    for the reply, or for a page with it, refuses as ``sources_unavailable``.

    Only the states are required. An unreadable ``get_config``, registry or
    repair list leaves its part null with a partial reason; the rest is
    returned. Counts cover every entity in the states; the twin's
    visibility filter is not applied. A cursor or ``domains`` without
    ``include_entities`` is ``invalid_arguments`` before any read.
    """

    contract = c.OVERVIEW
    listed = request.get("include_entities") == "true"
    wanted = request.get("domains")
    if not listed and (request.cursor or wanted is not None):
        raise c.refusal("invalid_arguments")
    fingerprint = position = None
    if listed:
        fingerprint = codec.fingerprint(dict(request.filters))
        position = paging.open_cursor(codec, request.cursor, fingerprint)
    session, entity_states = await _read(contract, session_factory,
                                         lambda session: session.inventory("states"))
    try:
        config = await session.info("core_config")
        registries = {name: await session.inventory(name)
                      for name in ("area_registry", "entity_registry", "device_registry")}
        issues = await session.repair_issues()
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None

    reasons = _source_reasons(entity_states)
    invalid: set[str] = set()
    domains: dict[str, dict[str, int]] = {}
    updates: list[str] = []
    for entity_id, row in entity_states.value.items():
        domain = entity_id.split(".", 1)[0]
        stats = domains.setdefault(domain, {"count": 0, "unavailable_count": 0, "unknown_count": 0})
        stats["count"] += 1
        value = row["state"]
        if value is INVALID:
            invalid.add("states.state")
        elif value in ("unavailable", "unknown"):
            stats[f"{value}_count"] += 1
        elif domain == "update" and value == "on":
            updates.append(entity_id)
    ordered = sorted(domains.items(), key=lambda item: (-item[1]["count"], item[0]))
    domain_stats = [{"domain": domain, **stats} for domain, stats in ordered[:c.MAX_OVERVIEW_DOMAINS]]
    if len(ordered) > c.MAX_OVERVIEW_DOMAINS:
        reasons.add("domains_truncated")
    updates.sort()
    if len(updates) > c.MAX_UPDATE_IDS:
        reasons.add("updates_truncated")

    system_info = None
    if config.status == core.UNAVAILABLE:
        reasons.add("system_info_unavailable")
    else:
        system_info = {}
        for key in ("version", "location_name", "time_zone", "language", "state"):
            value = config.value[key]
            if value is INVALID:
                invalid.add(f"core_config.{key}")
                value = None
            system_info[key] = value

    areas = registries["area_registry"]
    area_counts = unassigned = None
    if any(result.status == core.UNAVAILABLE for result in registries.values()):
        reasons.add("areas_unavailable")
    else:
        # Registry drift counts only through a field the counts use.
        for result in registries.values():
            reasons |= _source_reasons(result)
        area_counts, unassigned = _area_counts(entity_states.value, registries["entity_registry"].value,
                                               registries["device_registry"].value, areas.value, invalid)

    repair_count = dismissed = repairs = None
    if issues.status == core.UNAVAILABLE:
        reasons.add("repairs_unavailable")
    else:
        reasons |= _source_reasons(issues)
        active, dismissed = _repairs(issues.value, invalid)
        repair_count = len(active)
        repairs = active[:c.MAX_REPAIRS]
        if len(active) > c.MAX_REPAIRS:
            reasons.add("repairs_truncated")

    tally = _Tally()
    if repairs:
        _bound_total(repairs, "translation_placeholders", c.MAX_REPAIR_PLACEHOLDER_TOTAL_CHARS, tally)
    listing = None
    if listed:
        shown_domains = None if wanted is None else frozenset(wanted.split(","))
        rows = [(entity_id, row) for entity_id, row in entity_states.value.items()
                if shown_domains is None or entity_id.split(".", 1)[0] in shown_domains]
        listing = _listing(rows, reasons, position, known_secrets=known_secrets, codec=codec)
        clean = listing[0]
    else:
        clean = _Cleaner(known_secrets)
    area_analysis = None
    if area_counts is not None:
        area_analysis = []
        for clean_id, raw_id, count, id_tally in _identities(clean, area_counts.items(), reasons):
            tally.add(id_tally)
            name = areas.value[raw_id]["name"]
            if name is INVALID:
                invalid.add("area_registry.name")
                name = None
            area_analysis.append({"area_id": clean_id,
                                  "name": None if name is None else clean(name, str, tally), "count": count})
        if len(area_analysis) > c.MAX_OVERVIEW_AREAS:
            reasons.add("areas_truncated")
            area_analysis = area_analysis[:c.MAX_OVERVIEW_AREAS]
        _bound_total(area_analysis, "name", c.MAX_OVERVIEW_AREA_NAME_TOTAL_CHARS, tally)
    body = clean({
        "system_info": system_info,
        "system_summary": {"total_entities": len(entity_states.value), "total_domains": len(domains),
                           "total_areas": None if areas.status == core.UNAVAILABLE else len(areas.value)},
        "domain_stats": domain_stats,
        "repairs": repairs,
        "updates": {"count": len(updates), "entity_ids": updates[:c.MAX_UPDATE_IDS],
                    "entity_ids_truncated": len(updates) > c.MAX_UPDATE_IDS,
                    # HAMCP-647b: labels only; they never change which ids are returned.
                    "basis": "state_on_only", "entity_ids_cap": c.MAX_UPDATE_IDS},
    }, dict, tally)
    if body["repairs"]:
        _bound_total(body["repairs"], "learn_more_url", c.MAX_REPAIR_LEARN_MORE_URL_TOTAL_CHARS, tally)
    if invalid:
        reasons.add("field_drift")
    if tally.redacted:
        reasons.add("redacted_by_policy")
    if tally.truncated:
        reasons.add("truncated_text")
    overview = {
        "system_info": body["system_info"],
        "system_summary": body["system_summary"],
        "domain_stats": body["domain_stats"],
        "domains_truncated": len(ordered) > c.MAX_OVERVIEW_DOMAINS,
        "area_analysis": area_analysis,
        "areas_truncated": "areas_truncated" in reasons,
        "unassigned_entity_count": unassigned,
        "repair_count": repair_count,
        "dismissed_repair_count": dismissed,
        "repairs": body["repairs"],
        "repairs_truncated": "repairs_truncated" in reasons,
        "updates": body["updates"],
        "withheld": list(c.OVERVIEW_WITHHELD),
        "invalid_fields": sorted(invalid),
    }
    if listed:
        # The head counts the overview's own redactions and reasons; each
        # page counts only the rows it shows. An overview too large for a
        # page refuses as the overview alone does (B7-HEADROOM-01).
        try:
            return _list(contract, request, (), _overview_entity, reasons, session,
                         position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                         codec=codec, budget=budget, listing=listing, head=(overview, tally))
        except GovernanceError as error:
            if error.details.get("reason") != "page_exceeds_response_limit":
                raise
            raise c.refusal("sources_unavailable") from None
    reasons &= contract.partial_reasons
    reply = {
        "schema": contract.schema,
        "completeness": "partial" if reasons else "complete",
        "partial_reasons": sorted(reasons),
        "redaction": {"redacted_field_count": tally.redacted, "categories": sorted(tally.categories),
                      "truncated_field_count": tally.truncated},
        "sources": [dict(source) for source in session.sources],
        **overview,
    }
    if len(_compact(reply)) > budget:
        raise c.refusal("sources_unavailable")
    return reply
