# Engineering 2.4.2-beta.27 release notes

Engineering 2.4.2-beta.27 is the 2.21.1 build, a small correction release. It
builds on 2.4.2-beta.26 (the 2.21.0 build, HAMCP-896, #842). It corrects four
faults: three around restarts, and one about how soon Engineering sees a change
that it made itself. It adds no tool and removes none, and it changes no reply
and no stored format.

The release pull request's description states the Evidence result, release CI,
tool catalog and start-up times; a documentation pull request after the release
records the outcome. These notes claim no publication or deployment.

Acceptance: [`V2_4_2_BETA27_ACCEPTANCE.md`](V2_4_2_BETA27_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## In short

- **A restart no longer freezes Engineering (HAMCP-959).** Restarting an add-on,
  Engineering itself or Home Assistant made the server stand still while it read
  every stored change. With a long history that took many seconds, and a client
  could lose its connection in that time.
- **A restart that worked is no longer reported as unproven (HAMCP-960,
  HAMCP-961).** Two of the checks after a restart could fail although everything
  was in order.
- **The next answer knows the last change (HAMCP-962).** After a change made
  through Engineering, the next analysis and the next safety question about a
  helper read Home Assistant again. Before, they could use a picture that was up
  to ten minutes old.

## Before you upgrade

1. **Finish your changes first.** Let every governed change end, or let its plan
   expire, before you make the backup.
2. **Make a new backup of the whole Engineering add-on.** Apply no change from the
   start of that backup until the health check after the first start of this
   version. A backup made before a change was sent does not know about it. If
   you restore such a backup while the approval is still valid, the change is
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
  memory anyway. When nothing has changed on the disk, no file is read. Sending and
  checking a restart now cost the same with a long history as with a short one.
- **What stays.** `get_server_health` still does its full read. A store that is
  damaged or cannot be read is still reported as that, and no restart is then
  counted as proven.

### Fewer stored plans are no fault (HAMCP-960)

- **What went wrong.** Engineering removes old finished plans by itself, also while
  it starts. After a restart it compared the number of plans with the number from
  before. One plan fewer was enough to ask for a manual check, although the restart
  had worked.
- **What it does now.** The number is recorded, not compared. A healthy store is
  still required, and so is this restart's own plan with its task.

### An index that the restart itself dropped is no fault (HAMCP-961)

- **What went wrong.** The dependency index is Engineering's picture of what uses
  what in Home Assistant. When Home Assistant goes away, Engineering drops this
  index, and the next reader builds a new one. The check after a Home Assistant
  restart asked for a finished index, so without such a reader it could not
  succeed. With the option for building the index at the start switched off, it
  could never succeed.
- **What it does now.** The state of the index is recorded, not required.
- **What proves a restart.** Nothing of this has changed: for Engineering itself, a
  new process; for Home Assistant, that it was seen to be away and then wrote its
  own start entry. Version, build, tools, a valid configuration, a healthy store
  and a healthy audit log are required as before.

### The next answer knows the last change (HAMCP-962)

- **What went wrong.** `control_helper` asks before it changes a helper that a
  safety-critical automation reads. That question comes from the index, and most
  governed changes did not renew it. For up to ten minutes it could miss an
  automation that had just been created through Engineering, or a label that had
  just been set, and the helper was changed without the question. The analysis tools
  could leave out the same change.
- **What it does now.** After every governed change to a configuration, a helper's
  settings, an entity, a label, a scene or a dashboard, after its undo and after a
  governed reload, the index is dropped. That happens after the send and whatever
  the answer was, also after an error or an unclear answer.
- **A build that was already running** when the change was made does not count any
  more. A reader that comes after the change waits for a new one. The same holds
  after a lost connection to Home Assistant.
- **What it costs.** The first analysis after a change waits for a new index instead
  of answering at once with an old one, and it fails when the index cannot be built.
  The first `control_helper` after a change waits too. If that takes longer than 30
  seconds, it changes nothing and asks, with `reason: evidence_unavailable`; the
  build goes on, and the next call uses it. Without a change before it,
  `control_helper` is as fast as before. An answer with more than one page from
  `change_impact_analysis`, `configuration_integrity_analysis`,
  `entity_dependency_analysis`, or from `incident_correlation` or
  `handoff_generation` with the index included, can be refused when a change comes in
  between: with `stale_cursor` when the next page is asked for after the change, or,
  except for `entity_dependency_analysis`, with `analysis_unavailable` when the
  analysis was still running; ask again from the first page.

### CI support window

Unchanged: CI tests on Core 2026.12.3 as current and 2026.12.2 as rollback, and there
is no candidate. This decides only what CI tests, not which Core versions Engineering
accepts.

## Known limitations

### New or changed in this version

- **Damage from outside is seen later.** When a stored plan file is damaged in place
  by something else while Engineering runs, the old check after a restart would have
  found it. The new one finds it only once that plan is read, or at the next start.
  Engineering never writes into an existing file, and no restart touches the plan
  files. `get_server_health` still reads them all.
- **A finished plan that disappears does not stop a restart proof any more.** The old
  check compared only the number of plans, so it never said which one was missing.
- **Making a restart plan still reads the plans that are open** (HAMCP-887). With many
  open plans, Engineering can still stand still for some seconds while it makes one:
  5.7 to 7.6 seconds on a made-up house with 100 open plans. Finished plans and their
  tasks are not read any more.
- **A change made in Home Assistant itself is still seen late,** by up to ten minutes
  (HAMCP-963). Only changes made through Engineering renew the index at once. Where a
  tool offers `refresh_index`, `refresh_index: true` reads again at once.
- **A change with an unclear answer can be seen late too.** If Home Assistant carries it
  out only after the index was built again, it is missing for up to ten minutes.
- **A helper change made at the same moment as another change** may not see it, when its
  evidence was read while the other one was still being sent.
- **One failed write to the audit log** still refuses every Home Assistant restart until
  Engineering itself is restarted, or ends one that was already sent in a manual check
  (HAMCP-964).

### Unchanged since 2.4.2-beta.26

The [2.4.2-beta.26 notes](V2_4_2_BETA26_RELEASE_NOTES.md#known-limitations) describe
the limits of the parts that this release does not touch. They all still apply. Three
limits matter for restarts:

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

## Evidence

The Evidence tier runs once, on the final release head. The release pull request's
description states that head, its CI run and the Evidence result.

## Tool catalog

No tool, name, input or reply changed. The release pull request's description states
the CI-observed catalog.

## Deploy

The release pull request's description states publication. A documentation pull
request after the release records the outcome. A deployment is the owner's separate
decision; the acceptance contract has its steps.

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
- **What going back to 2.4.2-beta.26 brings back.** The four faults above. The stored
  records are the same in both versions.
- **Older versions.** If you need 2.4.2-beta.25, go to 2.4.2-beta.26 first and follow
  the rollback section of its release notes. 2.4.2-beta.25 needs ha-mcp.

[`OBSERVABILITY.md`](../hass_mcp_engineering_beta/OBSERVABILITY.md), "Before a
downgrade", has the steps.
