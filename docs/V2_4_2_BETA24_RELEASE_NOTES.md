# Engineering 2.4.2-beta.24 release notes

**Status: released and accepted with notes (D125b, 2026-12-21).**
Engineering 2.4.2-beta.24 is the 2.19.0 build. It builds on 2.4.2-beta.23
(the 2.18.0 build, HAMCP-758, #764). Its content landed through item pull
requests into the `release/2.19.0` integration branch, created from `main`
at 14469502. Release pull request #793 merged it to `main` as 713e6c03 on
2026-12-21. It is published as tag `v2.4.2-beta.24` (a prerelease) and
image
`sha256:5d0772e6a367b8ce96e082e7b351327ceca7afd3f2de38a2bedc6a288b37f1ab`.
The Home Assistant admin session observed it installed on Core 2026.12.2,
and Josh accepted it with notes (D125b); two issues found after release
are listed under Known limitations.

The owner approved the 2.19.0 plan (D96b). It covers native add-on
management (built, but not enabled in 2.19 under D124b; see Current
state), the load starvation seen under heavy reads, integrity coverage
for scripts, dashboards and scenes, proof of the Z-Wave and Zigbee readers
on real Core through stubs, a durable trace-watch design (design only;
moved to 2.20, see Items), and fixes found by review.

Acceptance: [`V2_4_2_BETA24_ACCEPTANCE.md`](V2_4_2_BETA24_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized at the base of `release/2.19.0` (`main` at
14469502; HAMCP-816, #766). Each item listed under Items landed there.
Release pull request #793 merged `release/2.19.0` (head 52cc2841, the
merge of #797) to `main` as 713e6c03259868ab58eb477728c16462e6c64984. The
tag `v2.4.2-beta.24` points at that commit. Source line numbers in these
notes are at 1cce18fc, the merge of #796; the release head differs from it
by the documentation of #797 only. The repository tracker for these notes
is HAMCP-817.

**A2 is built but not enabled in 2.19 (D124b, #796).** The add-on
management build (A2, #782) and its review fixes (#795) have landed, but
2.19 ships the beta.23 add-on surface:
- no native add-on tool is registered. `create_addon_restart_plan` is the
  beta.23 tool (no `action` input), and start, stop, update and options
  are refused at planning, before any request;
- `restart_addon` stays on the legacy ha-mcp provider
  `upstream_operational_lifecycle`, Engineering's own add-on included. No
  native Supervisor add-on client is wired;
- `ha_get_app` is the beta.23 delegated ha-mcp read (read-coverage matrix
  provider `upstream_read_gateway`);
- `hassio_role` stays `homeassistant`. The manager role is not shipped.

The A2 code stays in source, unreachable. Three additive traces of it are
visible: health rows for the five A2 operations, an `operational_outcome`
field that is always `null` on F3 child rows, and an F3
`activated_capability_count` of 40 (35 in beta.23); see Add-on
management, **Visible in 2.19**. Native add-on management, the manager
role and the secret-handling redesign move to 2.20 (HAMCP-860).
The add-on options design (A1, HAMCP-809, #770) has landed; it is design
only. The test-only rows HAMCP-784, HAMCP-785
and HAMCP-827 moved to 2.20 (D121b).

## Before you upgrade

- **No add-on tool changes** (D124b, #796). `create_addon_restart_plan`
  and `ha_get_app` keep their beta.23 input schemas and descriptions, and
  the add-on work adds, removes or renames no tool (see Tool catalog).
- **The add-on keeps `hassio_role: homeassistant`**, beta.23's role.
- **No new stored operation value can be written.** beta.24 knows the five
  A2 operation values (`restart_self_addon`, `start_addon`, `stop_addon`,
  `update_addon` and `set_addon_options`) but cannot plan any of them, and
  it writes no add-on outcome record. See Rollback.
- **Outputs gain values.** Dashboard integrity and dependency output gain
  custom-card rule ids, reasons and keys (#786); bounded-source entries gain
  `bound_cause` and `extraction_reason` (#791); incident and handoff output
  gain scoped-finding and dynamic-reference limitations (#792). These are
  additions to closed vocabularies: a client that rejects an unknown value
  must accept the new ones. They are listed in
  [`TOOL_AUDIT.md`](../TOOL_AUDIT.md).
- **`script_read_partial` is replaced** (#787) by eight closed keys:
  `script_include_not_followed`, `script_value_truncated`,
  `script_yaml_package_merge_conflict`, `script_yaml_path_through_list`,
  `script_yaml_section_not_mergeable`, `script_yaml_redacted_fields`,
  `script_yaml_file_not_read` and `script_yaml_read_partial_other`. A client
  that matches `script_read_partial` must match these instead.
- **Dependency cursors from before beta.24 are refused once after upgrade**
  (#790): the request gets `invalid_cursor`; query again without the
  cursor.
- **`search_entities` and `list_automations` now also need
  `core.basic_rest_read`** (#777). A Core that does not admit it refuses
  them before any read.
- **Config-entry reload needs the new runtime profile
  `core.config_entry_read`** (#777), admitted only while the signed Core
  registry authority is current, so the reload depends on registry
  currency. Without F3, an unapproved config-entry reload now reports
  `core_authority_unavailable` instead of `external_approval_required`. A
  domain reload is unchanged. Runtime profiles: 42 (was 41).
- **`list_capabilities` `detail_section=provider_matrix` can return the
  paged shape at live size** (#768): `included: "paged"`, with a
  `detail_cursor` request per page. A client or skill that reads the matrix
  must follow those requests and must not expect one list. The external HA
  Admin skill may read `provider_matrix` as one list; it must follow the
  page requests instead.
- **Scene create classifies cover and binary_sensor members from the
  entity's state only** (#777). A member whose state carries no
  `device_class`, or an empty or whitespace-only one, is unresolved and
  therefore protected, so a create plan with a classless binary_sensor is
  now elevated.
- **A dependency dashboard collection that raises now reports reader
  `failed`** (#778). The dashboard coverage row is still the no-reader row;
  the dashboard profile, `last_build_profile.global_sources.dashboard.reader`,
  now says `failed` instead of `none`, and the `dashboards` phase records
  `failed`.
- **Stored formats.** No A2 plan, task or add-on outcome record can be
  written (see Rollback). The release pull request #793 states rollback
  for the add-on operations only; it does not state which other plan and
  task store files beta.24 changes, or whether rolling back to beta.23
  over them is safe.

## Items

| Item | Scope | Pull request (merge commit) |
| --- | --- | --- |
| HAMCP-816 | D0: version declaration 2.4.2-beta.24 (D91b) | #766 (a8cb78a5) |
| HAMCP-668 | A0: `provider_matrix` pages at live size (tests and docs) | #768 (63354c15) |
| HAMCP-812 | V2: retained-task re-apply guard pinned in the recovery window (test only) | #767 (501a6d7e) |
| HAMCP-822 | Core dispatch gate's exact-`True` and fail-closed refusals pinned (test only) | #775 (001859d2) |
| HAMCP-782 | T1: a refused revalidation pinned at every lane revalidate site (test only) | #769 (c3991407) |
| HAMCP-781 | W2: the trace-watch poller survives a raise on the wait path | #773 (9239e06a) |
| HAMCP-790, HAMCP-794, HAMCP-761 | S1, 2.19 subset: withhold a mapping whose keys collide (D99b) | #776 (5780c749) |
| HAMCP-778, HAMCP-800 | R1: radio stub lane on real Core; `system_health` scope names every radio command | #772 (9484d56c) |
| HAMCP-792, HAMCP-814 | V3: the task index sees in-place rewrites; a changed record identity fails closed | #774 (30f69465) |
| HAMCP-691 to HAMCP-695 | L1: every Core read sits under a lease that declares it | #777 (0433ce46) |
| HAMCP-811, HAMCP-813 | V1: compact health keeps pending governance; both manual-review counts labelled | #771 (5bd6b620) |
| HAMCP-801, HAMCP-804 | E1: bounded bulk executor, a refresh that read nothing is withheld, scan phase timings | #778 (614f4d2c) |
| HAMCP-834 | Recovery lease check fails closed at the bound; no promotion under a live lease | #779 (92dd9b69) |
| HAMCP-845 | Test harness and cursor-clock fixes (test only) | #780 (c2d07a03) |
| HAMCP-836 | A blank device class on the scene update gateway is unresolved (D110b) | #781 (308f3c30) |
| HAMCP-805 | E3: integrity inventories projected and sliced; the admit loop and dependency scan yield | #783 (32d1ad43) |
| HAMCP-798 | E2: `core_authority_retired` audit record and `close_cause` | #784 (be99c471) |
| HAMCP-847 | A padded device class on the two scene gateways is unresolved (D112b) | #785 (367a79e2) |
| HAMCP-430, HAMCP-483 | C2: custom-card dashboard references; the auto-generated default dashboard | #786 (d31f8bda) |
| HAMCP-802, HAMCP-806, HAMCP-766 | C1: script coverage, one true warning, coverage counters | #787 (8c46eaec) |
| HAMCP-818 | Handoff and incident inventories projected and sanitized in slices | #789 (2b72e3b0) |
| HAMCP-807, HAMCP-765 | C3: scenes with no Home Assistant configuration; labeled scene keys | #790 (ae34735e) |
| HAMCP-308, HAMCP-764 | C4: bounds disclosure; integrity audit fields | #791 (61795840) |
| HAMCP-819, HAMCP-855 | Scoped finding caps disclosed; dynamic entity selection open questions restored | #792 (0f40078b) |
| HAMCP-809 | A2: governed add-on start, stop, update and options; native `ha_get_app`; manager role (built, not enabled in 2.19: D124b) | #782 (6ae176f1) |
| HAMCP-809 | A1: add-on options design, section 7 of `HAMCP_649_ADDON_INVENTORY_MANAGEMENT_DESIGN.md` (design only, no runtime change) | #770 (4cba291c) |
| HAMCP-809 | #793 integration review round-1 fixes to the native `ha_get_app` (audit, Supervisor text sanitized); its three top-level `routing.py` hunks reverted by #796 | #795 (64d59851) |
| HAMCP-809 | D124b: 2.19 ships the beta.23 add-on surface; A2 stays in source, not registered or wired | #796 (1cce18fc) |

Not in 2.19 (owner decisions, each with its own row):
- Native add-on management (A2 enablement), the manager role and the
  secret-handling redesign, moved to 2.20 (HAMCP-860; D124b). A2's code is
  in the build but not registered or wired.
- W1, the durable trace-watch design (HAMCP-808), moved to 2.20 (D99b).
  The approved plan's outcome 3 (the design passes review and Josh
  decides) is not met in 2.19.
- G1, config-flow schema reads (HAMCP-662), moved to 2.20 (D99b).
- S1's HAMCP-779 (both mechanisms), the REST occurrence provenance and the
  rest of HAMCP-761, moved to 2.20 (D99b).
- F1: HAMCP-789 and HAMCP-797 (D106b) and HAMCP-777 with HAMCP-829
  (D109b), moved to 2.20, design first (see Known limitations).
- T1: the wall-clock assert cleanup in the CI unit suite (HAMCP-784 for
  asserts from before 2.18, HAMCP-827 for those added in 2.18) and the
  dependency YAML loop-block probe (HAMCP-785), moved to 2.20 (D121b).
  Until then the CI unit suite keeps those wall-clock bounds and can still
  flake on a slow runner; HAMCP-845 (#780) fixed two of the flakes in
  2.19.

## What changed

### Load starvation (HAMCP-801, 804, 805, 798; #778, #783, #784)

- Bulk background work runs on its own pool of 4 threads, so a large
  refresh can no longer starve DNS for `supervisor` (the HAMCP-801
  dashboard timeouts and HAMCP-804 approval 503s).
- A background dependency refresh that read no dashboards, while the
  current generation had read some, is withheld. The richer generation
  keeps serving, health reports `refresh_failed_stale_available` /
  `dashboards_unread`, and it retries after at least 60 s.
- Configuration integrity analysis and the dependency scan yield to the
  event loop in bounded slices on large houses; the output is unchanged.
  #783 reports the longest event-loop block as 150.7 ms for
  `configuration_integrity_analysis` and 244.4 ms for `index_build` in the
  Evidence-only loop-block probe on 80a42444, against 7,454 ms and
  801-909 ms (cold) in scratch measurements on the code before it. These
  are item measurements; the release Evidence runs on the final head.
- An entity attribute the integrity read never uses can no longer cause the
  whole current-state or registry inventory to be withheld when it fails
  sanitization. Values the read uses still fail closed (#783).
- Every Core authority retirement writes the audit event
  `core_authority_retired` (model `ha-core-authority-retirement-audit-v1`)
  with a closed `close_cause` (`server_closed`, `transport_error`,
  `heartbeat_timeout`, `auth_failed`, `other`), and health reports
  `recovery.last_retirement_close_cause` and `recovery.last_retirement_at`
  (#784). `heartbeat_timeout` does not occur with today's watcher, which
  sets no heartbeat; a peer "No PONG" close shows as `transport_error` or
  `server_closed`.

### Runtime evidence and health (HAMCP-781, 811, 813, 792, 814; #773, #771, #774)

- The trace-watch poller no longer stops silently when the catch-up check
  or the interval wait raises. It logs `trace_watch_catch_up_failed` or
  `trace_watch_wait_failed` (type name only) and keeps polling at the next
  interval. Full `get_server_health` `trace_watches` adds `poller_running`
  and `catch_up_failures`; `poller_running: false` while configured means
  trace watching is stopped until restart (#773).
- Compact `get_server_health` keeps why governance is pending (`status`,
  `pending_reason`, `pending_fields`, `historical_validation`), and the two
  manual-review counts are labelled: `governance.f3.manual_review_count`
  (basis `f3_materialized_children`) and
  `governance.execution_tasks.storage.manual_review_count`. One F3 apply
  that ends in manual review can add one to each (#771).
- A task record rewritten in place is now seen by the F3 active-legacy-task
  conflict check. When a task file no longer holds the task its index row
  names, an F3 apply is refused before dispatch (`preflight_rejected`,
  diagnostic `execution_task_storage_error`). Nothing is written for that
  child; on a later child of a multi-operation plan, children already
  completed stay written.
  Compact health now includes `governance.f3.dispatch_outcome_count_basis`
  (#774).

The health fields and events are listed, with their source lines, in
[`OBSERVABILITY.md`](../hass_mcp_engineering_beta/OBSERVABILITY.md) and
[`TOOL_AUDIT.md`](../TOOL_AUDIT.md).

### Leases, recovery and scenes (HAMCP-691 to 695, 834, 836, 847; #777, #779, #781, #785)

- Every Core read sits under a lease that declares it (#777); see Before
  you upgrade for the profile changes.
- Fan, power, helper value and device configuration: a recovery pass at
  the bound that cannot read the lock store now waits
  (`recovery_waiting_for_lock_lease`) instead of settling as manual review.
  The sweep and `reconcile` no longer promote a terminal manual-review
  task's rows while any of its non-hold leases is live (#779).
- Scene update: an empty or whitespace-only `device_class` on a cover or
  binary_sensor member, in the registry entry or the state, is unresolved
  and therefore protected (#781).
- Scene create and update: a cover or binary_sensor `device_class` with
  leading or trailing whitespace, such as `" garage"`, is unresolved and
  therefore protected. It is refused, not trimmed, so a padded unprotected
  class is protected too. This applies to the registry entry and the state
  on update, and to the state on create (#785).

### Sanitizer subset (HAMCP-790, 794, 761; #776)

- A response, a stored-plan re-scan or an audit field whose mapping had two
  keys reading alike after redaction no longer silently loses one entry:
  the whole mapping reads `[REDACTED:token]`, and the redaction counts
  include it. This applies to the strict sanitizer and the stored-plan
  re-scan; the response backstop `secret_set.redact_tree` already did this.
- Caller context on plans: two context keys sharing their first 64
  characters, or an int key next to its text, are now both left out.

### Radio proof and test pins (HAMCP-778, 800, 668, 812, 822, 782, 845)

- The Z-Wave and Zigbee stub lane runs on real Core in CI: Core 2026.12.2
  and 2026.11.3 (#772). As #772 reports from that CI lane, the zwave
  firmware query `controller.get_available_firmware_updates` gets
  `unknown_command` from the stub, which Core tolerates. The `get_system_health` policy scope now
  names every radio command.
- Test-only pins: the retained-task re-apply guard (#767), the Core dispatch
  gate (#775), every lane revalidate site (15 sites in 14 lane scripts;
  #769 reports 81 of 81 mutants killed), and two harness fixes (#780). `provider_matrix` rows are held to 4,000
  compact characters by test, so a page always fits (#768).

### Integrity coverage (HAMCP-802, 806, 766, 430, 483, 807, 765, 308, 764, 818, 819, 855; #786, #787, #789, #790, #791, #792)

- **Scripts (#787).** The script coverage row states what the YAML reader
  read: the stale fixed script gap is gone, and partial reads are named by
  eight closed source-level keys (see Before you upgrade), with the warning
  "script_yaml_* gaps are source-level, not attributed to any script."
  Dynamic references are counted once per location: "N dynamic
  reference(s) at N location(s), K distinct template(s)". The integrity
  script row says what `items_examined` counts. `get_configuration_definitions`
  no longer reports `definitions_in_packages_not_read` when packages were
  read in full (HAMCP-766).
- **Custom dashboard cards (#786).** Their `entity`, `entity_id` and
  `entities` keys, explicit tap, hold and double-tap actions, `visibility`
  conditions, and the reviewed Mushroom v5.4.0 (`icon_*` actions on the
  template card, `chips`) and ApexCharts v3.2.0 (`series[].entity`) shapes
  are read. Everything else stays a `custom_card_unparsed` gap with its
  `card_type` (`custom:<slug>` or `other`), so coverage stays partial while
  a custom card is present. The dependency index adds a second warning,
  "Custom cards: references were read only from their entity keys, explicit
  actions and reviewed shapes; unparsed parts by card type: …", and the
  first warning appends "; F not read" when a listed dashboard was not
  read (timeouts and budget outcomes included).
- **The unedited default dashboard (#786).** `dashboard_integrity_analysis`
  on `lovelace` with nothing saved returns complete, with 0 items and the
  header `saved_configuration`: "none; Home Assistant generates this
  dashboard from current entities", instead of refusing.
- **Scenes (#790).** A scene an integration provides is counted as
  `scene_external_configuration: N` instead of a failed item; its members
  are not exposed and none are reported. Scenes under a labeled key
  (`scene manual:`) or a labeled package key are read in Core's order, and
  `get_scene_config` finds them.
- **Bounds disclosure (#791).** Each `bounded_sources` entry names what lost
  detail and how: `bound_cause` (`field`, `kind` `value`, `aggregate` or
  `sanitized`, and for size losses the bound constant, its value and the
  observed bytes) and `extraction_reason`. Approval material does not carry
  the cause, so plan hashes are byte-identical to 2.18.
- **Integrity audit (#791).** `configuration_integrity_analysis` audit rows
  record `counts_only`, `group_by` and `severities` in validated forms; any
  other value is recorded as `unsupported`.
- **Handoff and incident inventories (#789).** They are projected to the
  keys the read uses and sanitized in 250-row slices that yield to the
  event loop. A key the read never uses no longer withholds a row.
- **Scoped finding caps (#792).** Incident correlation and handoff
  generation disclose each bound instead of dropping scoped direct
  dependency findings silently: 500 selected findings, 200 relationship
  events or handoff items, 100 integrity dynamic references, with the
  limitation ids `dependency_index_scoped_finding_limit_exceeded`,
  `configuration_integrity_scoped_finding_limit_exceeded` and
  `configuration_integrity_dynamic_reference_limit_exceeded`.
  `warnings_omitted` is now truthful on the handoff `dependency_index` and
  `incident_correlation` rows and on the incident `dependency_index` row.
  Handoffs again list each scoped dynamic entity selection as an open
  question (HAMCP-855), and a dependency evidence failure after the index
  loads shows as `dependency_index_item_projection_failed`.

### Add-on management (HAMCP-809 A2; #782, #795): built, not enabled

D124b (#796) keeps this code in source but registers no native add-on
tool, wires no native Supervisor add-on client and refuses every add-on
action but `restart` at planning, so 2.19 serves the beta.23 add-on
surface (see Current state). Nothing in this section is reachable in 2.19
except what **Visible in 2.19** lists. It records what was built, for 2.20
(HAMCP-860).

- **Governed add-on actions.** `create_addon_restart_plan` takes `action`:
  `restart` (the default, unchanged), `start`, `stop`, `update` or
  `set_addon_options`. There is no new planning tool. Each plan needs the
  owner's external approval (elevated administration, high risk) and
  `apply_change_plan`. Dispatch re-reads the add-on, refuses if it changed
  since planning, sends once with no fallback, and verifies by read-back.
  Install, uninstall, store reloads, proxy requests and arbitrary arguments
  are unreachable. Planning reads Supervisor only, so a plan can be made
  while Core is down.
- **Engineering's own add-on** is restarted only through its self-restart
  operation, bound to the process seen at planning, and is never started or
  stopped.
- **Update** needs `acknowledge_version_relation`, exactly the
  `installed_version`, `latest_version` and `version_relation` that
  `ha_get_app` reported; Engineering never reloads the add-on store. Before
  the update, Engineering asks Core for a backup of that add-on, reads its
  contents back, and sends the update only if the backup is protected and
  holds exactly that add-on at its installed version; otherwise the plan
  stops with `pre_update_backup_incomplete`. Rollback is by hand from that
  backup.
- **Options (`set_addon_options`)** writes only options that `ha_get_app`
  `include_options` shows as writable, at most 32 changes per plan. Values
  that may be credentials are never shown or written, and other options are
  kept exactly. The add-on is not restarted; the change takes effect at its
  next start. `rollback_change` plans a separately approved restore. The
  review shows before and after values; planning refuses a change whose
  review text would be cut short (`review_too_long`) or could be mistaken
  for other text (`review_unrepresentable`), and one where Supervisor would
  coerce an unchanged value (`coercion_change`). Planning runs Supervisor's
  options validation, which can send a five-character SHA-1 prefix of each
  password-typed value to api.pwnedpasswords.com when Supervisor's password
  check is on; Engineering makes no outbound call itself.
- **`ha_get_app` is native.** One Supervisor add-on list read per call,
  filtered by `slug` inside Engineering and paged by `offset` and `limit`
  (`data.next_offset`). Each add-on reports `installed_version`,
  `latest_version` and `version_relation`; `data.store_freshness` is
  `unknown`. `include_stats` samples at most 32 started add-ons on the page,
  at most 4 at a time. `include_options` (one named `slug`, offset 0) shows
  only the values the reviewed classifier allows and names each withheld
  path with its state and reason, never its value; Engineering's own add-on
  and the ha-mcp add-on are refused (`target_refused`). It makes no Core
  call.
- **Outcome.** The F3 result of an add-on action carries
  `operational_outcome`: closed codes, versions, the backup id,
  `manual_restore_required`, up to 16 mismatched paths and whether a
  rollback is available, never a value.
- **Visible in 2.19.** Three additive fields, none of which changes
  behavior (see `OBSERVABILITY.md`):
  - `get_server_health` with `detail="full"`: under
    `governance.operational_administration.operations` the five A2
    operations each have a row naming `provider_identity`
    `direct_supervisor_addon_lifecycle` (`provider_contract`
    `direct-supervisor-addon-v1`) with `provider_availability`
    `"unavailable"`, `provider_contract_status`
    `"unavailable_or_unverified"`, `fallback` `"none"`, `fallback_count`
    0 and zero counters, because no client is wired; `plans_by_type` lists
    them at 0. `restart_addon` names the ha-mcp lifecycle provider
    (`upstream_operational_lifecycle`), as in beta.23. `detail="compact"`
    has no per-operation rows.
  - Every F3 child row in an execution task (`f3_children[]`) carries
    `operational_outcome`, which is `null` in 2.19 because no add-on
    outcome is recorded.
  - `governance.f3.activated_capability_count` is 40 (35 in beta.23): the
    F3 registry lists the five A2 capabilities, which no 2.19 plan uses.

  The F3 per-operation add-on counters (`OperationalMetrics`) are internal:
  they are not in `get_server_health`, and no 2.19 path increments them.

## Known limitations

Each entry names the pull request it rests on, or the row that tracks it.

Found after release (installed acceptance, D125b; target 2.20):
- **The script dynamic-reference warning overcounts locations
  (HAMCP-862, Low).** The C1 coverage warning ("N dynamic reference(s) at
  N location(s), K distinct template(s)", #787) fills both numbers from
  one count (`dependency/service.py:46-47`, `:507`). The installed read
  reported "6 dynamic reference(s) at 6 location(s), 4 distinct
  template(s)" for 4 distinct paths: two paths were counted twice under
  different finding ids. So the Scripts entry above ("counted once per
  location") does not hold in that case. Read the paths in the findings,
  not the location count.
- **Plans stored under earlier releases count as policy drift
  (HAMCP-863, Medium; not a 2.19 regression).** The installed health read
  reported `governance.projection_failure_count` 27: 26
  `current_policy_decision_drift` and 1 superseded. 2.19 does not change
  the policy-decision hash or the evaluation of any stored operation: the
  policy version stays `f2-v3` (`governance/policy.py:89`), and the only
  `policy.py` change adds the A2 operations, which no 2.19 plan can carry.
  A drifted plan is refused with `policy_snapshot_mismatch` when it is
  read with `get_change_plan`, approved or applied; create a fresh plan
  instead of re-approving. `list_change_plans` says `partial: true` and
  lists such plans as projection failures; new plans are not affected. The
  count does not clear by itself: retention removes terminal plans 90 days
  after their last update, and a drifted plan that is not terminal may
  stay. When the drift started is not established: the beta.23 installed
  acceptance (2026-12-16) already saw 27 plans that fail projection, with
  no breakdown by reason; the first step on HAMCP-863 is a read-only
  breakdown of these plans by state and creation date.

Not delivered in 2.19 (owner decisions):
- **Durable trace watches (W1, HAMCP-808, 2.20; D99b).** The approved
  plan's outcome 3 is not met in 2.19: the design did not pass its Codex
  review (round 3 left three High findings), so nothing of W1 is in this
  build. Trace watches behave as in beta.23, plus the #773 poller fix.
- **Config-flow schema reads (G1, HAMCP-662, 2.20; D99b).** Not built in
  2.19.
- **Sanitizer (S1) ships only a subset (#776; D99b).** HAMCP-790 is
  incomplete: `secret_paths.redact_tree` still collapses two distinct
  mapping keys that redact to the same text (the strict sanitizer, the
  stored-plan re-scan and `secret_set.redact_tree` withhold the whole
  mapping instead). HAMCP-761 ships only the key-truncation class; its
  overlap and whitespace work and R746-03 move to 2.20. HAMCP-779 (both
  mechanisms: a neighbouring credential value can be missed, and
  overlapping known secrets replaced in order can leave fragments) and the
  REST occurrence provenance move to 2.20. The beta.23 entries for
  HAMCP-779 and HAMCP-761 therefore still apply.

F3 recovery and task records, status quo (HAMCP-789 and HAMCP-797 under
D106b, HAMCP-777 and HAMCP-829 under D109b; all four moved to 2.20, design
first):
- **A recovering operation whose execution history is full can block new
  applies (HAMCP-789).** Each operation's history holds at most 128 events.
  If an operation that was already sent to Home Assistant needs recovery
  after its history is full, recovery cannot record its next step. The
  server then reports execution as not ready, and new applies are refused
  until that changes. Recovery retries with a growing delay, up to 5 minutes
  between tries. 24 hours after the original dispatch, the task is moved to
  manual review. Nothing is sent to Home Assistant again on this path.
- **A recovery check during a Home Assistant restart can end in manual
  review (HAMCP-797).** If recovery tries to read back an operation while
  Home Assistant Core is restarting, the read is not made. The operation
  goes to manual review even if the change succeeded. Nothing is sent to
  Home Assistant on this path, and no stored data is damaged. After Core is
  back, a lock held for such an operation can be released once a read-back
  confirms the result. Operations that cannot be read back still have no
  release without that confirmation.
- **An unreadable legacy task record is skipped by the F3 conflict check
  (HAMCP-777).** Before an apply, the server checks for unfinished tasks
  from before Beta 20 (legacy tasks) whose locks would conflict. A legacy
  task record that cannot be read (a read error, or the file is gone) is
  left out of that check without notice. An apply can then run although that
  legacy task's restart, reload or write lock is unresolved. This needs an
  unfinished legacy task to exist. New changes no longer create legacy
  tasks. `legacy_active_task_count` under `governance.f3` in server health
  shows how many unfinished legacy tasks there are; 0 means this cannot
  happen.
- **One bad task record can stop all F3 applies, and can stop startup
  (HAMCP-829).** If a task record cannot be read, is quarantined, or does
  not match the plan that owns it, building server health can fail. When F3
  health fails, execution is reported as not ready and every F3 apply is
  refused until the record is readable again or is removed by an operator.
  If the failure happens while the server starts, startup may fail.
- All four exist in beta.23 too; none is new in 2.19. Fixes are planned for
  2.20 and will be designed first.

Load and integrity:
- **The integrity event-loop block (HAMCP-805).** E1 (#778) alone did not
  fix it: `configuration_integrity_analysis` could still hold the event
  loop for several seconds on a large house, which can repeat a
  2026-12-16-style Core authority retirement. E3 (#783) addresses it by
  projecting and slicing the inventories (see What changed). The dependency
  YAML path is not yet in the loop-block probe (HAMCP-785, moved to 2.20;
  D121b).
- **Inventory withholding narrowed to the keys a read uses (D115b).** E3
  (#783) landed: a value that fails closed in a key the integrity read never
  uses no longer withholds the whole current-state or registry inventory,
  and every value the read outputs is still screened. HAMCP-818 (#789)
  landed the same narrowing for the handoff and incident providers. The
  other readers are HAMCP-851, and the integrity and provider
  `_sanitized_inventory` is a 2.20 row. E3 and HAMCP-818 also narrow HAMCP-790's whole-mapping withholding (#776) to the
  keys the read uses: a row whose unread keys sanitize to the same text is
  no longer withheld, and no unread value is emitted.
- **Dependency index (#778).** Bulk work uses a four-thread pool. A
  background refresh that read no dashboards is withheld and retried after
  at least 60 s; first builds, explicit refreshes and expired or
  invalidated builds always publish.

Trace watches:
- **Wait-failure sleep (#773; HAMCP-831, 2.20).** After
  `trace_watch_wait_failed` the poller sleeps one full interval, with no
  one-second floor. The fields and events are documented in
  `OBSERVABILITY.md`; the code change is HAMCP-831.

Scenes and device classes:
- **Padded device classes outside scenes** (#785; HAMCP-849, 2.20;
  D112b). #785 refuses a padded class only in the two scene gateways.
  Every other device_class reader, including
  `entity_availability_exposure_planning.py` and
  `entity_metadata_planning.py`, still matches exactly, so a padded
  protected class read through them is not recognised as protected. Case
  differences (`"Garage"`) and zero-width characters are not refused
  anywhere; they match no protected class, as before.
- **Create and update can classify the same classless binary_sensor
  differently (#777, #781).** Update reads the registry class and takes no
  class as `None`, which is not protected for a binary_sensor; create takes
  no class as unresolved, which is protected. A registry `device_class` of
  `""` alone means "no override".
- **Scenes not in the entity registry stay partial** (#790). A scene the
  registry does not list, a `homeassistant`-platform scene, one with
  conflicting platforms and one with a malformed member value cannot be
  told apart from a scene whose members were not read, so the scene row
  stays partial for them.

Integrity coverage:
- **`!include_dir_named packages`** (#787; HAMCP-854, 2.20). With a
  directory literally named `packages`, the reader reads the packages node
  as partial, so such a setup still sees `definitions_in_packages_not_read`.
  The `!include` disclosure text in `get_configuration_definitions`
  ("!include targets and package contents are disclosed but never followed
  or read") predates the merged reader and was not changed.
- **Template reads** (#787). The template path still reports
  `template_read_partial`; the closed keys cover scripts only. The
  distinct-template count K is an upper bound.
- **Custom cards** (#786). Only the reviewed parts are read; nested cards
  and other shapes stay a `custom_card_unparsed` gap, so a dashboard with a
  custom card stays partial.
- **Handoff omission counts on copied rows** (#792; HAMCP-856, 2.20). The
  handoff rows copied from incident analysis (`entity_registry`,
  `entity_history`, `logbook`, `automation_traces`, `system_log`) keep 10
  warnings and 10 coverage limitations and report `warnings_omitted` and
  `coverage_limitations_omitted` as 0 even when the incident row omitted
  some. See [`HANDOFF_GENERATION.md`](HANDOFF_GENERATION.md).
- **Result-level warnings** (#792). The result's first 20 warnings can now
  include a row's 11th and later warnings, so a later row's warning may fall
  outside those 20.

Add-on management (A2 built, not enabled; D124b, #796):
- **Native add-on management is not in 2.19.** Start, stop, update,
  options, the native self-restart, the native `restart_addon` and the
  native `ha_get_app` read return in 2.20 with the manager role and the
  secret-handling redesign (HAMCP-860). Until then the add-on surface is
  beta.23's.
- **Dual-manager window (D94b): superseded by D124b.** 2.19 does not ship
  `hassio_role: manager`, so there is no window in which this add-on and
  the upstream ha-mcp add-on both hold the manager role.
- **Health lists operations that cannot run.** In `get_server_health`
  (`detail="full"`) the five A2 operations have rows under
  `governance.operational_administration.operations`, naming
  `direct_supervisor_addon_lifecycle` with `provider_availability`
  `"unavailable"`, `provider_contract_status`
  `"unavailable_or_unverified"`, `fallback` `"none"` and `fallback_count`
  0. A client that reads every operation row as plannable sees five
  operations that no 2.19 plan can carry.
- **Review findings on the dormant code.** A2-R3-01 (D117b, HAMCP-853),
  agy A1-09 and the integration review findings on the native read and
  writes listed on HAMCP-860 rest on code that 2.19 does not reach. They
  return with A2 in 2.20. A1-04 no longer applies in 2.19: with no native
  client, `restart_addon` health names the ha-mcp lifecycle provider, the
  provider every restart uses.
- **Rollback to beta.23.** No beta.24 add-on plan, task or outcome record
  constrains a rollback (see Rollback). The precondition written for an
  A2-enabled build applies again when 2.20 enables A2 (HAMCP-857,
  HAMCP-860).

Leases and recovery:
- **Config-entry reload depends on registry currency (#777).** It needs
  `core.config_entry_read`, admitted only while the signed Core registry
  authority is current. A per-profile admission basis in observability is
  a 2.20 candidate.
- **Recovery at the bound (#779).** Waiting has no distinct
  unreadable-store signal; the receipt shows only that the task is still in
  recovery. After a failed in-executor promotion, the rows
  (`home_assistant:core` included) stay held up to 30 seconds longer than
  in 2.18. The sweep reconciles only the first 8 candidates in filename
  order, so eight tasks that keep waiting can starve a ninth (HAMCP-846,
  2.20).

Task index (#774):
- A rewrite between `save`'s replace and its stamp that keeps the size and
  restores the mtime is not detected. When a task file holds another task's
  record, the child's `pre_dispatch_refusal` and the task's `last_error`
  still say `unclassified_pre_dispatch_refusal`; `diagnostic_codes` carries
  `execution_task_storage_error` (classification: HAMCP-832, 2.20).

Radio lane (#772):
- Local Core-lane runners are pinned to Core 2026.11.0 (HAMCP-825); the
  `core-release-evidence.yml` path filter does not list the new lane files
  (HAMCP-824); the read-coverage matrix prose for `system_health` does not
  mention `include_radios` (HAMCP-828). All three are 2.19 triage rows.

Audit:
- **A secret in an argument a tool does not advertise can reach the audit
  log (HAMCP-861, since beta.23).** For a tool with no dedicated audit
  shape, the gateway audit records the call's raw parameters
  (`routing.py:1665` at 1cce18fc), including keys the tool does not
  advertise and ignores, so a secret passed in such a key can be written
  to `audit.jsonl`. This is unchanged from beta.23 and broader than add-on
  management; the fix is planned for 2.20. Do not pass secrets in
  arguments a tool does not advertise.

Clients:
- **HA Admin and `provider_matrix` paging (#768).** The external HA Admin
  skill must follow the `detail_cursor` page requests; reading the matrix
  as one list misses rows once it pages.

Carried from beta.23:
- Lifted or changed by a landed item: the dashboards-on-rebuild timeouts
  (HAMCP-801, #778), Core authority retirements missing from the audit log
  (HAMCP-798, #784), task files edited on disk (HAMCP-792, #774), the
  mapping-key collision in the strict sanitizer and the stored-plan re-scan
  (HAMCP-790, in part, #776; `secret_paths.redact_tree` itself is unchanged,
  see above), the `get_system_health` policy text (HAMCP-800, #772), the
  stale script warning (HAMCP-802, #787) and scene labeled keys
  (HAMCP-765, #790).
- Not changed by a landed 2.19 item; their rows target 2.20: plan creation
  time (HAMCP-767), governance record projections (HAMCP-788),
  `list_change_plans` walk completeness (HAMCP-791) and startup time
  (HAMCP-793). Long backups (HAMCP-789) and readback in a restart window
  (HAMCP-797) are listed above.

## Evidence

The release Evidence ran on the final release head (52cc2841). The
acceptance, sections 1 and 2, binds each item pull request's merge commit
and review record. On that head:
- integration review: agy, two rounds over #793. Round 1 (14469502 to
  f339498a) found H1, H2 and H3, fixed by #795 and #794. Round 2 (delta to
  fc8b0fa2) found three Highs in A2; owner decisions D123b and D124b
  resolved them by shipping A2 dormant through #796, not by a third round.
  The follow-ups are HAMCP-857 to HAMCP-861;
- Evidence tier: passed, 11 shards, 21,821 tests run and 24 skipped, 74
  authorized protected paths (2026-12-21, 00:54 to 02:17 CST). It
  includes the house loop-block probe: the E3 and HAMCP-818 rows are within
  the hard bound; startup (22,285.6 ms) and plan creation (5,998.8 ms) are over the hard
  bound, as in 2.18 (HAMCP-793, HAMCP-767; see Known limitations);
- release pull request CI 50746644865: 21 of 21 jobs; Core evidence
  50746644857 succeeded (coverage on Core 2026.12.2, the fixture case on
  Core 2026.11.3, and the radio stub receipt on Core 2026.12.2);
- full-tier `ci.yml` dispatch 50746684333: 22 of 22 jobs, including the
  Real HA lanes on Core 2026.12.2 (current) and 2026.12.1 (rollback);
- startup comparison against beta.23: ready after startup 2 of 2 on both,
  no startup-budget hit, mean open wall time +2.7%, under the 20% gate
  (evidence only);
- readiness sweep: 3 of 3 (support window, contract matrix and Core
  evidence ready).

Publication: push publisher run 50798647853 (32 of 32 jobs),
annotated tag `v2.4.2-beta.24` (tag object c386e31c) on 713e6c03, GitHub
Release published as a prerelease on 2026-12-21 06:48:45 CST, images
`ghcr.io/jeter-1/hass-mcp-engineering-beta:2.4.2-beta.24` and
`:sha-713e6c03259868ab58eb477728c16462e6c64984` with digest
`sha256:5d0772e6a367b8ce96e082e7b351327ceca7afd3f2de38a2bedc6a288b37f1ab`,
watchdog runs 50799525000, 50804193684 and 50804283239 succeeded
(acceptance, section 3).

Installed acceptance: the Home Assistant admin session observed it
installed on Core 2026.12.2, and Josh accepted it with notes (D125b,
2026-12-21). HAMCP-801 is fixed live, L1 admits 42 runtime profiles, and
A2 is dormant as designed. F005 is not closable, and the retirement health
fields could not be tested (acceptance, section 4).

## Tool catalog

The source catalog is 118 tools (115 registered by Engineering and 3
delegated reads), the same as beta.23, as `scripts/codex-context.py` reads
it at 713e6c03 (no inconsistencies). The release pull request made no
separate CI observation of the catalog. The catalog and read-coverage
matrix pins
(`tests.test_tool_audit_catalog_counts`, `tests.test_read_coverage_matrix`)
passed in the release Evidence unit suite, and the add-on tools equal
beta.23's (D124b, #796, `tests/test_hamcp809_d124b_beta23_addons.py`).
The installed read found no native add-on start, stop, update or options
tool, and `ha_get_app` served through `upstream_read_gateway`.

## Deploy

The Home Assistant admin session observed build 713e6c03 (2.4.2-beta.24)
installed on Core 2026.12.2 (acceptance, section 4). These notes do not
record the install time or method.

## Rollback

The rollback target is 2.4.2-beta.23 (tag `v2.4.2-beta.23` on 45958a39,
image digest
`sha256:17db6ea53f26365d792697aa19d25e16d05a612ce1e303b1a68716aa12a2bbb5`).
The release pull request #793 states
rollback for the add-on operations only (below); it does not state whether
rolling back is safe for the other stored formats. The integration review
of #793 (agy, round 1, finding H3) gives a matrix of them.

### Rollback to beta.23 and the add-on operations

A2 is not enabled in 2.19 (D124b, #796), so the add-on operations put no
condition on a rollback from beta.24 to beta.23, and `AddonOutcomeStore`
and A2 records carry no rollback burden:

- beta.24 cannot plan `restart_self_addon`, `start_addon`, `stop_addon`,
  `update_addon` or `set_addon_options`. Start, stop, update and options
  are refused at planning with no plan stored. With no native client, the
  self-restart target is never resolved, so Engineering's own add-on plans
  as `restart_addon`.
- Every `restart_addon` plan names `upstream_operational_lifecycle`, the
  provider beta.23 uses.
- No add-on outcome record is written, so
  `<governance_path>/addon_outcome/` holds nothing for beta.23 to read.
- No published build enabled A2 (`main` is beta.23, which has no A2
  operation values), so no installed store holds an A2 plan, task or
  outcome record.

The rollback precondition and quarantine recovery written for these
operations (#794: an open add-on task stops beta.23, and beta.23
quarantines plans of the five new operations) held only with A2 enabled.
D124b supersedes them for 2.19. They apply again when 2.20 enables A2
(HAMCP-860); HAMCP-857 tracks downgrade safety for those tasks.

**Evidence.**

- From source at 1cce18fc: `NATIVE_ADDON_WRITES_OFFERED = False`
  (`governance/service.py:518`) and its planning refusal (`:6270`); no
  native Supervisor add-on client while it is False
  (`governance/runtime.py:190-198`); the self-restart is chosen only when
  the gateway resolves a self target, and it resolves none without that
  client (`governance/operational_lifecycle.py:544-545`).
- Tests added by #796 and run by the Fast tier of #797:
  `tests/test_hamcp809_d123b_read_only.py` (writes refused at planning on
  the direct and F3 paths with no plan stored, no add-on outcome record,
  every restart on the legacy provider, no native self-restart target) and
  `tests/test_hamcp809_d124b_beta23_addons.py` (the beta.23 add-on
  catalog, role and delegated `ha_get_app`).
- Not checked: no rollback probe was run for D124b; a live install, a real
  downgrade or re-upgrade.
