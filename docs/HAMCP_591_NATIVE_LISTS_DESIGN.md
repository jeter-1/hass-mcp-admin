# HAMCP-591 PR 1: native registry and state lists (labels, categories, groups, scenes)

Status: design for release 2.14.0, Class B native reads (parent HAMCP-591; the scene list is HAMCP-445).
Josh approved the 2.14.0 decision sheet as recommended (2026-12-02; record
`architect-outbox/release-2140-named-oks.md`), which names the protected files of section 7. A later named OK
("Q-A yes", 2026-12-02) adds `search/core_contracts.py` and `search/core_reads.py`, additive only.

Sources: Home Assistant Core 2026.11.3 source (tag), ha-mcp 9.2.0 source, and this repository at release/2.14.0
a1d317cb. No live Home Assistant was used.

## 1. Purpose

Four native, read-only tools, each over fixed Core reads with one closed projection. Each replaces a
delegated ha-mcp read:

| Native tool | Replaces (delegated) | Core read(s) |
|---|---|---|
| `list_labels` | `ha_config_get_label` | `config/label_registry/list` (WebSocket) |
| `list_categories` | `ha_config_get_category` | `config/category_registry/list` with `scope` (WebSocket) |
| `list_groups` | `ha_config_list_groups` | `GET /api/states`, `group.*` rows |
| `list_scenes` | `ha_config_get_scene` list mode (HAMCP-445; its list keys are not admitted today, section 6) | `GET /api/states`, `scene.*` rows; `config/entity_registry/list` for platform |

No write, service call, reload or subscription is reachable. No body is read (scene bodies stay out: S1 = b+,
docs/HAMCP_481_NATIVE_SEARCH_DESIGN.md section 10.4).

## 2. Core facts (2026.11.3)

- `config/label_registry/list`: no admin check. Rows from `_entry_dict`
  (components/config/label_registry.py:156): `color`, `created_at`, `description`, `icon`, `label_id`, `name`,
  `modified_at`. Already a row (`label_registry`) in `search/core_contracts.py`, attested by
  `core.non_device_registry_read`.
- `config/category_registry/list`: `scope` required, no admin check. Rows from `_entry_dict`
  (components/config/category_registry.py:129): `category_id`, `created_at`, `icon`, `modified_at`, `name`.
  Attested only in the write profile `core.entity_registry_metadata_operation`; this read relies on
  `core.basic_websocket_read` (transport authority only), like the delegated twin today.
- `GET /api/states`: attested by `core.basic_rest_read` (`rest_states_list`).
  - Group attributes (components/group/entity.py:290): `entity_id` (members), `order`, `auto` (service-created
    groups only), plus `friendly_name`, `icon`.
  - Scene attributes (components/homeassistant/scene.py:375): `entity_id` (members), `id` (the unique id, set for
    UI-stored scenes), plus `friendly_name`, `icon`. A scene's state is its last activation time.

## 3. Projections (closed)

Every output key is named below. Every other Core key is dropped, never passed through. Text goes through the
shared sanitizer and is capped at 1024 characters (as `helper_settings/contracts.py` `MAX_TEXT`); label and category text is capped at 8192 (`MAX_REGISTRY_TEXT`, HAMCP-601: ha-mcp does not shorten it; a cut is `truncated_text`).

- Label row: `label_id`, `name`, `color`, `icon`, `description`, `created_at`, `modified_at`,
  `invalid_fields`.
  `description` is user-written text; the twin returns it today (kept for parity).
- Category row: `category_id`, `name`, `icon`, `created_at`, `modified_at`, `invalid_fields`, plus the
  requested `scope`.
- Group row: `entity_id`, `object_id`, `friendly_name`, `icon`, `state`, `member_count`, `entity_ids`
  (members, bounded), `entity_ids_truncated`, `order`, `auto` (false when absent, as the twin),
  `last_changed`, `last_updated`, `last_reported`, `context` (`id`, `parent_id`, `user_id`; kept, sheet B2)
  and `invalid_fields`.
- Scene row: `entity_id`, `name` (friendly_name), `icon`, `scene_id` (the `id` attribute, null when absent),
  `platform` and `platform_status` (`resolved`, `not_registered` when a complete registry has no row,
  `unresolved` when the registry is unreadable, dropped rows or drifted), `member_count`, `entity_ids`
  (members, bounded), `entity_ids_truncated`, `invalid_fields`. Withheld: `state` (last activation time),
  `context` and every other attribute. An absent optional attribute is null, not drift (an integration
  scene has no `id` or `entity_id`).

Member lists are capped (1000 per row, raised from 200 by HAMCP-601: ha-mcp keeps every member); a capped list sets `entity_ids_truncated: true` and the read is
`partial` with `member_list_truncated`. A row that cannot fit one reply even so (text or members) is
cut to a disclosed prefix by `service._fit_row` (the longest common member count, then the longest common text
length, never the identity) instead of being named in `omitted_ids`; text cuts count as `truncated_text`.

## 4. Inputs, bounds and paging

- All four use the PC-1 continuation contract (`paging.py`, HAMCP-425): `limit` (1-200, default 100, as
  `helper_settings/contracts.py`) and a
  signed `cursor`; `has_more` and `next_cursor`. A changed membership or order refuses the cursor
  (`STALE_CURSOR` `list_continuity_broken`).
- Sort keys: every list sorts by its sanitized identity (`entity_id`, `label_id`, `category_id`), as
  `get_helper_settings` does. A name sort would let a renamed row move a page boundary without changing the
  set digest.
- Filters: `list_labels(label_id?)`, `list_categories(scope, category_id?)`; `list_groups` and
  `list_scenes` have none. Each filter is a closed pattern (`native_reads/contracts.py`): `scope`
  `[a-z_]{1,32}` (`search/core_contracts.py` `CATEGORY_SCOPE`, which the Core read itself rechecks; the
  frontend uses `automation`, `script`, `scene`, `helpers`), `label_id` `[a-z0-9_]{1,255}` (Core `slugify`
  output) and `category_id` `[0-9A-Za-z]{1,64}` (a ULID). An optional filter may be null. A value outside its
  pattern refuses the call as `invalid_arguments` before any read, without reflecting it. A stored id outside
  the pattern is still listed, only not selectable by filter. The cursor is bound to the filters.
- Core rows are bounded by the existing MAX_ITEMS (20,000) per read; beyond it the read is `unavailable`
  (`inventory_bound_exceeded`), never a silently cut list.
- Result vocabulary: `complete`, `partial`, `unavailable` with the closed reasons of `search/core_contracts.py`.
  A non-list reply refuses that read as `unavailable` `invalid_response`. A row without its id key is
  dropped (`malformed_rows`); a later row repeating an id is dropped (`duplicate_rows`, first kept); a field of
  the wrong type is null and named in the row's `invalid_fields` (`field_drift`). Nothing is guessed. When the
  primary read (states, or the registry for labels and categories) is unavailable, the tool refuses
  (`sources_unavailable`) instead of returning an empty `complete`.

## 5. Admission

No new signed profile. Each tool declares its Core requirement in
`ha_core_readmission/routes.py` `STATIC_TOOL_CORE_REQUIREMENTS`:

- `list_labels`: `core.non_device_registry_read`
- `list_categories`: `core.basic_websocket_read`
- `list_groups`: `core.basic_rest_read`
- `list_scenes`: `core.basic_rest_read`, `core.non_device_registry_read`

## 6. Parity with the delegated twins

Field parity is checked against the twins' admitted keys (`providers/upstream_reads_9_2_keys.py` ROWS):

- Label: color, count, created_at, description, icon, label_id, labels, modified_at, name (+ message,
  success, label: envelope). Expected full.
- Category: categories, category_id, count, created_at, icon, modified_at, name, scope. Expected full.
- Groups: auto, context (id, parent_id, user_id), entity_id, entity_ids, friendly_name, icon, last_changed,
  last_reported, last_updated, object_id, order, state (+ count, message, success and offset paging). Full if
  C2 = keep.
- Scenes: the twin's admitted keys are its single-scene body read only (action, category, config, config_hash,
  scene_id, success, warnings); its list-mode keys are not admitted, so no list reaches a client today. Native
  adds the list; the body keys stay out (S1 = b+).

Retirement is not part of this PR. Sheet B8: one A4 PR retires the twins at full parity; this builder's set
is `ha_config_get_label`, `ha_config_get_category` and `ha_config_list_groups`. `ha_config_list_helpers`
stays. The scene twin keeps its single-scene body read.

## 7. Files

PROTECTED (under `hass_mcp_engineering_beta/ha_mcp_engineering/`), approved by name (sheet A2):
- `native_reads/__init__.py`, `native_reads/contracts.py`, `native_reads/projections.py`,
  `native_reads/service.py` (new)
- `tools/native_reads.py` (new), `tools/registry.py`
- `capabilities.py`, `providers/routing.py`, `ha_core_readmission/routes.py` (one Core-requirement line per
  tool), `routing.py` (cursor-audit entries only)
  - Every tool reuses the `configuration_definitions` provider capability (as `get_helper_settings`), so the
    provider models are unchanged. One gate, `providers/routing.py` `native_list_policy_allows_read(tool)`,
    serves all four and refuses any tool outside `NATIVE_LIST_TOOLS`.
- Q-A, additive only: `search/core_contracts.py` and `search/core_reads.py`: three rows native search never
  declares, `label_rows` (`config/label_registry/list`) and `state_rows` (`GET /api/states`), both kept whole,
  and `category_rows` (`config/category_registry/list`, a `scoped_rows` read sent only through
  `scoped_payload` and `CoreReadSession.scoped_inventory`, which recheck the scope pattern). Existing rows and authority checks are unchanged;
  a test pins native search output. `list_scenes` needs neither file.

Not protected: tests, `TOOL_AUDIT.md`, `docs/SECURITY.md`,
`docs/READ_COVERAGE_MATRIX.md`, `docs/read_coverage_matrix.json`, this note.

## 8. Tests (class tests first, then mutants)

Synthetic fixtures shaped from the Core 2026.11.3 rows above. For every tool:
- unknown Core keys dropped, never returned (a synthetic needle string must not appear);
- wrong reply shape refuses as `unavailable`, never as an empty `complete`;
- bounds: member cap, MAX_ITEMS, response budget, cursor continuity;
- the only Core commands sent are the declared ones (no write or subscription reachable);
- Core requirement declared and the tool registered (tool-count pins);
- parity: each twin admitted key maps to a native field or a named exclusion.
Then one mutant per guard, each with a baseline pass first.

## 9. Not checked

- Live reply shapes (no live Home Assistant).
- Category scopes beyond the frontend's four.

## 10. PR 2: helper list (`list_helpers`)

Twin: `ha_config_list_helpers`, which stays (named-OKs record beside Q-A, 2026-12-02, B8: "ha_config_list_helpers stays (person/list
never-sent; flow helpers via ha_mcp_tools)"). The native tool lists the UI (storage) helper types only.

### 10.1 Core facts (2026.11.3)

- `<type>/list` for `input_boolean`, `input_number`, `input_select`, `input_text`, `input_datetime`,
  `input_button`, `timer` and `counter` are already rows in `search/core_contracts.py` (`get_helper_settings`).
- `schedule/list`, `zone/list` and `tag/list` are the same collection command
  (`helpers/collection.py` 564-598, `StorageCollectionWebsocket.async_setup`); none of the three passes
  `admin_only`, so the list needs no admin (schedule/__init__.py 86-92, zone/__init__.py 386-388,
  tag/__init__.py 248-250). Each row carries `id`; schedule and zone carry `name`. A tag row carries `name` only
  when the tag has an entity: `TagDictStorageCollectionWebsocket.ws_list_item` (tag/__init__.py 214-232) adds the
  entity registry name to a copy of the stored row.
- `person/list` is never sent (its reply carries user ids and device trackers; B1, no personal fields).

### 10.2 Reads (Q-A, additive)

Three new rows, `schedule_list`, `zone_list` and `tag_list` (`basic_websocket`, not attested, identity `id`),
kept whole (`WHOLE_ROWS`); `ROW_FIELDS` checks `name` (string) for schedule and zone and nothing for tag.
`HELPER_LIST_DOMAINS` is the settings domains plus these three. Native search and `get_helper_settings` never
declare them (pinned in `tests/test_hamcp519_helper_settings.py`); native search output is unchanged (the
existing pins in `tests/test_hamcp481_*` and `tests/test_hamcp501_w6b_component_parity.py` pass).

### 10.3 Projection

`list_helpers(helper_type, limit?, cursor?)`; `helper_type` is required and closed to the 11 types above (a
value outside refuses as `invalid_arguments` before any read). Reads: the type's `<type>/list`, then
`config/entity_registry/list`. Row: `id`, `helper_type`, `entity_id`, `name`, `original_name` (the stored name, set only when `resolved`),
`entity_status`, `invalid_fields`. Every stored setting is withheld.

Entity resolution: a registry row claims a helper when its `platform` equals the type and its `unique_id`
equals the stored id. Exactly one claim, with no registry row of drifted platform for the same unique id, is
`resolved`; the name is the registry `name`, else `original_name`, else the stored name. Two claims, or a claim
beside a row whose platform or unique id has drifted, is `unresolved` with `entity_id` in `invalid_fields`
(never a guess). No claim is `not_registered` only when the registry read dropped no rows; otherwise
`unresolved`. An unreadable registry leaves every helper `unresolved` with its stored name and makes the result
partial (`entity_registry_unavailable`). An unreadable helper collection refuses the call
(`sources_unavailable`), before the registry is read.

Admission: `core.basic_websocket_read` and `core.non_device_registry_read`
(`ha_core_readmission/routes.py`). Policy `helper_list_read_v1`, capability `configuration_definitions`.

### 10.4 Parity

The twin's admitted keys (`providers/upstream_reads_9_2_keys.py`) for the storage types: id, entity_id, name,
original_name, helper_type. Native returns each. The twin's `person` rows and config-flow helpers (template, group,
utility_meter and others) are outside this tool; that gap is why the twin stays.

### 10.5 Not checked

- Live reply shapes (no live Home Assistant).
- `schedule/list`, `zone/list` and `tag/list` shapes on Core releases other than 2026.11.3.

## 11. PR 3: dashboard resources (`list_dashboard_resources`) and assistant exposure (`get_assistant_exposure`)

Twins: `ha_config_list_dashboard_resources` and `ha_get_entity_exposure`, which stay (named-OKs record, B8: "keep
the rest until their gaps close in 2.15").

### 11.1 Core facts (2026.11.3)

- `lovelace/resources` and `lovelace/info` are registered in both resource modes without an admin check
  (`components/lovelace/__init__.py` 137-165, `resources.py` 160-184, `websocket.py` 92-127).
  `lovelace/resources` replies `[]` in safe mode, else the resource dicts: a storage resource has `id`, `type`
  and `url`; a YAML resource has `type` and `url` and no `id` (`const.py` 36-41). `lovelace/info` replies
  `{"resource_mode": "storage" | "yaml"}`.
- An entity's exposure is stored in its registry entry's `options` under each assistant
  (`components/homeassistant/exposed_entities.py`: `KNOWN_ASSISTANTS` 25, `async_get_entity_settings`
  227-245). `config/entity_registry/get_entries` returns the entry with `options`
  (`helpers/entity_registry.py` 420). An entity without a registry entry keeps its settings in the exposed
  entities store, which this tool does not read.
- `homeassistant/expose_entity/list` is never sent (sheet B3: "per-entity reads only now").

### 11.2 Reads (Q-A, additive)

Three new rows: `dashboard_resources` (`lovelace/resources`, shape `listed`, identity `id`, optional),
`dashboard_resource_mode` (`lovelace/info`, shape `info`) and `entity_exposure_entries`
(`config/entity_registry/get_entries`, shape `exposure_entries`, argument `STRICT_ENTITY_ID`), all
`basic_websocket`, not attested. New session methods `listed`, `info` and `exposure_entry`. A `listed` row that
is not a mapping is dropped and leaves `None` in its place, so positions never shift; all rows malformed is
unavailable. `exposure_entry` keeps only each known assistant's `should_expose` (`EXPOSURE_ASSISTANTS`, bound
by a test to `security_metadata.KNOWN_ASSISTANTS`). Native search never declares the rows; native search output
is unchanged (existing pins in `tests/test_hamcp481_*` and `tests/test_hamcp501_w6b_component_parity.py`
pass, and a new test pins that native search and `get_helper_settings` never declare them).

### 11.3 Projections

`list_dashboard_resources(limit?, cursor?)`: `resource_mode` (null and partial `resource_mode_unavailable`
when `lovelace/info` is unreadable or drifted), then rows of `resource_id`, `id_kind` (`stored` or
`position`), `type` (js, css, module or html; another value is null in `invalid_fields`), `url`,
`url_withheld` and `invalid_fields`. A resource without an id is named `position-NNNNN` (its 1-based position
in Core's reply) only when the mode reads `yaml`; otherwise it is dropped as malformed. URLs: the query string
(B2), the fragment and the user information are removed after browser normalization; nothing is decoded.
Pages of 1-200 (default 100) by `resource_id`, PC-1 cursor. An unreadable resource list refuses
(`sources_unavailable`) before the mode is read.

`get_assistant_exposure(entity_id)`: one reply, no paging. `entity_status` `registered` or `not_registered`;
`exposed_to` maps `cloud.alexa`, `cloud.google_assistant` and `conversation` to the stored bool, or null when
nothing is stored; `is_exposed_anywhere` true when any value is true, false when all are false, else null;
`invalid_fields` names a stored value that is not a bool. `not_registered` is partial
(`not_in_entity_registry`), never "not exposed".

Admission: both `core.basic_websocket_read` only (`ha_core_readmission/routes.py`), as the existing
`entity_registry_entries` row. Policies `dashboard_resource_list_read_v1` and `assistant_exposure_read_v1`,
capability `configuration_definitions`.

### 11.4 Parity and gaps

Against the twins' admitted keys (`providers/upstream_reads_9_2_keys.py` rows 7 and 15):

- Resources: native returns `resource_mode`, each resource's id, `type` and `url`, and pages. The twin's `url`
  keeps the query (B2 withholds it by decision), and it adds `by_type`, `inline_count` and inline-content
  truncation notes, which native does not. The twin stays.
- Exposure: native returns `exposed_to` and `is_exposed_anywhere` for one entity. The twin also returns
  `has_custom_settings`, `friendly_name`, `state`, `area`, `floor` and `labels`, answers for an entity outside
  the registry, and lists many entities (`exposed_entities`, from `expose_entity/list`, not sent under B3).
  The twin stays.

### 11.5 Disclosed choices (beyond the sheet's words)

- Fragment and user information are withheld as well as the query (B2 names the query).
- YAML resources get positional ids; a dropped row never renumbers the rest.
- Exposure null means nothing is stored, not "not exposed"; Core's default rules then apply.

### 11.6 Not checked

- Live reply shapes (no live Home Assistant).
- The lovelace and `get_entries` shapes on Core releases other than 2026.11.3.
- Exposure of entities outside the registry (that store is not read).

## 12. PR 4: zones (`list_zones`) and to-do lists (`list_todo_lists`)

Twins: `ha_get_zone` and `ha_get_todo`, which stay (sheet B1: "keep ha_get_zone, ha_get_todo, ha_get_overview
until 2.15"; B8).

### 12.1 Core facts (2026.11.3)

- Every zone is a `zone.*` entity whose state attributes are `latitude`, `longitude`, `radius`, `passive`,
  `persons`, `device_trackers` and `editable` (`components/zone/__init__.py` `_generate_attrs` 562-573), plus
  `friendly_name` and `icon`. A stored zone's entity has its stored id as `unique_id` (465) and is registered on
  the `zone` platform; a YAML zone has no id and `zone.home` is built from the core configuration (396-399), so
  neither is a stored zone. `zone.home`'s name is the home's location name.
- A to-do list is a `todo.*` entity. `todo/item/list` (`components/todo/__init__.py` 140-170, no admin check)
  takes one `entity_id` and replies `{"items": [...]}`; an unknown entity is a `not_found` error. Item status
  is `needs_action` or `completed` (`todo/const.py` 47-54) or absent.

### 12.2 Reads (Q-A, additive)

`list_zones` adds no Core row: it reads `states` and `entity_registry`, as native search does. `list_todo_lists`
adds one row, `todo_items` (`todo/item/list`, shape `todo_items`, argument `STRICT_ENTITY_ID`,
`basic_websocket`, not attested), sent only through `todo_items_payload`, which refuses an entity id outside
`todo.`. The session method `todo_item_counts` reads at most `TODO_LISTS_PER_READ` (200, one page's limit)
lists, one sequential command each (the batch allowlist in `clients/websocket.py` is unchanged), after the
cursor is checked, so only the page's lists are read. `project_todo_items` keeps only counts (`total`,
`needs_action`, `completed`, `no_status`, `unrecognized`); no item's text, uid, due date or description
leaves `core_reads`. One list failing makes the read partial (`item_failures`); all failing makes it
unavailable. Native search never declares the row; native search output is unchanged (existing `hamcp481`
and `hamcp501` pins pass).

### 12.3 Projections

`list_zones(limit?, cursor?)`: rows of `entity_id`, `zone_id`, `source`, `name`, `icon`, `radius`,
`passive`, `editable`, `person_count`, `device_tracker_count` and `invalid_fields`. `source` is
`storage` (with `zone_id`, the registry `unique_id`) for a `zone`-platform entry, `not_stored` for an entity
that is unregistered or another platform's, and null when the registry cannot say (partial
`entity_registry_unavailable`). (2.14 design; HAMCP-599 in 2.15 returns latitude, longitude and the person and
tracker ids with `personal_data` and a member cap (200 then, 1,000 since HAMCP-601), see `docs/SECURITY.md`.) The state is never
read; `zone.home`'s name is returned like every other zone's (Q-F). Admission: `core.basic_rest_read` and
`core.non_device_registry_read`.

`list_todo_lists(limit?, cursor?)`: rows of `entity_id`, `name`, `icon`, `supported_features`, `item_counts`
and `invalid_fields`. The state (the open item count) is not read. A list whose item read fails has
`item_counts` null and the result is partial (`item_counts_unavailable`); an item status Core does not define
is counted as `unrecognized` and makes the result partial (`unrecognized_item_status`, which takes the place
of `field_drift` for that list). Admission: `core.basic_rest_read` and `core.basic_websocket_read`.

Both page 1-200 (default 100) by `entity_id` with the PC-1 cursor; a changed set refuses the cursor. Policies
`zone_list_read_v1` and `todo_list_read_v1`, capability `configuration_definitions`.

### 12.4 Parity and gaps

Every key the twins admit (`providers/upstream_reads_9_2_keys.py` `ha_get_zone` and `ha_get_todo`) maps to a
native field, a reply key or a named exclusion (`tests/test_hamcp591_native_zones_todo.py` `ParityTests`).
Excluded by decision: zone `latitude` and `longitude` and member ids (C3), and to-do item text, uids and the
item filter (C4). Parity therefore fails by decision and both twins stay.
[2.15, HAMCP-599, D19: superseded for zone coordinates and member ids and for the to-do item `summary`,
`status`, `due` and `description`, which are now returned; the item `uid` and the item filter stay excluded.]

### 12.5 Disclosed choices (beyond the sheet's words)

- `zone.home`'s name: the design proposed withholding it as the home's location name (B1 withholds the
  overview location); Josh decided Q-F ("QF 2"): it is returned like every other zone's name, with no
  `name_withheld` field. Coordinates and member ids stay withheld (B1, C3).
  [2.15, HAMCP-599: coordinates and member ids are now returned.]
- The tool is named `list_todo_lists`, not a to-do items tool, because it returns lists, not items.
- `source` vocabulary `storage`, `not_stored` or null; the twin's YAML/home split is not reproduced.
- Up to 200 sequential `todo/item/list` reads per page, made only for the page's window.
- The record's `item_failures` is reported to the caller as rows' `item_counts_unavailable`.

### 12.6 Not checked

- Live reply shapes (no live Home Assistant).
- Zone and to-do shapes on Core releases other than 2026.11.3.
- Time taken by 200 sequential item reads against a real Core.

## 13. PR 5: system health (`get_system_health`)

Twin: `ha_get_system_health`, which stays (sheet B8: the twins stay). Sheet B4/C6: "bounded subscription in the
WebSocket client, with a security section (ha_get_system_health stays either way)".

### 13.1 Core facts (2026.11.3)

- `system_health/info` (`components/system_health/__init__.py` `handle_info`, no admin check) is a
  subscription: a `result`, then an `initial` event holding each registered domain's `info` (and an optional
  `manage_url`), one `update` event per value that was pending (`success` with `data`, or not with `error`),
  then `finish`. Each pending value has its own 5 s timeout in Core. A domain whose info callback failed or timed
  out has `info` `{"error": {...}}`; a typed value is a mapping with a `type` (`pending`, `failed` or `date`).
- Core ends the subscription when the connection closes. Core coalesces messages only after a client sends
  `supported_features` (`websocket_api/http.py`), which this client never does, so each message is its own
  frame.
- The `cloud` and `hassio` callbacks check that the cloud and version servers can be reached
  (`system_health.async_check_can_reach_url`), so reading system health makes Core send those requests. The
  twin does the same; the native tool is annotated open world and says so in its description.

### 13.2 Reads (Q-A, additive) and the bounded subscription (B4)

One row, `system_health` (`system_health/info`, shape `subscription`, `basic_websocket`, not attested), which
native search and helper settings never declare. `CoreReadSession.system_health` dispatches it only through
`clients/websocket.py` `read_system_health`, the one subscription in the client:

- one connection with its own session (`trust_env` off, no redirect, no retry, no compression), one `auth`
  frame and one `{"id": 1, "type": "system_health/info"}` command; no unsubscribe or other command is sent;
- caps: 10 s in all (`SYSTEM_HEALTH_SECONDS`; a caller may only lower it), 256 frames counting the two auth
  frames (`SYSTEM_HEALTH_FRAMES`), 4 KiB per auth frame, 256 KiB per frame (`SYSTEM_HEALTH_FRAME_BYTES`,
  checked before decoding, with aiohttp's own `max_msg_size` one byte above) and 1 MiB in all
  (`SYSTEM_HEALTH_BYTES`);
- it stops at `finish`, at the deadline or at the first frame past a cap, and every exit closes the
  connection (`async with`); Core then ends the subscription;
- every frame must be a JSON text object with no duplicate key or non-finite number; the result must be `id`
  1 with a boolean `success`; every later frame must be exactly `{id: 1, type: "event", event: {...}}`, the
  first event `initial` and the rest `update` until `finish`. Anything else, a binary frame, a close or an
  oversize frame is `HA_API_ERROR` with no Core text reflected;
- the request's Core dispatch authority is checked before connecting, after authentication (no command frame
  is written without it) and before the result is returned;
- the deadline before `initial` is `HA_TIMEOUT`; after it, what arrived is returned with `finished` false.

`project_system_health` (in `search/core_reads.py`) keeps only the `SYSTEM_HEALTH_KEYS` values of `homeassistant`,
`hassio` and `cloud` (the twin's `_PLATFORM_KEYS`, test-bound), resolves pending values from the updates, reduces
each typed value to `pending`, `failed` or `ok`, and keeps the other domains' names only. A domain name outside
`SYSTEM_HEALTH_DOMAIN` is dropped (`malformed_rows`); any other unexpected shape is `field_drift`. No URL, date,
error text or `manage_url` leaves `core_reads`. Native search output is unchanged (`hamcp481` and `hamcp501`
pins and `test_hamcp591_search_unchanged` pass).

### 13.3 Projection

`get_system_health()` takes no argument and is one reply, not a paged list: `schema` `system-health-v1`,
`completeness`, `partial_reasons`, `redaction`, `sources`, `stream` (`finished` or `unfinished`), `platform`
(the twin's `platform` shape: the three domains' kept values, `other_domains` (first 64, the twin's
`CAPS["other_domains"]`), `other_domains_total_count` and `other_domains_truncated`), `domain_status` (`ok`,
`failed` or `invalid` per kept domain) and `invalid_fields`. Partial reasons: `stream_unfinished`,
`values_pending`, `domain_failed`, `field_drift`, `malformed_domains`, `other_domains_truncated`,
`redacted_by_policy` and `truncated_text`. Admission: `core.basic_websocket_read`. Policy
`system_health_read_v1`, capability `configuration_definitions`. Annotations: read-only, idempotent, open
world. Since HAMCP-747 (2.18) the policy is `system_health_read_v2` and `include_radios=true` adds an opt-in
`radios` section ([`HAMCP_747_RADIO_HEALTH.md`](HAMCP_747_RADIO_HEALTH.md)); the reply above is unchanged
without it.

### 13.4 Parity and gaps

With every value resolved, the native `platform` equals the twin's `_project_platform` output for the same
Core event (`tests/test_hamcp591_native_system_health.py` `TwinParityTests`: default, typed, many other
domains, a failed domain, only other domains). The twin's `sections` (`repairs`, `zha_network`,
`zwave_network`, `thread_network`, `matter_network`, `dead_entities`, `themes`) and `baseline_available` have no
native counterpart, so parity is platform-only and the twin stays (B8).

### 13.5 Disclosed choices (beyond the sheet's words)

- The client closes the connection instead of sending `unsubscribe_events`; Core ends the subscription on
  close, and no second command is sent.
- A value still pending at the deadline is returned as `pending` with `stream` `unfinished`, not refused.
- `domain_status` and `invalid_fields` are native additions; the twin's `platform` shape is otherwise kept.
- A scalar string `"pending"` is indistinguishable from the typed pending value once reduced; the twin has the
  same reduction.

### 13.6 Not checked

- Live reply shapes and timing (no live Home Assistant).
- The `system_health/info` shape on Core releases other than 2026.11.3.
- How long a real Core's values take. Core 2026.11.3 runs two phases one after the other: it gathers the
  info callbacks (each capped at about 5 s), then waits for the pending reachability checks (each up to
  5 s more). The client's 10 s cap also covers connect and auth, so a slow Core can use up the cap; the
  read then returns a timeout or an unfinished stream with values still pending.

## 14. PR 6: overview (`get_overview`)

Twin: `ha_get_overview`, which stays (sheet B1: "keep ha_get_zone, ha_get_todo, ha_get_overview until 2.15";
B8). The overview is a composite: one reply over the reads below, in the twin's default (`minimal`) shape
where a field is kept.

### 14.1 Core facts (2026.11.3)

- `get_config` (`components/websocket_api/commands.py` 706-716, no admin check) replies with
  `core_config.py` `as_dict` (687-723): `version`, `state`, `language`, `safe_mode`, `recovery_mode` and
  `components`, and also `location_name`, `time_zone`, `latitude`, `longitude`, `elevation`, `radius`,
  `country`, `currency`, `unit_system`, `internal_url`, `external_url` (dropped for a local-only user),
  `allowlist_external_dirs`, `allowlist_external_urls`, `whitelist_external_dirs`, `config_dir`,
  `config_source`, `debug` and `logging`.
- `repairs/list_issues` (`components/repairs/websocket_api.py` 88-117, no admin check) replies
  `{"issues": [...]}` with the active, not hidden issues only. Each issue has `breaks_in_ha_version`,
  `created` (a datetime, sent as an ISO string), `dismissed_version`, `ignored` (`dismissed_version` is set),
  `domain`, `is_fixable` (`bool | None`), `issue_domain`, `issue_id`, `learn_more_url`, `severity`
  (`critical`, `error` or `warning`, or null; `helpers/issue_registry.py` 50-77), `translation_key` and
  `translation_placeholders`. An issue is identified by its `(domain, issue_id)` pair.
- An entity's area is its registry `area_id`, else its device's area, else the device's main-device
  parent's area (the twin's `effective_entity_area_id`; Engineering's copy is `search/entities.py`
  `effective_entity_area_id`, used here by import only).

### 14.2 Reads (Q-A, additive)

Two rows, which native search never declares:

- `core_config` (`get_config`, shape `info`, `basic_websocket`, not attested). `ROW_FIELDS` keeps `version`
  only; every other key, `components` and `state` included, is dropped inside `core_reads` (`_reduced`), so
  no location, coordinate, URL, allowlist or path leaves it. A missing or non-string `version` is `INVALID`.
- `repair_issues` (`repairs/list_issues`, shape `issues`, `basic_websocket`, not attested), read by the new
  session method `repair_issues` and projected by `project_repair_issues`: the reply must be a mapping with an
  `issues` list (at most `MAX_ITEMS`); an issue without a usable `domain` and `issue_id` is dropped
  (`malformed_rows`), a second issue with the same pair is dropped (`duplicate_rows`), and each issue is
  reduced to the twin's `_REPAIR_PROJECTION_FIELDS` (`issue_id`, `domain`, `severity`, `translation_key`,
  `ignored`, `dismissed_version`, `is_fixable`, `breaks_in_ha_version`, `created`, `issue_domain`), a field
  of the wrong kind becoming `INVALID` (`field_drift`). `translation_placeholders`, `learn_more_url` and any
  other reply key never leave `core_reads`. One kind, `bool|None` (`OPTIONAL_BOOL`), is added for
  `is_fixable`.

The composite also reads `states`, `area_registry`, `entity_registry` and `device_registry`, unchanged.
Admission: `core.basic_rest_read`, `core.basic_websocket_read`, `core.non_device_registry_read` and
`core.direct_device_registry_read`. Native search output is unchanged (`hamcp481` and `hamcp501` pins and
`test_hamcp591_search_unchanged` pass).

### 14.3 Projection

`get_overview()` takes no argument and is one reply, not a paged list: `schema` `overview-v1`,
`completeness`, `partial_reasons`, `redaction`, `sources`, and:

- `system_info`: `{"version": ...}` only; null with `system_info_unavailable` when `get_config` cannot be
  read. A drifted version is null and named `core_config.version`.
- `system_summary`: `total_entities`, `total_domains` (from the states) and `total_areas` (null when the area
  registry cannot be read).
- `domain_stats`: a list of `{domain, count, unavailable_count, unknown_count}` rows, the first 100 domains
  by count, then name (`domains_truncated`; `system_summary.total_domains` keeps the full count).
- `area_analysis`: a list of `{area_id, count}` rows, one per registry area (empty areas included), sorted by
  the sanitized id, the first 100 (`areas_truncated`); `unassigned_entity_count` counts the entities with a
  state whose effective area is none or not a registry area. Both are null with `areas_unavailable` when
  any of the three registries cannot be read. The effective area uses the imported `search/entities.py`
  rules; an `area_id`, `device_id` or `parent_device_id` of the wrong kind counts as absent and is named
  (`entity_registry.area_id`, `entity_registry.device_id`, `device_registry.area_id`,
  `device_registry.parent_device_id`).
- `repair_count`, `dismissed_repair_count` and `repairs` (active issues that are not ignored, in Core's
  order, the first 50, `repairs_truncated`); null with `repairs_unavailable` when the read fails. A field of
  the wrong kind, or a `severity` outside Core's three values, is left out of its issue and named
  `repairs[i].field`, for returned issues only. An issue whose `ignored` drifts is neither listed nor counted
  and is named `repair_issues.ignored`.
- `updates`: `count` and `entity_ids` (sorted, the first 64, `entity_ids_truncated`) of `update.*` entities
  whose state is `on`.
- `withheld`: the 17 fixed names (`OVERVIEW_WITHHELD`) of what this tool does not return: 15 for the twin's
  fields and 2 for Core's repair `learn_more_url` and `translation_placeholders` (14.5).
- `invalid_fields`: the sorted names above; a state of the wrong kind is named `states.state`.

Only `states` is required; an unreadable states read refuses (`sources_unavailable`). A Core read error on a
later read, which means the lease changed, refuses (`authority_unavailable`). Partial reasons:
`malformed_rows`, `duplicate_rows`, `field_drift`, `system_info_unavailable`, `areas_unavailable`,
`repairs_unavailable`, `domains_truncated`, `areas_truncated`, `repairs_truncated`, `updates_truncated`,
`redacted_by_policy` and `truncated_text`. Every string from Core passes the shared sanitizer. A reply over the
response budget refuses (`sources_unavailable`), as the other single-reply tools do. At every cap, with
realistic id lengths, a reply measures 38,671 of 55,904 characters (test-bound below 75 %); only long ids
near the 255-character limit at every cap reach the refusal. Policy
`overview_read_v1`, capability `configuration_definitions`. Annotations: read-only, idempotent, closed world.

### 14.4 Parity and gaps

Every key the twin admits (`providers/upstream_reads_9_2_keys.py` `ha_get_overview`) maps to a native field,
a reply key or a named exclusion (`tests/test_hamcp591_native_overview.py` `ParityTests`). Kept as the twin's
default: `system_info.version`, `system_summary` (less `total_services`),
`domain_stats.count`, `area_analysis` counts (the twin's `{area_id: {count}}` mapping becomes a list of
rows), `repair_count`, `dismissed_repair_count` and the `repairs` fields. Parity fails by decision, so the twin
stays (B1, B8).

### 14.5 Disclosed choices (beyond the sheet's words)

- The sheet approved C8 as recommended: the cautious native overview, "version, counts, repairs,
  update_available only" (the step-1 option), with `ha_get_overview` kept until 2.15. So `system_info` holds
  `version` only; the twin's `state` and `language` are withheld with the location fields, as are Core's
  `components`, `safe_mode` and `recovery_mode`. "update_available" is read as Home
  Assistant's own `update.*` entities that are `on` (`updates`); the twin's `ha_mcp_update` and its
  `update_available` describe the ha-mcp server, not the household, and are not returned.

- [2.15, HAMCP-599, D19: `location_name`, `time_zone` and `language` are now returned in `system_info`; the rest
  of this item still holds.] Withheld by B1 (the overview location): `location_name`, `time_zone`, and the `full` level's `country`,
  `currency`, `unit_system`, `latitude`, `longitude`, `elevation`, `internal_url`, `external_url` and
  `allowlist_external_dirs`. `base_url` is withheld: it is Engineering's own Core URL, not the household's.
- Withheld as free text: the per-domain `states_summary` and every entity's `friendly_name` and `state`
  (the twin's samples). A state is free text for some domains (`sensor`, `input_text`, `text`), and can hold
  an address or a secret, so only the `unavailable` and `unknown` counts are returned; `update` entities
  whose state is `on` are counted and named by entity id.
- Not read: services (`total_services`, the `full` level's service catalogue), notifications (the twin's
  admitted keys do not include them), `ai_insights`, `device_types`, the `domains` filter and entity paging.
- `unavailable_count`, `unknown_count`, `updates`, `unassigned_entity_count` and `invalid_fields` are native
  additions; `dismissed_repair_count` is always present (the twin omits
  it at zero). Ignored issues are never listed (the twin's default); there is no option to include them.

### 14.6 Not checked

- Live reply shapes (no live Home Assistant).
- The `get_config` and `repairs/list_issues` shapes on Core releases other than 2026.11.3.
- Whether a repair's `issue_id` can carry personal text for some integration. It passes the shared sanitizer,
  and an issue whose `domain` or `issue_id` is not a `ROW_ID` (1 to 255 characters, no control character) is
  dropped.
- The ha-mcp visibility filter. ha-mcp 9.2.0 drops the entities in its opt-in hidden set from
  `ha_get_overview` (`smart_search/_overview.py` `load_hidden_set`); the native overview does not read that
  set, so in a house with the filter on, hidden entities are counted and a hidden `update.*` entity that is
  `on` is named (HAMCP-499).

## 15. B8 close: twin parity and the visibility filter

### 15.1 Parity at the release tip

Re-checked on `release/2.14.0` at `87ce9712` (#619 merged): `tests/test_hamcp591_native_registry_lists.py`
57 tests pass, `ParityTests` among them, and `tests/read_coverage_inventory.py --check` returns 0. Every key
`ha_config_get_label`, `ha_config_get_category` and `ha_config_list_groups` admit maps to a native field, a
reply key or a named exclusion (the group twin's `limit`, `offset` and `next_offset`: PC-1 cursor paging).
These three are at full parity for the A4 retirement PR. That PR is B3's, under sheet A4's file scope; this
section changes no route, registration or retirement list.

The other HAMCP-591 twins stay: `ha_config_list_helpers` (named-OKs record), `ha_config_get_scene` (the
single-scene body read), `ha_config_list_dashboard_resources`, `ha_get_entity_exposure`, `ha_get_zone`,
`ha_get_todo` and `ha_get_overview` (until 2.15), and `ha_get_system_health`.

### 15.2 The ha-mcp visibility filter, per tool

ha-mcp 9.2.0's opt-in filter only declutters `ha_search` and `ha_get_overview`. Its opt-in `enforce` mode
also refuses a delegated read whose arguments name a hidden entity exactly (`ENTITY_NOT_FOUND`) or whose
arguments embed or output would name one (`ENTITY_VISIBILITY_ENFORCED`), with these exceptions
(`visibility/enforcement.py`; `enforce` defaults to false in `visibility/model.py`):

- `ha_get_state` omits the hidden parts of a visible entity's JSON and adds a warning (the outbound scrub).
  The scrub applies only to that output: output that cannot carry the warning or still names a hidden
  entity is refused, and an exact hidden id in its arguments is concealed as `ENTITY_NOT_FOUND` before the
  tool runs, as for any other tool;
- `ha_get_skill_guide`, `ha_search_tools` and `ha_dev_*` are never gated (`_UNGATED_TOOLS`,
  `_UNGATED_PREFIX`, checked first in `_active_config`);
- `ha_report_issue` is not gated unless `restrict_report_issue` is set.

No native tool reads the hidden set, as before (HAMCP-499). In a house with the filter on:

| Native tool | What a hidden entity changes |
|---|---|
| `list_scenes` | A hidden scene, or a scene with a hidden member, is listed. |
| `list_labels`, `list_categories` | No entity-id field; an entity id written in a label's name, description or icon, or a category's name or icon, is returned as text (a category has no description field). |
| `list_groups` | A hidden group and hidden member ids are listed. |
| `list_helpers` | A hidden helper's entity id is listed. |
| `list_dashboard_resources` | No entity-id field; an id in a resource URL's path is returned; one only in the query, fragment or user information is stripped with that part. |
| `get_assistant_exposure` | Answers for a hidden entity id; the twin returns `ENTITY_NOT_FOUND` under enforce. |
| `list_zones`, `list_todo_lists` | Hidden `zone.*` and `todo.*` entities are listed. |
| `get_system_health` | No entity id or Core free text; nothing to hide. |
| `get_overview` | Hidden entities are counted; a hidden `update.*` that is `on` is named (14.6). |

Parity in 15.1 is field parity with the filter off. Each tool's section in `docs/SECURITY.md` and
`TOOL_AUDIT.md` carries the same disclosure.

### 15.3 Not checked

- Enforce mode was read from ha-mcp 9.2.0 source (`51e3aac`), not run; which twin outputs it would match
  (it also matches script, scene and automation storage-key aliases) is not tested here.
- Live reply shapes (no live Home Assistant).
