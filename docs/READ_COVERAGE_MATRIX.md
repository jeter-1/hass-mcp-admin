# Read-Coverage Matrix

HAMCP-265 (includes former HAMCP-230). Source of truth for the tables below:
[`read_coverage_matrix.json`](read_coverage_matrix.json). The test
`tests/test_read_coverage_matrix.py` guards both files.

## Purpose

This document maps each Home Assistant data source to every Engineering MCP
path that reads it or writes it. For each source it records:

- the read paths: tool, provider, and purpose binding;
- the admission or signing status of each path;
- how complete the reads are, with the reason;
- the write paths: operations, tool and policy;
- each gap, with the exact requirement that would close it.

The document describes current source behaviour only. It is decision support
for planning; it does not grant authority to read or write anything. Runtime
admission depends on the signed registry and the deployed versions. Under
[`ADR-021`](architecture/ADR-021-HOME-ASSISTANT-SOURCE-AUTHORITY.md), only an
exact deployed read-only observation establishes what a running system does.

[`FEATURE_READINESS_MAP.md`](FEATURE_READINESS_MAP.md) (HAMCP-266) builds on
this matrix. Its gap ids (`RCG-NNN`) refer to the gaps defined here.

## How to read the tables

**Admission**:

- `Core profile <id>`: the path runs only through the named compiled Core
  capability profile in
  [`profiles.py`](../hass_mcp_engineering_beta/ha_mcp_engineering/ha_core_readmission/profiles.py).
  The signed registry must admit that profile for the observed Core version.
- `ha-mcp automatic_read`: a reviewed delegated `ha-mcp` read. Its policy is in
  `upstream_tool_policy*.json`. The tool is available only when the observed
  upstream version matches a reviewed policy.
- `ha-mcp adapter <id>`: a compiled special adapter that wraps one reviewed
  upstream tool, with narrowed arguments and bounded output.
- `direct read policy <id>`: an Engineering-native read under
  `DIRECT_HA_READ_POLICIES` in
  [`routing.py`](../hass_mcp_engineering_beta/ha_mcp_engineering/providers/routing.py).
- `reader purpose <id>`: a purpose-bound internal reader of the upstream read
  gateway. A client cannot select these readers directly.
- `Engineering-local`: the data is Engineering's own persisted store. No Home
  Assistant call is made.

**Completeness**:

- `complete`: every record of the source can be read through an admitted path.
- `partial`: some records, fields or sizes cannot be read. The reason column
  says which.
- `unavailable`: no admitted path reads the source.

**Requirement types** (to close a gap):

| Type | Meaning |
|---|---|
| `new_reader_purpose` | a new, separately audited purpose for the internal read gateway, inside what an existing adapter can already read |
| `new_reader_contract` | an explicitly reviewed extension or new bounded file-reader contract, with its adapter and admission work, before any purpose can use it |
| `new_signed_profile` | a new compiled Core capability profile, signed in a registry sequence |
| `upstream_admission` | a reviewed `ha-mcp` policy change that admits a delegated tool |
| `impossible_via_ha_api` | Home Assistant exposes no supported API for this data |
| `owner_decision` | a product or privacy decision for Josh before any design |
| `feature_work` | Engineering code only, inside existing admission |

## Versions and limits

- **ha-mcp policy.** 9.2.0 is the only reviewed release and the loader's
  default source (`v9.2.0`, `51e3aac7`, 77 tools). The rows for 7.14.1 to
  9.1.2, including 8.6.0 (formerly on HOLD, HAMCP-156), are retired
  (HAMCP-437) and refuse as unknown versions. A delegated tool marked "8.6.0"
  is not reachable through that version.
- **Core profiles.** The table "Compiled Core profile index" lists every
  compiled profile. A profile admits nothing until the signed registry admits
  it for the exact observed Core release. Sequence 18 is the journal tip:
  22 profiles for Core 2026.10.0, 26 for 2026.10.1, 31 for 2026.10.3 (all
  three unchanged since sequence 15) and 38 for Core 2026.11.0 (the
  matrix-wide notes list the exact deltas). A new profile becomes signable
  only after its feature is implemented, reviewed and merged; see
  **Signing** in the readiness map.
- **Citations.** A citation gives a file and an anchor string, never a line
  number (HAMCP-567). The anchor must occur exactly once in the file. When a
  cited line's text repeats elsewhere in the file, the anchor adds the next
  line's text after a newline (shown as ⏎ in the tables); both fragments must
  appear on consecutive lines. The guard test and `--write` fail if a cited
  file is missing or an anchor matches zero or several places. Edits elsewhere
  in a cited file do not change the matrix.
- **Example data.** All examples are synthetic. This document holds no
  household data.

## Helper definition readability (former HAMCP-230)

The source entries under **UI helpers** record, for each helper type, which
parts of the definition can be read, and whether a governed CREATE exists.
Today, governed CREATE exists only for `input_boolean` and `input_number`.

Config-entry helper definitions have three distinct read paths, which this
matrix keeps apart:

- **Native Core metadata.** `get_configuration_definitions` returns entry
  metadata only for UI helpers (`definition_not_readable_without_flow`), plus
  allowlisted YAML keys from `configuration.yaml`.
- **Delegated helper list.** The admitted `ha_config_list_helpers` route
  (`routes.py`, `core.basic_websocket_read`) can return `ConfigEntry.options`
  where the reviewed `ha-mcp` version and its component helper-list path
  support it. The reviewed 8.5.0 source preserves options in each flow-helper
  record. This is evidenced for `filter` (HAMCP-230, HAAC-E008) and unverified
  for the other types; unverified is not impossible. `ConfigEntry.options` is
  not `ConfigEntry.data`, and is not proof of a complete definition for every
  type.
- **Options-flow baseline.** Inside `create_helper_options_plan` only, for
  the catalogued types. HAMCP-232 OD-1 keeps it a planning read, never a
  general read.

This change adds no runtime read exposure, no component and no route. Where
the delegated list proves insufficient for a type, a read-only options-flow
profile remains possible only after an owner reversal of OD-1.

## Updating the matrix

1. When the guard test reports drift, read its message. It names the
   inventory and the items that were added, removed or changed.
2. Edit the affected entries in `read_coverage_matrix.json`: read paths, write
   paths, admission, completeness, gaps and the index tables.
3. Run `python tests/read_coverage_inventory.py --write`. It records the new
   fingerprints and regenerates the tables below. It refuses, writing
   nothing, while any citation does not resolve to exactly one place; extend
   that anchor in the JSON (never edit source to make an anchor unique).
4. Review the diff. Only the JSON file and the generated block may change.

Do not edit the generated block by hand.

## Matrix

<!-- BEGIN GENERATED: tests/read_coverage_inventory.py --write -->

### Summary

| Group | Source | Completeness | Read paths | Write paths | Gaps |
|---|---|---|---|---|---|
| Automations, scripts, scenes, groups and blueprints | [Automations (UI-managed storage and YAML-defined)](#automations) | partial | 6 | 6 | RCG-001 |
| Automations, scripts, scenes, groups and blueprints | [Scripts](#scripts) | partial | 5 | 3 | RCG-002, RCG-003 |
| Automations, scripts, scenes, groups and blueprints | [Scenes](#scenes) | partial | 4 | 2 | RCG-004, RCG-005, RCG-006, RCG-007 |
| Automations, scripts, scenes, groups and blueprints | [Groups (YAML group: and group helpers)](#groups) | partial | 6 | 1 | RCG-008, RCG-009, RCG-010 |
| Automations, scripts, scenes, groups and blueprints | [Blueprints](#blueprints) | partial | 5 | 0 | RCG-011, RCG-012, RCG-095 |
| YAML, packages, secrets and restore state | [YAML templates](#yaml-templates) | partial | 4 | 1 | RCG-013, RCG-014, RCG-015 |
| YAML, packages, secrets and restore state | [Packages, configuration.yaml paths and !include files](#packages-and-yaml-files) | partial | 3 | 0 | RCG-016, RCG-017, RCG-018 |
| YAML, packages, secrets and restore state | [secrets.yaml (presence only)](#secrets) | unavailable | 2 | 0 | RCG-019 |
| YAML, packages, secrets and restore state | [.storage/core.restore_state](#restore-state) | unavailable | 0 | 0 | RCG-020 |
| UI helpers | [input_boolean and input_number helpers](#helpers-input-boolean-number) | partial | 7 | 2 | RCG-021, RCG-022, RCG-023, RCG-024 |
| UI helpers | [input_select helpers](#helpers-input-select) | partial | 6 | 2 | RCG-025, RCG-026, RCG-027, RCG-028, RCG-029 |
| UI helpers | [Other storage-collection helpers](#helpers-storage-other) | partial | 6 | 1 | RCG-030, RCG-031, RCG-032, RCG-033 |
| UI helpers | [template, filter and statistics helpers (UI)](#helpers-options-supported) | partial | 6 | 1 | RCG-034, RCG-035, RCG-036, RCG-037, RCG-038, RCG-039 |
| UI helpers | [Other config-entry helpers (UI)](#helpers-options-other) | partial | 3 | 0 | RCG-040, RCG-041, RCG-042 |
| UI helpers | [Helper types Engineering does not model](#helpers-not-modelled) | partial | 1 | 0 | RCG-043, RCG-044 |
| Dashboards | [Dashboard content (storage-mode Lovelace configuration)](#dashboards-content) | partial | 6 | 2 | RCG-045, RCG-046, RCG-047, RCG-093 |
| Dashboards | [Dashboard metadata (title/icon/visibility registry rows)](#dashboard-metadata) | partial | 2 | 1 | RCG-048, RCG-049 |
| Dashboards | [Dashboard resources (Lovelace resource list)](#dashboard-resources) | partial | 2 | 0 | RCG-050 |
| Dashboards | [YAML-mode dashboards (dashboard body in YAML files)](#yaml-dashboards) | unavailable | 1 | 0 | RCG-051, RCG-052 |
| Registries | [Entity registry (metadata, availability, exposure)](#entity-registry) | partial | 4 | 2 | RCG-053, RCG-054 |
| Registries | [Device registry](#device-registry) | partial | 2 | 0 | RCG-055, RCG-056 |
| Registries | [Area registry](#area-registry) | partial | 2 | 0 | RCG-057 |
| Registries | [Floor registry](#floor-registry) | partial | 2 | 0 | RCG-058 |
| Registries | [Label registry](#label-registry) | partial | 2 | 1 | RCG-059 |
| Registries | [Category registry](#category-registry) | partial | 2 | 1 | RCG-060 |
| Integrations, states and services | [Config entries and integrations](#config-entries-and-integrations) | partial | 6 | 0 | RCG-061, RCG-062 |
| Integrations, states and services | [Entity states, search, overview and templates](#entity-states) | complete | 9 | 4 | - |
| Integrations, states and services | [Service catalog](#services-catalog) | partial | 3 | 0 | RCG-063 |
| Integrations, states and services | [Zones, to-do lists, calendar events](#zones-todo-calendar) | partial | 6 | 0 | RCG-064 |
| Logs and traces | [Home Assistant Core logs](#logs-core) | partial | 3 | 0 | RCG-065, RCG-066, RCG-067 |
| Logs and traces | [Supervisor logs](#logs-supervisor) | partial | 1 | 0 | RCG-068, RCG-069 |
| Logs and traces | [Add-on logs](#logs-addon) | partial | 2 | 0 | RCG-070 |
| Logs and traces | [Host / OS logs](#logs-host) | partial | 1 | 0 | RCG-071, RCG-072 |
| Logs and traces | [Automation traces](#traces-automation) | partial | 6 | 2 | RCG-073 |
| Logs and traces | [Script traces](#traces-script) | partial | 2 | 0 | RCG-074 |
| History, recorder and statistics | [State history (recorder)](#history) | partial | 4 | 0 | RCG-075, RCG-076 |
| History, recorder and statistics | [Logbook](#logbook) | partial | 2 | 0 | RCG-077 |
| History, recorder and statistics | [Recorder settings](#recorder-settings) | partial | 1 | 0 | RCG-078 |
| History, recorder and statistics | [Long-term statistics](#statistics-long-term) | partial | 3 | 0 | RCG-079, RCG-080 |
| History, recorder and statistics | [Energy dashboard preferences](#energy-prefs) | unavailable | 0 | 0 | RCG-081 |
| Supervisor and system | [Add-ons](#addons) | partial | 2 | 1 | RCG-082, RCG-083, RCG-084 |
| Supervisor and system | [Backups](#backups) | partial | 1 | 1 | RCG-085, RCG-086 |
| Supervisor and system | [System health](#system-health) | partial | 4 | 0 | RCG-087 |
| Supervisor and system | [Security posture metadata](#security-metadata) | partial | 1 | 0 | RCG-094 |
| Supervisor and system | [Repairs](#repairs) | partial | 1 | 0 | RCG-088 |
| Supervisor and system | [Updates](#updates) | partial | 1 | 0 | RCG-089, RCG-090 |
| Supervisor and system | [Home Assistant restart and reload](#home-assistant-restart-reload) | partial | 1 | 2 | RCG-091, RCG-092 |

### Matrix-wide notes

- Deployed Home Assistant Core and ha-mcp versions cannot be determined from source. Every admission statement here is conditional on the observed versions (ADR-021).
- The signed Core registry is disabled by default (ha_core_release_registry_enabled: false in hass_mcp_engineering_beta/config.yaml). Runtime-only Core profiles admit nothing until it is enabled and a signed envelope covers the observed Core release; the deployed option value is unknown from source.
- Signed registry sequence 15 carries three exact Core releases, and sequences 16 to 20 carry them unchanged. 2026.10.0: 22 profiles, including core.entity_registry_metadata_operation. 2026.10.1: 26, adding core.configuration_delete_operation, core.entity_registry_availability_operation, core.entity_assistant_exposure_operation and core.label_registry_operation (first signed for 2026.10.1 in sequence 13; sequences 14 and 15 carry them, and add 2026.10.3). 2026.10.3: all 31, adding core.config_entry_helper_options_operation, core.typed_input_select_option_operation, core.script_trace_read, core.dashboard_metadata_operation and core.scene_configuration_operation (sequence 15). Runtime enablement and current Core authority still apply to every one. Each exact Core release, including each patch release, needs its own signed entry. A row that cites sequence 15 describes these 2026.10.x entries, and its 'only' ranges over them; sequence 16 also signs the same 31 profiles for Core 2026.11.0, and sequence 19 for Core 2026.11.3 (next note). Per-source version-coverage gaps are not repeated.
- Sequence 20 (sha256 3571e7c5cec4c013791ecd66bcda5ccde7088d38456a8ee8564e3680eb628172, generated 2026-11-30) is the journal tip in upstream-trust/ha-core-release-registry.json (HAMCP-549). It extends Core 2026.11.3 from 38 to 39 profiles, adding core.storage_collection_helper_configuration_operation (HAMCP-346), and carries every other entry unchanged. Sequence 19 (sha256 d30648e42eec2ea8e2306ebc17971f3ec766ff1f5de82db5e90653fb97b06fb1, generated 2026-11-25; HAMCP-462) signed Core 2026.11.3 with the same 38 profiles as Core 2026.11.0. For 2026.11.0: sequence 16 signed the same 31 as 2026.10.3, sequence 17 added core.typed_helper_value_operation, and sequence 18 added core.marketplace_read, core.security_metadata_read, core.device_configuration_entity_operation, core.scene_create_delete_operation, core.created_helper_delete_operation and core.thread_matter_topology_read. Tests and the pull-request acceptance path read this in-repo journal; the runtime fetches the registry from the registry branch (CORE_REGISTRY_URL in ha_core_readmission/registry.py), so the deployed registry state is unknown from source.
- core.scene_configuration_operation is already in sequence 15 for Core 2026.10.3. Text that says it awaits sequence 16 (for example the comment in governance/scene_configuration.py) is stale.
- On ha-mcp 9.2.0, the only reviewed release, add-on restart, Home Assistant restart and reload are admitted and backup creation stays held (HAMCP-401, HAMCP-381). The rows for 7.14.1 to 9.1.2, including 8.6.0 (formerly on HOLD, HAMCP-156), are retired (HAMCP-437) and refuse as unknown versions.
- ha-mcp tools classified mixed_or_requires_wrapper without an adapter (ha_get_logs, ha_manage_backup, ha_manage_energy_prefs, ha_manage_updates) are unreachable and appear only in gaps.
- Redaction and sanitization of each path are recorded as implemented; this matrix did not re-verify the generic gateway sanitizer.
- A pending_signed_registry_admission refusal does not by itself prove that a profile is unsigned: the same reason is also reported while Core authority is transiently retired for re-verification (HAMCP-275, architect report on beta.54). HAMCP-276 (options apply refused at dispatch_authority) and HAMCP-274 (input_select option planning refused) are separate apply and planning failures.
- Governed configuration writes (automation, script, helper, entity metadata, label and scene-edit families) and the operational helper writes share a known recovery limit: a dispatched F3 child under an already-terminal parent can stay non-terminal and keep its locks (HAMCP-271). Its correction is in a separate pull request (#340) and is not part of this source.

### Helper definition readability by type (former HAMCP-230)

| Helper type | Source | Definition store | UI definition read | YAML definition read | Definition completeness | Create | Update | Delete | State write | Gaps |
|---|---|---|---|---|---|---|---|---|---|---|
| `input_boolean` | [helpers_input_boolean_number](#helpers-input-boolean-number) | storage collection | native get_helper_settings; delegated ha_config_list_helpers | held YAML reader only | partial | governed | governed | none | on/off plan; control_helper turn_on/turn_off | RCG-021, RCG-022, RCG-023, RCG-024 |
| `input_number` | [helpers_input_boolean_number](#helpers-input-boolean-number) | storage collection | native get_helper_settings; delegated ha_config_list_helpers | held YAML reader only | partial | governed | governed | none | control_helper set_value | RCG-021, RCG-022, RCG-023, RCG-024 |
| `input_select` | [helpers_input_select](#helpers-input-select) | storage collection | native get_helper_settings; delegated ha_config_list_helpers | held YAML reader only | partial | none | dormant (HAMCP-346; signed seq 20 for Core 2026.11.3 only) | none | select option plan; control_helper select_option | RCG-025, RCG-026, RCG-027, RCG-028, RCG-029 |
| `input_text` | [helpers_storage_other](#helpers-storage-other) | storage collection | native get_helper_settings; delegated ha_config_list_helpers | held YAML reader only | partial | none | dormant (HAMCP-346; signed seq 20 for Core 2026.11.3 only) | none | control_helper set_value | RCG-030, RCG-031, RCG-032, RCG-033 |
| `input_datetime` | [helpers_storage_other](#helpers-storage-other) | storage collection | native get_helper_settings; delegated ha_config_list_helpers | held YAML reader only | partial | none | dormant (HAMCP-346; signed seq 20 for Core 2026.11.3 only) | none | control_helper set_datetime | RCG-030, RCG-031, RCG-032, RCG-033 |
| `input_button` | [helpers_storage_other](#helpers-storage-other) | storage collection | native get_helper_settings; delegated ha_config_list_helpers | held YAML reader only | partial | none | dormant (HAMCP-346; signed seq 20 for Core 2026.11.3 only) | none | control_helper press | RCG-030, RCG-031, RCG-032, RCG-033 |
| `counter` | [helpers_storage_other](#helpers-storage-other) | storage collection | native get_helper_settings; delegated ha_config_list_helpers | held YAML reader only | partial | none | dormant (HAMCP-346; signed seq 20 for Core 2026.11.3 only) | none | control_helper increment/decrement/reset/set_value | RCG-030, RCG-031, RCG-032, RCG-033 |
| `timer` | [helpers_storage_other](#helpers-storage-other) | storage collection | native get_helper_settings; delegated ha_config_list_helpers | held YAML reader only | partial | none | dormant (HAMCP-346; signed seq 20 for Core 2026.11.3 only) | none | control_helper start/pause/cancel/finish | RCG-030, RCG-031, RCG-032, RCG-033 |
| `schedule` | [helpers_storage_other](#helpers-storage-other) | storage collection | delegated ha_config_list_helpers | held YAML reader only | partial | none | none | none | none | RCG-030, RCG-031, RCG-032, RCG-033 |
| `template` | [helpers_options_supported](#helpers-options-supported) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified. Options-flow baseline: governed planning only (OD-1). | configuration.yaml (allowlisted keys) | partial | none | options (sensor, binary_sensor) | none | none | RCG-034, RCG-035, RCG-036, RCG-037, RCG-038, RCG-039 |
| `filter` | [helpers_options_supported](#helpers-options-supported) | config entry or YAML | Native reads: entry metadata only. Delegated list: options returned (verified, HAMCP-230). Options-flow baseline: governed planning only (OD-1). | configuration.yaml (allowlisted keys) | partial | none | options | none | none | RCG-034, RCG-035, RCG-036, RCG-037, RCG-038, RCG-039 |
| `statistics` | [helpers_options_supported](#helpers-options-supported) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified. Options-flow baseline: governed planning only (OD-1). | configuration.yaml (allowlisted keys) | partial | none | options | none | none | RCG-034, RCG-035, RCG-036, RCG-037, RCG-038, RCG-039 |
| `derivative` | [helpers_options_other](#helpers-options-other) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified.  | configuration.yaml (allowlisted keys) | partial | none | none | none | none | RCG-040, RCG-041, RCG-042 |
| `integration` | [helpers_options_other](#helpers-options-other) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified.  | configuration.yaml (allowlisted keys) | partial | none | none | none | none | RCG-040, RCG-041, RCG-042 |
| `min_max` | [helpers_options_other](#helpers-options-other) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified.  | configuration.yaml (allowlisted keys) | partial | none | none | none | none | RCG-040, RCG-041, RCG-042 |
| `history_stats` | [helpers_options_other](#helpers-options-other) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified.  | configuration.yaml (allowlisted keys) | partial | none | none | none | none | RCG-040, RCG-041, RCG-042 |
| `threshold` | [helpers_options_other](#helpers-options-other) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified.  | configuration.yaml (allowlisted keys) | partial | none | none | none | none | RCG-040, RCG-041, RCG-042 |
| `trend` | [helpers_options_other](#helpers-options-other) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified.  | configuration.yaml (allowlisted keys) | partial | none | none | none | none | RCG-040, RCG-041, RCG-042 |
| `utility_meter` | [helpers_options_other](#helpers-options-other) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified.  | configuration.yaml (allowlisted keys) | partial | none | none | none | none | RCG-040, RCG-041, RCG-042 |
| `sql` | [helpers_options_other](#helpers-options-other) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified.  | configuration.yaml (allowlisted keys) | partial | none | none | none | none | RCG-040, RCG-041, RCG-042 |
| `group` | [helpers_options_other](#helpers-options-other) | config entry or YAML | Native reads: entry metadata only. Delegated list: options unverified.  | configuration.yaml (allowlisted keys) | partial | none | none | none | none | RCG-040, RCG-041, RCG-042 |
| `switch_as_x` | [helpers_not_modelled](#helpers-not-modelled) | config entry | Delegated list only (needs ha_mcp_tools); options unverified. | none | partial | none | none | none | none | RCG-043, RCG-044 |
| `tod` | [helpers_not_modelled](#helpers-not-modelled) | config entry | Delegated list only (needs ha_mcp_tools); options unverified. | none | partial | none | none | none | none | RCG-043, RCG-044 |
| `random` | [helpers_not_modelled](#helpers-not-modelled) | config entry | Delegated list only (needs ha_mcp_tools); options unverified. | none | partial | none | none | none | none | RCG-043, RCG-044 |
| `generic_thermostat` | [helpers_not_modelled](#helpers-not-modelled) | config entry | Delegated list only (needs ha_mcp_tools); options unverified. | none | partial | none | none | none | none | RCG-043, RCG-044 |
| `generic_hygrostat` | [helpers_not_modelled](#helpers-not-modelled) | config entry | Delegated list only (needs ha_mcp_tools); options unverified. | none | partial | none | none | none | none | RCG-043, RCG-044 |
| `mold_indicator` | [helpers_not_modelled](#helpers-not-modelled) | config entry | Delegated list only (needs ha_mcp_tools); options unverified. | none | partial | none | none | none | none | RCG-043, RCG-044 |

### Automations, scripts, scenes, groups and blueprints

<a id="automations"></a>
#### Automations (UI-managed storage and YAML-defined) (`automations`)

Completeness: **partial**. Stored config readable one automation at a time for UI-managed automations with an id (get_automation_config, ha_config_get_automation); the list is state-based; YAML-defined automations without ids have no config route. Writes limited to governed create/update (+ delete when profile admitted).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `list_automations` | direct_ha_api | bounded_automation_inventory_read (DIRECT_HA_READ_POLICIES) | native (DIRECT_HA_TOOL_EXCEPTIONS); core.automation_configuration_read (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | partial | GET /states filtered to automation.*; returns entity_id, friendly_name, state, last_triggered, id only - no stored config. Runtime state, not configuration; automations absent from the state machine are not listed. Returns `returned`, `total` (every match) and `truncated` (HAMCP-508). | `routing.py` `bounded_automation_inventory_read`<br>`compatibility.py` `async def list_automations`<br>`routes.py` `"list_automations"` |
| `get_automation_config` | direct_ha_api | exact_automation_config_read (DIRECT_HA_READ_POLICIES) | native (DIRECT_HA_TOOL_EXCEPTIONS); core.automation_configuration_read (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | partial | GET /config/automation/config/{id} for one validated id: full stored UI-managed automation config. YAML-defined automations (no storage id) have no such config route. An automation entity_id (automation.*) first sends the read-only automation/config WebSocket command for the config Home Assistant has loaded, then, when that carries a valid id, the same GET /config/automation/config/{id} for the stored body, which is returned (a blueprint automation keeps use_blueprint). When the loaded config has no valid id, or that read is not found (a YAML automation), the loaded config is returned instead: it can lag a just-saved edit until reload and returns a blueprint automation expanded without use_blueprint. Any other failure of the stored read fails the call. metadata.config_source names the body returned: stored or loaded. UNCERTAIN: the compatibility function returns via dump_json without visible redaction; check the response sanitizer before claiming secrets are screened. Delivery is truncated at MAX_CHARS (60,000) characters with a marker and no continuation argument, so the read is complete only below that bound. | `routing.py` `exact_automation_config_read`<br>`compatibility.py` `async def get_automation_config`<br>`routes.py` `"get_automation_config"`<br>`compatibility.py` `def dump(data: Any) -> str:` |
| `ha_config_get_automation` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 (automatic_read) | upstream:ha_config_get_automation (automatic_read in stock policies 7.14.2 through 8.6.0; README reviewed healthy pairing 8.4.3/8.5.0; 8.6.0 adapter ha-mcp-8.6.0-public-reads-v1); core.automation_configuration_read (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | complete | Delegated exact-schema read of one automation config; same stored-config coverage as get_automation_config, via upstream. | `upstream_tool_policy_9_2_0.json` `"ha_config_get_automation"`<br>`upstream_reads_8_6.py` `INPUT_FINGERPRINTS = {'ha_config_get_automation'`<br>`routes.py` `"ha_config_get_automation"` |
| `capture_automation_baseline` | direct_ha_api | loaded_automation_entities-v1 (ANALYTICAL_PROVIDER_POLICIES) | native (ENGINEERING_NATIVE); core.automation_baseline_metadata_read + basic_rest_read + basic_websocket_read + non_device_registry_read + direct_device_registry_read + automation_configuration_read | partial | Captures loaded automation entities and per-automation stored config via GET /config/automation/config/{verified_configuration_id}; evidence snapshot, not a general reader. HAMCP-307: device, state and entity-registry inventory reads are bounded to 16 MiB each and decoded keeping only the projected keys, so a 10,000-entity house fits per read; the 32 MiB transport total still covers both fences and can refuse a capture with many devices (response_limit). | `routing.py` `loaded_automation_entities-v1`<br>`capture_contracts.py` `GET /config/automation/config/{verified_configuration_id}`<br>`routes.py` `"capture_automation_baseline"` |
| `internal:dependency_index_loaded_config` | direct_ha_api | dependency index loaded source (HAMCP-212/227); WebSocket automation/config + search/related | native; batch_command_allowed allow-list; core.basic_websocket_read / automation_configuration_read | partial | Dependency tools (entity_dependency_analysis, change_impact_analysis, configuration_integrity_analysis) read loaded automation config per automation entity with an id; falls back to REST /config/automation/config/{id}. Bounded by index limits; truncation marks sources partial. | `provider.py` `batch_command_allowed({"type": "automation/config"`<br>`provider.py` `rest_path("/config/automation/config/{}", internal_id)` |
| `ha_search` | engineering native search (mounted_configuration: the read-only configuration mount) | native-search-read-v1: HAMCP-537 native automation bodies | Engineering-native (BETA_NATIVE ha_search); the read-only configuration mount named by search.core_contracts.CONFIG_FILES (routes.STATIC_TOOL_MOUNTED_SOURCES ha_search, a closed, test-pinned entry that is not a Core-independence entry), read once per search with no Core API call; the loaded entities and the registry that map each body are Core reads under the request's Core lease; no sub-call page and no fallback (D-7) | partial | Only when search_types names automation. The universe is the loaded automation entities; each body from the files is tied to one by its id (the registry unique_id, platform automation, else a single entity's id attribute) or, for an item without an id, by a unique alias equal to the friendly name of a single id-less entity; a duplicate id ties nothing. The files are configuration.yaml and its !include, !include_dir_* and package files, at most 1,000 files, 4 MiB a file and 8 MiB a search, include depth 8, under a 10-second deadline; secrets.yaml is never opened and !secret and !env_var are never resolved (a secret's name is matchable, its value never, D-1). A body is scored as read (numeric values included) and then dropped; a record never carries it. A read that fails as a whole leaves every row name-only, not_searched body_source_failed with a null count; a loaded entity with no single readable body is name-only, not_searched body_not_read (counted in entities); a file item whose id was withheld is not_searched body_id_withheld (counted in file items, HAMCP-596); a file item that maps to no loaded entity raises the config_files_differ warning. Bodies are the files as saved, not what Core loaded (metadata config_bodies files_as_saved). Replaces the HAMCP-501 automation sub-call pages (removed). | `config_files.py` `def read_bodies(`<br>`core_contracts.py` `CONFIG_FILES = MountedSource(`<br>`routes.py` `STATIC_TOOL_MOUNTED_SOURCES: Mapping[str, tuple[str, ...]] = MappingProxyType(`<br>`configs.py` `def _automation_map(` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_change_plan` | create, update | RISK_ASSESSMENT capability; legacy ChangeOperation plan -> approve_change_plan -> apply_change_plan; core.dependency_helper_planning for planning reads | native; planning core.dependency_helper_planning (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)); apply via F3 core.governed_configuration_operation (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) + core.f3_mutation_verification (compiled-active, seq 15) | Legacy automation plan: GET /config/automation/config/{id}; create refused if id exists, update refused if absent; no_change when identical; the plan itself dispatches no write. UNCERTAIN: docs/CHANGE_GOVERNANCE.md says only create_automation/update_automation accepted, create_plan does ChangeOperation(operation) over the whole enum (verify tool-level input schema before relying on either). | `routing.py` `"create_change_plan"`<br>`routes.py` `"create_change_plan"`<br>`service.py` `def create_plan`<br>`models.py` `class ChangeOperation` |
| `create_configuration_plan` | create, update | RISK_ASSESSMENT; <=8 operations, resource_type automation\|script\|helper(input_boolean,input_number); actions create\|update only; non-atomic, stop on first failure, no auto rollback | native; planning core.dependency_helper_planning (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)); apply F3 core.governed_configuration_operation (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) + core.f3_mutation_verification (compiled-active, seq 15) | Generic governed configuration path: closed resource set {automation, script, helper(input_boolean\|input_number)} x {create, update}. Delete and scene edit are NOT covered by this profile; they need their own signed profiles. Group YAML, template YAML, scene create, blueprint files, packages are not resource types. | `routing.py` `"create_configuration_plan"`<br>`service.py` `SUPPORTED_CONFIGURATION_RESOURCES =`<br>`service.py` `SUPPORTED_CONFIGURATION_ACTIONS =`<br>`profiles.py` `"core.governed_configuration_operation"`<br>`strategies.py` `CAPABILITY_IDENTITIES =` |
| `apply_change_plan` | create, update, delete | requires exact-hash external approval; F3 dispatch by f3_requirements(); downstream authority acquires the profile per step | native (CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY); per-step core.governed_configuration_operation (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) + core.f3_mutation_verification (compiled-active, seq 15) | f3_requirements() adds core.governed_configuration_operation for automation/script/input_boolean/input_number create\|update; delete adds core.configuration_delete_operation; scene update adds core.scene_configuration_operation; scene create and created-scene delete add core.scene_create_delete_operation; created-helper delete adds core.created_helper_delete_operation; any other identity gets core.unsupported_f3_operation (no lease). Dormant profile -> pending_signed_registry_admission. | `routes.py` `def f3_requirements`<br>`routes.py` `_F3_GOVERNED_CONFIGURATION_OPERATIONS =`<br>`governance.py` `apply_change_plan":` |
| `create_configuration_delete_plan` | delete | OPERATIONAL_ADMINISTRATION; 1-8 automation/script targets; pre-image captured, consumers disclosed, rollback recreates | signed:core.configuration_delete_operation (state: compiled; signed for Core 2026.10.1 since registry sequence 13 and for 2026.10.3 since sequence 14, both carried by sequence 15; not signed for 2026.10.0 - repo data only, deployment unknown) | Only automation and script resource types can be deleted (CORE_CONFIGURATION_DELETE_PROFILES resource_types). Scenes, groups, templates, helpers, blueprint files are not deletable. | `routing.py` `"create_configuration_delete_plan"`<br>`routes.py` `CONFIGURATION_DELETE_PROFILE =`<br>`profiles.py` `CORE_CONFIGURATION_DELETE_PROFILES =` |
| `upsert_automation` | create, update | PROHIBITED (LEGACY_AUTOMATION_WRITE); redirects to create_change_plan -> approve_change_plan -> apply_change_plan | prohibited (fails closed, GovernanceError PROVIDER_PROHIBITED); no write reachable | Negative path: raises PROVIDER_PROHIBITED with replacement create_change_plan; never dispatches. | `routing.py` `"upsert_automation": ProviderCapability`<br>`compatibility.py` `async def upsert_automation` |
| `delete_automation` | delete | PROHIBITED (UNGOVERNED_PHYSICAL_ACTION); fallback none; use create_configuration_delete_plan | prohibited (operation_prohibited, fallback none) | Negative path only; legacy delete never dispatches. | `routing.py` `"delete_automation": ProviderCapability`<br>`compatibility.py` `async def delete_automation` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-001 | YAML-defined automations (automations.yaml without ids / packages) stored config | new_reader_contract | The YAML adapter fixes the file to configuration.yaml, its L2 deny floor includes packages, and it returns !include as text without following it; a reader purpose only selects dotted paths inside that adapter, so a purpose alone reaches none of these files. Closure needs an explicitly reviewed extension or a new bounded file-reader contract (fixed allowlist, size bounds, !secret never resolved) with any adapter and admission work, then an audited purpose. No Core profile is implied. HAMCP-264 covers packages; automation YAML without ids is not named in any register row. | HAMCP-264 |

<a id="scripts"></a>
#### Scripts (`scripts`)

Completeness: **partial**. No Engineering-native client tool returns a script config; the delegated ha_config_get_script reads one script by id. Enumeration beyond the state+registry inventory reads configuration.yaml and its inline packages only, through the dependency_index YAML reader (HAMCP-264); scripts.yaml, other includes and labeled keys are not read. Writes: governed create/update and delete via profiles.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_get_script` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 (automatic_read) | upstream:ha_config_get_script (automatic_read in stock policies 7.14.2 through 8.6.0; reviewed pairing 8.4.3/8.5.0); core.basic_websocket_read (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | complete | Delegated exact read of one script's stored config. | `upstream_tool_policy_9_2_0.json` `"ha_config_get_script"`<br>`upstream_reads_8_6.py` `'ha_config_get_script': '`<br>`routes.py` `"ha_config_get_script"` |
| `internal:dependency_script_loaded_reader` | direct_ha_api | script_sources LOADED_SCRIPT_SOURCE loaded_websocket (script/config + search/related) | native; core.basic_websocket_read | partial | Scripts read from loaded WebSocket config only for script entities present in state and not unavailable; MAX_SCRIPT_SOURCES=1000 and SCRIPT_SCAN_SECONDS=60 bound it. configuration_integrity_analysis consumes the visible diagnostic (HAMCP-482) within MAX_SCRIPT_REFERENCES=10000 and MAX_SCRIPT_DYNAMIC_REFERENCES=1000; withdrawn provider authority withholds it. | `script_sources.py` `LOADED_SCRIPT_SOURCE =`<br>`script_sources.py` `MAX_SCRIPT_SOURCES =`<br>`provider.py` `batch_command_allowed({"type": "script/config"` |
| `internal:script_dependency_reader` | upstream_read_gateway | script_dependency_reader (ha_config_get_script), STORED_SCRIPT_SOURCE stored_delegated [gateway_reader:script_dependency_reader] | upstream:ha_config_get_script (automatic_read in stock policies 7.14.2 through 8.6.0); core.basic_websocket_read | partial | Internal purpose-bound stored read used as fallback to the loaded read (HAMCP-212) with require_unmodified_script checks; no client-visible tool binds to it directly. | `script_sources.py` `STORED_SCRIPT_SOURCE =`<br>`upstream_read_gateway.py` `require_unmodified_script=True,` |
| `internal:dependency_yaml_scripts` | upstream_read_gateway (dependency_index YAML reader) | YAML_READER_PURPOSES dependency_index (dependency_index_yaml_read) [yaml_reader:dependency_index, gateway_reader:yaml_config_reader] | upstream:ha_config_get_yaml (same admission as the special adapter); application.py wires the dependency provider's yaml_reader_factory to yaml_config_reader(purpose=dependency_index) with the shared audit; without an admitted catalog the rows are unavailable with yaml_reader_not_admitted | partial | YAML scripts under script: in configuration.yaml and inline packages, keyed by object id, join entity_dependency_analysis and configuration_integrity_analysis (a loaded-script diagnostic analysis of the same script wins; HAMCP-482), change_impact_analysis and plan disclosures as the partition's script row. No script-call graph edges. scripts.yaml is not followed. | `upstream_read_gateway.py` `"dependency_index": (DEPENDENCY_YAML_PATHS`<br>`yaml_sources.py` `READER_PURPOSE = "dependency_index"`<br>`yaml_sources.py` `async def collect_yaml_sources(`<br>`application.py` `yaml_config_reader(audit=audit, purpose="dependency_index")` |
| `ha_search` | engineering native search (mounted_configuration: the read-only configuration mount) | native-search-read-v1: HAMCP-537 native script bodies | Engineering-native (BETA_NATIVE ha_search); the read-only configuration mount named by search.core_contracts.CONFIG_FILES (routes.STATIC_TOOL_MOUNTED_SOURCES ha_search, a closed, test-pinned entry that is not a Core-independence entry), read once per search with no Core API call; the loaded entities and the registry that map each body are Core reads under the request's Core lease; no sub-call page and no fallback (D-7) | partial | Only when search_types names script. The universe is the loaded script entities; each body from the files is tied to one by its key (the registry unique_id, platform script, else script.<key>). The files are configuration.yaml and its !include, !include_dir_* and package files, at most 1,000 files, 4 MiB a file and 8 MiB a search, include depth 8, under a 10-second deadline; secrets.yaml is never opened and !secret and !env_var are never resolved (a secret's name is matchable, its value never, D-1). A body is scored as read (numeric values included) and then dropped; a record never carries it. A read that fails as a whole leaves every row name-only, not_searched body_source_failed with a null count; a loaded entity with no single readable body is name-only, not_searched body_not_read (counted in entities); a file item whose key was withheld is not_searched body_id_withheld (counted in file items, HAMCP-596); a file item that maps to no loaded entity raises the config_files_differ warning. Bodies are the files as saved, not what Core loaded (metadata config_bodies files_as_saved). Replaces the HAMCP-501 script sub-call pages (removed). | `config_files.py` `def read_bodies(`<br>`core_contracts.py` `CONFIG_FILES = MountedSource(`<br>`routes.py` `STATIC_TOOL_MOUNTED_SOURCES: Mapping[str, tuple[str, ...]] = MappingProxyType(`<br>`configs.py` `def _script_map(` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_configuration_plan` | create, update | RISK_ASSESSMENT; <=8 operations, resource_type automation\|script\|helper(input_boolean,input_number); actions create\|update only; non-atomic, stop on first failure, no auto rollback | native; planning core.dependency_helper_planning (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)); apply F3 core.governed_configuration_operation (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) + core.f3_mutation_verification (compiled-active, seq 15) | Generic governed configuration path: closed resource set {automation, script, helper(input_boolean\|input_number)} x {create, update}. Delete and scene edit are NOT covered by this profile; they need their own signed profiles. Group YAML, template YAML, scene create, blueprint files, packages are not resource types. | `routing.py` `"create_configuration_plan"`<br>`service.py` `SUPPORTED_CONFIGURATION_RESOURCES =`<br>`service.py` `SUPPORTED_CONFIGURATION_ACTIONS =`<br>`profiles.py` `"core.governed_configuration_operation"`<br>`strategies.py` `CAPABILITY_IDENTITIES =` |
| `apply_change_plan` | create, update, delete | requires exact-hash external approval; F3 dispatch by f3_requirements(); downstream authority acquires the profile per step | native (CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY); per-step core.governed_configuration_operation (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) + core.f3_mutation_verification (compiled-active, seq 15) | f3_requirements() adds core.governed_configuration_operation for automation/script/input_boolean/input_number create\|update; delete adds core.configuration_delete_operation; scene update adds core.scene_configuration_operation; scene create and created-scene delete add core.scene_create_delete_operation; created-helper delete adds core.created_helper_delete_operation; any other identity gets core.unsupported_f3_operation (no lease). Dormant profile -> pending_signed_registry_admission. | `routes.py` `def f3_requirements`<br>`routes.py` `_F3_GOVERNED_CONFIGURATION_OPERATIONS =`<br>`governance.py` `apply_change_plan":` |
| `create_configuration_delete_plan` | delete | OPERATIONAL_ADMINISTRATION; 1-8 automation/script targets; pre-image captured, consumers disclosed, rollback recreates | signed:core.configuration_delete_operation (state: compiled; signed for Core 2026.10.1 since registry sequence 13 and for 2026.10.3 since sequence 14, both carried by sequence 15; not signed for 2026.10.0 - repo data only, deployment unknown) | Only automation and script resource types can be deleted (CORE_CONFIGURATION_DELETE_PROFILES resource_types). Scenes, groups, templates, helpers, blueprint files are not deletable. | `routing.py` `"create_configuration_delete_plan"`<br>`routes.py` `CONFIGURATION_DELETE_PROFILE =`<br>`profiles.py` `CORE_CONFIGURATION_DELETE_PROFILES =` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-002 | Complete script enumeration beyond state and registry inventory | feature_work | Enumeration source for stored scripts independent of loaded state: HAMCP-264 reads configuration.yaml and inline packages only; scripts.yaml (where UI scripts live) and other includes need the reader contract in RCG-016 | HAMCP-264 |
| RCG-003 | Script blueprint bodies not resolved in dependency analysis | feature_work | Resolve use_blueprint in scripts like automations. Unassigned candidate: HAMCP-264's scope names YAML, template, package and stored-script reads, not blueprint-body expansion. | - |

<a id="scenes"></a>
#### Scenes (`scenes`)

Completeness: **partial**. Native list of loaded scene entities (list_scenes, HAMCP-445), single-scene delegated read and loaded-membership references; no list of stored scene configs. Write edits existing UI scenes; scene create and the delete of a created scene are implemented under a runtime-only profile that registry sequence 19 signs for Core 2026.11.0 and 2026.11.3 only (HAMCP-329; deployed registry state unknown).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_get_scene` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 (automatic_read); scene_id required | upstream:ha_config_get_scene (automatic_read in stock policies 7.14.2 through 8.6.0; reviewed pairing 8.4.3/8.5.0); core.basic_websocket_read (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | partial | Delegated read of one scene by scene_id (scene_identity_required otherwise). Listing is via the native list_scenes (HAMCP-445), ha_search or ha_get_state. UNCERTAIN: whether upstream returns YAML-defined scene config (upstream behavior not verified). | `upstream_tool_policy_9_2_0.json` `"ha_config_get_scene"`<br>`upstream_reads_8_6.py` `if name == "ha_config_get_scene"`<br>`routes.py` `"ha_config_get_scene"` |
| `list_scenes` | direct_ha_api | scene_list_read_v1 | native; core.basic_rest_read + core.non_device_registry_read compiled-active | partial | HAMCP-445 (HAMCP-591 PR 1): Engineering-native list of the loaded scene.* entities from GET /api/states, with each scene's platform from config/entity_registry/list, under the request's Core lease. Returns entity_id, name, icon, scene_id (the id attribute, null for an integration scene), member_count, entity_ids (at most 200, with entity_ids_truncated), platform with platform_status and invalid_fields; the state (last activation time), context and other attributes are not returned, and no scene body is read. Pages of at most 200 by entity_id with a set-bound cursor; partial with reasons when the registry is unavailable, a field drifts or a member list is capped. | `routing.py` `"list_scenes": ProviderCapability`<br>`routes.py` `"list_scenes": ("core.basic_rest_read"`<br>`service.py` `async def list_scenes(` |
| `internal:dependency_scene_membership` | direct_ha_api | global_sources membership from loaded state entity_id attributes (HAMCP-227) | native; no extra request beyond states inventory | partial | Scenes' member entities come from loaded state attributes, labelled 'loaded membership (state attributes), not stored configuration'; MAX_SCENE_SOURCES=1000, MAX_MEMBERS_PER_SOURCE=256. Stored scene config is not read by the index. | `global_sources.py` `MEMBERSHIP_LABEL =`<br>`global_sources.py` `MAX_SCENE_SOURCES =`<br>`global_sources.py` `def collect_membership_sources` |
| `ha_search` | engineering native search (direct_ha_api Core reads) | native-search-read-v1: HAMCP-537 native scenes | Engineering-native (BETA_NATIVE ha_search); the states and entity registry reads of search.core_contracts under the request's Core lease; no sub-call page and no fallback (D-7) | partial | Only when search_types names scene. The universe is the loaded scene entities; a scene's corpus is its state attributes id, icon and entity_id and its name, and its scene_id is the registry storage key, else the slug. A scene whose attributes are not usable is name-only, not_searched body_not_read. No stored scene configuration is read. Replaces the HAMCP-501 scene sub-call pages (removed). | `configs.py` `def _scenes(` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_scene_configuration_plan` | update, create | OPERATIONAL_ADMINISTRATION; action update (default): exactly one existing UI-managed scene by exact config id; action create: one new UI scene under a config id no scene uses; saving never activates the scene | update: signed:core.scene_configuration_operation (state: compiled-runtime-only; signed in registry seq 15 for Core 2026.10.3 only; dormant on 2026.10.0/.1; docs still say planned seq 16 - stale vs registry data; deployment unknown). create: core.scene_create_delete_operation (runtime-only, compiled for Core 2026.11.0; signed in registry seq 19 for Core 2026.11.0 and 2026.11.3 only; elsewhere refuses with pending_signed_registry_admission; deployment unknown) | Update edits name/icon/entities of one existing UI scene. Create (HAMCP-329) requires name and entities, refuses entity_id and null values, rechecks absence at preflight and awaits registration by a bounded poll; Home Assistant assigns the entity_id. The scene services scene.create, scene.apply, scene.delete, scene.reload and scene.turn_on are never sent. DELETE config is never sent by an update or a create; the only DELETE is the separately approved rollback_change of a verified create, under the same runtime-only profile. YAML/integration/disabled scenes refused. Verification scope is stored_configuration_and_registry_identity; loaded state not verified. | `routing.py` `"create_scene_configuration_plan"`<br>`scene_configuration.py` `CREATE_ACTION = "create"`<br>`routes.py` `SCENE_CREATE_DELETE_PROFILE =`<br>`scene_configuration.py` `NEVER_SENT =`<br>`scene_configuration.py` `ACTION = "update"`<br>`routes.py` `SCENE_CONFIGURATION_PROFILE =` |
| `apply_change_plan` | create, update, delete | requires exact-hash external approval; F3 dispatch by f3_requirements(); downstream authority acquires the profile per step | native (CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY); per-step core.governed_configuration_operation (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) + core.f3_mutation_verification (compiled-active, seq 15) | f3_requirements() adds core.governed_configuration_operation for automation/script/input_boolean/input_number create\|update; delete adds core.configuration_delete_operation; scene update adds core.scene_configuration_operation; scene create and created-scene delete add core.scene_create_delete_operation; created-helper delete adds core.created_helper_delete_operation; any other identity gets core.unsupported_f3_operation (no lease). Dormant profile -> pending_signed_registry_admission. | `routes.py` `def f3_requirements`<br>`routes.py` `_F3_GOVERNED_CONFIGURATION_OPERATIONS =`<br>`governance.py` `apply_change_plan":` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-004 | Scene create (new scene): registry sequence 19 signs core.scene_create_delete_operation for Core 2026.11.0 and 2026.11.3 only; it stays refused on Core 2026.10.x (deployed registry state unknown) | new_signed_profile | HAMCP-329 (HAMCP-071 Part 3): create_scene_configuration_plan action=create (new config id, absence check, exact readback, never activated) runs only once a signed Core registry entry for Core 2026.11.0 or 2026.11.3 admits core.scene_create_delete_operation (registry sequence 19 carries that entry for 2026.11.0 and 2026.11.3; deployed registry state unknown); until then it refuses with pending_signed_registry_admission. scene.create is never sent and the update profile still covers update only. | HAMCP-071, HAMCP-329 |
| RCG-005 | Scene delete: only the rollback of a governed scene create, signed in registry sequence 19 for Core 2026.11.0 and 2026.11.3 only | new_signed_profile | HAMCP-329/298: the only scene DELETE is the separately approved rollback_change of a scene Engineering created, under core.scene_create_delete_operation, which registry sequence 19 signs for Core 2026.11.0 and 2026.11.3 only. create_configuration_delete_plan and core.configuration_delete_operation still cover automation and script only; a delete plan for a scene Engineering did not create needs its own scope decision and signed profile. | HAMCP-071, HAMCP-329, HAMCP-298 |
| RCG-006 | Stored scene configuration in dependency index (membership only) | feature_work | Read stored scene config instead of loaded attributes | HAMCP-227 |
| RCG-007 | Loaded (runtime) scene state is not verified after a save; verification covers the stored configuration and registry identity only. | feature_work | HAMCP-262: a post-save reload signal correlated to the save, if pinned Core offers one; otherwise 'not verified' stays truthful. | HAMCP-262 |

<a id="groups"></a>
#### Groups (YAML group: and group helpers) (`groups`)

Completeness: **partial**. Native list of loaded group entities (list_groups, HAMCP-591). YAML group: readable only if defined directly in configuration.yaml; group helpers and groups in packages/includes are not stored-config readable; no group write path (helper type set is input_boolean/input_number).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_list_groups` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 (automatic_read) | upstream:ha_config_list_groups (automatic_read in stock policies 7.14.2 through 8.6.0); core.basic_websocket_read (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | partial | Delegated paged list (limit/offset) of groups. UNCERTAIN: upstream semantics - believed to list service-created groups, not YAML group: definitions or group helper config entries; verify upstream source. | `upstream_tool_policy_9_2_0.json` `"ha_config_list_groups"`<br>`upstream_reads_8_6.py` `'ha_config_list_groups': '`<br>`routes.py` `"ha_config_list_groups"` |
| `list_groups` | direct_ha_api | group_list_read_v1 | native; core.basic_rest_read compiled-active | partial | HAMCP-591 PR 1: Engineering-native list of the loaded group.* entities from GET /api/states (search.core_contracts state_rows) under the request's Core lease. Returns entity_id, object_id, friendly_name, icon, state, member_count, entity_ids (at most 200, with entity_ids_truncated), order, auto, last_changed, last_updated, last_reported, context (id, parent_id, user_id) and invalid_fields. Runtime state only: no YAML group: definition or group helper config entry is read. Pages of at most 200 by entity_id with a set-bound cursor; partial with reasons when rows are dropped, a field drifts or a member list is capped. | `routing.py` `"list_groups": ProviderCapability`<br>`routes.py` `"list_groups": ("core.basic_rest_read"`<br>`service.py` `async def list_groups(` |
| `internal:dependency_group_membership` | direct_ha_api | global_sources membership from loaded state entity_id attributes (HAMCP-227) | native | partial | Old-style group.* members come from loaded state attribute entity_id (runtime membership); group helpers appear via state too. MAX_GROUP_SOURCES=1000. | `global_sources.py` `MAX_GROUP_SOURCES =`<br>`global_sources.py` `GLOBAL_SOURCE_TYPES =` |
| `get_configuration_definitions` | engineering (admitted YAML reader + direct_ha_api) | configuration_definitions_read_v1; READER_PURPOSE configuration_definitions -> YAML_READER_PURPOSES (configuration_definitions_yaml_read) | native (ENGINEERING_NATIVE) over upstream:ha_config_get_yaml (8.4.3/8.5.0/9.1.0 admitted, 8.6.0 held) + config/entity_registry/list, entity/source, config_entries/get (signed core.basic_rest_read/basic_websocket_read/non_device_registry_read; compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | partial | Projects group: YAML definitions at the fixed configuration.yaml path group (and group config entries only as 'definition_not_readable_without_flow'); group is one of 12 INTEGRATIONS. UI group helper options unreadable (config_entries/get omits data/options). | `routing.py` `configuration_definitions_read_v1`<br>`upstream_read_gateway.py` `YAML_READER_PURPOSES = MappingProxyType`<br>`contracts.py` `READER_PURPOSE =` |
| `ha_config_get_yaml` | upstream_read_gateway (special adapter) | ha-mcp-{version}-yaml-fragment-read-v1; ALLOWED_FILE=configuration.yaml | upstream:ha_config_get_yaml (optional tool; ha-mcp 8.4.3, 8.5.0 and 9.1.0 admitted, 8.6.0 held; needs ha_mcp_tools component + filesystem tools flag); core.basic_rest_read + core.basic_websocket_read | partial | Reads ONE dotted mapping-key path (<=8 segments, no list indices) of configuration.yaml only. All other files incl. secrets.yaml and packages/ refused before any upstream call. !include returned as text, never followed. !secret/!env_var -> {secret_ref/env_var_ref} markers, values never returned. Redaction is best-effort (capabilities matrix: best_effort_redaction_partial_disclosed). | `upstream_yaml_reader.py` `ALLOWED_FILE =`<br>`upstream_yaml_reader.py` `YAML_PATH_PATTERN)`<br>`upstream_yaml_reader.py` `_L2_SEGMENTS =`<br>`routes.py` `"ha_config_get_yaml"` |
| `ha_config_list_helpers` | upstream_read_gateway | ha-mcp-8.6.0-public-reads-v1 (automatic_read) | upstream:ha_config_list_helpers; core.basic_websocket_read | partial | Overlap with the helper research group: lists helper entities (includes group helpers). See research_helpers output for completeness. | `upstream_reads_8_6.py` `'ha_config_list_helpers': '`<br>`routes.py` `"ha_config_list_helpers"` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_configuration_plan` | create, update | RISK_ASSESSMENT; <=8 operations, resource_type automation\|script\|helper(input_boolean,input_number); actions create\|update only; non-atomic, stop on first failure, no auto rollback | native; planning core.dependency_helper_planning (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)); apply F3 core.governed_configuration_operation (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) + core.f3_mutation_verification (compiled-active, seq 15) | Generic governed configuration path: closed resource set {automation, script, helper(input_boolean\|input_number)} x {create, update}. Delete and scene edit are NOT covered by this profile; they need their own signed profiles. Group YAML, template YAML, scene create, blueprint files, packages are not resource types. | `routing.py` `"create_configuration_plan"`<br>`service.py` `SUPPORTED_CONFIGURATION_RESOURCES =`<br>`service.py` `SUPPORTED_CONFIGURATION_ACTIONS =`<br>`profiles.py` `"core.governed_configuration_operation"`<br>`strategies.py` `CAPABILITY_IDENTITIES =` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-008 | Group helper (config entry) stored options | new_signed_profile | First an owner decision (HAMCP-232 OD-1: the options baseline is never a general read); if reversed, a new signed read-only options-flow profile (open, read suggested values, abort; no submit reachable). See helpers_options_supported. | HAMCP-232 |
| RCG-009 | Group YAML in packages/ or !include files | new_reader_contract | As RCG-016: The YAML adapter fixes the file to configuration.yaml, its L2 deny floor includes packages, and it returns !include as text without following it; a reader purpose only selects dotted paths inside that adapter, so a purpose alone reaches none of these files. Closure needs an explicitly reviewed extension or a new bounded file-reader contract (fixed allowlist, size bounds, !secret never resolved) with any adapter and admission work, then an audited purpose. No Core profile is implied. | HAMCP-264 |
| RCG-010 | No group create/update/delete write path | new_signed_profile | ha_config_set_group/remove_group are persistent_write upstream and unadmitted; a governed group operation would need a new profile (overlap with helper research) | - |

<a id="blueprints"></a>
#### Blueprints (`blueprints`)

Completeness: **partial**. Source and inventory readable for automation/script domains; no write path (no governed blueprint file operation); dependency index resolves automation blueprints only.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_blueprint` | engineering (mounted read-only config dir) | bounded_blueprint_source_read (DIRECT_HA_READ_POLICIES) | native; CORE_INDEPENDENT_STATIC_TOOLS basis mounted_read_only_source (no Core API call) | partial | YAML of one blueprint from mounted /homeassistant/blueprints or /config/blueprints; realpath-confined, .yaml/.yml only. HAMCP-592 PR-6: data is the file text after sanitize_untrusted_data with the request's known secrets and no string bound (Josh, Q-N: "QN 1"); a clean file is byte-identical. Metadata adds path, domain, name, blueprint_metadata, inputs and config, parsed file-only with a private SafeLoader (!input named, other tags None, alias-expanded node and depth bounds) and sanitized (max_string 2,048). The whole file is sanitized, then cut at MAX_CHARS (60,000) characters with a marker appended, and there is no continuation argument, so the read is complete only below that bound; a truncated source is not parsed. used_by is not served (RCG-095). | `routing.py` `bounded_blueprint_source_read`<br>`compatibility.py` `async def get_blueprint`<br>`routes.py` `mounted_read_only_source`<br>`compatibility.py` `BLUEPRINT_TRUNCATION_MARKER = "\n... [truncated]"`<br>`compatibility.py` `def _blueprint_reply(` |
| `list_blueprints` | direct_ha_api | bounded_blueprint_inventory_read (DIRECT_HA_READ_POLICIES) | native (TRANSITIONAL_DIRECT); core.basic_websocket_read (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | partial | WebSocket blueprint/list for domain automation or script (inventory metadata, no source). Delivery is truncated at MAX_CHARS (60,000) characters with a marker and no continuation argument, so the read is complete only below that bound. | `routing.py` `bounded_blueprint_inventory_read`<br>`compatibility.py` `async def list_blueprints`<br>`routes.py` `"list_blueprints"`<br>`compatibility.py` `def dump(data: Any) -> str:` |
| `ha_get_blueprint` | upstream_read_gateway (special adapter) | ha-mcp-9.2.0-blueprint-list-get-v1 (exposed name for upstream ha_manage_blueprints) | upstream:ha_manage_blueprints (mixed_or_requires_wrapper, present from policy 8.5.0; 8.5.0 adapter ha-mcp-8.5.0-blueprint-list-get-v1; 8.6.0 adapter ha-mcp-8.6.0-blueprint-list-get-v1); core.basic_websocket_read (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | complete | Only two constructed argument shapes (list by domain / get by path) reach upstream; mixed upstream tool never public. | `upstream_blueprint.py` `ADAPTER_BINDINGS =`<br>`upstream_tool_policy_9_2_0.json` `"ha_manage_blueprints"`<br>`routes.py` `"ha_get_blueprint"` |
| `internal:dependency_blueprint_resolution` | engineering (mounted blueprint reader) | dependency index _read_blueprint_with_status; BLUEPRINT_SOURCE capability | native; bounds MAX_BLUEPRINT_SOURCE_BYTES=1,048,576, MAX_BLUEPRINT_RESOLUTION_NODES=10,000 | partial | Automation use_blueprint paths are resolved to blueprint source for dependency roles. Script blueprint bodies unresolved (script_call_blueprint_body_unresolved). | `provider.py` `_read_blueprint_with_status(path) ⏎ if isinstance(path, str)`<br>`script_calls.py` `script_call_blueprint_body_unresolved` |
| `check_config` | direct_ha_api | configuration_validation_read (DIRECT_HA_READ_POLICIES) | native; core.configuration_validation (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | complete | POST /config/core/check_config: validates the whole on-disk configuration (YAML incl. packages/templates/groups) and returns pass/fail plus error text; does not return file content. Validity signal for YAML sources otherwise unreadable. | `routing.py` `configuration_validation_read`<br>`compatibility.py` `async def check_config`<br>`routes.py` `"check_config"` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-011 | Script blueprint body resolution in dependency analysis | feature_work | Extend blueprint resolution to scripts. Unassigned candidate: HAMCP-264's scope names YAML, template, package and stored-script reads, not blueprint-body expansion. | - |
| RCG-012 | Blueprint write/import | owner_decision | No blueprint write path exists or is planned in source; decide if required | - |
| RCG-095 | get_blueprint used_by (the automations and scripts that use a blueprint) | feature_work | get_blueprint reads the file only, without Home Assistant Core, and names the gap in a warning; serving used_by needs a Core-backed read. | HAMCP-601 |

### YAML, packages, secrets and restore state

<a id="yaml-templates"></a>
#### YAML templates (`yaml_templates`)

Completeness: **partial**. The dependency index reads template: from configuration.yaml and its inline packages through the dependency_index YAML reader purpose (HAMCP-264), at most partial because labeled keys, includes and package directories are not read; application.py wires the reader; get_configuration_definitions projects template: from configuration.yaml; UI template helpers unreadable without an options flow.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_configuration_definitions` | engineering (admitted YAML reader + direct_ha_api) | configuration_definitions_read_v1; READER_PURPOSE configuration_definitions -> YAML_READER_PURPOSES (configuration_definitions_yaml_read) | native (ENGINEERING_NATIVE) over upstream:ha_config_get_yaml (8.4.3/8.5.0/9.1.0 admitted, 8.6.0 held) + config/entity_registry/list, entity/source, config_entries/get (signed core.basic_rest_read/basic_websocket_read/non_device_registry_read; compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | partial | template is one of 12 INTEGRATIONS: fixed configuration.yaml path 'template' (and sensor/binary_sensor platform lists) projected through a positive per-key allowlist: partial because credential text withheld, packages/includes not followed, UI template helpers reported as definition_not_readable_without_flow. UNCERTAIN: whether trigger-based template blocks are projected in full (schema allowlist not inspected). | `routing.py` `configuration_definitions_read_v1`<br>`upstream_read_gateway.py` `YAML_READER_PURPOSES = MappingProxyType`<br>`contracts.py` `READER_PURPOSE =` |
| `ha_config_get_yaml` | upstream_read_gateway (special adapter) | ha-mcp-{version}-yaml-fragment-read-v1; ALLOWED_FILE=configuration.yaml | upstream:ha_config_get_yaml (optional tool; ha-mcp 8.4.3, 8.5.0 and 9.1.0 admitted, 8.6.0 held; needs ha_mcp_tools component + filesystem tools flag); core.basic_rest_read + core.basic_websocket_read | partial | Reads ONE dotted mapping-key path (<=8 segments, no list indices) of configuration.yaml only. All other files incl. secrets.yaml and packages/ refused before any upstream call. !include returned as text, never followed. !secret/!env_var -> {secret_ref/env_var_ref} markers, values never returned. Redaction is best-effort (capabilities matrix: best_effort_redaction_partial_disclosed). | `upstream_yaml_reader.py` `ALLOWED_FILE =`<br>`upstream_yaml_reader.py` `YAML_PATH_PATTERN)`<br>`upstream_yaml_reader.py` `_L2_SEGMENTS =`<br>`routes.py` `"ha_config_get_yaml"` |
| `render_template` | direct_ha_api | bounded_template_render_read (DIRECT_HA_READ_POLICIES) | native; core.template_semantics (compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | partial | Renders a caller-supplied Jinja template against live state; evaluates but does not read stored template: YAML/helper configuration. | `routing.py` `bounded_template_render_read`<br>`routes.py` `"render_template"` |
| `internal:dependency_yaml_templates` | upstream_read_gateway (dependency_index YAML reader) | YAML_READER_PURPOSES dependency_index (dependency_index_yaml_read) [yaml_reader:dependency_index, gateway_reader:yaml_config_reader] | upstream:ha_config_get_yaml (same admission as the special adapter); application.py wires the dependency provider's yaml_reader_factory to yaml_config_reader(purpose=dependency_index) with the shared audit; without an admitted catalog the rows are unavailable with yaml_reader_not_admitted | partial | Reads the fixed configuration.yaml paths template, script and homeassistant.packages (homeassistant only to classify packages). Template entities in configuration.yaml and inline packages feed entity_dependency_analysis, change_impact_analysis, configuration_integrity_analysis (HAMCP-482, within the 10,000-reference partition budget; dynamic expressions stay a template_dynamic_reference_unresolved count) and plan disclosures through the HAMCP-227 diagnostic partition. At most partial: labeled keys, includes and package directories are not read; UI template helpers are counted, never read; !secret/!env_var markers are replaced before extraction. | `upstream_read_gateway.py` `"dependency_index": (DEPENDENCY_YAML_PATHS`<br>`yaml_sources.py` `READER_PURPOSE = "dependency_index"`<br>`yaml_sources.py` `async def collect_yaml_sources(`<br>`application.py` `yaml_config_reader(audit=audit, purpose="dependency_index")` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_helper_options_plan` | update | options-flow edit for config-entry helper domains filter/statistics/template (template types binary_sensor and sensor) | signed:core.config_entry_helper_options_operation (state: compiled-runtime-only; signed seq 15 for Core 2026.10.3; deployment unknown) | Edits UI template helper options only. YAML template: blocks have no write path. See helper research group. | `profiles.py` `config_entry_helper_options_operation` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-013 | Template references beyond configuration.yaml and its inline packages (HAMCP-264 reads configuration.yaml and inline packages through the dependency_index reader) | new_reader_contract | Templates in packages/ and !include files need the reader contract in RCG-014 and RCG-016; labeled top-level keys need a reader path form that can name them. | HAMCP-264 |
| RCG-014 | template: in packages/ and !include files | new_reader_contract | As RCG-016: The YAML adapter fixes the file to configuration.yaml, its L2 deny floor includes packages, and it returns !include as text without following it; a reader purpose only selects dotted paths inside that adapter, so a purpose alone reaches none of these files. Closure needs an explicitly reviewed extension or a new bounded file-reader contract (fixed allowlist, size bounds, !secret never resolved) with any adapter and admission work, then an audited purpose. No Core profile is implied. | HAMCP-264 |
| RCG-015 | No write path for YAML template definitions | owner_decision | Writing YAML files is outside governed resource types | - |

<a id="packages-and-yaml-files"></a>
#### Packages, configuration.yaml paths and !include files (`packages_and_yaml_files`)

Completeness: **partial**. Only fixed dotted paths of configuration.yaml; every other YAML file (packages/, includes, secrets.yaml, .storage, custom_components, blueprints) is in the L2 deny floor. No write path for any YAML file.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_get_yaml` | upstream_read_gateway (special adapter) | ha-mcp-{version}-yaml-fragment-read-v1; ALLOWED_FILE=configuration.yaml | upstream:ha_config_get_yaml (optional tool; ha-mcp 8.4.3, 8.5.0 and 9.1.0 admitted, 8.6.0 held; needs ha_mcp_tools component + filesystem tools flag); core.basic_rest_read + core.basic_websocket_read | partial | Reads ONE dotted mapping-key path (<=8 segments, no list indices) of configuration.yaml only. All other files incl. secrets.yaml and packages/ refused before any upstream call. !include returned as text, never followed. !secret/!env_var -> {secret_ref/env_var_ref} markers, values never returned. Redaction is best-effort (capabilities matrix: best_effort_redaction_partial_disclosed). | `upstream_yaml_reader.py` `ALLOWED_FILE =`<br>`upstream_yaml_reader.py` `YAML_PATH_PATTERN)`<br>`upstream_yaml_reader.py` `_L2_SEGMENTS =`<br>`routes.py` `"ha_config_get_yaml"` |
| `get_configuration_definitions` | engineering (admitted YAML reader + direct_ha_api) | configuration_definitions_read_v1; READER_PURPOSE configuration_definitions -> YAML_READER_PURPOSES (configuration_definitions_yaml_read) | native (ENGINEERING_NATIVE) over upstream:ha_config_get_yaml (8.4.3/8.5.0/9.1.0 admitted, 8.6.0 held) + config_entries/get, entity registry (signed core.basic_rest_read/basic_websocket_read/non_device_registry_read; compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | partial | Reads homeassistant.packages and homeassistant only to classify: packages state absent\|present\|unreadable; present packages yield definitions_in_packages_not_read gap. Package contents are disclosed but never followed or read. | `routing.py` `configuration_definitions_read_v1`<br>`upstream_read_gateway.py` `YAML_READER_PURPOSES = MappingProxyType`<br>`contracts.py` `READER_PURPOSE =` |
| `internal:recorder_settings_yaml_reader` | upstream_read_gateway | YAML_READER_PURPOSES recorder_settings (recorder_settings_yaml_read); get_recorder_settings [yaml_reader:recorder_settings, gateway_reader:yaml_config_reader] | upstream:ha_config_get_yaml (8.4.3/8.5.0); core.basic_rest_read + basic_websocket_read | partial | Fixed recorder paths of configuration.yaml only (YAML_CONFIG_PATHS); separate purpose so it cannot read configuration-definition paths. | `upstream_read_gateway.py` `"recorder_settings": (YAML_CONFIG_PATHS`<br>`upstream_read_gateway.py` `class YamlConfigReader` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-016 | packages/ directory contents and !include targets | new_reader_contract | The YAML adapter fixes the file to configuration.yaml, its L2 deny floor includes packages, and it returns !include as text without following it; a reader purpose only selects dotted paths inside that adapter, so a purpose alone reaches none of these files. Closure needs an explicitly reviewed extension or a new bounded file-reader contract (fixed allowlist, size bounds, !secret never resolved) with any adapter and admission work, then an audited purpose. No Core profile is implied. | HAMCP-264 |
| RCG-017 | ha_config_get_yaml at ha-mcp 8.6.0 (held) | upstream_admission | Admit the 8.6.0 yaml-fragment-read adapter; today 8.4.3 and 8.5.0 only | HAMCP-156 |
| RCG-018 | Writing configuration.yaml or any YAML file | owner_decision | No governed YAML-file write; resource types exclude files | - |

<a id="secrets"></a>
#### secrets.yaml (presence only) (`secrets`)

Completeness: **unavailable**. secrets.yaml is in the L2 deny floor; Engineering can learn only the NAMES of secrets referenced from configuration.yaml via {secret_ref: name} markers (not whether the secret exists in secrets.yaml, not values). check_config failure text may indirectly reveal a missing secret (UNCERTAIN, not verified).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_get_yaml` | upstream_read_gateway (special adapter) | ha-mcp-{version}-yaml-fragment-read-v1; ALLOWED_FILE=configuration.yaml | upstream:ha_config_get_yaml (optional tool; ha-mcp 8.4.3, 8.5.0 and 9.1.0 admitted, 8.6.0 held; needs ha_mcp_tools component + filesystem tools flag); core.basic_rest_read + core.basic_websocket_read | partial | Reads ONE dotted mapping-key path (<=8 segments, no list indices) of configuration.yaml only. All other files incl. secrets.yaml and packages/ refused before any upstream call. !include returned as text, never followed. !secret/!env_var -> {secret_ref/env_var_ref} markers, values never returned. Redaction is best-effort (capabilities matrix: best_effort_redaction_partial_disclosed). | `upstream_yaml_reader.py` `ALLOWED_FILE =`<br>`upstream_yaml_reader.py` `YAML_PATH_PATTERN)`<br>`upstream_yaml_reader.py` `_L2_SEGMENTS =`<br>`routes.py` `"ha_config_get_yaml"` |
| `get_configuration_definitions` | engineering (admitted YAML reader + direct_ha_api) | configuration_definitions_read_v1; READER_PURPOSE configuration_definitions -> YAML_READER_PURPOSES (configuration_definitions_yaml_read) | native (ENGINEERING_NATIVE) over upstream:ha_config_get_yaml (8.4.3/8.5.0/9.1.0 admitted, 8.6.0 held) + config_entries/get (signed core.basic_rest_read/basic_websocket_read/non_device_registry_read; compiled-active; signed in registry seq 15 for Core 2026.10.0/.1/.3 (deployed registry state unknown)) | partial | db_url withheld in every position (sql db_url fixed policy redaction); credential text withheld and the report marked partial. known_secrets passed in are used to scrub output. | `routing.py` `configuration_definitions_read_v1`<br>`upstream_read_gateway.py` `YAML_READER_PURPOSES = MappingProxyType`<br>`contracts.py` `READER_PURPOSE =` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-019 | Whether secrets.yaml exists or defines a referenced name | owner_decision | Presence-only reader would be a new reader purpose and a policy decision; current design deliberately refuses secrets.yaml | - |

<a id="restore-state"></a>
#### .storage/core.restore_state (`restore_state`)

Completeness: **unavailable**. No path reads it: grep of hass_mcp_engineering_beta/ha_mcp_engineering finds no restore_state reference; .storage is in the ha_config_get_yaml L2 deny floor, and configuration_definitions states no .storage file is reachable. Restored state is visible only indirectly via GET /states.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| none | - | - | - | unavailable | - | - |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-020 | Stored restore state file | impossible_via_ha_api | Core has no REST/WebSocket command returning core.restore_state; would need filesystem access (.storage denied) or a custom component (component use ruled out by owner decision 2026-10-21) | - |

### UI helpers

<a id="helpers-input-boolean-number"></a>
#### input_boolean and input_number helpers (`helpers_input_boolean_number`)

Completeness: **partial**. Native helper list (list_helpers, HAMCP-591): ids, entity ids and names, no settings. Storage definitions readable through the native get_helper_settings (HAMCP-519), the delegated helper list and the governed plan baseline; YAML-defined definitions only through the held YAML reader. Governed create and update exist; the only delete is the rollback of a governed create, under a runtime-only profile that registry sequence 19 signs for Core 2026.11.0 and 2026.11.3 only (HAMCP-298).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_list_helpers` | upstream_read_gateway | ha-mcp-8.6.0-public-reads-v1 (argument_restrictions, schema fingerprint 853fbabc); earlier policies 8a743a0f / c25b0b38 | upstream:ha_config_list_helpers automatic_read (7.14.x-8.6.0 policy JSONs); Core gating core.basic_websocket_read | complete | Storage-collection (input_boolean/list, UI/API-created records only; YAML-defined entries are NOT listed). Returns id, entity_id, name, icon and type-specific settings; limit<=500, offset. settings: icon, initial, name. UI-created: complete stored config. Not Engineering-native; depends on admitted ha-mcp version. (Researched for: input_boolean, input_number.) | `upstream_reads_8_6.py` `'ha_config_list_helpers': {'additionalProperties'`<br>`routes.py` `"ha_config_list_helpers"` |
| `list_helpers` | direct_ha_api | helper_list_read_v1 | native; core.basic_websocket_read + core.non_device_registry_read compiled-active | partial | HAMCP-591 PR 2: Engineering-native list of the UI (storage) helpers of one helper_type (input_boolean, input_number) from <type>/list (search.core_contracts <type>_list) and config/entity_registry/list under the request's Core lease. Returns id, helper_type, entity_id, name, original_name, entity_status (resolved, unresolved or not_registered) and invalid_fields; every stored setting is withheld (get_helper_settings reads them). YAML-defined helpers and config-flow helpers are not listed. Pages of at most 200 by id with a set-bound cursor; partial with reasons when rows are dropped, a field drifts or the entity registry is unreadable. | `routing.py` `"list_helpers": ProviderCapability`<br>`routes.py` `"list_helpers": ("core.basic_websocket_read"`<br>`service.py` `async def list_helpers(` |
| `get_helper_settings` | direct_ha_api | helper_settings_read_v1 | native; core.basic_websocket_read + core.non_device_registry_read compiled-active | partial | HAMCP-519: Engineering-native read of the input_boolean/list and input_number/list storage collections (UI/API-created records only; YAML-defined entries are NOT listed) and the entity registry, under the request's Core lease. Returns helper_key, entity_id with entity_id_status, name, icon, initial and allowlisted type-specific settings; unknown stored keys are not returned, and drifted fields are withheld and named in invalid_fields. input_number: min, max, step, mode, unit and device class. Pages of at most 200 by helper_key with a set-bound cursor; partial with reasons when a source is unavailable or a field drifts. | `routing.py` `"get_helper_settings": ProviderCapability`<br>`routes.py` `"get_helper_settings": ("core.basic_websocket_read"`<br>`service.py` `async def report(` |
| `internal:ConfigurationResourceGateway.get` | direct_ha_api (websocket) | governed configuration plan baseline / pre-image (f3 configuration strategy) | signed:core.governed_configuration_operation (compiled profile; per-Core-version signed presence not verified in this pass) | complete | Sends input_boolean/list and matches one record by id for plan baseline and structured diff. Internal only: no standalone client tool; the plan output discloses only the proposed/diff fields. (Researched for: input_boolean, input_number.) | `resources.py` `{resource_type}/list`<br>`resources.py` `SUPPORTED_HELPER_TYPES = (` |
| `ha_config_get_yaml` | upstream_read_gateway (optional adapter) | ha-mcp-{version}-yaml-fragment-read-v1; file fixed to configuration.yaml; dotted mapping-key path <=8 segments; credential-shaped keys refused | upstream:ha_config_get_yaml; OPTIONAL_TOOL_DISPOSITIONS admitted on 9.2.0, the only registry version (HAMCP-437 I2a: every older release refuses as an unknown version); also depends on ha_mcp_tools custom component | partial | YAML-defined input_boolean: any dotted path in configuration.yaml (e.g. input_boolean). Best-effort redaction (partial disclosed); packages and !include content are not covered. (Researched for: input_boolean, input_number.) | `upstream_yaml_reader.py` `YAML_PATH_PATTERN = (`<br>`upstream_yaml_reader.py` `OPTIONAL_TOOL_DISPOSITIONS.values()`<br>`upstream_yaml_reader.py` `"9.2.0": "admitted"` |
| `get_entity` | direct_ha_api | DIRECT_HA_READ_POLICIES exact entity state | native | partial | Current state and attributes of an exact input_boolean.* entity (runtime state, not the stored definition; attribute set is what the integration exposes). (Researched for: input_boolean, input_number.) | `capabilities.py` `{"tool": "get_entity"` |
| `search_entities` | direct_ha_api | BROAD_ENTITY_SEARCH bounded state search | native | partial | Bounded search of states by domain/name to enumerate input_boolean.* entities; state only. (Researched for: input_boolean, input_number.) | `capabilities.py` `{"tool": "search_entities"` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_configuration_plan` | create, update | governed_configuration_operation: immutable plan, exact-hash external approval, ordered governed apply, exact read-back; create preceded by name-subset check, GET /states absence check, generated-id identity match | signed:core.governed_configuration_operation (compiled profile) | operations[].resource_type=helper, helper_type=input_boolean; actions limited to create/update (SUPPORTED_ACTIONS). Rollback of a verified create is the separately approved delete of exactly that helper through rollback_change, under runtime-only core.created_helper_delete_operation (signed in registry seq 19 for Core 2026.11.0 and 2026.11.3 only; HAMCP-298); no delete plan tool accepts a helper. (Researched for: input_boolean, input_number.) | `capabilities.py` `"tool": "create_configuration_plan"`<br>`governance.py` `helper_type: NotRequired[`<br>`strategies.py` `SUPPORTED_ACTIONS = frozenset({"create", "update"})`<br>`strategies.py` `("input_boolean", "create")`<br>`resources.py` `{resource_type}/create`<br>`resources.py` `{resource_type}/update`<br>`profiles.py` `"core.governed_configuration_operation"` |
| `create_helper_state_plan` | state | governed_exact_input_boolean_state_proposal (on/off only; exact read-back; no redispatch) | native direct_home_assistant_state; operation set_exact_input_boolean_state (no core_capabilities listed for the tool); F3 verification under Core profile core.typed_helper_operation | Sets entity state on/off (ChangeOperation.SET_INPUT_BOOLEAN_STATE); not a definition edit. (Researched for: input_boolean, input_number.) | `capabilities.py` `"tool": "create_helper_state_plan"`<br>`helper_state.py` `HELPER_STATE_PROVIDER_OPERATION = `<br>`routes.py` `"set_exact_input_boolean_state"`<br>`routes.py` `{("set_exact_input_boolean_state", "set_input_boolean_state")}` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-021 | YAML-defined input_boolean and input_number definitions: not in the configuration_definitions YAML paths; only ha_config_get_yaml can read them (admitted on ha-mcp 9.2.0; configuration.yaml only, best-effort redaction, packages and !include content not covered). | new_reader_purpose | Add the helper domains to the configuration_definitions reader purpose (or a new purpose) with a pinned per-type key allowlist and its own audit coverage, and admit the YAML reader on the observed ha-mcp version; or record YAML helpers as out of scope. | HAMCP-230 |
| RCG-022 | Storage-collection input_boolean and input_number definitions are read natively by get_helper_settings (HAMCP-519) for its allowlisted fields only. Other stored keys have no reviewed read path: on ha-mcp 9.2.0, the only reviewed release, the delegated ha_config_list_helpers projection admits only each helper's id, entity_id, name and original_name, so no settings key is returned through it, and get_configuration_definitions excludes storage helper domains. | feature_work | Either accept ha_config_list_helpers as the read contract with a per-type acceptance fixture, or add a native bounded {type}/list reader. Exposure is out of scope for HAMCP-265 (no runtime change). | HAMCP-230, HAMCP-519 |
| RCG-023 | No governed delete plan for input_boolean and input_number definitions: create_configuration_delete_plan accepts automation and script only. The only helper delete is the rollback of a governed create, and its profile is signed in registry sequence 19 for Core 2026.11.0 and 2026.11.3 only. | new_signed_profile | HAMCP-298: rollback_change of a verified governed helper create plans a separately approved delete of exactly that helper under core.created_helper_delete_operation, which registry sequence 19 signs for Core 2026.11.0 and 2026.11.3 only (elsewhere pending_signed_registry_admission). A delete plan for a helper Engineering did not create still needs an owner scope decision and its own signed profile with pre-image capture, consumer disclosure, recreate rollback and negative tests. | HAMCP-155 |
| RCG-024 | YAML-defined input_boolean and input_number cannot be written. | impossible_via_ha_api | Home Assistant has no API that edits configuration.yaml helpers; only a file-edit capability (owner decision, new security architecture) could do it. | HAMCP-230 |

<a id="helpers-input-select"></a>
#### input_select helpers (`helpers_input_select`)

Completeness: **partial**. Native helper list (list_helpers, HAMCP-591): ids, entity ids and names, no settings. Storage definition readable through the native get_helper_settings (HAMCP-519) and the delegated helper list; the state write selects an existing option, and set_options is never sent; the dormant HAMCP-346 settings update (signed seq 20 for Core 2026.11.3 only) replaces the stored item.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_list_helpers` | upstream_read_gateway | ha-mcp-8.6.0-public-reads-v1 (argument_restrictions, schema fingerprint 853fbabc); earlier policies 8a743a0f / c25b0b38 | upstream:ha_config_list_helpers automatic_read (7.14.x-8.6.0 policy JSONs); Core gating core.basic_websocket_read | complete | Storage-collection (input_select/list, UI/API-created records only; YAML-defined entries are NOT listed). Returns id, entity_id, name, icon and type-specific settings; limit<=500, offset. Settings include the options list and initial. UI-created: complete stored config. | `upstream_reads_8_6.py` `'ha_config_list_helpers': {'additionalProperties'`<br>`routes.py` `"ha_config_list_helpers"` |
| `list_helpers` | direct_ha_api | helper_list_read_v1 | native; core.basic_websocket_read + core.non_device_registry_read compiled-active | partial | HAMCP-591 PR 2: Engineering-native list of the UI (storage) helpers of one helper_type (input_select) from <type>/list (search.core_contracts <type>_list) and config/entity_registry/list under the request's Core lease. Returns id, helper_type, entity_id, name, original_name, entity_status (resolved, unresolved or not_registered) and invalid_fields; every stored setting is withheld (get_helper_settings reads them). YAML-defined helpers and config-flow helpers are not listed. Pages of at most 200 by id with a set-bound cursor; partial with reasons when rows are dropped, a field drifts or the entity registry is unreadable. | `routing.py` `"list_helpers": ProviderCapability`<br>`routes.py` `"list_helpers": ("core.basic_websocket_read"`<br>`service.py` `async def list_helpers(` |
| `get_helper_settings` | direct_ha_api | helper_settings_read_v1 | native; core.basic_websocket_read + core.non_device_registry_read compiled-active | partial | HAMCP-519: Engineering-native read of the input_select/list storage collections (UI/API-created records only; YAML-defined entries are NOT listed) and the entity registry, under the request's Core lease. Returns helper_key, entity_id with entity_id_status, name, icon, initial and allowlisted type-specific settings; unknown stored keys are not returned, and drifted fields are withheld and named in invalid_fields. options: the first 100, with options_total and options_truncated. Pages of at most 200 by helper_key with a set-bound cursor; partial with reasons when a source is unavailable or a field drifts. | `routing.py` `"get_helper_settings": ProviderCapability`<br>`routes.py` `"get_helper_settings": ("core.basic_websocket_read"`<br>`service.py` `async def report(` |
| `ha_config_get_yaml` | upstream_read_gateway (optional adapter) | ha-mcp-{version}-yaml-fragment-read-v1; file fixed to configuration.yaml; dotted mapping-key path <=8 segments; credential-shaped keys refused | upstream:ha_config_get_yaml; OPTIONAL_TOOL_DISPOSITIONS admitted on 9.2.0, the only registry version (HAMCP-437 I2a: every older release refuses as an unknown version); also depends on ha_mcp_tools custom component | partial | YAML-defined input_select. Best-effort redaction (partial disclosed); packages and !include content are not covered. | `upstream_yaml_reader.py` `YAML_PATH_PATTERN = (`<br>`upstream_yaml_reader.py` `OPTIONAL_TOOL_DISPOSITIONS.values()`<br>`upstream_yaml_reader.py` `"9.2.0": "admitted"` |
| `get_entity` | direct_ha_api | DIRECT_HA_READ_POLICIES exact entity state | native | partial | Current state and attributes of an exact input_select.* entity (runtime state, not the stored definition; attribute set is what the integration exposes). | `capabilities.py` `{"tool": "get_entity"` |
| `search_entities` | direct_ha_api | BROAD_ENTITY_SEARCH bounded state search | native | partial | Bounded search of states by domain/name to enumerate input_select.* entities; state only. | `capabilities.py` `{"tool": "search_entities"` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_input_select_option_plan` | state | core.typed_input_select_option_operation: one input_select.select_option call, exact state read-back (options attribute checked) | signed:core.typed_input_select_option_operation (compiled; dormant until signed registry reference; signed in seq 15 for Core 2026.10.3 ONLY, not .0/.1) | Selects an existing option (state change). NEVER_SENT_SERVICES includes set_options, reload, select_first/last/next/previous. No create, no definition/options edit, no delete. | `capabilities.py` `"tool": "create_input_select_option_plan"`<br>`input_select_option.py` `PROFILE = "core.typed_input_select_option_operation"`<br>`input_select_option.py` `NEVER_SENT_SERVICES = (`<br>`profiles.py` `"core.typed_input_select_option_operation"`<br>`README.md` `2026.10.3 only` |
| `create_configuration_plan` | update | governed_configuration_operation strategies: immutable plan, exact-hash external approval, one whole-item {type}/update of one exact existing storage item, exact read-back; no create, no delete, no reload | signed:core.storage_collection_helper_configuration_operation (runtime-only, dormant-until-signed; signed in registry seq 20 for Core 2026.11.3 only, so a plan on any other Core release refuses pending_signed_registry_admission; deployed registry state unknown) | HAMCP-346: operations[].resource_type=helper, helper_type in input_select; action update only, one operation per plan. A renamed helper fails closed as not found. Rollback is the separately approved reverse update through rollback_change; a stored field Engineering does not recognize is named in a plan warning and makes that undo refuse. (Researched for: input_select.) | `capabilities.py` `"storage_helper_settings_update": {`<br>`governance.py` `helper_type: NotRequired[`<br>`strategies.py` `("input_select", "update"): "update_input_select_configuration"`<br>`resources.py` `UPDATE_ONLY_HELPER_TYPES = frozenset(`<br>`profiles.py` `"core.storage_collection_helper_configuration_operation"` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-025 | No governed CREATE or definition UPDATE for input_select; governed helper create exists only for input_boolean and input_number. | new_signed_profile | Owner scope decision (helper-create candidate), then per-type create/update strategies with pre-create absence checks and exact readback, a new version of core.governed_configuration_operation covering the new {type}/create\|update commands, and signing for the target Core release. | HAMCP-266 |
| RCG-026 | Option plans are prohibited even for an unreferenced helper (helper dependency-risk coverage failure). | feature_work | Bound helper relevance by evidence that a consumer could reference the entity, without weakening protection for referenced helpers (fix lane). | HAMCP-274 |
| RCG-027 | YAML-defined input_select definitions: not in the configuration_definitions YAML paths; only ha_config_get_yaml can read them (admitted on ha-mcp 9.2.0; configuration.yaml only, best-effort redaction, packages and !include content not covered). | new_reader_purpose | Add the helper domains to the configuration_definitions reader purpose (or a new purpose) with a pinned per-type key allowlist and its own audit coverage, and admit the YAML reader on the observed ha-mcp version; or record YAML helpers as out of scope. | HAMCP-230 |
| RCG-028 | Storage-collection input_select definitions are read natively by get_helper_settings (HAMCP-519) for its allowlisted fields only (options capped at 100). Other stored keys and options beyond the cap have no reviewed read path: on ha-mcp 9.2.0, the only reviewed release, the delegated ha_config_list_helpers projection admits only each helper's id, entity_id, name and original_name, so no settings key is returned through it, and get_configuration_definitions excludes storage helper domains. | feature_work | Either accept ha_config_list_helpers as the read contract with a per-type acceptance fixture, or add a native bounded {type}/list reader. Exposure is out of scope for HAMCP-265 (no runtime change). | HAMCP-230, HAMCP-519 |
| RCG-029 | No governed delete for input_select definitions: create_configuration_delete_plan accepts automation and script only. | new_signed_profile | Owner scope decision, then a helper delete strategy and a new signed Core profile (or a new version of core.configuration_delete_operation) with pre-image capture, consumer disclosure, recreate rollback and negative tests. | HAMCP-155 |

<a id="helpers-storage-other"></a>
#### Other storage-collection helpers (`helpers_storage_other`)

Completeness: **partial**. Native helper list (list_helpers, HAMCP-591): ids, entity ids and names, no settings, for these types and for tag (a tag's device_id and other stored keys are withheld). input_text, input_datetime, input_button, counter and timer storage definitions readable through the native get_helper_settings (HAMCP-519, HAMCP-551) and the delegated helper list; get_helper_settings does not read schedule settings; the only configuration write is the dormant HAMCP-346 settings update of counter, input_button, input_datetime, input_text and timer (signed seq 20 for Core 2026.11.3 only); schedule has none. Value changes for input_text, input_datetime, input_button, counter and timer go through control_helper (HAMCP-311, signed-only Core authority); schedule has no write path.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_list_helpers` | upstream_read_gateway | ha-mcp-8.6.0-public-reads-v1 (argument_restrictions, schema fingerprint 853fbabc); earlier policies 8a743a0f / c25b0b38 | upstream:ha_config_list_helpers automatic_read (7.14.x-8.6.0 policy JSONs); Core gating core.basic_websocket_read | complete | Storage-collection (input_text/list, UI/API-created records only; YAML-defined entries are NOT listed). Returns id, entity_id, name, icon and type-specific settings; limit<=500, offset. Typical settings: min, max, mode, pattern, initial (upstream-defined; exact field set not re-verified against the live tool). UI-created: stored config; YAML-defined not listed. (Researched for: input_text, input_datetime, input_button, counter, timer, schedule.) | `upstream_reads_8_6.py` `'ha_config_list_helpers': {'additionalProperties'`<br>`routes.py` `"ha_config_list_helpers"` |
| `list_helpers` | direct_ha_api | helper_list_read_v1 | native; core.basic_websocket_read + core.non_device_registry_read compiled-active | partial | HAMCP-591 PR 2: Engineering-native list of the UI (storage) helpers of one helper_type (input_text, input_datetime, input_button, counter, timer, schedule, tag) from <type>/list (search.core_contracts <type>_list) and config/entity_registry/list under the request's Core lease. Returns id, helper_type, entity_id, name, original_name, entity_status (resolved, unresolved or not_registered) and invalid_fields; every stored setting is withheld, including a tag's device_id (get_helper_settings reads input_text, input_datetime, input_button, counter and timer settings; get_helper_settings does not read schedule or tag settings). YAML-defined helpers and config-flow helpers are not listed. Pages of at most 200 by id with a set-bound cursor; partial with reasons when rows are dropped, a field drifts or the entity registry is unreadable. | `routing.py` `"list_helpers": ProviderCapability`<br>`routes.py` `"list_helpers": ("core.basic_websocket_read"`<br>`service.py` `async def list_helpers(` |
| `get_helper_settings` | direct_ha_api | helper_settings_read_v1 | native; core.basic_websocket_read + core.non_device_registry_read compiled-active | partial | HAMCP-519: Engineering-native read of the input_text/list, input_datetime/list, input_button/list, counter/list and timer/list storage collections (timer and counter: HAMCP-551) (UI/API-created records only; YAML-defined entries are NOT listed) and the entity registry, under the request's Core lease. Returns helper_key, entity_id with entity_id_status, name, icon, initial and allowlisted type-specific settings; unknown stored keys are not returned, and drifted fields are withheld and named in invalid_fields. An input_text initial is reported as presence and length only, never its text (Lane C GO). timer: duration and restore; counter: initial (its reset value, not the running count), minimum, maximum, step and restore. schedule is not read. Pages of at most 200 by helper_key with a set-bound cursor; partial with reasons when a source is unavailable or a field drifts. | `routing.py` `"get_helper_settings": ProviderCapability`<br>`routes.py` `"get_helper_settings": ("core.basic_websocket_read"`<br>`service.py` `async def report(` |
| `ha_config_get_yaml` | upstream_read_gateway (optional adapter) | ha-mcp-{version}-yaml-fragment-read-v1; file fixed to configuration.yaml; dotted mapping-key path <=8 segments; credential-shaped keys refused | upstream:ha_config_get_yaml; OPTIONAL_TOOL_DISPOSITIONS admitted on 9.2.0, the only registry version (HAMCP-437 I2a: every older release refuses as an unknown version); also depends on ha_mcp_tools custom component | partial | YAML-defined input_text. Best-effort redaction (partial disclosed); packages and !include content are not covered. (Researched for: input_text, input_datetime, input_button, counter, timer, schedule.) | `upstream_yaml_reader.py` `YAML_PATH_PATTERN = (`<br>`upstream_yaml_reader.py` `OPTIONAL_TOOL_DISPOSITIONS.values()`<br>`upstream_yaml_reader.py` `"9.2.0": "admitted"` |
| `get_entity` | direct_ha_api | DIRECT_HA_READ_POLICIES exact entity state | native | partial | Current state and attributes of an exact input_text.* entity (runtime state, not the stored definition; attribute set is what the integration exposes). (Researched for: input_text, input_datetime, input_button, counter, timer, schedule.) | `capabilities.py` `{"tool": "get_entity"` |
| `search_entities` | direct_ha_api | BROAD_ENTITY_SEARCH bounded state search | native | partial | Bounded search of states by domain/name to enumerate input_text.* entities; state only. (Researched for: input_text, input_datetime, input_button, counter, timer, schedule.) | `capabilities.py` `{"tool": "search_entities"` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_configuration_plan` | update | governed_configuration_operation strategies: immutable plan, exact-hash external approval, one whole-item {type}/update of one exact existing storage item, exact read-back; no create, no delete, no reload | signed:core.storage_collection_helper_configuration_operation (runtime-only, dormant-until-signed; signed in registry seq 20 for Core 2026.11.3 only, so a plan on any other Core release refuses pending_signed_registry_admission; deployed registry state unknown) | HAMCP-346: operations[].resource_type=helper, helper_type in counter, input_button, input_datetime, input_text, timer; action update only, one operation per plan. A renamed helper fails closed as not found. Rollback is the separately approved reverse update through rollback_change; a stored field Engineering does not recognize is named in a plan warning and makes that undo refuse. (Researched for: counter, input_button, input_datetime, input_text, timer.) | `capabilities.py` `"storage_helper_settings_update": {`<br>`governance.py` `helper_type: NotRequired[`<br>`strategies.py` `("counter", "update"): "update_counter_configuration"`<br>`resources.py` `UPDATE_ONLY_HELPER_TYPES = frozenset(`<br>`profiles.py` `"core.storage_collection_helper_configuration_operation"` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-030 | No governed CREATE or definition UPDATE for input_text, input_datetime, input_button, counter, timer and schedule; governed helper create exists only for input_boolean and input_number. | new_signed_profile | Owner scope decision (helper-create candidate), then per-type create/update strategies with pre-create absence checks and exact readback, a new version of core.governed_configuration_operation covering the new {type}/create\|update commands, and signing for the target Core release. | HAMCP-266 |
| RCG-031 | YAML-defined input_text, input_datetime, input_button, counter, timer and schedule definitions: not in the configuration_definitions YAML paths; only ha_config_get_yaml can read them (admitted on ha-mcp 9.2.0; configuration.yaml only, best-effort redaction, packages and !include content not covered). | new_reader_purpose | Add the helper domains to the configuration_definitions reader purpose (or a new purpose) with a pinned per-type key allowlist and its own audit coverage, and admit the YAML reader on the observed ha-mcp version; or record YAML helpers as out of scope. | HAMCP-230 |
| RCG-032 | Storage-collection input_text, input_datetime, input_button, counter and timer definitions are read natively by get_helper_settings (HAMCP-519, HAMCP-551) for its allowlisted fields only (input_text initial as presence and length). Schedule settings, and the other stored keys, have no reviewed read path: on ha-mcp 9.2.0, the only reviewed release, the delegated ha_config_list_helpers projection admits only each helper's id, entity_id, name and original_name, so no settings key is returned through it. get_configuration_definitions excludes storage helper domains. | feature_work | Either accept ha_config_list_helpers as the read contract with a per-type acceptance fixture, or add a native bounded {type}/list reader. Exposure is out of scope for HAMCP-265 (no runtime change). | HAMCP-230, HAMCP-519 |
| RCG-033 | No governed delete for input_text, input_datetime, input_button, counter, timer and schedule definitions: create_configuration_delete_plan accepts automation and script only. | new_signed_profile | Owner scope decision, then a helper delete strategy and a new signed Core profile (or a new version of core.configuration_delete_operation) with pre-image capture, consumer disclosure, recreate rollback and negative tests. | HAMCP-155 |

<a id="helpers-options-supported"></a>
#### template, filter and statistics helpers (UI) (`helpers_options_supported`)

Completeness: **partial**. Three distinct reads. Native: get_configuration_definitions reads YAML definitions from configuration.yaml and only Core entry metadata for UI helpers. Delegated: ha_config_list_helpers can return ConfigEntry.options where the reviewed ha-mcp version and its component path support it (filter verified; template and statistics unverified). Governed planning: the options-flow baseline inside create_helper_options_plan, restricted to planning by HAMCP-232 OD-1. Options update is governed for the catalogued steps.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_configuration_definitions` | direct_ha_api + upstream_read_gateway | configuration_definitions_read_v1 / reader purpose configuration_definitions (closed INTEGRATIONS) [yaml_reader:configuration_definitions, gateway_reader:yaml_config_reader] | native (YAML half via upstream ha_config_get_yaml adapter: admitted 9.2.0, the only registry version, see ref) | partial | template: YAML entries (template: sensor/binary_sensor lists, legacy platform presence only) reported with TEMPLATE_ENTITY_KEYS (sensor, binary_sensor) allowlists. UI/config-entry half: entry metadata only (entity ids, count), readability=definition_not_readable_without_flow, capped at MAX_UI_ENTRIES=50; options/data never returned. YAML half: allowlisted keys from configuration.yaml paths in DEFINITION_YAML_PATHS only, capped MAX_DEFINITIONS=200. Other template entity types are not projected. (Researched for: template, filter, statistics.) | `capabilities.py` `"tool": "get_configuration_definitions", "category":`<br>`contracts.py` `INTEGRATIONS = (`<br>`contracts.py` `def entries_payload`<br>`matching.py` `"readability"`<br>`upstream_read_gateway.py` `DEFINITION_YAML_PATHS = frozenset`<br>`upstream_yaml_reader.py` `"9.2.0": "admitted"`<br>`schemas.py` `TEMPLATE_ENTITY_KEYS = MappingProxyType`<br>`schemas.py` `LEGACY_PLATFORM_KEYS = MappingProxyType` |
| `ha_config_list_helpers` | upstream_read_gateway | ha-mcp-8.6.0-public-reads-v1 (argument_restrictions, schema fingerprint 853fbabc); earlier policies 8a743a0f / c25b0b38 | upstream:ha_config_list_helpers automatic_read (7.14.x-8.6.0 policy JSONs); Core gating core.basic_websocket_read | partial | helper_type=<flow type> lists UI config-entry helpers through ha-mcp's component helper-list path. Requires the ha_mcp_tools custom component (>=1.1.0); otherwise COMPONENT_NOT_INSTALLED maps to capability_unavailable, and its install state is unknown from source. At the reviewed ha-mcp 8.5.0 source (311d6dc273fb4e9a5b8cde0de15f69472a64fe44, src/ha_mcp/tools/tools_config_helpers.py:3705-3728, records obtained through the component helper-list path from :4072), each flow-helper record preserves ConfigEntry.options; the 8.5.0 policy classifies the tool automatic_read without argument restrictions. ConfigEntry.options is not ConfigEntry.data and is not proof of a complete definition for every type. Engineering's own readers do not use component commands (owner decision 2026-10-21); this delegated read is a separate, conditional path. Options content: filter verified; template and statistics unverified; unverified means not yet evidenced, not impossible. Verified for filter: HA Admin observation recorded in HAMCP-230 (audit HAAC-E008, 2026-10-26), a UI-created filter helper returned its full options. (Researched for: template, filter, statistics.) | `upstream_reads_8_6.py` `'ha_config_list_helpers': {'additionalProperties'`<br>`routes.py` `"ha_config_list_helpers"` |
| `internal:helper_options baseline (create_helper_options_plan prepare)` | direct_ha_api (options flow open, read suggested_value, abort) | core.config_entry_helper_options_operation (never exposed as a general read; OD-1 2026-10-26) | signed:core.config_entry_helper_options_operation (compiled; signed seq 15 for Core 2026.10.3 only) | partial | Reads the entry's current options only for the exact entries named in a plan; plan output shows baseline/proposed only for requested fields. template step catalog: sensor and binary_sensor only. (Researched for: template, filter, statistics.) | `helper_options.py` `STEP_CATALOG: dict`<br>`helper_options.py` `("template", "sensor")`<br>`profiles.py` `"core.config_entry_helper_options_operation"` |
| `get_entity` | direct_ha_api | DIRECT_HA_READ_POLICIES exact entity state | native | partial | Current state and attributes of the helper's own exact entity (for these helpers a sensor.* or binary_sensor.* entity, not a template.* domain); runtime state, not the stored definition. (Researched for: template, filter, statistics.) | `capabilities.py` `{"tool": "get_entity"` |
| `search_entities` | direct_ha_api | BROAD_ENTITY_SEARCH bounded state search | native | partial | Bounded state search by domain or name (sensor, binary_sensor and the other output domains); state alone does not identify the creating helper integration. (Researched for: template, filter, statistics.) | `capabilities.py` `{"tool": "search_entities"` |
| `internal:native_search_helper_subcall_pages` | upstream_read_gateway search_subcall_reader [gateway_reader:search_subcall_reader] | HAMCP-501 fixed ha_search helper sub-call pages, wired to native ha_search (W6) | upstream:ha_search 9.2.0 Row 25 (reads_9_2 adapter) only, internal-only (never exposed or aliased); the native ha_search request's Core lease is passed as core_dispatch_authorizer and checked before, at and after each page's dispatch; the route's own Core requirement core.delegated_device_effective_area is acquired per page; no parent request refuses; no fallback | partial | Fixed page arguments (search_types [helper], include_config false, limit one of the page-size ladder (150, 30, 6, 1), offset a multiple of the limit below 20,000); each page passes the gateway's validation, Row 25 projection, sanitizer and size check; a redacted or bounded page fails (D2) and config_has_more must equal has_more (D3); Row 25 withholds unadmitted record names, counted by name only (D1). A page the reply size bound alone refuses (page_too_large) is read again in pages of the next ladder size, which neither skip nor repeat a row; no other failure is retried. The W3 scan reads at most 20,000 rows in at most 300 page calls and marks the helpers incomplete on any failed page. | `upstream_read_gateway.py` `def search_subcall_reader`<br>`upstream_reads_9_2_keys.py` `def bucket_withheld_names`<br>`subcalls.py` `PAGE_SIZE_LADDER = (150, 30, 6, 1)`<br>`subcalls.py` `def page_arguments` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_helper_options_plan` | update | core.config_entry_helper_options_operation: one POST to options flow per plan entry; exact read-back; NEVER_SENT lists config-flow start, entry delete/reload, config_entries/update, disable, subentries, call_service | signed:core.config_entry_helper_options_operation (dormant until signed; signed seq 15 for Core 2026.10.3 only) | Updates options of existing UI template helpers of type sensor and binary_sensor. No create, no delete; other template types unsupported. (Researched for: template, filter, statistics.) | `capabilities.py` `"tool": "create_helper_options_plan"`<br>`helper_options.py` `DOMAINS = ("filter", "statistics", "template")`<br>`helper_options.py` `("template", "sensor")`<br>`profiles.py` `"core.config_entry_helper_options_operation"`<br>`README.md` `2026.10.3 only` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-034 | No native or Engineering-native read of UI template, filter and statistics options: get_configuration_definitions reports definition_not_readable_without_flow (Core metadata only). The delegated ha_config_list_helpers list can return ConfigEntry.options where the reviewed ha-mcp version and component path support it: verified for filter (HAMCP-230), unverified for template and statistics. | feature_work | First, per-type source or fixture evidence of what the admitted delegated list returns and what stays absent, without opening or submitting an options flow. Only if a needed field is absent: an owner decision on HAMCP-232 OD-1 (the options baseline is never a general read) and, if reversed, a new signed read-only options profile (open, read suggested values, abort; no submit reachable; bounded redaction; own audit event; negative tests). The existing write-capable options profile must not be reused as a read path. This authorizes no new component or route. | HAMCP-230, HAMCP-232 |
| RCG-035 | Options apply is refused at dispatch_authority although core.config_entry_helper_options_operation is admitted on seq 15. | feature_work | Fix the F3 dispatch-authority binding so an approved plan dispatches exactly once with exact readback (fix lane, High). | HAMCP-276 |
| RCG-036 | No governed CREATE or definition UPDATE for template, filter and statistics (config-flow create); governed helper create exists only for input_boolean and input_number. | new_signed_profile | Owner scope decision (helper-create candidate), then per-type create/update strategies with pre-create absence checks and exact readback, a new version of core.governed_configuration_operation covering the new {type}/create\|update commands, and signing for the target Core release. | HAMCP-266 |
| RCG-037 | Template helper types other than sensor and binary_sensor are not in the options step catalog. | new_signed_profile | Extend the step catalog per template type with Core flow evidence; the profile's template types change, so a new profile version must be signed. | HAMCP-232 |
| RCG-038 | No governed delete of a UI template, filter or statistics helper (config-entry removal is never sent). | new_signed_profile | Owner scope decision, then a config-entry delete profile with pre-image capture and a recreate rollback. | - |
| RCG-039 | ha_config_list_helpers flow types need the ha_mcp_tools custom component; its availability is unverified, and options content is evidenced for filter only. | owner_decision | Record per-type, per-version evidence of what the delegated list returns (filter evidence exists in HAMCP-230). Whether the component becomes a supported dependency of Engineering's own readers is an owner decision (ruled out on 2026-10-21); nothing here changes that. | HAMCP-132, HAMCP-230 |

<a id="helpers-options-other"></a>
#### Other config-entry helpers (UI) (`helpers_options_other`)

Completeness: **partial**. Native: YAML definitions from configuration.yaml for the allowlisted platforms, and only Core entry metadata for UI helpers. Delegated: ha_config_list_helpers can return ConfigEntry.options where the reviewed ha-mcp version and its component path support it (unverified for these types). No options-flow baseline and no write path.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_configuration_definitions` | direct_ha_api + upstream_read_gateway | configuration_definitions_read_v1 / reader purpose configuration_definitions (closed INTEGRATIONS) [yaml_reader:configuration_definitions, gateway_reader:yaml_config_reader] | native (YAML half via upstream ha_config_get_yaml adapter: admitted 9.2.0, the only registry version, see ref) | partial | Derivative helper: derivative YAML platform entries under sensor:. UI/config-entry half: entry metadata only (entity ids, count), readability=definition_not_readable_without_flow, capped at MAX_UI_ENTRIES=50; options/data never returned. YAML half: allowlisted keys from configuration.yaml paths in DEFINITION_YAML_PATHS only, capped MAX_DEFINITIONS=200. derivative entries under sensor: platform list (Researched for: derivative, integration, min_max, history_stats, threshold, trend, utility_meter, sql, group.) | `capabilities.py` `"tool": "get_configuration_definitions", "category":`<br>`contracts.py` `INTEGRATIONS = (`<br>`contracts.py` `def entries_payload`<br>`matching.py` `"readability"`<br>`upstream_read_gateway.py` `DEFINITION_YAML_PATHS = frozenset`<br>`upstream_yaml_reader.py` `"9.2.0": "admitted"`<br>`schemas.py` `SENSOR_PLATFORM_KEYS = MappingProxyType ⏎ "filter": frozenset({"entity_id", "name", "unique_id", "filters"}),` |
| `ha_config_list_helpers` | upstream_read_gateway | ha-mcp-8.6.0-public-reads-v1 (argument_restrictions, schema fingerprint 853fbabc); earlier policies 8a743a0f / c25b0b38 | upstream:ha_config_list_helpers automatic_read (7.14.x-8.6.0 policy JSONs); Core gating core.basic_websocket_read | partial | helper_type=<flow type> lists UI config-entry helpers through ha-mcp's component helper-list path. Requires the ha_mcp_tools custom component (>=1.1.0); otherwise COMPONENT_NOT_INSTALLED maps to capability_unavailable, and its install state is unknown from source. At the reviewed ha-mcp 8.5.0 source (311d6dc273fb4e9a5b8cde0de15f69472a64fe44, src/ha_mcp/tools/tools_config_helpers.py:3705-3728, records obtained through the component helper-list path from :4072), each flow-helper record preserves ConfigEntry.options; the 8.5.0 policy classifies the tool automatic_read without argument restrictions. ConfigEntry.options is not ConfigEntry.data and is not proof of a complete definition for every type. Engineering's own readers do not use component commands (owner decision 2026-10-21); this delegated read is a separate, conditional path. Options content: unverified for each of these types; unverified means not yet evidenced, not impossible. (Researched for: derivative, integration, min_max, history_stats, threshold, trend, utility_meter, sql, group.) | `upstream_reads_8_6.py` `'ha_config_list_helpers': {'additionalProperties'`<br>`routes.py` `"ha_config_list_helpers"` |
| `internal:native_search_helper_subcall_pages` | upstream_read_gateway search_subcall_reader [gateway_reader:search_subcall_reader] | HAMCP-501 fixed ha_search helper sub-call pages, wired to native ha_search (W6) | upstream:ha_search 9.2.0 Row 25 (reads_9_2 adapter) only, internal-only (never exposed or aliased); the native ha_search request's Core lease is passed as core_dispatch_authorizer and checked before, at and after each page's dispatch; the route's own Core requirement core.delegated_device_effective_area is acquired per page; no parent request refuses; no fallback | partial | Fixed page arguments (search_types [helper], include_config false, limit one of the page-size ladder (150, 30, 6, 1), offset a multiple of the limit below 20,000); each page passes the gateway's validation, Row 25 projection, sanitizer and size check; a redacted or bounded page fails (D2) and config_has_more must equal has_more (D3); Row 25 withholds unadmitted record names, counted by name only (D1). A page the reply size bound alone refuses (page_too_large) is read again in pages of the next ladder size, which neither skip nor repeat a row; no other failure is retried. The W3 scan reads at most 20,000 rows in at most 300 page calls and marks the helpers incomplete on any failed page. | `upstream_read_gateway.py` `def search_subcall_reader`<br>`upstream_reads_9_2_keys.py` `def bucket_withheld_names`<br>`subcalls.py` `PAGE_SIZE_LADDER = (150, 30, 6, 1)`<br>`subcalls.py` `def page_arguments` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-040 | UI options of derivative, integration, min_max, history_stats, threshold, trend, utility_meter, sql and group helpers are not updatable. Native reads return entry metadata only; whether the delegated helper list returns their options is unverified. | new_signed_profile | Read: per-type evidence of the delegated list first. Update: owner scope decision, then step-catalog entries with Core flow evidence and a new version of the helper-options profile. A read-only options profile only if delegated reads prove insufficient and OD-1 is reversed (see RCG-034). | HAMCP-230, HAMCP-232 |
| RCG-041 | Group helpers other than sensor and binary_sensor groups (light, cover, fan, lock, media_player, switch) are not projected by the YAML allowlists. | feature_work | Extend the group schema allowlists per platform with Core evidence. | HAMCP-230 |
| RCG-042 | No governed CREATE or definition UPDATE for these config-entry helper types; governed helper create exists only for input_boolean and input_number. | new_signed_profile | Owner scope decision (helper-create candidate), then per-type create/update strategies with pre-create absence checks and exact readback, a new version of core.governed_configuration_operation covering the new {type}/create\|update commands, and signing for the target Core release. | - |

<a id="helpers-not-modelled"></a>
#### Helper types Engineering does not model (`helpers_not_modelled`)

Completeness: **partial**. switch_as_x, tod, random, generic_thermostat, generic_hygrostat and mold_indicator are outside Engineering's closed helper integration set, so no native read sees them. Only the delegated helper list names them, and it can return ConfigEntry.options where the reviewed ha-mcp version and its component path support it (unverified for these types). No write path.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_list_helpers` | upstream_read_gateway | ha-mcp-8.6.0-public-reads-v1 (argument_restrictions, schema fingerprint 853fbabc); earlier policies 8a743a0f / c25b0b38 | upstream:ha_config_list_helpers automatic_read (7.14.x-8.6.0 policy JSONs); Core gating core.basic_websocket_read | partial | helper_type=<flow type> lists UI config-entry helpers through ha-mcp's component helper-list path. Requires the ha_mcp_tools custom component (>=1.1.0); otherwise COMPONENT_NOT_INSTALLED maps to capability_unavailable, and its install state is unknown from source. At the reviewed ha-mcp 8.5.0 source (311d6dc273fb4e9a5b8cde0de15f69472a64fe44, src/ha_mcp/tools/tools_config_helpers.py:3705-3728, records obtained through the component helper-list path from :4072), each flow-helper record preserves ConfigEntry.options; the 8.5.0 policy classifies the tool automatic_read without argument restrictions. ConfigEntry.options is not ConfigEntry.data and is not proof of a complete definition for every type. Engineering's own readers do not use component commands (owner decision 2026-10-21); this delegated read is a separate, conditional path. Options content: unverified for each of these types; unverified means not yet evidenced, not impossible. (Researched for: switch_as_x, tod, random, generic_thermostat, generic_hygrostat, mold_indicator.) | `upstream_reads_8_6.py` `'ha_config_list_helpers': {'additionalProperties'`<br>`routes.py` `"ha_config_list_helpers"` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-043 | These helper domains are not in the closed INTEGRATIONS set, so get_configuration_definitions cannot see them. | feature_work | Add each domain to INTEGRATIONS and the schema allowlists with Core evidence, or document it as intentionally excluded. | HAMCP-230 |
| RCG-044 | UI options of these helpers are not updatable; whether the delegated helper list returns them is unverified. | new_signed_profile | As for the other config-entry helpers: per-type evidence of the delegated list first; for update, owner scope, step catalog and a signed profile version. | HAMCP-230, HAMCP-232 |

### Dashboards

<a id="dashboards-content"></a>
#### Dashboard content (storage-mode Lovelace configuration) (`dashboards_content`)

Completeness: **partial**. Metadata inventory is complete-or-truncated and small dashboards read exactly. get_dashboard_config returns nothing whole when its whole response would exceed the 60,000-character response limit (HAMCP-306: about 57,400 characters of compact sanitized config in the offline fixtures, depending on warnings, redaction metadata and request-ID length); since HAMCP-594 (2.14.0) it returns one view, or one part of a view by JSON pointer, cut from the verified, sanitized whole, with a view_index sizing every view. A single view or part that is itself over the limit is still refused. The same whole-response limit still blocks governed update planning, readback and metadata planning fingerprints. The dependency index's own dashboard scan is bounded to 6 s and read 0 of 6 dashboards at live scale on beta.55 (RCG-093); HAMCP-277 addressed in source in beta.62 an overlap/contention mechanism that synthetic experiments reproduce (the phase now runs after the other sources and names each dashboard's outcome); live contention was not measured, but live dashboard-only references are not demonstrated until its acceptance.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `list_dashboards` | upstream_dashboard (wraps ha-mcp ha_config_get_dashboard list_only=true, include_screenshot=false) | TOOL_CAPABILITY_POLICY DASHBOARD_INVENTORY; trust_profile ha_mcp_dashboard_read_v2 (reviewed_argument_constrained) | upstream:ha_config_get_dashboard mixed_or_requires_wrapper (no generic delegation) via Engineering-built arguments; signed:core.dashboard_configuration_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Bounded storage-mode dashboard metadata, limit 1-200; matrix completeness complete_or_explicitly_truncated. Metadata only (no config body). The dashboard-metadata planner caps at MAX_DASHBOARDS=500. YAML-mode dashboards: upstream docs say list_only lists YAML dashboards too, but whether Engineering's projection includes them was not verified. | `capabilities.py` `"tool": "list_dashboards" ⏎ "category": "discovery",`<br>`upstream_dashboard.py` `async def list_dashboards(`<br>`upstream_tool_policy_9_2_0.json` `"ha_config_get_dashboard"`<br>`routes.py` `"list_dashboards"` |
| `get_dashboard_config` | upstream_dashboard (ha_config_get_dashboard by exact url_path) | DASHBOARD_CONFIGURATION_EVIDENCE; ha_mcp_dashboard_read_v2; dual hash (upstream-compatible config_hash + engineering_config_hash) | upstream:ha_config_get_dashboard wrapper; signed:core.dashboard_configuration_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Exact config body with hash verification, but refuses with response_too_large when estimated_serialized_size exceeds SETTINGS.response_size_limit (default 60_000). Since HAMCP-306 (2.4.2-beta.2) that estimate is the measure the general response limit admits by: compact ASCII-escaped JSON characters of the whole tool response, serialized with the tool's real wrapper and request ID and with the four timing members still growing at the check (CONFIGURATION_TOOL_GROWING_TIMING) at the widest JSON float (24 characters). It is never below the real compact response and at most 84 characters above it, so every response of at most 59,916 compact characters is returned; the returned text is the indented form only when that also fits. The refusal reports that same number (history, through 2.4.2-beta.1: the check was indented sanitized JSON + 16_000, an indented cap of about 44,000 characters, while the report was the raw config's compact size). Error carries hashes and configuration_returned=False; no paging or streaming. HAMCP-594 (2.14.0): optional view (position 0-9999 or exact path) and card_path (JSON pointer inside that view, at most 16 parts) return that slice of the verified, sanitized whole; both hashes, redaction counts and completeness cover the whole configuration, and the response adds selection, configuration_scope and view_index (position, path, title, card count and compact size of every view). An oversize slice is refused the same way with the selection named; an unknown or ambiguous view, an unresolvable pointer, or a dashboard without a views list (strategy) is refused as invalid_request (failure_category invalid_selection), not a provider failure. Storage-mode only. | `capabilities.py` `"tool": "get_dashboard_config" ⏎ "category": "evidence",`<br>`upstream_dashboard.py` `async def get_dashboard_config`<br>`upstream_dashboard.py` `CONFIGURATION_TOOL_GROWING_TIMING = (`<br>`upstream_dashboard.py` `def _estimated_configuration_response_size`<br>`upstream_dashboard.py` `"response_too_large", ⏎ "dashboard_not_found",`<br>`configuration.py` `response_size_limit: int = 60_000` |
| `dashboard_integrity_analysis` | engineering (upstream_dashboard.get_analysis_configuration, own read path) | ANALYTICAL_PROVIDER_POLICIES dashboard-integrity-v1 | native; signed:core.dashboard_configuration_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) plus core.basic_rest_read, core.non_device_registry_read | partial | Reads the dashboard through a separate larger budget (DASHBOARD_BYTES = 2 MiB, 32 KiB pages) so it can analyze dashboards that get_dashboard_config cannot return; output is findings, not the config body. Fails to a response_limit reason when the upstream response is too large. HAMCP-307: the entity registry and GET /api/states inventory reads are each bounded to 16 MiB (36 MiB in total) and decoded keeping only entity_id plus disabled_by or state, so a 10,000-entry inventory fits; before, a registry of about 2,000 to 2,400 rows failed with structural_limit. | `capabilities.py` `"tool": "dashboard_integrity_analysis", "category":`<br>`upstream_dashboard.py` `async def get_analysis_configuration`<br>`contracts.py` `DASHBOARD_BYTES = 2 * 1024 * 1024`<br>`routes.py` `"dashboard_integrity_analysis"` |
| `ha_config_get_dashboard` | ha-mcp (internal provider tool; not client-exposed) | upstream_dashboard provider for list_dashboards, get_dashboard_config and dashboard analysis | ha-mcp required dashboard tool, reviewed per upstream release | partial | Backs the dashboard reads above; clients cannot call it directly. The same size limits apply (HAMCP-273). | `mcp.py` `REQUIRED_DASHBOARD_TOOL = "ha_config_get_dashboard"` |
| `internal:dependency_dashboard_scan` | dependency_provider dashboard reader (one session, one list, then per-dashboard reads) | HAMCP-227 diagnostic reference store (dependency index build); not client-selectable | same upstream dashboard read admission as get_dashboard_config; since 2.4.1-beta.62 (HAMCP-277) the phase starts after the other dependency sources finish, so their requests cannot spend its budget | partial | collect_dashboard_sources reads the listed dashboards in sorted url_path order inside one DASHBOARD_SCAN_SECONDS = 6.0 budget covering session, list and reads; each read is also bounded by DASHBOARD_READ_SECONDS = 3.0, capped by what remains of the phase, so one slow or oversized dashboard cannot hold a worker for the whole phase. The deadline is checked inside each scheduled read immediately before the reader runs, so no read starts after it. Every listed dashboard gets one exact outcome (read, too_large, timed_out, failed, not_attempted_budget, not_attempted_authority, not_attempted_failure, or not_attempted_limit for one listed beyond the 50-read limit); the coverage row's first warning is "Dashboards read: N of M listed" with M every listed dashboard accounted ("of at least M (inventory truncated)" when the upstream inventory was truncated), the unread ones are named by outcome (screened, at most 10 shown), and any unread dashboard keeps the row partial. This bound is distinct from get_dashboard_config's response-size bound (RCG-045). Architect-reported live result before the fix (beta.55, 2026-11-01): 0 of 6 read, dashboard_not_read 6, dashboard_scan_budget_exhausted 1. Mechanism (HAMCP-277, from source analysis and synthetic experiments): the phase clock started at build start and ran concurrently with the other sources; about 5.6 s or more of modeled shared Core contention reproduces zero completed reads. Live contention was not measured, so its share of the live symptom is not established; addressed in source in beta.62, live acceptance pending deployment. | `global_sources.py` `DASHBOARD_SCAN_SECONDS = 6.0`<br>`global_sources.py` `DASHBOARD_READ_SECONDS = 3.0`<br>`global_sources.py` `async def collect_dashboard_sources(`<br>`global_sources.py` `deadline = started + DASHBOARD_SCAN_SECONDS`<br>`global_sources.py` `return min(DASHBOARD_READ_SECONDS, deadline - clock())`<br>`global_sources.py` `errors["dashboard_scan_budget_exhausted"] += 1`<br>`global_sources.py` `if inventory_bounded else f"Dashboards read: {successes} of {len(listed)} listed")`<br>`provider.py` `dashboards = await collect_dashboard_sources(dashboard_reader, secret=self.secret)` |
| `ha_search` | engineering native search (direct_ha_api Core reads) | native-search-read-v1: HAMCP-447 native dashboard search | Engineering-native (BETA_NATIVE ha_search); a search that reads dashboards also holds core.dashboard_configuration_read under the request's Core lease (static_tool_requirements takes the engine's own reads); lovelace/config only through the WebSocket batch allowlist, in two shapes ({type} for the default dashboard, {type, url_path} with url_path checked against URL_PATH_PATTERN), never force; no sub-call page and no fallback | partial | Only when search_types names dashboard. Storage dashboards only: a listed YAML dashboard is never read and is counted not_searched yaml_dashboards_skipped. The default dashboard is read first only when the list was read whole and lists no lovelace dashboard (Core then serves the default); then at most 500 listed storage dashboards (MAX_DASHBOARDS) in Core's order, pipelined 8 per batch under one 60-second deadline. Each configuration is scored as it is read (a case-insensitive substring of any key or non-null leaf, or under exact_match false the fuzzy leaf score at 70) and then dropped; a record carries url_path, title, score and the match flags, never the configuration, and include_config discloses each matched body as withheld. A failed, timed-out, unusable or over-bound row counts read_failed; config_not_found is a clean no-match. | `dashboards.py` `def plan(`<br>`dashboards.py` `async def search_dashboards(`<br>`core_reads.py` `async def dashboard_configs(`<br>`core_contracts.py` `MAX_DASHBOARDS = 500`<br>`websocket.py` `"lovelace/config": (frozenset({"type"}), frozenset({"type", "url_path"})),`<br>`routes.py` `requirements = (*requirements, *core_contracts.requirements_for(reads))` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_dashboard_update_plan` | update | bounded_existing_dashboard_update_non_atomic_v1 (F3 update_existing_dashboard) | native governed plan/approve/apply; reads via signed:core.dashboard_configuration_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | Existing storage-mode dashboard only, patch operations 1-16, MAX_PATCH_BYTES 16_384, raw and result config capped at 55_000 bytes (HAMCP-548), artifact 262_144. Preread uses list_dashboards(limit=200)+get_dashboard_config(force_reload=True), so a dashboard whose get_dashboard_config response is refused cannot be planned or read back. That read refuses when its compact whole-response estimate exceeds SETTINGS.response_size_limit (default 60_000); the estimate is at most 84 characters above the real compact response, so every response of at most 59,916 compact characters is returned. One non-retrying setter call; prepare_rollback returns None (no rollback). Dashboard create/delete and resource writes are not reachable. | `capabilities.py` `"tool": "create_dashboard_update_plan"`<br>`governance.py` `async def create_dashboard_update_plan`<br>`constants.py` `MAX_RAW_CONFIG_BYTES = 55_000`<br>`constants.py` `MAX_PATCH_OPERATIONS = 16`<br>`raw_evidence.py` `exact_rows[0].mode != "storage"`<br>`gateway.py` `limit=200`<br>`adapter.py` `async def prepare_rollback`<br>`upstream_dashboard.py` `async def execute_governed_dashboard_update` |
| `internal:ha_config_set_dashboard` | update | F3 dashboard provider behind create_dashboard_update_plan only | ha-mcp persistent_write, reachable only through the governed dashboard plan | Internal write tool; never client-exposed. | `provider.py` `TOOL_NAME = "ha_config_set_dashboard"` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-045 | Exact readback of large dashboards (whole response above the 60,000-character limit, about 57,400 characters of compact config; the owner's live example, about 30 KB compact, fits since HAMCP-306) | feature_work | Bounded exact readback path (paged/streamed read with a verifiable full-config hash, or a reviewed larger cap) or a precise pre-dispatch refusal/disclosure so governed updates do not end unverified. | HAMCP-273 |
| RCG-046 | Dashboard update rollback | feature_work | prepare_rollback currently returns None for dashboard updates; a rollback needs a pre-image capture contract and verified restore. | - |
| RCG-047 | Dashboard create/delete and non-storage modes | owner_decision | Only existing storage-mode dashboard updates are reachable; lovelace/dashboards/create, lovelace/dashboards/delete are listed never_sent. Any addition is a new write path needing explicit scope and negative tests. | - |
| RCG-093 | Dashboard references in the dependency index at live scale. Architect-reported HAMCP-227 acceptance on beta.55 (2026-11-01): 0 of 6 dashboards read (dashboard_not_read 6, dashboard_scan_budget_exhausted 1, bound DASHBOARD_SCAN_SECONDS 6). HAMCP-277 reproduced an overlap/contention mechanism in source analysis and synthetic experiments (the phase clock started at build start, concurrent with the other sources; live contention not measured) and addressed it in source in 2.4.1-beta.62: the phase runs after the other sources, each read is bounded, and every dashboard gets a named outcome. Live coverage is not yet demonstrated; it awaits deployment and the beta.62 acceptance. | feature_work | After deployment, read-only dependency analysis shows at least the 5 normal dashboards read and home-admin-dashboard either read or reported exactly as too_large (HAMCP-277 acceptance). Distinct from RCG-045 (large-body readback, HAMCP-273). | HAMCP-277 |

<a id="dashboard-metadata"></a>
#### Dashboard metadata (title/icon/visibility registry rows) (`dashboard_metadata`)

Completeness: **partial**. Metadata read is reachable via the compiled dashboards-list profile, but the write profile is runtime-only and the content-fingerprint dependency inherits the large-dashboard limit.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `internal:dashboard_metadata_planning.read_state (lovelace/dashboards/list)` | direct_ha_api WebSocket | core.dashboard_metadata_operation contract (LIST_COMMAND), planning-time read | signed:core.dashboard_metadata_operation dormant-until-signed: runtime-only profile (CORE_RUNTIME_CAPABILITY_PROFILES, not in CORE_CAPABILITY_PROFILES); signed in registry seq 15 for Core 2026.10.3 only (seq 13 and 14 do not carry it; 2026.10.0/2026.10.1 do not carry it); planning also needs core.dashboard_configuration_read (compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1)) | partial | Lists dashboards (cap MAX_DASHBOARDS=500) and also requires the content fingerprint, taken from get_dashboard_config engineering_config_hash; the default 'lovelace' dashboard url_path is refused. A dashboard over the read limit yields the refusal dashboard_metadata_content_fingerprint_unavailable (inferred from code, not executed). | `dashboard_metadata.py` `LIST_COMMAND = "lovelace/dashboards/list"`<br>`dashboard_metadata.py` `MAX_DASHBOARDS = 500`<br>`dashboard_metadata_planning.py` `dashboard_metadata_content_fingerprint_unavailable`<br>`runtime.py` `def _dashboard_content_fingerprint_reader` |
| `ha_search` | engineering native search (direct_ha_api Core reads) | native-search-read-v1: HAMCP-447 native dashboard search | Engineering-native (BETA_NATIVE ha_search); lovelace/dashboards/list under core.dashboard_configuration_read, held only when a search reads dashboards | partial | The dashboard list chooses which configurations are read (each row's url_path, mode and title; the display fields and a YAML row's filename are dropped). A matched dashboard's url_path and title are returned; an unmatched one is not reported. A dropped or malformed row counts read_failed. | `core_contracts.py` `_rows("dashboards", "lovelace/dashboards/list", DASHBOARD, True, "url_path"),`<br>`dashboards.py` `def plan(` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_dashboard_metadata_plan` | update | core.dashboard_metadata_operation (lovelace/dashboards/update only) | signed:core.dashboard_metadata_operation dormant-until-signed: runtime-only profile (CORE_RUNTIME_CAPABILITY_PROFILES, not in CORE_CAPABILITY_PROFILES); signed in registry seq 15 for Core 2026.10.3 only (seq 13 and 14 do not carry it; 2026.10.0/2026.10.1 do not carry it); until admitted the tool refuses with pending_signed_registry_admission | Only lovelace/dashboards/update. never_sent: lovelace/dashboards/create, lovelace/dashboards/delete, lovelace/config/save, lovelace/config/delete, resources create/update/delete, frontend/set_user_data, frontend/update_panel. YAML dashboards and resources out of scope (design doc). Whether the deployed Core is 2026.10.3 (the only signed release carrying it) is unknown. | `capabilities.py` `"tool": "create_dashboard_metadata_plan"`<br>`dashboard_metadata.py` `UPDATE_COMMAND = "lovelace/dashboards/update"`<br>`dashboard_metadata.py` `PENDING_ADMISSION_REASON = "pending_signed_registry_admission"`<br>`profiles.py` `"core.dashboard_metadata_operation"`<br>`ha-core-release-registry.json` `"capability_id":"core.dashboard_metadata_operation"`<br>`routes.py` `DASHBOARD_METADATA_TOOL: ( ⏎ "core.dashboard_configuration_read",` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-048 | Metadata plans for dashboards whose config exceeds the read limit | feature_work | Content fingerprint reader must work for large dashboards (same fix as HAMCP-273) or planner must accept a bounded alternative fingerprint. | HAMCP-273 |
| RCG-049 | Dashboard create/delete/resources writes | owner_decision | Deliberately never_sent in the dashboard metadata contract; needs a new signed profile and explicit owner scope if wanted. | - |

<a id="dashboard-resources"></a>
#### Dashboard resources (Lovelace resource list) (`dashboard_resources`)

Completeness: **partial**. Native resource list (list_dashboard_resources, HAMCP-591): ids, types and URLs without query, fragment or user information, with the resource mode. Readable; writes unreachable by design.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_list_dashboard_resources` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 (automatic_read) | upstream:ha_config_list_dashboard_resources 9.2.0 adapter ha-mcp-9.2.0-public-reads-v1; signed:core.dashboard_configuration_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Read-only list of resources via the generic delegated read adapter; per-result size and sanitization bounds of the gateway apply. Whether the 60k limit truncates or refuses was not verified. | `upstream_tool_policy_9_2_0.json` `"ha_config_list_dashboard_resources"`<br>`routes.py` `"ha_config_list_dashboard_resources"`<br>`upstream_reads_8_6.py` `'ha_config_list_dashboard_resources': '` |
| `list_dashboard_resources` | direct_ha_api | dashboard_resource_list_read_v1 | native; core.basic_websocket_read compiled-active | partial | HAMCP-591 PR 3: Engineering-native list of the dashboard resources from lovelace/resources and the resource mode from lovelace/info (search.core_contracts dashboard_resources and dashboard_resource_mode) under the request's Core lease. Returns resource_id (Core's stored id, or position-NNNNN for a YAML resource, its 1-based position in Core's reply) with id_kind, type (js, css, module or html), url with the query string, fragment and user information removed (decision B2: tokens can live there), url_withheld naming the parts removed and invalid_fields, plus resource_mode (storage or yaml). Safe mode returns no resources, as Core does. Pages of at most 200 by resource_id with a set-bound cursor; partial with reasons when rows are dropped, a field drifts or the resource mode cannot be read. No create, update or delete is reachable. The delegated ha_config_list_dashboard_resources stays until 2.15 (decision B8). | `routing.py` `"list_dashboard_resources": ProviderCapability`<br>`routes.py` `"list_dashboard_resources": ("core.basic_websocket_read"`<br>`service.py` `async def list_dashboard_resources(` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-050 | Dashboard resource create/update/delete | owner_decision | Upstream ha_config_set_dashboard_resource and ha_config_delete_dashboard_resource are persistent_write in the 8.6.0 policy; lovelace/resources/* are never_sent. A new governed write profile would be required. | - |

<a id="yaml-dashboards"></a>
#### YAML-mode dashboards (dashboard body in YAML files) (`yaml_dashboards`)

Completeness: **unavailable**. No reader for YAML dashboard bodies; no write path.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_get_yaml` | upstream_read_gateway (optional reviewed tool, upstream_yaml_reader) | hamcp162-yaml-fragment-read-arguments-v1; file=configuration.yaml only | upstream:ha_config_get_yaml optional binding for ha-mcp 9.2.0, the only registry version (adapter ha-mcp-9.2.0-yaml-fragment-read-v1); core.basic_rest_read + core.basic_websocket_read (compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1)) | unavailable | Reads one dotted mapping-key path of configuration.yaml, redacted. Other files (dashboard YAML files, packages, secrets.yaml) are refused. A 'lovelace' key inside configuration.yaml may be readable in principle, but referenced dashboard YAML files are not. lovelace/dashboards/list may list YAML dashboards as metadata but the body is unreadable. The reader is bound and admitted on 9.2.0 (_CAPTURES and OPTIONAL_TOOL_DISPOSITIONS), but it still reads configuration.yaml only, so YAML dashboard bodies stay unavailable. | `capabilities.py` `"tool": "ha_config_get_yaml"`<br>`upstream_yaml_reader.py` `TOOL_NAME = "ha_config_get_yaml"`<br>`upstream_yaml_reader.py` `OPTIONAL_TOOL_BINDINGS: dict`<br>`upstream_yaml_reader.py` `_CAPTURES = {`<br>`upstream_read_gateway.py` `YAML_CONFIG_PATHS =` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-051 | YAML dashboard body read (and any edit) | new_reader_purpose | A reviewed file-read purpose beyond configuration.yaml (path allowlist for dashboard YAML files referenced by lovelace.dashboards), with redaction and size bounds; writes would be a separate security architecture change (file writes). | - |
| RCG-052 | YAML dashboard bodies through ha_config_get_yaml on ha-mcp 9.2.0 | upstream_admission | The 9.2.0 binding (OPTIONAL_TOOL_BINDINGS, admitted) reads one dotted path of configuration.yaml only; referenced dashboard YAML files are refused. Reading them needs a reviewed file scope for the YAML reader or a native reader. (HAMCP-437 I2a retired the 8.4.3/8.5.0/8.6.0 rows this gap was written against.) | HAMCP-156 |

### Registries

<a id="entity-registry"></a>
#### Entity registry (metadata, availability, exposure) (`entity_registry`)

Completeness: **partial**. Direct list is a slim projection; the full registry row needs the HAMCP-592 exact lookup (list_entity_registry entity_ids, 1-50 ids per call, or unique_id, resolved in full and paged by limit) or ha_get_entity. Mutation profiles are runtime-only and only signed for Core 2026.10.x.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `list_entity_registry` | direct_ha_api (config/entity_registry/list WebSocket; an exact lookup reads config/entity_registry/get_entries and the device, area, floor and label registry lists) | DIRECT_HA_READ_POLICIES bounded_entity_registry_read | transitional_direct exception; signed:core.non_device_registry_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1); an exact lookup also requires core.basic_websocket_read and core.direct_device_registry_read (static_tool_requirements, HAMCP-592) | partial | Slim projection only: entity_id, name, platform, device_id, area_id, disabled_by, hidden_by, entity_category (HAMCP-578); substring filter and caller limit (default 100, no validated maximum in the function). List mode omits labels, categories, aliases, icon, config_entry_id, unique_id. Not listed in CAPABILITY_PROVIDER_MATRIX. Returns `returned`, `total` (every match) and `truncated` (HAMCP-508). HAMCP-592 A1 exact lookup: entity_ids (1-50) or unique_id (domain and platform narrow it), not combined with query, returns the full registry row (registry_name, aliases, categories, device_class, labels, unique_id, config_entry_id, effective area and floor, label_names) with options limited to a closed display/unit/assistant-exposure allowlist (options_withheld counts the rest); errors names the ids with no entry. | `capabilities.py` `"tool": "list_entity_registry"`<br>`compatibility.py` `async def list_entity_registry`<br>`routing.py` `"policy_id": "bounded_entity_registry_read"`<br>`routes.py` `"list_entity_registry": ("core.non_device_registry_read",)`<br>`routes.py` `elif tool_name == "list_entity_registry" and _entity_registry_lookup(arguments):` |
| `ha_get_entity` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 (automatic_read) | upstream:ha_get_entity 9.2.0; signed:core.delegated_device_effective_area compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Exact per-entity registry entry (labels, categories, aliases etc. as upstream returns) through the gateway; sanitization and size bound apply. | `upstream_tool_policy_9_2_0.json` `"ha_get_entity"`<br>`routes.py` `"ha_get_entity",` |
| `ha_get_entity_exposure` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_get_entity_exposure 9.2.0; signed:core.delegated_device_effective_area compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Assistant exposure read for entities via ha-mcp (use in exposure planning not verified). | `upstream_tool_policy_9_2_0.json` `"ha_get_entity_exposure"`<br>`routes.py` `"ha_get_entity_exposure",` |
| `get_assistant_exposure` | direct_ha_api | assistant_exposure_read_v1 | native; core.basic_websocket_read compiled-active | partial | HAMCP-591 PR 3: Engineering-native read of one entity's assistant exposure from config/entity_registry/get_entries (search.core_contracts entity_exposure_entries) under the request's Core lease, for one strict entity_id. Returns should_expose for each known assistant (conversation, cloud.alexa, cloud.google_assistant), null when nothing is stored; no other registry field. homeassistant/expose_entity/list is never sent (decision B3: per-entity reads only). Partial when the entity has no registry entry (Core keeps its exposure elsewhere) or a stored setting drifts. No exposure change is reachable. The delegated ha_get_entity_exposure stays until 2.15 (decision B8). | `routing.py` `"get_assistant_exposure": ProviderCapability`<br>`routes.py` `"get_assistant_exposure": ("core.basic_websocket_read"`<br>`service.py` `async def get_assistant_exposure(` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_entity_metadata_plan` | update | core.entity_registry_metadata_operation: config/entity_registry/update with closed fields aliases, area_id, categories, hidden_by, icon, labels, name | signed:core.entity_registry_metadata_operation dormant-until-signed: runtime-only profile; signed first in seq 10 for 2026.10.1, seq 11 adds 2026.10.0; carried through seq 15 for 2026.10.0/10.1/10.3 only | Governed plan/approve/apply with exact readback. Registry list read fails when it exceeds MAX_REGISTRY_LIST_ITEMS=2_000 (entity_metadata.py line 434; households with more entities cannot plan, inference). This is also the only category write path (categories field). | `capabilities.py` `"tool": "create_entity_metadata_plan"`<br>`profiles.py` `"core.entity_registry_metadata_operation"`<br>`ha-core-release-registry.json` `"capability_id":"core.entity_registry_metadata_operation"`<br>`entity_metadata.py` `MAX_REGISTRY_LIST_ITEMS = 2_000`<br>`entity_metadata.py` `"command": "config/entity_registry/update"` |
| `create_entity_availability_exposure_plan` | state | core.entity_registry_availability_operation (enable/disable) and core.entity_assistant_exposure_operation (expose/unexpose for cloud.google_assistant and conversation) | signed:core.entity_registry_availability_operation and core.entity_assistant_exposure_operation dormant-until-signed: runtime-only profile; signed in registry seq 13 for Core 2026.10.1 and carried by seq 14/15 for 2026.10.1 and 2026.10.3 only (not 2026.10.0, not compiled releases) | Up to 8 entities per plan; narrowed per call to the one profile the operation selects. Assistants beyond cloud.google_assistant and conversation are not writable. | `capabilities.py` `"tool": "create_entity_availability_exposure_plan"`<br>`profiles.py` `"core.entity_registry_availability_operation"`<br>`profiles.py` `"core.entity_assistant_exposure_operation"`<br>`ha-core-release-registry.json` `"capability_id":"core.entity_registry_availability_operation"` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-053 | Entity registry list richness (labels/categories/aliases) in bulk | feature_work | list_entity_registry list mode projects only 8 fields (entity_category added by HAMCP-578). HAMCP-592 A1 returns the full row by exact lookup (entity_ids, 1-50 ids per call, or unique_id, resolved in full and paged by limit); a bulk label/category/alias inventory across the whole registry still needs a wider bounded list projection or a delegated paged read. | - |
| RCG-054 | Entity registry delete/remove and platform-owned fields | owner_decision | Contract allows only the closed field allowlist via config/entity_registry/update; no remove path. | - |

<a id="device-registry"></a>
#### Device registry (`device_registry`)

Completeness: **partial**. Read-only; the summary list is slim; detail_level="full" (HAMCP-592 A8) serves the registry detail but withholds registry pairs outside the reviewed formats; no write profile.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `list_devices` | direct_ha_api (config/device_registry/list WebSocket; detail_level="full" and a device_id or entity_id lookup also read config/entity_registry/list) | DIRECT_HA_READ_POLICIES bounded_device_registry_read | transitional_direct exception; signed:core.direct_device_registry_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1); detail_level="full" or a lookup also requires core.non_device_registry_read (static_tool_requirements, HAMCP-592) | partial | Summary projection id, name(name_by_user or name), manufacturer, model, area_id, disabled_by, plus (HAMCP-592 A8) sw_version, via_device_id, integration_type and integration_sources (ha-mcp 9.2.0 classification) and effective_area_id; substring filter, area_id (effective area), integration and manufacturer filters with total_devices and filter echoes; limit default 100 caller supplied. detail_level="full" adds name_by_user, default_name, hw_version, serial_number, labels, config_entries, connections and identifiers through the reviewed HAMCP-319 pair allowlist (registry_pairs_withheld counts the rest), and the device's entities. An exact device_id or entity_id lookup serves one full row with errors, queried_by and queried_entity_id. Omits parent_device_id. Not in CAPABILITY_PROVIDER_MATRIX. Core 2026.8 composite-device shape handling is in the readmission profile (child reduced shape, parent integrity, effective area, MAX_DEVICE_RECORDS=4096). Returns `returned`, `total` (every match) and `truncated` (HAMCP-508). | `capabilities.py` `"tool": "list_devices"`<br>`compatibility.py` `async def list_devices`<br>`routing.py` `"policy_id": "bounded_device_registry_read"`<br>`device_registry.py` `MAX_DEVICE_RECORDS = 4096`<br>`routes.py` `"list_devices": ("core.direct_device_registry_read",)`<br>`routes.py` `elif tool_name == "list_devices" and _device_entities_read(arguments):` |
| `ha_get_device` | upstream_read_gateway + HA 2026.8 composite device adapter | ha-mcp-9.2.0-public-reads-v1; adapter ha-get-device-composite-ha-2026.8-v1 / ha-get-device-composite-ha-2026.8.1-v1 | upstream:ha_get_device 9.2.0; signed:core.delegated_device_effective_area compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Exact device lookup. The 2026.8 composite adapter restores the entity join only for upstream 8.1.0/8.1.1/8.2.0 (REVIEWED_UPSTREAM_VERSIONS) and Core 2026.8.0/2026.8.1; for other upstream versions the payload passes through unadapted. Whether ha-mcp 8.6.0 still needs it on 2026.8.x is NOT established. | `upstream_tool_policy_9_2_0.json` `"ha_get_device"`<br>`routes.py` `"ha_get_device",`<br>`ha_2026_8_device_compatibility.py` `REVIEWED_UPSTREAM_VERSIONS = frozenset(`<br>`ha_2026_8_device_compatibility.py` `EXACT_HA_VERSION = "2026.8.0"` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-055 | Device registry writes (rename, area assignment, disable, labels) | new_signed_profile | No device_registry/update command appears in any governance contract, strategy or profile (grep of runtime found none); needs a new typed profile, plan tool, negative tests and an owner-signed registry entry. | - |
| RCG-056 | Rich bulk device listing | feature_work | HAMCP-592 A8: list_devices detail_level="full" serves identifiers, connections, labels and config entries in bulk, paged. Registry pairs outside the reviewed HAMCP-319 formats are withheld and counted, and parent_device_id is not served; serving them needs a reviewed format or projection change. | - |

<a id="area-registry"></a>
#### Area registry (`area_registry`)

Completeness: **partial**. The whole registry is acquired, but list_areas delivery truncates above 60,000 characters with no continuation; complete below that bound. No writes.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `list_areas` | direct_ha_api (config/area_registry/list WebSocket; view="floors" also reads config/floor_registry/list) | DIRECT_HA_READ_POLICIES complete_area_registry_read | transitional_direct exception; signed:core.non_device_registry_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Default view: whole area registry dump (no filter/limit). view="floors" (HAMCP-592 A7): floors by level with their areas nested, unassigned and orphaned areas, and counts; closed fields and area_fields projections, unknown keys refused. Provider output passes the response-size limit machinery. Delivery is truncated at MAX_CHARS (60,000) characters with a marker and no continuation argument, so the read is complete only below that bound. | `capabilities.py` `{"tool": "list_areas"`<br>`compatibility.py` `async def list_areas`<br>`routing.py` `"policy_id": "complete_area_registry_read"`<br>`routes.py` `"list_areas"`<br>`compatibility.py` `def dump(data: Any) -> str:` |
| `ha_list_floors_areas` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_list_floors_areas 9.2.0; signed:core.non_device_registry_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Floors with their areas via ha-mcp; gateway bounds apply. | `upstream_tool_policy_9_2_0.json` `"ha_list_floors_areas"`<br>`routes.py` `"ha_list_floors_areas"` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-057 | Area create/update/delete | new_signed_profile | No area_registry create/update/delete command exists in any governance contract (only area_id assignment on entities via entity metadata). Needs a new typed profile, plan tool and signed admission; upstream ha_config_set_area/remove writes are not reachable. | - |

<a id="floor-registry"></a>
#### Floor registry (`floor_registry`)

Completeness: **partial**. Read natively by list_areas(view="floors") (HAMCP-592 A7) and by the delegated ha_list_floors_areas; no floor write.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `list_areas` | direct_ha_api (config/floor_registry/list WebSocket, view="floors") | DIRECT_HA_READ_POLICIES complete_area_registry_read | transitional_direct exception; signed:core.non_device_registry_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | view="floors" (HAMCP-592 A7): every floor by level (no level counts as 0) with its areas nested, plus unassigned and orphaned areas and counts. Delivery is truncated at MAX_CHARS (60,000) characters with no continuation, so the read is complete only below that bound. | `compatibility.py` `async def list_areas`<br>`routing.py` `"policy_id": "complete_area_registry_read"` |
| `ha_list_floors_areas` | upstream_read_gateway (floor_registry list inside the compiled non_device profile) | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_list_floors_areas 9.2.0; signed:core.non_device_registry_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) (websocket_floor_registry_list) | partial | Delegated floor read; list_areas(view="floors") is the native one (HAMCP-592 A7). | `upstream_tool_policy_9_2_0.json` `"ha_list_floors_areas"`<br>`routes.py` `"ha_list_floors_areas"`<br>`profiles.py` `"websocket_floor_registry_list"` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-058 | Floor create/update/delete | new_signed_profile | No floor_registry write command in any contract; add a typed floor-registry operation profile (like label), plan tool, negative tests, signed admission. | - |

<a id="label-registry"></a>
#### Label registry (`label_registry`)

Completeness: **partial**. Native label list (list_labels, HAMCP-591) and delegated read. Readable and create/update writable only on signed Core 2026.10.1/10.3; delete absent by design.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_get_label` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_config_get_label 9.2.0; signed:core.non_device_registry_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Label list or lookup via ha-mcp; planner also reads config/label_registry/list directly (cap 5_000). | `upstream_tool_policy_9_2_0.json` `"ha_config_get_label"`<br>`routes.py` `"ha_config_get_label"`<br>`label_registry.py` `READ_COMMANDS = ("config/label_registry/list",)` |
| `list_labels` | direct_ha_api | label_list_read_v1 | native; core.non_device_registry_read compiled-active | partial | HAMCP-591 PR 1: Engineering-native list of the label registry from config/label_registry/list (search.core_contracts label_rows) under the request's Core lease. Returns label_id, name, color, icon, description, created_at, modified_at and invalid_fields; optional label_id filter (closed pattern). Pages of at most 200 by label_id with a set-bound cursor; partial with reasons when rows are dropped, a field drifts or the sanitizer redacts or truncates. | `routing.py` `"list_labels": ProviderCapability`<br>`routes.py` `"list_labels": ("core.non_device_registry_read"`<br>`service.py` `async def list_labels(` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_label_plan` | create, update | core.label_registry_operation: config/label_registry/create\|update; delete never sent | signed:core.label_registry_operation dormant-until-signed: runtime-only profile; signed in registry seq 13 for Core 2026.10.1 and carried by seq 14/15 for 2026.10.1 and 2026.10.3 only (not 2026.10.0, not compiled releases) | Up to 8 children per plan; label_deletion False; rollback_available False. config/label_registry/delete is in never_sent by design. | `capabilities.py` `"tool": "create_label_plan"`<br>`profiles.py` `"core.label_registry_operation"`<br>`ha-core-release-registry.json` `"capability_id":"core.label_registry_operation"`<br>`label_registry.py` `NEVER_SENT_COMMANDS = ("config/label_registry/delete",)`<br>`profiles.py` `"never_sent": ["config/label_registry/delete"]` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-059 | Label delete | owner_decision | Absent by design (never_sent); enabling it is a new destructive write path needing explicit owner scope, pre-image, rollback design. | - |

<a id="category-registry"></a>
#### Category registry (`category_registry`)

Completeness: **partial**. Native category list (list_categories, HAMCP-591) and delegated read; only assignment (not category CRUD) is writable.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_config_get_category` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_config_get_category 9.2.0; signed:core.non_device_registry_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Category listing/lookup via ha-mcp. core.non_device_registry_read profile attests area, floor, label and entity lists only (no category_registry command listed in the compiled profile), so category attestation is thin. UNVERIFIED how the gateway handles that mismatch. | `upstream_tool_policy_9_2_0.json` `"ha_config_get_category"`<br>`routes.py` `"ha_config_get_category"`<br>`profiles.py` `"websocket_label_registry_list" ⏎ "websocket_entity_registry_list",` |
| `list_categories` | direct_ha_api | category_list_read_v1 | native; core.basic_websocket_read compiled-active | partial | HAMCP-591 PR 1: Engineering-native list of one scope's categories from config/category_registry/list (search.core_contracts category_rows, scope required, closed pattern [a-z_]{1,32}) under the request's Core lease. Returns category_id, scope, name, icon, created_at, modified_at and invalid_fields; optional category_id filter (closed pattern). Like the delegated twin it relies on core.basic_websocket_read (transport authority only): no compiled profile attests the category_registry read. Pages of at most 200 by category_id with a set-bound cursor; partial with reasons when rows are dropped, a field drifts or the sanitizer redacts or truncates. | `routing.py` `"list_categories": ProviderCapability`<br>`routes.py` `"list_categories": ("core.basic_websocket_read"`<br>`service.py` `async def list_categories(` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_entity_metadata_plan` | update | entity registry categories field only (per-scope assignment, MAX_STATE_CATEGORY_SCOPES=16) | signed:core.entity_registry_metadata_operation dormant-until-signed: runtime-only profile; signed first in seq 10 for 2026.10.1, seq 11 adds 2026.10.0; carried through seq 15 for 2026.10.0/10.1/10.3 only | Assigns existing categories to entities; categories themselves (category_registry create/update/delete) cannot be created, renamed or deleted. | `entity_metadata.py` `MAX_STATE_CATEGORY_SCOPES = 16`<br>`profiles.py` `"core.entity_registry_metadata_operation"` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-060 | Category create/update/delete | new_signed_profile | No category_registry write command in any contract; needs a typed profile mirroring label_registry, plus signed admission. | - |

### Integrations, states and services

<a id="config-entries-and-integrations"></a>
#### Config entries and integrations (`config_entries_and_integrations`)

Completeness: **partial**. No generic config-entry or integration inspection beyond the alarmo allowlist and a windowed list; config entry options writes exist only in the helper domain (other register rows).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_integration_inspection` | engineering (integration_inspection provider) | ANALYTICAL_PROVIDER_POLICIES alarmo_allowlist_v1; adapter alarmo-inspection-v1 / profile alarmo-configuration-read-v1 | native; signed:core.integration_inspection_metadata_read dormant-until-signed: runtime-only profile; signed first in seq 4 (2026.9.4, later revoked/removed at seq 12), now in seq 15 for 2026.10.0, 2026.10.1 and 2026.10.3 | partial | Alarmo only: manifest/get for alarmo and config_entries/get domain=alarmo, allowlist projection; no other integration inspectable. | `capabilities.py` `"tool": "get_integration_inspection", "category":`<br>`contracts.py` `ADAPTER_ID = "alarmo-inspection-v1"`<br>`contracts.py` `ReadKind.CONFIG_ENTRIES: ("config_entries/get", ("domain", "alarmo"))`<br>`profiles.py` `"core.integration_inspection_metadata_read"`<br>`ha-core-release-registry.json` `"capability_id":"core.integration_inspection_metadata_read"` |
| `ha_get_integration` | upstream_read_gateway wrapper (upstream_platform_reads) | adapter ha-mcp-8.6.0-platform-integrations-v1 (mixed_or_requires_wrapper) | upstream:ha_get_integration 8.6.0 wrapper; core.basic_websocket_read + core.basic_rest_read (compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1)) | partial | List mode only, fixed upstream window UPSTREAM_INTEGRATION_WINDOW=200 entries, public limit 1-100 and offset 0-200, no options, Engineering-side filtering by domain/query/state; truncation reported as upstream_window_exceeded (partial). Allowlist-projected. | `capabilities.py` `"tool": "ha_get_integration"`<br>`upstream_platform_reads.py` `UPSTREAM_INTEGRATION_WINDOW = 200`<br>`upstream_platform_reads.py` `upstream_window_exceeded")`<br>`routes.py` `"ha_get_integration"` |
| `get_configuration_definitions` | engineering (configuration_definitions) with YAML reader purpose | ANALYTICAL_PROVIDER_POLICIES configuration_definitions_read_v1; YAML_READER_PURPOSES configuration_definitions [yaml_reader:configuration_definitions, gateway_reader:yaml_config_reader] | native; core.basic_rest_read, core.basic_websocket_read, core.non_device_registry_read (compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1)); needs admitted YAML reader (ha_config_get_yaml bound only for 8.4.3/8.5.0) | partial | config_entries/get for a closed domain set, manifest/get ha_mcp_tools, entity registry and entity/source plus fixed definition YAML paths; allowlist projection, db_url/credentials never returned. | `capabilities.py` `"tool": "get_configuration_definitions", "category":`<br>`contracts.py` `MANIFEST_COMMAND = MappingProxyType({"type": "manifest/get"`<br>`contracts.py` `return {"type": "config_entries/get", "domain": domain}`<br>`routes.py` `"get_configuration_definitions"`<br>`upstream_read_gateway.py` `DEFINITION_YAML_PATHS =` |
| `get_unregistered_entities` | engineering (entity_reconciliation) | ANALYTICAL_PROVIDER_POLICIES unregistered_entities_read_v1 | native; core.basic_rest_read, core.basic_websocket_read, core.non_device_registry_read (compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1)) | partial | GET /api/states against config/entity_registry/list plus entity/source to find states with no registry row; reports partial/inconclusive when source rows missing. | `capabilities.py` `"tool": "get_unregistered_entities", "category":`<br>`contracts.py` `SOURCE_COMMAND = MappingProxyType({"type": "entity/source"})`<br>`routes.py` `"get_unregistered_entities"` |
| `get_marketplace_inventory` | direct_ha_api | marketplace_inventory_read_v1 | signed:core.marketplace_read (state: dormant-until-signed; signed in registry seq 19 for Core 2026.11.0 and 2026.11.3 only; deployed registry state unknown) | partial | Installed-only Marketplace (HACS) inventory and search via WS marketplace/repositories/list; hacs/repositories/list on the same connection only when Core answers exactly unknown_command. Paginated, sanitized, backend-attributed; never lists uninstalled catalog repositories and reaches no management command. The delegated ha-mcp ha_get_hacs_info read is retired: never exposed or dispatched on any reviewed release, with no alias and no fallback. | `marketplace_inventory.py` `async def get_marketplace_inventory`<br>`marketplace_inventory.py` `PROFILE = MARKETPLACE_PROFILE`<br>`routes.py` `RETIRED_DELEGATED_READ_TOOLS: tuple[str, ...] = ("ha_get_hacs_info",)`<br>`upstream_read_gateway.py` `"disposition": "retired_delegated_read"` |
| `get_thread_matter_topology` | direct_ha_api | thread_matter_topology_read_v1 | signed:core.thread_matter_topology_read (state: dormant-until-signed; signed in registry seq 19 for Core 2026.11.0 and 2026.11.3 only; deployed registry state unknown) | partial | Thread datasets via WS thread/list_datasets and the Matter network topology via WS matter/network_topology with refresh always the literal false (cached graph only, no diagnostic re-read). Bounded, sanitized; PAN identifiers, channel, network name and RLOC16 kept raw by design, every other identifier opaque, and a whole section is refused if a TLV, network key or PSKc key appears. Reaches no Thread or Matter write, commissioning or refresh command. | `thread_matter_topology.py` `async def get_thread_matter_topology`<br>`thread_matter_topology.py` `PROFILE = THREAD_MATTER_TOPOLOGY_PROFILE` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-061 | Config-entry/integration inspection beyond Alarmo | new_reader_purpose | Each additional integration needs a reviewed allowlist adapter, source-pinned and privacy-classified; generic config_entries/get is not exposed. | - |
| RCG-062 | ha_get_integration beyond first 200 upstream entries / no detail mode | feature_work | Window is capped and options/detail mode is not built; absence outside window is not definitive. | - |

<a id="entity-states"></a>
#### Entity states, search, overview and templates (`entity_states`)

Completeness: **complete**. Current state of any entity is exactly readable (get_entity, ha_get_state); bulk search is bounded/truncating by design. Native overview (get_overview, HAMCP-591): the cautious subset of ha_get_overview (decision C8: version, counts, repairs and available updates only), read directly from Core (direct_ha_api); ha_get_overview stays until 2.15 (decision B8).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_entity` | direct_ha_api (GET /api/states/{id}) | exact_entity_state_read | transitional_direct exception; signed:core.direct_entity_state_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | complete | Full state and all attributes for one entity; passes response_size_limit (60_000) so very large attribute sets fail rather than truncate (inference). One read-only GET /config supplies Home Assistant's time zone for local-time copies of last_changed, last_reported and last_updated (fail-soft: without it the copies are absent and metadata.home_assistant_timezone is null). | `capabilities.py` `{"tool": "get_entity"`<br>`compatibility.py` `async def get_entity`<br>`routing.py` `"policy_id": "exact_entity_state_read"` |
| `search_entities` | direct_ha_api (GET /api/states) | bounded_entity_state_search | transitional_direct exception; signed:core.direct_entity_state_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Substring match on entity_id/friendly_name, optional domain; limit 1-100; returns entity_id, state, friendly_name only; matrix completeness complete_or_explicitly_truncated. | `capabilities.py` `{"tool": "search_entities"`<br>`compatibility.py` `async def search_entities`<br>`routing.py` `"policy_id": "bounded_entity_state_search"` |
| `ha_get_state` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_get_state 9.2.0; signed:core.direct_entity_state_read compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Delegated state read (single/multi per upstream schema), gateway bounds. | `upstream_tool_policy_9_2_0.json` `"ha_get_state"`<br>`routes.py` `"ha_get_state"` |
| `ha_search` | engineering native search (direct_ha_api Core reads, dashboards among them + mounted_configuration automation and script bodies + upstream_read_gateway search_subcall_reader helper pages) | native-search-read-v1 | Engineering-native (BETA_NATIVE ha_search); static Core route with the four search.core_contracts profiles, and core.dashboard_configuration_read when dashboards are searched (HAMCP-447), under the request's Core lease; automation and script bodies from the read-only configuration mount (search.core_contracts.CONFIG_FILES, routes.STATIC_TOOL_MOUNTED_SOURCES; no Core API call, HAMCP-537); flow-helper pages only through the internal-only ha_search 9.2.0 Row 25 route (never exposed or aliased); no delegated ha_mcp__ha_search and no fallback | partial | Entity search (name, domain, area, state) and automation, script, scene, helper and dashboard configuration search in one call; 9.2.0 ha_search schema plus the search_types sentence; limit/offset paging; partial and partial_reasons report unsearched, truncated, filtered or unavailable sources; an unreadable source refuses instead of returning an empty result. Automation and script bodies are the configuration files as saved (metadata config_bodies files_as_saved when they were read), scenes are matched from Core state attributes, and only flow helpers still use a sub-call page (HAMCP-537). | `search.py` `async def ha_search`<br>`capabilities.py` `"tool": "ha_search", "category":`<br>`routes.py` `INTERNAL_ONLY_DELEGATED_READ_TOOLS:`<br>`search.py` `CONFIG_BODIES = "files_as_saved"` |
| `ha_get_overview` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_get_overview 9.2.0; signed:core.delegated_device_effective_area compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | System/entity overview summary from ha-mcp; gateway sanitization and size bound. | `upstream_tool_policy_9_2_0.json` `"ha_get_overview"`<br>`routes.py` `"ha_get_overview",` |
| `get_overview` | direct_ha_api | overview_read_v1 | native; core.basic_rest_read + core.basic_websocket_read + core.non_device_registry_read + core.direct_device_registry_read compiled-active | partial | HAMCP-591 PR 6: Engineering-native overview under the request's Core lease from GET /api/states, get_config (version only), the area, entity and device registries and repairs/list_issues (native_reads.contracts.OVERVIEW). Decision C8, the cautious option: Core version, entity, domain and area totals, per-domain counts with unavailable and unknown counts (first 100 domains by count), entity counts by effective registry area (first 100 areas) and the unassigned count, the repairs that are not ignored (first 50, twin field order, Core's learn_more_url and translation_placeholders withheld) with the ignored count, and the update entity ids whose state is on (first 64). No attribute, name, location, unit, time zone, component list or entity sample is returned. Only the states are required: an unreadable config, registry or repair list leaves its part null with a partial reason; a later read error refuses as authority_unavailable. Drifted fields are named in invalid_fields. Counts cover every entity in the states; the twin's visibility filter is not applied. No write is reachable. The delegated ha_get_overview stays until 2.15 (decision B8). | `routing.py` `"get_overview": ProviderCapability`<br>`routes.py` `"get_overview": (`<br>`service.py` `async def get_overview(` |
| `render_template` | direct_ha_api (POST /api/template) | bounded_template_render_read | transitional_direct exception; signed:core.template_semantics compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Renders an arbitrary Jinja template against live state (read-only semantics); output is bounded by the provider policy. Template side effects are none in HA's template API. HAMCP-592 A3: replies {success, result, template}; result is Core's rendered text, never parsed (before 2.14 the reply was the raw text). Core's REST render reports no listeners and takes no timeout or error-report options; those stay accepted differences from ha_eval_template. | `capabilities.py` `"tool": "render_template"`<br>`compatibility.py` `async def render_template`<br>`routing.py` `DIRECT_HA_TOOL_EXCEPTIONS =`<br>`routes.py` `"render_template"` |
| `ha_eval_template` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_eval_template 9.2.0; signed:core.template_semantics compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Delegated template evaluation. | `upstream_tool_policy_9_2_0.json` `"ha_eval_template"`<br>`routes.py` `"ha_eval_template"` |
| `ha_get_operation_status` | upstream_read_gateway | none (generic delegated read) | ha-mcp automatic_read; held_for_canary in later reviewed policies | partial | Status of device operations started through ha-mcp; not a general state read. | `upstream_tool_policy_9_2_0.json` `"exposed_name":"ha_get_operation_status"` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `control_power` | state: light/switch on or off | authenticated_exact_light_switch_operation | Core profile core.typed_power_operation (signed) or exact legacy Core 2026.9.2 | One exact ON/OFF action; reported-state verification only, physical feedback not verified. | `capabilities.py` `"tool": "control_power", "category": "ordinary_runtime_action"`<br>`capabilities.py` `explicit_signed_core.typed_power_operation_or_exact_legacy_core_2026.9.2` |
| `control_helper` | state: helper value or transition (input_boolean, input_select, input_number, input_text, input_datetime, input_button, counter, timer) | authenticated_exact_helper_value_operation | Core profile core.typed_helper_value_operation (signed only; no legacy Core path) | One exact helper value change validated against live attributes; reported-state readback only, consumer coverage incomplete. | `capabilities.py` `"tool": "control_helper", "category": "ordinary_runtime_action"`<br>`capabilities.py` `explicit_signed_core.typed_helper_value_operation_only` |
| `control_device_configuration` | state: one Matter device-configuration entity (select option, switch on/off, number value) matched to a signed (domain, platform, translation_key) triple | authenticated_exact_device_configuration_operation | Core profile core.device_configuration_entity_operation (signed only; registry seq 19 names it for Core 2026.11.0 and 2026.11.3 only; deployed registry state unknown; no legacy Core path) | One exact config-category entity change with a composite registry/device/state check before dispatch; exact reported-state readback only, physical feedback not verified. | `capabilities.py` `"tool": "control_device_configuration", "category": "ordinary_runtime_action"`<br>`capabilities.py` `explicit_signed_core.device_configuration_entity_operation_only` |
| `control_fan` | state: fan on, off or percentage | authenticated_exact_fan_operation | Core profile core.typed_fan_operation (signed) or exact legacy Core 2026.9.2 | One exact fan action; state and percentage verification, physical feedback not verified. | `capabilities.py` `"tool": "control_fan", "category": "ordinary_runtime_action"`<br>`capabilities.py` `explicit_signed_core.typed_fan_operation_or_exact_legacy_core_2026.9.2` |

<a id="services-catalog"></a>
#### Service catalog (`services_catalog`)

Completeness: **partial**. Bounded discovery with explicit paging: limit 1-200 and offset (HAMCP-592 A9) enumerate every service across calls; a service too large for any page is named in omitted_services instead of returned.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `list_services` | direct_ha_api (GET /api/services) | bounded_service_schema_read | transitional_direct exception; signed:core.state_service_discovery compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Full field schemas, optional domain filter. HAMCP-592 A9: query (id, name or description, case insensitive), detail_level summary\|full (default full), service_fields and fields closed projections, limit 1-200 (default 50) and offset paging in Core's order with has_more and next_offset; a page that would exceed the response size limit ends early with has_more set, and a service too large for any page is skipped and named in omitted_services. Translations are an accepted difference from ha_list_services. | `capabilities.py` `{"tool": "list_services"`<br>`compatibility.py` `async def list_services`<br>`routing.py` `"policy_id": "bounded_service_schema_read"`<br>`compatibility.py` `SERVICES_MAX_LIMIT = 200` |
| `search_services` | direct_ha_api | bounded_service_catalog_search | transitional_direct exception; signed:core.state_service_discovery compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Substring discovery, maximum_limit 100, explicit truncated flag. | `capabilities.py` `{"tool": "search_services"`<br>`compatibility.py` `async def search_services`<br>`routing.py` `"policy_id": "bounded_service_catalog_search"` |
| `ha_list_services` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_list_services 9.2.0; signed:core.state_service_discovery compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1) | partial | Delegated service listing. | `upstream_tool_policy_9_2_0.json` `"ha_list_services"`<br>`routes.py` `"ha_list_services"` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-063 | Complete service catalog in one read | feature_work | list_services pages with limit (at most 200) and offset (HAMCP-592 A9), so every service is reachable across calls; one read still returns at most 200 services and ends early at the response size limit. | - |

<a id="zones-todo-calendar"></a>
#### Zones, to-do lists, calendar events (`zones_todo_calendar`)

Completeness: **partial**. Native zone list (list_helpers helper_type zone, HAMCP-591): stored zone ids, entity ids and names, no coordinates. Native list of every zone (list_zones, HAMCP-591): radius, flags, source and person and tracker counts, no coordinates or member ids. Native to-do list list (list_todo_lists, HAMCP-591): lists with item counts by status, no item text. The native lists read Core directly (direct_ha_api); ha_get_zone, ha_get_todo and ha_config_get_calendar_events are delegated through the generic adapter with sanitization/size bounds; no writes.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_get_zone` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_get_zone 9.2.0; core.basic_rest_read (compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1)) | partial | Zone read; zone writes (ha_set_zone/ha_remove_zone) are persistent_write and unreachable. | `upstream_tool_policy_9_2_0.json` `"ha_get_zone"`<br>`routes.py` `"ha_get_zone"`<br>`upstream_tool_policy_9_2_0.json` `"ha_set_zone"` |
| `list_zones` | direct_ha_api | zone_list_read_v1 | native; core.basic_rest_read + core.non_device_registry_read compiled-active | partial | HAMCP-591 PR 4: Engineering-native list of every zone (storage, YAML and zone.home) from the zone.* rows of GET /api/states and config/entity_registry/list (search.core_contracts states and entity_registry) under the request's Core lease. Returns entity_id, zone_id, source (storage, not_stored or null), name, icon, radius, passive, editable, person_count, device_tracker_count and invalid_fields. Latitude, longitude and the person and device tracker ids are never returned (decision C3); zone.home's name is returned like every other zone's (Q-F). Pages of at most 200 by entity_id with a set-bound cursor; partial with reasons when rows are dropped, a field drifts or the entity registry is unreadable. No create, update or delete is reachable. The delegated ha_get_zone stays until 2.15 (decision B1). | `routing.py` `"list_zones": ProviderCapability`<br>`routes.py` `"list_zones": ("core.basic_rest_read"`<br>`service.py` `async def list_zones(` |
| `list_helpers` | direct_ha_api | helper_list_read_v1 | native; core.basic_websocket_read + core.non_device_registry_read compiled-active | partial | HAMCP-591 PR 2: Engineering-native list of the UI (storage) helpers of one helper_type (zone) from <type>/list (search.core_contracts <type>_list) and config/entity_registry/list under the request's Core lease. Returns id, helper_type, entity_id, name, original_name, entity_status (resolved, unresolved or not_registered) and invalid_fields; every stored setting is withheld, including coordinates and radius (list_helpers does not return them; a zone's state attributes carry latitude, longitude and radius, and native get_entity returns those). YAML-defined helpers and config-flow helpers are not listed. Pages of at most 200 by id with a set-bound cursor; partial with reasons when rows are dropped, a field drifts or the entity registry is unreadable. | `routing.py` `"list_helpers": ProviderCapability`<br>`routes.py` `"list_helpers": ("core.basic_websocket_read"`<br>`service.py` `async def list_helpers(` |
| `ha_get_todo` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_get_todo 9.2.0; core.basic_websocket_read (compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1)) | partial | To-do list/item read; item writes are not reachable. | `upstream_tool_policy_9_2_0.json` `"ha_get_todo"`<br>`routes.py` `"ha_get_todo"` |
| `list_todo_lists` | direct_ha_api | todo_list_read_v1 | native; core.basic_rest_read + core.basic_websocket_read compiled-active | partial | HAMCP-591 PR 4: Engineering-native list of the to-do lists from the todo.* rows of GET /api/states and, for the page's lists only, todo/item/list once per list (search.core_contracts todo_items) under the request's Core lease. Returns entity_id, name, icon, supported_features, item_counts (total, needs_action, completed, no_status, unrecognized) and invalid_fields. No item's text, uid, due date or description is returned (decision C4: list-level only); the state (open item count) is not read. A list whose items cannot be read has item_counts null and the result is partial. Pages of at most 200 by entity_id with a set-bound cursor. No item change is reachable. The delegated ha_get_todo stays until 2.15 (decision B1). | `routing.py` `"list_todo_lists": ProviderCapability`<br>`routes.py` `"list_todo_lists": ("core.basic_rest_read"`<br>`service.py` `async def list_todo_lists(` |
| `ha_config_get_calendar_events` | upstream_read_gateway | ha-mcp-9.2.0-public-reads-v1 | upstream:ha_config_get_calendar_events 9.2.0; core.basic_websocket_read (compiled-active (CORE_CAPABILITY_PROFILES; compiled_exact_authority for SUPPORTED_CORE_RELEASES 2026.7.2/8.0/8.1/9.0/9.1)) | partial | Calendar event read; event create/delete are not reachable. | `upstream_tool_policy_9_2_0.json` `"ha_config_get_calendar_events"`<br>`routes.py` `"ha_config_get_calendar_events"` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-064 | Zone/todo/calendar writes | owner_decision | Upstream write tools are persistent_write; no governed profile exists. | - |

### Logs and traces

<a id="logs-core"></a>
#### Home Assistant Core logs (`logs_core`)

Completeness: **partial**. Three native bounded readers exist (structured ring, Supervisor /core/logs tail, incident window) but each is capped, sanitized (credential lines withheld whole) and Core log retention is not controlled by Engineering; ha_get_logs is unreachable.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_error_log` | direct_ha_api | DIRECT_HA_READ_POLICIES structured_system_log_read | native | partial | WebSocket system_log/list; at most 200 entries and 40000 payload chars; Core's in-memory structured error ring only (not a file tail). Output sanitized and bounded. | `routing.py` `"get_error_log": ProviderCapability.ERROR_LOG_READ,`<br>`compatibility.py` `MAX_ERROR_LOG_ENTRIES = 200`<br>`compatibility.py` `async def get_error_log` |
| `get_core_log_history` | supervisor_core_logs | core_log_policy_allows_read / supervisor_api_only | native | partial | GET http://supervisor/core/logs via Supervisor API (role homeassistant admits it). limit 2..200, offset<=10000, 256 KiB download cap, 32 KiB evidence cap, 10 s deadline. HAOS/Supervised only; always partial; lines containing credential-like content withheld whole; no retry or fallback. | `core_logs.py` `SUPERVISOR_URL = "http://supervisor/core/logs"`<br>`routing.py` `def core_log_policy_allows_read`<br>`config.yaml` `hassio_api: true` |
| `get_incident_logs` | incident_logs (supervisor route core) | incident_logs_policy_allows_read; READABLE_ROUTES core | native | partial | Bounded multi-source window reader (max 4 sources, 6 h window, limit 200); source 'core' maps to /core/logs. calibration mode returns counts only. | `contracts.py` `READABLE_ROUTES =`<br>`contracts.py` `MAX_SOURCES = 4` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-065 | Unbounded or full-history Core log (older than Supervisor journal retention / ring size) | impossible_via_ha_api | Retention is set by Core/Supervisor/journald; Engineering can only page what they still hold. State this in the matrix as a hard bound. | - |
| RCG-066 | Lines withheld whole because they match credential patterns (no redacted-line view) | owner_decision | Owner decides whether a field-level redaction mode may replace whole-line withholding; today fail-closed. | - |
| RCG-067 | ha_get_logs delegated logs (log_type/filters) | upstream_admission | New purpose-bound adapter + argument_restrictions token + reviewed response sanitizer for ha_get_logs, then a policy/registry revision; plus negative tests for the raw path. | - |

<a id="logs-supervisor"></a>
#### Supervisor logs (`logs_supervisor`)

Completeness: **partial**. Readable only through the host journal mount, bounded by incident-window limits; Supervisor-REST logs, info and stats are not reachable because Engineering holds hassio_role homeassistant.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_incident_logs` | incident_logs host_journal (source 'supervisor') | incident_logs_policy_allows_read; HOST_MATCHES / SUPERVISOR_IDENTIFIER | native | partial | Supervisor logs are read from the host journal mounted read-only via config journald: true, filtering SYSLOG_IDENTIFIER hassio_supervisor, through libsystemd ctypes. Source is reported unavailable with a reason if the mount is absent. Supervisor REST /supervisor/logs is NOT used (needs manager role). | `host_journal.py` `SUPERVISOR_IDENTIFIER = "hassio_supervisor"`<br>`host_journal.py` `MOUNT_POINTS =`<br>`config.yaml` `journald: true` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-068 | Supervisor REST logs/info/stats (/supervisor/logs, /supervisor/info, /supervisor/stats) | owner_decision | Requires raising hassio_role to manager (config.yaml) which also widens add-on, host and backup control surface; owner must decide, then add a read-only reader purpose with route allowlist. | - |
| RCG-069 | Supervisor version/health beyond the hassio baseline keys | feature_work | Only baseline keys (supervisor_version, healthy, supported ...) arrive via ha_get_system_health; any more needs a new projection. | - |

<a id="logs-addon"></a>
#### Add-on logs (`logs_addon`)

Completeness: **partial**. Own add-on via Supervisor API; others via host journal mount only; both bounded and sanitized.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_incident_logs` | incident_logs transport (addon:self) | READABLE_ROUTES addon:self | native | partial | Own add-on log via Supervisor /addons/self/logs (role homeassistant admits /addons/self/*). | `contracts.py` `READABLE_ROUTES =`<br>`config.yaml` `hassio_api: true` |
| `get_incident_logs` | incident_logs host_journal (addon:<slug>) | host journal app_/addon_ identifiers | native | partial | Other add-on logs only through the read-only host journal mount (container identifiers app_<slug>/addon_<slug>); slug validated; unavailable if journal not mounted. | `host_journal.py` `addon_`<br>`host_journal.py` `MOUNT_POINTS =` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-070 | Other add-ons' logs via Supervisor REST (/addons/<slug>/logs) | owner_decision | Needs manager role; owner decision as for Supervisor logs. | - |

<a id="logs-host"></a>
#### Host / OS logs (`logs_host`)

Completeness: **partial**. Allowlisted journal units only; arbitrary units and Supervisor host REST are not reachable.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_incident_logs` | incident_logs host_journal | HOST_MATCHES closed allowlist | native | partial | Closed identifier allowlist: host, host:kernel, host:usb, host:network, host:storage, host:os, read from the journal mount; calibration mode returns counts only. Supervisor /host/logs not used (manager role). | `host_journal.py` `HOST_MATCHES =`<br>`config.yaml` `journald: true` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-071 | Additional journal units / unit-name queries | feature_work | Extend HOST_MATCHES with reviewed units plus negative tests; open filters rejected today. | - |
| RCG-072 | Supervisor host info/stats/services (/host/*) | owner_decision | Needs manager role; owner decision. | - |

<a id="traces-automation"></a>
#### Automation traces (`traces_automation`)

Completeness: **partial**. Live traces are limited to what Core still retains; snapshots preserve only what was captured in time.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `list_automation_traces` | direct_ha_api | DIRECT_HA_READ_POLICIES bounded_automation_trace_list_read | native; core.automation_trace_read compiled-active (CORE_CAPABILITY_PROFILES); an automation entity_id adds core.basic_websocket_read (HAMCP-592 B5) | partial | WS trace/list domain automation, bounded. Returns an object (breaking, HAMCP-508 SI-5): `traces`, `returned`, `source_truncated` and `retention` (Core's stored ring, default 5 per ring; older runs are not listed). HAMCP-592 B5: `limit` (1-100), `offset` and `order` page it (`total_available`, `has_more`); an automation entity_id is resolved by one config/entity_registry/get_entries read. | `routing.py` `"list_automation_traces": ProviderCapability.AUTOMATION_TRACE,`<br>`compatibility.py` `async def list_automation_traces` |
| `get_automation_trace` | direct_ha_api | DIRECT_HA_READ_POLICIES bounded_automation_trace_read | native; core.automation_trace_read compiled-active; an automation entity_id adds core.basic_websocket_read (HAMCP-592 B5) | partial | WS trace/get domain automation for one run_id; bounded/sanitized. HAMCP-592 B5: the full view takes `sections` and `deduplicate`; an automation entity_id is resolved by one config/entity_registry/get_entries read. | `routing.py` `"get_automation_trace": ProviderCapability.AUTOMATION_TRACE,`<br>`compatibility.py` `async def get_automation_trace` |
| `ha_get_automation_traces` | upstream_read_gateway | adapter token ha-mcp-8.6.0-public-reads-v1 | upstream:ha_get_automation_traces 8.6.0 adapter public-reads-v1 | partial | Delegated trace read via reviewed adapter; Core requirement automation_trace_read. | `routes.py` `ha_get_automation_traces`<br>`upstream_reads_8_6.py` `def is_adapter` |
| `capture_automation_trace` | engineering trace_snapshots | automation-trace-snapshot-v1 | native; signed:core.automation_trace_read (compiled-active) | partial | Durable local snapshot of a trace (262144 B per snapshot, 500-snapshot 128 MiB store, 90-day retention, max 5 captures per call). | `trace_snapshots.py` `def capture_automation_trace`<br>`contracts.py` `MAX_SNAPSHOTS = 500` |
| `list_trace_snapshots` | engineering trace_snapshots | CORE_INDEPENDENT_STATIC_TOOLS (local state) | native | complete | Lists locally stored snapshots. | `trace_snapshots.py` `def list_trace_snapshots` |
| `get_trace_snapshot` | engineering trace_snapshots | CORE_INDEPENDENT_STATIC_TOOLS (local state) | native | complete | Reads one stored snapshot. | `trace_snapshots.py` `def get_trace_snapshot` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `set_automation_trace_watch` | state | Engineering-local watch (max 20 watches, 2,160 h, default 168 h, 30 s poll; renew, high/normal priority, lapsed records, optional failed_conditions capture) | native | Local watch state only; no HA write. | `trace_snapshots.py` `def set_automation_trace_watch`<br>`contracts.py` `MAX_WATCHES = 20` |
| `capture_automation_trace` | create | local snapshot store | native | Writes Engineering-local snapshot only; no HA write. | `trace_snapshots.py` `def capture_automation_trace` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-073 | Traces already rotated out by Core (default per-automation trace cap) | impossible_via_ha_api | Core trace storage is bounded; only pre-captured snapshots/watches preserve history. | - |

<a id="traces-script"></a>
#### Script traces (`traces_script`)

Completeness: **partial**. Implemented and compiled but not reachable by default: needs signed registry admission for the running Core; signed only for 2026.10.3.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `list_script_traces` | direct_ha_api | script_trace_list_read_v1 | signed:core.script_trace_read (state: dormant-until-signed; owner-signed seq 15 covers Core 2026.10.3 only) | partial | WS trace/list domain script. Refuses with pending_signed_registry_admission unless the running Core release is admitted in an owner-signed registry; registry use is default-off (ha_core_release_registry_enabled false) and installed acceptance is not claimed. | `script_traces.py` `async def list_script_traces`<br>`script_traces.py` `PENDING_ADMISSION_REASON =`<br>`routes.py` `SCRIPT_TRACE_PROFILE =` |
| `get_script_trace` | direct_ha_api | script_trace_read_v1 | signed:core.script_trace_read (state: dormant-until-signed; seq 15, Core 2026.10.3 only) | partial | WS trace/get domain script for one run. | `script_traces.py` `async def get_script_trace`<br>`script_traces.py` `PROFILE = SCRIPT_TRACE_PROFILE` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-074 | Script trace snapshots/watch (parity with automation capture) | feature_work | No capture_script_trace exists; new tool + store + profile reuse. | - |

### History, recorder and statistics

<a id="history"></a>
#### State history (recorder) (`history`)

Completeness: **partial**. Native window capped at 168 h; slice reader 7 days; recorder retention bounds everything. get_state_runs (HAMCP-547) reduces runs over up to 92 days in 24 reads, a lower bound when they run out.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_history` | direct_ha_api | bounded_entity_history_read | native; core.basic_rest_read compiled-active; source="statistics" also requires core.basic_websocket_read (static_tool_requirements, HAMCP-592) | partial | REST /history/period; hours<=168; minimal flag; bounded entities and size. HAMCP-592 A2: entity_ids (1-8), start_time/end_time (at most 168 hours), significant_changes_only, limit/offset per entity, order and fields return the structured reply (entities with states and paging; Core's UTC times with a local copy; metadata.home_assistant_timezone, null when the zone cannot be read). source="statistics" reads the recorder's long-term statistics through the get_statistics reader, refused before any read while the statistics policy does not admit it, 1-8 ids, at most 168 hours and 10,000 planned rows. A row too large for any page is skipped and its offset named in the entity's omitted_offsets. | `routing.py` `"get_history": ProviderCapability.HISTORY_READ,`<br>`compatibility.py` `async def get_history`<br>`routes.py` `elif (tool_name == "get_history" and isinstance(arguments, dict)` |
| `get_history_slices` | direct_ha_api | history_slices_read_v1 | native; core.basic_rest_read compiled-active (NativeHistoryReader, core-rest-history-period-v1) | partial | REST /history/period per 6 h slice; single entity, up to 7 days, limit 1..100, max 12 Core reads for new slices plus up to 40 verification reads on a continued page (52 per page); on each page until slice 0 is checked the 12 include one read of the window-start state and at most one slice-0 re-read (HAMCP-565); 1 MiB body, one attempt, bounded read slots, cursor TTL 3600 s. | `contracts.py` `UPSTREAM_TOOL`<br>`contracts.py` `REVIEWED_VERSIONS`<br>`native.py` `async def _fetch` |
| `ha_get_history` | upstream_read_gateway | adapter token ha-mcp-8.6.0-public-reads-v1 | upstream:ha_get_history 8.6.0 adapter public-reads-v1 | partial | Delegated history; arguments pass through unchanged (source history\|statistics). | `upstream_reads_8_6.py` `def read_arguments`<br>`routes.py` `ha_get_history` |
| `get_state_runs` | direct_ha_api | state_runs_read_v1 | native; core.basic_rest_read and core.basic_websocket_read compiled-active (NativeHistoryReader.read_slice, core-rest-history-period-v1) | partial | HAMCP-547: source=history (default). The longest runs of one entity in up to 8 states, or below or above a threshold, reduced on the server; states never returned, only times and durations. The unchanged HAMCP-511 REST /history/period request through NativeHistoryReader.read_slice (uncached): 7-day slices that halve only on the bare single-read refusal (an oversize body, a disconnect, a redirect or a Unicode error) down to 1 hour; the first slice is requested from 1 ms before the window start, after one read of the state at the window start itself ([start, start + 1 us)), read once more from 1 microsecond earlier only when the two disagree (HAMCP-576, 2.4.2-beta.18), and a later slice starts at least 1 ms before its lower bound, earlier by 1 microsecond per previous-slice row at that instant; at most 92 days and 24 Core reads a call. A scan that runs out of reads returns a lower bound (read_budget), with no continuation token. HistorySliceService is never entered, so get_history_slices keeps its own caps. History shapes rest on the synthetic recorder of tests/history_slices_sim.py, not a Core capture. Read slots shared with get_statistics. | `routing.py` `"get_state_runs": ProviderCapability`<br>`routes.py` `"get_state_runs": ("core.basic_rest_read"`<br>`contracts.py` `MAX_READS = 24`<br>`service.py` `async def read(request`<br>`native.py` `async def read_slice` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-075 | History older than recorder purge_keep_days | impossible_via_ha_api | Recorder retention governs; only long-term statistics survive (readable through get_statistics, HAMCP-547). | - |
| RCG-076 | Windows longer than 7 days and attribute-level history via slices | feature_work | Extend history_slices contracts and review ha_get_history args. | - |

<a id="logbook"></a>
#### Logbook (`logbook`)

Completeness: **partial**. Bounded window and record count.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_logbook` | direct_ha_api | bounded_logbook_read | native; core.basic_rest_read compiled-active | partial | REST /logbook via LogbookReader; 1 MiB, 10000 records, 168 h, 30 s caps. HAMCP-294: optional explicit start_time/end_time window, entity_ids (1-10) or name (resolved to 0-10 IDs from GET /states, then the one logbook GET without an entity filter keeps rows for those IDs or whose own name matches, HAMCP-577); truncated windowed results name a continuation window. | `routing.py` `"get_logbook": ProviderCapability.LOGBOOK_READ,`<br>`logbook.py` `class LogbookReader`<br>`logbook.py` `MAX_RECORDS =` |
| `get_automation_run_counts` | direct_ha_api | automation_run_counts_read_v1 | native; core.basic_rest_read compiled-active | partial | HAMCP-476: runs (automation_triggered rows) per automation from REST /logbook, 1-10 automation IDs per GET, bisected when a body exceeds a logbook limit; 8 GETs/60 s for 1-10 named automations, or all mode (one GET /states, at most 200 automations, ranked by runs) with 32 GETs/120 s; spent budgets or unsplittable windows return partial with the uncovered automations and intervals. | `routing.py` `"get_automation_run_counts": ProviderCapability`<br>`service.py` `async def count_runs`<br>`contracts.py` `ALL_MAX_GETS = ` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-077 | Logbook beyond 168 h or 10000 records | feature_work | Raise caps with review; HAMCP-294 adds a caller-driven continuation window, not automatic pagination; recorder retention still applies. | - |

<a id="recorder-settings"></a>
#### Recorder settings (`recorder_settings`)

Completeness: **partial**. Settings and per-entity options readable; DB size, purge status and engine health not read (unverified).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_recorder_settings` | direct_ha_api + upstream_read_gateway yaml reader | recorder_settings_read_v1; YAML_READER_PURPOSES recorder_settings [yaml_reader:recorder_settings, gateway_reader:yaml_config_reader] | native + upstream:ha_config_get_yaml adapter; core.basic_rest_read and core.basic_websocket_read compiled-active | partial | recorder/info, recorder/entity_options/get (max 50 entities) and configuration.yaml recorder section via fixed-path YAML purpose; db_url withheld. Entity filter port pinned to Core 2026.10.1. | `recorder_settings.py` `def get_recorder_settings`<br>`contracts.py` `INFO_COMMAND`<br>`upstream_read_gateway.py` `"recorder_settings": (YAML_CONFIG_PATHS`<br>`entity_filter.py` `CORE_PIN` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-078 | Recorder DB size / purge state / engine health | feature_work | New bounded reader + Core profile; not verified to be exposed by any command today. | - |

<a id="statistics-long-term"></a>
#### Long-term statistics (`statistics_long_term`)

Completeness: **partial**. Native bounded reader get_statistics (HAMCP-547): metadata, rows and the id inventory through three fixed recorder WebSocket reads; validate_statistics, energy-grade periods and statistics writes have no path. get_history source="statistics" (HAMCP-592 A2) serves the delegated ha_get_history statistics shape through the same reader; the delegated pass-through stays until its retirement decision.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_statistics` | direct_ha_api | statistics_read_v1 | native; core.basic_websocket_read compiled-active | partial | HAMCP-547: Engineering-native read under the request's Core lease. Only recorder/get_statistics_metadata, recorder/statistics_during_period (one statistic id per command) and recorder/list_statistic_ids are sent, each one attempt with a 1 MiB reply bound and no fallback. 1-8 ids, periods 5minute/hour/day/week/month/year, types mean/min/max/sum/state/change; at most 10,000 planned rows per call (a longer window is refused with the ceiling) and pages of at most 1,000 rows with a set-bound cursor. Without ids, the paged statistic id inventory; an id outside the tool's id grammar is counted, never shown. Missing ids, types or rows make the result partial with reasons. Shares the history slices read-slot constants through its own slots. | `routing.py` `"get_statistics": ProviderCapability`<br>`routes.py` `"get_statistics": ("core.basic_websocket_read"`<br>`contracts.py` `COMMANDS = (METADATA_COMMAND`<br>`service.py` `async def read(` |
| `ha_get_history` | upstream_read_gateway | adapter token ha-mcp-8.6.0-public-reads-v1 (source=statistics) | upstream:ha_get_history 8.6.0 adapter public-reads-v1 | partial | Delegated pass-through, left unchanged by HAMCP-547: source enum includes 'statistics' (needs state_class). Arguments pass through unchanged; no statistics-specific projection or response-shape review exists (unreviewed). | `upstream_reads_8_6.py` `def read_arguments`<br>`upstream_reads_8_6.py` `'enum': ['history', 'statistics']` |
| `get_state_runs` | direct_ha_api | state_runs_read_v1 | native; core.basic_rest_read and core.basic_websocket_read compiled-active | partial | HAMCP-547: source=statistics. Runs below or above a threshold over hourly long-term statistics (max, min, mean or change; below defaults to max, above to min) through the get_statistics reader at period hour: up to 416 days, at most 4 row commands plus one metadata read. Absent or null hours are gaps (missing_rows); a window with no hour start is partial (no_hour_in_window) and reads no rows. The reader's Core 2026.11.3 captures (tests/fixtures/hamcp547) are replayed by the get_statistics tests; the get_state_runs tests use its synthetic recorder. | `routing.py` `"get_state_runs": ProviderCapability`<br>`routes.py` `"get_state_runs": ("core.basic_rest_read"`<br>`contracts.py` `MAX_READS = 24`<br>`service.py` `async def read(request` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-079 | validate_statistics and energy-grade periods (get_statistics, HAMCP-547, covers metadata, statistics_during_period rows and list_statistic_ids) | feature_work | New purpose-bound reads for recorder/validate_statistics and energy periods, caps and tests. | - |
| RCG-080 | Reviewed output shape for ha_get_history source=statistics | upstream_admission | Review/projection of the upstream statistics response in the adapter. | - |

<a id="energy-prefs"></a>
#### Energy dashboard preferences (`energy_prefs`)

Completeness: **unavailable**. No client path.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| none | - | - | - | unavailable | - | - |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-081 | Energy prefs read (sources, grid, solar, devices) | new_reader_purpose | Purpose-bound reader for energy/get_prefs with Core profile, or adapter for ha_manage_energy_prefs. | - |

### Supervisor and system

<a id="addons"></a>
#### Add-ons (`addons`)

Completeness: **partial**. Inventory readable; only restart is writable and only on admitted upstream versions (deployed upstream version unknown from source).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_get_app` | upstream_read_gateway | adapter token ha-mcp-8.6.0-platform-apps-v1 | upstream:ha_get_app 8.6.0 adapter platform-apps-v1 | partial | Installed-app inventory (slug, name, version, state, installed, update_available, repository, description), cap 100. Renamed from ha_get_addon at 8.4.1. | `upstream_platform_reads.py` `APP = "ha_get_app"`<br>`routes.py` `ha_get_app` |
| `internal:supervisor_self` | supervisor /addons/self/info | SupervisorSelfAddonIdentityResolver | native | partial | Own add-on identity only; used to refuse self-restart. | `supervisor_self.py` `class SupervisorSelfAddonIdentityResolver` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_addon_restart_plan` | restart | governed plan, exact-hash external approval | upstream:ha_get_app+ha_manage_app (9.2.0), lifecycle disposition admitted for ha-mcp 9.2.0; 7.14.1-9.1.2 are retired rows that refuse as unknown versions | Restart only; self-restart refused; tool names come from each admitted release's reviewed contract row (HAMCP-401), never from the upstream renamed-tool redirect. | `governance.py` `create_addon_restart_plan":`<br>`operational_lifecycle.py` `ADDON_ACTION_TOOL =`<br>`operational_lifecycle.py` `self_addon_identity_resolver:` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-082 | Add-on restart on ha-mcp releases before 9.2.0: lifecycle was held there (tool renamed to ha_manage_app), and HAMCP-437 I2a retired those registry rows, so they refuse as unknown versions. 9.2.0 lifecycle is admitted with ha_manage_app and ha_get_app (HAMCP-401). | upstream_admission | Review the 8.x ha_manage_app surface and admit the lifecycle disposition per release; tool names are selected per admitted release. | HAMCP-401 |
| RCG-083 | Add-on options/config reads | owner_decision | Options may carry secrets; owner decision plus redaction review. | - |
| RCG-084 | Add-on start/stop/update/options writes | owner_decision | New write surface = security architecture change; explicit scope. | - |

<a id="backups"></a>
#### Backups (`backups`)

Completeness: **partial**. Inventory readable; create only on admitted upstream versions; deployed upstream version unknown from source.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_backup_inventory` | direct_ha_api | backup_inventory_read_v1 | native; core.basic_websocket_read compiled-active | partial | WS backup/info and backup/config/info; default 25, max 50, 500 records; encryption key never returned. | `backup_inventory.py` `def get_backup_inventory`<br>`contracts.py` `CONFIG_COMMAND =` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_backup_plan` | create | governed plan, exact-hash approval | upstream:ha_manage_backup via upstream_operational_backup; disposition held on 9.2.0; 7.14.1-9.1.2 are retired rows that refuse as unknown versions | Create full backup only; fixed args scope snapshot/action create; restore and delete disallowed. | `governance.py` `create_backup_plan":`<br>`operational_backup.py` `REQUIRED_TOOL =`<br>`operational_backup.py` `restore_allowed` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-085 | Backup creation at ha-mcp 8.2.0+ (held) | upstream_admission | Review 8.x ha_manage_backup contract and admit backup disposition. | - |
| RCG-086 | Restore/delete/download | owner_decision | Explicitly disabled; would be new destructive surface. | - |

<a id="system-health"></a>
#### System health (`system_health`)

Completeness: **partial**. Curated subset only. Native system health (get_system_health, HAMCP-591): the homeassistant, hassio and cloud values ha_get_system_health returns, read directly from Core (direct_ha_api) through one bounded system_health/info subscription; ha_get_system_health stays (decision B8).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_get_system_health` | upstream_read_gateway | adapter token ha-mcp-8.6.0-platform-health-v1 | upstream:ha_get_system_health 8.6.0 platform-health-v1 | partial | Projected sections with caps; excluded keys diagnostics/config_check/zha_network_full; baseline keys for homeassistant, hassio, cloud. | `upstream_platform_reads.py` `_EXCLUDED_KEYS =`<br>`routes.py` `ha_get_system_health` |
| `get_system_health` | direct_ha_api | system_health_read_v1 | native; core.basic_websocket_read compiled-active | partial | HAMCP-591 PR 5: Engineering-native system health from one system_health/info subscription (search.core_contracts system_health) under the request's Core lease, bounded in the WebSocket client (clients/websocket.py read_system_health: 10 s, 256 frames, 256 KiB per frame, 1 MiB in all, one command, no unsubscribe, the connection closed on every exit; decision B4). Returns ha_get_system_health's platform shape: the SYSTEM_HEALTH_KEYS values of homeassistant, hassio and cloud, typed values reduced to pending, failed or ok, each domain's status and the other domains' names (first 64). No URL, date, error text, manage_url or other domain's info is returned. Partial with reasons when the stream is unfinished, a value is pending, a domain failed or a field drifts. Like ha_get_system_health, the read starts Core's cloud and version server reachability checks (open world, disclosed). No write is reachable. The delegated ha_get_system_health stays (decision B8). | `routing.py` `"get_system_health": ProviderCapability`<br>`routes.py` `"get_system_health": ("core.basic_websocket_read"`<br>`websocket.py` `async def read_system_health(` |
| `get_server_health` | direct_ha_api | CONDITIONAL_CORE_STATIC_TOOLS | native | partial | GET /config probe plus Engineering health. | `compatibility.py` `async def get_server_health` |
| `server_info` | engineering | CONDITIONAL_CORE_STATIC_TOOLS | native | partial | Engineering info; probes HA only when check_ha=True. | `compatibility.py` `async def server_info` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-087 | Raw system_health payload and diagnostics | owner_decision | Deliberately excluded; owner decides. | - |

<a id="security-metadata"></a>
#### Security posture metadata (`security_metadata`)

Completeness: **partial**. Users, connection-user MFA flags, HTTP boundary, URLs, assistant expose-new defaults, pipelines/agents and panel listing are read; per-user MFA enrolment, session/token policy, complete effective exposure, agent tool scope, satellite authority, device acting user and complete add-on options are not provided by any reviewed source and are reported as not_provided.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `get_security_metadata` | direct_ha_api | security_metadata_read_v1 | signed:core.security_metadata_read (state: dormant-until-signed; signed in registry seq 19 for Core 2026.11.0 and 2026.11.3 only; deployed registry state unknown) | partial | Ten fixed read-only WebSocket commands on Core 2026.11.0 (auth/current_user, config/auth/list, http/config, get_config, homeassistant/expose_new_entities/get x3, assist_pipeline/pipeline/list, conversation/agent/list, get_panels); constant payloads, no token, session or MFA mutation command is ever sent. Fields the source does not provide are not_provided, never inferred. Sanitized, bounded, section-attributed. | `security_metadata.py` `async def get_security_metadata`<br>`security_metadata.py` `PROFILE = SECURITY_METADATA_PROFILE` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-094 | Per-user MFA enrolment, session/token policy, effective exposure, agent tool scope, satellite and device acting-user authority | impossible_via_ha_api | No reviewed Core 2026.11.0 read returns these; each is reported as not_provided (HAMCP-134 design section 4.8) and needs a new upstream API before it can be read. | HAMCP-134 |

<a id="repairs"></a>
#### Repairs (`repairs`)

Completeness: **partial**. Only through the health section; capped; no fix/ignore action.

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_get_system_health` | upstream_read_gateway | platform-health-v1 section repairs | upstream:ha_get_system_health 8.6.0 platform-health-v1 | partial | sections=['repairs'] only; cap 50; fields domain, issue_domain, issue_id, severity, is_fixable, translation_key, breaks_in_ha_version, created, ignored, dismissed_version; include_dismissed_repairs requires the section. | `upstream_platform_reads.py` `_REPAIR_ISSUE =`<br>`upstream_platform_reads.py` `SECTIONS =` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-088 | Repair issue descriptions, learn-more URLs and fix flows | feature_work | Extend projection; fix/ignore would be a write surface (owner_decision). | - |

<a id="updates"></a>
#### Updates (`updates`)

Completeness: **partial**. No update-integration reader: ha_manage_updates unreachable (mixed_or_requires_wrapper, no adapter); update.* entity states only via generic state reads (not verified here).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `ha_get_app` | upstream_read_gateway | platform-apps-v1 | upstream:ha_get_app 8.6.0 platform-apps-v1 | partial | update_available per add-on only. | `upstream_platform_reads.py` `_APP =` |

Write paths: none.

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-089 | Core/OS/Supervisor/integration update inventory and release notes | upstream_admission | Adapter for ha_manage_updates read action or native update/info reader. | - |
| RCG-090 | Installing updates | owner_decision | Write surface; not present. | - |

<a id="home-assistant-restart-reload"></a>
#### Home Assistant restart and reload (`home_assistant_restart_reload`)

Completeness: **partial**. Planned restarts/reloads only on admitted upstream; legacy reload_domain/call_service deprecated and routed to ORDINARY_SERVICE_EXECUTION (not fully verified).

| Read path | Provider | Purpose binding | Admission | Completeness | Detail | Code |
|---|---|---|---|---|---|---|
| `check_config` | direct_ha_api | bounded configuration check | native; configuration_validation profile | complete | Validates configuration without applying. | `routing.py` `"check_config": ProviderCapability.CONFIG_VALIDATION,`<br>`compatibility.py` `async def check_config` |

| Write path | Operations | Policy | Admission | Detail | Code |
|---|---|---|---|---|---|
| `create_home_assistant_restart_plan` | restart | governed plan, exact-hash approval | upstream:ha_restart via lifecycle; admitted 7.14.1-8.1.1 and 9.2.0, held 8.2.0-9.1.2 | Requires check_config pass; ha_restart physical_or_high_risk_action with no adapter at 8.6.0. | `governance.py` `create_home_assistant_restart_plan":`<br>`operational_lifecycle.py` `HA_RESTART_TOOL =` |
| `create_reload_plan` | reload | governed plan; RELOAD_TARGETS automation, script, input_boolean, input_number | upstream:ha_reload_core; same disposition as above | Four domains only. | `governance.py` `create_reload_plan":`<br>`operational_lifecycle.py` `RELOAD_TARGETS =` |

| Gap | Missing | Requirement type | Requirement to close | Register |
|---|---|---|---|---|
| RCG-091 | Restart/reload at ha-mcp 8.2.0+ (lifecycle held) | upstream_admission | Review and admit lifecycle disposition for current ha-mcp. | - |
| RCG-092 | Other reload domains | feature_work | Extend RELOAD_TARGETS with negative tests. | - |

### Tools that read no Home Assistant data source directly

| Tool | Why | Code |
|---|---|---|
| `server_info` | HA probe only if check_ha=True | `compatibility.py` `async def server_info` |
| `list_capabilities` | Static catalog | `compatibility.py` `async def list_capabilities` |
| `get_audit_log` | Local audit store | `compatibility.py` `async def get_audit_log` |
| `get_change_plan` | Local plan store | `governance.py` `def get_change_plan` |
| `list_change_plans` | Local plan store | `governance.py` `def list_change_plans` |
| `get_execution_task` | Local task store | `governance.py` `def get_execution_task` |
| `inspect_governance_record` | Local plan and task stores | `governance.py` `def inspect_governance_record` |
| `list_execution_tasks` | Local task store | `governance.py` `def list_execution_tasks` |
| `compare_automation_baselines` | Compares stored baselines | `audit_baseline.py` `compare_automation_baselines.` |
| `list_trace_snapshots` | Local snapshots | `trace_snapshots.py` `def list_trace_snapshots` |
| `get_trace_snapshot` | Local snapshots | `trace_snapshots.py` `def get_trace_snapshot` |
| `run_held_read_canary` | Exercises held upstream reads (ha_get_operation_status held_for_canary at 8.6.0) | `canary.py` `def run_held_read_canary` |
| `entity_dependency_analysis` | Compose-only analysis | `analysis.py` `entity_dependency_analysis(` |
| `automation_reliability_analysis` | Compose-only analysis | `analysis.py` `automation_reliability_analysis(` |
| `automation_reliability_batch_analysis` | Compose-only analysis | `analysis.py` `automation_reliability_batch_analysis(` |
| `change_impact_analysis` | Compose-only analysis | `analysis.py` `change_impact_analysis(` |
| `configuration_integrity_analysis` | Compose-only analysis | `analysis.py` `configuration_integrity_analysis(` |
| `incident_correlation` | Compose-only analysis | `analysis.py` `incident_correlation(` |
| `handoff_generation` | Compose-only analysis | `analysis.py` `handoff_generation(` |
| `cancel_execution_task` | Local task cancel; no HA write. | `governance.py` `cancel_execution_task":` |
| `approve_change_plan` | Governance: records an external approval request for an existing plan; reads only Engineering plan state. | `governance.py` `async def approve_change_plan(` |
| `rollback_change` | Governance: replays a plan's own captured rollback through that plan's write path, or plans the separately approved delete of objects that plan created; no source of its own. | `governance.py` `async def rollback_change(` |
| `reverify_configuration_task` | Verification: re-reads a retained configuration task through the readers of the source it changed; writes Engineering evidence only. | `governance.py` `async def reverify_configuration_task(` |
| `call_service` | Deprecated; provider_unavailable, fails closed (no direct write, no fallback). | `capabilities.py` `"tool": "call_service", "category": "execution", "status": "deprecated"` |
| `reload_domain` | Deprecated; provider_unavailable, fails closed. Governed reloads use create_reload_plan. | `capabilities.py` `"tool": "reload_domain", "category": "execution", "status": "deprecated"` |
| `ha_get_skill_guide` | Delegated ha-mcp read of bundled best-practice guides; static upstream content, no Home Assistant data. | `upstream_tool_policy_9_2_0.json` `"exposed_name":"ha_get_skill_guide"` |

### Compiled Core profile index

| Core profile | Probe profile | Used by | Note |
|---|---|---|---|
| `core.automation_baseline_metadata_read` | no | automations | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.automation_configuration_read` | yes | automations | Probe profile: compiled into the startup Core probe. |
| `core.automation_trace_read` | yes | traces_automation | Probe profile: compiled into the startup Core probe. |
| `core.basic_rest_read` | yes | groups, yaml_templates, packages_and_yaml_files, secrets, dashboards_content, yaml_dashboards, config_entries_and_integrations, zones_todo_calendar, history, logbook, recorder_settings | Probe profile: compiled into the startup Core probe. |
| `core.basic_websocket_read` | yes | automations, scripts, scenes, groups, blueprints, yaml_templates, packages_and_yaml_files, secrets, helpers_input_boolean_number, helpers_input_select, helpers_storage_other, helpers_options_supported, helpers_options_other, helpers_not_modelled, yaml_dashboards, config_entries_and_integrations, zones_todo_calendar, recorder_settings, backups | Probe profile: compiled into the startup Core probe. |
| `core.config_entry_helper_options_operation` | no | yaml_templates, helpers_options_supported | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.configuration_delete_operation` | no | automations, scripts, scenes, helpers_input_boolean_number, helpers_input_select, helpers_storage_other | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.configuration_validation` | yes | blueprints | Probe profile: compiled into the startup Core probe. |
| `core.created_helper_delete_operation` | no | helpers_input_boolean_number | Runtime-only (HAMCP-298): delete of an Engineering-created input_boolean/input_number helper as the rollback of its governed create; signed in registry sequence 19 for Core 2026.11.0 and 2026.11.3 only. |
| `core.dashboard_configuration_read` | yes | dashboards_content, dashboard_metadata, dashboard_resources | Probe profile: compiled into the startup Core probe. |
| `core.dashboard_metadata_operation` | no | dashboard_metadata | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.delegated_device_effective_area` | yes | entity_registry, device_registry, entity_states | Probe profile: compiled into the startup Core probe. |
| `core.dependency_helper_planning` | yes | automations, scripts, groups | Probe profile: compiled into the startup Core probe. |
| `core.device_configuration_entity_operation` | no | entity_states | Runtime-only and signed-only: needs signed Core registry admission for Core 2026.11.0 or 2026.11.3, which registry sequence 19 signs; no legacy Core path exists. |
| `core.direct_device_registry_read` | yes | device_registry | Probe profile: compiled into the startup Core probe. |
| `core.direct_entity_state_read` | yes | entity_states | Probe profile: compiled into the startup Core probe. |
| `core.entity_assistant_exposure_operation` | no | entity_registry | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.entity_registry_availability_operation` | no | entity_registry | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.entity_registry_metadata_operation` | no | entity_registry, category_registry | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.f3_mutation_verification` | yes | automations, scripts, scenes, groups | Probe profile: compiled into the startup Core probe. |
| `core.governance_observability` | yes | engineering_internal | Probe profile for Engineering's own governance and health observability; reads no Home Assistant data source. |
| `core.governed_configuration_operation` | yes | automations, scripts, scenes, groups, helpers_input_boolean_number, helpers_input_select, helpers_storage_other, helpers_options_supported, helpers_options_other | Probe profile: compiled into the startup Core probe. |
| `core.integration_inspection_metadata_read` | no | config_entries_and_integrations | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.label_registry_operation` | no | label_registry | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.marketplace_read` | no | config_entries_and_integrations | Runtime-only: needs signed Core registry admission for the observed Core release; registry sequence 19 signs it for Core 2026.11.0 and 2026.11.3 only. |
| `core.non_device_registry_read` | yes | dashboards_content, entity_registry, area_registry, floor_registry, label_registry, category_registry, config_entries_and_integrations | Probe profile: compiled into the startup Core probe. |
| `core.scene_configuration_operation` | no | automations, scripts, scenes | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.scene_create_delete_operation` | no | scenes | Runtime-only (HAMCP-329): scene create and the scene DELETE of a governed scene-create rollback; signed in registry sequence 19 for Core 2026.11.0 and 2026.11.3 only. |
| `core.script_trace_read` | no | traces_script | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.security_metadata_read` | no | security_metadata | Runtime-only and signed-only (HAMCP-134 security metadata read): needs signed Core registry admission for 2026.11.0 or 2026.11.3, which registry sequence 19 signs. |
| `core.state_service_discovery` | yes | services_catalog | Probe profile: compiled into the startup Core probe. |
| `core.storage_collection_helper_configuration_operation` | no | helpers_input_select, helpers_storage_other | Runtime-only: needs signed Core registry admission for the observed Core release; signed in registry sequence 20 for Core 2026.11.3 only (HAMCP-549). HAMCP-346 settings updates of counter, input_button, input_datetime, input_select, input_text and timer, planned through create_configuration_plan. |
| `core.template_semantics` | yes | yaml_templates, entity_states | Probe profile: compiled into the startup Core probe. |
| `core.thread_matter_topology_read` | no | config_entries_and_integrations, device_registry | Runtime-only: needs signed Core registry admission for the observed Core release; registry sequence 19 signs it for Core 2026.11.0 and 2026.11.3 only. HAMCP-231 Thread dataset and Matter topology read, served by the static get_thread_matter_topology route. |
| `core.typed_fan_operation` | no | entity_states | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.typed_helper_operation` | yes | helpers_input_boolean_number | Probe profile: compiled into the startup Core probe. |
| `core.typed_helper_value_operation` | no | entity_states | Runtime-only and signed-only: needs signed Core registry admission for the observed Core release; registry sequence 19 names it for Core 2026.11.0 and 2026.11.3 only, and no legacy Core path exists. |
| `core.typed_input_select_option_operation` | no | helpers_input_select | Runtime-only: needs signed Core registry admission for the observed Core release. |
| `core.typed_power_operation` | no | entity_states | Runtime-only: needs signed Core registry admission for the observed Core release. |

### Reader purpose index

| Reader | Used by | Note |
|---|---|---|
| `gateway_reader:script_dependency_reader` | scripts | Backs dependency analysis of stored scripts (ha_config_get_script). |
| `gateway_reader:search_subcall_reader` | helpers_options_supported, helpers_options_other | HAMCP-501: fixed ha_search flow-helper sub-call pages on the internal-only 9.2.0 Row 25 route, read only by native ha_search (W6). HAMCP-537 removed the automation, script and scene pages (those are native); HAMCP-447 made dashboards native. |
| `gateway_reader:yaml_config_reader` | packages_and_yaml_files, helpers_options_supported, helpers_options_other, config_entries_and_integrations, recorder_settings, yaml_templates, scripts | Wraps ha_config_get_yaml for one YAML_READER_PURPOSES purpose; admitted on ha-mcp 8.4.3 and 8.5.0, held on 8.6.0. |
| `yaml_reader:configuration_definitions` | helpers_options_supported, helpers_options_other, config_entries_and_integrations | Allowlisted configuration.yaml paths read for get_configuration_definitions. |
| `yaml_reader:dependency_index` | yaml_templates, scripts | Fixed configuration.yaml template, script and package paths read for the dependency index (HAMCP-264). |
| `yaml_reader:recorder_settings` | packages_and_yaml_files, recorder_settings | configuration.yaml recorder key for get_recorder_settings. |

### Recorded inventory fingerprints

| Inventory | Items | Fingerprint |
|---|---|---|
| tool_catalog | 205 | `f6a5023359e3dbb5` |
| reader_purposes | 6 | `227ac2c142a77006` |
| core_profiles | 39 | `95353227bea8d70e` |
| provider_registry | 267 | `43fe5383e7d2a44d` |

<!-- END GENERATED -->
