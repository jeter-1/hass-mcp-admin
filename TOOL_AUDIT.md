# HA MCP Engineering Server Tool Audit

Date: 2026-07-10

## Add-on tools (2.19.0 build, HAMCP-809 A2, #782)

**Not enabled in 2.19 (D124b, #796).** 2.19 ships the beta.23 add-on
tools: `create_addon_restart_plan` keeps its beta.23 input schema and
description (no `action`, `acknowledge_version_relation` or `changes`),
and `ha_get_app` is the beta.23 delegated read. The native `ha_get_app`
is not registered, and the new operation values below cannot be planned.
`hassio_role` stays `homeassistant`. This section records the A2 build at
6ae176f1 for 2.20 (HAMCP-860); it is not the 2.19 catalog.

Written against `release/2.19.0` at
6ae176f1 (the merge of #782), with the source paths below under
`hass_mcp_engineering_beta/ha_mcp_engineering/` and line numbers at that
commit. No tool is added, removed or renamed; two tools change their input
schema and description.

- **`create_addon_restart_plan`.** Gains `action`
  (`tools/governance.py:421`: `restart`, the default, `start`, `stop`,
  `update`, `set_addon_options`), `acknowledge_version_relation` (`:422`,
  `AddonVersionAcknowledgement` at `:380`: `installed_version`,
  `latest_version`, `version_relation`, strict strings of 1 to 64
  characters; update only) and `changes` (`:423-426`, 1 to 32
  `AddonOptionsChange` entries at `:392`: `path` of 1 to 8 strict strings
  or integers and a `value`; `set_addon_options` only). The description is
  rewritten (`:428-466`). Response metadata names the operation per action
  (`ADDON_ACTION_OPERATIONS`, `:402`). New persisted operation values:
  `restart_self_addon`, `start_addon`, `stop_addon`, `update_addon`,
  `set_addon_options` (`governance/models.py:37-41`), each classed elevated
  administration, high risk (`governance/policy.py:2012-2053`). Planning is
  Supervisor-only (`ha_core_readmission/routes.py:669`).
- **`ha_get_app`.** Now a native tool (`tools/addons.py:57`), registered in
  place of the delegated read (`tools/registry.py`; retired delegated read
  at `ha_core_readmission/routes.py:334`). Routing
  `ProviderCapability.CONFIGURATION_DEFINITIONS`
  (`providers/routing.py:185`), policy `installed_app_inventory_read_v1`
  (`:523`), writes `none`, fallback `none`; Core-independent
  (`ha_core_readmission/routes.py:660`). Its input schema
  (`tools/addons.py:72`, pinned by `PUBLIC_SCHEMA_SHA256` at `:116`) keeps
  `slug` and `include_stats` from the delegated tool and adds
  `include_options` (`:89`; needs `slug` and offset 0), `offset` (0 to
  1000, `MAX_ADDONS` at `providers/supervisor_addons.py:107`) and `limit`
  (1 to 100, default 50); `additionalProperties` is false. Output keys
  include `installed_version`, `latest_version`, `version_relation`
  (`newer_available`, `equal`, `store_older`, `not_comparable`, `unknown`),
  `data.next_offset`, `data.store_freshness` (`unknown`),
  `data.fields_withheld`, `data.stats_withheld`, and with `include_options`
  `options_shown` and `options_withheld` (state `unset`, `reference` or
  `set`, `providers/addon_options.py:90`). Stats: at most 32 started
  add-ons, at most 4 in flight (`providers/supervisor_addons.py:108-109`).
  Options output shares a 32 KiB budget and names at most 100 withheld
  paths (`providers/addon_options.py:62-64`).

## `get_server_health` fields and audit events from landed items (2.19.0 build, HAMCP-781, HAMCP-801, HAMCP-804, HAMCP-798)

Written against `release/2.19.0` at
0f40078bc66d88ee2a22aeabd7486371dd873a44; source paths are under
`hass_mcp_engineering_beta/ha_mcp_engineering/`, with line numbers at that
commit (none of the files cited here changed at 6ae176f1). These items add,
remove or rename no tool and change no tool description or input schema;
nor does A2 in 2.19 (see the section above). Health keys are added only; output value changes are
in the next section. The full contract is in
[`hass_mcp_engineering_beta/OBSERVABILITY.md`](hass_mcp_engineering_beta/OBSERVABILITY.md).
Fields from items that have not landed are added when they land.

- **`trace_watches` (HAMCP-781, #773).** Full `get_server_health` adds
  `poller_running` and `catch_up_failures` (`trace_snapshots/runtime.py:55-56`,
  surfaced at `tools/compatibility.py:419`). `poller_running: false` while
  watching is configured means the poller ended and watching is stopped
  until restart. The poller logs `trace_watch_catch_up_failed`
  (`trace_snapshots/poller.py:157`) or `trace_watch_wait_failed` (`:192`),
  type name only, and keeps polling.
- **`dependency_analysis.index` (HAMCP-801, HAMCP-804, #778).** Adds
  `withheld_refresh_count`, `last_withheld_refresh` and `bulk_executor`
  (`dependency/index.py:974-978`); the YAML source profile under
  `last_build_profile.global_sources.yaml` adds `options_reads_abandoned`
  (`dependency/yaml_sources.py:754`). When the admitted dashboard reader
  raises, `last_build_profile.global_sources.dashboard.reader` is `failed`
  (`dependency/provider.py:2362`; otherwise `admitted` or `none`,
  `dependency/global_sources.py:773`); the coverage row is still the
  no-reader row (`dependency/provider.py:2361`).
- **`home_assistant_core_authority.recovery` (HAMCP-798, #784).** Adds
  `last_retirement_close_cause` and `last_retirement_at`
  (`ha_core_readmission/runtime.py:2384-2385`).
- **Audit event `core_authority_retired` (HAMCP-798, #784).** One record per
  Core authority retirement, model `ha-core-authority-retirement-audit-v1`
  (`ha_core_readmission/runtime.py:134-135`, built at `:1499-1514`), with a
  closed `close_cause`: `server_closed`, `transport_error`,
  `heartbeat_timeout`, `auth_failed` or `other`. `heartbeat_timeout` does not
  occur with today's watcher. Before 2.19 the name was already the Core
  authority recovery WARNING log event (`ha_core_readmission/runtime.py:1454`),
  not an audit record; in this file it appeared only as a trace-watch skip
  reason (see "Trace watch connection, skips and eviction" below). That skip
  reason is unchanged; the WARNING log event keeps its name, level and
  earlier fields and now also carries `close_cause` (`:1458`).

## Output values from landed integrity coverage items (2.19.0 build, HAMCP-802, HAMCP-430, HAMCP-807, HAMCP-308, HAMCP-764, HAMCP-819, HAMCP-855)

Written against `release/2.19.0` at
0f40078bc66d88ee2a22aeabd7486371dd873a44, with the same paths and line
basis as the section above. These items change no tool, tool description
or input schema. Each entry adds values to a closed output vocabulary, except
`script_read_partial`, which is replaced; a client that rejects an unknown
value must accept the new ones.

- **Dashboard integrity (HAMCP-430, HAMCP-483, #786).**
  `dashboard_integrity_analysis` adds `rule_id` `custom_card_entity` and
  `custom_card_action` (`dashboard_analysis/models.py:27`), `reason`
  `custom_card_unparsed` (`:32`), item key `card_type` (`:42`; `custom:<slug>`
  or `other`, `:73`), header key `saved_configuration` (`:47`; one fixed
  value, `dashboard_analysis/contracts.py:57`, emitted only for the
  unedited `lovelace` default), and `/chips` and `/series` pointer segments
  (`dashboard_analysis/models.py:10-12`). Custom cards are walked by
  `dashboard_analysis/rules.py:440`.
- **Dependency dashboards (#786).** Findings may carry relation
  `dashboard_custom_card_entity` (`dependency/global_sources.py:407`, from
  the rule id) and error counts `dashboard_custom_card_unparsed` (`:629`).
  The dashboard row adds the second warning "Custom cards: references were
  read only from their entity keys, explicit actions and reviewed shapes;
  unparsed parts by card type: …" (`:486`), and "Dashboards read: N of M
  listed" appends "; F not read" when F > 0 (`:737-748`).
- **Scripts (HAMCP-802, HAMCP-806, HAMCP-766, #787).** The script source row
  replaces `script_read_partial` with the closed keys
  `script_include_not_followed`, `script_value_truncated`,
  `script_yaml_package_merge_conflict`, `script_yaml_path_through_list`,
  `script_yaml_section_not_mergeable`, `script_yaml_redacted_fields`,
  `script_yaml_file_not_read` and `script_yaml_read_partial_other`
  (`dependency/yaml_sources.py:120-125`), with the warning "script_yaml_*
  gaps are source-level, not attributed to any script." (`:126`). Dynamic
  references are summarized once per location (`dependency/service.py:47`).
  The integrity script row warns what `items_examined` counts
  (`integrity/provider.py:68`). `get_configuration_definitions` reports
  `definitions_in_packages_not_read` only when packages were not read in
  full (`configuration_definitions/service.py:288`).
- **Scenes (HAMCP-807, HAMCP-765, #790).** The scene row adds the count
  `scene_external_configuration: N` and a note
  (`dependency/global_sources.py:275-277`). The global sources fingerprint
  includes that count, so a dependency cursor from before beta.24 gets
  `invalid_cursor` once (pinned by
  `tests/test_hamcp807_external_scenes.py:247`).
- **Bounded sources (HAMCP-308, #791).** Each `bounded_sources` entry adds
  `bound_cause` (`field`, `kind` `value`, `aggregate` or `sanitized`,
  `constant`, `bound_value`, `observed_bytes`;
  `dependency/bounded_sources.py:274-291`) and `extraction_reason`
  (`:328-329`; an unknown reason is `unclassified`, `:51`). Approval
  material strips both (`governance/helper_dependency.py:1715-1722`), so
  plan hashes are unchanged from 2.18.
- **Incident and handoff (HAMCP-819, HAMCP-855, #792).** New limitation ids
  `dependency_index_scoped_finding_limit_exceeded`
  (`incident/provider.py:360`, `handoff/provider.py:275`),
  `configuration_integrity_scoped_finding_limit_exceeded` and
  `configuration_integrity_dynamic_reference_limit_exceeded`
  (`incident/provider.py:434-439`), at the bounds 500, 200 and 100
  (`incident/provider.py:65-67`) and 200 handoff findings
  (`handoff/provider.py:45`). The handoff dependency row can report
  `dependency_index_item_projection_failed` (`handoff/provider.py:48`).

## Overview fields and opt-in entity rows (2.17.0 build, HAMCP-684)

2.17.0 (plan D2 "nothing lost"; D12 J3 for `search/core_reads.py`) widens
the native `get_overview`; the delegated `ha_get_overview` still stays until
the release's retirement row. It reads nothing new: the same sends under the
same lease row. Added:
- `system_info.state`, Core's run state from `get_config` (for example
  `RUNNING`); unreadable or absent is `null`, named `core_config.state`.
- `area_analysis[].name`, the area registry name, sanitized; unreadable is
  `null`, named `area_registry.name`, and the area is kept. The returned
  areas' names share 4,000 characters of compact JSON in area_id order;
  from the first past it on, each is omitted and counted in
  `truncated_field_count` (`truncated_text`).
- `repairs[].learn_more_url`, Core's link for the issue (an optional row
  field: an issue without it is not drift, and `list_repairs` still never
  returns it). The returned repairs' links share 5,000 characters in Core's
  order, omitted and counted past it the same way.
- `repairs[].translation_placeholders`, the values Core fills into the
  issue's text, sanitized. It is the one field of the new `mapping|None`
  row kind (test-bound), optional like `learn_more_url`. It is returned only
  as null or at most 16 text-to-text entries within 512 characters of
  compact JSON; anything else is omitted and named
  `repairs[i].translation_placeholders`, and the issue is kept. The returned
  repairs' mappings share 4,096 characters in Core's order; from the first
  past it on, each is omitted and counted in `truncated_field_count`
  (`truncated_text`). At every cap with the largest mappings the reply is
  53,090 of 55,904 characters instead of a refusal.
- `include_entities` (a JSON boolean, opt-in, default false): one page of
  `entities` rows (`entity_id`, `friendly_name`, null when the entity has
  none, and `state`) in entity_id order, with `limit` and `cursor`, the
  overview repeated above each page. `domains` (comma-separated, at most
  100) keeps only those domains' entity rows; the counts still cover every
  domain. A cursor is bound to the `domains` and the entity set: another
  `domains` is `query_mismatch`, a changed set `list_continuity_broken`.
  `domains` or a `cursor` without `include_entities` is refused as
  `invalid_arguments` before any read. No other attribute is returned, and
  the registry `name` ha-mcp adds when it differs stays withheld
  (`domain_stats.entities.name`).

A call without the new arguments returns the old reply plus the four
fields above; at every cap (100 domains, 100 areas, 50 repairs, 64 update
ids) the measured reply is 52,778 of 55,904 characters with a
placeholder on each repair (49,163 without).

## Blueprint used_by and the confined blueprint reader (2.17.0 build, HAMCP-686)

2.17.0 (plan D2 "nothing lost", ruling 5, the cautious option) widens the
native blueprint reads; the delegated `ha_get_blueprint` still stays until the
release's retirement row. `list_blueprints` gains `include_used_by` (a JSON
boolean, opt-in, default false). When it is true, each blueprint gains
`used_by`: the sorted automation (or script) entity ids in the `<domain>`
bucket of one Home Assistant `search/related` read (`item_type`
`<domain>_blueprint`, `item_id` the blueprint path), as ha-mcp 9.2.0
`_blueprint_consumers` reads it. The send is the declared `search_related`
read under the tool's existing `core.basic_websocket_read` lease (not
admin-only in Core 2026.11.3); the lease row is unchanged. At most 100 reads
per call. A read that is not answered leaves `used_by` null with
`used_by_unavailable_reason` from a closed set (`command_failed`,
`permission_failure`, `timeout`, `home_assistant_unavailable`,
`invalid_response`, `invalid_path`, `not_attempted`, `read_limit_exceeded`);
an empty list means Core answered and nothing uses the blueprint. After a
transport failure the later blueprints are not sent (`not_attempted`); lost
dispatch authority still fails the whole call. Without the flag the sends
and the reply are unchanged.

`get_blueprint` now reads through `config_files.read_blueprint_source`, the
confined reader of the YAML tools, and stays Core-independent. Visible
changes: the mount root must hold `configuration.yaml`; a file over 4 MiB,
a deny-floor path or a `secrets` name (also as a symlink target) is refused
with the reader's cause, and a non-UTF-8 file is refused (`not_utf8`)
instead of failing as an internal error. As before, a symlink whose target
stays inside `blueprints/<domain>` is read and the reply's `path` is the
target's. The parse
holds each redaction marker as a per-read token, so a redacted scalar keeps
its type and surrounding text; two keys that differ only by a redacted
secret keep the later value. `used_by`'s warning now names
`list_blueprints include_used_by=true`. `file_stem_name`, `list_count`,
`request_echoes` and `yaml_source` are presentation and are not served.

## Config entry list query and stored options (2.17.0 build, HAMCP-685, HAMCP-669)

2.17.0 (plan D2 "nothing lost", rulings 8a and 8b) widens the native
`list_config_entries` (HAMCP-645); the delegated `ha_get_integration` still
stays until the release's retirement row. `query` (1 to 200 characters, no
control characters) keeps the entries whose domain or title contains it,
case-insensitive after trimming, as ha-mcp 9.2.0 `_filter_by_query` with its
default `exact_match`; it matches the domain and title only (ruling 8b), a
blank query filters nothing, and it combines with `domain`, `state` and
`entry_id`. `include_options` (a JSON boolean, opt-in by ruling 8a; ha-mcp
turns options on whenever a domain is named, this tool does not) adds each
entry's stored options through the D29 stored-options reader
(`native_reads/options_reader.read_entry_options`, the same reader
`list_helpers` uses) on the existing read-only mount, so
`routes.STATIC_TOOL_MOUNTED_SOURCES` names `list_config_entries` and the data
providers are `direct_ha_api` and `mounted_configuration`. Credential-like
values are withheld (null); each row gains `options`, `options_redacted`,
`options_truncated` and `options_status` (`read`, `omitted`, `not_stored` or
`not_read`), and an unread file names `options_unavailable`. The file is read
only when the flag is set and at least one entry matched. The schema is
`config-entry-list-v2`. An entry's data and unique id are still never
returned. The lease row is unchanged (no new Core command). It still never
creates, changes, reloads or deletes an entry.

## Assistant exposure legacy list and enrichment (2.17.0 build, HAMCP-683)

`get_assistant_exposure` and `list_assistant_exposure` now read Core's
exposure list, `homeassistant/expose_entity/list` (READS row
`exposed_entities`), and name, state and place each entity. Decision D5
(release 2.17.0, "nothing lost", ADR-022) supersedes the 2.14 sheet B3
rule that the command is never sent. No tool is added and the delegated
`ha_get_entity_exposure` stays.
- Trust profiles `assistant-exposure-read-v2` and
  `assistant-exposure-list-read-v2`; reply schemas `assistant-exposure-v2`
  and `assistant-exposure-list-v2`. Policies, category, provider, risk,
  writes (`none`) and fallback (`none`) are unchanged.
- Core gate (both tools): `core.basic_rest_read`,
  `core.basic_websocket_read`, `core.non_device_registry_read` and
  `core.direct_device_registry_read`. A test fails if either tool sends a
  command outside that lease.
- The list command is admin-only in Core 2026.12.2 (`require_admin`). A
  token that is not admin is refused; the tool keeps the registry answer
  and is partial with `legacy_exposure_admin_required`. Any other failure
  is `legacy_exposure_unavailable`. Neither fails the registry part. When
  the list read fails, `list_assistant_exposure`'s `coverage` says so
  (`legacy_yaml_exposure: not_read`, `entities_without_registry_entry:
  not_listed`); when it succeeds, `read` and `listed_when_exposed`. A list
  reply with an unknown assistant or key is partial with `field_drift` in
  both tools, and the unknown name is never returned.
- `get_assistant_exposure` sends the list only for an entity without a
  registry entry; `list_assistant_exposure` sends it once per call and adds
  a row for each entity without a registry entry that the list shows
  exposed. Core lists true values only, so a false stored outside the
  registry is not read (accepted loss, D5 item 6; `coverage`
  `should_expose_false_outside_registry: not_read`). `.storage` is never
  read.
- New fields: `friendly_name` and `state` (one `GET /api/states`), `area`
  and `floor` (`{area_id, name}`, `{floor_id, name}`; the entity's area,
  else its device's, else the device's main parent's) and `labels` (the
  entity's and its device's, `{label_id, name}` by id). Each source is read
  at most once per call (HAMCP-634); `get_entries` stays one per 50 page
  entities. A source that fails nulls its fields
  (`enrichment_unavailable`). Names pass the shared sanitizer.

## Device identifiers on list_devices (2.17.0 build, HAMCP-677)

Every `list_devices` row (summary, `detail_level="full"` and exact lookup)
adds `ieee_address` and `node_id`, the two device fields of the delegated
`ha_get_device` that had no native read (D2, "nothing lost"). No tool is
added and `ha_get_device` stays delegated.
- `ieee_address`: a `zha` identifier, else the EUI-64 after the last `_` of
  a zigbee2mqtt (`mqtt`) identifier, else the first `ieee` connection.
  ha-mcp 9.2.0 `_get_device_info` lets the last of a `zha` and a
  zigbee2mqtt identifier win instead; a device with both is not a real
  shape (architect, 2026-12-11, B2 choice 3).
- `node_id`: for a `zwave_js` device, the node of its `zwave_js`
  identifiers, as a string; `null` when they name more than one node
  (delegated serves the last; B2 choice 4).
- Both come only from pairs that pass the reviewed HAMCP-319 formats; a
  value in any other format gives `null`. `registry_pairs_withheld` is
  unchanged.
- No new Core command or REST path; the lease, static requirements, policy,
  provider, risk, writes (`none`) and fallback (`none`) are unchanged.

## Audit log export (2.15.0 build, HAMCP-615)

`get_audit_log` gains an optional `export` input (a JSON boolean, default
false): the whole retained log as one export id whose pages chain by cursor,
each page's trailer carrying the sha256 of its rows and the last page the
record count and the sha256 of all pages in order. It is read-only and writes
no file. It is a public input schema change, reviewed in `docs/AUDIT_LOG.md`.
The tool's audit record adds `export` (bool or `null`) when it was sent. The
only state is an in-memory digest and counters: at most 8 live exports, 15
minutes idle, none across a restart. A call without `export` is unchanged.

## Script configuration (2.14.0 build, HAMCP-592)

`get_script_config` is a native, read-only, Engineering-owned evidence tool
(Josh, Q-J: "QJ a"):
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policy `script_config_read_v1` (trust
  profile `script-config-read-v1`);
- capability `configuration_definitions` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- Core gate: `core.basic_rest_read` and `core.basic_websocket_read`. These
  profiles admit the tool but do not attest the script config reads
  themselves; the tool description says so.

It reads one script by its key or `script.<key>`: `GET
/api/config/script/config/<key>` for a closed key pattern, and
`script/config` for `script.<key>` only after a 404. The storage key is the
`unique_id` of the script's entity registry row, read with
`config/entity_registry/get_entries` under the tool's own Core lease (as
`get_automation_config`); when that lease is not admitted, the key passed is
read, `metadata.category` is null and `enrichment_notes` names
`enrichment_not_admitted`. `data` is the config as Home Assistant holds it,
with nothing added. `metadata` carries `config_source` (`stored` or
`loaded`), `script_id`, `entity_id`, `config_hash` (null with
`config_hash_unavailable_reason` `loaded_config`, `redacted` or
`unhashable`), `category` and `enrichment_notes`. A config too large for
the reply is cut and `data.response_completeness` says what was left out.
Nothing from a refused input is reflected. It never runs, changes, reloads
or deletes a script. The delegated `ha_config_get_script` stays (Josh, "Qp
1").

## Overview (2.14.0 build, HAMCP-591)

`get_overview` is a native, read-only, Engineering-owned evidence tool
(Josh, 2.14.0 decision sheet: "Approve sheet as recommended"; C8 "version,
counts, repairs, update_available only"; Q-A for its two new reads):
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policy `overview_read_v1` (trust profile
  `overview-read-v2` since HAMCP-599; `overview-read-v1` in 2.14);
- capability `configuration_definitions` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- Core gate: `core.basic_rest_read`, `core.basic_websocket_read`,
  `core.non_device_registry_read` and `core.direct_device_registry_read`.

It reads `GET /api/states`, `get_config`, the area, entity and device
registries and `repairs/list_issues`. It returns the Core version, entity
counts by domain with unavailable and unknown counts, entity counts by
registry area id, the active repair issues (ten fixed fields) with the
dismissed count, and the `update.*` entity ids that are `on`. HAMCP-599
(2.15, D19: "599 a") adds `system_info.location_name`, `time_zone` and
`language` (the owner's own data to the owner's own AI client; shared
sanitizer, so secret-bearing text is redacted and a long value shortened;
a value of the wrong kind or an absent one is `null` and named in
`invalid_fields` as `core_config.<field>`). No coordinate, base URL,
internal or external URL, path, component list, entity name, state text,
attribute or translation placeholder is returned (sheet B1; 2.17.0 HAMCP-684 returns the
area name, a repair's learn_more_url and translation_placeholders, and opt-in entity rows). The first 100
domains and areas, 50 repairs and 64 update entity ids are returned; the
rest are counted and the result is partial. It does not read ha-mcp's
opt-in visibility filter (HAMCP-499), so in a house with that filter on,
hidden entities are counted and a hidden `update.*` entity that is `on` is
named. It never changes, dismisses or ignores a
repair or installs an update. The delegated `ha_get_overview` stays until
2.15 (sheet C8; B8: "the twins stay").

## System health (2.14.0 build, HAMCP-591)

`get_system_health` is a native, read-only, Engineering-owned evidence tool
(Josh, 2.14.0 decision sheet: "Approve sheet as recommended"; B4 "bounded
subscription in the WebSocket client, with a security section"):
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policy `system_health_read_v2` since
  HAMCP-747 in 2.18 (`system_health_read_v1` in 2.14; trust profile
  `system-health-read-v1`, unchanged);
- capability `configuration_definitions` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` true;
- Core gate: `core.basic_websocket_read`.

It opens one bounded `system_health/info` subscription (10 s, 256 frames,
1 MiB, always closed) and returns the `homeassistant`, `hassio` and `cloud`
values `ha_get_system_health` returns, typed values reduced to `pending`,
`failed` or `ok`, with each domain's status and the other domains' names.
No URL, date, error text, `manage_url` or other domain's info is returned.
It is open world because Core, when asked for system health, checks that
it can reach the Home Assistant Cloud and version servers; Engineering
itself contacts only Core. It does not read ha-mcp's opt-in visibility
filter (HAMCP-499); it returns no entity id, so the filter has nothing to
hide in it. The delegated `ha_get_system_health` stays (sheet B8).

HAMCP-747 (2.18) adds an opt-in `radios` section: with `include_radios=true`
(and optionally `radio="thread"`) the tool also sends `thread/list_datasets`,
`otbr/info` and one bounded `thread/discover_routers` window (4 s, 1.5 s
quiet, 64 routers, always closed) under the same `core.basic_websocket_read`
lease. All three are admin only in Core; a non-admin caller gets
`radios_admin_required` and the rest of the reply. No dataset TLV, network
key, OTBR URL, mDNS instance name, address or server name is returned, and
extended addresses and border agent ids are per-response references. The
router browse makes Core send mDNS queries on the local network (disclosed as
`upstream_activity` `mdns_browse`). Without `include_radios` nothing radio is
read. No write is reachable; the tool count is unchanged. See
[`docs/HAMCP_747_RADIO_HEALTH.md`](docs/HAMCP_747_RADIO_HEALTH.md).

Unit A2 (2.18) adds Matter: `radio="matter"` sends one
`matter/network_topology` read (`refresh` false, admin only in Core; its own
connection, an 8 MiB frame, 30 s, parsed off the event loop) and returns
counts and partitions derived from the reported Thread links (never Thread
partition ids). `detail="nodes"` with a `cursor` pages the projected nodes, 16
a page, each with its links and one `matter/node_diagnostics` read (one at a
time, 20 s in all). Fabric ids, IP and MAC addresses and the Thread network
name are read but never returned. A Matter Server below schema 13 is
`schema_below_13`, not a fault. Same lease; no write; tool count unchanged.

Unit A3 (2.18) adds Z-Wave and Zigbee: `radio="zwave"` or `"zigbee"` reads
`config_entries/get` once and chooses one loaded `zwave_js` or `zha` entry
(the only one, or the one the new `entry_id` argument names). Z-Wave sends one
`zwave_js/network_status` with that entry id, Zigbee one `zha/devices` (both
admin only in Core; own connection, 4 or 8 MiB frame, 30 s, parsed off the
event loop). Each returns counts; named alone, a radio also pages its node or
device rows, 128 a page. `ws_server_url`, signatures, entities, routes and NWK
addresses are never returned. Same lease; no write; tool count unchanged.

## Zone list and to-do list list (2.14.0 build, HAMCP-591)

`list_zones` and `list_todo_lists` are native, read-only, Engineering-owned
evidence tools (Josh, 2.14.0 decision sheet: "All as recommended"; Q-A for
the one new read):
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policies `zone_list_read_v1` and
  `todo_list_read_v1` (trust profiles `zone-list-read-v2` and
  `todo-list-read-v3` since HAMCP-679 in 2.17; `-v2` since HAMCP-599;
  `-v1` in 2.14);
- capability `configuration_definitions` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- Core gate: `list_zones` needs `core.basic_rest_read` and
  `core.non_device_registry_read`; `list_todo_lists` needs
  `core.basic_rest_read` and `core.basic_websocket_read`.

`list_zones` reads the `zone.*` rows of `GET /api/states` and the entity
registry. Each zone returns `entity_id`, `name`, `icon`, `radius`, `passive`,
`editable`, `source` (`storage` with its stored `zone_id`, `not_stored` for
a YAML zone or `zone.home`, null when the registry cannot say) and
`person_count` and `device_tracker_count`. HAMCP-599 (2.15, sheet:
"your data to your own AI clients") returns the zone's latitude and
longitude unrounded and the `person_ids` and `device_tracker_ids` of its
occupants, with the cap and note a group's members have (first 200 ids,
`*_ids_truncated`, partial reason `member_list_truncated`; the counts stay
the full lengths). `personal_data` names the personal fields a row returns
with a value, so a client can tell them apart. A wrong-kind or out-of-range
coordinate is withheld and named in `invalid_fields`. It replaces sheet C3
("withhold latitude/longitude and person/tracker ids") for zones; the
state is still never read. `zone.home`'s name is returned like every
other zone's (Josh, Q-F: "QF 2"). It never creates, changes or deletes a
zone.

`list_todo_lists` reads the `todo.*` rows of `GET /api/states` and, for the
page's lists only, `todo/item/list` once per list. Each list returns
`entity_id`, `name`, `icon`, `supported_features` and `item_counts`
(`total`, `needs_action`, `completed`, `no_status`, `unrecognized`).
HAMCP-679 (2.17) also returns the list `state`, Core's open-item count, as
an int. Core's `unknown` or `unavailable` state is `null` with the list's
`state_reason` `state_unknown` or `state_unavailable` (not drift); any other
value is `null`, named `state` in `invalid_fields`, and gives `field_drift`.
HAMCP-599 (2.15, D19: "599 a") also returns up to 15 items of each list
in Core's order as `items`, with `items_truncated` and the partial reason
`todo_items_truncated` when more exist (the counts stay the full totals).
Each kept item returns `summary`, `status`, `due`, `description`, and,
since HAMCP-679 (2.17), Core's `uid` and `completed` time; from 2.15 until
2.17 the item `uid` was withheld.
This replaces sheet C4 ("no item text"). A list returns up to 15 items,
fewer when text is large (trailing items are dropped by JSON size, counted and flagged), so that a page of
lists with maximal text still fits the reply limit. Item text is the owner's
own data; the shared sanitizer redacts secret-bearing text and shortens
long text. A wrong-kind text field is `null` and named
`items[<position>].<field>` in `invalid_fields`; an unrecognized status or a
non-object item is `null` and not named (as it is already counted
`unrecognized`). A list whose items cannot be read has `item_counts` and
`items` null and the result is partial. It never adds, changes, moves or
removes an item.

Both page up to 200 (default 100) by `entity_id` with the shared PC-1
cursor. Neither reads ha-mcp's opt-in visibility filter (HAMCP-499), so in
a house with that filter's enforce mode on, hidden zones and to-do lists are
listed. The delegated `ha_get_zone` and `ha_get_todo` stay (sheet B1: "keep
ha_get_zone, ha_get_todo, ha_get_overview until 2.15").

## Dashboard resource list and assistant exposure (2.14.0 build, HAMCP-591)

`list_dashboard_resources` and `get_assistant_exposure` are native,
read-only, Engineering-owned evidence tools (Josh, 2.14.0 decision sheet:
"Approve sheet as recommended"; Q-A for their three new reads):
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policies `dashboard_resource_list_read_v1`
  and `assistant_exposure_read_v1` (trust profiles
  `dashboard-resource-list-read-v1` and, since HAMCP-683,
  `assistant-exposure-read-v2`);
- capability `configuration_definitions` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- in 2.14 each was mapped to `core.basic_websocket_read` alone in the
  HAMCP-164 Core gate (HAMCP-683 above widens `get_assistant_exposure`'s
  gate).

`list_dashboard_resources` reads `lovelace/resources` and the resource mode
from `lovelace/info`. Each resource returns `resource_id` (Core's stored id,
or `position-NNNNN` for a YAML resource, its 1-based position in Core's
reply) with `id_kind`, `type` (`js`, `css`, `module` or `html`) and `url`.
A URL's query string, fragment and user information are never returned
(sheet B2: "query string stripped (tokens can live there)"; the fragment and
user information are withheld for the same reason); `url_withheld` names
the parts removed. In safe mode Core lists no resources. Pages of up to 200
(default 100) by `resource_id` with the shared PC-1 cursor. A drifted field,
dropped rows or an unreadable resource mode make the result partial with
reasons (a resource without an id is kept only when the mode reads `yaml`);
an unreadable resource list refuses the call. It never creates,
changes or deletes a resource.

`get_assistant_exposure` reads one entity's registry entry
(`config/entity_registry/get_entries` for one strict `entity_id`) and
returns, for `cloud.alexa`, `cloud.google_assistant` and `conversation`,
the stored `should_expose` (true, false, or null when nothing is stored),
with `is_exposed_anywhere`. No other registry field is returned. An entity
without a registry entry is `not_registered`, every value null and the
result partial. In 2.14 `homeassistant/expose_entity/list` was never sent
(sheet B3: "per-entity reads only now"; superseded by HAMCP-683 above). It never changes exposure. Neither tool
reads ha-mcp's opt-in visibility filter (HAMCP-499), so in a house with that
filter's enforce mode on, `get_assistant_exposure` answers for a hidden
entity; `list_dashboard_resources` returns no entity id field, but a
hidden entity id in a resource URL's path is returned (one only in the
stripped query, fragment or user information is not).

The delegated `ha_config_list_dashboard_resources` and
`ha_get_entity_exposure` stay (named-OKs record, B8: "keep the rest until
their gaps close in 2.15").

## Assistant exposure list (2.15.0 build, HAMCP-600)

`list_assistant_exposure` is a native, read-only, Engineering-owned
evidence tool, the paged counterpart of `get_assistant_exposure` (Josh,
2.15.0 decision sheet: "All as recommended", F1; file approval "600a" for
`tools/registry.py`):
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policy `assistant_exposure_list_read_v1`
  (trust profile, since HAMCP-683, `assistant-exposure-list-read-v2`);
- capability `configuration_definitions` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- Core gate in 2.15: `core.basic_websocket_read` and
  `core.non_device_registry_read` (HAMCP-683 above widens it).

It lists the entity registry in `entity_id` order and, for the page's
entities only, reads each entity's stored exposure with one
`config/entity_registry/get_entries` command. Each row returns `entity_id`,
`exposed_to` (`conversation`, `cloud.alexa`, `cloud.google_assistant`: true
or false as stored, null when nothing is stored), `is_exposed_anywhere` and
`invalid_fields`. The reply's `coverage` states the limit: only the entity
registry is read (`source: entity_registry`), so an exposure Core keeps only
in YAML configuration is not read (`legacy_yaml_exposure: not_read`) and an
entity without a registry entry is not listed
(`entities_without_registry_entry: not_listed`). An entity whose read fails
has null values with the reason `exposure_unavailable`. In 2.15
`homeassistant/expose_entity/list` was never sent (HAMCP-683 above changes
the coverage), and no exposure is created, changed or removed.

It pages up to 200 (default 100) with the shared PC-1 cursor. The per-entity
`get_assistant_exposure` and the delegated `ha_get_entity_exposure` stay
unchanged.

## Helper list (2.14.0 build, HAMCP-591)

`list_helpers` is a native, read-only, Engineering-owned evidence tool
(Josh, 2.14.0 decision sheet: "Approve sheet as recommended"; Q-A for its
three new list-only reads):
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api` (2.17.0 adds `mounted_configuration`, below),
  policy `helper_list_read_v1` (trust profile `helper-list-read-v1`);
- capability `configuration_definitions` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- mapped to `core.basic_websocket_read` and `core.non_device_registry_read`
  in the HAMCP-164 Core gate.

It lists one UI (storage) helper type, chosen by the required `helper_type`
(`input_boolean`, `input_number`, `input_select`, `input_text`,
`input_datetime`, `input_button`, `timer`, `counter`, `schedule`, `zone` or
`tag`), from that type's `<type>/list` command and the entity registry: each
helper's stored id, entity id, name (the registry name, else the registry's
original name, else the stored name), the stored name as `original_name`
(only when resolved) and `entity_status`
(`resolved`, `not_registered` or `unresolved`). An entity is matched only by
its registry platform equal to the type and its unique id equal to the stored
id; two claims, or a claim beside a registry row whose platform or unique id
has drifted, leave the helper `unresolved` rather than guess. Every stored
setting is withheld; `get_helper_settings` reads the settings of the
`input_*` types, `timer` and `counter`, not those of `schedule`, `zone`
or `tag` (a zone's state attributes, which `get_entity` returns, carry its
latitude, longitude and radius). A drifted field is null and named in `invalid_fields`. Pages of up to 200 (default 100) by id
with the shared PC-1 cursor, bound to `helper_type`. An unreadable entity
registry, a drifted field or dropped rows make the result partial with
reasons; an unreadable helper collection refuses the call. It never creates,
changes, reloads or deletes a helper. It does not read ha-mcp's opt-in
visibility filter (HAMCP-499), so in a house with that filter's enforce mode
on, hidden helpers are listed. The delegated `ha_config_list_helpers`
stays (named-OKs record beside Q-A: "ha_config_list_helpers stays"). In
2.14.0 it also listed `person` and config-flow helpers, which this tool did
not read; 2.17.0 adds them, below.

2.17.0 (HAMCP-676, plan D2 "nothing lost") widens the list; the delegated
`ha_config_list_helpers` still stays until the release's retirement row.
`helper_type` adds `person`, the 17 config-flow helper domains of native
search (`FLOW_HELPER_DOMAINS`) and `all`. People come from `person/list`
(storage and YAML lists, without user id, picture or trackers). Config-flow
helpers come from `config_entries/get` with the fixed `type_filter`
`["helper"]` (no admin check in Core 2026.12.0), joined to their entities by
`config_entry_id` through the whole-row entity registry read; a custom
helper integration appears only under `all`. YAML helpers of the `input_*`
types, `timer`, `counter`, `schedule` and `zone` come from configuration.yaml,
its includes and packages, through the reviewed native YAML reader
(`search.config_files.read_native_yaml_path`) on the existing read-only
mount, so `routes.STATIC_TOOL_MOUNTED_SOURCES` names `list_helpers` and the
data providers are `direct_ha_api` and `mounted_configuration`; `all` makes
up to ten mount reads, one after another, within 10 seconds in all: none
starts after them, and a read still running at 10 seconds is abandoned, its
late result discarded (`yaml_phase_deadline`). Only each YAML item's key and name are kept; a withheld name
is null and the result partial. The opt-in `include_options` returns a
config-flow helper's stored options through the D29 stored-options reader,
withheld values as null. The schema is `helper-list-v2`, rows are keyed by
`helper_key` (`<source>:<type>:<id>`) and carry `source`, `entry_id`,
`entity_ids` and `entity_ids_truncated`. The lease row is unchanged: both
new commands are `core.basic_websocket_read`. No new `.storage` file is read.

## Label, category and group lists (2.14.0 build, HAMCP-591)

`list_labels`, `list_categories` and `list_groups` are native, read-only,
Engineering-owned evidence tools (Josh, 2.14.0 decision sheet: "Approve
sheet as recommended"; Q-A for their three fixed reads):
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policies `label_list_read_v1`,
  `category_list_read_v1` and `group_list_read_v1` (trust profiles
  `label-list-read-v1`, `category-list-read-v1` and `group-list-read-v1`);
- capability `configuration_definitions` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- mapped in the HAMCP-164 Core gate to `core.non_device_registry_read`
  (labels), `core.basic_websocket_read` (categories) and
  `core.basic_rest_read` (groups).

`list_labels` lists the label registry (`config/label_registry/list`): each
label's id, name, color, icon, description and created/modified times, with
an optional `label_id` filter. `list_categories` lists one scope's category
registry (`config/category_registry/list` with a required `scope`): each
category's id, name, icon and created/modified times, with an optional
`category_id` filter. `list_groups` lists every `group.*` entity from
`GET /api/states`: its object id, friendly name, icon, state, member entity
ids (at most 200, with the full count and a truncation flag), order, auto,
state times and context (`id`, `parent_id`, `user_id`; sheet B2). Each
filter is a closed pattern; a value outside it refuses the call before any
read. A drifted field is null and named in `invalid_fields`. Pages of up to
200 (default 100) by identity with the shared PC-1 cursor, bound to the
filters. A drifted field, dropped rows, a capped member list, or a redaction
or truncation makes the result partial with reasons; an unreadable source
refuses the call. None of them creates, changes, reloads or deletes
anything. None reads ha-mcp's opt-in visibility filter (HAMCP-499), so in a
house with that filter's enforce mode on, `list_groups` lists hidden groups
and hidden member ids. Labels and categories have no entity id field, but
an entity id written in a label's name, description or icon, or a
category's name or icon, is returned as text. The delegated
`ha_config_get_label`, `ha_config_get_category` and
`ha_config_list_groups` are unchanged; their retirement is a later PR
(sheet B8).

## Scene list (2.14.0 build, HAMCP-445, HAMCP-591)

`list_scenes` is a native, read-only, Engineering-owned evidence tool
(Josh, 2.14.0 decision sheet: "Approve sheet as recommended"):
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policy `scene_list_read_v1`
  (trust profile `scene-list-read-v1`);
- capability `configuration_definitions` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- mapped to `core.basic_rest_read` and `core.non_device_registry_read` in the
  HAMCP-164 Core gate.

It lists every `scene.*` entity from `GET /api/states` with its friendly
name, icon, stored scene id (the `id` attribute, null for an integration
scene), member entity ids (at most 200, with the full count and a truncation
flag) and its platform from the entity registry with `platform_status`
(`resolved`, `not_registered` or `unresolved`). A scene's state (its last
activation time), its context and every other attribute are not returned;
a drifted field is null and named in `invalid_fields`. Pages of up to 200
(default 100) by `entity_id` with the shared PC-1 cursor. An unreadable
entity registry, a drifted field, a capped member list, or a redaction or
truncation makes the result partial with reasons; unreadable states refuse
the call. It never activates, creates, changes, reloads or deletes a scene,
and never reads a scene body. It does not read ha-mcp's opt-in visibility
filter (HAMCP-499), so in a house with that filter's enforce mode on, hidden
scenes and hidden members are listed. The delegated `ha_config_get_scene`
is unchanged.

2.17.0 (HAMCP-681, plan D2 "nothing lost", rulings 5a and 5b) widens the
native `get_scene_config` (HAMCP-645); the delegated `ha_config_get_scene`
still stays until the release's retirement row. Every key of the stored
body is returned: keys outside the scene schema in `other_keys`.
`source` is `stored`, and `config_hash` is the automation hash rule
(`tools.compatibility.stored_config_hash`, D6) over the stored body, null
with `config_hash_unavailable_reason` when the reply redacts anything, when
the whole stored body (a field the reply drops or withholds as invalid
included) holds a value the sanitizer would redact (`redacted`), or the
body cannot be hashed. Core's scene GET is admin only and reads
`scenes.yaml` only. On its 404 or 401, and no other failure, the id is
looked up in configuration.yaml's `scene:` items, its includes and packages,
through the reviewed native YAML reader
(`search.config_files.read_native_yaml_path`, one read, abandoned and
refused if still running at 10 seconds) on the existing read-only mount, so
`routes.STATIC_TOOL_MOUNTED_SOURCES` names
`get_scene_config` and the data providers are `direct_ha_api` and
`mounted_configuration`. One item of the exact id is returned with `source`
`configuration_files` and no hash; partial `stored_config_admin_required`
when the stored read was refused, `configuration_files_partial` when a file
was not read. With no YAML scene of the id and every file read, a refused
token is the new classified refusal `admin_required` (the description says
the stored read is admin only), and a 404 is `not_found`. Two items
of the id, a shape Core would not load, or no match with a file unread are
`sources_unavailable`. A YAML scene without an `id` cannot be looked up. The
schema is `scene-config-v2`. The lease row is unchanged (no new Core
command). It still never saves, activates or deletes a scene.

## Dashboard view and card slices (2.14.0 build, HAMCP-594)

There is no new tool, route, upstream argument, permission or Home Assistant
write (Josh, decision sheet B11: "594 view + card_path"). Two public inputs
are added to one read tool.

**`get_dashboard_config`**
- New optional `view`: a strict integer from 0 to 9999 (position in `views`)
  or a strict string of 1 to 256 characters (an exact view `path`). New
  optional `card_path` (needs `view`): a JSON pointer inside that view of 2 to
  256 characters and at most 16 parts. Malformed values are refused as
  `invalid_request` before any upstream call.
- The upstream call is unchanged: the same exact `url_path` read with
  `include_screenshot=false`, with the same arguments. The whole configuration
  is still verified and sanitized first; the slice is cut from the sanitized
  whole. Both hashes, the redaction counts and completeness describe the whole
  configuration, so a redacted value stays redacted in every slice.
- A slice adds `selection`, `configuration_scope` (`view` or `card_path`) and
  `view_index` (each view's position, path, title, card count and compact
  JSON size). An oversize slice is refused as `response_too_large` naming the
  selection. A view that is absent or ambiguous, a pointer that does not
  resolve, or a dashboard without a `views` list (such as a strategy
  dashboard) is refused as `invalid_request` with `failure_category`
  `invalid_selection` and both hashes; it is not counted as a provider
  failure.
- Without `view` the reply is unchanged.
- The tool's `tool_call` audit row records `view` and `card_path` (Josh,
  Q-E: "QE yes"). Each is kept only when the provider's own checks accept it
  (`card_path` also needs a valid `view`); an absent or invalid value is
  recorded as `null` and never copied. A refused read's row (`validation`
  `rejected`) also records `url_path` (Josh, Q-E2: "QE2 a") when the
  provider's canonical `url_path` check accepts it, else `null`; rejected
  text is never copied.

## Automation trace paging, sections and entity ids (2.14.0 build, HAMCP-592)

There is no new tool, route, permission or Home Assistant write (Josh,
decision sheet B5: "traces: paging, counts, sections, dedupe"). Public inputs
are added to two read tools, and `list_automation_traces` adds reply keys.

**Both tools**
- `automation_id` also takes an automation entity_id
  (`automation.<object_id>`). It is resolved to Core's trace id by one
  `config/entity_registry/get_entries` read, as ha-mcp 9.2.0 does: the
  entry's `unique_id` when it is a storage id, else the object id. That read
  adds the requirement `core.basic_websocket_read` for the entity_id form
  only; a storage id makes no extra read. The entity_id is echoed only when
  the registry has an entry. Any other dotted id (such as a `script.` id) is
  refused as `invalid_identifier` before any read. ha-mcp's tool also takes
  script ids; that stays a parity gap, so `ha_get_automation_traces` is not
  retired.

**`list_automation_traces`**
- New optional `limit` (1 to 100, default 100: the headers one read keeps;
  ha-mcp's 1 to 50 is inside it), `offset` (from 0) and `order` (`newest`,
  the default, or `oldest`). Values outside these are refused as
  `invalid_request` before any read. Without them the page is what the tool
  returned before.
- The reply adds `automation_id`, `total_available`, `offset`, `order` and
  `has_more`. `returned` counts the page; `retention` still counts every
  stored run.

**`get_automation_trace`**
- New optional `sections` (comma-separated, from `trigger`, `conditions`,
  `actions`, `config`, `error`, `logbook` and `context`) and `deduplicate`
  (boolean), with `view="full"` only; the summary view refuses them. The
  run's header always stays (`run_id`, `state`, `script_execution`, `timestamp`,
  `domain`, `item_id`, `last_step` and the top-level `trigger`); `config` also
  keeps `blueprint_inputs`. The cut is made before the trace sanitizer, so a
  value outside the selection never reaches the reply. Core's `trace/get`
  sends no logbook entries, so `logbook` selects nothing.
- `deduplicate` leaves out an action step's `changed_variables` when they
  equal the previous action step's.
- Metadata adds `automation_id`, `sections` and `deduplicated` when they
  apply. With none of the new inputs and a storage id, the full view is still
  the 2.11.0 body byte for byte.
- The `tool_call` audit row keeps `sections` and `deduplicate` as passed,
  like the tool's other arguments, under the audit sanitizer and payload cap.

## Stuck watch snapshots (2.13.0 build, HAMCP-389)

There is no new tool, route, permission or Home Assistant write (Josh, B6:
"Approved as recommended"). One public input is added and one Engineering-local
deletion becomes reachable.

**`set_automation_trace_watch`**
- New optional input `drop_snapshots` (strict boolean, default false). It is a
  `remove` input only: sending it on `add`, `list` or `renew`, false included,
  is refused as `invalid_arguments`, with no Core call.
- `remove` with `drop_snapshots: true` also deletes that watch's own held
  snapshots (origin `trace_watch`, its watch ID) from Engineering's store, in
  the same store transaction. Manual snapshots, other watches' snapshots and
  Home Assistant data are never touched; no Core frame is sent. The reply adds
  `dropped_snapshot_count` on every `remove`.
- The required `remove` audit row adds `drop_snapshots` and
  `dropped_snapshot_ids` (sorted). It is written before the commit; when it
  cannot be written, nothing is removed or deleted. Record files are unlinked
  only after the index no longer names them.
- Without the flag, `remove` keeps the snapshots until the 90-day retention,
  as before. A lapsed watch cannot be removed; renew it, then remove it with
  the flag.
- Watch rows add `oldest_held_at` (the capture time of the oldest held
  snapshot, from the index), the runtime-only `recent_protected_count` (runs
  refused as `failures_protected` in the last hour) and `stuck`.
  `counter_scopes` names the new count.
- Since 2.4.2-beta.18 (HAMCP-595), `stuck` is decided from the persisted
  index, so it survives a restart and the end of the one-hour window. A watch
  at its quota is `stuck` when one of two things holds:
  - it refused a run in the last hour (`stuck_basis: "observed_refusal"`); or
  - its held snapshots leave nothing the eviction rule would replace for a new
    non-failure run (`stuck_basis: "quota_full_unevictable"`). An example is an
    `executed` watch holding only failures.
  Otherwise `stuck_basis` is null. A store read error reports not stuck.
  The `set_automation_trace_watch` description and the stuck comment in
  `trace_snapshots/contracts.py` now state this rule (Q-D, text only).
- Server health adds `stuck` (at most 10 watches, the most recent refusals
  first, each with `stuck_basis`) and `stuck_count`, refreshed at the next
  store transaction.

**Store.** Unchanged: no new stored key, sidecar field or slot model. The new
counts are held in memory and reset on restart.

## Approval effect on change plans (2.14.0 build, HAMCP-574)

There is no new tool, route, permission, write or stored field (2.14.0
decision sheet B11, approved by Josh: "additive approval_effect field"). One
read-only field is added.

**`get_change_plan`, `list_change_plans`**
- Each plan adds `approval_effect`. It is null unless
  `approval_bundle_state` is `fully_approved`. Then it holds:
  - `effect`: `dispatch_authorized` when the approval check for the stored
    approval kind passes (the check apply runs for an apply approval, the
    check rollback runs for a rollback approval), or
    `approved_not_dispatchable` when it fails. Examples of the second are an
    approval without a named principal, an expired approval window, and an
    older record whose plan status is no longer `approved`. A fully approved
    rollback reads `dispatch_authorized` while `apply_allowed` stays false
    and apply is still refused.
  - `reason`: null, or the error code that check returns
    (for example `external_approval_required`).
  - `last_apply_refusal`: the error code of the last apply refused since the
    latest approval grant (for example `stale_target_state`), or null. A
    stored code that is not a known error code reads `unrecognized`.
- `approval_bundle_state` keeps the stored value. The field is computed on
  each read; the record is never rewritten, and apply still makes its own
  check.
- The compact `get_change_plan` core keeps the field. The
  `change-plan-observability-v1` canonical summary, pending-approval
  responses and audit rows are unchanged.

## Changes without a new tool (2.4.2-beta.18)

The 2.4.2-beta.18 items add 12 native read-only tools, each in its section
above, and no route to a new Home Assistant write, permission or add-on
option. The catalog is 129 tools: 103 Engineering (78 native and 25
canonical) and 26 delegated reads, or 130 with the optional
`ha_config_get_yaml` enabled (27 delegated). No tool is removed and no
delegated read retires (Josh, "Qp 1"). Dashboard slices (HAMCP-594),
trace paging (HAMCP-592) and `approval_effect` (HAMCP-574) are in their
sections above.

- **`get_entity` and `get_automation_config` (HAMCP-582).** `get_entity`
  takes up to 50 entity_ids and `fields`/`attribute_keys` projections.
  `get_automation_config` adds `metadata.config_hash` (null with a reason when
  the loaded config is served or a value is redacted), the entity registry
  row, category, references and `search/related`, read under a separate
  enrichment lease; when that is not admitted they are null with
  `enrichment_not_admitted`. `tests/test_hamcp541_parity_matrix.py` marks
  each delegated field parity, equivalent, gap or accepted.
- **`get_automation_config` (HAMCP-680, 2.17).** `metadata.entity` is the
  automation's whole Core registry entry (Core 2026.12.2 `extended_dict`:
  aliases, labels, dates, original name and icon, and the rest), no longer
  four fields; `options` keeps the `list_entity_registry` namespace filter
  (`options_withheld`), the `unique_id` and `platform` guards stay, and a
  key Core 2026.12.2 does not send is left out and named
  (`entity_unknown_fields`). `metadata.validation` is new: the automation's
  validation repair issues (`<entity_id>_validation_failed_*`, domain
  `automation`) from `repairs/list_issues`, each with Core's twelve issue
  fields, in id order; `[]` when there is none, and null with
  `validation_unavailable` when the read fails or a matching issue has a
  field of the wrong kind. The issue read is one extra read-only WebSocket
  command, not admin-only, sent once inside the existing enrichment lease
  (`core.basic_websocket_read`); it counts in the 12,000-character
  enrichment budget and is dropped last (`validation_over_budget`).
- **`list_entity_registry` and `list_areas` (HAMCP-592).** Exact lookup by
  `entity_ids` (up to 50) or `unique_id` returning the full row with
  effective area, floor and label names; exact `domain` and `platform`
  filters; `options` only from a closed allowlist, the rest counted in
  `options_withheld`. `list_areas(view="floors")` lists floors and their
  areas.
- **`list_devices` (HAMCP-592).** `detail_level="full"`, exact lookup by
  `device_id` or `entity_id`, and `area_id`, `integration` and
  `manufacturer` filters. Every row adds `integration_type`,
  `integration_sources`, `effective_area_id`, `sw_version` and
  `via_device_id`. Connections and identifiers outside the reviewed
  HAMCP-319 formats are withheld and counted in `registry_pairs_withheld`.
  A cursor minted with the new inputs carries a new binding; a plain cursor
  keeps its 2.13 binding.
- **`get_history`, `render_template` and `list_services` (HAMCP-592).**
  `get_history` adds a structured reply, `source="statistics"`, closed
  `fields` and `statistic_types` lists and `omitted_offsets`; `entity_id`
  is no longer schema-required. `render_template` returns
  `{"success", "result", "template"}` (breaking for a client that read the
  bare text). `list_services` adds paging (up to 200), `query`,
  `detail_level`, `service_fields`, `fields` and `omitted_services`. Both
  paged reads fail `page_exceeds_response_limit` when no row fits.
- **`get_blueprint` (HAMCP-592; Josh, "QN 1").** `data` is the file text
  after the strict sanitizer; `metadata` adds `path`, `domain`, `name`,
  `blueprint_metadata`, `inputs` and `config`. A failed scan returns `data`
  null with the `blueprint_source_unsanitized` warning and omits `inputs`
  and `config`. `used_by` is not served (HAMCP-601;
  2.17.0 serves it on `list_blueprints include_used_by=true`, HAMCP-686).
  The description still says raw YAML (a pinned public descriptor).
- **`entity_dependency_analysis` (HAMCP-592; Josh, "QI approve", "QL a",
  "QM 2").** Stored scripts are read natively (`stored_native`, provider
  `direct_ha_api`) instead of through `ha_config_get_script`; a body the
  sanitizer would redact is analyzed, not refused. Configuration paths,
  blueprint input names, path evidence and the dynamic-reference warning
  path leave through the strict sanitizer, as `sha256:` digests where it
  would change them.
- **Validation audit (HAMCP-582; Josh, "QH a").** A refusal with more than
  one validation error is audited with field names only, like a
  single-error refusal.
- **`get_integration_inspection` (HAMCP-463).** Alarmo reads are bound to
  reply shapes, not Alarmo 1.10.19: `source_binding` `reply_shape_checks`,
  `observed_manifest_version` the installed version or `unrecognized`;
  `integration_version_unsupported` no longer occurs and
  `adapter_contract_sha256` changes once. Identity checks are unchanged.
- **`ha_search` (HAMCP-596).** `not_searched` adds `body_id_withheld`.
- **Trace watches and audit (HAMCP-576, 585, 595).** `get_state_runs` reads
  the window start once more so a change 1 ms before it is not missed; the
  trace snapshot `tool_call` audit row records `drop_snapshots`; `stuck`
  is decided from the persisted index and adds `stuck_basis`.

## Changes without a new tool (2.4.2-beta.17)

The 2.4.2-beta.17 items add no tool, route, permission or add-on option. The
catalog is unchanged: 117 tools, 91 Engineering (66 native and 25 canonical)
and 26 delegated reads, or 118 with the optional `ha_config_get_yaml`
enabled (27 delegated). Stuck watch snapshots (HAMCP-389) are in their
section above; native configuration bodies (HAMCP-537) are in the native
search row below.

- **`ha_search` (HAMCP-537).** Automation and script bodies come from the
  read-only configuration mount as saved, and scenes from Core states and
  the registry, instead of the delegated sub-calls; the flow-helper
  sub-call stays. The input schema is unchanged. Replies add
  `metadata.config_bodies` (`files_as_saved`), the `not_searched` codes
  `body_source_failed` and `body_not_read` and the warning
  `config_files_differ`, and `data_providers` (reply and catalog row) adds
  `mounted_configuration`. The `automation_subcall_incomplete`,
  `script_subcall_incomplete` and `scene_subcall_incomplete` reasons are
  removed; `helper_subcall_incomplete` remains.
- **Failure names (HAMCP-570).** Client-facing `FailureResponse.error` is a
  closed set (Engineering class names, `InvalidRequest`, `InternalError`);
  `failure_category`, `error_category` and health `last_error_category` are
  snake_case categories; `invalid_request` and `internal_server_error`
  details carry `reason` instead of `exception_type`. No schema change.
- **`get_entity` (HAMCP-541).** Adds `last_changed_local`,
  `last_updated_local`, `last_reported_local` and
  `metadata.home_assistant_timezone`, from one extra `GET /config` read. It
  does not return `entity_category` (HAMCP-578).
- **`get_automation_config` (HAMCP-541).** Accepts an automation entity_id
  as well as an internal id, returns the structured envelope with
  `metadata.automation_id` and `metadata.config_source`, and marks a cut
  configuration with `data.response_completeness`.
- **`list_entity_registry` (HAMCP-578).** Each row adds `entity_category`,
  as Core sends it. No new read.
- **`get_logbook` (HAMCP-577).** Name mode also matches a row by its own
  line name; `filter.match_basis` and the completeness notes change, and
  the `name_matched_no_entity` refusal is removed. No schema change.
- **`get_audit_log` (HAMCP-555).** Walks and the summary read the rotated
  `audit.jsonl.1` too; the summary `scope` is `retained_audit_files`;
  trailers may carry `retention`; new `read_busy` reason
  `audit_log_rotating`. No schema change.
- **`configuration_integrity_analysis` (HAMCP-482).** Checks scripts and
  YAML template entities for missing entities (E003), with new script
  bounds; the template coverage row is no longer `not_supported`.
- **Inventory reads (HAMCP-307).** `dashboard_integrity_analysis` and
  `capture_automation_baseline` keep only the needed fields of each
  inventory row; the read caps rise to 16 MiB per read and 36 MiB per
  dashboard analysis. No schema or reply-shape change.
- **`get_history_slices` (HAMCP-565, HAMCP-583).** Reads the window start
  until slice 0 has been checked and re-reads slice 0 at most once, within
  the 12-read cap; cursors are version 2; the description says so. No
  schema change.
- **Cancellation (HAMCP-568).** A caller's cancellation while the upstream
  session closes ends as a cancellation, not an upstream `internal_error`.
- **Capture audit (HAMCP-566).** A snapshot stored and evicted in one poll
  is listed once, in `evicted_snapshot_ids`; the optional
  `same_poll_store_evict_count` gives how many.

## State runs (2.4.2-beta.16, HAMCP-547)

`get_state_runs` is a native, read-only, Engineering-owned evidence tool:
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policy `state_runs_read_v1`
  (trust profile `state-runs-v1`);
- capability `history_slices` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- mapped to `core.basic_rest_read` and `core.basic_websocket_read` in the
  HAMCP-164 Core gate.

For one `entity_id`, a `start` and an `end` and a `match` (1 to 8
`states`, or `below` or `above` a number), it returns the `top` (1 to 20,
default 5) longest runs, the run count, the matched seconds and the
coverage. States are matched on the server and never returned. `source`
`history` (default) reads the recorder history in slices, up to 92 days
and 24 Core reads; when the reads run out first, the answer is partial and
a lower bound up to `coverage.to`, with no continuation token. `source`
`statistics` reads hourly long-term statistics (`max`, `min`, `mean` or
`change`) up to 416 days. A longer window is refused with the ceiling.
`get_history_slices` and `get_statistics` are unchanged.

## Recorder statistics (2.4.2-beta.16, HAMCP-547)

`get_statistics` is a native, read-only, Engineering-owned evidence tool:
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policy `statistics_read_v1`
  (trust profile `statistics-read-v1`);
- capability `history_slices` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- mapped to `core.basic_websocket_read` in the HAMCP-164 Core gate.

With `statistic_ids` (1 to 8), `start`, `end` and `period` (`5minute`,
`hour`, `day`, `week`, `month` or `year`), it returns each id's series
metadata and its rows of the selected `types` (`mean`, `min`, `max`, `sum`,
`state`, `change`) in the id's display unit. A call plans at most 10,000
rows; a longer window is refused with the ceiling. Without ids it lists the
recorder's statistic ids. Pages of up to 1,000 (default 500) rows with the
shared PC-1 cursor. Missing ids, types or rows make the result partial with
reasons. The delegated `ha_get_history` is unchanged. It never imports,
clears, adjusts or validates statistics.

## Helper settings (2.4.2-beta.15, HAMCP-519)

`get_helper_settings` is a native, read-only, Engineering-owned evidence
tool:
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policy `helper_settings_read_v1`
  (trust profile `helper-settings-read-v1`);
- capability `configuration_definitions` (reused, so the provider models are
  unchanged);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- mapped to `core.basic_websocket_read` and `core.non_device_registry_read`
  in the HAMCP-164 Core gate.

It lists the UI-created input_boolean, input_number, input_select,
input_text, input_datetime and input_button helpers from their storage
collections (`domains` selects some), each with its entity id from the
entity registry, name, icon, initial and allowlisted settings. An
input_text initial is presence and length only. YAML helpers are not
listed. Pages of up to 200 (default 100) by `helper_key` with the shared
PC-1 cursor. Any unreadable source or drifted field makes the result partial
with reasons. It never creates, changes, reloads or deletes a helper.

Release 2.12.0 (HAMCP-551) adds UI-created timer and counter helpers, read
from `timer/list` and `counter/list` and included when `domains` is omitted:
timer duration (its configured length, not the time remaining) and restore;
counter initial (its stored reset value, not its current count), minimum,
maximum, step and restore. The `domains` enum grows
from six to eight values, a public input schema change. The reply keys are
unchanged (the new domains' `settings` hold the fields above), as are the
category, routing, policy, capability, risk, annotations and Core gate
mapping above. `schedule` is not read.

## Trace watch lifetime, eviction order and notice (2.12.0 build, HAMCP-546)

There is no new tool, route, permission, option or Home Assistant write: the
watch changes add no tool. The 2.12.0 catalog is 91 Engineering tools, 117
with the 26 upstream tools. There is no persistent notification, no automatic
renewal and no larger cap (Josh, C6).

**`set_automation_trace_watch`**
- `duration_hours` is now 1 to 2,160, default 168; it was 1 to 168, default
  24 (Josh, C3 and Q3).
- 2,161 is refused as before: `invalid_request` and `invalid_arguments`,
  with provider `none` and no Core call.
- The warning window is a tenth of the term, kept between 48 and 168 hours (the 48-hour floor is HAMCP-610)
  and never more than half the term.
- The description is rewritten.

**Watch rows** add these runtime-only fields:
- `warning_window_hours`;
- `ring_size` and `ring_size_source`: `trace_config` from the newest
  fetched detail, stored or not, or `assumed_default` (5) before the first
  fetched detail and after a restart;
- `unreadable_evicted_count`.

The retention-gap check uses `ring_size`.

**The `list` action** adds `counter_scopes`, `limits.default_duration_hours`
and `watch_notice`. The lifecycle block's `warning_window_hours` reports the
168-hour cap.

**`watch_notice`** appears while a watch is in its warning window or lapsed
in the last 7 days. It holds at most 10 items: `automation_id`, `status`,
the times and `window_hours`. It is in the response data of
`list_trace_snapshots`, `list_automation_traces` and the watch `list`
action; in the reply metadata of `capture_automation_trace`,
`get_trace_snapshot` and both `get_automation_trace` views; and in
`get_server_health` as `trace_watches.watch_notice`. The
`list_trace_snapshots` description gains one sentence; its inputs are
unchanged.

**Eviction**
- An unreadable record goes first.
- Next is the oldest duplicate path, counting the new capture.
- In `executed` mode, the oldest non-failure goes next.
- When only distinct failures are left, a new failure evicts the oldest
  failure (Josh, C4, in place of the design's refusal), and a non-failure
  is refused as `failures_protected` (HAMCP-389, unchanged).
- In `failures` mode the oldest goes last.
- A run with only a trace `error` now counts as a failure.

One best-effort `trace_watch_expiring` audit row is written per watch per
term. Which rows were written is held in memory, so a restart can write a
row again.

## Condition-blocked watch capture (2.12.0 build, HAMCP-546 PR C)

There is no new tool, route, permission or Home Assistant write: the watch
changes add no tool. The 2.12.0 catalog is 91 Engineering tools, 117 with the
26 upstream tools. The default modes are unchanged (Josh: "Ok for the trace
snapshots", Q1 and Q2 as relayed).

**`set_automation_trace_watch`**
- New optional input `include_condition_failures` (strict boolean, default
  false). It is an `add` input only: sending it on `remove`, `list` or
  `renew`, false included, is refused as `invalid_arguments`, with no Core
  call. A replacing `add` sets it again, as it sets the mode.
- With it, the watch also captures `failed_conditions` runs in either mode.
  `not_triggered` runs are never captured.
- A captured `failed_conditions` run without an `error` field whose path
  (outcome, last step and branches) the watch already holds is not stored
  and evicts nothing: outcome `duplicate_condition_blocked`. The quota is
  unchanged.
- At quota such a blocked run is a non-failure in either mode, so it never
  evicts a distinct failure: the oldest duplicate goes first, else the
  oldest non-failure (an earlier blocked run in `failures` mode); with only
  distinct failures held it is not stored (`failures_protected`, counted in
  `uncaptured_runs`). Executed and failure runs, and every watch without the
  flag, keep today's rules exactly (architect, within C4 and C5).
- Watch rows add `include_condition_failures` and the runtime-only
  `duplicate_condition_blocked_count`; lapsed rows add
  `include_condition_failures`; `counter_scopes` names the new count.
- The audit row of an `add` records `include_condition_failures`.

**Store.** The flag is kept in the watch sidecar as `condition_capture`
(sorted watch IDs, at most 40). It is written only while not empty, under the
slot model `trace-watch-sidecar-v2`; otherwise the slot is the exact v1 shape,
so a store that never set the flag is written byte for byte as 2.11.0 wrote
it. Shipped 2.11.0 treats a v2 slot as damage, and damage to either slot
resets the whole sidecar state. Clearing the flag therefore does not make a
downgrade lossless until later writes have replaced every v2 slot. A
downgrade while a v2 slot is present resets the sidecar state:
- lost: priority, renewal and lapsed records, the flag, and what only the
  sidecar holds (watches 11-20 and snapshot entries past the v1 index bounds
  of 200 snapshots and 32 MiB);
- kept and readable: the watches and snapshots in the v1 `index.json`.

Josh accepted this loss with disclosure, with no storage redesign (Q12,
2026-11-29).

The fixture (four watches, no sidecar overflow) and its shipped-code verdicts
are in `tests/fixtures/hamcp546_v2_11_0_trace_store_provenance.json`.

## Changes without a new tool (2.4.2-beta.16)

Apart from `get_statistics` and `get_state_runs` (above), the 2.4.2-beta.16
items add no tool, permission or add-on option. The catalog is 117 tools: 91
Engineering (66 native and 25 canonical) and 26 delegated reads, or 118 with
the optional `ha_config_get_yaml` enabled (27 delegated). Helper settings
(HAMCP-551) and trace watches (HAMCP-546) are in their sections above.

- **Trace gets (HAMCP-446).** `get_automation_trace`, `get_script_trace`
  and `get_trace_snapshot` add an optional `view` (`summary`, the default,
  or `full`), and the two trace gets add an optional summary `cursor`, a
  public input schema change. The default reply is a bounded summary with no
  variable values, service data or configuration; `view="full"` is the
  2.11.0 body byte for byte. `list_trace_snapshots` adds `include_path`, and
  `list_automation_traces` rows add `trigger` and `not_triggered`. No new
  Core read or route.
- **List paging (HAMCP-528).** `search_services`,
  `get_unregistered_entities`, `list_change_plans`, `get_backup_inventory`
  and `list_dashboards` add an optional `cursor` input, a public input
  schema change, and replies add `returned`, `total`, `has_more`,
  `next_cursor` and `page_limit_reason`, with the shared PC-1 cursor. The
  gateway refuses a present but invalid cursor on every tool with a
  continuation cursor before dispatch ("Invalid cursor argument."), and
  every such tool's audit record holds `<name>_present`, never the value.
- **`get_audit_log` (HAMCP-535).** Argument refusals are structured
  failures (`isError` false, `success` false, closed `error_code`,
  `details.field` and `details.reason`) instead of tool errors, and the
  audit record carries the closed code. The input schema is unchanged.
- **`get_helper_settings` page reasons (HAMCP-543).** `field_drift` and
  `options_truncated` follow the page's rows; request-wide reasons are
  unchanged. No schema change.
- **`get_history` oversize branch (HAMCP-539).** With a configured secret
  path, an oversize reply redacts it like the other branches; without one
  the reply is unchanged byte for byte.
- **`dashboard_integrity_analysis` (HAMCP-444).** On Core 2026.11.0 and
  2026.11.3 the default rules apply from a reviewed frontend profile, and
  the header reports `frontend_commit` and `default_rules_applicable`. Other
  Cores keep `source_gate_pending`. No new read.
- **Governed dashboard plans (HAMCP-548).** The raw and resulting
  configuration ceiling rises from 40,000 to 55,000 bytes; the artifact
  bound is unchanged. The plan-store bounds refuse as
  `CONFIGURATION_VALIDATION_FAILED` with `details.reason`
  `dashboard_artifact_storage_error` instead of the retryable
  `CHANGE_PLAN_STORAGE_ERROR`. No new write path.
- **`create_configuration_plan` helper types (HAMCP-346 increment 1).**
  `operations[].helper_type` accepts six more storage helper types and an
  optional `keep_current_fields`, a public input schema change. Every plan
  for a new type is refused with `pending_signed_registry_admission` until
  the owner signs `core.storage_collection_helper_configuration_operation`;
  the write path is dormant, with no fallback.
- **`rollback_change` (HAMCP-563).** The undo plan builder is bound to the
  verified fingerprint and refuses `CONFIGURATION_CONFLICT` before storing
  a plan when the target changed between reads. No schema change.

## Trace watch connection, skips and eviction (2.4.2-beta.15, HAMCP-431, HAMCP-524, HAMCP-389)

No new tool, route, permission, option or Home Assistant write. The
`set_automation_trace_watch` input schema is unchanged; its description and
its watch rows change.

- **One held connection (HAMCP-431).** The watch poller sends its
  `trace/list` and `trace/get` frames over one held, authenticated Core
  connection instead of one connection per frame. Every frame still passes
  the tick's Core dispatch gate, and a newly opened connection passes it
  again before its first frame. The connection is bound to the tick's Core
  generation. It closes after 600 s, when the generation changes, on an
  authorization failure, timeout, cancellation, transport or protocol error,
  when a tick has no Core authority or fails, when no watch is active, and at
  shutdown. `capture_automation_trace` keeps one connection per frame.
  `get_server_health` `trace_watches.session` reports `open`, `opened`,
  `frames` and `last_close_reason`.
- **Skips (HAMCP-524).** `skipped_polls` stays the stored lifetime count.
  Watch rows add runtime-only fields, never stored and reset at restart:
  `recent_skipped_polls` and `recent_skip_reasons` over the last hour
  (`core_authority_unavailable`, `core_authority_retired`,
  `tick_time_exhausted`, `trace_list_failed`, `trace_read_deferred`),
  `last_skipped_at` and `last_skip_reason`.
- **Eviction (HAMCP-389).** In `executed` mode a run that is not a failure
  never evicts a failure snapshot. When only failures are left it is not
  captured: outcome `failures_protected`, counted in `uncaptured_runs`. A
  failure is judged from the stored `script_execution` only. Watch rows add
  `recent_evicted_count` over the last hour and `churning` (true at 20 or
  more). `get_server_health` `trace_watches` adds `churning` (at most 10
  rows of `automation_id` and `recent_evicted_count`) and `churning_count`.

Output keys are added only; no key is removed or renamed.

## Changes without a new tool (2.4.2-beta.15)

Apart from `get_helper_settings` (above), the 2.4.2-beta.15 items add no
tool, permission or option. The catalog is 115 tools: 89 Engineering (64
native and 25 canonical) and 26 delegated reads, or 116 with the optional
`ha_config_get_yaml` enabled (27 delegated). Trace watches are above;
native dashboard search (HAMCP-447) and the `body_numeric_query` wording
(HAMCP-525) are in the `ha_search` row below.

- **List paging (HAMCP-425, HAMCP-432).** `search_entities`,
  `list_automations`, `list_devices`, `list_entity_registry` and
  `list_execution_tasks` add an optional `cursor` input (at most 2048
  characters, empty by default), a public input schema change. Replies add
  `has_more`, `next_cursor`, `page_limit_reason`, `omitted_oversized` and
  `omitted_ids`; `search_entities` and `list_execution_tasks` add
  `returned` and `total`. Cursors are signed, last one hour in one process,
  and are never echoed in a refusal (`INVALID_CURSOR`, `STALE_CURSOR`). A
  bare-object reply's largest top-level list gets the first-page bound.
- **`configuration_integrity_analysis` (HAMCP-492).** A compact page holds
  at most 24000 characters, with `clamp_reason` `compact_page_budget`.
- **`get_history_slices` (HAMCP-511, 527, 513, 517).** The provider changes
  from the delegated `ha_get_history` route to a native Core read
  (`core_history_period`, `data_providers` `["direct_ha_api"]`), with no
  fallback; the delegated `ha_get_history` read itself is unchanged. The
  tool name, arguments and reply keys are kept; the
  `history_slice_read` audit event is removed, and the new
  `read_busy` (409, retryable) refusal carries `details.scope`. Older
  cursors are stale (`provider_contract_changed`). The incident-log and
  Core-log read-in-progress refusals move to `read_busy`.
- **`get_audit_log` (HAMCP-518).** An optional `summary` input (a JSON
  boolean, default false) returns one bounded count summary of the current
  audit file instead of a page. It is a public input schema change,
  reviewed in `docs/AUDIT_LOG.md`. The tool's audit record adds `summary`
  (bool or `null`).
- **`ha_search` (HAMCP-522, 523, 520).** The area modes list only entities
  that have a state; every successful reply adds `metadata.warning_codes`;
  dead engine code is removed. No new source or route.
- **Governed dashboard plans (HAMCP-477, HAMCP-273, HAMCP-291).** Plan
  creation refuses a credential in the edit
  (`dashboard_contains_prohibited_sensitive_data`, at most 16
  `details.sensitive_paths`, no values), a pre-read over the response limit
  and a read-back that would not fit
  (`UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE`, 413, not retryable), before any
  plan or write. `dashboard_provider_identity_unavailable` adds
  `details.failure_category`. No limit is raised.
- **Plan effect data (HAMCP-542).** Credential fields are withheld from
  effect data, and every effect digest and fingerprint is an HMAC. Stored
  helper plans from earlier versions whose effect list has entries are
  removed at the first start, recorded in one counts-only
  `governance_effect_record_upgrade` audit record.
- **`rollback_change` (HAMCP-531, HAMCP-378).** It plans an undo for
  `input_boolean` and `input_number` helper changes, and rollback plans
  carry a new policy form. Old-form applied created-object rollback plans
  are not readable through `get_change_plan` and count in
  `list_change_plans` `projection_failures`.
- **Risk elevation (HAMCP-394, HAMCP-429).** A script-only evidence gap no
  longer raises a delete or disable plan's risk by itself; the dependency
  cap stays at 8.
- **Smaller output fixes.** `ha_eval_template` reports a successful render
  as complete (HAMCP-512); a Core-unavailable refusal names the provider and
  its Core capabilities (HAMCP-514); capability rows report `collision`
  consistently (HAMCP-515); batch lifecycle adds `limiting_reasons` and
  `gap_categories` (HAMCP-495); the reliability condition stop names only
  the step where the run stopped (HAMCP-321).
- **Refusals before dispatch (HAMCP-510, HAMCP-471).** Fixed gateway
  readers without an authorized parent request refuse with
  `provider_authority_changed`; strict JSON decoders refuse an overflowing
  exponent such as `1e999`.

## Automation trace list shape (2.4.2-beta.14, HAMCP-508 SI-5)

Breaking output change: `list_automation_traces` returns
`{"traces", "returned", "source_truncated", "retention"}` instead of a bare
header list. The headers in `traces` are unchanged, and the input
(`automation_id`) is unchanged. `retention` says the list is Core's stored
trace ring (default 5 per ring), so older runs are not listed. The tool still
sends only `trace/list`. See
[`docs/AUTOMATION_RELIABILITY_ANALYSIS.md`](docs/AUTOMATION_RELIABILITY_ANALYSIS.md).

## Read changes without a new tool (2.4.2-beta.14)

The items other than native search add no tool, route, permission, option
or write path. The native search row is the last one below.

- **`get_history` (HAMCP-502).** The same `GET /history/period/{start}` read
  now sends `end_time` (both bounds from one instant), so a window over 24
  hours is returned in full rather than as its first day. A full read sends
  `significant_changes_only=0`, so attribute-only changes are returned; a
  minimal read sends `1`. The incident history and logbook reads send
  `end_time` too, and the incident history coverage row says it reads
  significant changes only.
- **`get_error_log` (HAMCP-502).** A system log of 50 or more entries (Core's
  default ring) reports `system_log_retention_unknown`.
- **`automation_reliability_analysis` and trace watches (HAMCP-503).** A
  trace source whose ring may have evicted runs inside the lookback reads
  partial (`retention_limited`), from the `trace.stored_traces` value in the
  configuration the tool already reads. Trace watch rows add
  `retention_gap_polls` and `last_retention_gap_at`.
- **`get_server_health` (HAMCP-497).** Adds `server.build_sha` and
  `server.build_dirty`, the values `server_info` already reports, and
  `release_registry.last_refresh_at` and `refresh_interval_seconds`.
- **Core-bound refusals (HAMCP-498).** A Core-bound call refused while
  admitted Core authority is withdrawn and not yet restored returns
  `CoreCapabilityUnavailable` with `retryable` true and `reason_code`
  `core_authority_recovering`, naming the recovery state and next attempt,
  with `provider_dispatch_occurred` false. Every other refusal is unchanged.
- **Bounded reads (HAMCP-508 SI-1 to SI-4, SI-6, SI-7).** `list_automations`,
  `list_devices` and `list_entity_registry` add `returned`, `total` and
  `truncated`; incident correlation and `entity_dependency_analysis` report
  their caps as partial with withheld counts. Output keys only; the reads are
  unchanged.
- **`ha_search` (HAMCP-481, W1 to W7).** The provider changes from the
  delegated ha-mcp 9.2.0 tool to a native Engineering tool
  (`tools/search.py`, routing `engineering_native`, no fallback;
  `readOnlyHint` true, `destructiveHint` false). The name, arguments and
  reply keys are kept; the native schema appends one sentence to the
  `search_types` description (J3) and has its own pinned fingerprint
  (`47b15a3e…`), while the 9.2.0 Row 25 fingerprint is unchanged.
  - Reads (`search/core_contracts.py` `READS`): `GET /states`; the area,
    floor, label, entity and device registry lists;
    `config/entity_registry/get_entries` for aliases; `search/related` for
    graph references; and the storage helpers' `<domain>/list`, through
    four Core profiles (`core.basic_rest_read`,
    `core.basic_websocket_read`, `core.non_device_registry_read`,
    `core.direct_device_registry_read`). No automation, script or scene
    configuration is read through Core (S1).
  - Automation and script bodies (HAMCP-537, 2.13.0): read from the
    read-only configuration mount as saved (`search/config_files.py`,
    `core_contracts.CONFIG_FILES`): `configuration.yaml` and its includes,
    packages and blueprints, once per search, with no Core API call.
    `secrets.yaml` is never opened and `!secret` and `!env_var` are never
    resolved, so a secret's name can match and its value never can. Each
    body is tied to its loaded entity through the entity registry, scored
    (numeric values included), then dropped; `metadata.config_bodies` is
    `files_as_saved`. A failed read leaves those rows name-only
    (`not_searched` `body_source_failed`); a file item with no loaded entity
    raises the `config_files_differ` warning. A file item whose automation
    id or script key was withheld is never tied or shown and is counted as
    `not_searched` `body_id_withheld` (HAMCP-596, 2.14.0); that count is in
    file items, while `body_not_read` counts entities. An id or alias is
    withheld only when the global sanitizer changes it (a configured known
    secret, a credential pattern or a marker collision), the
    same standard as `list_automations`; a credential word in it does not
    withhold it (HAMCP-598); a script's key is its id and is judged the
    same way, and its body is searched when the key is shown. A literal secret in a body that is neither a
    configured known secret nor pattern-matched is not scrubbed from the
    match corpus, and `secrets.yaml` is not opened. Scenes are matched
    from their Core state attributes. Neither has a fallback.
  - Dashboards (HAMCP-447, 2.11.0 Lane B2): searched natively when
    `search_types` asks for them. The engine reads
    `lovelace/dashboards/list` and each chosen storage dashboard's
    `lovelace/config` (the default dashboard's under a fixed rule) through
    `core.dashboard_configuration_read`, which only such a search holds.
    It scores each body, then drops it. A YAML dashboard is never read
    (`not_searched` `yaml_dashboards_skipped`). A record carries
    `url_path`, `title`, the score and the match flags, never a body. A
    flow-helper record carries its `entry_id`.
  - Sub-calls: the flow-helper bucket (only, since HAMCP-537) comes
    from fixed pages of the delegated `ha_search`, which is
    internal-only (never listed, no `ha_mcp__ha_search`) and keeps its own
    Core requirement, `core.delegated_device_effective_area`. Pages are 150
    rows and step down to 30, 6 and 1 only when a page is too large; a scan
    stops at 20,000 rows, 300 page calls per bucket or 60 seconds. Without
    ha-mcp admitted that bucket is `subcall_not_admitted`.
  - A numeric-like query, or a helper probe that does not show a clean
    scrub, withholds body matching for the helper bucket
    (`body_numeric_query`, `body_scrub_degraded`, `body_scrub_unverified`).
    The pages are still read, and their rows are matched by name only, so
    `not_searched` there means the bodies were not matched (HAMCP-525).
  - Partial semantics: each bucket reports its own `partial_reasons`, and a
    failed sub-call affects only its bucket. No visibility filter
    (HAMCP-499).
  - Scoring (W6b, #519): the component route's tier scorer over the
    composed name, aliases, labels, device texts, area and floor; every
    entity row carries the composed `name`. Every entity search reads the
    device registry, and every query the area, floor and label registries;
    no new source (`test_the_reads_are_unchanged`).
  - Catalog: 114 tools, 88 Engineering and 26 delegated, unchanged by W6b
    and by W7 (#520, docs only).
  - Design: `docs/HAMCP_481_NATIVE_SEARCH_DESIGN.md` revision 5 (W7, #520)
    is the implementation record (§10).

## Automation run counts (2.9.1, HAMCP-476)

`get_automation_run_counts` is a native, read-only, Engineering-owned evidence
tool:
- category `evidence`, routing `engineering_native`, provider `engineering`,
  data provider `direct_ha_api`, policy `automation_run_counts_read_v1`
  (trust profile `automation-run-counts-read-v1`);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- mapped to `core.basic_rest_read` in the HAMCP-164 Core gate.

A run is one `automation_triggered` logbook row, which Core 2026.11.0 writes
only when the conditions pass and the action starts; failed-condition
triggers and runs the automation's mode dropped are not counted. The caller
names 1-10 automations (`automation_ids`, in request order; an ID with no
runs or no such automation counts 0 with a note) or asks for every
automation (`all_automations`: one `GET /api/states`, at most 200
automations, ranked by runs descending with ties by ID). The window is
`hours` back from `end_time` (default 24, at most 168) or `start_time` to
`end_time`; Core's bounds are exclusive.

Each batch of 10 is one logbook GET over the whole window. A body over a
logbook limit is split in halves, never below 60 seconds; the later half
starts 1 microsecond early and each row is counted by its own time, so a
split neither drops nor double-counts a run. Budgets: 8 GETs and 60 seconds
for named automations, 32 GETs and 120 seconds for all mode (sized from the
house's 115 automations, beta.40 findings). A spent budget or an unsplittable
window returns partial with `partial_reasons` and the uncovered automations
and intervals; their counts are lower bounds. Any other failure is an error.
Before any logbook read, a set whose worst-case reply would not fit the
response limit (60,000 characters, or a smaller `response_size_limit`) is
refused with `response_size_exceeds_bound`, which says to name up to 10 with
`automation_ids` instead; a success the response bound would still cut is
returned as the same error.
The tool adds one static tool (87 static on this branch).

## Security posture metadata (2.6.0, HAMCP-134)

`get_security_metadata` is a native, read-only, Engineering-owned evidence
tool:
- category `evidence`, routing `engineering_native`, provider
  `direct_home_assistant_security_metadata`, policy
  `bounded_security_metadata_read` (route `security_metadata_read_v1`);
- risk `read`, writes `none`, fallback `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- requires signed Core admission of `core.security_metadata_read` for Core
  2026.11.0. That profile is not signed yet, so the tool is listed but refuses
  on every Core until the owner signs it.

It sends only constant WebSocket payloads, each at most once:
`auth/current_user`, `config/auth/list`, `http/config`, `get_config`,
`homeassistant/expose_new_entities/get` (one per known assistant),
`assist_pipeline/pipeline/list`, `conversation/agent/list` and `get_panels`.
No Supervisor request is made, and no token, session, MFA or user mutation
command is ever built. The projection is privacy-conservative and passes the
shared sanitizer under a fixed byte cap. A field the source does not provide
is reported as `not_provided` and never inferred. The tool adds one static tool
(84 static on this branch).

## YAML template and script dependency coverage (HAMCP-264)

No tool, descriptor or input schema changes. The reviewed YAML reader gains a
`dependency_index` purpose (`YAML_READER_PURPOSES`): fixed `configuration.yaml`
paths `template`, `script`, `homeassistant.packages` and `homeassistant`, its
own audit event `dependency_index_yaml_read`, the same single admitted
`ha_config_get_yaml` route, and no new upstream tool, route, write, fallback
or forwarding. Each purpose refuses any path outside its own set before
dispatch (`configuration_definitions` cannot read `script`; `dependency_index`
cannot read `sql`, `group`, `sensor` and the other definition paths).
`entity_dependency_analysis`, `change_impact_analysis` and plan disclosures
(`global_source_consumers`, informational and outside every plan hash) gain
template and YAML script rows, at most `partial`; `!secret`/`!env_var` are
never resolved or emitted; UI template helpers stay unread.
`configuration_integrity_analysis` keeps template `not_supported`.
`application.py` wires the dependency provider's reader to
`yaml_config_reader(purpose="dependency_index")` with the shared audit; without
an admitted catalog both rows are `unavailable`.

## Installed-only Marketplace inventory (2.5.0, HAMCP-290)

`get_marketplace_inventory` is a native, read-only, Engineering-owned evidence
tool:
- category `evidence`, routing `engineering_native`, provider
  `direct_home_assistant_marketplace`, policy
  `bounded_marketplace_inventory_read` (route `marketplace_inventory_read_v1`);
- risk `read`, writes `none`, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- requires signed Core admission of `core.marketplace_read`. That profile is
  not signed in 2.5.0, so the tool is listed but refuses on every Core until
  the owner signs it after 2.5.0 merges.

It lists and searches installed repositories only, through the constant
WebSocket command `marketplace/repositories/list`. The single fallback is
`hacs/repositories/list` on the same connection, used only when Core answers
that command with error code exactly `unknown_command`. Results are paged and
sanitized, and they name the backend that answered. The tool never lists
uninstalled catalog repositories and reaches no management command.

The delegated ha-mcp `ha_get_hacs_info` read is retired (Josh decision,
2026-11-08). It is never exposed or dispatched on any reviewed ha-mcp release,
with no alias and no fallback. The gateway withholds it with the disposition
`retired_delegated_read`. The catalog is 82 static + 28 delegated = 110 on the
exact ha-mcp 8.5.0 component capture, and 82 + 27 = 109 on stock 8.6.0. See
[HAMCP_290_MARKETPLACE_READ_DESIGN.md](docs/HAMCP_290_MARKETPLACE_READ_DESIGN.md).

## Stuck governance record inspection (2.4.1-beta.63, HAMCP-253)

`inspect_governance_record` is a native, read-only governance tool:
- category `governance`, routing `engineering_native`, provider
  `engineering`, operation class `governance_record_inspection`;
- risk `read`, fallback none, additive;
- annotations `readOnlyHint` true, `destructiveHint` false,
  `idempotentHint` true and `openWorldHint` false;
- Core-independent (`CORE_INDEPENDENT_LOCAL_STATE`): no signed profile,
  upstream admission or Home Assistant request.

It returns bounded metadata for one exact change plan or execution task,
including records that `get_change_plan` refuses. It never returns
proposed configuration, targets, notes, principals or tokens. Events are
bounded to 64 rows, and truncation is reported.

Acknowledgement is **not** an MCP tool: the Engineering MCP connector
exposes no acknowledgement tool, and an authenticated Home Assistant
administrator browser session on the Ingress approval panel (`/records`) can
acknowledge. Each request passes the per-request administrator check (a
read-only `config/auth/list` role lookup in Core, the only Home Assistant
call on that path) and a one-shot CSRF token. An effective decision requires
an enabled, writable audit destination, checked before the ledger is
opened: it is appended to Engineering's own
acknowledgement ledger and takes effect only once its audit event is
durably written. Inspection and the ledger operations make no Home Assistant
call and no provider dispatch, never change the record and never affect
execution. The catalog is 80 static
+ 28 delegated = 108 (109 with the optional YAML reader). See
[HAMCP_253_STUCK_RECORD_ACKNOWLEDGEMENT_DESIGN.md](docs/HAMCP_253_STUCK_RECORD_ACKNOWLEDGEMENT_DESIGN.md).

## Scene, group and dashboard dependency coverage (2.4.1-beta.55, HAMCP-227)

No tool, descriptor or input schema changes. `entity_dependency_analysis`
and `change_impact_analysis` stay read-only and merge a diagnostic partition
outside the governance-bound index. Scenes and groups reuse the states
already read (`direct_ha_api`, no request). Dashboards use only the reviewed
`list_dashboards` and analysis read path (`upstream_dashboard`), under the
build's authority and a `core.dashboard_configuration_read` lease, with one
audited child request per dispatch, no fallback and no write. Templates are
deferred (HAMCP-264). An unread partition row is attributed to `none`.
One 6 s deadline bounds the dashboard list and reads. Impact cursors are
bound to the visible partition (`stale_cursor`,
`diagnostic_evidence_changed`). The
catalog count is the base's (79 static; 107, or 108 with the YAML reader).

## Scene configuration edit, inactive (2.4.1-beta.53, HAMCP-071)

`create_scene_configuration_plan` is a native governed planning tool:
- category `governed_configuration`, routing `engineering_native`,
  operation class `proposal`;
- risk `scene_configuration_write`;
- provider `direct_home_assistant_scene_configuration`
  (`direct-ha-exact-scene-configuration-v1`);
- policy `governed_scene_configuration_proposal`, with approval policy
  `standard_admin_or_elevated_for_protected_members`;
- fallback none, external approval required;
- annotations `readOnlyHint` false, `destructiveHint` false,
  `idempotentHint` false and `openWorldHint` false.

It requires only the new runtime-only profile
`core.scene_configuration_operation`. The signed registry (sequence 14)
does not name that profile, so the tool refuses
`pending_signed_registry_admission` before any read, request or
persistence.

Once admitted, one plan sends one
`POST /api/config/scene/config/{config_id}` carrying the full proposed
configuration without `id`. Only `name`, `icon` and `entities` may change;
everything else is sent exactly as stored. The plan verifies through the
scene-config GET, `config/entity_registry/list` and `get`, and the loaded
scene's state.

The capability declares `scene_activation` `never`, `ui_managed_only`,
`create_supported` false, `delete_supported` false and one scene per plan.
Rollback is a separately approved restore plan. The catalog is 79 static +
28 delegated = 107 (108 with the optional YAML reader). See
[HAMCP_071_SCENE_CONFIGURATION_DESIGN.md](docs/HAMCP_071_SCENE_CONFIGURATION_DESIGN.md).

## Dashboard metadata, inactive (2.4.1-beta.50, HAMCP-106)

`create_dashboard_metadata_plan` is a native governed planning tool:
`engineering_native`, operation class `proposal`, risk
`dashboard_metadata_write`, provider `direct_home_assistant_dashboard_metadata`
(`direct-ha-exact-dashboard-metadata-v1`), policy `standard_admin`, fallback
none, external approval required. It requires
`core.dashboard_configuration_read` and the new runtime-only profile
`core.dashboard_metadata_operation`. The signed registry (sequence 14) does
not name that profile, so the tool refuses
`pending_signed_registry_admission` before any read, request or persistence.

Once admitted, one plan sends one `lovelace/dashboards/update` by
`dashboard_id`, carrying only the requested `title`, `icon`,
`show_in_sidebar` and `require_admin`. It verifies through
`lovelace/dashboards/list` with the content fingerprint unchanged. Rollback
is a separately approved restore plan. Storage dashboards only;
`"lovelace"` is refused. The catalog is 78 static + 28 delegated = 106
(107 with the optional YAML reader). See
[HAMCP_106_DASHBOARD_METADATA_DESIGN.md](docs/HAMCP_106_DASHBOARD_METADATA_DESIGN.md).

## Baseline capture final fence (2.4.1-beta.48, HAMCP-248)

`capture_automation_baseline` keeps its routing, provider, policy,
`risk=read`, writes `none`, input schemas, descriptors and Core commands. Its
websocket reads, including the handshake reads, answer a PING with a PONG
echoing the peer's payload and skip an unsolicited PONG, at most four control
frames per read (owner decision, Josh, 2026-10-29, replacing "Unexpected/control
frames are refused, not automatically ponged"). Output change, additive: five
fixed `details.reason` / `final_fence_reason` values, `connection_closed` and
`transport_error` (retryable) and `unexpected_frame`, `protocol_error` and
`control_frame_limit` (nonretryable), all `analysis_unavailable`, replacing
`source_unavailable` or `malformed_response` for those websocket outcomes.

## Baseline compare and resume usability (2.4.1-beta.45, HAMCP-235)

`capture_automation_baseline` and `compare_automation_baselines` keep their
routing, provider, policy, `risk=read`, writes `none`, input schemas and
descriptors. No Core command, read or write is added; the final fence issues
the same five reads, identity reads first. Output changes are additive:
`caveats` on comparisons (installation identity, authority continuity,
non-atomic capture, stated once instead of per-row `UNKNOWN` reasons, owner
decision Josh option a), `timed_out` on timed-out rows from either capture,
`details.resume_changes` (fixed categories) on resume refusals, and the
diagnostics `final_fence` value `identity_only`, `final_fence_reason`,
`first_fence_installation_id` and `final_fence_reserve_seconds`. Resume
compares only the installation anchor, the configuration ids and their
entities; a new authority generation is recorded as drift, not refused.
Inherited rows keep their own capture's anchor. By owner decision D4 (Josh,
2026-10-28) a base with no installation anchor (a beta.44-or-earlier capture
whose final fence failed) is refused with the category
`installation_anchor_missing` before any read, with nothing stored. The final
fence's reserve covers its identity reads (twice their measured time, 5–15 s);
configuration reads end where it starts. Identity drift, authority loss and
access denial still refuse with nothing stored.

## Core authority withheld itemization (2.4.1-beta.44, HAMCP-242)

`get_server_health` keeps its routing, input schema, `risk=read` and writes
`none`. Its `home_assistant_core_authority` block gains
`withheld_capabilities` (one `{capability_id, disposition, reason_code,
affected_tools}` entry per withheld profile, sorted, at most 64),
`withheld_capabilities_truncated` and `count_semantics`. Every string value
in a `withheld_capabilities` entry is a fixed-vocabulary identifier from
Engineering's code; `affected_tools` names Engineering static tools from the
reviewed requirement table only. The block's other fields include validated
HA-observed versions, counters, timestamps and registry state, and are not
covered by that list-only claim. The list derives from the published
generation, with no new Core, Supervisor or upstream call and nothing
persisted. A list that disagrees with the counts degrades only this block
(`projection_degraded`, `core_authority_projection_inconsistent`); the call
still succeeds. No tool is added, so the catalog count is the base's.

## Host journal one-token user:pass@host (2.4.1-beta.43, HAMCP-234 step 2)

`get_incident_logs` keeps its routing, provider, policy, `risk=read`,
writes `none` and its input schema (`calibration` included; a test now reads
it from the served `tools/list`). In the host journal path only,
`user_pass_host` is read as one contiguous token in the normal form and in
each raw token (split at the raw ASCII whitespace of the text as given) as
given and after each round of its own percent-decode, at most four rounds,
each stage normalized before its whitespace is removed (R3-H1, fixed), so
whitespace that decoding or normalization introduces within one raw token
never splits it, with literal or encoded `:` and `@`; non-ASCII whitespace
no longer splits a raw token. It is not read in the squashed form; every
other rule is unchanged. A calibration's `rule_ids` lists 44 ids. No tool is
added, so the catalog count is the base's.

Residual: raw ASCII whitespace (U+0009–U+000D, U+0020), journal mode,
scheme-less only; disclosed residual, accepted by Josh 2026-10-28. A
scheme-less `user:pass@host` split that way is shown in the journal, although
Python's proxy parser (`urllib.request._parse_proxy`) accepts a literal space
inside a password (verified offline); `http`, `https` and `socks5` forms stay
withheld (`credential_url`).

Known limitation: journal final screening has no total-time bound and runs on
the event loop. A maximum-size pathological read (255 × 16,384-byte messages)
took about 408 s on c371c739 (404.877 s screening, 408.577 s call; no deadline
flag; every field fully screened, no unscreened output). The missing bound
predates beta.43; the D320-H1 correction made the slow shape about 1.5x slower
than c0789386. Tracked as HAMCP-240.

## Host journal rule names, calibration and levels (2.4.1-beta.42, HAMCP-234)

`get_incident_logs` keeps its routing, provider, policy, `risk=read` and
writes `none`. Its input schema gains one optional strict boolean,
`calibration`. With it, the tool returns per-source counts only (scanned,
shown, withheld, and withheld and matched per fixed rule id), for host
journal sources only, and never an entry or text. A withheld journal row
gains `withheld_rules`, with fixed rule ids. `supervisor` and `addon:<slug>`
levels are parsed from known formats (`level_basis: parsed_text`). The
description no longer says a manager role is needed. What is withheld is
unchanged. No tool is added, so the catalog count is the base's.

## November Core batch built inactive (2.4.1-beta.41, HAMCP-232, HAMCP-145)

Four `engineering_native` tools, each requiring a new runtime-only Core
profile that the signed registry (sequence 14) does not name, so each
refuses `pending_signed_registry_admission` before any read, request or
persistence. `create_helper_options_plan` (governed write plan,
`core.config_entry_helper_options_operation`) edits existing UI-created
template, filter and statistics helpers through their config-entry options
flow: one held submit per child of the complete intended options set, and
every flow it opens is aborted on every exit. `create_input_select_option_plan`
(governed write plan, `core.typed_input_select_option_operation`) sends one
`input_select.select_option` for one exact entity. `list_script_traces` and
`get_script_trace` (reads, `core.script_trace_read`) send only `trace/list`
and `trace/get` with `domain: "script"` and leave through the HAMCP-225
trace exit. No delegated provider and no fallback. The catalog is 77 static
+ 28 delegated = 105 (106 with the optional YAML reader). See
[HAMCP_232_145_HELPER_OPTIONS_AND_SELECT_DESIGN.md](docs/HAMCP_232_145_HELPER_OPTIONS_AND_SELECT_DESIGN.md).

## Automation trace snapshots (2.4.1-beta.39, HAMCP-225)

Four `engineering_native` tools, no delegated provider, no fallback, no Home
Assistant write. `capture_automation_trace` (risk
`engineering_evidence_write`) sends only `trace/list` and `trace/get` with
`domain: "automation"` and requires `core.automation_trace_read`; it writes
sanitized snapshots to the Engineering-local `trace-snapshots-v1` store.
`list_trace_snapshots` and `get_trace_snapshot` are core-independent local
reads with caller-bound cursors. `set_automation_trace_watch` (`add`,
`remove`, `list`, and since HAMCP-296 `renew`) is core-independent local
state: no plan or approval, an audited add, remove, renew, reinstate or
displacement, at most 20 watches (HAMCP-296; `index.json` keeps the v1
bound of 10; each watch keeps at most 20 snapshots inside a 400-snapshot,
100 MiB watch reservation of the 500-snapshot, 128 MiB store; watches
11-20, lifecycle rows and snapshot entries past the v1 `index.json` bound
of 200 and 32 MiB live in one sidecar state kept in two slot files bound
to the exact `index.json` bytes, so both commit as one transaction); the
separately gated poller
issues the same two read commands every 30 seconds. `get_automation_trace`
keeps its input schema and now passes the shared trace sanitizer, which
applies the shared `credentials.screen` to every string and key first. The
catalog is 72 static + 28 delegated = 100 (101 with the optional YAML
reader). See
[HAMCP_225_226_228_AUDIT_TOOLING_DESIGN.md](docs/HAMCP_225_226_228_AUDIT_TOOLING_DESIGN.md).

## Host journal incident-log sources (2.4.1-beta.38, HAMCP-224)

`get_incident_logs` keeps its routing (`engineering_native`), provider
(`supervisor_incident_logs`), policy (`incident_window_journal_read_v1`),
`risk=read`, writes `none` and input schema. `core` and `addon:self` still
use the two fixed Supervisor routes. `supervisor`, `host`, `host:<category>`
and `addon:<slug>` are no longer `authority_not_granted`: they are read from
the host journal the Supervisor mounts read-only with `journald: true`,
through a `ctypes` reader of 14 fixed `libsystemd` symbols and 9 fixed
fields. No `manager` route is called and no role changes. A
credential-looking journal field is withheld whole by the
configuration-definitions screen (`credentials.screen`), and the result is
partial; journald off or
unreadable is `unavailable` with its reason. Only the tool description and
the capability justification text change. The catalog is still 68 static +
28 delegated = 96 (97 with the optional YAML reader). See
[HAMCP_224_HOST_JOURNAL_DESIGN.md](docs/HAMCP_224_HOST_JOURNAL_DESIGN.md).

## Automation and script deletion, inactive (2.4.1-beta.35, HAMCP-155)

`create_configuration_delete_plan` is a native governed planning tool:
`engineering_native` routing, governed configuration, no delegated provider,
no fallback. It only creates a plan; dispatch is the existing external
approval plus `apply_change_plan`. 1-8 `{resource_type: automation|script,
target_id}` deletions, ordered and non-atomic, stopping on the first
failure; no free-text target field.

Each deletion requires the runtime-only Core profile
`core.configuration_delete_operation`, which the signed registry (sequence
12) does not reference. Every call is refused with
`CoreCapabilityUnavailable` / `pending_signed_registry_admission` before any
Home Assistant read, with no plan stored; capabilities and health show the
same status. Once admitted, the only write is one no-body config `DELETE`
per child, sent by the dedicated gateway method; the generic configuration
write and `create_configuration_plan` still refuse `delete`, legacy
`delete_automation` stays prohibited and upstream `ha_config_remove_*` stays
unrouted. Verification is proof of absence; rollback recreates the exact
pre-image under a new approved plan. The catalog is 68 static + 28
delegated = 96 (97 with the optional YAML reader). See
[HAMCP_155_GOVERNED_DELETION_DESIGN.md](docs/HAMCP_155_GOVERNED_DELETION_DESIGN.md).

## Label create, edit and assignment, inactive (2.4.1-beta.34, HAMCP-165)

`create_label_plan` is a native governed planning tool: `engineering_native`
routing, no delegated provider, no fallback. It only creates a plan; dispatch
is the existing external approval plus `apply_change_plan`. 1-8 ordered
`create` or `update` operations over a label's `name`, `color`, `icon` and
`description`, each optionally assigning the label to exact registered
entities through the signed HAMCP-069A `entity_registry_metadata` path.
Labels are never deleted (HAMCP-155).

Its resource type `label_registry_entry` requires the runtime-only Core
profile `core.label_registry_operation`, which the signed registry
(sequence 12) does not reference. Every call is refused with
`CoreCapabilityUnavailable` / `pending_signed_registry_admission`, with no
plan stored and no provider contact; the governance service checks admission
first. Capabilities and health show the same status. The release activates
nothing new; it switches on with the sequence-13 signing. The catalog is 67
static + 28 delegated = 95 (96 with the optional YAML reader). See
[HAMCP_165_LABELS_DESIGN.md](docs/HAMCP_165_LABELS_DESIGN.md).

## Read-only configuration definitions (2.4.1-beta.33, HAMCP-132 slice 2)

`get_configuration_definitions` is native read-only evidence:
`engineering_native` routing, `risk=read`, policy
`configuration_definitions_read_v1`, no fallback.

For up to 50 entity IDs and/or whole integrations from a closed set of twelve,
it reads:
- `configuration.yaml` paths `template`, `sql`, `group`, `utility_meter`,
  `sensor` and `binary_sensor`, only those the request needs, plus
  `homeassistant.packages` and, only to classify a missing packages key,
  `homeassistant`. These go through the admitted YAML reader's new fixed
  `configuration_definitions` gateway purpose: attributed, audited as
  `configuration_definitions_yaml_read`, with no caller-selected path;
- REST `GET /api/states` (availability only) and `GET /api/config`
  (`components` only);
- WebSocket `config/entity_registry/list` and `entity/source`;
- `config_entries/get` for a closed domain;
- `manifest/get` for `ha_mcp_tools`.

It returns:
- each definition as a positive allowlist projection;
- the match method: `exact_config_entry`, `exact_unique_id`, `heuristic`
  with `high`/`medium`/`low` confidence, `ambiguous`, `unmatched` or
  `not_applicable`;
- a per-entity unavailability diagnosis;
- a Core-only capability block for the `ha_mcp_tools` component.

What it never does:
- return `db_url` (in any position), credential keys, credential URIs
  inside text, reference names or unrecognized keys;
- follow `!include`, packages or labelled keys (it discloses them and
  reports partial);
- read UI-created definitions. They are listed as
  `definition_not_readable_without_flow`;
- call any `ha_mcp_tools/*` command (owner decision, 2026-10-21).

A unique ID that Home Assistant's YAML 1.1 loader could read differently is
never an exact match, and ambiguity rules are identical from both sides.
Diagnosis never claims `definition_absent` after a YAML source gap or
`entity_level` without a dependency check, nor after an unexpanded template
blueprint. A malformed source value, a malformed registry identity included,
invalidates only its item and is never matched.

Config entry titles are shown through an allowlist: the whole original title,
never a truncated one, is shown only when it is printable ASCII within 255
characters with no `@`, `://`, password-like `key=value`, known secret or
credential text. Anything else is `[withheld:credential_text]` or
`[withheld:unverifiable_text]` and the report is partial; an ordinary
non-ASCII title is withheld by design.

A YAML-projected string or key with an invisible, format or control
character, literal or percent-encoded, is withheld whole as
`[withheld:unverifiable_text]`, never screened and shown. Every other
YAML-projected string is screened for credential text in two forms
(correction batch 4): its canonical form and that form with every
whitespace and line-control character removed, so whitespace inside a
credential, literal or percent-encoded, cannot hide it. Either form matching
withholds the original value whole as credential text. Tab, line feed and
carriage return stay displayable, so an ordinary multi-line template is
shown and the report stays complete. Any withheld form
anywhere in the final envelope makes the report partial, with a bounded
`withheld:<item>` omission per affected item. The one exception is a fixed
policy redaction, not missing evidence (owner decision, Josh, 2026-10-22): a
SQL definition's own `db_url` is always replaced with
`{"redacted_by_policy": "database_url"}` and, through an explicit allowlist
inside that same scan (SQL `fields.db_url` only), does not make the report
partial. A `db_url` anywhere else, a credential in any other SQL field, or a
policy-shaped value from configuration is still withheld and partial.
Nothing is derived from a withheld input (owner decision, Josh,
2026-10-22): a withheld name, key or unique_id input yields no derived entity
ID, generated unique ID, dependency, definition-ID key or legacy candidate,
and is listed as withheld, so the report is partial. The Core-observed entity
ID of an exact registry match is Core's data and is not withheld (owner
decision, 2026-10-22): an entity that Home Assistant itself named from a
credential-bearing string shows that entity ID; rename the entity in Home
Assistant.

At a single exit point every key and string of the final envelope (titles,
metadata, reasons, omissions included) is screened for credential text and
withheld as `[withheld:credential_text]`, making the report partial (the
checks read a bounded confusable fold of the canonical text); the
envelope is then sanitized once, with the known secrets. It is mapped in the HAMCP-164 Core gate (`core.basic_rest_read`,
`core.basic_websocket_read`, `core.non_device_registry_read`). Arguments are
validated before the SDK, and the audit carries counts only. There is no
write, reload, flow or service-call path and no new batch-allowlist shape.
The catalog is 66 static + 28 delegated = 94 (95 with the optional YAML
reader).

## Entity enable/disable and voice exposure, inactive (2.4.1-beta.31, HAMCP-069B)

`create_entity_availability_exposure_plan` is a native governed planning tool:
`engineering_native` routing, operational administration, no delegated
provider, no fallback. It only creates a plan; dispatch is the existing
external approval plus `apply_change_plan`. One operation (`disable`,
`enable`, `expose`, `unexpose`) over 1-8 exact registered entities; `assistant`
is `conversation` or `cloud.google_assistant` (Alexa refused); no free-text
field.

Its resource types `entity_registry_availability` and
`entity_assistant_exposure` require the runtime-only Core profiles
`core.entity_registry_availability_operation` and
`core.entity_assistant_exposure_operation`, which the signed registry
(sequence 12) does not reference. Every call is refused with
`CoreCapabilityUnavailable` / `pending_signed_registry_admission`, with no
plan stored and no provider contact; capabilities and health show the same
status. The catalog is 65 static + 28 delegated = 93 (94 with the optional
YAML reader). See
[HAMCP_069B_ENABLE_EXPOSE_DESIGN.md](docs/HAMCP_069B_ENABLE_EXPOSE_DESIGN.md).

## Read-only incident logs and continuable history (2.4.1-beta.30, HAMCP-131)

`get_incident_logs` and `get_history_slices` are native read-only evidence:
`engineering_native` routing, `risk=read`, writes `none`, no fallback.

`get_incident_logs` reads only two fixed Supervisor routes through HAMCP-200
typed routes: `GET /core/logs` and `GET /addons/self/logs`, with a gatewayd
`Range: entries=...` header. The window is at most 7 days (6 hours before
HAMCP-751). Per call it makes
at most 24 requests (16 per source) and downloads at most 1 MiB.
`supervisor`, `host` and other add-on sources need Supervisor role `manager`.
They are reported `unavailable` with `authority_not_granted`, the pinned role
pattern and zero requests. An add-on slug must be one validated path segment.
The tool is classified Core-independent (Supervisor only), beside
`get_core_log_history`.

`get_history_slices` reads only through the admitted delegated
`ha_get_history` route (ha-mcp 8.5.0 or 8.6.0), using a new fixed gateway
`history_reader`. Engineering builds every argument: one entity, absolute UTC
slice bounds, ascending, minimal, offset and limit. The window is at most
7 days, and each call makes at most 12 upstream calls. It never uses the native
`get_history` tool. It is mapped to `core.basic_rest_read` in the HAMCP-164
Core gate.

Each tool sanitizes its complete response once, at a single exit point, with
the known secrets; a redaction makes the result partial. Cursors are
HMAC-signed and process-keyed, and continuity breaks are refused as stale. The
catalog is 64 static + 28 delegated = 92 (93 with the optional YAML reader).
See [HAMCP_131_INCIDENT_LOGS.md](docs/HAMCP_131_INCIDENT_LOGS.md).

## Read-only recorder settings and unregistered entities (2.4.1-beta.27, HAMCP-132)

`get_recorder_settings` and `get_unregistered_entities` are native read-only
evidence: `engineering_native` routing, `risk=read`, no fallback.

`get_recorder_settings` reads:
- `configuration.yaml` paths `recorder`, `homeassistant.packages` and,
  only to classify a missing packages path, `homeassistant`, through the
  admitted YAML reader's new fixed `yaml_config_reader` gateway route (at
  most three delegated reads, attributed and audited, no caller-selected
  path);
- Core WebSocket `recorder/info`;
- for up to 50 entities, a batch of `recorder/entity_options/get`.

It reports each setting with its origin. A Core default is used only when
every source that could set the key is complete; otherwise the setting is
`unknown` with a reason. It also reports the filters with Core's filter case,
the runtime state, and Core's per-entity answer beside the computed filter,
with `filter_drift` on disagreement. `db_url`, reference names and
unrecognized keys are never returned. A value whose YAML 1.1 readings would
change Core's verdict is `parser_dependent`, never `fails_core_schema`.
A plain integer is definite, with the standing numeric-spelling disclosure,
and a quoted string is a definite string.
Without the YAML reader admitted, the tool still reports runtime and Core's
entity answers, as partial. Each tool sanitizes its complete response once,
with the known secrets, at a single exit point.

`get_unregistered_entities` makes zero delegated calls. It reads:
- REST `GET /api/states`;
- `config/entity_registry/list`;
- `entity/source`;
- a batch of `search/related` with `item_type: entity`.

It reports the platform, a directly written state, the config entry
(`ambiguous` when more than one) and `definition_location:
not_determinable`.

Both tools are mapped in the HAMCP-164 Core gate. The batch allowlist adds
exactly two shapes, each with a strict entity-ID pattern. There is no write,
purge, reload, flow or service-call path. The catalog is 62 static + 28
delegated = 90 (91 with the optional YAML reader). See the
[implementation notes](docs/HAMCP_132_SLICE1_IMPLEMENTATION_NOTES.md).

## Read-only backup inventory (2.4.1-beta.24, HAMCP-130)

`get_backup_inventory` is native read-only evidence: `engineering_native`
routing, `direct_ha_api` data, `risk=read`, no fallback and zero delegated
calls. It makes exactly two fixed Core WebSocket reads, `backup/config/info`
then `backup/info`, under the existing admin authority and the HAMCP-164
`core.basic_websocket_read` gate. It reports backups, the newest full backup,
storage locations, confirmed off-site copies, automatic-backup schedule,
retention and last result, recent failures and nine threshold-stated health
signals, and is `partial` with per-field reasons when anything cannot be
read. Each signal names the inputs it depends on and is `unknown` when any of
them is unreadable. The encryption key is never returned; when it cannot be
positively read, every name and error text is withheld and free-form
identifiers are aliased. An `unknown` signal always has
`evidence_complete: false`, invalid lists are `null`, and the omission ledger
is exactly bounded with a full reason count. A transformed (encoded or split)
copy of a known key is an accepted residual (`docs/SECURITY.md`). There is no
create, restore, delete, download or settings path. The catalog is 60 static + 28 delegated = 88
(89 with the optional YAML reader). See the
[design](docs/HAMCP_130_BACKUP_INVENTORY_DESIGN.md).

## Optional reviewed YAML configuration reader (2.4.1-beta.16, HAMCP-162)

`ha_config_get_yaml` is a delegated, read-only, closed Engineering wrapper
over ha-mcp's tool of the same name. It reads one mapping-key path of
`configuration.yaml` only:
- Engineering sends a fixed argument shape with `include_content: false`.
- Every other file and every credential-shaped path is refused before any
  upstream call.
- Values are projected through key-path, connection-string and
  credential-text redaction, with typed `!secret`/`!env_var` reference-name
  markers. Redaction markers are trusted by registry identity only, and
  marker-shaped upstream text is neutralized (H3).

It is an optional reviewed tool:
- admitted only on an exact complete-descriptor binding for ha-mcp 8.4.3
  and 8.5.0, with an explicit disposition for every registry version;
- excluded from the stock order fingerprint, stock admission and signed
  selections.

`ha_list_files` and `ha_read_file` are reviewed and never exposed. The
catalog is 59 static + 29 delegated = 88. There are no plans, approvals,
Engineering writes, service calls or physical execution. The one accepted
dependency (K1) is that the first call may make the ha-mcp component call
`POST ha_mcp_tools/get_caller_token` and persist the admin caller token. See the
[design](docs/HAMCP_162_YAML_READER_DESIGN.md) and the
beta.16 notes (`V2_4_1_BETA16_RELEASE_NOTES.md`, deleted by HAMCP-437).

## Source-only Alarmo inspector addition (2026-09-27)

`get_integration_inspection` is native read-only evidence, orchestrated by
Engineering with `direct_ha_api` data, zero delegated feature calls and no
fallback. Eight closed command variants permit nine sequential reads. The
source catalog on the beta.10 baseline is 56 static + 25 delegated = 81; previous descriptors are
unchanged. Existing signed authority withholds the added metadata read profile.
At that release, `ha_get_integration` remained mixed/requires-wrapper and
unexposed. Since 2.4.1-beta.7 (HAMCP-129) it is exposed only through the closed
Engineering platform wrapper: list mode, `include_options=false`, no options
flow, and a positive output allowlist. The Alarmo inspector does not use it.
This adds no plans, approval or physical execution. See [contract](docs/INTEGRATION_INSPECTION.md).

## Purpose

This document classifies every tool currently exposed by the custom HA MCP Engineering Server against the project's intended role: engineering analysis, governance, verification, and documentation that complements the standard `ha-mcp` server.

## Phase 3A provider routing overlay

Lifecycle classification and provider routing answer different questions. The existing
`native`, `transitional`, `delegated`, and `deprecated` labels remain unchanged. The
central routing policy maps all 40 beta tools to these execution/evidence routes:

| Route | Existing tools/capabilities |
| --- | --- |
| `engineering_native` | server/capability diagnostics, audit, plan creation/risk, plan reads/list/approval |
| `standard_mcp_preferred` | ordinary execution/reload pending exact upstream coverage |
| `direct_ha_required` | automation config, traces, blueprint source, config check, governed apply/verification/rollback |
| `transitional_direct` | bounded entity search, exact entity/area/service-catalog reads, template/history/logbook/error log, list automations/devices/entity registry/blueprints; legacy upsert is classified here but denied without a read policy |
| `upstream_dashboard` | read-only dashboard inventory and exact dashboard configuration evidence through one fixed upstream tool |
| `prohibited` | ungoverned destructive automation deletion in the target architecture and secret-bearing diagnostics |

Beta 8 preserves every public schema but enforces the routing overlay at runtime.
Delegated calls return a structured provider-unavailable result while Standard MCP is
unavailable. `delete_automation` fails closed as prohibited; `call_service` and
`reload_domain` cannot silently execute through direct HA. Transitional calls use only
the explicit direct-HA allowlist and record their provider.

Beta 9 corrects the remaining capability-truth mismatch. `get_entity`, `list_areas`,
`search_services`, and `list_services` are lifecycle `transitional`, route
`transitional_direct`, and identify `direct_ha_api`. Standard HA MCP's Assist surface
does not provide their exact semantics; `GetLiveContext` is not substituted. The four
policies are read-only and do not authorize service execution, reload, deletion, or any
physical action.

RC2 adds only `search_entities` to that explicit direct-read set after deployed
acceptance exposed an immediate `provider_unavailable` routing failure. Policy
`bounded_entity_state_search` permits one read-only `/states` inventory, validated
query/domain/limit input, deterministic slim results, and explicit truncation. It
does not enable Standard HA MCP transport or any fallback.

RC3A adds `list_dashboards` and `get_dashboard_config` as beta-native read tools
routed only to `upstream_dashboard`. That adapter allowlists
`ha_config_get_dashboard` and validates exact identity/version, the complete
input schema, reviewed safety annotations, and a security-relevant contract
projection before constructing either approved non-screenshot call shape.
Exact configuration evidence verifies the upstream-compatible 16-character
optimistic-lock hash and separately returns a full 64-character Engineering
evidence hash calculated from complete raw JSON before sanitization or response
omission.
No set/delete/backup/service/physical-action or arbitrary upstream tool can
dispatch. The generic Standard HA MCP gateway remains unavailable.

Beta 7 moves `entity_dependency_analysis` from planned to additive `beta_native`,
category `analysis`, risk `read`, routed `engineering_native`. Beta 12 likewise moves
`automation_reliability_analysis` into additive `beta_native`. Beta 15 adds
`change_impact_analysis`, and Beta 17 adds the read-only
`configuration_integrity_analysis`; Beta 19 adds `incident_correlation`, and Beta
21 adds `handoff_generation`. Beta 22 stabilizes that tool and Beta 23 corrects
shared provider failure accounting without changing the catalog or schemas.
Beta 24 makes the compatibility-visible legacy upsert and every missing direct
policy fail closed, while preserving the same catalog. No planned feature capability remains. All existing public
schemas remain unchanged.

Beta 25 keeps all 38 tools and their schemas. RC3A intentionally raises the
registered count to 40 while preserving every prior schema.
`approve_change_plan` remains
registered but requests an external Home Assistant administrator review; it does
not grant authority. Only the separate internal Ingress application can record
authority-version-2 approval. This is a governance semantic correction, not a
new MCP capability or provider route.

Classifications:

- **Keep** — uniquely useful or strategically important to the Engineering server.
- **Redesign** — valuable capability, but the public contract or implementation should change.
- **Delegate** — standard `ha-mcp` should normally provide this capability.
- **Remove** — does not fit the Engineering server's long-term mission and adds avoidable risk or maintenance.

## Summary

| Classification | Count |
|---|---:|
| Keep | 6 |
| Redesign | 10 |
| Delegate | 4 |
| Remove | 3 |
| **Total** | **23** |

The server's strongest current capabilities are automation traces, blueprint inspection, configuration validation, and its own audit trail. The greatest overlap and risk are concentrated in generic service execution, direct automation replacement/deletion, and domain reloads.

## Tool-by-tool classification

| Tool | Class | Current purpose | Main issue | Recommended destination |
|---|---|---|---|---|
| `get_entity` | Delegate | Read one entity's state and attributes. | Standard `ha-mcp` already provides richer structured state retrieval and projections. | Use standard `ha_get_state`; retain only as an internal primitive if an analysis tool needs direct HA access. |
| `search_entities` | Redesign | Search state machine by ID/friendly name/domain. | Reads one state inventory and returns deterministic bounded slim results with explicit truncation; it still lacks pagination, registry metadata, and fuzzy matching. | Replace publicly with analysis-oriented entity discovery or an internal indexed evidence provider. |
| `get_history` | Redesign | Fetch recent recorder history for one entity. | String refusal, no explicit pagination, no end time, no statistics source, and full HA payload shape. | Keep internally for incident analysis; expose through `analyze_incident` or structured evidence retrieval. |
| `get_logbook` | Redesign | Fetch recent logbook events. | Bounded whole-record output with explicit truncation; HAMCP-294 adds a bounded window, an entity/name filter and a disclosed continuation window, but there is no compact schema and output may be noisy. | Internal evidence source for incident timelines and behavioral verification. |
| `get_error_log` | Transitional | Return bounded structured HA System Log warning/error entries. | The System Log buffer is deduplicated and is not the complete raw Core journal. | Recursively sanitize the complete upstream result before reduction; keep fail-closed redaction, truncation, source attribution, untrusted marking, and correlation mandatory. |
| `render_template` | Keep | Evaluate Jinja against live HA state. | Useful and materially supports safe analysis, though output/error schema needs improvement. | Retain as a focused evidence/validation tool; add typed result and timeout/error classification. |
| `list_automation_traces` | Keep | List recent automation traces. | Requires internal ID and returns no pagination metadata. | Retain; normalize identifiers, add limits/pagination, and make it a building block for reliability analysis. |
| `get_automation_trace` | Keep | Retrieve a full execution trace. | Raw, potentially large payload with no compact/section controls. | Retain; add section projection and structured summaries while preserving raw escape hatch. |
| `list_automations` | Redesign | List automation states and internal IDs. | State-machine-only view; no config summary, category, labels, mode, blueprint status, or pagination. | Internal catalog feeding reliability/dependency audits; public output should be structured and pageable. |
| `get_automation_config` | Redesign | Read one automation's stored config. | Uses internal ID only and returns raw config without source metadata or hash. | Retain as internal evidence provider; add canonical ID resolution, source, timestamp, and stable config hash. |
| `list_blueprints` | Delegate | List automation/script blueprints. | Standard `ha-mcp` exposes blueprint discovery and details. | Delegate except where local-file provenance is needed for engineering analysis. |
| `get_blueprint` | Keep | Read installed blueprint source from a read-only mount. | Unique direct-source visibility is useful; raw YAML is untrusted and may contain embedded instructions. | Retain with provenance metadata, content hash, size, and explicit untrusted-content marking. |
| `upsert_automation` | Redesign | Compatibility-visible automation replacement schema; runtime refuses it. | Ungoverned full replacement would bypass immutable plan approval, stale-state checks, snapshots, verification, and rollback. | Fails closed with `governance_required`; use governed change plans. |
| `delete_automation` | Remove | Compatibility-visible deletion schema; runtime refuses it. | Boolean confirmation is not plan-bound approval and provides no dependency check, backup, or rollback receipt. | Fails closed; any future deletion requires a separately reviewed governed design. |
| `check_config` | Keep | Run HA configuration validation. | Good read-only/idempotent safety control; response could be normalized. | Retain as a verification primitive and include in change-verification workflows. |
| `call_service` | Remove | Compatibility-visible generic execution schema; runtime refuses it. | Broad physical-action surface; a denylist or caller Boolean is not sufficient authority. | Use standard `ha-mcp` execution tools where supported; no direct fallback. |
| `reload_domain` | Remove | Compatibility-visible reload schema; runtime refuses it. | Infrastructure/behavioral change with no immutable plan, preflight, or verification. | Use an approved external/general HA workflow; no direct fallback. |
| `list_areas` | Delegate | List area registry. | Standard `ha-mcp` provides richer floor/area topology. | Delegate; retain only as an internal dependency-analysis primitive if necessary. |
| `list_devices` | Redesign | Search device registry. | Limited fields, first-match truncation, no pagination, identifiers/connections omitted despite docstring, and no orphan analysis. | Replace with `analyze_devices` / `find_orphaned_devices` backed by a complete pageable registry client. |
| `list_entity_registry` | Redesign | Search entity registry. | Limited metadata, first-match truncation, no labels/categories/config entry/unique ID, and no actual orphan/reference analysis. | Replace with dependency and configuration-debt tools. |
| `search_services` | Delegate | Search HA services and field names. | Standard `ha-mcp` provides structured service discovery and full schemas. | Delegate to `ha_list_services`. |
| `list_services` | Redesign | Return full HA service catalog. | Potentially huge raw response and largely redundant; useful only for policy classification and compatibility testing. | Make internal to policy/schema validation; do not expose broad full-catalog dumps by default. |
| `get_audit_log` | Keep | Read this server's audit log. | Returns raw JSONL, records attempts rather than verified tool outcomes, hardcodes client as Claude, and may include sensitive arguments. | Retain but redesign storage/events to include request IDs, outcome, duration, client identity, redaction, and execution receipts. |

## Keep: required improvements

### `render_template`

- Return a structured success/error envelope.
- Add a bounded timeout.
- Mark rendered content as data, not instructions.
- Include evaluation timestamp and HA source.

### Automation trace tools

- Accept either entity ID or internal automation ID.
- Add pagination and response-size controls.
- Support selected sections such as trigger, conditions, actions, and errors.
- Produce an optional compact engineering summary without discarding raw evidence.

### `get_blueprint`

- Return file path, content hash, size, source type, and content separately.
- Explicitly label blueprint content as untrusted input.
- Detect and report path/source mismatches.

### `check_config`

- Normalize into `valid`, `errors`, `timestamp`, and `duration_ms`.
- Use as an automatic verification step after approved structural changes.

### `get_audit_log`

- Record tool outcome rather than only HTTP status.
- Add correlation/request IDs.
- Replace hardcoded `user: claude` with neutral client metadata.
- Redact secrets and sensitive fields recursively.
- Record risk class, approval/change ID, delegated server/tool, and verification result.

## Redesign themes

### 1. Raw evidence should become internal providers

The following tools are valuable, but primarily as inputs to higher-level engineering analysis:

- `search_entities`
- `get_history`
- `get_logbook`
- `get_error_log`
- `list_automations`
- `get_automation_config`
- `list_devices`
- `list_entity_registry`
- `list_services`

They should move behind reusable HA client and evidence-provider interfaces. Selected raw tools may remain as diagnostic escape hatches, but the primary public surface should answer engineering questions rather than expose API-shaped data dumps.

### 2. Writes should be plan-bound

`upsert_automation` remains registered only for public-schema compatibility and
fails closed. The implemented automation write workflow requires:

1. Inspect current config and dependencies.
2. Create an immutable change plan.
3. Produce a dry-run/diff.
4. Bind approval to the exact plan hash.
5. Revalidate source hashes immediately before execution.
6. Execute through the narrow governed direct configuration provider.
7. Verify stored config, explicit automation identity, and configuration validity.
8. Record rollback information and an execution receipt.

## Remove/delegate sequence

Do not remove tools immediately. Preserve compatibility while transitioning.

### Stage 1: Mark transitional

Update descriptions and capability reporting to identify:

- `call_service`
- `delete_automation`
- `reload_domain`
- direct `upsert_automation`

as transitional and not preferred for new workflows.

### Stage 2: Add safer replacements

Implement engineering-specific analysis first:

1. `analyze_entity_dependencies`
2. `analyze_automation_reliability`
3. `analyze_change_impact`
4. `analyze_incident`

Then implement plan-bound governance.

### Stage 3: Fail closed (implemented)

Broad direct-write and execution tools remain schema-visible but have no
compatibility escape hatch. Missing direct policy means deny.

### Stage 4: Remove in a major version

Remove obsolete tools only with a documented migration path and major-version release.

## Missing high-value tools

### `server_info`

Reports server identity, version, Git commit, build time, schema version, HA connectivity, and enabled capability groups.

### `list_capabilities`

Identifies each capability as native, delegated, transitional, or unavailable, including risk class.

HAMCP-247 (2.4.1-beta.46) bounds it under the response cap. The unfiltered
call returns a summary: server identity, counts, the canonical tools, a
status/category index of every registered tool and a `sections` map. A
`status` or `category` filter narrows every section it applies to, and the
optional `detail_section` returns one full section. A section too large for
the limit is returned in pages of its actual rows, followed with the optional
`detail_cursor` from each page's request; an oversize gateway pages each
omitted per-tool field by its own identity.

### `analyze_entity_dependencies`

Finds direct and probable consumers across automations, scripts, scenes, helpers, groups, dashboards, and blueprint inputs.

### `automation_reliability_analysis`

Beta 12 implements a deliberately smaller deterministic first slice: disabled status,
missing/unavailable/unknown/registry-disabled dependencies, repeated trace/action
errors, repeated condition stops, explicit concurrency rejections, correlated sanitized
System Log errors, dynamic-reference gaps, missing blueprint evidence, and absent trace
evidence. It does not speculate about trigger events, delays, retries, thresholds,
manual overrides, or physical safety without direct evidence.

### `automation_reliability_batch_analysis`

HAMCP-229 adds a bounded, read-only batch over the unchanged single-item analysis:
1-20 explicit internal automation IDs, one 45-second budget, per-item digests and
failures, and truthful partial coverage (`skipped_budget`, `remaining_automation_ids`).
It uses the same reliability provider and Core profiles as
`automation_reliability_analysis` under the `bounded_automation_set_reliability_read`
policy, with no fallback and no write. See
[the batch contract](docs/AUTOMATION_RELIABILITY_ANALYSIS.md#bounded-batch-analysis-hamcp-229).

### `analyze_change_impact`

Evaluates proposed renames, removals, integration changes, and automation edits before execution.

### `analyze_incident`

Correlates config, traces, history, logbook, logs, availability, and recent changes into a timeline with evidence and uncertainty.

### `find_configuration_debt`

Finds orphaned helpers, dead dashboard references, disabled entities still referenced, duplicate logic, missing descriptions, and fragile templates.

### Governance tools

- `create_change_plan`
- `approve_change`
- `execute_approved_change`
- `verify_change`
- `rollback_change`
- `generate_handoff`
- `get_change_history`

## Recommended first implementation change

Add `server_info` and `list_capabilities` before altering existing tools.

Why first:

- Establishes reliable identity between the two installed MCP servers.
- Makes architectural boundaries machine-readable.
- Allows existing tools to be marked native, delegated, or transitional without breaking compatibility.
- Provides a stable place to publish version, build, schema, HA connection, and security-mode information.
- Creates the basis for regression tests and future server comparison.

This should be implemented as a small, read-only change with no Home Assistant behavioral impact.

## Verification requirements for the first change

- Both tools return structured JSON-compatible objects, not JSON strings.
- Server name and version match packaged add-on metadata.
- Build provenance is present or explicitly `unknown`.
- HA connectivity is tested without changing HA state.
- Capability classifications match this audit.
- Transitional tools are clearly identified.
- Secrets, endpoint credentials, and tokens are absent.
- Unit tests cover response shape and redaction.

## Decision

The existing public surface should be preserved temporarily for compatibility, but future development should prioritize engineering analysis and governance. Direct execution and generic CRUD should migrate to standard `ha-mcp` or an approved, auditable delegation workflow.
