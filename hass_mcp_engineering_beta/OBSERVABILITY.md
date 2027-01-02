# v2 Beta Response, Error, Audit, and Observability Contracts

## 2.21.0 ha-mcp is retired in health and at start (HAMCP-897, HAMCP-675, HAMCP-731)

Sections below that describe `upstream_dashboard`, `upstream_read_gateway`,
`delegated_tools` or the first ha-mcp reconcile describe versions until
2.4.2-beta.25.

- **Health.** `upstream_dashboard`, `upstream_read_gateway` and
  `delegated_tools` are each exactly `{"status": "retired"}`, and
  `provider_routing.standard_ha_mcp_delegation` is `retired`. `server_info` has
  the same value for its `upstream_read_gateway` and `delegated_tools`. This is
  not a failure and raises no warning. The keys stay for readers of the old ones;
  a later release removes them.
- **`check_ha=true`** checks Home Assistant Core only. It no longer asks ha-mcp.
- **Start.** The start makes no ha-mcp reconcile and does not wait for one, so
  `/ready` never reports `initial_reconciliation_pending` for ha-mcp. The events
  `startup_phase_timing` with phase `first_reconcile` and
  `initial_reconciliation_deadline_elapsed` no longer occur.
- **Runtime record in a restart plan.** `delegated_tool_count` and
  `fallback_count` are always 0, and `upstream_version`, `upstream_protocol`,
  `upstream_catalog_fingerprint` and `upstream_admission_status` are `null`.
- **`lifecycle_provider`** in the full, restricted and section health is
  `{"status": "retired"}` too (HAMCP-898).
- **Plans stored with ha-mcp (HAMCP-898).** Records of an older version keep the
  provider they name, for example `upstream_operational_lifecycle`; no new record
  names one. Such a plan is never sent and never read back:
  - approve and apply fail with `operational_provider_unavailable` and the reason
    `operational_plan_predates_native_provider`, or
    `dashboard_plan_predates_native_save` for a dashboard save. The failure says
    `retryable: false`, because the same call can never succeed later;
  - a child that was not sent ends with `provider_not_admitted` or `plan_expired`
    and gives its locks back;
  - a child that was sent goes to manual review with the reason
    `retired_provider_unverified`. The five operations with a timed hold keep
    their lock until 24 hours after the send (`unconfirmed_24h_release`); a
    dashboard save gives it back at once.

## 2.21.0 changes to records and failures (HAMCP-860, HAMCP-858, HAMCP-857)

Source paths are under `hass_mcp_engineering_beta/ha_mcp_engineering/`. The
2.19.0 section below keeps its own release's wording.

- **`ha_get_app` is native.** Its audit record names the provider `engineering`,
  with fallback `none`. It holds the validated `slug`, `include_stats`, `offset`
  and `limit`. A refused call holds `validation: rejected`, the names of the
  known argument fields that were given, and `unknown_fields_present`; it never
  holds a refused value or an unknown field's name.
- **The reply** names `provider: engineering` and `data_providers:
  ["direct_supervisor_addon_lifecycle"]`.
- **Supervisor refusal.** HTTP 403 on the list is `permission_failure`, not an
  empty list.
- **`addon_not_found` in add-on restart planning and apply.** `source_coverage`
  names the provider that was asked: `direct_supervisor_addon_lifecycle`, and
  `unknown` when the failure carries none.
  `upstream_attempted` is `true` only when a request was made. Both values are
  in memory only; no stored record has a new field.
- **Add-on restarts are native.** The runtime always wires the Supervisor add-on
  client (`governance/runtime.py`), so a new plan for `restart_addon` or
  `restart_self_addon` names `direct_supervisor_addon_lifecycle`. A plan that an older version made with
  ha-mcp is refused (HAMCP-898, above). The full
  health rows of the add-on operations report the provider as available now.
  `start_addon`, `stop_addon`, `update_addon` and `set_addon_options` cannot be
  planned (`ADDON_ACTIONS_BEYOND_RESTART_OFFERED`, `governance/service.py`).
- **Audit record of `create_addon_restart_plan`.** The slug is in `resource_ids`
  under the shared identifier rule. `parameters` holds only: `action`
  (`restart` when none was given, one of the five known names, else `invalid`);
  `acknowledged` (whether `acknowledge_version_relation` was given);
  `expiration_minutes` when it is a whole number from 5 to 1440;
  `change_count`, capped at 33, when `changes` is a list;
  `unknown_fields_present: true` when an argument is not offered; and `plan_id`
  when a plan was made. A refused value or an unknown field's name is never
  recorded.
- **`native_addon_holds`** in `governance.f3.downgrade_inventory` counts the
  `permanent_holds` that belong to a native add-on operation, both restarts
  included. It does not change `status`. See "Before a downgrade" below.

## 2.19.0 health fields and events from landed items (HAMCP-781, HAMCP-801, HAMCP-804, HAMCP-798)

Written against `release/2.19.0` at
0f40078bc66d88ee2a22aeabd7486371dd873a44. Source paths are under
`hass_mcp_engineering_beta/ha_mcp_engineering/`; line numbers are at that
commit (none of the files cited in this section changed at 6ae176f1).
Every field is additive, and these items change no tool description or
schema. Nor does A2 in 2.19: D124b (#796) ships the beta.23 add-on
tools. Fields from items that
have not landed are added when they land.
What this section says about add-on operations describes 2.19 to 2.20; the
2.21.0 section above replaces it for the two restarts.

**Add-on operations (HAMCP-809 A2, #782; built, not enabled in 2.19,
D124b, #796).** No native add-on tool is registered, no native Supervisor
add-on client is wired (`governance/runtime.py:190-198`), and every add-on
action but `restart` is refused at planning (`NATIVE_ADDON_WRITES_OFFERED`,
`governance/service.py:518`, `:6270`). Line numbers for this entry are at
1cce18fc, the merge of #796. What health shows in 2.19:
- `get_server_health` with `detail="full"` has a row for each of
  `restart_self_addon`, `start_addon`, `stop_addon`, `update_addon` and
  `set_addon_options` under
  `governance.operational_administration.operations`, and counts them in
  `plans_by_type` (0). The operation list is
  `governance/service.py:21867-21881`; the per-operation provider fields
  are set at `:20664-20688`. None of these operations can be planned in
  2.19. `detail="compact"` has no per-operation rows.
- These five rows name `provider_identity`
  `direct_supervisor_addon_lifecycle` and `provider_contract`
  `direct-supervisor-addon-v1`. The provider's health is code-owned and
  probes nothing remote (`governance/service.py:20796-20828`,
  `providers/supervisor_addons.py:330-341`); with no client wired each row
  reports `provider_availability` `"unavailable"`,
  `provider_contract_status` `"unavailable_or_unverified"`, `fallback`
  `"none"`, `fallback_count` 0 and zero counters. `restart_addon` names the
  ha-mcp lifecycle provider (`upstream_operational_lifecycle`), as in
  beta.23.
- `governance.f3.activated_capability_count` is 40 (35 in beta.23): the F3
  registry lists the five A2 capabilities (`f3_runtime/registry.py:192-200`),
  which no 2.19 plan uses.
- F3 operational metrics carry per-operation counters
  (`f3/operational_observability.py:57-79`): `restart_self_addon`
  `identity_bindings`, `reconnect_observations`,
  `readmission_observations`; `start_addon` and `stop_addon`
  `identity_bindings`, `state_reads`; `update_addon` `identity_bindings`,
  `version_reads`, `pre_update_backups`; `set_addon_options`
  `identity_bindings`, `options_reads`. These `OperationalMetrics`
  counters are internal: they are not in `get_server_health`, and no 2.19
  path increments them.
- Every F3 child row in an execution task (`f3_children[]`) carries
  `operational_outcome` (`f3_runtime/runtime.py:8535`), which is `null` in
  2.19. The hashed `AddonOutcomeStore` under the F3 storage root (`:2493`)
  is in source but receives no record in 2.19. A2-R3-01 (HAMCP-853) returns with
  A2 in 2.20 (HAMCP-860).
- `ha_get_app` is the beta.23 delegated read; its audit record names the
  provider `upstream_read_gateway`, as in beta.23. The native
  `include_options` read is not registered.

**Trace-watch poller (HAMCP-781, #773).** Full `get_server_health` has two
new fields in `trace_watches` (`tools/compatibility.py:419` sets
`trace_watches` from `TRACE_SNAPSHOTS.watch_health()`, which includes
`health()`; `trace_snapshots/runtime.py:55-56`):
- `poller_running`: `true` only while the poller task runs. `false` while
  trace watching is configured means the poller ended, and watching is
  stopped until the add-on restarts.
- `catch_up_failures`: how many catch-up checks raised.

The poller no longer stops when its catch-up check or interval wait raises.
It logs a WARNING event and keeps polling at the next interval. The log
context names the exception type only, never its text:
- `trace_watch_catch_up_failed` (`trace_snapshots/poller.py:157`); it adds
  one to `catch_up_failures`;
- `trace_watch_wait_failed` (`trace_snapshots/poller.py:192`). After it,
  the poller sleeps one full interval with no one-second floor (HAMCP-831,
  2.20).

**Dependency index refresh and bulk executor (HAMCP-801, HAMCP-804,
#778).** The dependency index health (`get_server_health`
`dependency_analysis.index`, `health.py:223-225`, from
`dependency/runtime.py:140`) adds, at `dependency/index.py:974-978`:
- `withheld_refresh_count`: background refreshes withheld because they read
  no dashboards while the current generation had read some;
- `last_withheld_refresh`: `null`, or the last one, with `reason`,
  `dashboards_listed`, `dashboards_read`, `current_dashboards_read`,
  `dashboard_phase` and `withheld_at`;
- `bulk_executor`: `max_workers`, `in_flight` and `submitted_total` for the
  four-thread pool that bulk parses, decodes and reads use.

The YAML source profile counts `options_reads_abandoned`
(`dependency/yaml_sources.py:480` counts, `:754` reports): an options read
that started on a thread and passed its timeout. A queued read that was
cancelled before it started is not counted. The profile is
`last_build_profile.global_sources.yaml` (`dependency/provider.py:2435`,
`dependency/global_sources.py:836`). The withheld refresh, the phase timings
and the dashboard profile are described in
[`docs/ENTITY_DEPENDENCY_ANALYSIS.md`](../docs/ENTITY_DEPENDENCY_ANALYSIS.md).

**Core authority retirement (HAMCP-798, #784).** Every Core authority
retirement writes the audit event `core_authority_retired`
(`ha_core_readmission/runtime.py:134`; model
`ha-core-authority-retirement-audit-v1`, `:135`; record built at
`:1499-1514`). Its `analysis_summary` carries closed fields only: `model`,
`reason`, `close_cause`, `generation`, `admitted`, `recovery_state` and
`at`; never the detail text. `close_cause` is one of `server_closed`,
`transport_error`, `heartbeat_timeout`, `auth_failed` or `other`
(`:136-138`); any other value reads `other`. `heartbeat_timeout` does not
occur with today's watcher, which sets no heartbeat.

The `recovery` object of `home_assistant_core_authority` (`health.py:212`;
`ha_core_readmission/runtime.py:2423` and `:2447`) adds
`last_retirement_close_cause` and `last_retirement_at`
(`ha_core_readmission/runtime.py:2384-2385`), set at each retirement
(`:1450-1451`). The recovery design is in
[`docs/HAMCP_215_CORE_AUTHORITY_RECOVERY_DESIGN.md`](../docs/HAMCP_215_CORE_AUTHORITY_RECOVERY_DESIGN.md).

**Integrity analysis audit parameters (HAMCP-764, #791).** A
`configuration_integrity_analysis` audit row records `counts_only`,
`group_by` and `severities` when they are passed, in validated forms only
(`routing.py:266-307`, applied at `:1778`): `counts_only` only as a boolean,
`group_by` only as a supported value or `""`, and `severities`, when a list,
filtered to the supported severities in their declared order. Any other
`counts_only` or `group_by` value, including a string `"true"`, and a
`severities` value that is not a list are recorded as `"unsupported"` and
never copied. Before 2.19 a `counts_only` read was
audited like a findings page. The output value changes of the integrity
coverage items are listed in [`TOOL_AUDIT.md`](../TOOL_AUDIT.md).

## 2.19.0 compact health: pending governance and manual-review counts (HAMCP-811, HAMCP-813)

`get_server_health(detail="compact")` now keeps why governance is pending.
While the startup historical validation runs (HAMCP-097), compact governance
carries `status: "pending"`, `pending_reason`, `pending_fields` and the whole
`historical_validation` object (state, counts and `waited_ms`; no paths or
record content). Every pending field it keeps is `null`, as in full. A
complete summary has no `status`, `pending_reason` or `pending_fields`, so
compact has none either; `historical_validation` is always kept.

Two counts are named `manual_review_count`. They count different records:

- `governance.f3.manual_review_count`, labelled by
  `governance.f3.manual_review_count_basis: "f3_materialized_children"`:
  materialized F3 child executions whose outcome is
  `manual_review_required`.
- `governance.execution_tasks.storage.manual_review_count`: every
  execution-task record in `manual_review_required`, F3 parents and legacy
  tasks alike.

One F3 apply that ends in manual review can therefore add one to each. Only
the F3 count has a basis field; it is in full and compact, and compact also
keeps the storage count, whose path names what it counts. No counter
was added and no value changed. Compact remains a projection of full: every
value it carries is full's value at the same path. The tool description is
unchanged.

## 2.19.0 task-index rewrites and F3 dispatch-outcome basis (HAMCP-792, HAMCP-814)

The execution-task navigation index now notices a task record rewritten in
place (same file, no rename). Each index row keeps the file's inode, size,
mtime and ctime from just before it was read. A row for a record the store has
just saved takes its stamp right after the save, and only when the file at the
path is still the one written (same inode, size and mtime); otherwise the row
has no stamp and its record is read again at the next check. A rewrite between
the save's rename and that check which keeps the size and restores the mtime is
not detected.

Only `indexed_tasks` checks stamps. When a caller asks it for only some rows
(for example, nonterminal tasks for the F3 legacy-conflict check), each row it
leaves out is checked with one `stat`. If the stamp moved, the record is read
again and the row follows it; a record that no longer loads is quarantined, as
`list` does. A record read this way must still be its row's task and plan;
otherwise the store raises "Execution-task record identity changed", as paged
task listing already did. Other index readers (selected listings, the
nonterminal, F3 and manual-review id lists, uniqueness checks, navigation
metrics and cleanup) do not check stamps.

Three consequences are visible:

- An F3 apply whose legacy-conflict check meets that error refuses the child
  before dispatch. The child ends `preflight_rejected` with the diagnostic code
  `execution_task_storage_error`. On a plan's first child the task ends
  `failed_pre_dispatch` and nothing is written; on a later child of a
  multi-operation plan only that child is refused, and children already
  completed stay written. `pre_dispatch_refusal` and the stored `last_error`
  still classify this refusal as `unclassified_pre_dispatch_refusal`
  (`adapter_preflight`); the diagnostic code is the reliable signal
  (classification is tracked as HAMCP-832).
- The F3 runtime's own health (`governance.f3` when health is not collected)
  then reports `dispatch_outcome_counts` as `null`, not zero, and
  `dispatch_outcome_count_basis` as `"unavailable_task_storage_error"`.
  Readiness does not fault for this. The normal basis is unchanged:
  `"f3_parent_aggregate_phase"`. `dispatch_outcome_count_basis` is now also in
  compact `get_server_health` (`governance.f3`), but `get_server_health` reads
  collected health (`async_health_summary`), which this release does not
  change: a task-storage error there raises `execution_task_storage_error` and
  faults F3 readiness, so it does not report
  `"unavailable_task_storage_error"`.
- The governance summary's `execution_tasks.dispatch_outcome_count_basis`
  is then `"legacy_tasks_only_f3_unavailable"`: its outcome counts cover
  legacy tasks only. With F3 counts available it stays
  `"parent_aggregate_phase"`, and without an F3 runtime `"legacy_tasks_only"`.
  Since HAMCP-829 a cold `health_summary` that meets one unusable plan or task
  answers too, with `status: "degraded"`; see "One stored record that cannot be
  used". It still raises when two records claim the same plan.

## 2.18.0 `list_change_plans` projection index (HAMCP-738)

`list_change_plans` never rebuilds a stale plan index while it answers a tool
call: at about 450 plans that rebuild held the event loop for about 14 s. The
page is served at once from the last published index, and one background job
rebuilds it. Every returned row is still read from its stored record and
checked, as before; only the result-set failure fields and the candidate list
can be out of date. Every response carries an additive `projection_index`
object:

- `status`: `"current"` when the page came from a current index, or
  `"rebuilding"` when it came from the last published one while the job runs.
  A job that cannot finish (the store kept changing, or a record could not be
  checked) leaves the last published index in use and the status
  `"rebuilding"`; the next call after 30 s starts a new job.
- `published_at_rebuild`: how many times this process has published the
  projection index. It changes when a rebuild publishes.
- `vanished_candidates` (on a `"rebuilding"` page only): candidates on this
  page whose record had gone since the index was published. They are skipped,
  not returned, and do not fail the call.

A page built in slices, which lets the event loop run inside and between rows,
re-checks each record after each pause inside its row (one after the record is
read, one after its full stored-record check). If the record was moved,
quarantined, retired or rewritten, or the store changed generation, during a
pause, the row is dropped rather than finished from the copy read before it.
After the walk's last pause, every row already on the page is checked the same
way and dropped if its record changed after it was added. If a plan joined or
left the list during the walk, the page is not complete either: the page says
`"rebuilding"` when the index is no longer current, and otherwise counts each
such plan. The page then carries `moved_candidates` (the number of plans that
moved during the walk: rows dropped, plus plans that joined or left the list)
and `partial: true`; call again for a fresh page. `"current"` with
`partial: false` means nothing moved while the page was built.

`partial: true` also covers a stale failure set: it is true when any plan fails
its projection check, as before, and also whenever `projection_index.status` is
`"rebuilding"`, because `projection_failures`, `projection_failure_count` and
`projection_failures_truncated` then come from the last published index plus
the failures found on this page. While rebuilding, a plan created since the
last publish may be missing from the list and `total`; call again once the
status is `"current"`. A caller without a running event loop still rebuilds in
the call and always sees `"current"`.

The Ingress stuck-records page (`GET /records`) never starts the rebuild job,
never writes, and never reads every stored plan to replace a stale index. While
the index is stale its "Plans that could not be projected" section lists no
plans and says why: "Rebuilding" while the background job runs, otherwise
"Index stale; the next plan list rebuilds it". Execution tasks are listed as
before. If the list cannot be built at all, the page answers 503 and says only
that the stuck-record list could not be built and that health reports the
cause. Health itself still refreshes the index before it counts stuck plans.

## 2.16.0 `list_change_plans` lists projection failures once (HAMCP-633)

The failures belong to the result set, not to a page. The first page (no
cursor) lists the `projection_failures` rows; a later page returns
`projection_failures: []` with `projection_failures_listed_on_this_page: false`,
and still carries the result-set `projection_failure_count` and `partial=true`.
Read the rows from the first page. `projection_failures_truncated` on that page
is true when more than 20 plans fail (the list cap,
`MAX_PLAN_PROJECTION_FAILURES`); the health fields use a separate cap of eight.

## 2.12.0 build trace watch lifetime and notice (HAMCP-546)

All fields below are computed at runtime. No stored watch key changes.

- **Watch rows** add four fields:
  - `warning_window_hours`: the warning window for this watch's current term;
  - `ring_size`: the automation's runs ring;
  - `ring_size_source`: `trace_config`, read from the newest fetched detail,
    stored or not, or `assumed_default` (5) before the first fetched detail or
    after a restart;
  - `unreadable_evicted_count`: unreadable records removed first, counted
    since Engineering started.
- **Watch `list`** adds `counter_scopes` (what each counter covers and when
  it resets), `limits.default_duration_hours` (168) and `watch_notice`. The
  lifecycle block's `warning_window_hours` reports the cap, 168.
- **`watch_notice`** is present only while a watch is in its warning window
  or has lapsed in the last 7 days. Its fields:
  - `expiring_count`, `soonest_hours_left`, `lapsed_count` and `items_total`;
  - `items`, at most 10, soonest expiry first, then the newest lapsed;
  - `renew_with`.

  An expiring item has `automation_id`, `status`, `expires_at`,
  `hours_left` and `window_hours`. A lapsed item has `automation_id`,
  `status`, `reason` and `expired_at`.

  The notice (`watch_notice`) appears on `list_trace_snapshots`,
  `list_automation_traces` and the watch `list` action in the response data,
  on `capture_automation_trace`, `get_trace_snapshot` and both
  `get_automation_trace` views in the reply metadata, and in
  `get_server_health` as `trace_watches.watch_notice`. It is absent while no
  watch is expiring or lapsed.
  The same two events, a watch entering its warning window and a watch
  lapsing as `expired`, each send one best-effort mobile push per term
  (`notify_trace_watch`); a push that fails does not change the notice,
  the audit row or the watch, and is counted in the `trace_watch_*`
  notification counters and `last_trace_watch_failure_category`.
- **Audit.** A watch entering its warning window writes one best-effort
  `trace_watch_expiring` row per term. The row has `tool_name`
  `set_automation_trace_watch`, `result_status` `expiring`, `watch_id`,
  `automation_id`, `expires_at` and `window_hours`. A row that fails to
  write is tried again on the next tick. A restart can write it again.
- **Log.** Each written row also logs one INFO `trace_watch_expiring` event
  with `watch_id`, `window_hours` and `expires_at`.

## 2.6.0 build startup readiness, phase timing and log timestamps (HAMCP-350)

- **Bounded startup wait (until 2.20).** With ha-mcp configured, authenticated MCP traffic
  waits at most 20 seconds after the MCP listener starts for the first ha-mcp
  reconcile ([`ADR-006`](../docs/architecture/ADR-006-CONTRACT-LEVEL-UPSTREAM-COMPATIBILITY.md),
  Recovery and reprobe cadence). `/ready` adds two booleans:
  `initial_reconciliation_deadline_elapsed` and `accepting_mcp_requests`.
  `ready` and `status` keep their meaning: HTTP 503 with
  `status=initial_reconciliation_pending` until the first reconcile returns.
- **Delegated tool status (until 2.20).** `server_info` and `get_server_health` add
  `delegated_tools`: `configured`, `admitted`, `admitted_tool_count`,
  `reconciliation_status` and `notice`. While ha-mcp is configured but no
  delegated tool is admitted, `notice` is fixed text saying that only
  Engineering-native tools are available, that Engineering keeps retrying,
  and that a new MCP client session is needed after admission. Otherwise it
  is `null`. It never carries a URL, host, path or upstream detail.
- **Startup phase timing.** Each phase logs one `startup_phase_timing` event
  with `phase` (`store_load`, `core_boot`, `f3_recovery`, `listener_start`,
  `first_reconcile`), `outcome` (`completed`, `skipped`, `failed`,
  `cancelled`) and `duration_ms`. `completed` and `skipped` log at INFO, the
  others at WARNING. `first_reconcile` also reports
  `readiness_deadline_elapsed` and the bounded `reconciliation_status`. When
  the 20-second limit passes first, a WARNING
  `initial_reconciliation_deadline_elapsed` event is logged. No event carries
  exception text.
- **Log timestamps.** Every log line starts with, or carries, an ISO-8601 UTC
  time with milliseconds (`2026-11-09T21:00:36.590Z`): the JSON `timestamp`
  field of Engineering's structured lines (added after sanitization, from the
  record time), and a leading timestamp on uvicorn's default and access lines
  and on root-logger lines such as the MCP SDK's. Engineering replaces the
  root logger's import-time handler with one timestamped handler on the
  stream-guarded stderr; the root level and filters are unchanged.

## 2.4.1-beta.52 incremental governance health (HAMCP-097)

`get_server_health(check_ha=false)` no longer re-decodes and re-projects
the whole retained plan and task history on every call: an unchanged
terminal record is not decoded or re-projected, and k changed records cost
k re-projections. Total cost is still history-dependent. Every call still
reads and hashes every record and rebuilds the overlay and snapshot, so
warm cost grows with retained history. The retained benchmark
(`docs/evidence/hamcp097-health-benchmark/`) times the governance
component `service.async_health_summary`, not end-to-end MCP latency. Its
first call after 5 changes is 714 ms at 1x (501 plans) and 1,739 ms at
x4cap (1,226 plans and 1,024 tasks, 2.45 times 1x, not a full 4x store),
above the 1.5 s warm SLO. Josh accepted that miss on 2026-10-31;
HAMCP-259 (Medium) tracks the remaining scaling. The release notes give
every measured value. Every governance field is identical to the full
projection once startup validation has completed.

**What is reused.** Four process-memory entries are reused, and nothing
is persisted:

- A decoded terminal plan or task record. It is reused only when the
  canonical path, `(st_ino, st_size, st_mtime_ns)` and SHA-256 of the
  bytes read on *this* call equal those it was decoded from. This is the
  same key as the safety-verdict cache. Health still reads, stats and
  hashes every record on every call; only JSON decoding and model
  construction are skipped. Active (non-terminal) records are always
  decoded afresh.
- A terminal plan's projection outcome. It is keyed by that plan's proof,
  its task's proof (or its absence) and the detector context. The
  classified outcomes recorded when it was computed are replayed on reuse.
- A terminal plan's approval actionability, used when the summary is
  reassembled. It is keyed by that plan's proof, the proofs of every task
  it owns and the detector context. It is replayed only when no
  quarantined task file may belong to the plan. If the quarantine
  directory cannot be listed, every plan is evaluated against storage.
- The assembled summary. It is reused only when every proof and active
  input is unchanged, the clock is still before the next lifecycle
  deadline, and no quarantine changed. Its key includes the sorted
  `*.corrupt` listings of the plan, operational and task quarantine
  directories and each repository's quarantine generation, which every
  quarantine and every plan-restoration pass increments. If a quarantine
  directory cannot be listed, the summary is rebuilt.

All four are discarded on `deep_storage_audit=true`, on
`deep_audit_plan_store`, and on any storage, governance or unexpected
error during a scan. The next call then decodes afresh. Approval, apply,
rollback and every other authorization path read persisted records
exactly as before and never consult these entries. Assembly reuse does
not increment `health_cache_hit_count`.

**Counters.** `governance.plan_store_scaling.incremental_health_index`
reports:

- `scope` (`process_memory_only`), `persisted` (false), `key`,
  `authoritative_reads_use_index` (false) and `terminal_records_only`;
- `plan_records` and `task_records`: `{entries, hits, misses,
  invalidations, discards}`. An invalidation is a reused path whose bytes
  changed, or a record that disappeared;
- `projection_entries` and `actionable_entries`;
- `last_run`: `{mode, projection_hits, projection_misses,
  projection_invalidations, assembly, actionable_hits,
  actionable_misses}`. `mode` is `incremental`, `deep_rescan` or
  `startup_validation`; `assembly` is `reused`, `rebuilt` or (startup
  validation only) `deferred`. The actionable counters are 0 when the
  assembly is reused;
- `totals`: `{projection_hits, projection_misses,
  projection_invalidations, assembly_reuses, assembly_rebuilds,
  discards}`.

The existing `plan_store_scaling.hot_paths.governance_health` reports
`terminal_plan_records_deserialized` and
`terminal_task_records_deserialized` for the last call. A warm call with
no record change reports 0 for both.

**Startup historical validation.** After strict startup recovery, the
add-on starts the historical validation in the background. It runs the
same snapshot, persisted-record safety detector and terminal projection
as a health call. It persists no lifecycle transition: a plan whose
transition would persist (for example a due expiry) is deferred to the
next health call. The exception is the run in one piece, which follows
five runs in a row that a change overtook: like the start before 2.22.0,
it saves an expiry that is due. Like every scan, each run still
quarantines a corrupt record it meets. `governance.historical_validation` reports:

- `state`: `not_started`, `in_progress`, `complete`, `failed` or
  `cancelled`;
- `trigger`, `elapsed_ms`, `plans_validated`, `tasks_collected`,
  `deferred_lifecycle_plans`, `assembly_prewarmed` and
  `failure_category` (a bounded error code or exception class name);
- `scope` (`startup_background`) and `wait_budget_ms` (3000);
- `writes`: `corrupt_record_quarantine` when a corrupt record was
  moved to quarantine or, if the move failed, removed while validation
  ran, otherwise `none`;
- `failed_writes`: `corrupt_record_quarantine` when both the move and
  the removal of a corrupt record failed, otherwise `none`. Such a
  record stays in place, is not counted as a write, and health keeps
  failing closed on it;
- `lifecycle_writes`: `due_expiry` once a run in one piece has saved, or
  tried to save, an expiry that was due, otherwise `none`;
- `quarantined_records`: `{plans, tasks}`, the records actually moved
  or removed; `quarantine_failures`: `{plans, tasks}`, the records whose
  move and removal both failed; `quarantine_outcomes`: the same counts
  split into `moved`, `removed` and `failed`. All count quarantines by
  any caller while validation ran and freeze when it ends. They hold
  counts only, never a plan ID, path, error or record content.

**Truthful in-progress answer.** While validation is in progress, a
health call waits at most `wait_budget_ms`. If validation is still
running, the governance summary has:

- `status: "pending"` and
  `pending_reason: "historical_validation_in_progress"`;
- every history-derived field set to `null` and listed in
  `pending_fields`;
- `historical_validation` with `waited_ms`.

Only process-live fields (`active_apply_operations`,
`plan_store_scaling`) and build-time constants are filled in. The
constants are `enabled`, `external_approval_enabled`,
`ingress_approval_ui_configured`, `approval_authority_version`,
`projection_failure_category_model`, and the fixed `f3` "unavailable"
descriptor when no F3 runtime is composed. No count is reported before it
is validated. `deep_storage_audit=true` always waits for validation to
finish and then performs its full rescan. A failed or cancelled
validation does not block health: the next call performs the ordinary
full scan.

## 2.4.1-beta.49 health warning classification (HAMCP-198, HAMCP-120)

**Projection-failure identification.** `get_server_health.governance` adds
three fields next to the unchanged `projection_failure_count` and
`projection_failure_warning`:

- `projection_failures`: at most eight rows `{plan_id, category}`, ordered
  by plan ID;
- `projection_failures_truncated`: true when more than eight plans fail;
- `projection_failure_category_model`:
  `hamcp198-projection-failure-category-v1`.

`category` names the first failing check, in this order, from a fixed
vocabulary:

1. `policy_subject_hash_not_reproducible`
2. `policy_decision_hash_not_reproducible`
3. `approval_policy_binding_mismatch`
4. `historical_profile_approval_mismatch` (a reviewed historical profile
   rejected only by its approval bundle)
5. `approval_authority_version_mismatch`, `approval_principal_mismatch`,
   `approval_sequence_inconsistent`
6. `current_policy_decision_drift` (stored `f2-v3` decision differs from
   current evaluation)
7. `superseded_policy_decision_drift` (stored `f2-v1`/`f2-v2` decision that
   its own evaluator does not reproduce and no reviewed profile matches)
8. `policy_snapshot_binding_mismatch` (the snapshot reproduces; a later
   binding such as the safety-critical projection does not)
9. `category_unavailable` (the record could not be examined)

Rows carry only the plan ID and the category: no configuration, hash,
reason code, exception text or other record content. Only the listed plans
are examined. Diagnosis never changes a projection outcome: the plan stays
`projection_failed`, its reads still fail closed, the warning stays lit, and
nothing is admitted, rewritten, approved or dispatched.

**Reviewed-tool accounting.** `upstream_read_gateway.reviewed_tool_accounting_valid`
now uses the HAMCP-162 optional reviewed-tool model, superseding design
decision D3, and decides by names, not counts. It is true only when all of
these hold:
- every reviewed name (each stock policy entry and each bound optional
  reviewed tool) is advertised, and no advertised name occurs twice;
- nothing is missing and nothing is unreviewed (including a malformed
  catalog entry);
- neither prohibited optional sibling has drifted
  (`optional_sibling_drift` is empty);
- every optional tool has a recognized state: `optional_absent` only when
  not advertised; for an advertised reader `admitted`, `held`,
  `withheld:<reason>` or `quarantined:<reason>`; for an advertised sibling
  `prohibited_withheld`.

A missing tool balanced by a duplicate therefore keeps it false.
`optional_reviewed_accounting_valid` keeps its HAMCP-162 meaning (the policy
plus bound optional names equal the advertised count, and nothing is
unreviewed), so it can be true where the reviewed flag is false. Neither
flag gates admission, routing or exposure. `reviewed_policy_entry_count` and
`reviewed_accounted_tool_count` keep their stock meaning.

**Manual review is not reclassified.** `tasks_manual_review` and
`manual_review_terminalization_count` count terminal `manual_review_required`
tasks. No stored field or supported operator action distinguishes an open
case from a reviewed historical one, so health keeps counting them. By
Josh's decision the warning stays lit; an operator acknowledgment workflow
is tracked separately (HAMCP-253).

## Source-only Alarmo inspection

Fixed-cardinality inspection read, partial, refusal, timeout, response-byte and
known-omission counters contain no resource-valued labels. Provider dispatch is
recorded only for an attempted transport call. Tool audit retains safe source
kinds/status/counts, durations, profile, limit and cursor-present indication;
it excludes targets, entity IDs, raw cursors, payloads, unknown argument names
and provider exception strings. Unknown omission totals are not presented as
exact zeros. Snapshot continuation performs zero HA reads. See
[the integration inspection contract](../docs/INTEGRATION_INSPECTION.md).

## 2.2.0-beta.15 lifecycle add-on response evidence

Lifecycle health identifies the exact selected compatibility entry, observed
upstream version and protocol, lifecycle add-on response-contract model, and
reviewed envelope variant. A response-contract failure exposes only bounded
expected/observed cardinality, missing or invalid semantic paths, identity
mismatch field names, and a truncation flag. It never publishes response
values, full inventory, translations, options, unrelated add-on identities,
exception strings, tokens, or credential-bearing URLs. Dispatch and fallback
counters remain explicit.

Exact 8.0.0 reports model
`ha-mcp-lifecycle-addon-structured-content-v1` and envelope
`mcp-direct-structured-content-v1`. Exact 7.14.1 and 7.14.2 retain the bounded
text model. Unsupported release/protocol/model combinations and incomplete or
ambiguous responses fail closed before plan creation.

## 2.2.0-beta.14 special-provider admission evidence

Backup and lifecycle health retain the exact selected compatibility entry,
observed upstream name and version, protocol, release runtime model, expected
and observed tool counts, reviewed standalone and observed raw catalog
fingerprints, normalized aggregate identity, bounded component mismatch
counts, and bounded changed tool/component names. Raw fingerprints remain
diagnostic and do not replace the shared exact-release per-tool admission
result. Dispatch and fallback counters remain explicit.

Dashboard health retains its contract/attestation family, selected entry,
attested and observed versions, input, security, and runtime expected/observed
fingerprints, policy-projection model, normalized runtime fingerprint, bounded
differing paths, and precise failure category without raw descriptor or policy
values. Recognized nested transport errors keep a bounded category; only an
unknown-only exception group is classified as `internal_error`.

## 2.2.0-beta.12 runtime-contract evidence

A quarantined read reports compatibility aliases plus separate ordinary
`expected_contract_fingerprint` and `observed_contract_fingerprint`, separate
`expected_runtime_contract_fingerprint` and
`observed_runtime_contract_fingerprint`, the explicit runtime fingerprint
model, bounded reviewed JSON-pointer differences, and a sanitized summary.
Descriptor values are not emitted. A runtime failure can therefore show equal
ordinary hashes while identifying the distinct failed runtime surface.

Catalog health separately reports reviewed and observed operational catalog
fingerprints and their model, reviewed and observed strict full-contract
fingerprints and the strict model, and bounded changed-field counts. Raw
catalog and strict fingerprints remain diagnostic evidence; exact admission
continues to come from per-tool reviewed contracts. Exact 8.0.0 add-on policy
state produces three changed raw member paths across 78 tools because `rules`
remains `0` in both artifacts. Its validated operational runtime model covers
all four dynamic values—`deployment`, `enabled`, `live` and `rules`—and admits
the reviewed 24 reads.

## 2.2.0-beta.11 restart and upstream compatibility evidence

`operational_administration.restart_reconciliation` reports bounded current
activity, the active plan/task identity, operation, state, attempts, last and
next timestamps, backoff, evidence deadline, last result, pending eligible and
backoff counts, terminalized/expired totals, expensive probes and avoided
probes, cheap-gate rejections, single-flight collisions, manual-review
terminalizations, and failures. When inactive, `active=false` and the plan and
task identifiers are null; prior active identifiers are never retained.

Upstream health distinguishes exact 7.14.2 and 8.0.0 admission from an unknown
8.x release and from catalog, schema, description-semantic, annotation,
output-contract, or runtime-contract mismatch. Under exact 8.0.0, 78 tools are
reviewed, 24 reads are admitted, and two reads are held for canary. Held tools
are accounted and intentionally unavailable, not missing or unreviewed. Static
review and outstanding live-canary state remain explicit; fallback remains
zero.

## 2.2.0-beta.10 legacy expired-plan projection

Exact contract-v1 prohibited/expired automation records written through the
Beta 6 legacy writer use the same terminal public projection and reconciled
policy-class accounting as current and contract-v2 historical prohibited
records. They increment `plans_by_policy_class.prohibited` and
`prohibited_policy_decisions` and remain absent from every pending, challenge,
Ingress, external-approval, and handoff-authorization counter.

The recognition profile accepts only either complete historical event sequence
and no authority or execution evidence. It does not make expiry a generic
non-execution event. Detail, list, health, startup, Ingress, and handoff reads
remain byte-preserving. Unrecognized records continue through Beta 9's bounded
`projection_failed` accounting and partial-list contract; systemic storage and
task-store failures remain top-level failures.

## 2.2.0-beta.9 prohibited-plan projection accounting

Validated contract-v2 Beta 6 prohibited plans whose legacy lifecycle was
changed by same-target supersession are counted under
`plans_by_policy_class.prohibited` and `prohibited_policy_decisions`. They are
excluded from awaiting, required, pending challenge, Ingress, external
approval, and handoff authorization work. Health derives this from the same
strict effective-prohibited predicate used by plan detail and inventory. Reads
and startup do not rewrite the record.

An individually loaded plan that fails bounded governance projection is counted
under `plans_by_policy_class.projection_failed` and increments
`projection_failure_count`; `projection_failure_warning` is populated and
`policy_class_accounting_valid` verifies that every loaded plan belongs to
exactly one policy bucket. Projection failures remain non-actionable and do not
enter any pending counter. List responses retain valid projections and expose
bounded `projection_failures`, their total count, truncation, and `partial=true`.
Since HAMCP-830 a plan whose own stored plan or task cannot be used is such a row
too, also when it was set aside at the start. In a list the
row's `error_code` is the storage error; in health its `category` is
`category_unavailable`. The row holds no text of the plan. Systemic repository or task-storage
failure remains a top-level failure.

## 2.2.0-beta.7 configuration-provider response truth

Configuration execution records transport receipt independently from provider
success and desired-state verification. A completed HTTP response—including an
empty success or a received error—or a WebSocket response frame records
`response_received=true` with `response_recorded_at`. A connection failure,
timeout, reset, or process interruption before any known response leaves the
field false. Readback never supplies or backfills transport evidence.

The bounded provider attempt and verification summary project the same durable
receipt fact. They retain no response body, headers, credentials, target
configuration, or administrator identity. Historical schema-v1 tasks remain
readable exactly as persisted and are not heuristically rewritten.

## 2.2.0-beta.2 provider-response and duplicate-counter truth

`provider_response_recorded` means the original provider invocation returned a
response to the execution path and that response receipt was durably recorded.
Successful readback, process-identity change, startup reconciliation, or a
terminal verified outcome does not imply provider response receipt.

For each operational plan, `apply_attempts` and
`no_blind_redispatch_preventions` reconcile two persistent projections:
governance plan events retained for compatibility and schema-v1 execution-task
events. Health counts distinct persisted invocations: matching request IDs
across plan and task projections count once, different request IDs count
separately, and anonymous legacy plan events count separately only when their
timestamp precedes task creation. Anonymous durable task events retain their
event-sequence identity. Taskless historical plans keep their legacy event
count. This includes a durable backup `duplicate_apply_prevented` event that
has no legacy plan event, avoids double counting task-era projections, and
remains stable across health reads and process rehydration.

Rejected calls that do not reach eligible task preflight remain excluded.
Provider dispatch, request, success, and verification counters are not
incremented by terminal-task reuse.

## 2.2.0-beta.1 durable execution-task health

`get_server_health.operational_administration.execution_tasks` separates three
counter families:

- current materialized state: `active_tasks_by_state`,
  `nonterminal_tasks`, `tasks_verifying`, and `tasks_manual_review`;
- retained persistent history: `tasks_created`, `verified_successes`,
  `failed_pre_dispatch`, `failed_post_dispatch`, `cancellations`,
  `manual_review_outcomes`, and `no_blind_redispatch_preventions`; and
- current-process storage/recovery activity: `rehydration_attempts`,
  `reconciliation_runs`, `event_write_failures`, and
  `materialization_failures`.

Persistent history covers task records retained by the existing 90-day
governance policy; it is not an all-time external telemetry store. Process
counters reset with the Engineering process. Current-state counts are derived
from validated materialized tasks at read time.

The nested task storage summary reports configured/healthy state, namespace,
record and bounded event counts, corruption and write counts, retention, and
manual-review records. `last_task_failure_category` is bounded. It never
contains credentials, raw provider responses, full endpoints, approval
principals, or unredacted payloads.

Task audit events cover creation, approval-consumption projection, dispatch
boundary, provider response, verification, cancellation, duplicate-apply
prevention, manual review, and terminal completion. They use
`access=write`, `operation_class=execution_task_lifecycle`, bounded task/plan
references, and zero-fallback attribution. Existing plan and operational audit
events remain unchanged.

## Dev15 contract-level compatibility health

Dev15 separates upstream version evidence, per-tool compatibility, dashboard
admission, and operational reachability. The active decision is
[`ADR-006`](../docs/architecture/ADR-006-CONTRACT-LEVEL-UPSTREAM-COMPATIBILITY.md);
the release-specific sections below remain historical evidence for the fields
they introduced.

`/health` remains process liveness. The separate bounded `/ready` response
contains only `ready`, `initial_reconciliation_required`,
`initial_reconciliation_complete`, and
`status=ready|initial_reconciliation_pending` (HAMCP-350 adds
`initial_reconciliation_deadline_elapsed` and `accepting_mcp_requests`). When
upstream is configured, `/ready` returns HTTP 503 until
`reconcile_until_initialized` returns its first stable or terminal result.
Authenticated MCP traffic returns HTTP 503 for the same period, but for at
most 20 seconds after the MCP listener starts. An unconfigured gateway reports
ready immediately for its truthful static catalog.

`get_server_health.upstream_read_gateway` reports:

- `version_status=reviewed_exact|rejected_unreviewed|rejected_identity|rejected_protocol|not_observed`
  beside the bounded reviewed and observed versions;
- `observed_upstream_server_name`, `observed_upstream_server_version`,
  `observed_protocol_version`, and
  `observed_identity_status=accepted|rejected|not_observed`;
- `compatibility_status=exact|partial|incompatible|reconciling|unavailable`;
- reviewed automatic-read, exact-matched, dynamically exposed, missing,
  quarantined, and unreviewed observed counts;
- `schema_mismatch_count`, `description_semantics_mismatch_count`,
  `annotation_mismatch_count`, `output_contract_mismatch_count`, and
  `runtime_contract_mismatch_count`;
- `description_semantics_mismatch_count` specifically counts exact bounded
  full-runtime-description fingerprint mismatches; raw descriptions are never
  emitted;
- `annotation_mismatch_count` covers exact runtime safety-hint presence/value
  fingerprint drift; raw upstream annotation objects are never emitted;
- `output_contract_mismatch_count` covers missing, invalid, or changed runtime
  output schemas and reports only bounded contract fingerprints;
- bounded quarantine entries containing only tool identity, a stable reason,
  and expected/observed contract fingerprints;
- fast transport-startup `retry_count`, `next_retry_delay_seconds`, and
  `reconciliation_status` separately from
  `compatibility_reprobe_interval_seconds`,
  `last_compatibility_reprobe_at`, `next_compatibility_reprobe_at`, and
  `compatibility_reprobe_status`; and
- `writes_allowed=false`, `direct_ha_fallback_allowed=false`, and zero fallback
  authority.

The reviewed automatic-read accounting remains internally complete:

```text
exact matched + missing + quarantined = reviewed automatic reads
```

`exact` means all 26 reviewed reads match under the compiled exact 7.14.1
release/profile. `partial` means at least one remains usable while another is
missing or quarantined. `incompatible` means an authorized stable catalog was
evaluated but no reviewed read is safe. `reconciling` means a bounded catalog
reconciliation is in progress. `unavailable` means the endpoint is
unconfigured, identity/protocol/release authority failed, or a catalog cannot
currently be obtained. Additional unreviewed or blocked tools are reported
separately and do not downgrade `exact` while all reviewed reads still match.

Every delegated call performs a same-session `tools/list` check immediately
before `tools/call`. Missing, duplicate, changed selected-target, or
unreviewed-version evidence stops before dispatch. A matching self-advertised
target cannot authorize another release. A different server name, malformed
version, or unsupported protocol likewise remains a global pre-dispatch
failure.

Each call acquires an immutable current-generation route snapshot under a short
lease, then performs network I/O without holding a global registry lock. A
route retired before pre-dispatch validation cannot dispatch. A call already
committed after successful validation may finish, but cannot republish or
revive a retired generation. Unrelated reads and reconciliation therefore
remain independently schedulable.

Unrelated new, changed, malformed, or duplicate unreviewed descriptors do not
block that target-local check. Reconciliation records them only as bounded,
redacted anomalies, and they never become registered or callable.
The whole-catalog fingerprint is best-effort diagnostic evidence; if
unreviewed data is noncanonical, the field is unknown and independently
verified per-tool decisions remain authoritative.

Generic delegated-call audit records retain only the bounded same-session
upstream version evidence and accepted/rejected identity status alongside the
reviewed route and argument field names. Raw catalogs, descriptions, schemas,
endpoints, and credentials remain excluded.

With 42 static tools, complete generic admission reports 26 delegated and 68
registered tools. One missing or quarantined read reports 25 delegated and 67
registered. The two dashboard wrappers are static tools; their registration
does not claim that `upstream_dashboard` is currently compatible or reachable.

## 2.1A operational-administration health

`get_server_health.operational_administration` reports persistent plan and
outcome counts, current-process active apply state, and cumulative-process
provider counters separately. It includes backup proposals, dispatch attempts,
verified successes, terminal failures, indeterminate outcomes, verification
failures, the last verified timestamp and bounded failure category, provider
status, `fallback_count=0`, and `rollback_available=false`.

Operational audit events record the immutable plan lifecycle, approval
consumption, exact provider identity, whether dispatch occurred, bounded
operation identifiers, verification attempts, final outcome, zero fallback,
and unavailable rollback. Passwords, tokens, provider endpoints, raw responses,
and unbounded backup metadata are excluded. A
`backup_dispatch_indeterminate` result is verification-required evidence, not
permission to create another backup.

`get_server_health.upstream_dashboard` remains independent. Admission requires
an exact-version built-in or verified signed attestation before the compiled
family is evaluated. Missing exact authority, mismatch, or revocation is
reported as rejection and cannot fall back to an older contract or a
self-advertised compatible variant. An expired exact entry remains deny-only
and unavailable registry evidence cannot revive an older contract. Generic
quarantine does not change dashboard compatibility, and dashboard
incompatibility does not change generic-read counts.

The fast retry lane exposes bounded transport attempts, next delay, and status
for boot-order recovery. Connection and timeout failures use the capped fast
cadence; endpoint/session-not-ready evidence receives at most the documented
600-second host-reboot startup grace before falling to the slow lane. The slow
lane exposes a fixed interval plus last/next
timestamps and status. Waiting or probing for stable compatibility does not
remove an already admitted exact subset. Health includes no raw schema,
annotation document, remote description, endpoint, registry body, signature,
credential, or raw exception.

`stale_reprobe_retry_armed` reports the liveness bound for overlapping catalog
observations. A newer admission-relevant token equal to the discovery token
allows the stable generation to publish despite busy exact calls. A mismatch
discards the stale generation; only the first consecutive mismatch arms an
immediate retry, and later churn waits for the slow cadence. The token is
internal, excludes unreviewed content, and is never exposed as authority.

## RC2dev10 selected-attestation legacy fields

RC2dev9 correctly admitted live ha-mcp 7.14.1 through built-in entry
`ha-mcp-v7.14.1-68f386d9`, but four retained diagnostic comparisons still used
static 7.13.0 expectations. That produced false raw-schema,
reviewed-security, and published-runtime mismatches despite all authoritative
normalized matches being true. RC2dev10 takes each version-specific expected
legacy fingerprint from the exact selected attestation.

The legacy mapping is: `input_schema_match` compares the exact observed raw
`inputSchema`; `reviewed_security_contract_match` compares the retained
security descriptor projection; `runtime_descriptor_match` compares the
reviewed fixture descriptor; and `published_runtime_descriptor_match` compares
the exact published descriptor. The authoritative admission mapping remains
`input_contract_match`, `security_contract_match`, `output_contract_match`, and
`runtime_contract_match`, computed from normalized semantic contracts. These
families are intentionally not interchangeable.

The active profile is `ha_mcp_dashboard_read_v2`. Exact releases are selected
through reviewed attestations. No generic version range, new tool, new route,
write, screenshot, preference operation, or fallback is introduced.

## RC2dev9 upstream admission health

> Until 2.4.2-beta.25. Since 2.21.0 this block is only `{"status": "retired"}`;
> see the HAMCP-897 section at the top.

`get_server_health.upstream_dashboard` adds bounded contract-family admission
evidence: `admission_status`, `admission_source`, `contract_family`, attestation
ID, observed/attested versions, attested source/image identity, normalized input,
security, output and runtime fingerprints/match flags, and revocation status.
Registry fields report enabled state, sequence/generated/age, refresh status,
last successful refresh, bounded failure category, signature state, cache
state/age and fixed refresh/hard-age limits.

Accepted statuses are `admitted_builtin_attestation` and
`admitted_signed_registry_attestation`; rejections distinguish unknown release,
contract mismatch, registry unavailable, signature failure, expired attestation
and revoked attestation. The whole-catalog fingerprint remains diagnostic only.
No field contains the endpoint, registry body, signature, public-key value,
filesystem path, raw schema/description or raw exception. Enabled upstream
capabilities remain only dashboard inventory and exact configuration evidence;
writes, screenshots and preferences remain false.

## RC3A dashboard-provider observability

> Until 2.4.2-beta.25. Since 2.21.0 this block is only `{"status": "retired"}`;
> see the HAMCP-897 section at the top.

`get_server_health.upstream_dashboard` reports configured/credential state,
reachability, capability status, sanitized live upstream identity, MCP protocol,
tool count, required-tool/schema compatibility, expected and observed input-schema,
reviewed-security-contract, runtime-descriptor, and catalog fingerprints,
last success timestamps, connection and tool-call latency, request/success/
timeout/reconnect counts, categorized failures, session state, and
`writes_allowed=false`.

Historical RC3A trust reporting distinguished `contract_read_only` from
`reviewed_argument_constrained`. Its deprecated single-release profile ID was
`ha_mcp_7_13_dashboard_read_v1`; RC2dev9 superseded it with active family
`ha_mcp_dashboard_read_v2` and exact-release attestations. The retained RC3A
section describes the original 7.13.0 name/version checks, contract-match state, active argument
constraints, and explicit `screenshots_allowed=false`,
`preference_writes_allowed=false`, and `writes_allowed=false`. It never claims
that the mixed upstream tool is globally read-only.

It never reports the endpoint, host, port, secret path, query, credentials,
headers, raw schemas, or raw exception text. Stable transport categories
distinguish `authentication_failed`, neutral `endpoint_rejected`,
`connection_failed`, and genuine `timeout`, followed by protocol, response,
capability, identity, version, input-schema, security-contract, annotation,
output-contract,
prohibited-argument, hash-contract, upstream, response-size, and internal
failures. Dashboard calls add
separate upstream duration/count fields to response timing without changing
direct Home Assistant timing semantics. Audit records contain only the list
limit or exact canonical dashboard path, force-reload flag, and provider; they
exclude endpoint and dashboard content.

The normal contract-level mode requires `readOnlyHint=true`. The current
argument-constrained mode requires exact `ha-mcp` identity, an exact reviewed
release attestation, the compiled family protocol and normalized contracts,
exact reviewed safety annotations, and exact non-screenshot invocation shapes.
Full runtime-descriptor drift is separately reported.
`descriptive_metadata_only` drift is non-blocking only while the security
projection remains exact; semantic drift makes the capability unavailable.
Health does not return the fixture, full schema, raw descriptor, or raw
description.

The reviewed fixture raw descriptor is `170c2aac...`; the reproduced published
7.13.0 runtime is `dd12cba0...` because upstream middleware adds only bounded
conversation-agent exposure/pinning metadata. Health reports both the fixture
and published expected hashes, the observed hash, exact match Booleans, and the
bounded drift classification. This warning does not count as a provider
failure.

`standard_ha_mcp_delegation` remains `unavailable`. The two new beta-native
tools raise the registered count to 40; the canonical count remains 25.

## RC2 build provenance and compatibility

The existing `server_info` fields `build_sha` and `build_time` report validated
image-build inputs in deployed RC images. They do not appear in health,
capability, audit-redaction, provider, or governance counters. Missing or
invalid local inputs report `unknown`. RC2 otherwise preserves every Beta 26
observability field and counter meaning, including idempotent expiry events.
The explicit `search_entities` direct route increments direct request/success or
failure exactly once, treats truncation as a partial result rather than a
provider failure, and never increments Standard HA MCP or fallback counters.

## Beta 26 expiry lifecycle observability

`change_plan_expired` and `external_approval_expired` are lifecycle transition
events, not read counters. Each transition is persisted and audited once.
Repeated `get_change_plan`, `list_change_plans`, `get_server_health`, Ingress,
or handoff reads of the same effective state do not update the plan or duplicate
events, audit entries, or structured logs.

`pending_challenge_count` is computed from the resolved current lifecycle. It
excludes challenges whose expiry has passed even when the first observation is
a health call. The same resolver supplies public plan reads, the Ingress inbox,
approval requests, apply, rollback, and handoff governance context. These
metrics remain observational and cannot grant authority. No provider failure is
recorded for a local expired-approval refusal because no provider dispatch
occurred.

## Beta 25 external-approval observability

Governance health additively reports `external_approval_enabled`,
`ingress_approval_ui_configured`, authority version 2, bounded pending/granted/
rejected/expired/invalidated/consumed counts and a safe last-failure category.
These fields never grant authority. A request through `approve_change_plan`
records `external_approval_requested`; only the private Ingress application can
record grant or rejection. Preapproval apply/rollback refusals occur before
provider write dispatch and therefore do not increment provider failures.

Audit excludes CSRF, cookies, raw headers, Ingress credentials, request notes,
full configuration/diffs and secrets. See
[`../docs/EXTERNAL_APPROVAL.md`](../docs/EXTERNAL_APPROVAL.md).

## Beta 24 routing and ingress semantics

A provider selected by policy but known unavailable before dispatch returns an
explicit unavailable result with `upstream_attempted=false`. It does not
increment provider request, success, or failure counters. Actual dispatch still
increments one request and then one success/partial-success or failure outcome.
Tool-level recent-error telemetry retains the terminal public unavailable error.

The rate-limiter health section reports the independently bounded client and
authentication-failure store sizes, the 1,000-entry bound, forwarded-header
trust state, and trusted-network count. It does not expose addresses. Store
pressure performs atomic LRU eviction and never resets the whole store.

RC2dev6 preserves those aggregate health fields and adds no public health-schema
surface. Audit queries distinguish `auth_failure` for ordinary 404 rejection,
`auth_failure_throttled` for authentication-bucket 429 rejection, and
`rate_limited` for authenticated general limiting. The event classes remain
exactly filterable and do not affect provider-operational, analysis, governance,
or fallback counters.

RC2dev7 makes the read-side classification semantic. Each nonempty bounded
JSONL line is parsed independently, and only
`record.get("event") == requested_event` matches. The routed audit reader
remains visible as `tool_call`; its nested filter argument, message text, or
exception data cannot match another class. Malformed, non-object, blank, and
oversized historical lines are skipped while later valid records remain
readable. The public response remains bounded JSONL with no new envelope or
health schema.

`get_audit_log` clamps reads to 1–500 lines. Refused legacy automation writes are
audited as bounded write intent with no payload, HA endpoint, provider request,
or provider failure.

## Beta 23 provider-routing counters

Provider selection and provider dispatch are distinct. The shared metrics API
requires an explicit dispatch assertion before it changes
`requests_by_provider`, `successful_requests_by_provider`, or
`failures_by_provider`. Request/cursor validation, authentication, rate limiting,
policy rejection, pre-provider application errors, and local signed-snapshot
continuations do not affect provider counters. They remain visible through tool,
cursor, transport, recent-error, and audit telemetry as applicable.

One dispatched complete operation increments request and success once. A usable
partial provider result also increments request and success once and increments
`partial_results`; that field describes provider operations returning partial
evidence, not every whole-tool `result_status=partial`. One attributable failed,
timed-out, or invalid-response operation increments request and failure once.
Source failures are evidence-source outcomes and remain separate: unsupported,
not-requested, retention-limited, or successful partial coverage is not a source
or provider failure. All provider-routing fields are cumulative process-level
metrics and reset deterministically on process restart or explicit metric reset.

## Beta 22 handoff counters

`get_server_health.handoff_generation` counts all requests, while terminal
outcomes and item aggregates count new handoffs only. Cursor failures and pages
are separate. `source_failures` counts actual failed operations;
`coverage_limitation_events` counts successful incomplete coverage. Open/risk/
recommendation/authorization/manual-review, truncation and index hit/miss counts
remain bounded and identity-free.

Coverage is normalized before counters are recorded, so one shared dependency
snapshot cannot create duplicate source failures. `risk_count` is exactly the
number of items in `items_by_section.risks`; `open_item_count` and
`authorization_required_count` include only current actionable items. Retained
expired, superseded, rolled-back, or validation-only history does not inflate them.

These contracts apply only to `hass_mcp_engineering_beta`. Retired v1.1.2
runtime behavior and logging are outside current Engineering assurance.

Governed automation changes add safe lifecycle events and bounded governance
health counts. Proposed/current configurations, approval notes, hashes, secrets,
webhook IDs, authorization material, and authenticated paths are excluded from
generic audit parameters. See
[`../docs/CHANGE_GOVERNANCE.md`](../docs/CHANGE_GOVERNANCE.md).

## Structured responses

Migrated beta tools return JSON strings containing one of two envelopes. Tool
argument schemas are unchanged; remaining compatibility tools keep their legacy
responses until they are migrated individually.

Successful response:

```json
{
  "success": true,
  "operation": "server_info",
  "summary": "Returned beta server identity and runtime metadata.",
  "data": {},
  "warnings": [],
  "metadata": {},
  "timing": {
    "total_ms": 4.2,
    "tool_ms": 3.7,
    "home_assistant_ms": 2.1,
    "retry_count": 0,
    "timeout_occurred": false
  },
  "request_id": "caller-or-generated-request-id"
}
```

Failure response:

```json
{
  "success": false,
  "operation": "get_error_log",
  "error": "HomeAssistantTimeoutError",
  "error_code": "home_assistant_timeout",
  "message": "Home Assistant timed out.",
  "details": {"method": "WEBSOCKET", "endpoint_category": "system_log/list"},
  "retryable": true,
  "warnings": [],
  "metadata": {},
  "timing": {
    "total_ms": 60000.0,
    "tool_ms": 60000.0,
    "home_assistant_ms": 60000.0,
    "retry_count": 0,
    "timeout_occurred": true
  },
  "request_id": "caller-or-generated-request-id"
}
```

Response output is bounded by `response_size_limit`. Diagnostic details contain
safe categories and identifiers, not raw response bodies, credentials, headers,
cookies, or authenticated endpoint paths.

## Error-code catalog

Codes are stable machine-readable values. HTTP mappings describe gateway or
transport equivalents; MCP mappings describe the closest JSON-RPC category.

| Code | Retryable | HTTP | MCP mapping |
| --- | --- | ---: | --- |
| `authentication_failure` | no | 404 | invalid request |
| `authorization_failure` | no | 403 | invalid request |
| `invalid_request` | no | 400 | invalid request |
| `validation_failure` | no | 422 | invalid params |
| `home_assistant_unavailable` | yes | 503 | internal error |
| `home_assistant_api_error` | no | 502 | internal error |
| `home_assistant_timeout` | yes | 504 | internal error |
| `entity_not_found` | no | 404 | invalid params |
| `automation_not_found` | no | 404 | invalid params |
| `unsupported_operation` | no | 405 | method not found |
| `configuration_conflict` | no | 409 | invalid request |
| `rate_limit_exceeded` | yes | 429 | server error |
| `internal_server_error` | no | 500 | internal error |

Unexpected exception messages are not returned. The safe response contains a
closed error name and the catalog message; internal details remain in
correlated, redacted application logs. The error name is the name of an
exception class defined under `ha_mcp_engineering` (a closed set pinned by
test), or `InvalidRequest` or `InternalError` for a builtin or third-party
exception.
Client-facing `failure_category` and `error_category` values, and the audit
health `last_error_category`, are closed snake_case categories (an Engineering
error code or category, `timeout`, `io_error`, `invalid_request`, or
`internal_server_error`), never a Python class name (HAMCP-570). Logs keep the
exception class name.

Taxonomy definitions allow only safe diagnostic field categories:
`reason`, `operation`, `resource_id`, `status`, and
`endpoint_category`. Individual mappings may return a subset.

Provider source coverage uses a separate stable failure taxonomy. A request rejected
locally before any provider I/O uses `request_validation`, sets
`upstream_attempted=false`, and reports `home_assistant_ms=0`. It must not be labeled
`provider_upstream_error`. Upstream rejections retain `provider_upstream_error`.

## Request correlation

Every HTTP MCP request receives a request ID. A caller may provide
`X-Request-ID` containing 8-128 letters, digits, dots, underscores, colons, or
hyphens. Invalid or absent values are replaced with a random UUID-derived ID.

The ID is available through request context to:

- migrated tool response envelopes;
- structured application and error logs;
- audit records;
- HA timing and endpoint-category telemetry; and
- the `X-Request-ID` response header.

Request IDs are correlation labels only. They never contain or derive from the
access secret, token, cookie, request body, or client IP.

## Audit-record schema

Tool-call records are JSON Lines with these fields:

| Field | Meaning |
| --- | --- |
| `timestamp` | UTC ISO-8601 record time |
| `request_id` | safe correlation ID |
| `server_version` | beta server version |
| `tool_name` | public MCP tool name |
| `capability_classification` | canonical status or additive `beta_native` |
| `operation_category` | capability category |
| `access` | `read` or `write`, derived from risk metadata |
| `authenticated` | gateway authentication result |
| `caller_id` | one-way, truncated hash of caller address when available; every client behind the same relay peer (such as the Nabu Casa path) shares one value (HAMCP-575) |
| `session_label` | present only when the client sent `X-Session-Label`: 1-64 letters, digits, dots, underscores, colons or hyphens that pass the credential scan; any other value is dropped and never recorded (HAMCP-602) |
| `session_label_authoritative` | written with `session_label`, always `false`: any client can claim any label, so it is attribution only and never feeds an authority, rate or approval decision |
| `parameters` | bounded, recursively redacted arguments |
| `result_status` | success, failure, rejected, or unknown |
| `error_code` | stable code when applicable |
| `duration_ms` | total gateway request time |
| `ha_endpoint_categories` | safe categories such as `config/core` |
| `resource_ids` | bounded arguments whose names end in `_id` |

Audit output is configured with `audit_enabled`, `audit_path`, and
`audit_max_payload_chars`. Oversized records become a small truncation record.
Write failure increments safe health counters and emits a structured application
error; it does not raise into a read-only tool call.

## Redaction rules

Redaction is centralized, recursive, deterministic, and fail-closed.
Key-aware rules cover verified authentication, webhook, Matter commissioning, auth
flow, cookie, and password fields without treating every field named `code` as secret.
Every string leaf is then scanned for credential-bearing URLs, query/fragment
parameters, login-flow and webhook paths, bearer/JWT-like credentials, Matter `MT:`
payloads, and quoted Python/JSON assignments. It is also scanned for GitHub and known
`sk-` tokens without a label, for the generated private path of ha-mcp, and for
configured secrets of at least 8 characters with whitespace inside. Every rule reads the
original text. Stable category markers are emitted.
Redaction always precedes string and payload bounding.

Never log or audit:

- authorization header values;
- cookies or session identifiers;
- raw tokens, passwords, API keys, or credentials;
- the complete access secret;
- complete authenticated MCP paths; or
- unbounded request/response payloads.

If sanitation of one field raises, that field becomes
`[REDACTED:sanitization_failure]`; the raw value is never returned or logged. Text
that itself looks like a marker is never trusted: it becomes
`[REDACTED:redaction_marker_collision]`. System Log redaction telemetry contains only
the applied flag, field count, bounded unique categories, and fail-closed state.

`redaction_enabled` must remain true; startup validation rejects false.

## Application logging conventions

Beta logs are JSON objects with consistent fields:

- `level`: debug, info, warning, or error;
- `request_id`: current correlation ID;
- `subsystem`: application, gateway, audit, compatibility, or another module;
- `event`: stable event name;
- `message`: human-readable safe summary;
- `context`: recursively redacted safe fields; and
- `exception_type`: present for captured exceptions without raw exception text.

Use DEBUG for bounded diagnostic state, INFO for lifecycle and successful
requests, WARNING for recoverable degradation, and ERROR for failed operations
or output subsystems. Do not add ad hoc `print` statements to beta runtime code.

## Observability fields

The in-memory metrics registry captures:

- completed transport-request, MCP-operation, and tool-call counts;
- completed JSON-RPC operation latency for methods such as `initialize`,
  `tools/list`, and `tools/call`;
- tool-processing latency independently from the enclosing transport request;
- Home Assistant API duration samples;
- retry count (currently zero because automatic retries are not enabled);
- timeout count and per-request timeout occurrence;
- HTTP response status;
- safe Home Assistant endpoint categories; and
- recent error counts by stable code.

`recent_error_counts` counts terminal public tool outcomes: one failed `tools/call`
increments its final public error code once. REST/WebSocket detection, facilitator
conversion, and response wrapping do not add duplicate counts for the same call.
Provider failures remain separately counted by provider, and retry attempts remain in
retry telemetry.

Phase 3A also tracks bounded provider-routing counters: requests, successes, and
failures by safe provider identity; partial results; fallback attempts and successes;
prohibited fallback attempts; and evidence truncation. Counters contain no queries,
evidence payloads, credentials, or provider URLs.

Dependency analysis exposes request/success/partial/failure counters, index builds
and failures, cache hits/misses, invalidations, bounded source/edge counts, index age,
last successful build, cumulative truncation events, and the current index's unresolved
dynamic-reference count. Entity IDs
are never metric labels. Health exposes no findings or raw configuration.

Since 2.4.1-beta.55 (HAMCP-227) the build profile's
`request_count_by_operation` adds `dashboard_list` (at most 1 per build) and
`dashboard_configuration` (one per dashboard read attempt). Scenes and groups
add no request. Each dashboard dispatch writes an audit event
(`dependency_dashboard_list` or `dependency_dashboard_read`) with its own
`request_id`, the build's `parent_request_id`, provider `upstream_dashboard`,
the upstream operation, `result_status` and `fallback_occurred: false`.
`get_server_health` reports the profile of the last build and never builds
the index itself.
A dashboard budget overrun appears in the dashboard coverage row
(`dashboard_scan_budget_exhausted`, `dashboard_not_read`) and in
`bounded_sources`. Since 2.4.1-beta.62 (HAMCP-277) the dashboard phase runs
after the other sources, no read starts after its deadline, a read stopped
by its 3 s per-read bound or by the phase deadline counts
`dashboard_read_timeout`, a listed dashboard beyond the 50-read limit counts
`dashboard_not_read_inventory_limit`, the row's first warning is
`Dashboards read: N of M listed` (M counts every listed dashboard accounted;
`of at least M (inventory truncated)` when the upstream inventory was
truncated), and the build profile's
`global_sources.dashboard.outcome_counts` counts each per-dashboard outcome
(`read`, `too_large`, `timed_out`, `failed`, `not_attempted_budget`,
`not_attempted_authority`, `not_attempted_failure`, `not_attempted_limit`);
the counts sum to M. The profile carries counts only; dashboard paths
appear only in the screened coverage warnings. An impact continuation
refused because the diagnostic
partition changed increments `stale_cursor_events` like any stale cursor.

Long-lived GET/SSE stream and idle session lifetime is excluded from operational
latency. Transport completions are counted separately without treating session
lifetime as request-processing time. Metrics are process-local and reset
deterministically on restart. They are intentionally not a durable analytics or
tracing backend.

## `get_server_health`

`get_server_health(check_ha=true)` is beta-only and returns a structured success
envelope containing safe operational data:

- beta identity and version;
- runtime mode and uptime;
- optional Home Assistant connection state;
- MCP operation, tool-processing, and Home Assistant latency summaries;
- completed transport-request count with an explicit indication that session
  lifetime is excluded;
- registered tool count;
- audit and logging subsystem state;
- recent safe error counts;
- rate-limiter summary;
- redaction and configuration-validation state;
- tool-call, retry, and timeout counts.
- safe provider-routing counters and `standard_ha_mcp_delegation`, which is
  always `retired` since 2.21.0 (HAMCP-897).

It never returns the secret, tokens, headers, cookies, complete MCP endpoint
paths, private request payloads, or raw audit/log records.

Governance policy totals use the validated effective lifecycle rather than a
stale compatibility status. A source-established Beta 6 prohibited record whose
legacy fields were superseded/invalidated is counted under
`plans_by_policy_class.prohibited` and `prohibited_policy_decisions`, while it is
excluded from every pending approval and Ingress counter. The projection is
read-only and does not rewrite the persisted record. Pre-F2 plans without a
policy snapshot intentionally retain their legacy status-based actionability.

Until 2.20 the delegation diagnostic worked as follows. Beta 12 verifies the Home Assistant
MCP endpoint but does not configure or call it because Assist lacks exact mappings for
the approved administrative reads. It must not be interpreted as a Home Assistant API
connectivity failure. Provider failures and partial coverage remain visible; the five
administrative reads select explicit direct policies without fallback, while direct
write expansion remains prohibited.

Every provider-routed canonical call contributes to these counters.
`search_entities`, `get_entity`, `list_areas`, `search_services`, and
`list_services` are attributed to `direct_ha_api`; they never claim
`standard_ha_mcp`. Entity search performs one provider request for its one
`GET /states` inventory. A truncated successful search increments success and
`partial_results`, not provider failures. Locally invalid domain or limit input
does not increment provider requests or failures. Fallback and prohibited-fallback
counters remain zero. Other transitional and direct-required exceptions are
likewise attributed to the provider actually used.
Lifecycle labels do not substitute for runtime provider attribution.

Dependency timing separates current request duration, cache lookup duration, original
index-build duration, and cached source-provenance duration. Cached provenance is not
reported as work repeated during the current request.

## Structured Home Assistant error entries

`get_error_log(tail_lines=1..200)` uses Home Assistant's admin-only
[`system_log/list` WebSocket command](https://github.com/home-assistant/core/blob/2026.7.2/homeassistant/components/system_log/__init__.py).
[Home Assistant 2026.7.2 registers the historical `/api/error_log` REST view only
when file logging is configured](https://github.com/home-assistant/core/blob/2026.7.2/homeassistant/components/api/__init__.py);
[HA OS normally sends Core logs to the system journal](https://www.home-assistant.io/common-tasks/os/),
so that conditional view can return 404. Beta 11 does not request broad Supervisor log
permissions.

The compatible input name remains `tail_lines`, but the result now contains
newest-first, deduplicated structured warning/error entries rather than raw file lines.
The envelope identifies `home_assistant_system_log`, returned/available counts,
effective and maximum limits, explicit truncation reasons, and
`content_is_untrusted_data=true`. Each string and the total payload are bounded. Empty
System Log state is a successful empty list; 404, permission, timeout, unavailable, and
malformed responses remain explicit failures.

Beta 11 sanitizes the complete recursive `system_log/list` result before applying
`tail_lines`, limiting message history, renaming known fields, preserving safe unknown
fields, calculating payload size, or serializing the facilitator envelope. Both
`message` and `exception`, including nested serialized structures and future fields,
pass through the same pipeline. The response reports `redaction_applied`,
`redacted_field_count`, `redaction_categories`, `sanitization_failed_closed`, and only
safe sanitation warnings. Log text remains evidence rather than instructions; it
cannot authorize or trigger another operation.

## Automation reliability analysis telemetry

Beta 12 added a bounded `automation_reliability_analysis` health group; Beta 13
clarifies its aggregate and cache semantics:

- request, success, partial, and failure counts;
- cumulative finding and unique-root-cause counts by severity;
- traces and referenced entities examined;
- source failures and findings-truncated events;
- last successful analysis timestamp and last bounded failure category; and
- explicit `cache_supported: false` and `cache_status: not_configured` because no
  reliability-result cache exists.

One terminal analysis updates success, partial, or failure exactly once. Only a first
page updates finding/root-cause/source aggregates; cursor continuation does not count
the same population again. Provider
routing separately records the engineering orchestration request and every attempted
direct evidence source. Health never contains an automation ID, configuration,
friendly name, trace, System Log message, finding, evidence reference, or authenticated
URL. Source-specific duration is returned only in the correlated tool response.

## Startup configuration validation

Startup validates:

- a Home Assistant API token and HTTP(S) URL;
- an access secret of at least 24 characters;
- port range 1-65535;
- non-empty audit target when auditing is enabled;
- audit payload minimum size;
- log level (`DEBUG`, `INFO`, `WARNING`, or `ERROR`);
- HA timeout greater than zero and at most 300 seconds;
- response-size limit between 1,024 and 1,000,000 characters; and
- mandatory redaction.

Failures emit a structured, redacted error and terminate without echoing unsafe
configuration values.

## Compatibility and remaining migrations

The Beta 15 canonical 25-tool classification is Native 8, Transitional 14, and
Deprecated 3 after Phase 3C capability-truth alignment, with 2 remaining planned
capabilities. `get_server_health` is
advertised separately as additive `beta_native` metadata so these counts do not
change.

This change migrates `server_info`, `list_capabilities`, `get_error_log`, and
`get_entity`, plus the new health tool and representative HA 4xx/5xx failure
paths. Remaining tools retain their published names, argument schemas, and
legacy response behavior. `get_server_health` is registered explicitly on the
FastMCP instance returned by the beta registry and is verified through real
`tools/list` and `tools/call` integration tests.

Upstream Home Assistant failures set the request telemetry error code before
control returns through FastMCP. The client response, structured request logs,
and final audit record therefore share the same request ID and stable error
code; HTTP 404 entity lookups map to `entity_not_found`, while other upstream
rejections map to `home_assistant_api_error`.

RC2dev8 closes the equivalent transport-layer gap. The authenticated gateway
captures at most the configured bounded MCP response, parses JSON or SSE
JSON-RPC, and reconciles the final audit outcome before writing it. Structured
Engineering `success=false` results use their exact known `error_code`;
FastMCP/Pydantic validation and unknown-tool results use `invalid_request`;
unclassified MCP execution errors use `internal_server_error`. Raw response
text, Pydantic trace detail, and caller values never enter the audit record.

The four fixed fail-closed legacy operations are answered before FastMCP
argument validation. Their audit records contain `result_status=failure`, the
canonical `provider_unavailable` or `provider_prohibited` code, an empty HA
endpoint category list, and no provider/fallback dispatch evidence.

For each future migration:

1. keep the public name and generated argument schema unchanged;
2. add behavior and failure regression tests first;
3. use `run_structured` and the shared response/error contracts;
4. route HA calls through observable clients;
5. add only safe audit resource identifiers and endpoint categories;
6. preserve destructive-service confirmation behavior; and
7. migrate one coherent read-only family before any write/governance work.

## Beta 13 reliability telemetry

Reliability health reports cumulative terminal requests, successes, partial results,
failures, finding severity counts, and separate unique-root-cause severity counts.
Finding/root-cause/source aggregates update on the first page only. Continuation
requests remain requests but do not duplicate the analysis population.

Reliability result caching is not configured. Health reports `cache_supported: false`,
`cache_counters_active: false`, and `cache_status: not_configured`; per-response cache
provenance says the same. No unsafe cache was added merely to produce hits.

The shared `home_assistant_ms` field is cumulative attempt effort. Additive timing
fields expose cumulative attempt effort, upstream wall-clock span, request count,
maximum concurrency, current request wall clock, and Engineering analysis wall clock.
The wall-clock span is measured from the first attempt start through the last attempt
completion and does not add overlapping durations.

## Beta 14 trace coverage and request-time telemetry

Trace coverage exposes only bounded counts and states: upstream returned, considered,
parsed, inside lookback, selected, details retrieved/failed, malformed starts/finishes,
duplicates, truncation, cutoff, and whether an empty result is trustworthy. It never
contains a run ID, automation identity, trace body, error text, or malformed payload.

One captured UTC analysis instant is used throughout a new analysis and its cursor
pages. First-page source, trace, finding, and root-cause aggregates update once.
Continuation pages update only their terminal request outcome and reuse a maximum-16,
five-minute sanitized public-output snapshot, so HA/provider requests and traces
examined do not repeat. Reusable reliability-result caching remains unsupported and
health continues to report `cache_supported: false`.

## Beta 15 change-impact telemetry

`change_impact_analysis` health reports identity-free cumulative request, terminal
success/partial/failure, operation, severity, direct/indirect, affected-object-type,
root-cause, dynamic-review, source-failure, truncation, cursor, and index-cache
counters. It also reports only the last successful timestamp and last bounded failure
category. Entity IDs, replacement IDs, affected-object IDs, states, configuration,
findings, evidence, traces, logs, templates, and secrets are excluded.

New analyses update terminal aggregates once. Cursor pages increment only request and
continuation counters and reuse a bounded sanitized five-minute snapshot; they do not
repeat provider access or count the same findings again. Response timing keeps current
analysis, index lookup/build provenance, evidence collection, cumulative HA effort,
HA wall-clock span, request count, and maximum concurrency distinct.
## Configuration integrity analysis telemetry

Beta 17 adds an identity-free `configuration_integrity_analysis` health group.
It tracks request/success/partial/failure outcomes; finding totals by severity,
type, and source; per-analysis unique source and target sums; orphan candidate,
dynamic-reference, manual-review, source-failure, and truncation events; cursor
continuations and failures; index cache outcomes; and bounded last-outcome
metadata.

`request_count` includes cursor pages. Terminal outcomes and all finding or
unique-object aggregates count new analyses only. Cursor failures are recorded
only in cursor counters. Validation failures add a failed request but no
findings. Pagination snapshots are bounded continuation state, not a general
result cache. Provider-routing counters record the Engineering provider only on
new evidence collection; continuation does not dispatch a provider.

Beta 18 changes classification precision, not counter semantics. Rejected dotted
non-entity text never becomes a finding and therefore does not increment finding,
severity, type, source, unique-target, or manual-review aggregates. Recognized
dynamic entity expressions remain counted separately and never inflate unique
target totals. No rejected token value is exposed through health telemetry.

## Incident correlation telemetry

Beta 19 adds an identity-free `incident_correlation` health group. It tracks
request, success, partial, and failure outcomes; hypotheses by confidence,
severity, and causal status; normalized events by type; per-analysis unique entity
and automation sums; manual-review, source-failure, evidence/timeline truncation,
cursor, index-cache, and bounded last-outcome counters. `result_cache_supported`
is always false.

`request_count` includes first pages and continuation pages. Terminal outcomes and
whole-analysis hypothesis/event/unique aggregates count a new analysis exactly
once. Cursor validation failures increment cursor-specific counters without
becoming failed analyses. Validation failures add a failed request but no evidence
aggregate. When index context is not requested, no index hit or miss is recorded.
Provider routing attributes orchestration to `engineering` and approved evidence
reads to their actual provider; no Standard HA MCP success or fallback is claimed.

Beta 20 narrows `source_failures` to actual failed sources or bounded failed source
operations. A successful partial dependency index, unsupported source type,
not-requested source, retention limit, truncation, or dynamic-reference uncertainty
does not increment source or provider failure counters. Such an analysis may still
increment `partial_count`, and provider routing may record a successful partial
result. Actual index errors increment `failures_by_provider.engineering`; timeouts
retain `provider_timeout`, and usable item-level failures retain
`item_read_failure`. Cursor continuations preserve the frozen source semantics and
do not repeat terminal, source-failure, hypothesis, or event aggregates.

## RC2dev5 classified outcomes and freshness

`provider_operational_failures`, `domain_outcome_counts`,
`validation_error_counts`, `authorization_error_counts`, and
`cursor_error_counts` prevent expected client/domain outcomes from degrading
provider or analysis health. Expected source misses use explicit
`domain_outcome_*` failure categories. The dependency index reports independent
build state, freshness, validity reason, soft/hard expiry, evidence age, timing,
generation, fingerprint, progress, and a per-operation build profile. A
soft-expired generation is labeled stale and returned while one background
refresh runs; hard-expired or invalidated evidence is unavailable.

Delegated structured `invalid_request` and `unsupported_operation` answers count
as completed provider dispatches and classified client/domain outcomes, not
provider operational failures. Authentication, connection, timeout, and genuine
upstream failures remain operational failures after dispatch.

Dashboard reachability is timestamped and ages to `unknown`; it is never
inferred indefinitely from a prior success. Exact dashboard not-found is a
domain outcome and leaves provider reachability and contract state intact.
Beta/RC prewarming is enabled by default after a 45-second delay, first checks
Home Assistant connectivity, shares the index single-flight path, and retries no
faster than 300 seconds. Attempt count, timestamps, next retry, and bounded
failure category are exposed without blocking startup.

## 2.1A Beta 2 operational lifecycle telemetry

`get_server_health.operational_administration.operations` reports separate
bounded groups for full backup, controlled reload, add-on restart, and Home
Assistant restart. Persistent governance state owns plan, outcome, pending,
verification-failure, no-redispatch, and last-success values. Current process
state owns active apply and reconciliation values. Exact provider instances own
probe, request, dispatch, success, precise failure, selected compatibility, and
availability counters.

Planning validation, stale target, or contract mismatch is a pre-dispatch
failure and does not consume approval or increment dispatch. Expected restart
connection loss is persisted as disruption evidence rather than an ordinary
provider outage after the dispatch boundary. Verification-pending state is not
success or failure and remains eligible for readback. Fallback count remains
zero. Proposal tool audit records use `access=proposal`; provider and
governance events retain the same request and plan correlation without logging
raw results or credentials.

> For a restart carried out as a task, the evidence named below is checked inside
> Engineering and is in no public reply. The result is in `get_execution_task`: `state`,
> `verification_summary` and `f3_children`.

For Home Assistant restart, the persisted evidence includes bounded outage
state, the original dispatch timestamp, immutable outage-observation deadline,
window status, earliest/latest unavailable timestamps, observation count,
qualified failure category, evidence sources, explicit successful
identity-read `reconnected_at`, identity and configuration checks, and
`redispatch_performed=false`. The active probe budget is approximately 15
seconds, independently of the exactly validated 180-second outage-eligibility
deadline. The raw outage flag is not authoritative unless the complete record
validates against consumed approval, persisted dispatch, and that deadline.
A verified reconciliation
moves the plan out of
both `verification_pending_plans` and `indeterminate_outcomes`, increments
`verified_successes`, and sets `last_successful_operation_timestamp`.
Expected post-dispatch Core unavailability does not remain a permanent
operational provider failure after successful recovery.

## 2.8.0 delegated-read health truthfulness

> Until 2.4.2-beta.25. Since 2.21.0 the field is `retired` and the block is only `{"status": "retired"}`;
> see the HAMCP-897 section at the top.

`provider_routing.standard_ha_mcp_delegation` follows the current delegated
ha-mcp read admission (HAMCP-414). It is `available` while at least one
delegated read is admitted and `unavailable` otherwise. Before 2.8.0 it was
fixed at `unavailable`, which contradicted working delegated reads. The field
describes the internal ha-mcp provider behind the one Engineering endpoint;
it grants nothing and does not change routing.

`upstream_read_gateway` adds `upstream_observation_status`,
`upstream_observation_stale_fields` and `upstream_observation_stale_since`
(HAMCP-409). The status is `not_observed` before any successful discovery,
`current` after one, and `stale` while a later discovery fails. While stale,
the observed identity, catalog fingerprint and tool counts are the values kept
from the last successful discovery, and `upstream_observation_stale_fields`
names them. When the failing discovery still observed the server identity,
only the fingerprint and counts are listed. `upstream_observation_stale_since`
is the time of the first failure in the run; the next successful discovery
clears all three. The fields appear in server health only; governed lifecycle
evidence is unchanged.

## 2.16.0 native dashboard reads (HAMCP-640)

`list_dashboards`, `get_dashboard_config`, `dashboard_integrity_analysis` and
the dependency index's dashboard source read Home Assistant Core directly
(`lovelace/dashboards/list` and `lovelace/config`) and no longer dispatch to
the delegated ha-mcp provider. Their responses report provider `engineering`
with data provider `direct_ha_api`, plus `mounted_configuration` when a
YAML-mode dashboard is read as its file (secrets stay unresolved), and
`upstream_dispatch_occurred: false`.

The dependency build's `dashboard_list` and `dashboard_configuration` request
counts and its `dependency_dashboard_list` / `dependency_dashboard_read` audit
events keep their names and fields. Each audit event now records provider
`direct_ha_api` and the Core operation (`lovelace/dashboards/list` or
`lovelace/config`) in `upstream_operation`. A dashboard read, the default
included, counts two Core requests (the list, then the config); a YAML-mode
dashboard counts one (the list) and reads its file. The dependency index always
names the default dashboard `lovelace`, because Core does not list it.

`get_server_health.upstream_dashboard` described the delegated provider until
2.20 and is `retired` since 2.21.0; the three read tools never depended on it. Public error codes keep
their `upstream_dashboard_*` names; the prefix is a legacy family name and
does not mean the failure came from an upstream provider. A Core frame over the
4 MiB (4,194,304-byte) websocket bound is Engineering's own refusal, reported
as `response_too_large` (`upstream_dashboard_response_too_large`); its error
details state `refused_by: engineering_frame_limit` and
`core_frame_limit_bytes: 4194304` and that no configuration was returned. The
shared batch read reports the same reason for any batch read over that bound. A
dashboard with no saved configuration (the auto-generated default, or a listed
dashboard Core holds no configuration for) is refused as
`upstream_dashboard_no_saved_configuration` ("Home Assistant has no saved
configuration for this dashboard (it may be auto-generated)."), which is not
retryable.

## 2.19.0 typed-write recovery at the bound (HAMCP-834)

For the four typed write families (fan, power, helper value, device
configuration), a recovery pass at the recovery bound that cannot read the
lock store to check for a live lock lease now waits instead of settling. The
pass yields its claim with `recovery_waiting_for_lock_lease`, the same code as
a readable live lease, and the task stays in recovery holding all its lock
rows. That code is the executor's internal result: the task's receipt does
not carry it and shows only that the task is still in recovery. Waiting at
the bound appends no events. A long wait shows only as
repeated waiting; in 2.19.0 there is no separate signal for an unreadable
lock store at the bound (2.20.0 adds `lock_store_unreadable_count`, below).
Below the bound an unreadable lock store is still counted in
`recovery_failures`, as before.

The 30-second sweep and `reconcile` no longer promote a terminal
`manual_review_required` task's lock rows while any of the task's rows that is
not yet the conflict hold has a live lease; the next sweep after the leases
expire promotes them (entity row kept as the conflict hold, shared rows
released). The lease check runs inside the promotion's own lock-store
transaction, so a renewal by the rows' owner that commits after the sweep or
`reconcile` read the rows still keeps them; a renewal that commits after the
promotion is refused. A skipped promotion appends no event and is not counted
in `recovery_failures`. A pass that settles with its own lock
handle still promotes its rows at once. If that pass's own promotion fails,
its rows keep its lease after it ends, so the sweep holds them (the shared
`home_assistant:core` row included) up to one lease (30 seconds) longer before
it promotes them; before 2.19.0 the next sweep promoted them at once.

## 2.20.0 full recovery records, unpublished sends and unfinished holds (HAMCP-789, HAMCP-797)

These rules are for governed changes that run through the shared executor
(configuration, dashboards, backup, reload, add-on restart and Core restart).
The four typed write families are unchanged.

**A recovery record holds at most 128 events.** Before 2.20.0 a full record
could not be written again, so its change was never settled.

- Interrupted before anything was sent: from 112 events on, the next recovery
  pass stops the operation as `failed_pre_dispatch` with the code
  `pre_intent_event_bound`. Nothing was sent and its locks are released. A
  one-step plan is then `failed`: create and approve a NEW plan, because the
  old one cannot be applied again. If an earlier step of the same plan had
  already completed, the task ends in manual review instead.
- Possibly sent: recovery reads a bounded number of times. The eighth counted
  failed attempt goes to manual review without another read.
- To make room, recovery removes only its own bookkeeping events, and only
  events the audit log already has. The send, its result, every read and the
  final result are never removed.

**`audit_blocked_count`** (governance health, `f3`) counts records that are full
and wait because the audit log refuses writes. Such a record keeps its lock,
sends nothing and gets no new event (`execution_record_audit_pending`). A record
whose task is already finished is counted too while it waits for its cleanup. A
cancel or an administrator action answers `change_in_progress` and can be tried
again. It settles by itself once the audit log accepts writes. After a crash an
audit entry can appear twice; it is never lost.

**A recorded send is published first.** If the process stopped after recording
that a change may have been sent, each recovery pass writes that to the task
and plan before anything else decides about them. A change that may have been
sent is no longer reported as `failed_pre_dispatch`. While the recovery file of
an unfinished change is missing or unreadable, no new governed change is
accepted. The way back is to restore an add-on backup; never delete a record.

**An unfinished hold is completed.** If the process stopped between "manual
review" and the hold on the target, recovery now makes the hold, once no live
lease is left. An administrator can then recheck and release it as before.
**`undetermined_lock_count`** counts finished changes whose lock rows do not
match their record, also when the release was already decided, and changes that
hold a lock but have no stored definition (once per change). Recovery changes
nothing for them, an administrator's release refuses them, and their target
stays blocked. A decided release whose lock differs is not reported as done.
A start goes on with such a decided release only if all its holds are still
there under one owner, or if none is left. If some are gone, or the holds name
more than one owner, nothing is changed and the server opens with governed
changes off (HAMCP-879, see below).

**An unreadable lock store has its own signal (HAMCP-848).** At the recovery
bound a pass that cannot read the lock store waits, as in 2.19.0. For changes
that run through the shared executor its internal result code is now
`recovery_lock_store_unreadable` instead of `recovery_waiting_for_lock_lease`.
The four typed write families keep the old code. **`lock_store_unreadable_count`**
(governance health `f3`, and each typed family's own health) counts these
passes since the add-on started. A count that grows means the lock store must be
repaired; a live lease does not raise it.

**A read that finds Core restarting is not a failed attempt (HAMCP-797).** If
Core starts to restart just as recovery is about to read a change back, the
pass gives its claim back. The recovery record then shows
`execution_claim_yielded` with the code `core_window_claim_returned` after that
`recovery_claimed`; such a pair is not counted among the eight recovery
attempts, and the two are removed only together. The executor's internal result
for the pass carries `recovery_waiting_for_core`.

**Recovery waits while Core restarts (HAMCP-797).** While the Core restart
window is open (`recovery` of `home_assistant_core_authority`), recovery does
not touch a change whose next step needs Core: no claim, no event, no read.
A change that was already sent is read back once after the window. Families
that get a final read wait until the window closes, even past their evidence
deadline; the others wait up to that deadline. Applying such a plan again, or
asking for a new observation or verification in the Ingress page, is refused
with the retryable `core_authority_recovering`, after the stored attempt was
made public. Its details then say `execution_state_persisted: true`. Reload the
Ingress page before you try again, because each request uses up the page's
token. The same applies when an administrator's release is refused because
recovery changed the record meanwhile; nothing was released then. A waiting
change shows as unfinished in health; it does not count in
`recovery_transitions` or `recovery_failures`. One sweep looks at up to 64
waiting changes per phase and goes on from there in the next one.

**A governed Core restart waits for Core (HAMCP-732).** A Core restart takes
its own Core authority away. After it was sent, that is "still waiting" up to
its evidence deadline, 30 minutes after the send, and no longer a reason for
manual review. `apply_change_plan` answers `observing`; recovery then waits
without a claim, an event or a read. For this one operation that also holds
while no restart window is open, for example while Core answers again but is not
admitted yet. Every other operation goes to manual review then, as before.
Applying the plan again is refused with the retryable
`core_authority_recovering`. The restart is never sent a second time.
Once Core is back, the task ends as `succeeded_verified` only when an outage was
seen, Core has the same identity and a valid configuration, and Core's own
logbook has a "started" entry from after the send. The outage is seen by the
probe after the send, or in Core's own connection record: a connection lost
(`transport_error`, `server_closed` or `heartbeat_timeout`) after the recorded
send and by the deadline. A refused login (`auth_failed`) or another cause is no
outage. That record is in memory only. The next recovery pass keeps the outage,
and so does a recheck or a second apply that reads before it. If this add-on
restarts before that, a restart that worked can still end in manual review.
A restart that is not confirmed by the deadline goes to manual review and holds
its lock, as before, only later.

**Work that outlives its task (HAMCP-789, HAMCP-797).** A task can end while a
child of it still owes something: audit entries, or a lock to hold or release.
Recovery now finishes both, also after restarts, and each with its own retry
time (30 seconds up to 1 hour): a refusing audit log does not delay a lock, and
a waiting lock does not delay the audit entries. It keeps one small file per
such child in `terminal-obligations`. A lost or damaged file is made again from
the stored records, and the file goes when nothing is owed. One sweep reads at
most 16 of these files and acts on at most four, together with the changes that
end in the same sweep; an action that fails counts too. The four-action limit
covers obligation files only. Expired locks are checked separately and may also
be released in the same sweep, while time remains within the sweep's time
budget.
**`terminal_obligations_pending`** (governance health `f3`, also in the compact
answer) counts these children, and children that still hold a lock after their
task record was removed.

**A sent change whose task already ended is not read again.** Once its evidence
deadline has passed it goes to manual review with the reason
`terminal_parent_unverified`; nothing is read and nothing is sent. The families
that already get one final read keep it. Its target stays held until an
administrator rechecks and releases it. A lock that belongs to another change
is never released.

**Five operations give their lock back after 24 hours.** If a backup, a reload,
an add-on restart, a restart of this add-on or a Core restart was sent and
never confirmed, its lock is released 24 hours after the send. The change stays
in manual review; it is not reported as done. The reason in the audit log is
`unconfirmed_24h_release`. This also releases such locks left by 2.4.2-beta.24.
An undo, an add-on update, start, stop or options change, and every other hold
stay until an administrator releases them. Every release of a hold is written
to the audit log as `f3_conflict_hold_release_recorded`, also if the log
refused at first. One release can appear in both the old and the new form, and
twice after a crash; it is never missing. An entry the log refused is counted in
`terminal_obligations_pending` at once (HAMCP-892), not only at the next pass.

**Which old records are removed (HAMCP-878).** Each start removes ended plans
and tasks older than 90 days, but not those that something still needs: a lock,
a held lock, a step that is not finished, or an audit entry that is owed. They
go at the first start that finds nothing needing them any more. So an administrator can
still recheck and release a held change after 90 days. If the start cannot read
one of the lists that say what is needed, it removes nothing and logs
`governance_retention_skipped`. The clean-up is the last step of a start, and a
start that leaves governed changes refused removes nothing.

**When the plan or the task record is gone.** Earlier versions removed a plan
after 90 days also while its lock was held, and damage can lose one. A sent
child without its plan or task goes to manual review like any other. A change of an `input_boolean` state or of a dashboard can never be an
undo, so its own lock is released; the five operations above follow their
24 hours; everything else stays held, because it may be an undo. A multi-step
undo holds every key, `home_assistant:core` included, so all other governed
changes are then refused with `lock_conflict`: look for that held undo first.
**Nobody can clear a hold whose plan is already gone.** The way back is the
whole add-on backup from before the loss. A child that was never sent ends as
`cancelled_pre_dispatch` and gives its own locks back. Since HAMCP-880 this
includes a backup, a reload and the restarts that stopped between taking their
lock and storing it. If it cannot be
proven whose lock it is, the lock stays, `undetermined_lock_count` counts it,
and it can block unrelated changes; it does not stop a start.

**A plan that said "failed" although every step was verified (HAMCP-883).** The
next start corrects it and writes `f3_plan_result_corrected` to the audit log
first, with the plan's status and outcome before and after. Nothing is read from
Home Assistant and nothing is sent. The whole behavior after a stop is in
`docs/GOVERNED_EXECUTION_RECOVERY.md`, "A stop in the middle of a change".

**One stored record that cannot be used (HAMCP-777, HAMCP-829, HAMCP-830).** A
start sets one damaged change aside when the other records prove which locks it
needs. Other changes go on after that start. `get_server_health` then answers
with `governance.status` `degraded` and three more fields:

- `damaged_records`: at most ten rows `{kind, id, state}`. `state` is
  `unusable`, `plan_missing`, `task_missing` or `plan_and_task_missing`. No
  content of the record is shown.
- `damaged_record_count`: the number of all such records.
- `damaged_records_next_step`: what to do.

The three fields are absent when no record is damaged. The plan also counts as a
projection failure, so `list_change_plans` answers with `partial: true` instead
of failing. The state lasts until a restart finds the record usable again.

A set-aside backup, reload or restart that was sent and never confirmed also
gets the `unconfirmed_24h_release` above, but not before the time to observe its
result and the step's last claim are over too. One that had ended with a known
result, and stopped before its locks were released, gives them back when all of
them have expired. In both cases locks that are not exactly the recorded ones
stay.

A record that is damaged while the server runs is named in the same three
fields. Known limit (HAMCP-937): no approved change goes through until the
add-on is restarted once; then the damaged change is set aside and new changes
work.

A plan that the disk could not read is not moved. It is counted in `total_plans`
and named in `projection_failures`.

While the disk cannot read a stored plan, health answers and names that plan. If
its change has not ended, new plans are usually refused. If its change has
started and has not ended, other approved changes are refused too, from the next
recovery check on (about every 30 seconds). Once the file can be read, both end
without a restart: usually after the next recovery check, at the latest after
about five minutes. Health names the plan as damaged until the next start.

In a rarer fault the disk cannot even look up the file. Then health gives no
answer, and the list of plans can fail too, until the disk works again.

**A start without that proof (HAMCP-879).** The server opens with every governed
change and every new direct control write refused; reads work, and
`get_server_health` names the damaged record and the next step. Restart the
add-on once. If the state stays, restore the whole add-on backup from before the
damage. Restore an add-on backup only when more than 24 hours have passed since
that backup finished. If not, stop the add-on and wait before you restore. The
add-on starts by itself after a restore. Never delete a stored record or its
quarantine copy. The full list is in `docs/GOVERNED_EXECUTION_RECOVERY.md`,
"Stored records that cannot be read at a start".

**Before a downgrade to 2.4.2-beta.26.** 2.4.2-beta.26 is the only version that
2.4.2-beta.27 supports going back to, and only when all three conditions of step
4 are met. In every other case the way back is the whole add-on backup made
before the update. Restore an add-on backup only when more than 24 hours have
passed since that backup finished. If not, stop the add-on and wait before you
restore. The add-on starts by itself after a restore. If you need 2.4.2-beta.25,
go to 2.4.2-beta.26 first, meet the same three conditions there, and then follow
the rollback section of its release notes: 2.4.2-beta.25 cannot check or release
a native add-on operation, so wait until recovery has finished.

1. Approve and apply nothing new.
2. Call `get_server_health` with `detail="compact"` and read
   `governance.f3.downgrade_inventory`.
3. If `native_addon_holds` is not 0, release here what can be released:
   2.4.2-beta.25 and older cannot do it.
4. Stop the add-on only while all three are true:
   - `status` is `drained`; `pending` lists what is still open, per kind;
   - `native_addon_holds` is 0;
   - no damaged or set-aside record exists. Each one that this start found, or
     that was found since, counts under `parent_not_finished`, also when its
     change finished long ago, so `status` stays `pending`. After a start with
     governed changes off (HAMCP-879, above) `status` is `not_checked`. If a
     damaged record was found at any time, or if you are not sure, use the
     backup.

| `pending` kind | What is still open | What ends it |
|---|---|---|
| `child_not_finished`, `parent_not_finished` | a change that is not finished, or a stored record that cannot be used | recovery; for a damaged record only the whole add-on backup from before the damage |
| `audit_tail_undelivered`, `release_audit_owed` | audit entries the log has not taken | recovery, once the log accepts writes |
| `hold_not_made`, `parent_cleanup_pending`, `unsent_lock_cleanup`, `finished_lock_cleanup` | a lock to hold or to give back | recovery |
| `timed_hold_waiting` | a lock of one of the five operations | recovery, 24 hours after the send, or an administrator |
| `lock_undetermined` | a lock that no record explains | nothing yet; it stays |
| `obligation_file` | a file in `terminal-obligations` that cannot be read or that no open work explains | recovery removes or repairs it; one that belongs to no change stays |

A later change makes the answer stale (`checked_at` says when it was read). No
answer, an error, an answer without the inventory and `not_checked` all mean
"not drained": wait and ask again. `permanent_holds` counts complete holds that
recovery never ends, also that of a verified change whose plan is gone (perhaps
an undo). They do not block the downgrade, because the older version keeps them,
except those that `native_addon_holds` counts. An undetermined lock does block
it.

**Native add-on operations and an older version.** 2.4.2-beta.26 treats them as
this version does. For the two versions before it, this table is what tests of
the shipped code of both versions showed. It is not a promise for 2.4.2-beta.24:
only the records of add-on restarts were tested with it. Neither version sends
such an operation again.

| Record of a native restart | 2.4.2-beta.25 | 2.4.2-beta.24 |
|---|---|---|
| planned, or approved and not applied | readable; an apply is refused before anything is sent; it expires | the same |
| sent and not finished | ends in manual review with a hold on `addon:<slug>`; the result cannot be checked | the same |
| sent and not finished, but the task it belongs to has already ended | ends in manual review with a hold on `addon:<slug>` | stays `observing` and keeps its lock on `addon:<slug>`; nothing settles it |
| the timed hold of a restart in manual review, also when its plan is gone | recovery gives it back 24 hours after the send | stays |
| the lasting hold of a verified restart whose plan is gone | stays | stays |
| finished | readable | readable |

- **Two kinds of hold.** A restart that was sent and could not be confirmed goes
  to manual review with a *timed* hold; it is `timed_hold_waiting`, and recovery
  ends it 24 hours after the send, also when the plan is gone. A *lasting* hold
  is that of a restart that was verified, but whose plan was gone before its
  lock was given back. Recovery never ends it.
- **A count that stays above 0.** `native_addon_holds` counts lasting holds
  only. The administrator's release needs the plan (HAMCP-878). While such a
  hold stays, governed restarts of that one add-on are refused with
  `lock_conflict`, on every version. A downgrade is not supported then: the way
  back is the whole add-on backup made before the update.
- **2.4.2-beta.25 and older restart add-ons through ha-mcp**, so they need that
  add-on for it. 2.4.2-beta.26 does not.
- **2.4.2-beta.24.** Not supported directly; go to 2.4.2-beta.26 and then to
  2.4.2-beta.25 first. It does
  not know the files in `terminal-obligations` and loses what they stand for.
- **2.4.2-beta.23 or older.** Not supported. These versions do not know the
  restart of Engineering itself, so they cannot read its record, not even when it
  has finished. The way back is the whole add-on backup made before the update;
  it also brings back the old records.
