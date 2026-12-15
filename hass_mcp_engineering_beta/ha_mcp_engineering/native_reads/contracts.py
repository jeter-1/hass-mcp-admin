"""Fixed read contracts for the native lists (HAMCP-591, release 2.14.0).

Release 2.14.0 decision sheet, approved by Josh as recommended (relayed by
the architect, 2026-12-02): native reads replace delegated ha-mcp reads, and
no personal field is returned (B1) until HAMCP-599 (release 2.15.0) returns
the zone fields below under a Codex-reviewed projection. Each list reads only fixed rows of
``search.core_contracts.READS`` under the request's Core lease, projects a
closed field set and pages with the PC-1 cursor (``paging``). No write,
service call, reload or delegated read is reachable; the one subscription
is ``get_system_health``'s bounded ``system_health/info`` read (below).

``list_scenes`` (HAMCP-445) lists ``scene.*`` rows of ``GET /api/states``
with each scene's platform from ``config/entity_registry/list``. Home
Assistant Core 2026.11.3 scene attributes (``components/homeassistant/scene.py``
375-382): ``entity_id`` (the member entity ids) and ``id`` (the stored id of
a UI scene), beside ``friendly_name`` and ``icon``. An integration's scene
may have neither ``entity_id`` nor ``id``. A scene's state is the time it was
last activated; it, the context and every other attribute are withheld.

``list_labels`` and ``list_categories`` read the whole label registry rows
and one scope's category registry rows (Core 2026.11.3
``components/config/label_registry.py`` 156-166 and
``category_registry.py`` 129-137): ids, names, icons, the label colour and
description, and float creation and change times. ``list_groups`` lists
``group.*`` rows of ``GET /api/states`` (``components/group/entity.py``
288-298: ``entity_id`` members, ``order``, ``auto`` only for groups a
service created) with the state's times and context (kept, sheet B2).

``list_helpers`` lists one storage helper collection (``<type>/list``)
joined to ``config/entity_registry/list`` as ha-mcp 9.2.0 does
(``tools/config_helpers/registry.py`` ``_enrich_helpers_with_current_registry``):
a registry row matches when its ``platform`` is the helper type and its
``unique_id`` is the stored id. Only the id, the names and the entity id are
returned; every stored setting is withheld.

HAMCP-676 (release 2.17.0, row B1; goal D2: nothing lost) adds the helpers
ha-mcp's ``ha_config_list_helpers`` lists beside the storage collections, and
the YAML ones it does not: ``person`` (``person/list``, storage and YAML
people), each config-flow helper domain (``config_entries/get`` with
``type_filter: ["helper"]``, joined to the registry by ``config_entry_id``,
options opt-in through the D29 stored-options reader) and ``all``. YAML
helpers of the storage types come from ``configuration.yaml`` (includes
followed, packages merged) on the add-on's existing read-only mount
(``search.config_files.read_native_yaml_path``, the reviewed native YAML
reader, one domain after another within ``YAML_PHASE_SECONDS``, a read
still running when it ends abandoned): only their
ids and names, never a setting. Home Assistant loads a YAML collection
before the storage one and keeps both items when they share an id (Core
2026.12.0 ``helpers/collection.py``), so both rows are listed, each with
its ``source``, and neither is joined to an entity (never a guess).

``list_dashboard_resources`` lists ``lovelace/resources`` with the resource
mode from ``lovelace/info`` (Core 2026.11.3 ``components/lovelace``
``websocket.py`` 92-127). A storage resource keeps Core's ``id``; a YAML
resource has none and is named by its 1-based position. A URL's query,
fragment and user information are withheld (sheet B2: "query string
stripped (tokens can live there)"). ``get_assistant_exposure`` reads one
entity's registry entry and returns each known assistant's stored
``should_expose``; it is one reply, not a paged list.
``list_assistant_exposure`` (HAMCP-600, sheet F1) pages
``config/entity_registry/list`` and, for the page's entities only, reads
each one's stored exposure with the same ``get_entries`` read (one request
per 50 entities, HAMCP-634). HAMCP-683 (release 2.17.0, D5) supersedes the
2.14 sheet B3 "per-entity reads only" rule (ADR-022): the admin-only
``homeassistant/expose_entity/list`` is read (the single tool only for an
entity without a registry entry, the list once per call), so an exposure
Core keeps outside the registry (legacy YAML) is found, and an entity
without a registry entry that Core reports exposed is a list row. Core
lists true values only, so a stored false outside the registry is not read
(an accepted loss, disclosed in ``coverage``). Both tools add the entity's
``friendly_name`` and ``state`` (one ``GET /api/states``) and its
effective area, floor and labels (one read of each registry).

``list_zones`` lists ``zone.*`` rows of ``GET /api/states`` (Core 2026.11.3
``components/zone/__init__.py`` ``Zone``: ``latitude``, ``longitude``,
``radius``, ``passive``, ``editable``, ``persons``, ``device_trackers``,
``icon``, ``friendly_name``) with each zone's source from
``config/entity_registry/list``: a stored zone's entity is registered on
the ``zone`` platform with its stored id as ``unique_id``; a YAML zone and
``zone.home`` are not registered. HAMCP-599 (sheet B1, Codex subject: "your
data to your own AI clients"): ``latitude`` and ``longitude`` are returned
unrounded, and the ``persons`` and ``device_trackers`` ids with a group
member list's projection and cap (``MAX_MEMBERS``, ``member_list_truncated``),
beside the full counts. ``personal_data`` names the personal fields a row
returns. ``zone.home``'s name is returned like every other zone's (Q-F).

``list_todo_lists`` lists ``todo.*`` rows of ``GET /api/states`` and, for
the page's lists only, each list's item counts by status and its first
``TODO_ITEMS_KEPT`` items (``summary``, ``status``, ``due``, ``description``)
from ``todo/item/list``. HAMCP-599 (sheet B1, Codex subject: "your data to
your own AI clients") supersedes the 2.14 "no item text" rule (sheet C4):
the items past the cap, and the trailing ones whose JSON size passes
``TODO_ITEMS_MAX_BYTES`` (non-ASCII text is escaped), are counted
(``items_truncated``, ``todo_items_truncated``). HAMCP-679 (release 2.17.0
B3, D2 "nothing lost") supersedes the withheld ``state`` and item ``uid``:
each kept item also returns its ``uid`` and ``completed`` time, and each list
its ``state`` as the int open item count; Core's ``unknown`` or
``unavailable`` is null with ``state_reason`` ``state_unknown`` or
``state_unavailable``, any other text is withheld and named.

``get_system_health`` reads Core's ``system_health/info`` once through the
bounded subscription in ``clients/websocket.py`` (``read_system_health``,
sheet B4: one subscribe, capped time, frames and bytes, always closed) and
returns ``ha_get_system_health``'s ``platform`` shape: each kept domain's
``search.core_contracts.SYSTEM_HEALTH_KEYS`` values, typed values reduced to
``pending``, ``failed`` or ``ok``, and the other domains' names only. No
URL, error text, date or other key is returned. A pending value an
``update`` event resolves is returned resolved; a stream cut at the
deadline is returned as read (``stream_unfinished``). It is one reply, not
a paged list.

``get_overview`` is the cautious composite sheet C8 approved ("version,
counts, repairs, update_available only"; ``ha_get_overview`` stays until
2.15): Core's version, location name, time zone and language (HAMCP-599,
sheet B1), entity counts by domain
(with the ``unavailable`` and ``unknown`` counts), entity counts by registry
area, the active repair issues and the ``update.*`` entities that are
``on``. HAMCP-684 adds the area name, Core's ``state``, a repair's
``learn_more_url`` and, opt-in (``include_entities``), each entity's id,
friendly name and state as paged rows. No base URL is returned;
``OVERVIEW_WITHHELD`` names the twin's fields it does not return. Without
``include_entities`` it is one reply, not a paged list.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from ..entity_ids import STRICT_ENTITY_ID
from ..errors import ErrorCode, GovernanceError
from ..paging import MAX_CURSOR_CHARS
from ..search import core_contracts as core


DEFAULT_LIMIT = 100
MAX_LIMIT = 200
# Untrusted text longer than this is shortened by the shared sanitizer.
MAX_TEXT = 1024
# Label and category text (HAMCP-601, goal D2: nothing lost): ha-mcp 9.2.0 does
# not shorten it. This bounds it by the reply budget instead, and a cut is
# disclosed (``truncated_text``). Every other list keeps ``MAX_TEXT``.
MAX_REGISTRY_TEXT = 8192
# A member list keeps its first entity ids; the rest are counted. ha-mcp 9.2.0
# keeps every member; a list longer than this is disclosed
# (``member_list_truncated``) and a row that cannot fit a reply is named in
# ``omitted_ids``.
MAX_MEMBERS = 1000
# ``get_system_health`` keeps the first other-domain names; the rest are
# counted (``ha_get_system_health``'s ``CAPS["other_domains"]``, test-bound).
MAX_OTHER_DOMAINS = 64
# ``get_overview`` keeps the first domains, areas, repairs and update entity
# ids; the rest are counted. At these caps a reply with realistic lengths
# fits the reply budget (test-bound; HAMCP-684 measured 52,778 of 55,904).
MAX_OVERVIEW_DOMAINS = 100
MAX_OVERVIEW_AREAS = 100
MAX_REPAIRS = 50
# HAMCP-684: a repair's ``translation_placeholders`` is returned only as at
# most this many text-to-text entries within this many characters of
# compact JSON; otherwise it is withheld and named. The returned repairs'
# mappings share the total, in Core's order; a later one past it is omitted
# and counted as truncated text, so a reply at every cap still fits.
MAX_REPAIR_PLACEHOLDERS = 16
MAX_REPAIR_PLACEHOLDER_CHARS = 512
MAX_REPAIR_PLACEHOLDER_TOTAL_CHARS = 4096
# HAMCP-684 (B7-HEADROOM-01): the returned areas' names, in area_id order,
# and the returned repairs' ``learn_more_url``, in Core's order, each share a
# total of compact JSON characters; from the first past it on, each is
# omitted and counted as truncated text. With every total full, a reply at
# every cap still leaves room for an entity page (test-bound).
MAX_OVERVIEW_AREA_NAME_TOTAL_CHARS = 4000
MAX_REPAIR_LEARN_MORE_URL_TOTAL_CHARS = 5000
MAX_UPDATE_IDS = 64
# Core 2026.11.3 ``helpers/issue_registry.py`` ``IssueSeverity``.
REPAIR_SEVERITIES = frozenset({"critical", "error", "warning"})
# The twin's ``ha_get_overview`` fields ``get_overview`` does not return
# (sheet B1 and C8; design section 14.5).
# HAMCP-684: the area name, the system state, a repair's learn_more_url and
# translation_placeholders, and the entities of each domain (opt-in
# ``include_entities``, paged, without the registry ``name`` the twin adds
# when it differs) are returned.
OVERVIEW_WITHHELD = (
    "ai_insights", "area_analysis.domains", "domain_stats.entities.name", "domain_stats.states_summary",
    "ha_mcp_update", "pagination", "system_info.base_url",
    "system_summary.filtered_domains", "system_summary.total_services",
)
# HAMCP-684: ``domains`` selects the entity rows by domain, comma separated
# (ha-mcp 9.2.0 ``ha_get_overview`` ``domains``, "light,sensor"), at most
# ``MAX_OVERVIEW_DOMAINS``.
OVERVIEW_DOMAINS = re.compile(r"[a-z0-9_]{1,64}(?:,[a-z0-9_]{1,64}){0,%d}\Z" % (MAX_OVERVIEW_DOMAINS - 1))

ALLOWED_LIST_ARGUMENTS = frozenset({"limit", "cursor"})
# A label id is Core ``slugify`` output; a category id is a ULID. A stored id
# outside the pattern is still listed, only not selectable by filter.
LABEL_ID = re.compile(r"[a-z0-9_]{1,255}\Z")
CATEGORY_ID = re.compile(r"[0-9A-Za-z]{1,64}\Z")
# ha-mcp 9.2.0 ``StorageHelperType`` without ``person`` (listed from ``person/list``).
STORAGE_HELPER_TYPES = core.HELPER_LIST_DOMAINS
# HAMCP-676: ``search.flow_helpers.FLOW_HELPER_DOMAINS`` (ha-mcp 9.2.0's config
# flow helper types), sorted. A literal: that module imports this one
# (test-bound equal).
FLOW_HELPER_TYPES = (
    "derivative", "filter", "generic_hygrostat", "generic_thermostat", "group", "history_stats",
    "integration", "min_max", "mold_indicator", "random", "statistics", "switch_as_x", "template",
    "threshold", "tod", "trend", "utility_meter",
)
# The storage types Home Assistant also loads from ``configuration.yaml``
# (a tag has no YAML form; YAML people come from ``person/list``).
YAML_HELPER_TYPES = (*core.HELPER_SETTINGS_DOMAINS, "schedule", "zone")
ALL_HELPERS = "all"
HELPER_TYPES = (*STORAGE_HELPER_TYPES, "person", *FLOW_HELPER_TYPES, ALL_HELPERS)
HELPER_TYPE = re.compile("(?:" + "|".join(HELPER_TYPES) + r")\Z")
# A YAML helper's id: Home Assistant's ``cv.slug`` key.
YAML_HELPER_ID = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)*\Z")
# The YAML domains' total time: no domain read starts after it, and a read
# still running when it ends is abandoned and its late result discarded (the
# reader's own ``search.config_files.DEADLINE_SECONDS`` is checked
# cooperatively in its worker thread, so it alone does not bound the wait).
YAML_PHASE_SECONDS = 10.0
# The closed reasons of a YAML domain that was not read: the native
# reader's failure codes, and the phase deadline.
YAML_READ_FAILURE = re.compile(r"(?:yaml_file_not_found|yaml_parse_error|yaml_read_failed|yaml_phase_deadline)\Z")
# ``options_status`` of a ``list_helpers`` row with ``include_options``.
OPTIONS_STATUSES = frozenset({"read", "not_stored", "omitted", "not_read", "not_applicable"})
BOOLEAN = re.compile(r"(?:true|false)\Z")


@dataclass(frozen=True, slots=True)
class Filter:
    """One optional or required argument with a closed pattern.

    ``boolean`` (HAMCP-645): the argument must be a JSON boolean, kept in
    the request as ``"true"`` or ``"false"``; ``pattern`` is not used.
    """

    name: str
    pattern: re.Pattern
    required: bool
    boolean: bool = False


@dataclass(frozen=True, slots=True)
class ListContract:
    name: str
    schema: str
    profile: str
    reads: tuple[str, ...]  # dispatch order
    requirements: tuple[str, ...]  # canonical order (core.requirements_for)
    row_key: str  # the reply's row list
    identity: str  # each row's identity field
    partial_reasons: frozenset[str]
    filters: tuple[Filter, ...] = ()
    paged: bool = True  # False: no limit or cursor; one reply
    max_text: int = MAX_TEXT  # the sanitizer's string bound for this list's rows
    # HAMCP-621: reply-level fields beside the rows, a fixed allowlist per
    # contract (``service._list`` takes no other key); empty for every list
    # but ``list_themes``, whose replies stay byte-for-byte as they were.
    extra_fields: tuple[str, ...] = ()


_ROW_REASONS = frozenset({
    "malformed_rows",       # Core rows without a usable id were dropped
    "duplicate_rows",       # rows claiming one identity were dropped
    "field_drift",          # a returned field had an unexpected kind
    "redacted_by_policy",   # the shared sanitizer withheld text
    "truncated_text",       # the shared sanitizer shortened text
})

SCENES = ListContract(
    name="list_scenes",
    schema="scene-list-v1",
    profile="scene-list-read-v1",
    reads=("states", "entity_registry"),
    requirements=core.requirements_for(("states", "entity_registry")),
    row_key="scenes",
    identity="entity_id",
    partial_reasons=frozenset({
        "malformed_rows",            # Core state or registry rows without a usable id were dropped
        "duplicate_rows",            # rows claiming one identity were dropped
        "field_drift",               # a returned field had an unexpected kind
        "entity_registry_unavailable",  # platforms could not be resolved
        "member_list_truncated",     # a scene listed more than MAX_MEMBERS entities
        "redacted_by_policy",        # the shared sanitizer withheld text
        "truncated_text",            # the shared sanitizer shortened text
    }),
)
LABELS = ListContract(
    name="list_labels",
    schema="label-list-v1",
    profile="label-list-read-v1",
    reads=("label_rows",),
    requirements=core.requirements_for(("label_rows",)),
    row_key="labels",
    identity="label_id",
    partial_reasons=_ROW_REASONS,
    filters=(Filter("label_id", LABEL_ID, False),),
    max_text=MAX_REGISTRY_TEXT,
)
CATEGORIES = ListContract(
    name="list_categories",
    schema="category-list-v1",
    profile="category-list-read-v1",
    reads=("category_rows",),
    requirements=core.requirements_for(("category_rows",)),
    row_key="categories",
    identity="category_id",
    partial_reasons=_ROW_REASONS,
    # The scope pattern is the Core read's own (``core.CATEGORY_SCOPE``).
    filters=(Filter("scope", core.CATEGORY_SCOPE, True), Filter("category_id", CATEGORY_ID, False)),
    max_text=MAX_REGISTRY_TEXT,
)
GROUPS = ListContract(
    name="list_groups",
    schema="group-list-v1",
    profile="group-list-read-v1",
    reads=("state_rows",),
    requirements=core.requirements_for(("state_rows",)),
    row_key="groups",
    identity="entity_id",
    partial_reasons=_ROW_REASONS | {"member_list_truncated"},  # a group listed more than MAX_MEMBERS
)
_HELPER_READS = (*(f"{helper_type}_list" for helper_type in STORAGE_HELPER_TYPES), "persons",
                 "helper_config_entries", "entity_registry", "entity_registry_rows")
HELPERS = ListContract(
    name="list_helpers",
    schema="helper-list-v2",
    profile="helper-list-read-v1",
    reads=_HELPER_READS,
    requirements=core.requirements_for(_HELPER_READS),
    row_key="helpers",
    identity="helper_key",
    partial_reasons=_ROW_REASONS | {
        "entity_registry_unavailable",      # entities could not be resolved
        "helper_source_unavailable",        # "all": a collection, person/list or the flow helper read failed
        "configuration_files_unavailable",  # a configuration.yaml domain could not be read
        "configuration_files_partial",      # a file or include behind a domain was not read
        "options_unavailable",              # include_options: the stored options file was not read
        "member_list_truncated",            # a flow helper had more than MAX_MEMBERS entities
    },
    filters=(Filter("helper_type", HELPER_TYPE, True),
             Filter("include_options", BOOLEAN, False, boolean=True)),
)
DASHBOARD_RESOURCES = ListContract(
    name="list_dashboard_resources",
    schema="dashboard-resource-list-v1",
    profile="dashboard-resource-list-read-v1",
    reads=("dashboard_resources", "dashboard_resource_mode"),
    requirements=core.requirements_for(("dashboard_resources", "dashboard_resource_mode")),
    row_key="resources",
    identity="resource_id",
    partial_reasons=_ROW_REASONS | {"resource_mode_unavailable"},  # lovelace/info unreadable or drifted
)
# HAMCP-683: the exposure tools' reads. ``exposed_entities`` is admin only
# in Core; a refusal is ``legacy_exposure_admin_required`` and never fails the
# registry part. The enrichment sources each null only the fields they feed.
_EXPOSURE_ENRICHMENT = ("states", "area_registry", "floor_registry", "label_registry", "device_registry")
_EXPOSURE_REASONS = frozenset({
    "legacy_exposure_admin_required",  # Core refused the admin-only legacy list
    "legacy_exposure_unavailable",     # the legacy list failed otherwise or was malformed
    "enrichment_unavailable",          # a name, state, area, floor or label source was unreadable
})
_EXPOSURE_READS = ("entity_exposure_entries", "exposed_entities", *_EXPOSURE_ENRICHMENT)
ASSISTANT_EXPOSURE = ListContract(
    name="get_assistant_exposure",
    schema="assistant-exposure-v2",
    profile="assistant-exposure-read-v2",
    reads=_EXPOSURE_READS,
    requirements=core.requirements_for(_EXPOSURE_READS),
    row_key="",
    identity="entity_id",
    partial_reasons=_EXPOSURE_REASONS | {
        "field_drift",               # a stored setting had an unexpected kind
        "not_in_entity_registry",    # Core keeps this entity's exposure outside the registry
        "redacted_by_policy",
        "truncated_text",
    },
    filters=(Filter("entity_id", STRICT_ENTITY_ID, True),),
    paged=False,
)
# Disclosed in every list_assistant_exposure reply (sheet F1; HAMCP-683, D5
# item 6): the legacy list is read, an entity without a registry entry is
# listed when Core reports it exposed, and a stored false outside the
# registry is not read (Core's list carries true values only).
EXPOSURE_COVERAGE = {
    "source": "entity_registry",
    "legacy_yaml_exposure": "read",
    "entities_without_registry_entry": "listed_when_exposed",
    "should_expose_false_outside_registry": "not_read",
}
# The same reply when this call's legacy read was refused or failed (Cursor
# #712 r1 R712-01): neither part was read, in the values 2.15 disclosed.
EXPOSURE_COVERAGE_LEGACY_UNREAD = {
    **EXPOSURE_COVERAGE,
    "legacy_yaml_exposure": "not_read",
    "entities_without_registry_entry": "not_listed",
}
_EXPOSURE_LIST_READS = ("entity_registry", "exposed_entities", "entity_exposure_entries", *_EXPOSURE_ENRICHMENT)
ASSISTANT_EXPOSURE_LIST = ListContract(
    name="list_assistant_exposure",
    schema="assistant-exposure-list-v2",
    profile="assistant-exposure-list-read-v2",
    reads=_EXPOSURE_LIST_READS,
    requirements=core.requirements_for(_EXPOSURE_LIST_READS),
    row_key="entities",
    identity="entity_id",
    partial_reasons=_ROW_REASONS | _EXPOSURE_REASONS | {
        "exposure_unavailable",  # an entity's get_entries read failed or returned no entry
    },
)
ZONES = ListContract(
    name="list_zones",
    schema="zone-list-v1",
    profile="zone-list-read-v2",
    reads=("states", "entity_registry"),
    requirements=core.requirements_for(("states", "entity_registry")),
    row_key="zones",
    identity="entity_id",
    partial_reasons=_ROW_REASONS | {
        "entity_registry_unavailable",  # sources could not be resolved
        "member_list_truncated",        # a zone listed more than MAX_MEMBERS persons or trackers
    },
)
TODO_LISTS = ListContract(
    name="list_todo_lists",
    schema="todo-list-v1",
    profile="todo-list-read-v3",
    reads=("states", "todo_items"),
    requirements=core.requirements_for(("states", "todo_items")),
    row_key="todo_lists",
    identity="entity_id",
    partial_reasons=_ROW_REASONS | {
        "item_counts_unavailable",   # a list's todo/item/list read failed
        "unrecognized_item_status",  # an item's status is not one Core defines
        "todo_items_truncated",      # a list had more than TODO_ITEMS_KEPT items
    },
)
# HAMCP-645. Core 2026.12.0 ``ConfigEntryState`` values, and an integration
# domain (``loader.py`` ``DOMAIN_REGEX`` is lower case letters, digits and
# underscores; a longer or stranger stored domain is still listed, only not
# selectable by filter).
CONFIG_ENTRY_STATES = frozenset({
    "loaded", "setup_error", "migration_error", "setup_retry", "not_loaded", "failed_unload",
    "setup_in_progress",
})
INTEGRATION_DOMAIN = re.compile(r"[a-z0-9_]{1,64}\Z")
# HAMCP-601: a config entry id, and the most subentries and the longest subentry
# text one ``list_config_entries`` row carries (100 rows of the longest text
# fit one reply whole, so a row is never dropped for its subentries).
CONFIG_ENTRY_ID = core.CONFIG_ENTRY_ID
MAX_SUBENTRIES = 100
MAX_SUBENTRY_ID = 64
MAX_SUBENTRY_TEXT = 256
CONFIG_ENTRY_STATE = re.compile("(?:" + "|".join(sorted(CONFIG_ENTRY_STATES)) + r")\Z")
# HAMCP-685: ``list_config_entries``' text query (ha-mcp 9.2.0
# ``ha_get_integration`` ``query``): any text without control characters.
MAX_CONFIG_ENTRY_QUERY = 200
CONFIG_ENTRY_QUERY = re.compile(r"[^\x00-\x1f\x7f]{1,%d}\Z" % MAX_CONFIG_ENTRY_QUERY)
# Python ``logging`` levels Core reports as integers (``logger/log_info``).
LOG_LEVEL_NAMES = {0: "notset", 10: "debug", 20: "info", 30: "warning", 40: "error", 50: "critical"}
# The two kinds ``list_dead_entities`` returns: a restored state Core marked
# unavailable, and a registered entity with no state that is not disabled.
DEAD_ENTITY_KINDS = ("stale_restored", "orphan")

CONFIG_ENTRIES = ListContract(
    name="list_config_entries",
    schema="config-entry-list-v2",
    profile="config-entry-list-read-v1",
    reads=("config_entries", "log_levels", "config_entry_subentries"),
    requirements=core.requirements_for(("config_entries", "log_levels", "config_entry_subentries")),
    row_key="config_entries",
    identity="entry_id",
    partial_reasons=_ROW_REASONS | {
        "log_levels_unavailable",  # logger/log_info was unreadable: log_level is null on every row
        "subentries_unavailable",  # config_entries/subentries/list failed (admin only): subentries is null
        "member_list_truncated",   # an entry had more than MAX_SUBENTRIES subentries
        "options_unavailable",     # include_options (HAMCP-669): the stored options file was not read
    },
    filters=(Filter("domain", INTEGRATION_DOMAIN, False), Filter("state", CONFIG_ENTRY_STATE, False),
             Filter("entry_id", CONFIG_ENTRY_ID, False), Filter("include_subentries", BOOLEAN, False, boolean=True),
             Filter("query", CONFIG_ENTRY_QUERY, False), Filter("include_options", BOOLEAN, False, boolean=True)),
)
REPAIRS = ListContract(
    name="list_repairs",
    schema="repair-list-v1",
    profile="repair-list-read-v1",
    reads=("repair_issues",),
    requirements=core.requirements_for(("repair_issues",)),
    row_key="repairs",
    identity="repair_id",
    partial_reasons=_ROW_REASONS,
    filters=(Filter("include_dismissed", BOOLEAN, False, boolean=True),),
)
DEAD_ENTITIES = ListContract(
    name="list_dead_entities",
    schema="dead-entity-list-v1",
    profile="dead-entity-list-read-v1",
    reads=("state_rows", "entity_registry_rows"),
    requirements=core.requirements_for(("state_rows", "entity_registry_rows")),
    row_key="dead_entities",
    identity="entity_id",
    partial_reasons=_ROW_REASONS | {
        "entity_registry_unavailable",  # orphans and platforms could not be resolved
    },
)
CONFIG_FLOWS = ListContract(
    name="list_config_flows",
    schema="config-flow-list-v1",
    profile="config-flow-list-read-v1",
    reads=("config_flows",),
    requirements=core.requirements_for(("config_flows",)),
    row_key="config_flows",
    identity="flow_id",
    partial_reasons=_ROW_REASONS,
)
PERSONS = ListContract(
    name="list_persons",
    schema="person-list-v1",
    profile="person-list-read-v1",
    reads=("persons",),
    requirements=core.requirements_for(("persons",)),
    row_key="persons",
    identity="person_id",
    partial_reasons=_ROW_REASONS | {
        "member_list_truncated",  # a person had more than MAX_MEMBERS device trackers
    },
)
THEMES = ListContract(
    name="list_themes",
    schema="theme-list-v1",
    profile="theme-list-read-v1",
    reads=("themes",),
    requirements=core.requirements_for(("themes",)),
    row_key="themes",
    identity="name",
    partial_reasons=_ROW_REASONS | {
        "themes_not_loaded",  # themes {} with no default_dark_theme: Home Assistant may be in safe or recovery mode
    },
    extra_fields=("default_theme", "default_dark_theme"),
)
# A ``todo.*`` entity id (the strict entity id grammar, lower case).
TODO_ENTITY_ID = re.compile(r"todo\.[a-z0-9_]{1,250}\Z")
TODO_STATUS = re.compile("(?:" + "|".join(core.TODO_STATUSES) + r")\Z")
TODO_ITEMS = ListContract(
    name="get_todo_items",
    schema="todo-item-list-v1",
    profile="todo-item-list-read-v2",
    reads=("todo_item_rows",),
    requirements=core.requirements_for(("todo_item_rows",)),
    row_key="items",
    identity="item_id",
    partial_reasons=_ROW_REASONS | {
        "unrecognized_item_status",  # an item's status is not one Core defines
    },
    filters=(Filter("entity_id", TODO_ENTITY_ID, True), Filter("status", TODO_STATUS, False)),
)
CALENDAR_EVENTS = ListContract(
    name="get_calendar_events",
    schema="calendar-event-list-v1",
    profile="calendar-event-list-read-v2",
    reads=("calendar_events",),
    requirements=core.requirements_for(("calendar_events",)),
    row_key="events",
    identity="event_id",
    partial_reasons=_ROW_REASONS,
    filters=(Filter("entity_id", core.CALENDAR_ENTITY_ID, True),
             Filter("start", core.CALENDAR_BOUND, True), Filter("end", core.CALENDAR_BOUND, True)),
)
SYSTEM_HEALTH = ListContract(
    name="get_system_health",
    schema="system-health-v1",
    profile="system-health-read-v1",
    reads=("system_health",),
    requirements=core.requirements_for(("system_health",)),
    row_key="",
    identity="",
    partial_reasons=frozenset({
        "field_drift",              # a kept value or a domain had an unexpected shape
        "malformed_domains",        # a domain name outside SYSTEM_HEALTH_DOMAIN was dropped
        "stream_unfinished",        # the deadline came before Core's finish event
        "values_pending",           # a kept value is still pending
        "domain_failed",            # Core could not read a kept domain's info
        "other_domains_truncated",  # more than MAX_OTHER_DOMAINS other domains
        "redacted_by_policy",
        "truncated_text",
        # HAMCP-747: only with include_radios=true.
        "radios_partial",           # a requested radio is partial or failed
        "radios_admin_required",    # every requested radio needs an admin caller
        "radios_truncated",         # border routers or partitions were cut to fit the reply
    }),
    paged=False,
    # HAMCP-747 (ruling E1): the radios are read only when asked for; ``radio``
    # without ``include_radios=true`` is refused before any read. A2:
    # ``detail="nodes"`` (``radio="matter"`` only) pages the Matter nodes, and
    # ``cursor`` continues it; ``paged`` stays false, so ``limit`` is refused.
    # HAMCP-675 (A3): ``zwave`` and ``zigbee``, named alone, page their rows;
    # ``entry_id`` picks the config entry when there is more than one.
    filters=(Filter("include_radios", BOOLEAN, False, boolean=True),
             Filter("radio", re.compile(r"(?:thread|matter|zwave|zigbee)\Z"), False),
             Filter("entry_id", core.CONFIG_ENTRY_ID, False),
             Filter("detail", re.compile(r"(?:summary|nodes)\Z"), False),
             Filter("cursor", re.compile(r"[A-Za-z0-9_.\-]{1,2048}\Z", re.ASCII), False)),
)
SCENE_CONFIG = ListContract(
    name="get_scene_config",
    schema="scene-config-v2",
    profile="scene-config-read-v1",
    reads=("scene_config",),
    requirements=core.requirements_for(("scene_config",)),
    row_key="",
    identity="",
    partial_reasons=frozenset({
        "malformed_rows",       # an entity key that is not an entity id was dropped
        "field_drift",          # a value or a key had an unexpected kind
        "redacted_by_policy",
        "truncated_text",
        # HAMCP-681: a YAML scene was found, but Core refused the stored
        # read (admin only), so a stored scene of that id was not checked.
        "stored_config_admin_required",
        # HAMCP-681: a YAML scene was found, but a file, include or package
        # was not read, so another item of that id may be hidden.
        "configuration_files_partial",
    }),
    filters=(Filter("config_id", core.SCENE_CONFIG_ID, True),),
    paged=False,
)
_OVERVIEW_READS = ("states", "core_config", "area_registry", "entity_registry", "device_registry",
                   "repair_issues")
OVERVIEW = ListContract(
    name="get_overview",
    schema="overview-v1",
    profile="overview-read-v2",
    reads=_OVERVIEW_READS,
    requirements=core.requirements_for(_OVERVIEW_READS),
    # HAMCP-684: the opt-in entity rows; without ``include_entities`` the
    # reply has no row list.
    row_key="entities",
    identity="entity_id",
    partial_reasons=frozenset({
        "malformed_rows",           # Core rows or issues without a usable id were dropped
        "duplicate_rows",           # rows or issues claiming one identity were dropped
        "field_drift",              # a used field had an unexpected kind
        "system_info_unavailable",  # get_config was unreadable
        "areas_unavailable",        # a registry was unreadable, so no area counts
        "repairs_unavailable",      # repairs/list_issues was unreadable
        "domains_truncated",        # more than MAX_OVERVIEW_DOMAINS domains
        "areas_truncated",          # more than MAX_OVERVIEW_AREAS areas
        "repairs_truncated",        # more than MAX_REPAIRS active issues
        "updates_truncated",        # more than MAX_UPDATE_IDS update entities on
        "redacted_by_policy",
        "truncated_text",
    }),
    filters=(Filter("include_entities", BOOLEAN, False, boolean=True),
             Filter("domains", OVERVIEW_DOMAINS, False)),
)
CONTRACTS = {contract.name: contract for contract in (
    LABELS, CATEGORIES, GROUPS, SCENES, HELPERS, DASHBOARD_RESOURCES, ASSISTANT_EXPOSURE, ASSISTANT_EXPOSURE_LIST, ZONES, TODO_LISTS,
    SYSTEM_HEALTH, OVERVIEW, CONFIG_ENTRIES, REPAIRS, DEAD_ENTITIES, CONFIG_FLOWS, PERSONS, TODO_ITEMS, SCENE_CONFIG,
    CALENDAR_EVENTS, THEMES)}
# Core 2026.11.3 ``components/lovelace/const.py`` ``RESOURCE_TYPES``.
RESOURCE_TYPES = frozenset({"js", "css", "module", "html"})
RESOURCE_MODES = frozenset({"storage", "yaml"})


def helper_reads(helper_type: str) -> tuple[str, ...]:
    """The reads one ``list_helpers`` request declares, in dispatch order.

    A storage type or ``person`` reads its one list and the registry rows a
    unique id join needs; a flow helper domain reads the helper config
    entries and the whole registry rows (their ``config_entry_id``);
    ``all`` reads every list once and the whole registry rows once.
    """

    if helper_type in STORAGE_HELPER_TYPES:
        return f"{helper_type}_list", "entity_registry"
    if helper_type == "person":
        return "persons", "entity_registry"
    if helper_type in FLOW_HELPER_TYPES:
        return "helper_config_entries", "entity_registry_rows"
    if helper_type == ALL_HELPERS:
        return (*(f"{name}_list" for name in STORAGE_HELPER_TYPES), "persons", "helper_config_entries",
                "entity_registry_rows")
    raise ValueError(helper_type)


# ``unresolved``: the registry was unreadable, dropped rows or drifted, so
# no answer is given; ``not_registered``: a complete registry has no entry.
PLATFORM_STATUSES = frozenset({"resolved", "not_registered", "unresolved"})


REFUSAL_REASONS = frozenset({
    "authority_unavailable", "sources_unavailable", "invalid_arguments", "sanitization_failed",
    # HAMCP-681 (``get_scene_config``): Core refused the admin-only stored
    # read and the configuration files hold no scene of that id; no stored
    # scene and no YAML scene has that id.
    "admin_required", "not_found",
})


def refusal(reason: str) -> GovernanceError:
    """A refusal; only a closed reason reaches error and audit serialization.

    A plain ``GovernanceError``, not a new exception class: the client error
    names are a closed set (``errors.CLIENT_ERROR_NAMES``, HAMCP-570).
    """

    if reason not in REFUSAL_REASONS:
        reason = "sources_unavailable"
    code = {
        "authority_unavailable": ErrorCode.PROVIDER_UNAVAILABLE,
        "invalid_arguments": ErrorCode.INVALID_REQUEST,
        "not_found": ErrorCode.RESOURCE_NOT_FOUND,
        # Not retryable, and its ``reason`` reaches the client (the
        # authorization code's safe details carry no ``reason``).
        "admin_required": ErrorCode.UNSUPPORTED_OPERATION,
    }.get(reason, ErrorCode.ANALYSIS_UNAVAILABLE)
    return GovernanceError(code, details={"reason": reason})


@dataclass(frozen=True, slots=True)
class ListRequest:
    limit: int
    cursor: str
    filters: tuple[tuple[str, str], ...] = ()  # (name, value), contract order; absent ones omitted

    def get(self, name: str) -> str | None:
        return dict(self.filters).get(name)


def validate_list_arguments(arguments: Any, contract: ListContract) -> ListRequest:
    """Validate raw caller arguments before the SDK can coerce them.

    A refused value is never reflected: every refusal is the one closed
    ``invalid_arguments`` reason. An optional filter may be null (absent).
    """

    paging_arguments = ALLOWED_LIST_ARGUMENTS if contract.paged else frozenset()
    allowed = paging_arguments | {rule.name for rule in contract.filters}
    if type(arguments) is not dict or not set(arguments) <= allowed:
        raise refusal("invalid_arguments")
    limit = arguments.get("limit", DEFAULT_LIMIT)
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise refusal("invalid_arguments")
    cursor = arguments.get("cursor", "")
    if type(cursor) is not str or len(cursor) > MAX_CURSOR_CHARS:
        raise refusal("invalid_arguments")
    filters = []
    for rule in contract.filters:
        value = arguments.get(rule.name)
        if value is None and not rule.required:
            continue
        if rule.boolean:
            if type(value) is not bool:
                raise refusal("invalid_arguments")
            value = "true" if value else "false"
        elif type(value) is not str or rule.pattern.fullmatch(value) is None:
            raise refusal("invalid_arguments")
        filters.append((rule.name, value))
    return ListRequest(limit, cursor, tuple(filters))
