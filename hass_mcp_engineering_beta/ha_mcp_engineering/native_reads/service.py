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

import json
from typing import Any, Callable, Iterable

from .. import paging
from ..incident_logs.cursor import CursorCodec
from ..sanitization import ReferenceMarkerRegistry, sanitize_untrusted_data
from ..search import core_contracts as core
from ..search.core_reads import INVALID
from . import contracts as c
from .projections import project_category, project_group, project_label, project_scene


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
            raise c.NativeReadError("sanitization_failed")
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
) -> dict:
    """One page of ``rows`` (``(raw_id, row)``), each projected only when
    it falls in the page's window.

    ``project`` returns a row's fields, its sorted invalid field names and
    its own reasons beside ``field_drift``.
    """

    clean = _Cleaner(known_secrets)
    entries = _identities(clean, rows, reasons)
    digest = paging.set_digest(codec, [entry[0] for entry in entries])
    offset = position.require_set(codec, digest, len(entries))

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
        raise c.NativeReadError("authority_unavailable") from None
    if primary.status == core.UNAVAILABLE:
        raise c.NativeReadError("sources_unavailable")
    return session, primary


def _source_reasons(result) -> set[str]:
    # Dropped rows are request-wide; drift is judged per row by its
    # projection, never from another row.
    return set(result.partial) - {"field_drift"}


async def list_labels(request: c.ListRequest, *, session_factory: Callable[[tuple], Any],
                      known_secrets: tuple, codec: CursorCodec, budget: int) -> dict:
    """One page of labels, or a closed ``NativeReadError``."""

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
    """One page of one scope's categories, or a closed ``NativeReadError``."""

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
    """One page of ``group.*`` entities, or a closed ``NativeReadError``."""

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
    """One page of scenes, or a closed ``NativeReadError``.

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
        raise c.NativeReadError("authority_unavailable") from None
    if states.status == core.UNAVAILABLE:
        raise c.NativeReadError("sources_unavailable")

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
