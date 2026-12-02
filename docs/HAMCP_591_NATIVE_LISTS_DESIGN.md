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
shared sanitizer and is capped at 1024 characters (as `helper_settings/contracts.py` `MAX_TEXT`).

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

Member lists are capped (proposed 200 per row); a capped list sets `entity_ids_truncated: true` and the read is
`partial` with `member_list_truncated`.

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
