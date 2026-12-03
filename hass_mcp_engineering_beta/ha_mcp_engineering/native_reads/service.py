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

from dataclasses import dataclass, field
import json
from typing import Any, Callable, Iterable

from .. import paging
from ..incident_logs.cursor import CursorCodec
from ..sanitization import ReferenceMarkerRegistry, sanitize_untrusted_data
from ..search import core_contracts as core
from ..search.core_reads import INVALID
from . import contracts as c
from .projections import (
    project_category, project_group, project_helper, project_label, project_resource, project_scene,
    project_todo_list, project_zone,
)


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
    def __init__(self, known_secrets: tuple) -> None:
        self.known_secrets = tuple(known_secrets)
        self.registry = ReferenceMarkerRegistry()

    def __call__(self, value: Any, kind: type, tally: _Tally) -> Any:
        result = sanitize_untrusted_data(value, known_secrets=self.known_secrets,
                                         max_string=c.MAX_TEXT, registry=self.registry)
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
) -> dict:
    """One page of ``window``, its head counting only the rows it shows."""

    def head_for(kept, omitted=()) -> dict:
        # A kept row counts its id and fields; an oversized row omitted from
        # the page shows only its sanitized id in ``omitted_ids``. Both keep
        # their own reasons: an omitted row never reaches a later page.
        counted = _Tally()
        page_reasons = set(reasons)
        for key in kept:
            for tally in tallies[key]:
                counted.add(tally)
            page_reasons |= row_reasons[key]
        for key in omitted:
            counted.add(tallies[key][0])
            page_reasons |= row_reasons[key]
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
        }

    # The page is sized against the whole window's head; the returned head
    # counts only what the page shows, so it is never longer.
    page = paging.fill_page(
        window, codec=codec, query=fingerprint, digest=digest, offset=offset, total=total,
        row_key=contract.row_key, identity=contract.identity,
        budget=budget - len(_compact(head_for(tallies))),
    )
    kept = [row[contract.identity] for row in page[contract.row_key]]
    reply = {**head_for(kept, page.get("omitted_ids", ())), **page}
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
             known_secrets: tuple, codec: CursorCodec) -> tuple:
    """``(clean, entries, digest, offset)``: the sanitized identities and the
    cursor's checked position in them."""

    clean = _Cleaner(known_secrets)
    entries = _identities(clean, rows, reasons)
    digest = paging.set_digest(codec, [entry[0] for entry in entries])
    offset = position.require_set(codec, digest, len(entries))
    return clean, entries, digest, offset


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
) -> dict:
    """One page of ``rows`` (``(raw_id, row)``), each projected only when
    it falls in the page's window.

    ``project`` returns a row's fields, its sorted invalid field names and
    its own reasons beside ``field_drift``. ``listing`` is ``_listing``'s
    result when the caller needed the window before projecting.
    """

    clean, entries, digest, offset = listing or _listing(rows, reasons, position,
                                                         known_secrets=known_secrets, codec=codec)

    window, tallies, row_reasons = [], {}, {}
    for key, raw_id, row, id_tally in entries[offset: offset + request.limit]:
        fields, invalid, own = project(raw_id, row)
        row_reasons[key] = ({"field_drift"} if invalid else set()) | own
        field_tally = _Tally()
        fields = clean(fields, dict, field_tally)
        tallies[key] = (id_tally, field_tally)
        window.append({contract.identity: key, **fields, "invalid_fields": invalid})
    return _page(contract, window, tallies, row_reasons, reasons, session, codec=codec,
                 fingerprint=fingerprint, digest=digest, offset=offset, total=len(entries), budget=budget)


async def _read(contract: c.ListContract, session_factory, reader) -> tuple[Any, Any]:
    """``(session, primary)``; the primary source unreadable refuses."""

    try:
        session = session_factory(contract.reads)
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


async def list_helpers(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                       known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of one storage helper type, or a closed ``contracts.refusal``.

    The session declares only the type's collection and the entity
    registry; the collection is read first, and an unreadable one refuses
    before the registry is read.
    """

    contract = c.HELPERS
    helper_type = request.get("helper_type")
    fingerprint = codec.fingerprint(dict(request.filters))
    position = paging.open_cursor(codec, request.cursor, fingerprint)
    collection, registry_read = c.helper_reads(helper_type)
    try:
        session = session_factory((collection, registry_read))
        stored = await session.inventory(collection)
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None
    if stored.status == core.UNAVAILABLE:
        raise c.refusal("sources_unavailable")
    try:
        registry = await session.inventory(registry_read)
    except core.CoreReadError:
        raise c.refusal("authority_unavailable") from None

    reasons = _source_reasons(stored)
    if registry.status == core.UNAVAILABLE:
        reasons.add("entity_registry_unavailable")
        index = None
    else:
        # Registry drift counts only through a helper's own claims.
        reasons |= _source_reasons(registry)
        index = _helper_index(registry, helper_type)

    def project(helper_id, row):
        stored_name, drifted = project_helper(row)
        invalid = set(drifted)
        name, entity_id, original_name, status = stored_name, None, None, "unresolved"
        if index is not None:
            claims = index.matches.get(helper_id, ())
            if len(claims) == 1 and helper_id not in index.uncertain_ids:
                entity_id, entry = claims[0]
                name = _registry_name(entry, stored_name, invalid)
                original_name, status = stored_name, "resolved"
            elif claims or helper_id in index.uncertain_ids or index.uncertain_all:
                invalid.add("entity_id")  # never a guess between claims
            elif not registry.dropped:
                status = "not_registered"
        return ({"helper_type": helper_type, "entity_id": entity_id, "name": name,
                 "original_name": original_name, "entity_status": status}, sorted(invalid), set())

    return _list(contract, request, ((helper_id, row) for helper_id, row in stored.value.items()),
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


async def get_assistant_exposure(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                                 known_secrets: tuple, budget: int) -> dict:
    """One entity's stored assistant exposure, or a closed
    ``contracts.refusal``.

    Each known assistant's value is the registry's stored ``should_expose``,
    or ``None`` when nothing is stored. An entity without a registry entry
    has every value ``None``: Core keeps its settings outside the registry,
    which this read does not reach.
    """

    contract = c.ASSISTANT_EXPOSURE
    entity_id = request.get("entity_id")
    session, entry = await _read(contract, session_factory,
                                 lambda session: session.exposure_entry(entity_id))
    # One entry: its drift is the reply's own, never another row's.
    reasons = set(entry.partial)
    invalid: list[str] = []
    if entry.value is None:
        status = "not_registered"
        reasons.add("not_in_entity_registry")
        exposed_to = {assistant: None for assistant in core.EXPOSURE_ASSISTANTS}
    else:
        status = "registered"
        exposed_to = {}
        for assistant in core.EXPOSURE_ASSISTANTS:
            value = entry.value[assistant]
            if value is INVALID:
                invalid.append(assistant)
                value = None
            exposed_to[assistant] = value
    if invalid:
        reasons.add("field_drift")
    values = list(exposed_to.values())
    anywhere = True if True in values else False if all(value is False for value in values) else None

    tally = _Tally()
    clean = _Cleaner(known_secrets)
    clean_id = clean(entity_id, str, tally)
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
        "invalid_fields": sorted(invalid),
    }
    if len(_compact(reply)) > budget:
        raise c.refusal("sources_unavailable")
    return reply


async def get_system_health(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                            known_secrets: tuple, budget: int) -> dict:
    """Core's system health in ``ha_get_system_health``'s ``platform``
    shape, or a closed ``contracts.refusal``.

    ``domain_status`` is each kept domain's status (``ok``, ``failed`` or
    ``invalid``); a failed or invalid domain has no values. A value of an
    unexpected kind is omitted and named in ``invalid_fields``.
    """

    contract = c.SYSTEM_HEALTH
    session, health = await _read(contract, session_factory, lambda session: session.system_health())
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
        "stream": "finished" if value["finished"] else "unfinished",
        "platform": platform,
        "domain_status": statuses,
        "invalid_fields": sorted(invalid),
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
        fields, drifted = project_zone(row)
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
        return {"zone_id": zone_id, "source": source, **fields}, sorted(invalid), set()

    return _list(contract, request, rows, project, reasons, session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget)


async def list_todo_lists(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                          known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of to-do lists with their item counts by status, or a
    closed ``contracts.refusal``.

    Item counts are read only for the page's window, one ``todo/item/list``
    read per list, after the cursor is checked. A list whose read fails has
    ``item_counts`` null and the result is partial; no item's text is read
    out (sheet C4).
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
            return {**fields, "item_counts": None}, invalid, {"item_counts_unavailable"}
        own = set()
        if outcome.value["unrecognized"]:
            own.add("unrecognized_item_status")
        elif outcome.status == core.PARTIAL:
            own.add("field_drift")
        return {**fields, "item_counts": dict(outcome.value)}, invalid, own

    return _list(contract, request, rows, project, reasons, session,
                 position=position, fingerprint=fingerprint, known_secrets=known_secrets,
                 codec=codec, budget=budget, listing=listing)
