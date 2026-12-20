# Engineering 2.4.2-beta.24 release notes

**Status: in progress.** Engineering 2.4.2-beta.24 is the 2.19.0 build. It
builds on 2.4.2-beta.23 (the 2.18.0 build, HAMCP-758, #764). Its content
lands through item pull requests into the `release/2.19.0` integration
branch, and the final release pull request completes these notes.

The owner approved the 2.19.0 plan (D96b). It covers native add-on
management, the load starvation seen under heavy reads, integrity coverage
for scripts, dashboards and scenes, proof of the Z-Wave and Zigbee readers
on real Core through stubs, a durable trace-watch design (design only;
moved to 2.20, see Items), and fixes found by review.

Acceptance: [`V2_4_2_BETA24_ACCEPTANCE.md`](V2_4_2_BETA24_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized at the base of `release/2.19.0` (`main` at
14469502; HAMCP-816, #766). These notes describe `release/2.19.0` at
be99c471b98cc22a05bc0c185078482568f9b6aa, the merge of #784. Each item
listed under Items has landed there; each item marked **pending** has not,
and these notes make no claim about its behavior. Nothing is published or
deployed: the installed version stays 2.4.2-beta.23 until the release pull
request merges and is published, and deploying it is a separate decision.
The repository tracker for these notes is HAMCP-817.

Still pending at be99c471: native add-on management (A1 #770 and A2 #782,
HAMCP-809), the integrity coverage units C1 (HAMCP-802, 806, 766), C2
(HAMCP-430, 483, #786), C3 (HAMCP-807, 765) and C4 (HAMCP-308, 764, 819),
HAMCP-818, HAMCP-847 (#785), and the test-only rows HAMCP-784 and HAMCP-785.

## Before you upgrade

- **No landed item adds, removes or renames a tool,** and none changes a
  tool description or public schema. The final release pull request states
  the CI-observed catalog (see Tool catalog).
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
- **Stored formats.** The final release pull request states which plan and
  task store files beta.24 adds or changes, and whether rolling back to
  beta.23 over them is safe (see Rollback).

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

Not in 2.19 (owner decisions, each with its own row):
- W1, the durable trace-watch design (HAMCP-808), moved to 2.20 (D99b).
  The approved plan's outcome 3 (the design passes review and Josh
  decides) is not met in 2.19.
- G1, config-flow schema reads (HAMCP-662), moved to 2.20 (D99b).
- S1's HAMCP-779 (both mechanisms), the REST occurrence provenance and the
  rest of HAMCP-761, moved to 2.20 (D99b).
- F1: HAMCP-789 and HAMCP-797 (D106b) and HAMCP-777 with HAMCP-829
  (D109b), moved to 2.20, design first (see Known limitations).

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

### Leases, recovery and scenes (HAMCP-691 to 695, 834, 836; #777, #779, #781)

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

## Known limitations

Each entry names the pull request it rests on or is marked **pending**. A
pending entry describes an item that has not landed in `release/2.19.0`;
the final release pull request updates it when the item lands or leaves
the release.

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
  YAML path is not yet in the loop-block probe (HAMCP-785, **pending**).
- **Inventory withholding narrowed to the keys a read uses (D115b).** E3
  (#783) landed: a value that fails closed in a key the integrity read never
  uses no longer withholds the whole current-state or registry inventory,
  and every value the read outputs is still screened. The same narrowing
  for the handoff and incident providers is HAMCP-818 (**pending**). E3 and
  HAMCP-818 also narrow HAMCP-790's whole-mapping withholding (#776) to the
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
- **Padded device classes** (HAMCP-847, #785, **pending**; HAMCP-849, 2.20;
  D112b). A non-blank cover or binary_sensor `device_class` with leading
  or trailing whitespace, such as `" garage"`, is matched exactly, so a
  padded protected class is not recognised as protected. D112b fixes this
  only in the two scene gateways (scene create and update), in HAMCP-847,
  which has not landed. Every other device_class reader, including
  `entity_availability_exposure_planning.py` and
  `entity_metadata_planning.py`, still matches exactly; the sweep is
  HAMCP-849 (2.20).
- **Create and update can classify the same classless binary_sensor
  differently (#777, #781).** Update reads the registry class and takes no
  class as `None`, which is not protected for a binary_sensor; create takes
  no class as unresolved, which is protected. A registry `device_class` of
  `""` alone means "no override".
- **Scene labeled keys** (HAMCP-765, C3, **pending**). As in beta.23,
  `scene <label>:` keys are not read by the integrity and dependency YAML
  readers. When C3 lands they are read as Core reads them.

Add-on management (A2, #782, **pending**):
- **Public outcome read-back after a failed store replacement (A2-R3-01,
  Medium; D117b; fix HAMCP-853, 2.20).** After a failed `AddonOutcomeStore`
  replacement during recovery, the public add-on outcome read-back still
  shows the earlier pending record. The gateway result itself is correct.
- **Dual-manager window (D94b).** A2 sets `hassio_role: manager`. Until
  HAMCP-810 (N6) lands, both this add-on and the upstream ha-mcp add-on hold
  the manager role.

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

Clients:
- **HA Admin and `provider_matrix` paging (#768).** The external HA Admin
  skill must follow the `detail_cursor` page requests; reading the matrix
  as one list misses rows once it pages. A2 (pending) would grow it
  further.

Carried from beta.23:
- Lifted or changed by a landed item: the dashboards-on-rebuild timeouts
  (HAMCP-801, #778), Core authority retirements missing from the audit log
  (HAMCP-798, #784), task files edited on disk (HAMCP-792, #774), the
  mapping-key collision in the strict sanitizer and the stored-plan re-scan
  (HAMCP-790, in part, #776; `secret_paths.redact_tree` itself is unchanged,
  see above) and the `get_system_health` policy text (HAMCP-800, #772).
- **Pending:** the stale script warning (HAMCP-802, C1) and scene labeled
  keys (HAMCP-765, C3).
- Not changed by a landed 2.19 item; their rows target 2.20: plan creation
  time (HAMCP-767), governance record projections (HAMCP-788),
  `list_change_plans` walk completeness (HAMCP-791) and startup time
  (HAMCP-793). Long backups (HAMCP-789) and readback in a restart window
  (HAMCP-797) are listed above.

## Evidence

**Pending.** The Evidence tier runs once, on the final release head.

## Tool catalog

**Pending.** The final release pull request states the CI-observed catalog.

## Deploy

**Pending.** See the acceptance contract.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe.
