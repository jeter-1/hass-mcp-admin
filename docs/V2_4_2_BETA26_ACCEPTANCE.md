# Engineering 2.4.2-beta.26 acceptance

**Status: released; not accepted by itself. Its acceptance is carried by
2.4.2-beta.27 (by the owner, 2027-01-01).**

This contract covers the 2.21.0 build, released as 2.4.2-beta.26. It follows
2.4.2-beta.25 (the 2.20.0 build, HAMCP-866, #821). Its content landed through
item pull requests into the `release/2.21.0` integration branch. The release
pull request's description states the Evidence result, release CI, tool
catalog, start-up times, rollback target and publication; a documentation pull
request after the release records the outcome.

See also the release notes:
[`V2_4_2_BETA26_RELEASE_NOTES.md`](V2_4_2_BETA26_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.26`, following 2.4.2-beta.25. The owner
approved this version with the plan that starts the 2.21.0 build: decision
D171b (Josh, 2026-12-25, "Yes, approved"), recorded in the owner decision
record kept outside this repository. The change to `config.yaml` and
`version.py` is a protected-file edit, limited to the version line, and D171b
covers it. "2.21.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.25
(#821), and CI validates every pull request against `origin/main`, whatever
its base (`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`):
a pull request that changes any file under `hass_mcp_engineering_beta/` other
than its `AGENTS.md` must carry a version newer than `main`. So 2.4.2-beta.26
is materialized once on `release/2.21.0`, created from `main` at a1ccce95,
and item pull requests carry no version change of their own. The version is
materialized in all three version authorities (`config.yaml`, `version.py`
and `scripts/validate_addon_metadata.py`), with no staged declaration left.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance, then the separately approved live steps.

It authorizes none of the later stages.

## Items

Each item is reviewed in its own pull request into `release/2.21.0`, or in a
merge train where the owner approved one (T1, T2, K1 and N1; D171b). An item
that has not landed is not part of this release, and this contract makes no
claim about its behavior. Each unit edits only the protected files its stated
purpose needs, after its file list has been checked (D171b).

| Unit | Item | Scope | State |
| --- | --- | --- | --- |
| D0 | HAMCP-896 | Version declaration 2.4.2-beta.26 | landed (#823) |
| K1 | HAMCP-901 (part) | Support window: Core 2026.12.3 current, 2026.12.2 rollback; no newer Core bound | landed (#841) |
| A1 | HAMCP-860 (part), HAMCP-858, HAMCP-460 | Native add-on list and stats | landed (#824) |
| A2 | HAMCP-860 (part), HAMCP-857 (part), HAMCP-250, HAMCP-151, HAMCP-436 (part), HAMCP-900 (part) | Native add-on restart and self restart | landed (#829) |
| H1 | HAMCP-731, HAMCP-675, HAMCP-897 (part) | Stop contacting ha-mcp | landed (#832) |
| H2 | HAMCP-652 (part), HAMCP-877 | Delete the read gateway and readmission | landed (#835) |
| H3 | HAMCP-652 (part), HAMCP-898, HAMCP-897 (rest), HAMCP-826, HAMCP-559, HAMCP-470 | Delete the ha-mcp transport and its providers | landed (#837) |
| H4 | HAMCP-652 (rest), HAMCP-465, HAMCP-467, HAMCP-468, HAMCP-899 | Delete the ha-mcp policy, registry, options and CI lanes | landed (#838) |
| F1a | HAMCP-879 | A start with a damaged stored record | landed (#830) |
| F1b | HAMCP-777, HAMCP-829, HAMCP-830, HAMCP-833, HAMCP-913 | Other changes go on beside a damaged one | landed (#839) |
| F2a | HAMCP-878 (part), HAMCP-880, HAMCP-892 | A plan and its task stay while a lock needs them; locks of operations that were never sent | landed (#833) |
| F2b | HAMCP-878 (part), HAMCP-900 (part) | Two more kinds of file damage at the start; the page of one stored record says when a lookup failed | landed (#840) |
| F3 | HAMCP-882, HAMCP-883, HAMCP-911, HAMCP-912 | Crash and missing-record outcomes; a change with several steps after a restart | landed (#836) |
| F4 | HAMCP-881, HAMCP-886, HAMCP-888 (case 1), HAMCP-889 | Older reconciler and leftover steps | landed (#827) |
| S1a | HAMCP-859 (part) | Generated ha-mcp path hidden without a setting | landed (#825) |
| S1 | HAMCP-779, HAMCP-761, HAMCP-859 | Shared sanitizer | landed (#834) |
| T1 | HAMCP-872, HAMCP-876, HAMCP-885, HAMCP-558, HAMCP-893, HAMCP-894 | Small read fixes | landed (#826) |
| T2 | HAMCP-873, HAMCP-884 (with HAMCP-870's open part), HAMCP-891 | Small checks | landed (#828) |
| - | HAMCP-910 | Automations that reach an entity by label, area or template | landed (#831) |
| N1 | HAMCP-901 | Release documentation | landed (#841) |
| - | HAMCP-953 | A stored change or list of steps that holds another change than its file name says is refused | landed (#843) |

**Moved to 2.22.0 (owner decision D231b):** the administrator's release of a lock whose
plan is already gone, and the administrator page for a set-aside change. This contract
makes no claim about them. Such a lock has no administrator release in this version, as
in 2.4.2-beta.25. Never delete a stored record to get rid of a lock.

## 1. Source and offline acceptance

The release pull request's description binds each landed item's
owner decision and scope, its pull request, reviewed head and review record,
its offline evidence (success and refusal paths and negative reachability),
and its security section. It also binds `2.4.2-beta.26` materialized with
exact document resolution, the final head SHA, its `validate` run and the
single Evidence tier log. The Evidence tier runs once, on the final release
head.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. The release pull request's description states the run.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.** #842 merged to `main` as 4141908e on 2026-12-30.
Publisher run 52813400058 succeeded on attempt 1. It published tag
`v2.4.2-beta.26` and image `ghcr.io/jeter-1/hass-mcp-engineering-beta` with digest
`sha256:57132882c961eebdcb291ac5da3844302f8886793faaf9017ab06eb5cca0b01f`.

## 4. Installed acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. It starts with reads. Each live step (an add-on restart, a reload,
a Core restart, stopping or uninstalling ha-mcp) needs Josh's own approval,
one at a time. Nothing in this document gives that approval.

**What happened.** This version was installed on 2026-12-30. The reads and steps 1 and 2 of
4.3 had their good end. After step 2 Engineering lost Home Assistant for about 20 seconds.
Step 3, the restart of Engineering itself, was refused before the send, and nothing was
sent. The live steps stopped there. Before the next release, a test automation was created
and removed again, and the reads were repeated with ha-mcp stopped; both went well. Home
Assistant was not restarted through this version, and ha-mcp was not uninstalled on it.
2.4.2-beta.27 corrects the faults found here; its release notes name them. The whole stage
ran on that version, and its acceptance carries this one; see the
[2.4.2-beta.27 results](V2_4_2_BETA27_ACCEPTANCE.md#results).

A field name below is a path inside `data` of the named reply. Only `success`,
`error_code`, `details`, `metadata` and `response_completeness` stand beside `data`.

### 4.1 Before the update

- No governed change is unfinished: `get_server_health` with `detail="compact"`
  shows `governance.f3.downgrade_inventory` with `status: drained`.
- One read of `list_change_plans`: write down `projection_failure_count` and the
  codes in `projection_failures`.
- A backup of the whole Engineering add-on exists. No change is applied from the
  start of that backup until 4.2 has passed.
- ha-mcp stays installed at 9.2.0.
- Restore an add-on backup only when more than 24 hours have passed since that
  backup finished. If not, stop the add-on and wait before you restore. The
  add-on starts by itself after a restore.

### 4.2 Reads, with ha-mcp still installed

Health and identity:

- `server_info`: `server.version` is `2.4.2-beta.26` and `server.build_sha` is the
  published build.
- `get_server_health` with `detail="compact"`: `governance.enabled` is true,
  `governance.storage_status` is `healthy`, `governance.storage_corruption_count` is 0,
  and `governance.f3.downgrade_inventory.native_addon_holds` is there and 0 (units A2
  and F1a).

Native add-on list and statistics (unit A1):

- `ha_get_app` answers, and `metadata.provider` is `engineering`. With more than 50 add-ons,
  `next_offset` gives the next page; on the last page it is `null`.
- With `include_stats=true` a started add-on has `stats.cpu_percent` and
  `stats.memory_usage` in its row of `apps`.

The end of ha-mcp calls (unit H1):

- The client's tool list has no `ha_get_blueprint` and no
  `ha_get_system_health`; `get_blueprint` and `get_system_health` answer.
- `get_server_health` with `detail="full"`: `upstream_dashboard`,
  `upstream_read_gateway` and `delegated_tools` are each `{"status": "retired"}`. The
  compact answer does not have them.
- `ha_search` for an automation, a script and a scene answers, and `metadata.provider`
  is `engineering`.

The deleted read path (unit H2):

- `entity_dependency_analysis` for an entity used in a script and in a
  YAML package answers, and no `provider` in `source_coverage` is
  `upstream_read_gateway`.

Small read fixes (unit T1):

- A `get_server_health` with `detail="full"` that was shortened has
  `response_completeness`, and its `omitted_paths` names what was left out. If operation
  counters were left out, `retrieval` names the call with
  `detail="operational_administration"`, and that call answers with them. If not,
  `retrieval` is empty. `retrieval_note` says that a part without such a call has no
  separate read. An answer that was not shortened has no `response_completeness`.
- `ha_search`: `count` equals the number of records on the page.

Counters (unit T2):

- `get_server_health` with `detail="operational_administration"`: in
  `governance.operational_administration`, `counter_sources.dispatch` is
  `legacy_plans_and_f3_tasks`. Write down `dispatch_attempts` and `dispatch_successes` of
  `operations.controlled_reload` for step 1 of 4.3.

Secrets (units S1a and S1):

- The add-on log since the start, and the replies of this section, show no private
  path and no token. Do not copy a secret into any record while you check this.

A stop in the middle of a change (unit F3):

- `get_audit_log` with `event="f3_plan_result_corrected"` shows no entry, or only
  entries whose plan now says `applied` in `get_change_plan`. No entry is normal.
- A stop in the middle of a change is not tried on the live system. Its proof is
  offline (#836).

The deleted connection to ha-mcp (unit H3):

- `list_capabilities` with `detail_section="beta_native"` and `category="governance"`:
  the row of `create_dashboard_update_plan` in `beta_native` has the provider
  `core_dashboard`. The default answer does not have this row.
- `get_server_health` with `detail="operational_administration"`:
  `governance.operational_administration.lifecycle_provider` is
  `{"status": "retired"}`.
- If `list_change_plans` shows a plan that an older version made with ha-mcp,
  `get_change_plan` still answers for it. Do not approve or apply such a plan as a
  test; its refusal is proven offline (#837).

The rest of ha-mcp (unit H4):

- The add-on started without a change to its options. The Supervisor log may name a
  removed ha-mcp option as unknown; it must not show a value. Do not save the add-on's
  options yet: a save clears the old values that 2.4.2-beta.25 would need.
- `list_capabilities`: `call_service` and `reload_domain` have `provider: null` and
  `routing: "unavailable"`.

One damaged record (unit F1b):

- `get_server_health` with `detail="compact"`: `governance.status` is not `degraded`, and
  `governance.damaged_records`, `governance.damaged_record_count` and
  `governance.damaged_records_next_step` are absent. If they are there, stop and record it; do not delete or change a file.
- `list_change_plans`: no row in `projection_failures` has the code
  `change_plan_storage_error` or `execution_task_storage_error`. Rows with
  `policy_snapshot_mismatch` are old plans that no longer match the approval
  policy, not damaged ones; `partial` is true because of them.
- Nothing is damaged on purpose on the live system. The proof for a damaged record is
  offline (#839).

Damaged files at the start, and the page of one record (unit F2b):

- On the administrator's pages, open **Stuck records**. The page answers. If it lists a
  record, open it: its own page shows the record, not "Record could not be read". No
  record in the list is normal.
- Nothing is damaged on purpose on the live system. The proof for a damaged file at the
  start and for a lookup that fails is offline (#840).

### 4.3 Live steps, with ha-mcp still installed

These steps also close the open part of HAMCP-436 (one reload, one add-on restart and
one governed Core restart with the E043 check). HAMCP-436 stays open until they have
run.

**Before the first step Josh names** the non-critical add-on for step 2 and the test
automation that step 4 creates (its id and alias).

**Rules for every step:**

- Josh approves each plan at its exact hash. A yes covers one step.
- Every applied plan was sent exactly once: `f3_children[0].dispatch_count` in
  `get_execution_task` is 1.
- Never apply a plan again and never make a second plan to try again. On a stop
  condition, record the plan, the task and the reply, and stop this stage.
- After each step, `governance.f3.downgrade_inventory` in the compact health has
  `status: drained` and `native_addon_holds` 0.

**Where the result is read.** `apply_change_plan` can answer before the result is known;
its `success: true` does not mean that the change worked. Read `get_execution_task` with
the task's id:

| What it shows | Meaning |
| --- | --- |
| `state: succeeded_verified`, `verification_summary.status: verified`, one entry in `f3_children` with `dispatch_count: 1` and `normalized_outcome: succeeded_verified` | **The good end.** `get_change_plan` then has `status: applied`. |
| `state: observing` | Sent, no result yet. Read again, until shortly after `f3_children[0].evidence_deadline`: 15 minutes after the send for a reload, 30 minutes for a restart. |
| `state: manual_review_required`, `manual_review_reason: f3_sequence_incomplete` | Stop. Sent, but not confirmed in time. For a reload or a restart `downgrade_inventory` is then `pending`, and the target stays locked until 24 hours after the send. For a configuration change (steps 4 and 5) the target stays locked until an administrator releases it. |
| `state: failed_post_dispatch` | Stop. The send was recorded, but the change did not reach the good end: it was refused, the check afterwards failed, or the call was proven never sent (`terminal_outcome: failed_after_intent_not_dispatched`; `dispatch_count` is 1 all the same). Do not conclude from this state alone that the step was sent. |
| `state: failed_pre_dispatch`, `dispatch_count: 0` | Stop. Nothing was sent. The reason is in `verification_summary.pre_dispatch_refusal.error_code`. |

The time of the send is `f3_children[0].dispatch_intent_recorded_at`. `dispatched_at` of
the task stays `null` when the answer to the send was lost, also after a good end.

**What the replies do not show.** For a change carried out as a task no reply holds the
proof of the restart itself: not how it was proven, not the old and the new process, not
the observed outage. In `get_change_plan`, `operational.verification.status` stays
`not_run`, and `restart_dispatch_confirmed` and `expected_disruption_observed` in
`operational.dispatch` stay false, also after a good end. That is not a fault and not a
stop condition. Engineering gives the good end only after its own check; steps 2 to 4
name what else can be seen from outside.

**Step 1. Reload the automations.** `create_reload_plan` with
`reload_target: "automation"`, approval, `apply_change_plan`, `get_execution_task`.

- Expected before the approval, in `get_change_plan`: `operational.provider` is
  `direct_home_assistant_operational`, and in `operational.baseline`
  `configuration_validation.status` is `valid` and `service_available` is true.
- Expected: the good end. `dispatch_attempts` and `dispatch_successes` of
  `operations.controlled_reload` are each one higher than in 4.2 (unit T2).
- Stop if the plan shows another value, if apply is refused, at any other end, or if
  `dispatch_count` is not 1. After the reload Engineering checks the configuration and
  the reload service once more; if one of them fails, the end is `failed_post_dispatch`.
  The reply does not say which one. `check_config` shows the state of the configuration.

**Step 2. Restart the named add-on (unit A2).** `create_addon_restart_plan` with its
exact slug, approval, `apply_change_plan`, `get_execution_task` until it has ended.

- Expected before the approval, in `get_change_plan`: `operational.provider` is
  `direct_supervisor_addon_lifecycle` and `operational.baseline.target_class` is
  `other_addon`.
- Expected: the good end. For another add-on it means that the Supervisor confirmed the
  restart and then showed the add-on started and unchanged. From outside: the add-on's
  own log, read in Home Assistant, shows one restart after the time of the send.
- Stop if the target class or the provider is another one, if apply is refused, at any
  other end, if `dispatch_count` is not 1, or if the add-on's log shows no restart or
  more than one.

**Step 3. Restart Engineering itself (unit A2).** The same call with Engineering's own
slug. The client loses its connection until the add-on is back, so the reply of
`apply_change_plan` can be missing. Do not apply again: `get_change_plan` has the task's
id in `execution_task.task_id`.

- Expected before the approval, in `get_change_plan`: `operational.provider` as in step 2,
  and `operational.baseline.target_class` is `engineering_addon`.
- Expected after the start: the good end. For Engineering itself it is given only when
  the running process is not the one that sent the restart. From outside:
  `uptime_seconds` in the compact health is less than the time since the send, and
  Engineering's own log shows one new start.
- Stop if the target class or the provider is another one, if apply is refused, at any
  other end, if `dispatch_count` is not 1, if `uptime_seconds` is more than the time since
  the send, or if the log shows more than one new start.

**Step 4. One Home Assistant restart, with E043 and the created identity.** This is a
restart of its own. Do not combine it with a change of Core, an integration, a component
or an add-on, and not with the restart of 4.4: the step shows one thing only, that a
waiting plan outlives a plain restart.

- Another Core version changes the authority, and the waiting plan is then correctly made
  invalid.
- A change of an integration, a component or an add-on is not itself part of the authority.
  Engineering compares Core's identity and version, the connection to it, and which of its
  own fixed checks of Home Assistant pass. Such a change makes the waiting plan invalid only
  if one of these then comes out differently.

1. Make a plan that creates the test automation (`create_configuration_plan`,
   `action: "create"`): a trigger that does not fire by itself and no action on a
   device. Josh approves it. Do not apply it.
2. `create_home_assistant_restart_plan`, approval, `apply_change_plan`. The task is
   `observing`. Do not apply the plan from 1 yet: while Home Assistant is away an apply
   is refused with `error_code: provider_unavailable` and
   `details.reason: core_authority_recovering`. Read `get_execution_task` until it has
   ended.
3. Read the compact health until `home_assistant_core_authority.recovery` has
   `recovery_state: restored` and a `last_restored_at` later than the send.
4. Apply the plan from 1. Read `get_execution_task` and `get_change_plan`.

- Expected for the restart: the good end. It is given only after Engineering saw Home
  Assistant away and then found Core's own start entry in the logbook, later than the
  send. From outside: `last_retirement_at` and `last_restored_at` in
  `home_assistant_core_authority.recovery` are later than the send, and `get_logbook` with
  `name: "Home Assistant"`, `name_only: true` and a `start_time` at the send shows one
  entry with `message: started`.
- Expected for E043: the plan from 1 is still valid and has the good end. The add-on log
  has one `core_authority_restored` record whose `context` has
  `reason: core_authority_identical` and `plans_preserved: true`.
- Expected for the identity, in `get_execution_task` of the plan from 1:
  `f3_children[0].created_identity_capture` is `captured`, and
  `f3_children[0].created_identity` has `resource_type`, `resource_target`,
  `storage_object_id`, `entity_id`, `registry_entry_id` and `registry_unique_id`.
  `get_change_plan` lists the same under `execution_task.created_identities`.
- Stop if the restart plan is refused while the other plan waits; at any other end of one
  of the two tasks; if a `dispatch_count` is not 1; if the logbook shows no start or more
  than one; if the log has `core_authority_changed` or `core_plan_window_capacity` as the
  `reason` of the `core_authority_restored` record; or if the identity is not captured.
  The code `core_authority_changed_since_plan` for the plan from 1 means that the restart
  made it invalid. Do not restart Home Assistant again to try once more.

**Step 5. Remove the test automation.** `rollback_change` with the plan from step 4,
approval of the plan in `rollback_plan_id`, `apply_change_plan`, `get_execution_task`.

- Expected: `rollback_change` answers `status: rollback_plan_created`; the new plan has the
  good end; `get_automation_config` for the automation then answers `success: false` with
  `error_code: automation_not_found`.
- Stop if `rollback_change` is refused, at any other end, or if `dispatch_count` is not 1.
  Removing the automation is then Josh's decision, with
  `create_configuration_delete_plan`.

### 4.4 Stopping and uninstalling ha-mcp

Only after 4.2 and 4.3 have passed. Each step needs Josh's own approval.
2.4.2-beta.25 needs ha-mcp, so going back after step 2 means installing it again.

1. Stop the ha-mcp add-on. Repeat the reads of 4.2. Expected: every answer is as before,
   and the remote connection works. The connection is the proof that the separate add-on
   "Webhook Proxy for HA MCP" does not need ha-mcp.
2. First remove dashboard cards that show entities of the ha-mcp add-on. Then uninstall the
   ha-mcp add-on, then the integration `ha_mcp_tools`. The integration needs a Home Assistant
   restart; this is not the restart of step 4 in 4.3.
3. Remove the ha-mcp connector from the AI client. Repeat the reads.

Do not remove the "Webhook Proxy for HA MCP" add-on, and do not copy its option
`mcp_server_url` anywhere. The add-on repository of ha-mcp also carries this add-on, so do
not remove the repository either. Stop if a read changes after step 1: start ha-mcp again and
record it. The way back is in the release notes, "Uninstalling ha-mcp".

## Rollback

The rollback target is 2.4.2-beta.25; its tag, commit and image digest are in the
release notes. The release pull request's description states whether rolling back is
safe.

The supported way back is 2.4.2-beta.25 only (owner decision D190b). Before it,
`governance.f3.downgrade_inventory` must show `status: drained` and
`native_addon_holds` 0, and no damaged or set-aside record may exist. The order
of work: approve and apply nothing new, release what can be released, then stop
the add-on. Otherwise the way back is the whole add-on backup made before the
update, by the rule in 4.1. Whoever needs 2.4.2-beta.24 goes to 2.4.2-beta.25 first. The steps are in
[`OBSERVABILITY.md`](../hass_mcp_engineering_beta/OBSERVABILITY.md), "Before a
downgrade". They are checked before this release is offered to the owner.
