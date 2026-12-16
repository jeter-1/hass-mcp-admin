"""Public native read-only lists (HAMCP-591: labels, categories, groups,
storage helpers, dashboard resources, one entity's assistant exposure, zones,
to-do lists, system health and the overview; scenes, HAMCP-445).

The input boundary validates the raw arguments before SDK coercion and never
reflects a refused value. Each report reuses native search's Core read
session factory (``tools.search.SEARCH``), configured at application start,
so it reads only the fixed ``search.core_contracts`` reads under this
request's Core lease. Nothing falls back to a delegated read.
"""

from __future__ import annotations

import time
from typing import Annotated, Literal

from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ToolAnnotations
from pydantic import Field

from .. import paging
from ..errors import ErrorCode, GovernanceError
from ..incident_logs.cursor import CursorCodec
from ..native_reads import contracts, service
from ..providers.routing import native_list_policy_allows_read
from ..search import config_files
from ..request_context import current_telemetry
from ..tool_framework import run_structured
from .compatibility import SETTINGS, ListCursor
from .search import SEARCH

SCENE_CURSORS = CursorCodec(contracts.SCENES.name)
LABEL_CURSORS = CursorCodec(contracts.LABELS.name)
CATEGORY_CURSORS = CursorCodec(contracts.CATEGORIES.name)
GROUP_CURSORS = CursorCodec(contracts.GROUPS.name)
HELPER_CURSORS = CursorCodec(contracts.HELPERS.name)
RESOURCE_CURSORS = CursorCodec(contracts.DASHBOARD_RESOURCES.name)
EXPOSURE_LIST_CURSORS = CursorCodec(contracts.ASSISTANT_EXPOSURE_LIST.name)
ZONE_CURSORS = CursorCodec(contracts.ZONES.name)
TODO_CURSORS = CursorCodec(contracts.TODO_LISTS.name)
CONFIG_ENTRY_CURSORS = CursorCodec(contracts.CONFIG_ENTRIES.name)
REPAIR_CURSORS = CursorCodec(contracts.REPAIRS.name)
DEAD_ENTITY_CURSORS = CursorCodec(contracts.DEAD_ENTITIES.name)
CONFIG_FLOW_CURSORS = CursorCodec(contracts.CONFIG_FLOWS.name)
PERSON_CURSORS = CursorCodec(contracts.PERSONS.name)
THEME_CURSORS = CursorCodec(contracts.THEMES.name)
TODO_ITEM_CURSORS = CursorCodec(contracts.TODO_ITEMS.name)
CALENDAR_EVENT_CURSORS = CursorCodec(contracts.CALENDAR_EVENTS.name)
OVERVIEW_CURSORS = CursorCodec(contracts.OVERVIEW.name)
SYSTEM_HEALTH_CURSORS = CursorCodec(contracts.SYSTEM_HEALTH.name)
DATA_PROVIDERS = ("direct_ha_api",)
# list_helpers also reads YAML helpers (HAMCP-676), get_scene_config YAML
# scenes (HAMCP-681) and list_config_entries stored options (HAMCP-669), from
# the read-only configuration mount (``search.config_files``,
# ``native_reads.options_reader``).
HELPER_DATA_PROVIDERS = ("direct_ha_api", config_files.NATIVE_YAML_PROVIDER)

_READ_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
)
# Core's system health callbacks probe the cloud and version servers
# (``system_health.async_check_can_reach_url``), so the read is open world,
# as ha_get_system_health discloses.
_HEALTH_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True,
)
_SCENES_PARTIAL = ("The scene list is partial: see partial_reasons and each scene's invalid_fields "
                   "and platform_status.")
_ROWS_PARTIAL = "The list is partial: see partial_reasons and each row's invalid_fields."
_GROUPS_PARTIAL = ("The group list is partial: see partial_reasons, each group's invalid_fields "
                   "and entity_ids_truncated.")
_HELPERS_PARTIAL = ("The helper list is partial: see partial_reasons and each helper's invalid_fields "
                    "and entity_status.")
_RESOURCES_PARTIAL = ("The resource list is partial: see partial_reasons and each resource's "
                      "invalid_fields.")
_EXPOSURE_PARTIAL = ("The exposure answer is partial: see partial_reasons, entity_status and "
                     "invalid_fields.")
_EXPOSURE_LIST_PARTIAL = ("The exposure list is partial: see partial_reasons and each entity's "
                          "invalid_fields and exposed_to.")
_ZONES_PARTIAL = ("The zone list is partial: see partial_reasons and each zone's invalid_fields "
                  "and source.")
_TODO_PARTIAL = ("The to-do list list is partial: see partial_reasons and each list's invalid_fields "
                 "and item_counts.")
_CONFIG_ENTRIES_PARTIAL = ("The config entry list is partial: see partial_reasons and each entry's "
                           "invalid_fields, log_level and subentries.")
_REPAIRS_PARTIAL = "The repair list is partial: see partial_reasons and each issue's invalid_fields."
_DEAD_PARTIAL = ("The dead entity list is partial: see partial_reasons and each entity's "
                 "invalid_fields and since_basis.")
_FLOWS_PARTIAL = ("The config flow list is partial: see partial_reasons and each flow's "
                  "invalid_fields.")
_THEMES_PARTIAL = ("The theme list is partial: see partial_reasons (themes_not_loaded means Home Assistant may "
                   "be in safe or recovery mode, so its themes are not loaded) and each theme's invalid_fields.")
_PERSONS_PARTIAL = ("The person list is partial: see partial_reasons and each person's "
                    "invalid_fields and device_trackers.")
_TODO_ITEMS_PARTIAL = ("The to-do item list is partial: see partial_reasons and each item's "
                       "invalid_fields.")
_CALENDAR_EVENTS_PARTIAL = ("The calendar event list is partial: see partial_reasons and each event's "
                            "invalid_fields.")
_SCENE_CONFIG_PARTIAL = ("The scene configuration is partial: see partial_reasons and "
                         "invalid_fields.")
_HEALTH_PARTIAL = ("The system health answer is partial: see partial_reasons, stream, domain_status "
                   "and invalid_fields.")
_OVERVIEW_PARTIAL = ("The overview is partial: see partial_reasons, the null parts and "
                     "invalid_fields.")
_REDACTED = ("Engineering withheld credential-like text or shortened long strings; see "
             "redaction.")


def _response_limit() -> int:
    return min(60_000, SETTINGS.response_size_limit)


async def _run(contract: contracts.ListContract, summary: str, partial_warning: str,
               arguments: dict, report, *, providers: tuple[str, ...] = DATA_PROVIDERS) -> str:
    metadata = {"provider": "engineering", "data_providers": list(providers),
                "fallback": "none", "fallback_occurred": False, "completeness": "failed"}
    warnings: list[str] = []

    async def action():
        if not native_list_policy_allows_read(contract.name):
            raise GovernanceError(ErrorCode.PROVIDER_PROHIBITED)
        request = contracts.validate_list_arguments(arguments, contract)
        if SEARCH.session_factory is None:
            raise contracts.refusal("authority_unavailable")
        reply = await report(
            request, session_factory=SEARCH.session_factory, known_secrets=SEARCH.known_secrets,
            budget=_response_limit() - paging.ENVELOPE_RESERVE_CHARS,
        )
        metadata["completeness"] = reply["completeness"]
        if reply["partial_reasons"]:
            warnings.append(partial_warning)
        if reply["redaction"]["redacted_field_count"] or reply["redaction"]["truncated_field_count"]:
            warnings.append(_REDACTED)
        telemetry = current_telemetry()
        if telemetry:
            telemetry.completeness = reply["completeness"]
            telemetry.result_status = "partial" if reply["partial_reasons"] else "success"
        return reply

    return await run_structured(contract.name, summary, action, warnings=warnings,
                                metadata=metadata, response_limit=_response_limit())


async def list_scenes(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant scenes. Read-only.

    Each scene's entity_id, name, icon, scene_id (the stored id of a UI
    scene; null for most integration scenes), platform (from the entity
    registry, with platform_status), member_count and entity_ids (its
    member entities, up to 1000, with entity_ids_truncated). A scene's body,
    its state (the time it was last activated) and its context are never
    returned. Pages in entity_id order: pass next_cursor back as cursor
    while has_more is true; a changed scene set refuses the cursor. An
    unreadable entity registry or an unexpected field makes the result
    partial with reasons. Never activates, creates, changes, reloads or
    deletes a scene.
    """

    return await _run(contracts.SCENES, "Returned scenes.", _SCENES_PARTIAL,
                      {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_scenes(request, codec=SCENE_CURSORS, **kwargs))


def _present(**filters) -> dict:
    # An omitted optional filter is absent, as the raw boundary treats null.
    return {name: value for name, value in filters.items() if value is not None}


async def list_labels(
    label_id: Annotated[str | None, Field(strict=True, max_length=255, pattern=r"^[a-z0-9_]+$")] = None,
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant labels. Read-only.

    Each label's label_id, name, color, icon, description, created_at and
    modified_at (Unix times). Pass label_id to return only that label (an
    unknown id returns an empty list). Pages in label_id order: pass
    next_cursor back as cursor while has_more is true; a changed label set
    refuses the cursor. An unexpected field makes the result partial with
    reasons. Never creates, changes or deletes a label.
    """

    return await _run(contracts.LABELS, "Returned labels.", _ROWS_PARTIAL,
                      {"limit": limit, "cursor": cursor, **_present(label_id=label_id)},
                      lambda request, **kwargs: service.list_labels(request, codec=LABEL_CURSORS, **kwargs))


async def list_categories(
    scope: Annotated[str, Field(strict=True, max_length=32, pattern=r"^[a-z_]+$")],
    category_id: Annotated[str | None, Field(strict=True, max_length=64, pattern=r"^[0-9A-Za-z]+$")] = None,
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant categories of one scope. Read-only.

    scope is the area that owns the categories, for example automation,
    script, scene or helpers. Each category's category_id, name, icon,
    created_at and modified_at (Unix times), with its scope. Pass
    category_id to return only that category (an unknown id returns an
    empty list). Pages in category_id order: pass next_cursor back as
    cursor while has_more is true; a changed category set refuses the
    cursor. An unexpected field makes the result partial with reasons.
    Never creates, changes or deletes a category.
    """

    return await _run(contracts.CATEGORIES, "Returned categories.", _ROWS_PARTIAL,
                      {"limit": limit, "cursor": cursor, "scope": scope, **_present(category_id=category_id)},
                      lambda request, **kwargs: service.list_categories(request, codec=CATEGORY_CURSORS, **kwargs))


async def list_groups(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant old-style groups (group.* entities). Read-only.

    Each group's entity_id, object_id, friendly_name, icon, state,
    member_count and entity_ids (its members, up to 1000, with
    entity_ids_truncated), order, auto (true for a group a service
    created), last_changed, last_updated, last_reported and context (id,
    parent_id, user_id). Group helpers of other domains (light.*, switch.*
    and so on) are not listed. Pages in entity_id order: pass next_cursor
    back as cursor while has_more is true; a changed group set refuses the
    cursor. An unexpected field makes the result partial with reasons.
    Never creates, changes, reloads or deletes a group.
    """

    return await _run(contracts.GROUPS, "Returned groups.", _GROUPS_PARTIAL,
                      {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_groups(request, codec=GROUP_CURSORS, **kwargs))


async def list_helpers(
    helper_type: Literal[contracts.HELPER_TYPES],
    include_options: Annotated[bool | None, Field(strict=True)] = None,
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant helpers of one type, or all of them. Read-only.

    helper_type is a storage type (input_*, counter, timer, schedule, zone,
    tag), person, a config-flow helper domain (template, group,
    utility_meter and so on), or all; all also lists config-flow helpers of
    custom integrations. Each helper's helper_key, id, helper_type, source
    (storage, yaml from configuration.yaml with its includes and packages,
    or config_entry), entry_id (a config-flow helper's config entry),
    entity_id, entity_ids (every entity of the helper, up to 1000, with
    entity_ids_truncated), name (the entity registry name, else the
    registry's original name, else the helper's own name), original_name
    (the helper's own name, only when resolved; otherwise null) and
    entity_status (resolved, not_registered, or unresolved when the entity
    registry cannot answer). A tag's name may be null; a YAML name withheld
    by redaction is null. Every stored setting is withheld. include_options
    true adds a config-flow helper's stored options (options,
    options_redacted, options_truncated, options_status), read from the
    saved config entries; credential-like values are withheld.
    get_helper_settings reads the settings of the input_* types, timer and
    counter, not those of schedule, zone or tag. Pages in helper_key order:
    pass next_cursor back as cursor while has_more is true; a changed helper
    set refuses the cursor. An unreadable source, entity registry or
    configuration file or an unexpected field makes the result partial with
    reasons. Never creates, changes, reloads or deletes a helper.
    """

    return await _run(contracts.HELPERS, "Returned helpers.", _HELPERS_PARTIAL,
                      {"limit": limit, "cursor": cursor, "helper_type": helper_type,
                       **_present(include_options=include_options)},
                      lambda request, **kwargs: service.list_helpers(
                          request, codec=HELPER_CURSORS, yaml_reader=_native_yaml_reader,
                          options_reader=SEARCH.options_reader(), **kwargs),
                      providers=HELPER_DATA_PROVIDERS)


async def _native_yaml_reader(yaml_path: str, known_secrets: tuple):
    # HAMCP-676: the reviewed native YAML reader, as tools/yaml_config.py
    # calls it, never the raw path reader (architect ruling, 2.17.0).
    return await config_files.read_native_yaml_path(yaml_path, known_secrets, config_files.DEFAULT_BASES,
                                                    time.monotonic)


async def list_dashboard_resources(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant dashboard resources (custom cards and styles). Read-only.

    resource_mode is storage or yaml (null when Core's resource mode cannot
    be read). Each resource's resource_id (Core's stored id, or
    position-NNNNN for a YAML resource, with id_kind), type (js, css,
    module or html) and url. A URL's query string, fragment and user
    information are never returned; url_withheld names the parts removed.
    In safe mode Core lists no resources. Pages in resource_id order: pass
    next_cursor back as cursor while has_more is true; a changed resource
    set refuses the cursor. An unexpected field makes the result partial
    with reasons. Never creates, changes or deletes a resource.
    """

    return await _run(contracts.DASHBOARD_RESOURCES, "Returned dashboard resources.", _RESOURCES_PARTIAL,
                      {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_dashboard_resources(
                          request, codec=RESOURCE_CURSORS, **kwargs))


async def get_assistant_exposure(
    entity_id: Annotated[str, Field(strict=True, max_length=255, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")],
) -> str:
    """Read whether one entity is exposed to each voice assistant. Read-only.

    exposed_to has cloud.alexa, cloud.google_assistant and conversation
    (Assist): true or false as stored in the entity registry, or null when
    nothing is stored there (Core then decides on the assistant's first
    use, by its default rules). is_exposed_anywhere is true when any value
    is true, false when all are false, else null. friendly_name and state
    come from the entity's state (null without one); area is the entity's
    own, else its device's, with its floor; labels are the entity's and
    its device's. An entity without a registry entry (entity_status
    not_registered) is read from Core's exposure list, which is
    admin-only: a token that is not admin gets
    legacy_exposure_admin_required. That list gives true values only, so
    a false stored outside the registry is not read and shows as null; the
    result is partial. A source that cannot be read nulls its fields
    (enrichment_unavailable). Lists no other entity. Never changes
    exposure.
    """

    return await _run(contracts.ASSISTANT_EXPOSURE, "Returned assistant exposure.", _EXPOSURE_PARTIAL,
                      {"entity_id": entity_id}, service.get_assistant_exposure)


async def list_assistant_exposure(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List each entity's assistant exposure. Read-only.

    Pages the entity registry, and each entity without a registry entry
    that Core's exposure list shows exposed, in entity_id order. exposed_to
    has cloud.alexa, cloud.google_assistant and conversation (Assist),
    true or false as stored, or null when nothing is stored (Core then
    decides on the assistant's first use, by its default rules);
    is_exposed_anywhere is true when any value is true, false when all are
    false, else null. Each entity has friendly_name and state, its area
    (its own, else its device's) and floor, and its and its device's
    labels. Core's exposure list is admin-only: a token that is not admin
    gets every registry entity, without the others, and
    legacy_exposure_admin_required. That list gives true values only, so a
    false stored outside the registry is not read (see coverage). Pass
    next_cursor back as cursor while has_more is true; a changed entity set
    refuses the cursor. A value that cannot be read is null and makes the
    result partial. Never changes exposure.
    """

    return await _run(contracts.ASSISTANT_EXPOSURE_LIST, "Returned assistant exposure list.",
                      _EXPOSURE_LIST_PARTIAL, {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_assistant_exposure(
                          request, codec=EXPOSURE_LIST_CURSORS, **kwargs))


async def list_zones(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant zones with their locations. Read-only.

    Each zone's entity_id, name, icon, radius (meters), passive and
    editable, source (storage with its stored zone_id, not_stored for a
    YAML zone or zone.home, null when the entity registry cannot say),
    latitude and longitude (unrounded) and the person and device tracker
    ids in it with their full counts. The location and ids are personal
    data: personal_data names the ones a zone returns. Each id list keeps
    its first 1000 ids (member_list_truncated says more exist). Pages in
    entity_id order: pass
    next_cursor back as cursor while has_more is true; a changed zone set
    refuses the cursor. An unreadable entity registry or an unexpected
    field makes the result partial with reasons. Never creates, changes
    or deletes a zone.
    """

    return await _run(contracts.ZONES, "Returned zones.", _ZONES_PARTIAL,
                      {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_zones(request, codec=ZONE_CURSORS, **kwargs))


async def list_todo_lists(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant to-do lists with item counts and items. Read-only.

    Each list's entity_id, name, icon, supported_features, state (the open
    item count as an integer; null with state_reason state_unknown or
    state_unavailable when Home Assistant reports that) and item_counts
    (total, needs_action, completed, no_status, unrecognized), and
    up to 15 items (summary, status, due, description, uid, completed; fewer
    when their text is large; items_truncated is true when more
    exist), read for the page's
    lists only. Item text is the owner's own data. A list whose items
    cannot be read has item_counts and items null and the result is
    partial. Pages in entity_id order: pass next_cursor back
    as cursor while has_more is true; a changed set of lists refuses the
    cursor. Never adds, changes, moves or removes an item.
    """

    return await _run(contracts.TODO_LISTS, "Returned to-do lists.", _TODO_PARTIAL,
                      {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_todo_lists(request, codec=TODO_CURSORS, **kwargs))


async def list_config_entries(
    domain: Annotated[str | None, Field(strict=True, max_length=64, pattern=r"^[a-z0-9_]+$")] = None,
    state: Annotated[str | None, Field(strict=True, max_length=32, pattern=r"^[a-z_]+$")] = None,
    entry_id: Annotated[str | None, Field(strict=True, max_length=64, pattern=r"^[0-9A-Za-z]+$")] = None,
    include_subentries: Annotated[bool | None, Field(strict=True)] = None,
    query: Annotated[str | None, Field(strict=True, min_length=1, max_length=contracts.MAX_CONFIG_ENTRY_QUERY,
                                       pattern=r"^[^\x00-\x1f\x7f]+$")] = None,
    include_options: Annotated[bool | None, Field(strict=True)] = None,
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant config entries with their status. Read-only.

    Every entry is listed, whatever its state: entry_id, domain, title,
    state (loaded, setup_error, migration_error, setup_retry, not_loaded,
    failed_unload or setup_in_progress), reason (why a failed entry
    failed; null when none), error_reason_translation_key, source,
    disabled_by, the support and preference flags, num_subentries,
    created_at and modified_at (Unix times), and log_level (the integration
    domain's effective log level name with log_level_value, the number;
    null for a domain Core does not list). Pass domain or state to return
    only those entries, or query to return those whose domain or title
    contains it (case-insensitive). An entry's data and unique_id are never
    returned. include_options adds each entry's options (options,
    options_redacted, options_truncated, options_status), read from the
    saved config entries; credential-like values are withheld. Pass
    entry_id to return that one entry. include_subentries
    (requires entry_id) adds subentry_count and up to 100 subentries
    (subentry_id, subentry_type, title; subentries_truncated is true when
    more exist; a subentry's unique_id and data are never returned). It
    needs an admin token: for a non-admin token the entry is returned with
    subentries null and the result is partial (subentries_unavailable).
    Pages in entry_id order: pass next_cursor back as cursor
    while has_more is true; a changed entry set refuses the cursor. An
    unreadable log level or subentries read or an unexpected field makes
    the result partial with reasons. Never creates, changes, reloads or
    deletes an entry.
    """

    return await _run(contracts.CONFIG_ENTRIES, "Returned config entries.", _CONFIG_ENTRIES_PARTIAL,
                      {"limit": limit, "cursor": cursor,
                       **_present(domain=domain, state=state, entry_id=entry_id,
                                  include_subentries=include_subentries, query=query,
                                  include_options=include_options)},
                      lambda request, **kwargs: service.list_config_entries(
                          request, codec=CONFIG_ENTRY_CURSORS, options_reader=SEARCH.options_reader(), **kwargs),
                      providers=HELPER_DATA_PROVIDERS)


async def list_repairs(
    include_dismissed: Annotated[bool | None, Field(strict=True)] = None,
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant repair issues. Read-only.

    Active issues by default; pass include_dismissed true to add the
    dismissed ones. Each issue's repair_id (domain/issue_id), issue_id,
    domain, severity (critical, error or warning; null when none),
    translation_key, ignored (dismissed), dismissed_version, is_fixable,
    breaks_in_ha_version, created and issue_domain. An issue's translation
    placeholders and learn-more URL are not returned. Pages in repair_id
    order: pass next_cursor back as cursor while has_more is true; a
    changed issue set refuses the cursor. An unexpected field makes the
    result partial with reasons. Never fixes, dismisses or deletes an
    issue.
    """

    return await _run(contracts.REPAIRS, "Returned repairs.", _REPAIRS_PARTIAL,
                      {"limit": limit, "cursor": cursor, **_present(include_dismissed=include_dismissed)},
                      lambda request, **kwargs: service.list_repairs(
                          request, codec=REPAIR_CURSORS, **kwargs))


async def list_dead_entities(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant dead entities. Read-only.

    kind stale_restored: a state Core restored and left unavailable (its
    restored attribute is true). kind orphan: a registered entity that is
    not disabled and has no state. Each entity's entity_id, kind, name,
    platform, config_entry_id and since with since_basis (state_last_changed
    for a stale state; registry_modified_at for an orphan, the registry
    row's last change). A state's value and attributes are never returned.
    Pages in entity_id order: pass next_cursor back as cursor while
    has_more is true; a changed entity set refuses the cursor. An
    unreadable entity registry lists only stale states and makes the result
    partial. Never removes or changes an entity.
    """

    return await _run(contracts.DEAD_ENTITIES, "Returned dead entities.", _DEAD_PARTIAL,
                      {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_dead_entities(
                          request, codec=DEAD_ENTITY_CURSORS, **kwargs))


async def list_config_flows(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant config flows in progress. Read-only.

    The set-ups and discoveries waiting for a user step. Each flow's flow_id,
    handler (the integration domain), source (for example user, discovery or
    reauth) and step_id. A flow's context, title placeholders, unique id and
    discovery details are not returned. Home Assistant allows this read to an
    administrator only: with any other token the result is a
    sources_unavailable refusal. Pages in flow_id order: pass next_cursor back
    as cursor while has_more is true; a changed flow set refuses the cursor.
    Never starts, continues or aborts a flow.
    """

    return await _run(contracts.CONFIG_FLOWS, "Returned config flows.", _FLOWS_PARTIAL,
                      {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_config_flows(
                          request, codec=CONFIG_FLOW_CURSORS, **kwargs))


async def list_persons(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant people (the person helpers). Read-only.

    Each person's person_id, name, source (storage: created in the UI; config:
    from YAML), has_user (a login user is linked), has_picture and
    device_trackers (the tracker entity ids, first 1000; a longer list sets
    device_trackers_truncated and the member_list_truncated reason). The linked user id and the picture path are
    not returned. Pages in person_id order: pass next_cursor back as cursor
    while has_more is true; a changed person set refuses the cursor. Never
    creates, changes or deletes a person.
    """

    return await _run(contracts.PERSONS, "Returned persons.", _PERSONS_PARTIAL,
                      {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_persons(
                          request, codec=PERSON_CURSORS, **kwargs))


async def list_themes(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List the Home Assistant frontend themes by name. Read-only.

    Each theme's name only: its CSS variables are never returned. The reply
    also carries default_theme and default_dark_theme (the theme names Home
    Assistant uses; default_dark_theme is null when none is set; "default" is
    the built-in theme and is not listed). An empty list with the
    themes_not_loaded reason means Home Assistant may be in safe or recovery
    mode, so its themes are not loaded; it does not mean there are no themes.
    Pages in name order: pass next_cursor back as cursor while has_more is
    true; a changed theme set refuses the cursor. Never selects, creates,
    changes or removes a theme.
    """

    return await _run(contracts.THEMES, "Returned themes.", _THEMES_PARTIAL,
                      {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_themes(
                          request, codec=THEME_CURSORS, **kwargs))


_CALENDAR_BOUND_PATTERN = (r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?"
                           r"(?:Z|[+-]\d{2}:\d{2})$")


async def get_calendar_events(
    entity_id: Annotated[str, Field(strict=True, max_length=255, pattern=r"^calendar\.[a-z0-9_]{1,250}$")],
    start: Annotated[str, Field(strict=True, max_length=40, pattern=_CALENDAR_BOUND_PATTERN)],
    end: Annotated[str, Field(strict=True, max_length=40, pattern=_CALENDAR_BOUND_PATTERN)],
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List one Home Assistant calendar's events in a time window. Read-only.

    entity_id is the calendar (a calendar.* entity); start and end are the
    window, ISO 8601 date-times with an offset or Z (for example
    2026-12-09T00:00:00Z), end after start. Each event's event_id, summary,
    start, end, all_day, description, location, recurring flag, and Home
    Assistant's uid, rrule, recurrence_id and status (as Home Assistant sends
    it), in Home Assistant's order. event_id is the event's position and a
    short hash, not the uid. Pages: pass next_cursor
    back as cursor while has_more is true; a changed event set refuses the
    cursor. Never creates, changes or removes an event.
    """

    return await _run(contracts.CALENDAR_EVENTS, "Returned calendar events.", _CALENDAR_EVENTS_PARTIAL,
                      {"limit": limit, "cursor": cursor,
                       **_present(entity_id=entity_id, start=start, end=end)},
                      lambda request, **kwargs: service.get_calendar_events(
                          request, codec=CALENDAR_EVENT_CURSORS, **kwargs))


async def get_todo_items(
    entity_id: Annotated[str, Field(strict=True, max_length=255, pattern=r"^todo\.[a-z0-9_]{1,250}$")],
    status: Annotated[str | None, Field(strict=True, max_length=16, pattern=r"^[a-z_]+$")] = None,
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List the items of one Home Assistant to-do list. Read-only.

    entity_id is the to-do list (see list_todo_lists); status keeps only
    needs_action or completed items. Each item's item_id, summary, status,
    due, description, and Home Assistant's uid and completed time, in Home
    Assistant's order. item_id is the item's position and a short hash, not
    the uid. A status Home Assistant does not define is withheld and named in
    partial_reasons. Pages: pass next_cursor back as cursor while has_more is
    true; a changed item set refuses the cursor. Never adds, changes or
    removes an item.
    """

    return await _run(contracts.TODO_ITEMS, "Returned to-do items.", _TODO_ITEMS_PARTIAL,
                      {"limit": limit, "cursor": cursor, **_present(entity_id=entity_id, status=status)},
                      lambda request, **kwargs: service.get_todo_items(
                          request, codec=TODO_ITEM_CURSORS, **kwargs))


async def get_scene_config(
    config_id: Annotated[str, Field(strict=True, max_length=64, pattern=r"^[A-Za-z0-9_-]{1,64}$")],
) -> str:
    """Read the configuration of one Home Assistant scene by its id. Read-only.

    config_id is the scene's id (list_scenes returns it as scene_id).
    Returns name, icon, entities (each member entity's target state and
    attributes), entity_count, metadata, other_keys (every other key of the
    configuration) and source. source is stored for a scene saved in the UI
    (scenes.yaml, read through Home Assistant, which allows that read to an
    administrator only) or configuration_files for a scene under scene: in
    configuration.yaml, its includes or packages, read from the read-only
    configuration mount, which is looked up only when Home Assistant has no
    stored scene of that id or refuses the token. config_hash is the stored
    configuration's hash (the automation rule); it is null with
    config_hash_unavailable_reason for a configuration_files scene, or when
    anything was withheld. Refusals: not_found (no scene of that id), and
    admin_required (Home Assistant refused this administrator-only read and
    the configuration files hold no scene of that id); a scene found in the
    files while the stored read was refused is partial with
    stored_config_admin_required. More than one scene of the id, or a file,
    include or package that could not be read when none was found, is a
    sources_unavailable refusal. Credential-like text is withheld and long
    strings are shortened, as redaction reports. Never activates, saves or
    deletes a scene.
    """

    return await _run(contracts.SCENE_CONFIG, "Returned the scene configuration.", _SCENE_CONFIG_PARTIAL,
                      {"config_id": config_id},
                      lambda request, **kwargs: service.get_scene_config(
                          request, yaml_reader=_native_yaml_reader, **kwargs),
                      providers=HELPER_DATA_PROVIDERS)


async def get_system_health(
    include_radios: Annotated[bool | None, Field(strict=True)] = None,
    radio: Literal["thread", "matter", "zwave", "zigbee"] | None = None,
    detail: Literal["summary", "nodes"] | None = None,
    cursor: ListCursor = "",
    entry_id: Annotated[str | None, Field(strict=True, max_length=64, pattern=r"^[0-9A-Za-z]+$")] = None,
) -> str:
    """Read Home Assistant's system health summary. Read-only.

    platform has, for homeassistant, hassio (Supervisor) and cloud, the
    fixed set of version, installation and status values
    ha_get_system_health returns (a pending, failed or other status value
    is reduced to pending, failed or ok; no URL, date or error text), and
    other_domains, the other integrations reporting health (names only,
    first 64, with other_domains_total_count and other_domains_truncated).
    domain_status is ok, failed (Home Assistant could not read it) or
    invalid for each of the three. Values Home Assistant is still checking
    are read for up to 10 seconds; stream is unfinished when that time ran
    out, and the result is then partial with pending values. Reading it
    makes Home Assistant check that it can reach the Home Assistant Cloud
    and version servers, as ha_get_system_health does. Changes nothing.

    include_radios=true adds radios (schema radio-health-v1): Thread
    datasets, OpenThread border router entries and the border routers seen
    in one mDNS browse of up to 4 seconds (it ends after 1.5 quiet seconds;
    coverage is routers_seen_in_window, so a router that did not answer in
    the window is missing). Extended addresses and border agent ids are
    x<k> and b<k> references for this reply only. These reads need an admin
    token: without one, radios.outcome is radios_admin_required and the rest
    returns. radio (thread, matter, zwave or zigbee) picks one radio and
    needs include_radios=true. A radio that fails never fails the tool.

    Matter is Matter Server's cached network graph (never refreshed):
    node and link counts, and partitions derived from the reported Thread
    links (basis derived_from_links; not Thread partition ids). Nodes are
    g<k> references. detail=nodes (with radio=matter) adds nodes: 16 nodes
    a page, each with its links and one diagnostics read; pass next_cursor
    back as cursor while has_more is true. A changed node set refuses the
    cursor. schema_below_13 means Matter Server is too old for the graph.

    Z-Wave (Z-Wave JS) is the controller and node counts; Zigbee (ZHA) the
    device counts (Zigbee2MQTT is not covered). Named alone, each pages its
    nodes or devices, 128 a page, with cursor. With several config entries,
    entries lists them (ambiguous_entry) and entry_id picks one. Their rows
    keep the Z-Wave home and node ids and the Zigbee IEEE address; only
    Thread and Matter carry identifier_policy (per-reply references). Name,
    manufacturer or model text that repeats a radio address is withheld.
    """

    return await _run(contracts.SYSTEM_HEALTH, "Returned system health.", _HEALTH_PARTIAL,
                      _present(include_radios=include_radios, radio=radio, detail=detail,
                               cursor=cursor or None, entry_id=entry_id),
                      lambda request, **kwargs: service.get_system_health(
                          request, codec=SYSTEM_HEALTH_CURSORS, **kwargs))


async def get_overview(
    include_entities: Annotated[bool | None, Field(strict=True)] = None,
    domains: Annotated[str | None, Field(strict=True, max_length=contracts.MAX_OVERVIEW_DOMAINS * 65 - 1,
                                         pattern=r"^[a-z0-9_]+(,[a-z0-9_]+)*$")] = None,
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """Summarize the Home Assistant system. Read-only.

    system_info has the Core version, location_name, time_zone, language
    and state (Core's run state, for example running). system_summary has
    total_entities, total_domains and total_areas. domain_stats lists each
    entity domain's count, unavailable_count and unknown_count (most
    entities first, first 100). area_analysis lists each registry area's
    area_id, name and entity count (first 100 by area_id), with
    unassigned_entity_count. repairs lists the repair issues that are not
    ignored (first 50), with learn_more_url and translation_placeholders
    (at most 16 text entries; an oversized one is omitted and named in
    invalid_fields, or past 4096 characters in all counted as truncated),
    repair_count and dismissed_repair_count. updates counts the update entities that are on,
    with their entity_ids (first 64). include_entities adds entities: each
    entity's entity_id, friendly_name (null when it has none) and state, in
    entity_id order; domains (comma separated, e.g. "light,sensor", up to
    100; requires include_entities) keeps only those domains' entities.
    The entities page: pass next_cursor back as cursor while has_more is
    true, with the same domains; a changed entity set refuses the cursor.
    The overview is repeated above each page. No base URL and no attribute
    other than friendly_name is returned; withheld names the fields
    ha_get_overview returns that this tool does not. A part Home Assistant
    could not read is null and the result is partial. Changes nothing.
    """

    return await _run(contracts.OVERVIEW, "Returned the overview.", _OVERVIEW_PARTIAL,
                      {"limit": limit, "cursor": cursor,
                       **_present(include_entities=include_entities, domains=domains)},
                      lambda request, **kwargs: service.get_overview(request, codec=OVERVIEW_CURSORS, **kwargs))


class NativeListTool(Tool):
    async def run(self, arguments, context=None, convert_result=False):
        try:
            contracts.validate_list_arguments(arguments, contracts.CONTRACTS[self.name])
        except GovernanceError:
            # The refused value is never reflected.
            async def invalid():
                raise contracts.refusal("invalid_arguments")
            rendered = await run_structured(self.name, "", invalid,
                metadata={"provider": "none", "fallback_occurred": False},
                response_limit=_response_limit())
            return self.fn_metadata.convert_result(rendered) if convert_result else rendered
        return await super().run(arguments, context, convert_result)


def _registered(function, annotations: ToolAnnotations = _READ_ANNOTATIONS) -> Tool:
    tool = NativeListTool.from_function(function, annotations=annotations)
    tool.parameters["additionalProperties"] = False
    return tool


def registered_scenes_tool() -> Tool:
    return _registered(list_scenes)


def registered_labels_tool() -> Tool:
    return _registered(list_labels)


def registered_categories_tool() -> Tool:
    return _registered(list_categories)


def registered_groups_tool() -> Tool:
    return _registered(list_groups)


def registered_helpers_tool() -> Tool:
    return _registered(list_helpers)


def registered_dashboard_resources_tool() -> Tool:
    return _registered(list_dashboard_resources)


def registered_assistant_exposure_tool() -> Tool:
    return _registered(get_assistant_exposure)


def registered_assistant_exposure_list_tool() -> Tool:
    return _registered(list_assistant_exposure)


def registered_zones_tool() -> Tool:
    return _registered(list_zones)


def registered_todo_lists_tool() -> Tool:
    return _registered(list_todo_lists)


def registered_config_entries_tool() -> Tool:
    return _registered(list_config_entries)


def registered_repairs_tool() -> Tool:
    return _registered(list_repairs)


def registered_dead_entities_tool() -> Tool:
    return _registered(list_dead_entities)


def registered_config_flows_tool() -> Tool:
    return _registered(list_config_flows)


def registered_persons_tool() -> Tool:
    return _registered(list_persons)


def registered_themes_tool() -> Tool:
    return _registered(list_themes)


def registered_calendar_events_tool() -> Tool:
    return _registered(get_calendar_events)


def registered_todo_items_tool() -> Tool:
    return _registered(get_todo_items)


def registered_scene_config_tool() -> Tool:
    return _registered(get_scene_config)


def registered_system_health_tool() -> Tool:
    return _registered(get_system_health, _HEALTH_ANNOTATIONS)


def registered_overview_tool() -> Tool:
    return _registered(get_overview)
