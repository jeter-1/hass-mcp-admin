# Engineering 2.4.2-beta.27 release notes

**Status: released and accepted with notes (by the owner, 2027-01-01).**
Engineering 2.4.2-beta.27 is the 2.21.1 build, a small correction release. It
builds on 2.4.2-beta.26 (the 2.21.0 build, HAMCP-896, #842). It corrects five
faults: three around restarts, one about a failed listing of a plan folder,
and one about how soon Engineering sees a change that it made itself. It adds no
tool and removes none, and it changes no reply and no stored format.

The release pull request's description states the Evidence result, release CI,
tool catalog and start-up times. Release pull request #844 merged it to `main` as
283a4f96 on 2026-12-31 CST (2027-01-01 UTC), and it is published as tag
`v2.4.2-beta.27` (a prerelease).
The publication, the results on the installed system and the notes of the acceptance are
in sections 3 and 4 of the acceptance contract.

Acceptance: [`V2_4_2_BETA27_ACCEPTANCE.md`](V2_4_2_BETA27_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## In short

- **Sending and checking a restart no longer read every stored change
  (HAMCP-959).** Restarting an add-on, Engineering itself or Home Assistant made the
  server stand still while it read them all. With a long history that took many
  seconds, and a client could lose its connection in that time. A running Engineering
  now uses a list in memory for this, as long as nothing else has changed the plan
  folders and no listing of them has failed; after either, it reads every plan once
  again. Making the plan still reads the open plans, and the start of Engineering still
  reads everything
  ([Known limitations](#known-limitations)).
- **Two wrong reasons for an unproven restart are gone (HAMCP-960, HAMCP-961).** Two of
  the checks after a restart could fail although everything was in order. The other
  checks stay, and a restart that does not pass them still needs a manual check.
- **After a governed change, the next answer reads Home Assistant again
  (HAMCP-962).** After a governed change of what the dependency index is made from, the
  next analysis and the next safety question about a helper use a picture that was read
  after the change was sent. The one exception: if Engineering fails to drop the old
  picture, that one stays in use until it is too old. Before, the safety question could
  use one that was up to ten minutes old, and an analysis one that was up to an hour old.
- **A listing of a plan folder that failed is an error (HAMCP-920).** Before, the folder
  looked like an empty one, and the store counted as healthy. One exception is left, for
  a health request that is already running (HAMCP-979, see
  [Known limitations](#known-limitations)).

## Before you upgrade

1. **Finish your changes first.** Let every governed change end, or let its plan
   expire, before you make the backup.
2. **Make a new backup of the whole Engineering add-on.** Apply no change from the
   start of that backup until the health check after the first start of this
   version. A backup made before a change was sent does not know about it. If
   you restore such a backup while the approval is still valid, the change can be
   sent a second time.
3. **The rule for restoring.** Restore an add-on backup only when more than 24
   hours have passed since that backup finished. If not, stop the add-on and
   wait before you restore. The add-on starts by itself after a restore.
4. **Read [Rollback](#rollback).** Only 2.4.2-beta.26 is a supported way back.

ha-mcp is not needed for this update, nor for going back to 2.4.2-beta.26. It can
stay stopped.

The stored plans, tasks and records of 2.4.2-beta.26 are read as before; nothing is
converted. A plan to restart Home Assistant or Engineering itself that was made before
the update must be made again, because it belongs to the version that made it.

## What changed

### A restart no longer reads the whole history (HAMCP-959)

- **What went wrong.** Making a restart plan, sending the restart and checking it
  afterwards each need two values from Engineering's own store: is it healthy, and
  how many plans does it hold. To get them, Engineering read every stored change,
  and it did nothing else in that time.
- **What it does now.** It takes both values from the list that the store keeps in
  memory anyway. As long as nothing else has changed the plan folders and no listing of
  them has failed, sending and checking a restart read no more stored changes with a
  long history than with a short one. After either, the next look reads every plan again
  once, and that takes as long as before.
- **What stays.** `get_server_health` still does its full read, and it still reports a
  store that is damaged or cannot be read, with one exception for a request that is
  already running (HAMCP-979, see [Known limitations](#known-limitations)). When
  it reports that, the restart of Home Assistant or of Engineering itself is not counted
  as proven. For another add-on the health of the store is not part of the proof, as in
  2.4.2-beta.26. See [What proves a restart](#what-proves-a-restart).
- **What is lost.** The full read could notice damage from outside sooner. See
  [Known limitations](#known-limitations).

### Fewer stored plans are no fault (HAMCP-960)

- **What went wrong.** Engineering removes old finished plans by itself, also while
  it starts. After a restart it compared the number of plans with the number from
  before. One plan fewer was enough to ask for a manual check, although the restart
  had worked.
- **What it does now.** The number is recorded, not compared. The proofs for Home
  Assistant and for Engineering itself still need a healthy store. The restart's own
  plan and its task are still needed for every restart.

### A listing of a plan folder that failed is an error (HAMCP-920)

- **What went wrong.** When the folder of the stored plans was there but its content
  could not be listed, Engineering took it for an empty folder. The store then counted
  as healthy without the plans in that folder.
- **What it does now.** A listing that failed is a storage error, like a folder that cannot
  be inspected, whichever read of the plan store met it. The error stays until a listing
  works again. There is one exception: a `get_server_health` request that is already
  running when a listing begins to fail can still answer `healthy` (HAMCP-979, see
  [Known limitations](#known-limitations)). The checks of a restart are not affected.
  Engineering keeps the list it had, but does not take it as current; when a listing
  works again, it reads every plan once, without a restart of its own. A restart
  that was sent waits, and nothing is sent a second time; see
  [What proves a restart](#what-proves-a-restart). When a listing fails while Engineering
  starts, it opens in restricted mode, and no plan is removed; with approval notifications
  there is one exception (HAMCP-973, see [Known limitations](#known-limitations)). HAMCP-920
  stays open for the other stores.

### An index that the restart itself dropped is no fault (HAMCP-961)

- **What went wrong.** The dependency index is Engineering's picture of what uses
  what in Home Assistant. When Home Assistant goes away, Engineering drops this
  index, and the next reader builds a new one. The check after a Home Assistant
  restart asked for a finished index, so without such a reader it could not
  succeed. With the option for building the index at the start switched off, it
  could never succeed.
- **What it does now.** The state of the index is recorded, not required.

### What proves a restart

Each kind of restart has its own proof:

| Restart of | What must hold | What is not checked |
| --- | --- | --- |
| Engineering itself | Another process answers than the one that sent the restart. The add-on runs with the same name and version. Engineering has the same version, build and number of tools. The plan store and the audit log are healthy, no write to the audit log has failed in the new process, and no fallback was used. | The configuration of Home Assistant. |
| another add-on | The Supervisor confirmed the restart. The add-on runs with the same name and version. The plan store is not in error. | Whether its process was really replaced: nothing measures that. The health of the plan store is not part of the proof, and neither is the state of the audit log, as in 2.4.2-beta.26. Nor is the configuration of Home Assistant. |
| Home Assistant | It was seen to be away after the send, and its own start entry is in the logbook. It has the same name and version and a valid configuration. Engineering has the same version, build and number of its own tools. The plan store and the audit log are healthy, no write to the audit log has failed since Engineering started, and no fallback was used. | The state of the dependency index and the number of stored plans; both are recorded. |

With a damaged plan store another add-on's restart counts as proven, as in
2.4.2-beta.26. The restart's result does not name the damage; server health shows it.
Once `get_server_health` has read the store, `governance.storage_status` is `degraded`, in
the compact and in the full answer. While Engineering still checks its records after a
start, `governance.status` can be `pending` and this field is then empty; ask again later.
A note in the result is planned (HAMCP-972).

If, from the send on, the plan store is in error because a listing of a plan folder fails,
the apply answers `change_plan_storage_error` and does not say that the restart was sent; the
task holds it as `observing` (`get_execution_task`). Nothing is sent a second time. While that
lasts, no recovery pass gets past its first plan save, so other open tasks wait too, and the
manual review after 30 minutes comes only once the folder can be listed again.

If the folder can be listed again within the 30 minutes, the check of the restart goes on.
The task ends well only if the other conditions in the table hold too. An add-on that
then has another name or version ends the task as failed. If the add-on is not running
yet, the task waits for it. If it is still not running when the 30 minutes are over, or if
the Supervisor did not confirm the restart, the task ends in the manual review. The manual
review is final: after it, Engineering sends no other restart to that add-on until 24 hours
after the send, or until an administrator releases the lock.

### After a change, the next answer reads Home Assistant again (HAMCP-962)

- **What went wrong.** `control_helper` asks before it changes a helper that a
  safety-critical automation reads. That question comes from the index, and most
  governed changes did not renew it. For up to ten minutes it could miss an
  automation that had just been created through Engineering, or a label that had
  just been set, and the helper was changed without the question. The analysis tools
  could leave out the same change, for up to an hour.
- **What it does now.** After every governed change to a configuration, a helper's
  settings, an entity, a label, a scene or a dashboard, after its undo and after a
  governed reload, the index is dropped. That happens after the send and whatever
  the answer was, also after an error or an unclear answer. If the drop itself should
  fail, the result of the change stays as it is, and the old index stays in use until it
  is too old.
- **A build that was already running** when the change was made does not count any
  more. A reader that comes after the change waits for a new one. The same holds
  after a lost connection to Home Assistant.
- **What it does not promise.** The new picture is read after the change was sent, but
  it can still have gaps: something that cannot be read, or an automation that Home
  Assistant has not loaded yet. The answers name such gaps. A gap alone does not make
  `control_helper` ask; this rule has not changed.
- **What it costs.** The first analysis after a change waits for a new index instead
  of answering at once with an old one, and it fails when the index cannot be built.
  The first `control_helper` after a change waits too. If that takes longer than 30
  seconds, or the index cannot be built, it changes nothing and asks, with
  `reason: evidence_unavailable`. A call that already carries
  `acknowledge_safety_critical: true` does not stop at this question: it goes on without
  the evidence and says so in its answer. That is no promise that the change is made.
  The other checks still apply, and a helper that already has the value is not changed.
  A build that has begun goes on after the 30 seconds. A later call uses it if it began
  after the last change; if not, that call needs another build and can wait again.
  Without a change before it, `control_helper` is as fast as before. An answer with more
  than one page from `change_impact_analysis`, `configuration_integrity_analysis`,
  `entity_dependency_analysis`, or from `incident_correlation` or `handoff_generation`
  with the index included, can be refused when a change comes in between: with
  `stale_cursor` when the next page is asked for after the change, or, except for
  `entity_dependency_analysis`, with `analysis_unavailable` when the analysis was still
  running; ask again from the first page.

### CI support window

Unchanged: CI tests on Core 2026.12.3 as current and 2026.12.2 as rollback, and there
is no candidate. This decides only what CI tests, not which Core versions Engineering
accepts.

## Known limitations

### New or changed in this version

The first two are losses that are accepted for this release. A precise check of the plan
store is planned (HAMCP-971).

- **Damage from outside is seen later.** When something else damages a stored plan file
  while Engineering runs, the old check after a restart would have found it, because it
  read every plan. Now the damage is found only when that plan is next read, or when
  Engineering next starts. This concerns the restart of Home Assistant and of another
  add-on; Engineering's own restart reads every plan again. `get_server_health` still
  reads them all.
- **A plan that disappears does not stop the proof of a restart any more.** That holds for
  any plan, also an open or an approved one; only the restart's own plan is still needed.
  The old check compared the number of plans and never said which one was missing. It
  had to go because Engineering removes old finished plans itself when it starts, and
  good restarts failed. A listing of a plan folder that failed is still an error, and a
  plan that is gone cannot be applied.
- **A fault that no read has met is not seen by a restart check** (HAMCP-971). When the list
  in memory is filled and the time stamps of the plan folders have not moved, the check
  answers from that list. A plan folder that cannot be listed at that time then does not
  stop the proof, unless a listing has already failed and none has worked since.
- **The reply to a restart may not say that the restart was sent** (HAMCP-978). When the plan
  store is in error from the send on, `apply_change_plan` answers `change_plan_storage_error`,
  marked as retryable and without details. A second apply answers
  `execution_task_storage_error` and sends nothing. Until the store can be read again, the
  recovery passes stop for every open task. Look at the task with `get_execution_task`.
- **A health request that is already running can still say `healthy`** (HAMCP-979). This
  concerns only a `get_server_health` request that has already listed the plan folders
  when a listing of one of them begins to fail. That one answer can then have
  `governance.storage_status: healthy`. In the full answer
  `governance.record_acknowledgement.ledger_status` is then `unavailable`, unless the
  listing first failed after the request's last look at the store; the compact answer
  does not have that field. While the folder still cannot be listed, the next health
  request is refused with a storage error. The checks of a restart do not use this
  answer: they ask the plan store itself, which is in `error` at the same moment, so
  this limit cannot prove a restart. It is accepted for this release; the correction is
  planned.
- **Making a restart plan still reads the plans that are open** (HAMCP-887). With many
  open plans, Engineering can still stand still for some seconds while it makes one:
  5.7 to 7.6 seconds on a made-up house with 100 open plans. Finished plans and their
  tasks are not read for this any more, as long as nothing else has changed the plan
  folders and no listing of them has failed; after either, every plan is read once again.
- **A change made in Home Assistant itself is still seen late** (HAMCP-963). Only
  changes made through Engineering drop the index at once.
  - The safety question of `control_helper` can miss such a change for up to ten minutes.
    It never uses an index that is older.
  - An analysis can miss it for up to an hour. When the index is older than ten minutes,
    the first analysis still answers with the old one and starts a new build in the
    background. The answers after that build have the change. While builds fail, the old
    index stays in use until it is an hour old.
  - Where a tool offers `refresh_index`, `refresh_index: true` reads again at once.
- **A change with an unclear answer can be seen late too.** If Home Assistant carries it
  out only after the index was built again, it is missing for the same times.
- **Another add-on's restart waits while the plan store is in error.** It can end in a
  manual check although the add-on did restart. See
  [What proves a restart](#what-proves-a-restart).
- **A helper change made at the same moment as another change** may not see it, when its
  evidence was read while the other one was still being sent.
- **With approval notifications, a start can end with an error** (HAMCP-973). This happens
  when a plan folder can no longer be listed just after the first check pass of the start.
  Engineering then ends before it accepts connections, as it already did when the folder
  could not be inspected. With no stored plan a passing error is enough; with stored plans
  only if the time stamps of the folder changed too. The next start opens in restricted mode
  if the folder still cannot be listed. This is accepted for this release; that such a start
  opens in restricted mode instead of ending is planned.
- **One failed write to the audit log** still refuses every Home Assistant restart until
  Engineering itself is restarted, or ends one that was already sent in a manual check
  (HAMCP-964).

### Unchanged since 2.4.2-beta.26

The [2.4.2-beta.26 notes](V2_4_2_BETA26_RELEASE_NOTES.md#known-limitations) describe
the limits of the parts that this release does not touch. They all still apply. The first
three limits here matter for restarts:

- The start of Engineering is still slow (HAMCP-793, HAMCP-388). It accepts connections
  only after it has loaded its store, connected to Home Assistant and run the first
  recovery pass, which also checks its own restart. On a made-up house, loading the store
  and that pass together took about 20 seconds with ten interrupted changes, and 17 to 18
  seconds with none; the rest of the start was not measured there. The whole load, about
  14 seconds, holds the event loop once without a break. In the recovery pass the longest
  hold was 1.7 to 2.4 seconds, and 4.2 to 4.6 seconds with ten interrupted changes. The
  more plans and tasks are stored, the longer the load takes. Each installation finds its
  own figures in Engineering's log, in the four `startup_phase_timing` records.
- A lock whose plan is already gone cannot be released by an administrator
  (HAMCP-878).
- The replies do not show how a restart was proven. The result is in
  `get_execution_task`; `get_change_plan` still shows `operational.verification.status`
  as `not_run`, also after a good end.
- A read that comes in pages can stop with `invalid_cursor` and must then be started again
  (HAMCP-974). This is rare: about 1 in 245,000 pages on made-up data. It was found while
  this version was built, and 2.4.2-beta.26 has it too.

## Evidence

The Evidence tier runs once, on the final release head. The release pull request's
description states that head, its CI run and the Evidence result.

## Tool catalog

No tool, name, input or reply changed. The source catalog is 116 tools, all registered
by Engineering, as in 2.4.2-beta.26. The release pull request's description states what
CI observed.

## Deploy

The release pull request's description states publication. The outcome is recorded in
sections 3 and 4 of the [acceptance contract](V2_4_2_BETA27_ACCEPTANCE.md). A deployment
is the owner's separate decision; the contract has its steps.

## Rollback

The rollback target is 2.4.2-beta.26 (tag `v2.4.2-beta.26` on 4141908e, image
digest
`sha256:57132882c961eebdcb291ac5da3844302f8886793faaf9017ab06eb5cca0b01f`).

**The supported way back is 2.4.2-beta.26 only,** and only when all three are true:

- `governance.f3.downgrade_inventory` in the compact health says
  `status: drained`;
- its `native_addon_holds` is 0;
- no damaged or set-aside record exists.

Otherwise restore the whole add-on backup made before the update. Restore an
add-on backup only when more than 24 hours have passed since that backup finished.
If not, stop the add-on and wait before you restore. The add-on starts by itself
after a restore.

- **What a backup brings back.** The add-on as it was then: its version, its options
  and its stored plans, tasks, records and audit log. It does not undo a change in Home
  Assistant, and changes made after the backup are not in its history.
- **What going back to 2.4.2-beta.26 brings back.** The five faults above. The stored
  records are the same in both versions.
- **Older versions.** If you need 2.4.2-beta.25, go to 2.4.2-beta.26 first and follow
  the rollback section of its release notes. 2.4.2-beta.25 needs ha-mcp.

[`OBSERVABILITY.md`](../hass_mcp_engineering_beta/OBSERVABILITY.md), "Before a
downgrade", has the steps.
