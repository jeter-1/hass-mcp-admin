# Engineering 2.4.2-beta.21 release notes

**Status: released and accepted with notes (D30, 2026-12-13).** Engineering
2.4.2-beta.21 is the 2.17.0 build. It builds on 2.4.2-beta.20 (the 2.16.0
build, HAMCP-637, #691). Its content landed through item pull requests
#694-#722 into the `release/2.17.0` integration branch, except #713 (B11,
moved to 2.18) and #698, which merged to `main` and reached the branch
through the main-sync pull request #707. Release pull request #724 merged it
to `main` as 0b8dd9a4 on 2026-12-13. It is published as tag `v2.4.2-beta.21`
(a prerelease) and image
`sha256:6c5cd7d4d06d65dd79df3a00ec67313d692c74fb25cb068d6b525cb604d4c1a1`.
Josh installed it on Core 2026.12.2 and accepted it with notes (D30); the
notes include slow `handoff_generation` on a large house (HAMCP-736, a
2.17.1 hotfix; see Known limitations).

Acceptance: [`V2_4_2_BETA21_ACCEPTANCE.md`](V2_4_2_BETA21_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

Every planned item has landed except B11, the config-entry diagnostics read
(#713, HAMCP-711), which moved to 2.18 under D26 (see Owner decisions). The
repository tracker for this build is HAMCP-709; the version declaration is
HAMCP-716 (#699, owner decision D17). The release notes and acceptance are
HAMCP-699. Release pull request #724 merged `release/2.17.0` (head d232173d)
to `main` as 0b8dd9a44327a45e8456df902b5f94560d98a103. The tag
`v2.4.2-beta.21` points at that commit.

This release does not remove ha-mcp. ha-mcp 9.2.0 stays installed and three
delegated reads stay behind the Engineering endpoint until 2.18 (see
"Delegated reads that stay until 2.18"). Add-on management, radio health and
the ha-mcp uninstall are 2.18 work (2.16 decision D89, carried forward).
ha-mcp 9.4.0 and the `ha_mcp_tools` component stay held.

## Before you upgrade

- **Tool catalog.** 118 tools (see Tool catalog). 14 delegated reads are
  retired and `run_held_read_canary` is removed. Refresh the connector in the
  client after upgrading. A client that calls a retired read by name gets an
  unknown-tool error and must call the native twin instead (the table under
  "Retired delegated reads").
- **Changed counts and fields.**
  - **Breaking:** the dependency dashboard `failed_item_count` now counts
    dashboards (listed dashboards left unread, plus the list when it was not
    read), not component gaps. Component gaps still mark the row partial and
    stay itemized in the warnings. On the reporting house the 2.16 value of
    498 mixed both (#697).
  - `ha_search` replies no longer carry `untrusted_upstream_content`, and
    `data_providers` lists only the providers the call reached (#700).
  - `render_template` no longer requires `template`: give it `template` or
    `condition` (#714).
- **New reply schema and trust-profile ids.** `helper-list-v2` (#710),
  `scene-config-v2` (#711), `assistant-exposure-v2` and
  `assistant-exposure-list-v2` with `-v2` trust profiles (#712),
  `config-entry-list-v2` (#718). Trust profiles
  `calendar-event-list-read-v2`, `todo-item-list-read-v2` and
  `todo-list-read-v3`; their schema ids stay v1 (#701, D14).
- **Admin token.**
  - Legacy (YAML) assistant exposure needs an admin token. Without one, both
    exposure tools return the registry exposure, partial with
    `legacy_exposure_admin_required` (#712).
  - The `render_template` `condition` test is admin-only
    (`condition_test_admin_required`; #714).
  - A YAML scene is readable with a non-admin token; a UI scene still needs an
    admin token (#711).
- **`get_blueprint` needs `configuration.yaml` at the mount root.** It
  refuses a file over 4 MiB, a deny-floor or `secrets` path, and a non-UTF-8
  file (`not_utf8`; beta.20 gave an internal error) (#719).
- **Plans made on beta.20.** Config-entry reload apply (for every entry with
  a ULID id) and backup create apply failed on beta.20; both are fixed (#703,
  #708). Stored plans are not migrated. Whether an un-dispatched beta.20 plan
  of either kind applies on beta.21 was not tested: plan it again after
  upgrading.
- **New Core reads.** `repairs/list_issues` (read-only, not admin-only;
  #705). The exposure tools now also need the REST state read and the device
  registry read profiles (#712). The `render_template` `condition` test uses
  the new capability profile `core.template_condition`, admitted by
  capability checks, not a signed pin (#714; ADR-025).

## Items

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-698 | Core 2026.12.2 CI binding: current 2026.12.2, rollback 2026.12.1 | landed (#695) |
| HAMCP-716 | Version declaration 2.4.2-beta.21 | landed (#699) |
| HAMCP-701 | Release readiness judges the Core evidence fixture at the Core the workflow runs | landed (#696, in train #715) |
| HAMCP-723 | Sync of #698's unit-test shard plan from `main` (HAMCP-702, D15) | landed (#707) |
| HAMCP-704 | Integrity, handoff and reliability pages sized to the reply ceiling | landed (#694, #702) |
| HAMCP-703 | Startup dependency build reads dashboards as `dependency_index` | landed (#697) |
| HAMCP-712 | Config-entry reload lock key lower-cased (ULID entries) | landed (#703) |
| HAMCP-713 | Backup create reads inside the pre-dispatch read window | landed (#708) |
| HAMCP-707 | Refusal, bound and description fixes | landed (#704) |
| HAMCP-700 | `ha_search` provider disclosure | landed (#700, in train #715) |
| HAMCP-706 | Core log colour codes stripped; disclosure review | landed (#706, in train #715) |
| HAMCP-676 | `list_helpers`: people, config-flow and YAML helpers | landed (#710) |
| HAMCP-677 | `list_devices`: `ieee_address` and `node_id` | landed (#709, in train #715) |
| HAMCP-678, HAMCP-679 | Calendar and to-do `uid` and event fields | landed (#701) |
| HAMCP-680 | `get_automation_config`: whole registry entry and validation issues | landed (#705, in train #715) |
| HAMCP-681 | `get_scene_config`: YAML scenes and `config_hash` | landed (#711, in train #715) |
| HAMCP-683 | Assistant exposure: legacy exposure and enrichment | landed (#712) |
| HAMCP-710 | `render_template` arguments and condition test | landed (#714, in train #715) |
| HAMCP-685, HAMCP-669 | `list_config_entries` `query` and `include_options` | landed (#718, in train #721) |
| HAMCP-686 | `list_blueprints include_used_by`; `get_blueprint` bounds | landed (#719, in train #721) |
| HAMCP-684 | `get_overview include_entities` and new fields | landed (#720, in train #721) |
| HAMCP-729, HAMCP-734 | Merge trains 1 and 2 (D27, D28) | landed (#715, #721) |
| HAMCP-690 | Held-read canary removed | landed (#716) |
| HAMCP-697 | Real-Core tool lane, first slice | landed (#717) |
| HAMCP-730 | Retire 14 delegated reads (plan unit B12) | landed (#722) |
| HAMCP-711 | Config-entry diagnostics read (plan unit B11) | not landed; moved to 2.18 (D26) |
| HAMCP-699 | These release notes and the acceptance | landed (#723) |

Not in this build (planned for 2.18 unless stated):
- add-on inventory and management, radio health, and the ha-mcp uninstall
  (2.16 D89; D3 for the HAMCP-675 and HAMCP-677 radio metrics);
- the config-entry diagnostics read (HAMCP-711, #713; D26);
- the three delegated reads in "Delegated reads that stay until 2.18";
- the rows D2 placed later: HAMCP-705, HAMCP-708, the lease rows HAMCP-691 to
  HAMCP-695 and HAMCP-688, HAMCP-668 and HAMCP-662;
- the 2.18 rows named under Known limitations.

## What changed

### 2.16.0 acceptance fixes

- **Config-entry reload (HAMCP-712, #703).** `create_config_entry_reload_plan`
  apply failed with `invalid_request` for every config entry with a ULID id
  (every entry created by a modern Core). It shipped broken in beta.20
  (HAMCP-644) and was found by the HAMCP-697 real-Core tool lane. The approval
  page's "Selective holds" now shows the config-entry reload key lower-cased.
- **Backup create (HAMCP-713, #708).** `create_backup_plan` apply failed
  before dispatch with `provider_unavailable` on every bound Core runtime: the
  backup agent and password reads ran outside the pre-dispatch read window.
  Nothing was sent and the approval stayed unconsumed. It shipped broken in
  beta.20 (HAMCP-644) and was found by the HAMCP-697 lane; the
  direct-provider lane could not see it. A backup refused at the read window
  now reports `dispatch_authority_unavailable`; its task diagnostic is still
  the generic one (HAMCP-715, 2.19 triage).
- **Dashboards in the startup dependency build (HAMCP-703, #697).**
  - The startup (prewarm) dependency build reads dashboards as the named
    system identity `dependency_index`, admitted to the two dashboard reads
    only. Its audit rows show `caller_id: dependency_index`.
  - An auto-generated default dashboard with no saved configuration is
    disclosed (outcome and audit `reason_code` `no_saved_configuration`, plus
    a suffix on the first warning line). It is neither failed nor partial.
  - Failed `dependency_dashboard_list` and `dependency_dashboard_read` audit
    rows carry `reason_code`.
  - A failed dashboard list reports `Dashboard list failed (<reason>)`, not
    "authority changed".
  - `failed_item_count` counts dashboards (see Before you upgrade). The
    integrity dashboard `items_examined` stays the number of references
    examined; `failed_item_count` leaves out component gaps and the
    auto-generated default with no saved configuration (Cursor review
    HAMCP703-R1-L1; documentation only, `integrity/provider.py` is
    unchanged).
- **Pages sized to the reply ceiling (HAMCP-704, #694, #702).**
  - `configuration_integrity_analysis` was verified on a synthetic large
    house: every reply of a full walk stays within the reply ceiling at every
    detail level (#694, no behavior change).
  - `handoff_generation` and `automation_reliability_analysis` pages are sized
    before the cursor, so a cursor walk returns every item or finding exactly
    once. A page cut by the ceiling says `clamp_reason:
    "response_size_limit"`; a row too large for any reply is refused with
    `complete_page_exceeds_response_budget` (#702).
  - The `automation_reliability_analysis` summary never cuts
    `root_cause_groups` silently. New fields `total_groups`,
    `root_cause_groups_truncated` and `root_cause_groups_truncation_reason`
    (`"response_size_limit"` or `"maximum_groups"`); the 100-group cap is
    stated, and a warning points to `detail_level: "standard"`, which pages
    every group.
  - `handoff_generation` continuation pages no longer lose the
    item-retention warning or repeat the paginated warning.
- **Refusals, bounds and descriptions (HAMCP-707, #704).**
  - Dependency and impact pages cut by the reply budget say `clamp_reason:
    "response_size_limit"`.
  - A refused list count states its bound (`minimum`, `maximum`) and how to
    split a list that is too long.
  - `get_state_runs` refusals name the argument to fix (`parameter`), never
    its value.
  - `get_automation_trace` answers an unknown automation or run with a typed
    `resource_not_found` (`trace_not_found`).
  - `get_system_health` states that the radio network sections (Matter,
    Thread, ZHA, Z-Wave JS) are withheld until 2.18 (`withheld_sections`; D3).
  - `get_server_health` states why the gateway's per-tool lists are empty and
    that `list_capabilities` with `detail_section: upstream_read_gateway`
    lists them. `get_logbook`'s description says where completeness is
    stated. Coverage warnings no longer name a beta limit.
- **`ha_search` providers (HAMCP-700, #700).** `data_providers` lists only
  the providers the call reached: `direct_ha_api`, and `mounted_configuration`
  when automations, scripts or helpers are searched. A refusal lists what it
  reached before refusing, which may be none; the audit's analysis summary
  carries the same list on success and refusal. Replies no longer carry
  `untrusted_upstream_content`. `subcall_route: "not_admitted"` is still
  present and is removed in the 2.18 pin-machinery cleanup. In
  `list_capabilities`, the `ha_search` catalog row names `["direct_ha_api",
  "mounted_configuration"]`, and the provider-matrix row describes the
  stored-options read, with completeness
  `partial_with_reasons_when_source_unavailable_or_budget_spent` (D16).
- **Core log history and disclosure review (HAMCP-706, #706).**
  `get_core_log_history` asks Supervisor to strip ANSI colour codes
  (`no_colors`). The 2.17 disclosure review keeps, deliberately: approval
  challenge ids in `get_change_plan` and governance execution-task reads (a
  `list_change_plans` row carries only `approval_challenge_created`); public
  source IPs in Core log text; Thread PAN IDs. The Matter MAC is unchanged
  (2.16 D46). See [`EXTERNAL_APPROVAL.md`](EXTERNAL_APPROVAL.md) and
  [`CORE_LOG_HISTORY.md`](CORE_LOG_HISTORY.md).

### Native-read gaps closed

- **`list_helpers` (HAMCP-676, #710).**
  - Lists people, config-flow helpers and YAML helpers, and returns
    flow-helper options when asked (`include_options`). Schema
    `helper-list-v2`, rows keyed by `helper_key`.
  - `all` makes up to ten mount reads, one per YAML domain, one after
    another, within 10 seconds in all. A read still running at 10 seconds is
    abandoned and its late result discarded; the reply is then partial with
    the `configuration_files` source unavailable, reason
    `yaml_phase_deadline`. Storage, flow and person helpers, and the YAML
    types read in time, are still returned.
  - The `configuration_files` source reason is the reader's closed error code
    (`yaml_file_not_found`, `yaml_parse_error`, `yaml_read_failed`) or
    `read_failed`.
  - A custom helper integration is listed only under `all`, and only if Core
    types it as a helper; `type_filter: ["helper"]` excludes integrations Core
    cannot type.
- **`list_devices` (HAMCP-677, #709).** Every row has `ieee_address` (ZHA or
  zigbee2mqtt, or an `ieee` connection) and `node_id` (Z-Wave JS), null when
  there is none. A value in a format the server has not reviewed is null. No
  new Core command.
- **Calendar and to-do (HAMCP-678, HAMCP-679, #701).**
  - `get_calendar_events` events gain `uid`, `rrule`, `recurrence_id` and
    `status`.
  - `get_todo_items` items and `list_todo_lists` kept items gain `uid` (as
    received from Core) and `completed`.
  - `list_todo_lists` rows gain `state` (the open count, an integer) and
    `state_reason` (`state_unknown`, `state_unavailable` or null).
  - Fixed: on Core 2026.12.2 and later, `get_calendar_events` no longer marks
    its `calendar_events` source partial with `field_drift` on every
    non-empty reply.
- **`get_automation_config` (HAMCP-680, #705).** `metadata.entity` is the
  automation's whole entity registry entry (aliases, labels, dates, original
  name and icon; options still filtered), not four fields.
  `metadata.validation` returns the automation's validation repair issues:
  `[]` when there are none, null with `validation_unavailable` when unread.
  New notes `entity_unknown_fields`, `validation_unavailable` and
  `validation_over_budget`. One new read-only Core command,
  `repairs/list_issues` (not admin-only), sent inside the existing enrichment
  lease.
- **`get_scene_config` (HAMCP-681, #711).**
  - Finds YAML scenes (`configuration.yaml`, includes, packages) as well as
    UI scenes, returns every key, and gives a stored scene a `config_hash` by
    the automation rule. Schema `scene-config-v2`.
  - A UI scene without an admin token is refused `admin_required`, or
    `sources_unavailable` (retryable) when a configuration file could not be
    read.
  - The YAML lookup is one mount read; one still running at 10 seconds is
    abandoned and the call refuses `sources_unavailable` (retryable). A late
    result never leaves.
  - A YAML scene whose `name` is a `!secret` reference returns `name` null
    with `field_drift`; the secret is never resolved.
  - A stored scene gets no `config_hash` (`redacted`) when any part of its
    stored body, including a field the reply drops or withholds, holds a
    value the secret policy would redact.
- **Assistant exposure (HAMCP-683, #712).**
  - `get_assistant_exposure` and `list_assistant_exposure` find exposure that
    Home Assistant keeps outside the entity registry (legacy YAML exposure),
    with an admin token (see Before you upgrade).
  - `list_assistant_exposure` lists entities with no registry entry that Home
    Assistant reports exposed (`entity_status: not_registered`).
  - Both tools return `friendly_name`, `state`, `area`, `floor` and `labels`
    (area and labels include the device's); each list row has
    `entity_status`.
  - New reasons `legacy_exposure_admin_required`,
    `legacy_exposure_unavailable` and `enrichment_unavailable`. An unknown
    assistant or key in the legacy list makes either tool partial with
    `field_drift`; known values are still returned.
  - The coverage block follows the call: `read` / `listed_when_exposed` when
    the legacy list was read, `not_read` / `not_listed` when it was refused or
    failed.
  - Rows are larger, so a 200-row page can end at the response size limit
    (`page_limit_reason: response_size_limit`), with the rest on the cursor.
- **`render_template` (HAMCP-710, #714).**
  - Gains `variables`, `timeout` (1-60 s), `strict` and `report_errors`
    (Core's warnings and error text, screened whole, then cut to 1,024
    characters per message; the reason line to 256). Any of them renders once
    over Home Assistant's websocket.
  - Gains `condition`, an admin-only test of one automation condition, with
    optional `variables`; it returns `condition_result` and `warnings`. The
    schema and description also accept a list, but Core tests one condition
    and refuses a list as `condition_invalid` (found in installed acceptance;
    HAMCP-737, 2.18).
  - New runtime capability profile `core.template_condition` (D12, J4),
    admitted by capability checks (ADR-025; the one capability-check line is
    D20). The runtime profile count goes from 40 to 41.
- **`list_config_entries` (HAMCP-685, HAMCP-669, #718).** `query` matches
  domain or title, case-insensitively. `include_options` returns each entry's
  saved options with credential-like values withheld. Schema
  `config-entry-list-v2`. Options are opt-in; ha-mcp's `ha_get_integration`
  returned them automatically when a domain filter was given (architect
  ruling 8a).
- **Blueprints (HAMCP-686, #719).** `list_blueprints include_used_by=true`
  lists the automations or scripts using each blueprint, from one
  `search/related` read per blueprint, at most 100 per call. `used_by` null
  means not answered, with `used_by_unavailable_reason` (`command_failed`,
  `permission_failure`, `timeout`, `home_assistant_unavailable`,
  `invalid_response`, `invalid_path`, `not_attempted`,
  `read_limit_exceeded`); an empty list means nothing uses it. For
  `get_blueprint` see Before you upgrade; its `used_by` warning names
  `list_blueprints include_used_by=true`.
- **`get_overview` (HAMCP-684, #720).**
  - `include_entities=true` adds `entities`: each entity's `entity_id`,
    `friendly_name` and `state`, paged with `limit`/`cursor`, with the
    overview repeated above each page. `domains` (for example
    `"light,sensor"`, up to 100, requires `include_entities`) keeps only those
    domains' entity rows; it does not filter `domain_stats`.
  - New fields `area_analysis[].name`, `system_info.state`, and a repair's
    `learn_more_url` and `translation_placeholders`. `list_repairs` is
    unchanged and returns neither new repair field.
  - `translation_placeholders` caps: at most 16 entries and at most 512
    characters (compact JSON) per mapping, and 4,096 characters in total
    across the returned repairs. A mapping over a per-mapping cap, or with a
    key or value that is not text, is omitted and named in `invalid_fields`.
  - Running-total cuts (client-visible): placeholder mappings share 4,096
    characters in Core's order; area names share 4,000 in `area_id` order;
    repair `learn_more_url` values share 5,000 in Core's order. The row whose
    value takes the running total past its limit loses that key, and so does
    every later row with that key, even a short one; the row itself is kept.
    Each omitted value adds 1 to `redaction.truncated_field_count`, and the
    reply is `partial` with `truncated_text`. The first 8 placeholder
    mappings always fit, and nothing is cut when every area name has at most
    38 characters and every URL at most 98.
  - Still withheld (named in `withheld`): `ai_insights`,
    `area_analysis.domains`, `domain_stats.entities.name`,
    `domain_stats.states_summary`, `ha_mcp_update`, `pagination`,
    `system_info.base_url`, `system_summary.filtered_domains`,
    `system_summary.total_services`.
  - An overview too large for an `include_entities` page refuses as
    `sources_unavailable`, as the plain overview does, not an internal error.
  - A `cursor` that is not text, or is longer than 2,048 characters, is
    refused up front with the fixed reply `InvalidCursorRequest` "Invalid
    cursor argument." (`invalid_request`), as for every list cursor. The
    audit records `cursor_present`, never the cursor (D29).

### Core and CI

- **Core 2026.12.2 in CI (HAMCP-698, #695).** Core 2026.12.2 (34 commits
  since 2026.12.1) is the CI current Core; 2026.12.1 is the rollback. Neither
  is owner-signed; the signed baseline stays 2026.11.3. Per-Core signing is
  not part of this rotation (2.16 D17). See "Core 2026.12.2 changes to
  disclose".
- **Release readiness (HAMCP-701, #696).** `scripts/release_readiness.py`
  judges the pull-request Core evidence `fixture` case at the Core the
  workflow actually runs: the current when signed, else the newest signed
  entry below it (2026.11.3 for the unsigned 2026.12.x currents). The
  readiness command imports the Engineering runtime to parse the signed
  journal, so it needs the repository's test environment; without it, Core
  evidence is reported not ready (`ModuleNotFoundError`), never ready.
- **Shard plan sync (HAMCP-723, #707).** `release/2.17.0` carries #698's shard
  plan and weights from `main` (HAMCP-702, D15). No release item and no
  runtime change. #707 had no separate review: its content is #698's reviewed
  change, and the architect verified the sync.
- **Real-Core tool lane (HAMCP-697, #717).** The Core evidence lane runs the
  reads B12 retires and the five write plans that had no earlier real-Core
  call, as registered tools under the gateway's lease rules. The reload,
  config-entry reload, dashboard save and backup are applied to
  `succeeded_verified` and read back; the Home Assistant restart is planned
  and approved only. The lane's backup apply waits up to 600 s (was 180 s),
  and its failure dump shows ISO timestamps. See Evidence for the
  `core.template_condition` admission and the backup result.
- **Merge trains (D27, D28).** Train 1 (#715) landed #711, #709, #700, #714,
  #705, #706 and #696 as one merge; train 2 (#721) landed #718, #719 and #720.
  Each constituent pull request keeps its own review record; each train's CI
  run is the merged-result test for its block.

### Retirement

- **Held-read canary removed (HAMCP-690, #716; D16).** `run_held_read_canary`
  is gone and `ha_get_operation_status` is retired in Engineering. The
  connector count drops by 1. See Known limitations for what health still
  reports.
- **14 delegated reads retired (HAMCP-730, #722).** See "Retired delegated
  reads".

## Retired delegated reads

Fourteen delegated reads are retired by HAMCP-730 (#722, plan unit B12; D10)
and are no longer exposed, aliased or dispatched. Each has a native twin. A
client that calls one by name gets an unknown-tool error.

| Retired delegated read | Native twin | What the twin does not serve |
| --- | --- | --- |
| `ha_config_get_automation` | `get_automation_config` | nothing (#705) |
| `ha_config_get_calendar_events` | `get_calendar_events` | nothing (#701) |
| `ha_config_get_scene` | `get_scene_config` | a YAML scene with no `id` (accepted loss) |
| `ha_config_get_script` | `get_script_config` | nothing; dependency analysis reads scripts natively (HAMCP-687) |
| `ha_config_list_dashboard_resources` | `list_dashboard_resources` | presentation-only items (D6) |
| `ha_config_list_helpers` | `list_helpers` | entities a YAML flow-domain configuration creates (accepted loss) |
| `ha_get_device` | `list_devices` | radio diagnostics (2.18, D3); hint strings and `bridge` (presentation, D6) |
| `ha_get_entity_exposure` | `get_assistant_exposure`, `list_assistant_exposure` | `should_expose: false` stored outside the registry (accepted loss, D5) |
| `ha_get_state` | `get_entity` | nothing (2.16 D81 live check) |
| `ha_get_todo` | `get_todo_items` | nothing (#701) |
| `ha_list_services` | `list_services` | nothing (2.16 D81 live check) |
| `ha_eval_template` | `render_template` | Core's template error line (accepted loss, D5) |
| `ha_get_overview` | `get_overview` | the entity rows' registry `name`, and the fields named in `withheld` |
| `ha_get_integration` | `list_config_entries` | `include_schema` and `include_subentry_schema` (see Known limitations) |

`ha_eval_template` was retired only after `render_template`'s arguments and
condition test (#714) merged and `core.template_condition` was admitted on CI
Core 2026.12.2 (D10; see Evidence). `ha_get_operation_status` was retired
earlier in this build by #716; it was a held route, never counted or listed.
The `RETIRED_DELEGATED_READ_TOOLS` set has 26 names (11 at beta.20, 12 after
#716). `DELEGATED_CORE_REQUIREMENTS` has 5 keys (20 at beta.20, 19 after
#716).

## Delegated reads that stay until 2.18

| Delegated read | Why it stays |
| --- | --- |
| `ha_get_app` | add-on inventory and management are 2.18 work (2.16 D89) |
| `ha_get_system_health` | radio health is 2.18 work (D3); `get_system_health` names the withheld radio sections |
| `ha_get_blueprint` | it is the published alias of upstream `ha_manage_blueprints`, and the gateway retires a read by its upstream name; it retires with the ha-mcp uninstall (HAMCP-731) |

For `ha_get_blueprint`, `used_by` is native through `list_blueprints
include_used_by=true` (#719). `file_stem_name`, `list_count`,
`request_echoes` and `yaml_source` are not served natively (presentation,
D6). The 2.18 blueprint retirement must add `ha_manage_blueprints`, not the
exposed name, to `RETIRED_DELEGATED_READ_TOOLS` (#722).

`ha_manage_app` is a delegated action, not a read; it stays with add-on
management until 2.18.

## Owner decisions in this build

Josh's words are quoted exactly, as recorded in the 2.17.0 decision record
(`release-2170-named-oks`, kept outside this repository). The meaning after
each quote is the record's reading of the question it answered. Architect
rulings are not Josh's words; they are listed separately below.
- D1, "Start 2.17".
- D2-D9, "Q1 a / Q2 yes / Q3 yes / Q4 yes / Q5 yes / Q6 as opposed to? / Q7
  ugh fine / Q8 if they aren't needed / Q9 yes". In the record: D2, the scope
  (nothing lost, the acceptance fixes and the first real-Core slice; several
  rows placed later, not dropped); D3, the radio metrics are built once, in
  2.18, and 2.17 states the gap in `get_system_health`'s withheld reason; D4,
  the protected files for HAMCP-698, HAMCP-703 and HAMCP-700; D5, items 1-5
  read the file and items 6-11 are accepted losses (exposure false outside
  the registry, automation reference sets, the template error line, the
  ha-mcp update check, `base_url`, operation status); D6, the 24
  presentation items are dropped except the scene `config_hash`; D7, the
  releases renumber (2.19 understand the house, 2.20 control, diagnose and
  wishlist, 2.21 security then stable).
- D10, "Q6 a": one retirement pull request at the end of the build (B12), with
  `ha_eval_template` retired only after B10 merged.
- D12, "Yes to all", including J4, the two capability profiles
  `core.template_condition` and `core.integration_diagnostics_read`; only the
  first landed (the second was B11's, moved to 2.18).
- D14, "J8 yes": the calendar and to-do trust-profile bumps, schema ids
  unchanged.
- D15, "J9 a": the unit-test shard rebalance (HAMCP-702) goes into `main` as
  its own pull request.
- D16, "Yes to both": the canary removal (HAMCP-690) and the `ha_search`
  catalog rows (HAMCP-700).
- D17, "J12 yes": the 2.4.2-beta.21 version declaration.
- D18, "Yes": #716 and #722 each move their own count pins.
- D20, "Yes": one capability-check line for `core.template_condition`.
- D22, "Yes": Codex reviews B1's YAML-helper path (#710), with B5's scene
  YAML path (#711) in the same scope.
- D24, "J20 yes": HAMCP-545 moves to the front of 2.18, widened to credential
  userinfo in URLs of any scheme; the shared `sanitization.py` is unchanged in
  2.17.
- D25, "J21 keep it", and D26, "J21b, one additional fix if another is found
  then move if any more are found." The outcome of D26 (architect record, not
  a new decision): the fourth Codex round on #713 found new leaks, so B11
  (#713, HAMCP-711) moved to 2.18 and is not in this build.
- D27, "B": merge train 1 (#715). D28, "Yes": merge train 2 (#721).
- D29, "Okay": the two `get_overview` entries in `routing.py`'s cursor tables.
- D11, D13, D19 and D21 name protected files for single rows (D21 was B11's).

Carried from the 2.16.0 record (`release-2160-named-oks`):
- D17, "Qh a": CI rotates a Core to current without owner signing.
- D46, "Matter and  ssid leave it".
- D81, "Qb-C a": the three fallbacks (`ha_eval_template`, `ha_list_services`,
  `ha_get_state`) stay until a live check, then retire in 2.17. The record
  notes the check passed on 2026-12-11.
- D85, "Both in 2.17. No need to run ci and evidence again for a doc change
  and this is a \"beta\"": the `ha_config_get_script` retirement (#722) and
  the 2.16 doc corrections (#723, merged to `main` by release pull request
  #724).
- D89, "Let's wrap it up. And agreed": 2.17 is nothing lost; 2.18 is add-ons,
  radio health and the ha-mcp uninstall.

Architect rulings this document carries (labelled as rulings, not Josh's
decisions):
- the rollback disclosure (i), ruling of 2026-12-12 17:16:13 CST;
- the `held_for_canary` disclosure, wording approved 2026-12-12 17:49:57 CST;
- HAMCP-732 placed at the front of 2.18 (2026-12-12 17:41:04 CST), stated by
  effect only;
- the strict-full lane error-contract loss accepted for 2.17 (2026-12-13
  05:0x CST);
- the backup timeout classified as not a defect, and F-697-2 deferred to
  HAMCP-733 (2026-12-12 18:1x and 18:4x CST).

The three 2026-12-12 rulings are kept verbatim in the 2.17.0 rulings extract
outside this repository (`2026-12-12-architect-699-rulings-extract.md`,
sha256 prefix e5deee27).

## Known limitations

- **`handoff_generation` on a large house (HAMCP-736, 2.17.1).** A handoff
  on a large house can take about 45 s or time out (`provider_timeout` after
  89.9 s in the read sweep). The likely cause, inferred and not yet measured,
  is a synchronous scan of the whole governance plan history in the
  handoff's fetch, which blocks the event loop; that code is unchanged since
  2.4.2-beta.20, so the slowness is not shown to be new in this release.
  HAMCP-704's page planning was measured and is not the cause. After such a
  call Core authority retired and recovered in
  19 s to about 1 minute; meanwhile other analysis calls are refused
  `core_authority_recovering`, and the recovery replaces the index
  generation, so an open page cursor is refused `stale_cursor`. The audit log
  records no retirement event or reason. Nothing unsafe is done and no data
  is lost. Josh authorized a 2.17.1 hotfix (D30).
- **Governed backup refused before dispatch (HAMCP-739, 2.17.1 candidate).**
  On the installed release, a governed `create_backup_plan` apply was refused
  at preflight with `dispatch_authority_unavailable` and ended
  `failed_pre_dispatch` with no provider attempt. Nothing was sent, no backup
  was created, and the approval was not consumed. So HAMCP-713 (#708) is not
  proven live, although the CI lane's backup apply reached
  `succeeded_verified` (Evidence). The refusal was recorded as
  `dispatch_authority_unavailable` on the `dispatch_authority` check that
  every governed write shares; nothing about it is specific to backups. A
  later health read showed Core authority retired at 12:13:05 and restored
  at 12:13:27 CST, with the apply inside that window. Which internal point of
  that check refused it is not recorded. The cause of the retirement, a
  projection rebuild while the approval page loaded that made the connection
  miss its heartbeat (HAMCP-739, planned for 2.17.1), is inferred from the
  code and the owner's report of a 40+ s page load; it was not measured.
- **Governed Home Assistant restart (HAMCP-732).** A governed HA restart is
  sent but its verification ends `manual_review_required`; confirm HA came
  back. The architect placed the fix at the front of 2.18.
- **`held_for_canary` accounting (HAMCP-690).** The signed ha-mcp 9.2.0
  policy still classifies ha_get_operation_status as held_for_canary; gateway
  health and list_capabilities report that classification count
  (policy_classifications.held_for_canary = 1) as policy accounting, and
  without a signed readmission registry they also list the policy's blocked
  row; there is no live canary, and the held fields (held_tools,
  live_canary_required_tools, held_read_count) are empty. These fields retire
  with the ha-mcp pin machinery in 2.18.
- **Retired `ha_get_integration` still in the provider matrix (R724-01,
  HAMCP-735).** The integration review of the release head found that
  `CAPABILITY_PROVIDER_MATRIX` in `capabilities.py` still has a row for
  `ha_get_integration`, retired by HAMCP-730 (#722). The no-argument
  `list_capabilities` summary omits the provider matrix, but
  `list_capabilities detail_section=provider_matrix` with no other filter
  returns that row with `selected_provider` `upstream_platform_reads` and the
  old delegated semantics. The tool is not
  in the catalog and the gateway does not register it, so it cannot be
  called; the row is wrong reporting only, and it disagrees with the
  read-coverage matrix, which says the delegated tool is retired. The
  architect deferred the fix to 2.18 as HAMCP-735 (drop the row, update the
  provider-matrix fingerprint, and test that retired names that are not
  same-named native tools are absent from the matrix).
- **Gateway error contracts on real ha-mcp.** After the B12 retirements, the
  9.2.0 exact-image strict-full lane runs no gateway error contract (every
  9.2.0 UPSTREAM_ERROR_CALLS entry now names a retired read, or ha_search,
  which is internal-only). The gateway error path stays covered by unit
  tests. 2.18 triage: a replacement 9.2.0 gateway error contract on a kept
  read, or drop it with the ha-mcp uninstall. The unit tests are, in
  `tests/test_readonly_upstream_gateway.py` class `DelegationTests`, over a
  synthetic policy and catalog, not the 9.2.0 listing:
  `test_structured_invalid_input_is_not_provider_outage`,
  `test_structured_optional_capability_is_not_provider_outage`,
  `test_reviewed_tool_aware_domain_outcomes_are_non_operational`,
  `test_unreviewed_domain_tool_code_combinations_fail_closed`,
  `test_strict_error_decoder_rejects_ambiguous_json`,
  `test_strict_error_decoder_accepts_valid_finite_json`,
  `test_structured_operational_failures_preserve_safe_distinctions` and
  `test_transport_authentication_failure_is_normalized`; and in
  `tests/test_hamcp730_retired_delegated_reads.py` class
  `StrictFullLaneLastFailureCategory`:
  `test_the_probe_refusal_is_the_last_failure_when_no_error_call_runs` and
  `test_a_later_error_call_still_decides_the_last_failure`.
- **Settings-form schema.** `include_schema` and `include_subentry_schema`
  are not served: `ha_get_integration` is retired and `list_config_entries`
  has no schema read. Under 2.16 D31 ("Qt all as recommended"), item (3) of
  that record planned a governed open-then-abort schema probe in 2.17 before
  the uninstall gate; the probe is not in this build.
- **Accepted losses (D5, D6).** `should_expose: false` stored outside the
  registry (Home Assistant's list reports true values only); Core's template
  error line; a YAML scene with no `id` (it cannot be looked up); entities a
  YAML flow-domain configuration creates (for example a YAML `template:`
  sensor; no config entry and no helper collection); the presentation fields
  named above.
- **Hidden entities.** ha-mcp dropped the entities in its opt-in hidden set;
  `get_overview include_entities` returns their rows with `friendly_name` and
  `state` (HAMCP-499).
- **Helper settings.** `get_helper_settings` reads no `schedule`, `zone` or
  `tag` settings (2.19 triage).
- **`subcall_route`.** `ha_search` replies still carry `subcall_route:
  "not_admitted"` until the 2.18 pin-machinery cleanup.
- **Backup task diagnostic (HAMCP-715, 2.19 triage).** A backup refused at the
  read window reports the generic task diagnostic.
- **Anonymous-guard finding (HAMCP-714, 2.18 triage).** Raised during #697;
  not addressed in this build.
- **Admission receipt (HAMCP-733, 2.18).** The `core.template_condition`
  admission is recorded only in CI log output (see Evidence), not in a
  retained receipt.
- **Secret screening (2.18).** HAMCP-545 (bare code and pin keys, and
  credential userinfo in URLs; D24), HAMCP-726 (one known-secret set for every
  screen), HAMCP-727 (the 256-character reason cut can end inside a
  `[REDACTED:` marker) and HAMCP-728 (whitespace inside a secret publishes it
  in pieces).
- **Radio health.** `get_system_health` withholds the Matter, Thread, ZHA
  and Z-Wave JS sections until 2.18 (D3).

## Core 2026.12.2 changes to disclose

Core 2026.12.2 is the CI current Core (#695). With Home Assistant Cloud and
Google Assistant, Core now requests a Google sync on a `NOT_FOUND`
state-report answer, at most once every 2 hours. Engineering does not call
this path. For Core 2026.12.0 and 2026.12.1, see the
[2.4.2-beta.20 release notes](V2_4_2_BETA20_RELEASE_NOTES.md).

## Evidence

The acceptance, section 1, binds each item pull request's merged head, merge
commit and review record. On the final head (d232173d):
- integration review: Cursor READY_WITH_FOLLOW_UP, round 1, one Low
  finding (R724-01, HAMCP-735; see Known limitations);
- Evidence tier: 18/18 steps, with the unit suite reused from CI run
  49122401110 (19,351 results, 21 skipped; HAMCP-365);
- release pull request CI 49122401110 attempt 1: 21 of 21 jobs;
- Core evidence 49122401154: success (19 jobs succeeded, 3 skipped);
- full-tier `ci.yml` dispatch 49133070694: 22 of 22 jobs, including the
  Real HA rollback lane on Core 2026.12.1;
- readiness sweep: 3 of 3.

Publication: publish run 49135834394 attempt 1 (32 of 32 jobs), tag
`v2.4.2-beta.21` on 0b8dd9a4, watchdog run 49138631220 succeeded
(acceptance, section 3).

Installed acceptance: Josh installed it on Core 2026.12.2 and accepted it
with notes (D30, 2026-12-13): post-release verify items 0-2, 4 (except 4g
not testable and 4i partial) and 6-11 PASS, item 3 `handoff_generation` FAIL
(HAMCP-736), item 5 two FAIL (HAMCP-737 and a 2.18 question), item 12 not
run at acceptance (run later, it failed before dispatch: HAMCP-739, see Known
limitations); read sweep 62 of 64 PASS, 1 FAIL, 1 SKIPPED. See the acceptance,
section 4.

Item evidence carried from the item pull requests:

- **`core.template_condition` admission.** Admitted through the real
  admission path on CI Core 2026.12.2: CI run 49043544791 (pull request #717,
  head 4d937e26, an earlier head than the merged f7fb77f6), job 150855509891
  "Real HA ha-2026-12-2 (current)", log line 1072 "Core tool coverage reads:",
  `render_template_condition` admission `authority_source
  verified_compatibility`, `capability_id core.template_condition`,
  `disposition admitted_compatible`, `reason_code verified_capability_checks`,
  condition results `[true, false]`. That job failed later, at line 1119, on
  the backup-apply check (180 s), not on the reads. Core evidence run
  49043544697 records the same admission on 2026.12.2 (job 150857758207, line
  1956) and 2026.11.3 (job 150857758198, line 1957); both jobs also failed
  later on the backup-apply check. At the merged head f7fb77f6 the same
  admission appears in CI run 49045501564 job 150861942787 (line 1072) and
  Core evidence run 49045501668 jobs 150864197689 (2026.12.2, line 1956) and
  150864197698 (2026.11.3, line 1958), all successful. A retained receipt is
  HAMCP-733 (2.18).
- **Backup apply.** Classified by the architect as not a defect: at f7fb77f6
  the governed backup apply reached `succeeded_verified` in about 217 s in all
  three lane jobs above (a slow CI backup). The lane keeps the 600 s deadline.

## Tool catalog

118 tools: 115 registered by Engineering (90 native and 25 canonical) and 3
delegated reads (`ha_get_blueprint`, `ha_get_app`, `ha_get_system_health`),
with ha-mcp 9.2.0. The 118 comes from `scripts/codex-context.py`
(`expected_connector_total`). At beta.20 the count was 133 (116 registered:
91 native and 25 canonical; 17 delegated). The native tool removed is
`run_held_read_canary`; the 14 retired delegated reads are listed above. No
native tool is new. The runtime capability profiles go from 40 to 41
(`core.template_condition`). After upgrading, refresh the connector in the
client.

## Rollback

There is no in-place rollback. Recovery is restoring the pre-deploy full
Home Assistant backup, or the VM snapshot, both taken before the deploy.
That returns Engineering 2.4.2-beta.20 with ha-mcp 9.2.0.

- **Target.** Tag `v2.4.2-beta.20` (tag object
  31c536b075325ca57683e09d5d688a7d2f446c2f), commit
  487a5de1a617506ac9e79a91322b0ac366741fe3, image
  `ghcr.io/jeter-1/hass-mcp-engineering-beta` digest
  `sha256:275512915e52307450e41b56134160777d0fd5b04969605adf021f7b962171e6`
  (publish run 48858372560 attempt 2; 2.4.2-beta.20 acceptance, section 3).
- **Restoring removes** the stored plans and the audit log written under
  `/data` since the backup. Export `get_audit_log` (with `export=true`)
  before any restore.
- **In-place downgrade** to 2.4.2-beta.20 is not supported and is unproven.
  CI runs no in-place rollback lane (HAMCP-405, HAMCP-406, restore-first
  recovery).
- **Persisted formats.** No runtime module that writes a file changed, and no
  stored format changed. `config.yaml` changes only its version; no add-on
  option changed. Two changes still matter after a rollback:
  - **(i) Reload lock key** (architect ruling, 2026-12-12 17:16:13 CST): a
    beta.21 plan for an upper-case ULID config-entry reload holds a
    lower-cased lock key. After a rollback, beta.20 recomputes a different
    key. Such plans could not apply on beta.20 anyway (HAMCP-712), so the safe
    advice is: finish or discard reload plans before rolling back.
  - **(ii) New audit values.** beta.21 writes four values beta.20 never wrote:
    `caller_id: dependency_index`, `reason_code` on the dependency dashboard
    rows and the result status `no_saved_configuration` (#697), and
    `data_providers` in the search analysis summary (#700). The audit readers
    at beta.20 (487a5de1) tolerate them: the writer (`audit.py`) has no enum
    on `caller_id`; the idempotency read uses only `audit_event_id`;
    `get_audit_log` needs only a JSON object, filters on `event` and returns
    rows as written; its summary mode counts an unknown result status by name
    and folds past 16 statuses into "other"; the audit baseline and its
    validation do not read the audit log; no schema validation of audit rows
    was found. This is HAMCP-699's check under that ruling, not a ruling. Not
    checked: consumers outside this repository (owner scripts, log shippers,
    copies of `audit.jsonl` taken off the add-on, anything parsing
    `get_audit_log` output in a Home Assistant admin session); the retired
    stable v1 `hass_mcp_admin/server.py`; the `scripts/` acceptance tools,
    checked only for the three field names.
- **Safety.** Restoring the backup or snapshot returns Engineering, its
  storage and Home Assistant together to the backed-up state. It also reverts
  every Home Assistant change made since it was taken. Whether to restore,
  and which, is Josh's decision.
