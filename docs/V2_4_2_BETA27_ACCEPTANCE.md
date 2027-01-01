# Engineering 2.4.2-beta.27 acceptance

**Status: released and accepted with notes (by the owner, 2027-01-01).**
This contract covers the 2.21.1 build, released as 2.4.2-beta.27. It follows
2.4.2-beta.26 (the 2.21.0 build, HAMCP-896, #842). It is one pull request from
`release/2.21.1` into `main`. That pull request's description states the Evidence
result, release CI, tool catalog, start-up times and publication; a documentation
pull request after the release records the outcome.

See also the release notes:
[`V2_4_2_BETA27_RELEASE_NOTES.md`](V2_4_2_BETA27_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.27`, following 2.4.2-beta.26. The version is
materialized in all three version authorities (`config.yaml`, `version.py` and
`scripts/validate_addon_metadata.py`), with no staged declaration left. "2.21.1"
names the build, not the version string.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance, then the separately approved live steps.

It authorizes none of the later stages.

## Items

| Item | What must hold | Offline proof |
| --- | --- | --- |
| HAMCP-959 | As long as nothing else has changed the plan folders and no listing of them has failed, making a restart plan, sending the restart and checking it do not read the whole plan history, and sending and checking read the same number of records with a small and with a larger store. After a change from outside, and after a listing that failed, the next look reads the whole store once. The health of the plan store is not part of the proof of another add-on's restart, as in 2.4.2-beta.26: only a store that is in error, or gives no usable status, holds that proof, and the restart is never sent again. | `test_hamcp732_restart_apply`, `test_hamcp809_addon_restart_service`, `test_hamcp809_addon_lifecycle`, `test_hamcp738_load_counts`, `test_hamcp738_loop_block_probe`, `test_hamcp920_plan_folder_listing` |
| HAMCP-960 | Fewer stored plans than before do not stop the proof of a restart. | `test_hamcp732_restart_apply`, `test_hamcp809_addon_restart_service` |
| HAMCP-920, for the plan store | A listing of a plan folder that failed is a storage error, not an empty and healthy store, whichever read of the plan store met it. The error stays until a listing works again. One exception is accepted for this release: a `get_server_health` request that is already running when a listing begins to fail (HAMCP-979, see Limits). The list in memory stays as it was meanwhile, and then the store reads its plans once, without a restart of Engineering. | `test_hamcp920_plan_folder_listing` |
| HAMCP-961 | A dropped or unfinished dependency index does not stop the proof of a Home Assistant restart. | `test_hamcp732_restart_apply`, `scripts/core_operational_local.py` on a disposable Core |
| HAMCP-962 | After every governed send that changes a source of the index, the index is dropped. A read that starts then accepts only an index build that began after the drop. If the drop itself fails, the result of the send stays as it is and the old index stays in use up to its age limits. | `test_f3_runtime_integration`, `test_hamcp327_fail_to_ask`, `test_dependency_build_authority`, `test_hamcp804_refresh_publish_guard` and the tests of the changes themselves |
| HAMCP-902 | The version and these documents. | `test_docs_index`, `test_deployment_metadata`, `test_repository` |

**What must still not count as proven,** and is tested offline:

- for Engineering itself: a plan store that is `degraded` or in `error`, the same process
  answers, another build, audit storage that is not healthy, or a failed write to the audit
  log;
- for another add-on: a plan store in `error`, no confirmation by the Supervisor,
  another version, or an add-on that is not running. A `degraded` plan store and the audit
  log are no condition there, and nothing measures that the add-on's process was replaced;
- for Home Assistant: a plan store that is `degraded` or in `error`, no outage seen, no
  start entry, another Home Assistant, an invalid configuration, another build, audit
  storage that is not healthy, or a failed write to the audit log.

With a damaged plan store another add-on's restart counts as proven, as in 2.4.2-beta.26.
The restart's result does not name the damage; server health shows it: after a health
collection that succeeded, `get_server_health` reads `governance.storage_status: degraded`,
in the compact and in the full answer. While the check of the stored records after a start
still runs, `governance.status` can be `pending` and `storage_status` is then `null`. A note
in the result is planned (HAMCP-972).

**Two losses, accepted for this release.** The full read and the count that are gone could
notice two things that the new checks do not. A precise check of the plan store is planned
(HAMCP-971).

- **(a) A plan file that is damaged from outside while Engineering runs.** Before, the check
  after a restart read every plan and would have found it. Now the damage is found only when
  that record is next read, or when Engineering next starts. This concerns the restart of
  Home Assistant and the restart of another add-on. Engineering's own restart reads every
  plan again. If the file is replaced by another one instead of being written over, the time
  stamps of its folder change, and the store reads its plans again at the next question.
- **(b) A plan that disappears from the store.** Before, fewer plans than at planning time
  stopped the proof for Home Assistant and for Engineering itself, but nothing said which plan
  was missing. Now a missing plan stops no proof. That holds for any plan, also an open or an
  approved one; only the restart's own plan is still needed. The count had to go because
  Engineering removes old finished plans itself when it starts, and good restarts failed.
  What still holds: a listing of a plan folder that failed is an error, and a plan that is
  gone cannot be applied.

**Limits.**

- With a filled list in memory and unmoved time stamps of the plan folders, a fault that no
  read has met is not seen by a restart check (HAMCP-971).
- When the plan store is in error from the send on, the reply to the apply does not say that
  the restart was sent (HAMCP-978). The task holds it.
- A `get_server_health` request that has already listed the plan folders when a listing of one
  of them begins to fail can still answer `governance.storage_status: healthy` (HAMCP-979). In
  the full answer `governance.record_acknowledgement.ledger_status` is then `unavailable`,
  unless the listing first failed after the request's last look at the store; the compact
  answer does not have that field. While the folder still cannot be listed, the next health
  request is refused with a storage error. The checks of a restart ask the plan store itself,
  which is in `error` at the same moment, so this limit cannot prove a restart.
- Making a restart plan still reads the open plans (HAMCP-887).
- A change made in Home Assistant itself is seen late (HAMCP-963). The safety question of
  `control_helper` uses no index older than 600 seconds. An analysis can use one that is up
  to 3,600 seconds old: the first analysis after 600 seconds starts the renewal in the
  background, and while renewals fail the old index stays in use up to that age.
- The same holds for a change with an unclear answer that Home Assistant carries out late.
- When approval notifications are set up and a plan folder can no longer be listed just after
  the start's recovery pass, that start ends with an error before a port is opened, as it
  already did when the folder could not be inspected (with no stored plan a passing error is
  enough, with stored plans only if the folder's time stamps changed too), and the next start
  opens in restricted mode if the folder still refuses (HAMCP-973).
- The release notes name the others, under "Known limitations".

## 1. Source and offline acceptance

The release pull request's description binds each item's scope, the review record on
the reviewed head, the offline evidence (success and refusal paths and negative
reachability) and the security section. It also binds `2.4.2-beta.27` materialized
with exact document resolution, the final head SHA, its `validate` run and the
single Evidence tier log. The Evidence tier runs once, on the final release head.

**Met.** The description of release pull request #844 states the review record, the
start-up times against 2.4.2-beta.26 and the longest pause of each restart on a made-up
house of full size. The final head is f16f6600c52b98eb02c2c885c58b8f7be406aeff. Evidence ran
once on it and passed, 20 of 20 steps; its unit tests were reused from the pull request's
CI run 53059999332. While
Engineering is serving, that pause must be under 1,000 ms: in the apply and in every check
pass. That does not hold for the next look after a plan folder was changed from outside or a
listing of one failed: it reads the whole store once.

Two more things are outside that limit. This release does not cure them, and 2.4.2-beta.26
has them too:

- **(a) The start of Engineering** (HAMCP-793, HAMCP-388). Before it accepts connections,
  Engineering loads its store, connects to Home Assistant and runs the first recovery
  pass. The check of Engineering's own restart runs in that pass.
  - On the made-up house, loading the store and the first recovery pass together took about
    20 seconds, the same as 2.4.2-beta.26; connecting to Home Assistant and opening the
    listeners come on top and were not measured there. That store had ten changes that had
    been interrupted while they were sent. With none it took 17 to 18 seconds.
  - The event loop was held about 14 seconds while the store was loaded: the whole load is
    one hold. Two holds follow in the recovery pass, the first of 1.7 to 2.4 seconds and the
    second of 1.5 to 2.3 seconds. Many short holds come on top: in twelve starts with no
    interrupted change, the pass held the loop for 3.8 to 5.2 seconds in all.
  - Each interrupted change adds about 0.25 seconds to the first hold in the recovery pass;
    with ten it was 4.2 to 4.6 seconds. One start settles up to 16. More than ten was not
    measured.
  - An installation reads its own figures from its log ([4.2](#42-reads)). The load reads
    every stored plan and task, so it takes longer the more of them there are.
- **(b) Making the plan while many plans are open** (HAMCP-887). On the made-up house with
  100 open plans the longest pause was 5,700 to 7,632 ms.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Met.** On head f16f6600, pull request CI run 53059999332 passed 21 of
21 jobs and the full-tier run 53078142474 passed 22 of 22. #844 merged to `main` as
283a4f962cfc2d5134592abe5f2e9a5cdde36989 on 2026-12-31 at 21:31:25 CST; its tree is the tree
of f16f6600.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.** Publisher run 53082628681 succeeded on attempt 1. It
published annotated tag `v2.4.2-beta.27` (tag object
75935a1e5d94788bc159f858829e18c2ff7926cf) on 283a4f96, the prerelease of 2026-12-31
22:12:03 CST, and image `ghcr.io/jeter-1/hass-mcp-engineering-beta` with digest
`sha256:3829ef12fdcff66573b029c2a9d7e661037a8729cfdf26bd4598328a60986e69`. Post-publication
watchdog run 53086816259 succeeded.

## 4. Installed acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. It starts with reads. Each live step (an add-on restart, a reload,
a Core restart, uninstalling ha-mcp) needs Josh's own approval, one at a time.
Nothing in this document gives that approval. **Accepted with notes.** Every part of this
stage has run; see [Results](#results).

A field name below is a path inside `data` of the named reply. Only `success`,
`error_code`, `details`, `metadata` and `response_completeness` stand beside `data`.

**ha-mcp is installed and stopped during this whole stage, on purpose.** Changes, reloads
and restarts are then proven without it. Do not start it for a step. It is uninstalled only
in 4.4.

### 4.1 Before the update

- No governed change is unfinished: `get_server_health` with `detail="compact"`
  shows `governance.f3.downgrade_inventory` with `status: drained`.
- One read of `list_change_plans`: write down `projection_failure_count` and the
  codes in `projection_failures`.
- A backup of the whole Engineering add-on exists. No change is applied from the
  start of that backup until 4.2 has passed.
- It is a new backup, made for this update. The one from before 2.4.2-beta.26 does not
  replace it: it would bring back an older version and an older history.
- Restore an add-on backup only when more than 24 hours have passed since that
  backup finished. If not, stop the add-on and wait before you restore. The
  add-on starts by itself after a restore.

**What the way back restores.** Going back to 2.4.2-beta.26 without a backup keeps every
stored plan, task, record and audit entry; it needs the three conditions under
[Rollback](#rollback). The backup brings back the add-on as it was then: its version, its
options and its stored plans, tasks, records and audit log. Neither way undoes a change in
Home Assistant.

### 4.2 Reads

- `server_info`: `server.version` is `2.4.2-beta.27` and `server.build_sha` is the
  published build.
- `get_server_health` with `detail="compact"`: `governance.enabled` is true,
  `governance.storage_status` is `healthy`, `governance.storage_corruption_count` is 0,
  and `governance.f3.downgrade_inventory` has `status: drained` and
  `native_addon_holds` 0.
- The same answer: `governance.status` is not `degraded`, and
  `governance.damaged_records`, `governance.damaged_record_count` and
  `governance.damaged_records_next_step` are absent. If they are there, stop and record it;
  do not delete or change a file.
- `list_change_plans`: `projection_failure_count` and the codes are as in 4.1, and no row has
  the code `change_plan_storage_error` or `execution_task_storage_error`.
- `get_server_health` with `detail="operational_administration"`: write down
  `dispatch_attempts` and `dispatch_successes` of `operations.controlled_reload` in
  `governance.operational_administration`, for step 1 of 4.3.
- Without ha-mcp: `ha_get_app` answers and `metadata.provider` is `engineering`; `ha_search`
  for an automation, a script and a scene answers; `entity_dependency_analysis` for an
  entity used in an automation answers.
- The client's list has 116 tools, as in 2.4.2-beta.26. The release pull request's
  description states the same number.
- Engineering's own log, read in Home Assistant, after the first start of this version:
  write down `outcome` and `duration_ms` of the four `startup_phase_timing` records, with
  `phase` `store_load`, `core_boot`, `f3_recovery` and `listener_start`. Each figure is the
  length of that phase. No field gives the longest hold of the event loop or the total of
  the start. The figures are a record, not a limit.

### 4.3 Live steps

These steps also close the open part of HAMCP-436 (one reload, one add-on restart and
one governed Core restart with the E043 check). HAMCP-436 stays open until they have
run. An earlier version's result does not count for them: each one runs on this version.

**Before the first step Josh names** the non-critical add-on for step 2 and the test
automation that step 4 creates (its id and alias, and the entity in its trigger).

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
  `operations.controlled_reload` are each one higher than in 4.2.
- Stop if the plan shows another value, if apply is refused, at any other end, or if
  `dispatch_count` is not 1. After the reload Engineering checks the configuration and
  the reload service once more; if one of them fails, the end is `failed_post_dispatch`.
  The reply does not say which one. `check_config` shows the state of the configuration.

**Step 2. Restart the named add-on.** `create_addon_restart_plan` with its
exact slug, approval, `apply_change_plan`, `get_execution_task` until it has ended.

- Expected before the approval, in `get_change_plan`: `operational.provider` is
  `direct_supervisor_addon_lifecycle` and `operational.baseline.target_class` is
  `other_addon`.
- Expected: the good end. For another add-on it means that the Supervisor confirmed the
  restart and then showed the add-on started and unchanged, and that Engineering's plan
  store could be read. The health of that store is not part of the proof. It is no
  measurement that the process was replaced. From outside: the add-on's own log, read in
  Home Assistant, shows one restart after the time of the send.
- Expected for the freeze (HAMCP-959): Engineering keeps its connection to Home Assistant
  for the whole step. A health call that answers does not show this. Two signs do:
  - Engineering's own log, read in Home Assistant, has no `core_authority_retired` record
    between the apply and the end of the task. `get_audit_log` with
    `event: "core_authority_retired"` shows the same records; their time is
    `analysis_summary.at`.
  - `last_retirement_at` in `home_assistant_core_authority.recovery` of the compact health
    is the same after the end of the task as directly before the apply. Read it both
    times. It is `null` when there was no loss since Engineering started.
- Stop if the target class or the provider is another one, if apply is refused, at any
  other end, if `dispatch_count` is not 1, if the add-on's log shows no restart or more
  than one, if there is a `core_authority_retired` record in that time, or if
  `last_retirement_at` has changed.

**Step 3. Restart Engineering itself.** The same call with Engineering's own
slug. The client loses its connection until the add-on is back, so the reply of
`apply_change_plan` can be missing. Do not apply again: `get_change_plan` has the task's
id in `execution_task.task_id`.

- Expected before the approval, in `get_change_plan`: `operational.provider` as in step 2,
  and `operational.baseline.target_class` is `engineering_addon`.
- Expected after the start: the good end. For Engineering itself it is given only when
  the running process is not the one that sent the restart. From outside:
  `uptime_seconds` in the compact health is less than the time since the send, and
  Engineering's own log shows one new start.
- Expected for the freeze (HAMCP-959): Engineering's own log, read in Home Assistant, has no
  `core_authority_retired` record between the apply and the stop of the old process, that
  is, before the `server_starting` record of the new start. `get_audit_log` shows the same
  records as in step 2, also those from before the start. The health does not show it
  here: `last_retirement_at` is kept in memory only and begins at `null` with the new
  process.
- Expected for the plan count (HAMCP-960): the good end also when the start removed old
  finished plans. `governance.total_plans` in the compact health may be lower than before;
  that is no fault and no stop condition.
- Stop if the target class or the provider is another one, if apply is refused, at any
  other end, if `dispatch_count` is not 1, if `uptime_seconds` is more than the time since
  the send, if the log shows more than one new start, or if there is a
  `core_authority_retired` record between the apply and the new start.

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

1. On this version, make a plan that creates the test automation
   (`create_configuration_plan`, `action: "create"`): a trigger that does not fire by
   itself and no action on a device. Josh approves it. Do not apply it.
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
- Expected for the index (HAMCP-961): the good end does not depend on an analysis in
  between. Do not call one between the send and the end of the restart's task. The state
  of the index in health may be `invalidated` in that time; that is no stop condition.
- Expected for E043: the plan from 1 is still valid and has the good end. The add-on log
  has one `core_authority_restored` record whose `context` has
  `reason: core_authority_identical` and `plans_preserved: true`.
- Expected for the identity, in `get_execution_task` of the plan from 1:
  `f3_children[0].created_identity_capture` is `captured`, and
  `f3_children[0].created_identity` has `resource_type`, `resource_target`,
  `storage_object_id`, `entity_id`, `registry_entry_id` and `registry_unique_id`.
  `get_change_plan` lists the same under `execution_task.created_identities`.
- Expected for the next answer (HAMCP-962): the first `entity_dependency_analysis` after the
  good end, for the entity in the trigger of the test automation and without
  `refresh_index`, names the test automation.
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
- Then, before any analysis, call `get_server_health` once with `detail="full"` and write
  down `dependency_analysis.index.last_build_profile.phases`: the start, the elapsed time
  and the outcome of each source phase of the last index build. The undo builds the index
  when it is planned and again before its send; how much of its waiting time that takes is
  not known yet. This is a record, not a limit. If the answer was shortened,
  `omitted_paths` says so; record that.
- Expected for the next answer (HAMCP-962): after that read, `entity_dependency_analysis`
  for the same entity, without `refresh_index`, no longer names the test automation.
- Stop if `rollback_change` is refused, at any other end, or if `dispatch_count` is not 1.
  Removing the automation is then Josh's decision, with
  `create_configuration_delete_plan`.

### 4.4 Uninstalling ha-mcp

Only after 4.2 and 4.3 have passed. Each step needs Josh's own approval. 2.4.2-beta.26
does not need ha-mcp, so the supported way back stays open. 2.4.2-beta.25 does need it.

1. ha-mcp is already stopped. Repeat this once, in short form: `ha_get_app`, `ha_search`,
   `list_dashboards` and `entity_dependency_analysis` answer, and the remote connection
   works. The connection is the proof that the separate add-on "Webhook Proxy for HA MCP"
   does not need ha-mcp.
2. First remove dashboard cards that show entities of the ha-mcp add-on. Then uninstall the
   ha-mcp add-on, then the integration `ha_mcp_tools`. The integration needs a Home Assistant
   restart; this is not the restart of step 4 in 4.3.
3. Remove the ha-mcp connector from the AI client. Repeat the reads.

Do not remove the "Webhook Proxy for HA MCP" add-on, and do not copy its option
`mcp_server_url` anywhere. The add-on repository of ha-mcp also carries this add-on, so do
not remove the repository either. Stop if a read changes, and record it. The way back is in
the [2.4.2-beta.26 release notes](V2_4_2_BETA26_RELEASE_NOTES.md#uninstalling-ha-mcp).

### Results

Engineering 2.4.2-beta.27 (build 283a4f96) is installed on Core 2026.12.3. The results below
come from the Home Assistant admin session's reports of 2026-12-31 and 2027-01-01, relayed by
the owner, and from the architect's record, with identifiers withheld. All times are CST.
This document does not observe them again. The architect's reading of them is a Claude review
of Claude work, not an independent review. The owner approved the plan of each live step in
the approval panel, and did the removals of 4.4 by hand.

**Accepted with notes.** 4.1 to 4.4 had the expected results and met no stop condition. The
owner accepted this release with notes on 2027-01-01. Engineering 2.4.2-beta.26 was never
accepted by itself: its step 3 was refused before the send, and this release followed. Its
acceptance is carried by this one. The open part of HAMCP-436 is closed with it.

1. **Before the update (4.1), PASS.** Read on 2.4.2-beta.26 from 22:51 to 22:52:
   `downgrade_inventory` said `drained`, no plan and no task was open, and storage was healthy.
   `projection_failure_count` was 24; the 20 rows shown all had `policy_snapshot_mismatch`. A
   backup that holds the Engineering add-on was made at 23:07:02, before the update. ha-mcp was
   stopped, and stayed stopped.
2. **Reads (4.2), PASS.** Read from 23:15 to 23:17: version and build as published, storage
   healthy, nothing corrupt or damaged, `drained`, `native_addon_holds` 0, no faults.
   `projection_failure_count` was 24 again, with the same code in the 20 rows shown. The reads
   without ha-mcp answered, and the server reported 116 tools. `controlled_reload` stood at 1
   attempt and 1 success.
   - `governance.status` is not in the compact answer, nor in the full one.
   - Plans went from 384 to 377 and tasks from 297 to 292 over the update. The likely cause is
     the clean-up of old finished records at the start; it logs nothing when it succeeds, so
     no log line confirms it.
3. **Step 1, reload, PASS.** Sent at 23:30:56.340, ended well at 23:30:58.799,
   `dispatch_count` 1. `controlled_reload` went to 2 attempts and 2 successes. The logbook shows
   the reload at 23:30:56.641. All 129 automations were there afterwards.
4. **Step 2, another add-on, PASS.** Sent at 23:44:44.927, ended well at 23:44:49.484,
   `dispatch_count` 1. The add-on's own log shows one restart, started again at 23:44:48.501.
   Engineering kept running and kept its connection: no `core_authority_retired` record, and
   `last_retirement_at` was `null` before and after (HAMCP-959).
5. **Step 3, Engineering itself, PASS.** On 2.4.2-beta.26 this step was refused before the send.
   Here it was sent at 23:58:39.137 and ended well at 00:00:50, `dispatch_count` 1. The reply
   was lost, as expected, and apply was not called again. The log shows one new start, at
   23:58:43.565, and Engineering was listening at 23:59:17.838. The first health answer, about
   64.5 s after the send, showed an uptime of 62.6 s. There was no `core_authority_retired`
   record between the apply and the new start (HAMCP-959).
   - `total_plans` went from 379 to 380, the plan of this step. So no old plan was removed at
     this start, and the step does not show the case of HAMCP-960. That rests on the tests.
6. **Step 4, Home Assistant restart, PASS.** The first try stopped before any plan was made:
   two updates of custom integrations were waiting for a restart. The owner restarted Home
   Assistant by hand first. Engineering lost it at 00:47:33 and restored the authority at
   00:48:48, with `core_authority_identical` and `plans_preserved: true`. No plan was waiting
   then.
   - *The restart.* Sent at 00:55:22.471 while the plan for the test automation
     `hamcp_2211_acceptance_test` waited. The logbook shows one start, at 00:55:58.150. The
     authority was restored at 00:57:12.839, after 109.3 s, with `core_authority_identical` and
     `plans_preserved: true` (E043). The task ended well at 00:59:56.065, `dispatch_count` 1,
     with no analysis in between (HAMCP-961).
   - *The waiting plan.* Sent at 01:00:29.087, ended well at 01:00:32.542, `dispatch_count` 1.
     `created_identity_capture` was `captured`, with all six fields.
   - *The next answer* (HAMCP-962). Before the plan was applied, an analysis of `sun.sun` named
     10 sources. The first one after it, without `refresh_index`, named 11, the test automation
     among them. Each took 10.0 s, because each built the index new.
7. **Step 5, removal by undo, PASS.** `rollback_change` answered after 10.34 s with
   `rollback_plan_created`. The undo was sent at 01:10:29.313 and ended well at 01:10:31.602,
   `dispatch_count` 1; the apply answered after 16.16 s. `get_automation_config` then answered
   `automation_not_found`, and there were 129 automations again. The first analysis after that
   took 9.9 s and named the same 10 sources as
   before the waiting plan was applied in step 4 (HAMCP-962).
8. **Uninstalling ha-mcp (4.4), PASS.** Done by the owner by hand, on 2027-01-01.
   - *Before,* from about 01:25, with ha-mcp stopped: all reads answered over the remote
     connection. No dashboard card, automation, script, scene, group or template was found that
     names one of the add-on's 7 entities, and nothing that calls a service of `ha_mcp_tools`.
     Note 3 below names the limits of that search.
   - *The add-on* was removed at 03:35:52. From 03:36 to 03:41 every read answered. The add-on
     list had 17 entries, 18 before. Engineering did not restart and did not lose Home
     Assistant. The add-on's seven entities and its device were gone by 03:41:35.
   - *The integration* `ha_mcp_tools`: its config entry was deleted and its download removed,
     with one restart of Home Assistant by hand. The logbook shows the stop at 06:24:10 and one
     start at 06:24:48. The authority was restored at 06:25:40, with `core_authority_identical`
     and `plans_preserved: true`. From 06:38:28 to 06:40:16 every read answered again. There was
     no config entry and no service of `ha_mcp_tools`, and Engineering had not restarted. The
     configuration was valid. None of the 129 automations and none of the 5 scripts was
     unavailable, and there was no new repair issue.
   - *The connector:* there was no ha-mcp connector in the AI client, so none was removed. The
     reads from 06:38 to 06:40 are the last ones.
   - *Left over:* one ignored discovery entry that is not loaded. The "Webhook Proxy for HA MCP"
     add-on and the add-on repository stay, as 4.4 says.

After each step `downgrade_inventory` said `drained` and `native_addon_holds` was 0. Manual
review counted 1 the whole time, a task from 2026-10-31.

**The notes of the acceptance:**

1. HAMCP-960 was not shown on the installed system. It rests on the tests of the release.
2. The results on the installed system are the Home Assistant admin session's reads, relayed by
   the owner. The architect observed nothing there. The owner saw every approval in the panel.
3. The search before the uninstall had limits. Scripts, templates and dashboards were covered
   in part. Names built at run time, the text of blueprint files and everything outside Home
   Assistant were not searched. Since the removal no automation and no script is unavailable,
   and there is no new repair issue.
4. Core 2026.12.4 is offered and not installed. CI tests this release on Core 2026.12.3 as
   current and 2026.12.2 as rollback, not on 2026.12.4. Binding the newest Core is planned as
   the first pull request of 2.22.0. This decides only what CI tests, not which Core versions
   Engineering accepts: a compatible newer Core needs no new release of Engineering, see
   [Core compatibility updates without rebuilding Engineering](CORE_RELEASE_REGISTRY.md).
5. The known limits of the release stay as they were accepted when it was made; see the
   [release notes](V2_4_2_BETA27_RELEASE_NOTES.md#known-limitations).
6. What was found during this stage is filed for the 2.22.0 triage: HAMCP-981 to HAMCP-987,
   and the older HAMCP-629: the `min_level` filter of `get_incident_logs` leaves out
   Engineering's own log lines.

**Start-up times,** in ms. A record, not a limit (HAMCP-793, HAMCP-388):

| Start | `store_load` | `core_boot` | `f3_recovery` | `listener_start` |
| --- | --- | --- | --- | --- |
| After the update | 24,848.1 | 2,763.6 | 6,376.1 | 31.6 |
| Step 3 | 24,221.7 | 3,445.3 | 6,571.6 | 31.5 |

**The last index build of step 5,** read before any analysis. It ended at 01:10:27.396, before
the send, and took 9,594.9 ms. All four phases ended as `completed`, and the answer was not
shortened. No phase covers the first 7,044.8 ms:

| Phase | Start (ms) | Elapsed (ms) |
| --- | --- | --- |
| `script_diagnostics` | 7,044.8 | 242.8 |
| `yaml_sources` | 7,287.6 | 555.5 |
| `dashboards` | 7,843.1 | 1,422.5 |
| `global_sources` | 9,265.7 | 8.3 |

## Rollback

The rollback target is 2.4.2-beta.26; its tag, commit and image digest are in the
release notes. The release pull request's description states whether rolling back is
safe.

The supported way back is 2.4.2-beta.26 only. Before it,
`governance.f3.downgrade_inventory` must show `status: drained` and
`native_addon_holds` 0, and no damaged or set-aside record may exist. The order
of work: approve and apply nothing new, release what can be released, then stop
the add-on. Otherwise the way back is the whole add-on backup made before the
update, by the rule in 4.1. Whoever needs 2.4.2-beta.25 goes to 2.4.2-beta.26 first. The
steps are in [`OBSERVABILITY.md`](../hass_mcp_engineering_beta/OBSERVABILITY.md), "Before a
downgrade".
