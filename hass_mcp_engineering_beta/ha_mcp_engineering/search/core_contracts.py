"""Fixed Home Assistant Core reads for native ``ha_search`` (HAMCP-481 W2;
HAMCP-501 W6 S1; HAMCP-447 dashboards).

This is the closed table of every Core read native search may issue: the
reads in design section 2.2, plus ``config/entity_registry/get_entries`` for
entity aliases, which ``config/entity_registry/list`` does not carry (added
by the architect on 2026-11-25). It also holds the ``timer/list`` and
``counter/list`` rows only ``get_helper_settings`` reads (HAMCP-551, below).
Nothing else exists here: no write, service call, reload, options flow or
config flow, and no Supervisor or delegated call. Under S1 = b+ (approved by
Josh as relayed by the architect, 2026-11-26), native search reads no
automation, script or scene body: the ``automation/config``, ``script/config`` and scene configuration reads are not
in the table, and ``core.automation_configuration_read`` is not a requirement.

Under J2' option A (as relayed by the architect), the reads use only existing
signed Core profiles, and no profile, model or signed source changes. A read
is ``attested`` when one of those profiles pins its exact command and reply
shape. Every other read uses ``core.basic_rest_read`` or
``core.basic_websocket_read`` for transport authority only. ``core_reads``
projects its reply through the fixed shape below, which fails closed: drift
is a partial or unavailable result, never silent success.

HAMCP-447 (2.11.0 Lane B2, approved by Josh as relayed by the architect,
2026-11-27): dashboards are searched natively. The dashboard list and
configuration reads use ``core.dashboard_configuration_read``, the signed
profile that pins both commands (``websocket_lovelace_dashboards_list`` and
``websocket_lovelace_config_get``). A search needs it only when dashboards
are searched (``REQUIREMENT_ORDER``; ``ha_core_readmission/routes.py``).

HAMCP-551 (2.12.0 decision sheet item B3, approved by Josh as relayed by the
architect, 2026-11-28): ``get_helper_settings`` also reads the ``timer/list`` and
``counter/list`` storage collections. They are two more non-attested rows
under ``core.basic_websocket_read``, like the ``input_*/list`` rows; no
profile, signing, registry or fingerprint changes. ``INPUT_DOMAINS`` is not
widened, so native search never issues them (``configs.py`` and
``subcalls.py`` read ``INPUT_DOMAINS`` only).

Core 2026.11.3 (92da9f154079459b9e547126f9bd9fce726de16a) facts this table
relies on:

- ``config/entity_registry/get_entries`` has no ``require_admin`` and replies
  ``{entity_id: extended_dict | None}``; ``None`` is an unknown entity. Its
  ``aliases`` is a list whose ``None`` element is the computed-name sentinel
  (``helpers/entity_registry.py`` ``_serialize_aliases``).
- ``config/entity_registry/list`` rows carry no ``aliases`` and no
  ``has_entity_name``; ``has_entity_name`` is therefore optional here.
- The six ``input_*/list`` collection commands are not admin-only and reply
  with the stored item dicts.
- ``timer/list`` and ``counter/list`` are the same collection command
  (``DictStorageCollectionWebsocket`` with no ``admin_only``,
  ``helpers/collection.py`` 590-607, 662-666): not admin-only, replying with
  the stored item dicts; YAML-defined items are not listed.
- ``lovelace/dashboards/list`` is not admin-only. It replies with each
  dashboard whose configuration is set (``lovelace/dashboard.py``
  ``ws_list_item``): a storage row's ``id``, ``url_path``, ``mode``,
  ``title`` and display fields; a YAML row also has its ``filename``. The
  default dashboard Core always holds (``dashboards[None]``) is never
  listed.
- ``lovelace/config`` is not admin-only, and its ``url_path`` is optional. It
  replies with the stored configuration, or ``config_not_found`` for an
  unknown ``url_path`` or a dashboard with no saved configuration. With no
  ``url_path`` it reads the ``lovelace`` dashboard when one is listed, else
  the default (``lovelace/websocket.py``). A YAML dashboard's configuration
  load resolves ``!secret``, so native search never reads one.

HAMCP-537 (2.13.0, design revision 3 section 6.1, decision D-8): automation
and script bodies are read from the add-on's read-only configuration mount,
not from Core. ``CONFIG_FILES`` below is that one internal mounted source,
pinned beside the Core reads: it is not a Core read, takes no Core lease and
adds no Core requirement. ``config_files.py`` holds the same values and a
test pins the two equal.

HAMCP-591 (2.14.0, Q-A, additive only): three rows for the native list
tools (``native_reads``), which native search never declares.
``label_rows`` and ``state_rows`` repeat the ``label_registry`` and
``states`` commands kept whole, so the native list projections choose
their own fields. ``category_rows`` is ``config/category_registry/list``
with its required ``scope`` (Core 2026.11.3
``components/config/category_registry.py``: no admin check). It is a
``scoped_rows`` read, sent only through ``scoped_payload``; an unscoped
``inventory`` refuses it. The existing rows are unchanged.

HAMCP-591 (Q-A, additive only): ``schedule_list``, ``zone_list`` and
``tag_list`` for ``list_helpers``, which native search never declares
either. Core 2026.11.3 registers every storage collection's ``<type>/list``
without an admin check (``helpers/collection.py``
``DictStorageCollectionWebsocket``); ``tag/list`` lists a tag's ``name``
only when the tag has an entity (``components/tag/__init__.py`` 214-232),
so its row names no required field and the projection checks the name.

HAMCP-591 (Q-A, additive only): ``dashboard_resources``,
``dashboard_resource_mode`` and ``entity_exposure_entries`` for
``list_dashboard_resources`` and ``get_assistant_exposure``, which native
search never declares. Core 2026.11.3:

- ``lovelace/resources`` is registered in both resource modes without an
  admin check (``components/lovelace/__init__.py`` 137-165;
  ``resources.py`` 160-184). It replies ``[]`` in safe mode, else the
  resource dicts (``websocket.py`` 92-113): a storage resource's ``id``,
  ``type`` and ``url``; a YAML resource has ``type`` and ``url`` and no
  ``id`` (``const.py`` 36-41). It is a ``listed`` read: rows are kept in
  Core's order, with ``id`` optional.
- ``lovelace/info`` (``websocket.py`` 116-127, no admin check) replies
  ``{"resource_mode": "storage" | "yaml"}``. It is an ``info`` read: one
  mapping reduced to its fields.
- ``entity_exposure_entries`` is ``config/entity_registry/get_entries`` for
  one entity, projected to each assistant's stored ``should_expose`` in the
  entry's ``options`` (``components/homeassistant/exposed_entities.py``
  ``KNOWN_ASSISTANTS`` 25; ``async_get_entity_settings`` 227-245). The
  existing ``entity_registry_entries`` row and its alias projection are
  unchanged.
- HAMCP-683 (release 2.17.0, D5): ``exposed_entities`` is
  ``homeassistant/expose_entity/list``, admin-only in Core 2026.12.2
  (``require_admin``; ``exposed_entities.py`` ``ws_list_exposed_entities``
  586-611), so a token that is not admin is refused and the tools report
  ``legacy_exposure_admin_required``. It replies ``{"exposed_entities":
  {entity_id: {assistant: True}}}``, true values only, and is projected to
  strict entity ids and boolean values. This supersedes the 2.14 sheet B3
  rule that the command is never sent (ADR-022).

HAMCP-591 (Q-A, additive only): ``todo_items`` for ``list_todo_lists``,
which native search never declares. Core 2026.11.3 ``todo/item/list``
(``components/todo/__init__.py``, no admin check) takes one ``entity_id``
and replies ``{"items": [...]}``, each item's ``status`` ``needs_action`` or
``completed`` when set; an unknown entity is an error reply. It is a
``todo_items`` read, sent only through ``todo_items_payload`` for one
``todo.*`` entity. Each list's item counts by status and (HAMCP-599, sheet
B1: "your data to your own AI clients") its first items' summary, status,
due date and description are kept; the item ``uid`` is not.

HAMCP-591 (Q-A, additive only; sheet B4: "bounded subscription in the
WebSocket client, with a security section"): ``system_health`` for
``get_system_health``, which native search never declares. Core 2026.11.3
``components/system_health/__init__.py`` ``handle_info`` (no admin check)
replies with a result, then an ``initial`` event holding each registered
domain's ``info`` (and an optional ``manage_url``), one ``update`` event per
value that was pending, then ``finish``. A domain whose info callback failed
or timed out has ``info`` ``{"error": {...}}``; a typed value is a mapping
with a ``type`` (``pending``, ``failed`` or ``date``). It is the one
``subscription`` read, dispatched only through
``clients/websocket.py`` ``read_system_health``, which bounds it in time,
frames and bytes and closes the connection on every exit. Only the
``SYSTEM_HEALTH_KEYS`` values of their three domains and the other domains'
names are kept; a typed value is reduced to ``pending``, ``failed`` or
``ok``, so no error text, URL or date leaves the projection.

HAMCP-591 (Q-A, additive only; sheet C8: the cautious overview, "version,
counts, repairs, update_available only"): ``core_config`` and
``repair_issues`` for ``get_overview``, which native search never declares.
Core 2026.11.3 ``get_config`` (``components/websocket_api/commands.py``
706-716, no admin check) replies with ``core_config.py`` ``as_dict``
(687-723); it is an ``info`` read reduced to ``version``, ``location_name``,
``time_zone`` and ``language`` (HAMCP-599), so no coordinate, URL, allowlist,
path or component list leaves the projection.
``repairs/list_issues`` (``components/repairs/websocket_api.py`` 88-117, no
admin check) replies ``{"issues": [...]}`` with the active, not hidden
issues; it is the one ``issues`` read, each issue identified by its
``(domain, issue_id)`` pair and reduced to ha-mcp 9.2.0's
``_REPAIR_PROJECTION_FIELDS``. HAMCP-684 adds Core's ``learn_more_url`` and
``translation_placeholders`` for ``get_overview`` alone; ``list_repairs``'
projection does not return them.

HAMCP-645 (2.16.0, build sheet B; goal D2: remove ha-mcp with nothing lost;
P1 and S1-S11 recorded by Josh): additive rows for the native reads ha-mcp
serves today. Core 2026.12.0 (the source read for this change):

- ``config_entries/get`` (``components/config/config_entries.py``, no admin
  check; ``domain`` is never sent; ``type_filter`` is sent only by
  ``helper_config_entries`` below) replies with
  every entry's ``as_json_fragment``: ``entry_id``, ``domain``, ``title``,
  ``source``, ``state``, ``reason``, ``disabled_by`` and the support and
  preference flags. The wire dict has no ``data``, ``options`` or
  ``unique_id``; the whole-row projection still withholds them.
- ``logger/log_info`` (``components/logger/websocket_api.py``, no admin
  check) replies ``[{"domain", "level"}]``, ``domain`` the bare integration
  name (Core 2026.12.0 ``handle_integration_log_info``) and ``level`` the
  integer effective level of the logger ``homeassistant.components.<domain>``
  (the prefix names that logger, never the row's ``domain``) for each loaded
  integration, each discovery flow's handler and each integration with a
  custom setting.
- ``entity_registry_rows`` repeats ``config/entity_registry/list`` kept whole
  (a registry row's ``modified_at`` is the only time a registered entity
  with no state has).

HAMCP-676 (2.17.0, Builder C row B1): ``helper_config_entries`` is
``config_entries/get`` with ``type_filter: ["helper"]`` (Core 2026.12.0
``components/config/config_entries.py`` ``config_entries_get``: no admin
check; with that filter only entries whose loaded integration's
``integration_type`` is ``helper`` are returned, and an entry of an integration
Core cannot load is left out). It is the flow-helper list of ``list_helpers``;
the same requirement as ``config_entries``, kept whole.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re
from types import MappingProxyType

from ..entity_ids import STRICT_ENTITY_ID
from ..errors import ErrorCode, GovernanceError

# A registry or collection row identity: non-empty, bounded, no control
# character (``ha_core_readmission/device_registry.py`` ``_identifier``).
ROW_ID = re.compile(r"[^\x00-\x1f\x7f]{1,255}\Z")
# The grammar of a stored scene configuration id (``governance/scene_configuration``).
SCENE_CONFIG_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
# A ``calendar.*`` entity id and the ISO 8601 bounds of a calendar event window
# (a date-time with an offset: Core refuses a bare date).
CALENDAR_ENTITY_ID = re.compile(r"calendar\.[a-z0-9_]{1,250}\Z")
CALENDAR_BOUND = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})\Z")
# HAMCP-601 (D30): a ZHA device's ``ieee`` (a zigpy EUI64, eight hex pairs).
ZHA_IEEE = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){7}\Z")
# HAMCP-601 (D30): ``frontend/get_translations`` for category ``services``. A
# language is a BCP 47 tag as Core configures it (``en``, ``pt-BR``, ``zh-Hans``).
LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}\Z")
# The flat keys of Core's service translations (``component.<domain>.services.
# <service>.<leaf>`` and ``...fields.<field>.<leaf>``); a ``sections`` key has
# its own pattern, ``SERVICE_SECTION_KEY``, below (HAMCP-674).
_SERVICE_PART = r"[a-z0-9_]{1,64}"
SERVICE_TRANSLATION_KEY = re.compile(
    rf"component\.{_SERVICE_PART}\.services\.{_SERVICE_PART}"
    rf"(?:\.(?:name|description)|\.fields\.{_SERVICE_PART}\.(?:name|description|example))\Z")
SERVICE_SECTION_KEY = re.compile(
    rf"component\.{_SERVICE_PART}\.services\.{_SERVICE_PART}"
    rf"\.sections\.{_SERVICE_PART}\.(?:name|description)\Z")
# The most translation keys and the longest text of one kept key.
# HAMCP-601 (D32): the shapes ``matter/node_diagnostics`` text may take. An
# address is screened by shape only (a dotted quad, or colon-hex of at most 45
# characters holding a colon); a MAC is 6 to 8 colon-separated octets.
MATTER_ADDRESS = re.compile(
    r"(?:(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\Z"
    r"|(?=[0-9A-Fa-f:.]{2,45}\Z)(?=[^:]*:)[0-9A-Fa-f:.]+\Z")
MATTER_MAC = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5,7}\Z")
CONTROL_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f]")
MAX_TRANSLATION_KEYS = 100_000
MAX_TRANSLATION_TEXT = 8_192
# The most entities one scene configuration read returns.
MAX_SCENE_ENTITIES = 1_000
# A dashboard ``url_path`` native search sends to ``lovelace/config``
# (``governance/dashboard_metadata.py`` ``URL_PATH_PATTERN``; a test binds
# the two). A listed row outside it is not read.
URL_PATH = re.compile(r"[a-z0-9_-]{1,256}\Z")
# HAMCP-601: a config entry id (``governance/helper_options.ENTRY_ID_PATTERN``;
# a test binds the two).
CONFIG_ENTRY_ID = re.compile(r"[0-9A-Za-z]{1,64}\Z")
# HAMCP-591: a category ``scope`` (the frontend sends ``automation``,
# ``script``, ``scene`` and ``helpers``).
CATEGORY_SCOPE = re.compile(r"[a-z_]{1,32}\Z")

# ``ha_core_readmission/source.py`` ``MAX_CORE_PROBE_ITEMS``: an inventory
# longer than this fails closed (design section 6.3).
MAX_ITEMS = 20_000
# ``clients/websocket.py`` ``MAX_BATCH_COMMANDS``.
MAX_BATCH_ITEMS = 4_096
# ha-mcp 9.2.0 ``_GET_ENTRIES_CHUNK_SIZE`` (``tools/smart_search/_entities.py:27``).
GET_ENTRIES_CHUNK = 500
# HAMCP-634: ids per exposure ``get_entries`` request. A constant of its own: it equalled
# ``MAX_ENTITY_LOOKUP_IDS`` when drafted; that cap is 100 since HAMCP-601 D43 and this
# value does not follow it.
EXPOSURE_CHUNK = 50
# ``governance/dashboard_metadata.py`` ``MAX_DASHBOARDS``: one search reads
# at most this many listed dashboards' configurations and discloses the rest.
MAX_DASHBOARDS = 500
# Configurations per pipelined batch, so at most this many replies are held
# at once; each is matched, then dropped.
CONFIG_CHUNK = 8

BASIC_REST = "core.basic_rest_read"
BASIC_WEBSOCKET = "core.basic_websocket_read"
NON_DEVICE_REGISTRY = "core.non_device_registry_read"
DEVICE_REGISTRY = "core.direct_device_registry_read"
DASHBOARD = "core.dashboard_configuration_read"

# Canonical order. ``core.direct_entity_state_read`` is not used: it attests
# a single-entity read, and the states list is ``rest_states_list`` under
# ``core.basic_rest_read``.
CORE_REQUIREMENTS = (BASIC_REST, BASIC_WEBSOCKET, NON_DEVICE_REGISTRY, DEVICE_REGISTRY)
# HAMCP-447: the dashboard reads' profile follows, required only when
# dashboards are searched.
REQUIREMENT_ORDER = (*CORE_REQUIREMENTS, DASHBOARD)


@dataclass(frozen=True, slots=True)
class CoreRead:
    """One fixed read: its exact command, authority and reply shape."""

    name: str
    transport: str  # "rest" or "websocket"
    # WebSocket: the command type. REST: "GET <route template>", for review
    # only; ``core_reads.rest_route`` builds the route from a literal
    # template (the HAMCP-200 path-safety scan), and a test binds the two.
    command: str
    requirement: str
    attested: bool
    # "rows", "scoped_rows", "related", "entries" or "config"; HAMCP-591 adds
    # "listed", "info", "exposure_entries", "todo_items", "subscription" and
    # "issues"; HAMCP-621 adds "themes".
    shape: str
    key: str | None = None  # the identity field of a row
    argument: re.Pattern[str] | None = None  # the grammar of one argument


def _rows(name: str, command: str, requirement: str, attested: bool, key: str) -> CoreRead:
    return CoreRead(name, "websocket", command, requirement, attested, "rows", key)


INPUT_DOMAINS = (
    "input_boolean", "input_number", "input_select", "input_text", "input_datetime", "input_button",
)
# HAMCP-551: storage helper collections only ``get_helper_settings`` reads.
# Native search reads ``INPUT_DOMAINS`` only.
SETTINGS_ONLY_DOMAINS = ("timer", "counter")
# The ``<domain>/list`` rows native search and ``get_helper_settings`` read.
HELPER_SETTINGS_DOMAINS = (*INPUT_DOMAINS, *SETTINGS_ONLY_DOMAINS)
# HAMCP-591: storage collections only ``list_helpers`` reads.
LIST_ONLY_DOMAINS = ("schedule", "zone", "tag")
# Every ``<domain>/list`` row in the table, in table order.
HELPER_LIST_DOMAINS = (*HELPER_SETTINGS_DOMAINS, *LIST_ONLY_DOMAINS)
# HAMCP-591: Core 2026.11.3 ``exposed_entities.KNOWN_ASSISTANTS`` (a test
# binds it to ``security_metadata.KNOWN_ASSISTANTS``).
EXPOSURE_ASSISTANTS = ("cloud.alexa", "cloud.google_assistant", "conversation")
# HAMCP-591: Core 2026.11.3 ``TodoItemStatus`` values, and the most to-do
# lists one ``todo_item_counts`` call reads (one page's limit).
TODO_STATUSES = ("needs_action", "completed")
TODO_LISTS_PER_READ = 200
# HAMCP-591: the ``system_health`` values kept, by domain, in order (a test
# binds them to ``providers/upstream_platform_reads.py`` ``_PLATFORM_KEYS``,
# the ``ha_get_system_health`` twin's). Every other domain is named only.
SYSTEM_HEALTH_KEYS = MappingProxyType({
    "homeassistant": (
        "version", "installation_type", "dev", "hassio", "docker", "virtualenv",
        "python_version", "os_name", "os_version", "arch",
    ),
    "hassio": (
        "host_os", "update_channel", "supervisor_version", "agent_version",
        "docker_version", "disk_total", "disk_used", "disk_life_time", "healthy",
        "supported", "virtualization", "board", "ntp_synchronized",
        "host_connectivity", "supervisor_connectivity", "supervisor_api", "version_api",
    ),
    "cloud": (
        "logged_in", "relayer_connected", "remote_enabled", "remote_connected",
        "alexa_enabled", "google_enabled", "certificate_status", "iot_state",
        "can_reach_cert_server", "can_reach_cloud_auth", "can_reach_cloud",
    ),
})
# A system health domain is an integration domain.
SYSTEM_HEALTH_DOMAIN = re.compile(r"[a-z0-9_]{1,64}\Z")

READS = MappingProxyType({
    read.name: read for read in (
        CoreRead("states", "rest", "GET /states", BASIC_REST, True, "rows", "entity_id"),
        _rows("area_registry", "config/area_registry/list", NON_DEVICE_REGISTRY, True, "area_id"),
        _rows("floor_registry", "config/floor_registry/list", NON_DEVICE_REGISTRY, True, "floor_id"),
        _rows("label_registry", "config/label_registry/list", NON_DEVICE_REGISTRY, True, "label_id"),
        _rows("entity_registry", "config/entity_registry/list", NON_DEVICE_REGISTRY, True, "entity_id"),
        _rows("device_registry", "config/device_registry/list", DEVICE_REGISTRY, True, "id"),
        CoreRead("search_related", "websocket", "search/related", BASIC_WEBSOCKET, False,
                 "related", argument=STRICT_ENTITY_ID),
        *(_rows(f"{domain}_list", f"{domain}/list", BASIC_WEBSOCKET, False, "id")
          for domain in HELPER_SETTINGS_DOMAINS),
        CoreRead("entity_registry_entries", "websocket", "config/entity_registry/get_entries",
                 BASIC_WEBSOCKET, False, "entries", argument=STRICT_ENTITY_ID),
        _rows("dashboards", "lovelace/dashboards/list", DASHBOARD, True, "url_path"),
        CoreRead("dashboard_config", "websocket", "lovelace/config", DASHBOARD, True, "config",
                 argument=URL_PATH),
        # HAMCP-591: the native list tools' rows; native search never declares them.
        _rows("label_rows", "config/label_registry/list", NON_DEVICE_REGISTRY, True, "label_id"),
        CoreRead("state_rows", "rest", "GET /states", BASIC_REST, True, "rows", "entity_id"),
        CoreRead("category_rows", "websocket", "config/category_registry/list", BASIC_WEBSOCKET, False,
                 "scoped_rows", "category_id", argument=CATEGORY_SCOPE),
        *(_rows(f"{domain}_list", f"{domain}/list", BASIC_WEBSOCKET, False, "id")
          for domain in LIST_ONLY_DOMAINS),
        CoreRead("dashboard_resources", "websocket", "lovelace/resources", BASIC_WEBSOCKET, False,
                 "listed", "id"),
        CoreRead("dashboard_resource_mode", "websocket", "lovelace/info", BASIC_WEBSOCKET, False, "info"),
        CoreRead("entity_exposure_entries", "websocket", "config/entity_registry/get_entries",
                 BASIC_WEBSOCKET, False, "exposure_entries", argument=STRICT_ENTITY_ID),
        # HAMCP-683: Core's exposure list, legacy store included. Admin only in
        # Core 2026.12.2 (``require_admin``): a non-admin token is refused. No argument.
        CoreRead("exposed_entities", "websocket", "homeassistant/expose_entity/list", BASIC_WEBSOCKET,
                 False, "exposed_entities"),
        CoreRead("todo_items", "websocket", "todo/item/list", BASIC_WEBSOCKET, False, "todo_items",
                 argument=STRICT_ENTITY_ID),
        CoreRead("system_health", "websocket", "system_health/info", BASIC_WEBSOCKET, False,
                 "subscription"),
        CoreRead("core_config", "websocket", "get_config", BASIC_WEBSOCKET, False, "info"),
        CoreRead("repair_issues", "websocket", "repairs/list_issues", BASIC_WEBSOCKET, False, "issues"),
        # HAMCP-645: the native config-entry, log-level and dead-entity reads.
        _rows("config_entries", "config_entries/get", BASIC_WEBSOCKET, False, "entry_id"),
        # HAMCP-676: the helper config entries only (``inventory_payload``).
        _rows("helper_config_entries", "config_entries/get", BASIC_WEBSOCKET, False, "entry_id"),
        _rows("log_levels", "logger/log_info", BASIC_WEBSOCKET, False, "domain"),
        _rows("entity_registry_rows", "config/entity_registry/list", NON_DEVICE_REGISTRY, True, "entity_id"),
        # Admin only in Core 2026.12.0 (``require_admin``): a non-admin token is refused.
        _rows("config_flows", "config_entries/flow/progress", BASIC_WEBSOCKET, False, "flow_id"),
        CoreRead("persons", "websocket", "person/list", BASIC_WEBSOCKET, False, "persons", "id"),
        # HAMCP-621: ``frontend/get_themes`` (not admin only, no argument); only the
        # theme names and the two default names leave the reply, never a CSS body.
        CoreRead("themes", "websocket", "frontend/get_themes", BASIC_WEBSOCKET, False, "themes"),
        # The whole item list of one to-do list (``get_todo_items``), not the counts.
        CoreRead("todo_item_rows", "websocket", "todo/item/list", BASIC_WEBSOCKET, False,
                 "todo_item_rows", argument=STRICT_ENTITY_ID),
        # HAMCP-601: one entry's subentries (``list_config_entries`` with
        # ``include_subentries``). Admin only in Core 2026.12.0
        # (``require_admin``): a non-admin token is refused. Core's command
        # returns the subentry id, type, title and unique id, never its data.
        CoreRead("config_entry_subentries", "websocket", "config_entries/subentries/list",
                 BASIC_WEBSOCKET, False, "subentry_rows", argument=CONFIG_ENTRY_ID),
        # One calendar's events in one window (``get_calendar_events``): Core's
        # calendar events view needs ``start`` and ``end`` query values.
        CoreRead("calendar_events", "rest", "GET /calendars/{entity_id}?start&end", BASIC_REST, False,
                 "calendar_events", argument=CALENDAR_ENTITY_ID),
        # One scene's stored configuration. Admin only in Core 2026.12.0
        # (``require_admin``, no WebSocket command). Read only: the route's POST
        # and DELETE stay with their governed gateways.
        CoreRead("scene_config", "rest", "GET /config/scene/config/{id}", BASIC_REST, False,
                 "scene_config", argument=SCENE_CONFIG_ID),
        # HAMCP-601 (D30; ``get_device``'s no-loss fields). Admin only in Core
        # 2026.12.0 (``require_admin``): a non-admin token is refused. No argument.
        CoreRead("zha_devices", "websocket", "zha/devices", BASIC_WEBSOCKET, False, "zha_devices"),
        # One Z-Wave JS node's status, by device registry id. Not admin only.
        CoreRead("zwave_node_status", "websocket", "zwave_js/node_status", BASIC_WEBSOCKET, False,
                 "zwave_node_status", argument=ROW_ID),
        # The service name and description texts in one language (``list_services``'
        # overlay). Not admin only in Core 2026.12.0. Takes a language only.
        CoreRead("service_translations", "websocket", "frontend/get_translations", BASIC_WEBSOCKET, False,
                 "service_translations", argument=LANGUAGE_TAG),
        # HAMCP-601 (D32): one Matter node's diagnostics, opt-in only, one
        # device per call. Separate from the HAMCP-231 lane, whose never-sent
        # list stays as it is.
        CoreRead("matter_node_diagnostics", "websocket", "matter/node_diagnostics", BASIC_WEBSOCKET,
                 False, "matter_node_diagnostics", argument=ROW_ID),
        # HAMCP-747 (2.18 A1, ruling E0): the Thread radio health reads of
        # ``get_system_health`` with ``include_radios=true``, plain Core websocket
        # only. All three are admin only in Core 2026.12.2: a non-admin token is
        # refused. No argument. ``thread/discover_routers`` is a subscription
        # that starts an mDNS browse; ``clients/websocket.py``
        # ``read_thread_routers`` bounds it and always closes the connection.
        CoreRead("thread_datasets", "websocket", "thread/list_datasets", BASIC_WEBSOCKET, False,
                 "thread_datasets"),
        CoreRead("otbr_info", "websocket", "otbr/info", BASIC_WEBSOCKET, False, "otbr_info"),
        CoreRead("thread_routers", "websocket", "thread/discover_routers", BASIC_WEBSOCKET, False,
                 "thread_routers"),
        # HAMCP-747 (2.18 A2): Matter Server's cached network graph, ``refresh``
        # always false (``clients/websocket.py`` ``read_matter_topology``). Admin
        # only in Core 2026.12.2. ``get_system_health`` with ``radio="matter"``
        # and ``detail="nodes"`` also reads ``matter_node_diagnostics`` for the
        # nodes of one page, at most ``radio_health.MATTER_PAGE_NODES``.
        CoreRead("matter_topology", "websocket", "matter/network_topology", BASIC_WEBSOCKET, False,
                 "matter_topology"),
        # HAMCP-675 (2.18 A3): one Z-Wave JS network's client and controller
        # state, for one loaded ``zwave_js`` config entry: the only one, or the
        # one the caller's ``entry_id`` names after it is found in
        # ``config_entries/get`` (an id not found sends nothing). Admin only in Core
        # 2026.12.2. ``get_system_health`` with ``include_radios=true`` also reads
        # ``zha_devices`` above, through ``clients/websocket.py``
        # ``read_zha_devices``.
        CoreRead("zwave_network_status", "websocket", "zwave_js/network_status", BASIC_WEBSOCKET, False,
                 "zwave_network_status", argument=CONFIG_ENTRY_ID),
    )
})
# HAMCP-747: the Thread reads ``get_system_health`` adds with
# ``include_radios=true``, in dispatch order. The Matter, Z-Wave and Zigbee
# reads are in ``native_reads.service.RADIO_READS`` and ``MATTER_NODE_READS``
# (HAMCP-800); this tuple names the Thread ones only.
RADIO_READS = ("thread_datasets", "otbr_info", "thread_routers")


@dataclass(frozen=True, slots=True)
class MountedSource:
    """One internal read-only mounted source (HAMCP-537, design section 6.1):
    the mount bases in probe order with their audit basis, the entry file,
    the roles a tree file may have, and the bounds (design section 6.3)."""

    name: str
    bases: tuple
    entry_file: str
    roles: tuple
    bounds: MappingProxyType


CONFIG_FILES = MountedSource(
    "config_files",
    (("/homeassistant", "mount_homeassistant"), ("/config", "mount_config")),
    "configuration.yaml",
    ("automation", "script", "package", "blueprint"),
    MappingProxyType({
        "file_bytes": 4 * 1024 * 1024, "search_bytes": 8 * 1024 * 1024, "files": 1_000,
        "include_depth": 8, "item_nodes": 20_000, "search_nodes": 1_000_000,
        "items": MAX_ITEMS, "deadline_seconds": 10.0,
    }),
)

# Reads dispatched as pipelined ``command_batch`` calls, one payload per item.
BATCH_READS = frozenset({"search_related", "dashboard_config"})

# Field kinds. A required field that is absent, or any field present with the
# wrong kind, is drift. ``OPTIONAL_FIELDS`` may be absent.
STR = "str"
OPTIONAL_STR = "str|None"
STR_LIST = "list[str]"
MAPPING = "mapping"
BOOL = "bool"
OPTIONAL_INT = "int|None"
# HAMCP-591: a repair's ``is_fixable``.
OPTIONAL_BOOL = "bool|None"
# HAMCP-684 (D12 J3): a repair's ``translation_placeholders`` and no other
# field (test-bound). ``get_overview`` checks the entries itself.
OPTIONAL_MAPPING = "mapping|None"

ROW_FIELDS = MappingProxyType({
    "states": MappingProxyType({"state": STR, "attributes": MAPPING}),
    "area_registry": MappingProxyType({
        "name": STR, "aliases": STR_LIST, "floor_id": OPTIONAL_STR, "labels": STR_LIST,
    }),
    "floor_registry": MappingProxyType({"name": STR, "aliases": STR_LIST, "level": OPTIONAL_INT}),
    "label_registry": MappingProxyType({"name": STR}),
    # Core requires both on every row; the display fields and a YAML row's
    # ``filename`` are dropped.
    "dashboards": MappingProxyType({"mode": STR, "title": STR}),
    "entity_registry": MappingProxyType({
        "name": OPTIONAL_STR, "original_name": OPTIONAL_STR, "has_entity_name": BOOL,
        "platform": STR, "unique_id": STR, "area_id": OPTIONAL_STR, "device_id": OPTIONAL_STR,
        "labels": STR_LIST, "hidden_by": OPTIONAL_STR, "disabled_by": OPTIONAL_STR,
        "entity_category": OPTIONAL_STR, "next_name_part": OPTIONAL_STR,
    }),
    "device_registry": MappingProxyType({
        "name": OPTIONAL_STR, "name_by_user": OPTIONAL_STR, "area_id": OPTIONAL_STR,
        "parent_device_id": OPTIONAL_STR, "labels": STR_LIST, "disabled_by": OPTIONAL_STR,
        "manufacturer": OPTIONAL_STR, "model": OPTIONAL_STR, "next_name_part": OPTIONAL_STR,
    }),
    # Helper rows are kept whole: body search and the helper settings read
    # project the stored fields themselves.
    **{f"{domain}_list": MappingProxyType({"name": STR}) for domain in HELPER_SETTINGS_DOMAINS},
    # HAMCP-591: kept whole; the native list projections check every field
    # they return.
    "label_rows": MappingProxyType({"name": STR}),
    "state_rows": MappingProxyType({"state": STR, "attributes": MAPPING}),
    "category_rows": MappingProxyType({"name": STR}),
    "schedule_list": MappingProxyType({"name": STR}),
    "zone_list": MappingProxyType({"name": STR}),
    # A tag's name may be absent or null; the projection checks it.
    "tag_list": MappingProxyType({}),
    # A YAML resource has no ``id``; the native projection checks ``type``.
    "dashboard_resources": MappingProxyType({"id": STR, "type": STR, "url": STR}),
    "dashboard_resource_mode": MappingProxyType({"resource_mode": STR}),
    # HAMCP-591 C8 and HAMCP-599: only the version, location name, time zone
    # and language leave ``get_config``; HAMCP-684 adds Core's ``state``.
    "core_config": MappingProxyType({"version": STR, "location_name": STR, "time_zone": STR,
                                     "language": STR, "state": STR}),
    # HAMCP-645: kept whole; the native projections check every field they return.
    "config_entries": MappingProxyType({"domain": STR, "title": STR, "state": STR}),
    "helper_config_entries": MappingProxyType({"domain": STR, "title": STR, "state": STR}),
    "log_levels": MappingProxyType({"level": OPTIONAL_INT}),
    "entity_registry_rows": MappingProxyType({"platform": STR}),
    "config_flows": MappingProxyType({"handler": STR, "context": MAPPING}),
    # ha-mcp 9.2.0 ``_REPAIR_PROJECTION_FIELDS``; the identity pair is checked
    # by ``project_repair_issues``.
    "repair_issues": MappingProxyType({
        "issue_id": STR, "domain": STR, "severity": OPTIONAL_STR, "translation_key": OPTIONAL_STR,
        "ignored": BOOL, "dismissed_version": OPTIONAL_STR, "is_fixable": OPTIONAL_BOOL,
        "breaks_in_ha_version": OPTIONAL_STR, "created": STR, "issue_domain": OPTIONAL_STR,
        # HAMCP-684: get_overview keeps them; list_repairs' projection does not.
        "learn_more_url": OPTIONAL_STR, "translation_placeholders": OPTIONAL_MAPPING,
    }),
})
# Core 2026.11 removed ``has_entity_name`` from the registry wire dicts
# (HAMCP-251); a present value must still be a bool. Core 2026.11.3 sends
# ``next_name_part`` (entity_registry.py 419; device_registry.py 784, 908),
# and a child device's row has no manufacturer or model (device_registry.py
# 891-910). A present value must still be of its kind.
OPTIONAL_FIELDS = MappingProxyType({
    "entity_registry": frozenset({"has_entity_name", "next_name_part"}),
    "device_registry": frozenset({"manufacturer", "model", "next_name_part"}),
    "dashboard_resources": frozenset({"id"}),
    # HAMCP-684: only get_overview returns them; Core 2026.12.2 sends both on
    # every issue (repairs/websocket_api.py 96-119), but an issue without
    # them is not drift for list_repairs, which never returns them.
    "repair_issues": frozenset({"learn_more_url", "translation_placeholders"}),
})
# Rows whose reply is reduced to the fields above; the others keep every field.
WHOLE_ROWS = frozenset({
    *(f"{domain}_list" for domain in HELPER_SETTINGS_DOMAINS),
    # HAMCP-591: the native list tools' rows.
    "label_rows", "state_rows", "category_rows",
    *(f"{domain}_list" for domain in LIST_ONLY_DOMAINS),
    # HAMCP-645.
    "config_entries", "log_levels", "entity_registry_rows", "config_flows",
    # HAMCP-676.
    "helper_config_entries",
})

# ``search/related`` buckets ha-mcp 9.2.0 models (``tools/smart_search/_graph.py``).
RELATED_TYPES = frozenset({
    "area", "automation", "config_entry", "device", "entity", "floor", "group", "integration",
    "label", "person", "scene", "script",
})
# Core 2026.11.3 ``components/search/__init__.py`` ``ItemType``. A Core bucket
# outside ``RELATED_TYPES`` is ignored, as upstream does; a key Core does not
# define is drift.
CORE_RELATED_TYPES = RELATED_TYPES | {"automation_blueprint", "script_blueprint"}

# Closed result vocabulary.
# S1 b+ removed the per-item ``not_found`` of the configuration reads.
COMPLETE, PARTIAL, UNAVAILABLE = "complete", "partial", "unavailable"
UNAVAILABLE_REASONS = frozenset({
    "permission_failure", "timeout", "home_assistant_unavailable", "command_failed",
    "source_unavailable", "invalid_response", "inventory_bound_exceeded",
    "response_too_large",
    # HAMCP-747: a radio read's Core code, for the radio commands only
    # (``unknown_command``/``not_loaded``, and ``otbr_info_failed``).
    "integration_not_loaded", "provider_failure",
    # HAMCP-747 (A2): ``matter/network_topology``'s ``not_supported``, a Matter
    # Server whose schema is below 13.
    "schema_below_13",
    # HAMCP-675 (A3): ``unknown_command`` from ``zwave_js/network_status`` or
    # ``zha/devices`` while the entry is loaded: the command is not there.
    # ``zwave_js/network_status``'s ``not_found``: Core has no such entry.
    "command_unavailable", "entry_not_found",
})
PARTIAL_REASONS = frozenset({
    "malformed_rows", "duplicate_rows", "field_drift", "item_failures",
})


class CoreReadError(GovernanceError):
    """Only a closed reason reaches error and audit serialization."""

    REASONS = frozenset({"authority_unavailable", "invalid_arguments"})

    def __init__(self, reason: str):
        if reason not in self.REASONS:
            reason = "authority_unavailable"
        code = {
            "authority_unavailable": ErrorCode.PROVIDER_UNAVAILABLE,
            "invalid_arguments": ErrorCode.INVALID_REQUEST,
        }[reason]
        super().__init__(code, details={"reason": reason})
        self.reason = reason


def requirements_for(names) -> tuple[str, ...]:
    """The Core requirements of the named reads, in canonical order."""

    needed = {READS[name].requirement for name in names}
    return tuple(requirement for requirement in REQUIREMENT_ORDER if requirement in needed)


def batch_payload(name: str, item: str) -> dict:
    """The exact payload of one batched read; refuses an unknown item."""

    if name != "search_related" or type(item) is not str:
        raise CoreReadError("invalid_arguments")
    read = READS[name]
    if read.argument.fullmatch(item) is None:
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "item_type": "entity", "item_id": item}


def entries_payload(entity_ids) -> dict:
    """One ``get_entries`` chunk; refuses a malformed or oversized chunk."""

    if (type(entity_ids) is not tuple or not 1 <= len(entity_ids) <= GET_ENTRIES_CHUNK
            or not all(type(item) is str and STRICT_ENTITY_ID.fullmatch(item) for item in entity_ids)):
        raise CoreReadError("invalid_arguments")
    return {"type": READS["entity_registry_entries"].command, "entity_ids": list(entity_ids)}


def exposure_payload(entity_id) -> dict:
    """HAMCP-591: one ``get_entries`` read for one entity; refuses a
    malformed entity id."""

    read = READS["entity_exposure_entries"]
    if type(entity_id) is not str or read.argument.fullmatch(entity_id) is None:
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "entity_ids": [entity_id]}


def exposure_entries_payload(entity_ids) -> dict:
    """HAMCP-634: one ``get_entries`` read for up to ``EXPOSURE_CHUNK``
    entities; refuses an empty, oversized, duplicated or malformed chunk."""

    read = READS["entity_exposure_entries"]
    if (type(entity_ids) is not tuple or not 1 <= len(entity_ids) <= EXPOSURE_CHUNK
            or len(set(entity_ids)) != len(entity_ids)
            or not all(type(item) is str and read.argument.fullmatch(item) for item in entity_ids)):
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "entity_ids": list(entity_ids)}


def config_payload(url_path) -> dict:
    """One ``lovelace/config`` read: the default dashboard for ``None``, else
    the listed dashboard at ``url_path``. ``force`` is never sent; a
    malformed ``url_path`` is refused."""

    read = READS["dashboard_config"]
    if url_path is None:
        return {"type": read.command}
    if type(url_path) is not str or read.argument.fullmatch(url_path) is None:
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "url_path": url_path}


# HAMCP-676: the one whole-list read sent with a fixed argument.
_INVENTORY_ARGUMENTS = MappingProxyType({"helper_config_entries": MappingProxyType({"type_filter": ("helper",)})})


def inventory_payload(name: str) -> dict:
    """The payload of one whole-list WebSocket read: the command, and for
    ``helper_config_entries`` its fixed ``type_filter``."""

    read = READS[name]
    fixed = _INVENTORY_ARGUMENTS.get(name, {})
    return {"type": read.command, **{key: list(value) for key, value in fixed.items()}}


def scoped_payload(name: str, scope) -> dict:
    """HAMCP-591: one ``config/category_registry/list`` read for ``scope``;
    refuses another read or a malformed scope."""

    if name != "category_rows" or type(scope) is not str:
        raise CoreReadError("invalid_arguments")
    read = READS[name]
    if read.argument.fullmatch(scope) is None:
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "scope": scope}


def todo_items_payload(entity_id) -> dict:
    """HAMCP-591: one ``todo/item/list`` read for one ``todo.*`` entity;
    refuses any other entity id."""

    read = READS["todo_items"]
    if (type(entity_id) is not str or not entity_id.startswith("todo.")
            or read.argument.fullmatch(entity_id) is None):
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "entity_id": entity_id}


def todo_item_rows_payload(entity_id) -> dict:
    """HAMCP-645: one ``todo/item/list`` read for one ``todo.*`` entity,
    whose whole item list ``get_todo_items`` pages; refuses any other
    entity id."""

    read = READS["todo_item_rows"]
    if (type(entity_id) is not str or not entity_id.startswith("todo.")
            or read.argument.fullmatch(entity_id) is None):
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "entity_id": entity_id}


def config_entry_subentries_payload(entry_id) -> dict:
    """HAMCP-601: one ``config_entries/subentries/list`` read for one config
    entry; refuses an entry id outside the entry id grammar."""

    read = READS["config_entry_subentries"]
    if type(entry_id) is not str or read.argument.fullmatch(entry_id) is None:
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "entry_id": entry_id}


def scene_config_argument(config_id) -> str:
    """HAMCP-645: the scene configuration id, or a refusal."""

    read = READS["scene_config"]
    if type(config_id) is not str or read.argument.fullmatch(config_id) is None:
        raise CoreReadError("invalid_arguments")
    return config_id


def zwave_node_status_payload(device_id) -> dict:
    """HAMCP-601: one ``zwave_js/node_status`` read for one device registry
    id; refuses any other value."""

    read = READS["zwave_node_status"]
    if type(device_id) is not str or read.argument.fullmatch(device_id) is None:
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "device_id": device_id}


def zwave_network_status_payload(entry_id) -> dict:
    """HAMCP-675: one ``zwave_js/network_status`` read for one config entry
    id; refuses any other value."""

    read = READS["zwave_network_status"]
    if type(entry_id) is not str or read.argument.fullmatch(entry_id) is None:
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "entry_id": entry_id}


def matter_node_diagnostics_payload(device_id) -> dict:
    """HAMCP-601 (D32): one ``matter/node_diagnostics`` read for one device
    registry id; refuses any other value."""

    read = READS["matter_node_diagnostics"]
    if type(device_id) is not str or read.argument.fullmatch(device_id) is None:
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "device_id": device_id}


def service_translations_payload(language) -> dict:
    """HAMCP-601: one ``frontend/get_translations`` read of the ``services``
    category in one language; refuses any other language value. No
    ``integration`` filter and no ``config_flow``."""

    read = READS["service_translations"]
    if type(language) is not str or read.argument.fullmatch(language) is None:
        raise CoreReadError("invalid_arguments")
    return {"type": read.command, "language": language, "category": "services"}


def calendar_events_arguments(entity_id, start, end) -> tuple[str, str, str]:
    """HAMCP-645: the calendar entity id and the window bounds of one
    ``calendar_events`` read, or a refusal (not a ``calendar.*`` id, a bound
    that is not a date-time with an offset, or an end that is not after the
    start)."""

    read = READS["calendar_events"]
    if (type(entity_id) is not str or read.argument.fullmatch(entity_id) is None
            or type(start) is not str or CALENDAR_BOUND.fullmatch(start) is None
            or type(end) is not str or CALENDAR_BOUND.fullmatch(end) is None):
        raise CoreReadError("invalid_arguments")
    if calendar_bound_time(start) is None or calendar_bound_time(end) is None \
            or not calendar_bound_time(start) < calendar_bound_time(end):
        raise CoreReadError("invalid_arguments")
    return entity_id, start, end


def calendar_bound_time(value: str):
    """A window bound as an aware ``datetime``, or ``None`` when it is not a
    real instant (month 13, hour 25)."""

    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
