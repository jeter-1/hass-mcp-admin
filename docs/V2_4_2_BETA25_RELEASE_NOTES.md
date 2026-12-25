# Engineering 2.4.2-beta.25 release notes

**Status: released and accepted with notes (D166b, 2026-12-25).**
Engineering 2.4.2-beta.25 is the 2.20.0 build. It builds on 2.4.2-beta.24
(the 2.19.0 build, HAMCP-816, #793). Its items landed in the
`release/2.20.0` integration branch. Release pull request #821 merged it to
`main` as 5cbc80f9 on 2026-12-25. It is published as tag `v2.4.2-beta.25` (a
prerelease) and image
`sha256:db4a2b9ed1e64fe44ba81e477fd189c8ec083e306d01f8b9aae228958b10ae3f`.
The Home Assistant admin session observed it installed on Core 2026.12.2, and
Josh accepted it with notes (D166b); what was found after release is listed
under Known limitations.

The owner approved the 2.20.0 plan (D135b). It covers a reviewed binding for
Core 2026.12.3, oversized structured replies, recovery around Core restarts,
secret screening and audit records, plan, handoff and approval state, device
class handling, packages coverage, small follow-ups, test-only work, and the
design (design only) for enabling native add-on management. The shared
secret screening work moved to 2.21 (D141b) and is not in this build.

Acceptance: [`V2_4_2_BETA25_ACCEPTANCE.md`](V2_4_2_BETA25_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version was materialized on `release/2.20.0`, created from `main` at
b33a4a98 (HAMCP-866). The code items listed under Items landed there; the
last is #819 (e64ca171). The one design item (HAMCP-871) is finished and
changes nothing in this build. Release pull request #821 merged the branch
(head 5bccd71d, the merge of #820) to `main` as
5cbc80f9f23b69f0ef5c030bad16e6878cf4088c, with the same tree. The tag
`v2.4.2-beta.25` points at that commit.

## Before you upgrade

- **Recovery now continues approved work.** After a restart, the add-on
  finishes the remaining steps of an approved several-step plan, undo plans
  included. See [What changed](#recovery-of-governed-changes) for when it
  stops instead. The remaining steps cannot be cancelled and a restart does
  not stop them.
- **Old locks disappear.** Locks that 2.4.2-beta.24 stored for a backup,
  reload, add-on restart or Core restart that was sent and never confirmed
  are released on an early recovery pass once 24 hours have passed since the
  send. The task stays in manual review. A lock already released this way is
  gone; one not yet released stays held if you go back to beta.24.
- **Audit records change.** Most tools now record argument names instead of
  values. Records written before 2.20.0 keep the values they were written
  with until log rotation deletes them.
- **Outputs gain values.** Plan detail and inventory gain
  `dispatch_may_have_occurred` (`null` means unknown, not "nothing sent").
  `approval_effect.reason` can be `plan_status_<status>`. Compact health
  gains `downgrade_inventory`, `terminal_obligations_pending` and
  `undetermined_lock_count`; health also gains `audit_blocked_count` and
  `lock_store_unreadable_count`. Audit records gain `unknown_fields_present`
  and `identifiers_withheld`. A client that rejects an unknown value must
  accept the new ones.
- **Downgrading needs a check first.** See [Rollback](#rollback).

## Items

"Review on record" is the verdict of the independent review as it stands.
Where it is not a ready verdict, the note says what closed it. An
architect's check or ruling is made by a model of the author's family and is
not an independent review.

| Unit | Item | Pull request (how it merged) | Review on record |
| --- | --- | --- | --- |
| D0 | HAMCP-866, HAMCP-864: version declaration, beta.24 changelog correction | #799 (343cad8a) | agy round 1, READY_WITH_FOLLOW_UP |
| K1 | HAMCP-867: Core 2026.12.3 binding in CI | #800 (train #813) | agy round 2, BLOCKED; no open defect, the runs it asked for exist; closed by an architect ruling |
| M2c | HAMCP-785, HAMCP-835: test-only | #802 (train #806) | agy round 2, READY_WITH_FOLLOW_UP; later test-only fix checked by the architect |
| M2a | HAMCP-784: test-only | #803 (train #806) | agy round 2, READY_WITH_FOLLOW_UP |
| M2b | HAMCP-784, HAMCP-827: test-only | #804 (train #815) | agy round 2, BLOCKED; its open finding was closed by #803 and an architect ruling |
| | HAMCP-875: a start that removes old task records (D140b) | #805 (train #815) | agy round 2, READY |
| T4 | HAMCP-869: oversized structured replies | #807 (train #815) | agy round 2, CHANGES_REQUIRED; one more correction under an architect ruling, checked by the architect only |
| S2 | HAMCP-540, HAMCP-861: audit records | #808 (train #813) | Codex round 1, CHANGES_REQUIRED; corrections checked by the architect only (D144b) |
| M1 | HAMCP-831, HAMCP-832, HAMCP-837, HAMCP-850: runtime follow-ups | #809 (train #815) | agy round 2, READY |
| T2 | HAMCP-745, HAMCP-856, HAMCP-740, HAMCP-574, HAMCP-870: plan, handoff and approval state | #810 (train #816) | agy round 2, READY_WITH_FOLLOW_UP; a later commit checked by the architect only |
| T1 | HAMCP-854, HAMCP-862, HAMCP-852: packages coverage and counts | #811 (train #816) | agy round 2, READY_WITH_FOLLOW_UP; a later test commit checked by the architect only |
| T3 | HAMCP-849: device class readers | #812 (train #815) | agy round 1, READY_WITH_FOLLOW_UP |
| R1 | HAMCP-789, HAMCP-797: full records and stored intents | #814 (de117677) | agy and Codex rounds, CHANGES_REQUIRED; the last correction was checked by the architect, manual CI and Codex's R3 review (D151b) |
| R2 | HAMCP-797, HAMCP-846, HAMCP-848: recovery while Core restarts | #817 (d2e251d0) | agy round 2, READY_PENDING_EVIDENCE; the open check was CI. It merged at 05:25 CST on 2026-12-24, before manual CI run 51576122867 ended; that run passed at 06:03 CST on the PR head |
| R3 | HAMCP-797, HAMCP-789: ended tasks, held locks, downgrade inventory | #818 (a190a5e9) | Codex round 3, READY_PENDING_EVIDENCE; manual CI and a mutation check supplied the evidence (D154b) |
| R4 | HAMCP-732, HAMCP-757, HAMCP-436 (restart clause only): governed Core restart | #819 (e64ca171) | agy round 2, READY_PENDING_EVIDENCE; manual CI met the open checks. The restart on Core 2026.11.3 passed only on the merge commit, accepted by the owner (D156b) |
| N1 | HAMCP-868: these documents | #820 (5bccd71d) | agy round 2, READY_PENDING_EVIDENCE; the open check was CI. A later text-only commit is not covered by that verdict |

Not in 2.20, each with its own row:

- Enabling native add-on management (HAMCP-860, with HAMCP-853, HAMCP-857,
  HAMCP-858 and HAMCP-823) moved out of this release. Its design (A2,
  HAMCP-871) is finished: the architect accepted it, and it was then
  corrected after a Codex review asked for changes. Only the authors' model
  family has checked those corrections. It is not an approved contract, and
  nothing is switched on. The add-on surface is the one 2.4.2-beta.24
  shipped.
- The task store items HAMCP-777, HAMCP-829, HAMCP-830 and HAMCP-833 moved
  to the next release.
- The shared sanitizer unit S1 (HAMCP-779, HAMCP-761, HAMCP-859) moved to
  2.21 (D141b).
- HAMCP-793: the startup recovery sweep's time budget does not scale with the
  store. Recovery units only had to be no worse than beta.24 on one 450-plan
  test store. It stays open for 2.22.
- HAMCP-711 is planned for 2.23 (D134b).
- The config-flow schema reads (HAMCP-662) and the durable trace-watch
  design (HAMCP-808), which the 2.4.2-beta.24 notes moved to 2.20, are not in
  this build and stay open.
- HAMCP-436: add-on restart and descriptor drift are not covered; they wait
  for the native add-on build and the removal of ha-mcp. Its restart clause
  and clause (f) close only on a governed Core restart of the installed
  system.
- HAMCP-863: there are no tests that drifted plans which are not finished
  settle or are disclosed, and that new plans are unaffected. When the plan
  was approved, all 21 known drifted plans were finished and none was newer
  than 2026-11-19. This is revisited if an unfinished one is found.

## What changed

### Core 2026.12.3 (HAMCP-867)

- CI has a reviewed binding for Core 2026.12.3 as the support-window
  **candidate**. Current stays 2026.12.2 and rollback 2026.12.1. It is not
  owner-signed: the signed baseline stays 2026.11.3.
- A scheduled Core evidence run that skips everything because a release has
  no reviewed binding now says so in a warning.
- After release, the first scheduled run on `main` that tests 2026.12.3 is
  checked job by job. Details:
  [`evidence/hamcp867/README.md`](evidence/hamcp867/README.md).

### Oversized replies (HAMCP-869)

A reply over the size limit keeps what fits of its `data`, returns its
largest sections in part, and lists what was left out in
`response_completeness`. This includes full `get_server_health`.

### Recovery of governed changes

Operator detail is in
[`OBSERVABILITY.md`](../hass_mcp_engineering_beta/OBSERVABILITY.md).

After a restart (HAMCP-789, HAMCP-797):

- The add-on finishes the remaining steps of an approved several-step plan.
  Each step is checked again and sent once. If the target was changed or the
  plan has expired, it stops for manual review.
- The remaining steps cannot be cancelled, a restart does not stop them, and
  they can go out until the plan expires (2 hours by default, 24 at most).
- The exact undo of a five-item configuration transfer (HAMCP-135) is
  finished only if the add-on is back while the locks of the step before are
  still live, about two minutes. After that, or if the next step had already
  been claimed when the add-on stopped, it stops for manual review and its
  locks are released. Look at each item before trying again.
- If an add-on update that changes the policy version comes in the middle of
  such a plan, its next step is not sent and the change goes to manual
  review, and new governed changes are accepted again after the first
  recovery passes (HAMCP-888, under Known limitations, is the exception). A
  step still open for another reason ends 10 to 15 minutes after the plan
  expires; that is only a backstop, not the normal case. 2.20.0 does not
  change the policy version.
- If a change ends with "interrupted too often before it was sent" (code
  `pre_intent_event_bound`), create and approve a new plan. The old plan
  cannot be applied again.
- Lock rows that a stopped step or a change at that bound left without
  recording them are released only as a complete set of one owner, once their
  lease has ended. An incomplete or mixed set, or one whose proof fails, stays
  and is reported. The record says `unrecorded_lock_tokens_bound`, or
  `unrecorded_locks_of_another_claim` when another owner than the recorded one
  held the rows.
- Fixed: a change whose recovery record was full stayed open for ever.
- Fixed: a change that may have been sent could be reported as not sent.

While Home Assistant Core restarts (HAMCP-797, HAMCP-846, HAMCP-848):

- Recovery waits and then reads a sent change once, where such a change
  went to manual review without a read.
- Applying such a change again, or asking for a new check in the Ingress
  page, is refused with "try again later". Reload the page before retrying.
- With more than eight waiting typed-write tasks, every one is tried in turn.
- If `lock_store_unreadable_count` grows, the lock store must be repaired.
  A normal wait for a lease does not raise it.

Held locks (HAMCP-797, HAMCP-789):

- If a backup, a reload, an add-on restart or a Core restart was sent and
  never confirmed, its lock is released 24 hours after the send. The task
  stays in manual review.
- An undo, an add-on update, start, stop or options change, and every other
  hold stay until an administrator releases them.
- The four-action limit covers obligation files only. Expired locks are checked separately and may also be released in the same sweep, while time remains within the sweep's five-second budget.
- A decided release whose lock differs stays blocked, and an
  administrator's release refuses it. A start refuses holds that are partly
  gone or have two owners; the way back is restoring an add-on backup. A
  finished change whose record has no lock tokens cannot be released.
- A change that ended while the audit log refused its last entries now has
  them delivered later, also after restarts.
- New reason `terminal_parent_unverified`, release reason
  `unconfirmed_24h_release` and audit event
  `f3_conflict_hold_release_recorded`.

### Governed Core restart (HAMCP-732, HAMCP-757, HAMCP-436 restart clause)

- A governed Core restart ends as `succeeded_verified`. Right after the apply
  the task is `observing`; it verifies a few minutes after Core is back.
- While Core is away, a second apply or recheck of that restart is refused
  with `core_authority_recovering`. Wait and look at the task again. Never
  create a second restart plan for the same purpose.
- A restart that is not confirmed 30 minutes after the send goes to manual
  review and keeps its lock, which is released 24 hours after the send.
- Avoid restarting this add-on while a Core restart is waiting.
- HAMCP-436 stays open. This was tested without an ha-mcp provider, and the
  restart path is native.

### Audit records (HAMCP-540, HAMCP-861)

- Most tools record argument names, not values.
- Identifiers up to 256 characters are kept whole; they are no longer cut
  at 128. `resource_ids` includes `addon_slug`.
- New keys `unknown_fields_present` and `identifiers_withheld`. See
  [`AUDIT_LOG.md`](AUDIT_LOG.md).

### Plan, handoff and approval state (HAMCP-745, 856, 740, 574, 870)

- New field `dispatch_may_have_occurred`; `null` means unknown.
- `approval_effect.reason` can be `plan_status_<status>`.
- A handoff keeps the incident analysis's counts of warnings and limitations
  it left out, and adds what merging two sources cuts.
- Handoff summaries for plans end with whether a change was sent. Verified
  plans of the F3 and operational kinds appear as completed, and a plan that
  expired after a send is listed as outstanding.

### Reads and runtime (HAMCP-849, 852, 854, 862, 831, 832, 837, 850, 875)

- Package reads say when part of a package was not read. A packages
  directory named `packages` is loaded. "locations" counts distinct
  configuration paths.
- A padded device class is treated as its trimmed value. This closes a case
  where a padded class allowed a number write.
- A state row that is not an object no longer breaks the dependency snapshot.
- Documented, not changed by this release: integrity inventory rows are cut to
  the fields that are read before screening, so two unread keys that read
  alike do not withhold a row.
- A child refused for an execution task storage error reports
  `execution_task_storage_error` with check `preflight_exception`, instead of
  `unclassified_pre_dispatch_refusal` and `adapter_preflight`. Existing
  records read the new way too.
  `options_reads_abandoned` also counts a started options read cancelled from
  outside. The trace poller no longer loops without a pause on a repeating
  fault when its interval is 0 or less.
- Fixed: a start that removed old execution-task records could fail once with
  "Execution-task storage is unavailable." and succeed on the next start.

### Test only (HAMCP-784, 827, 785, 835)

Unit suites no longer assert elapsed wall-clock bounds in the converted
areas. The Evidence probe covers the YAML dependency collection, and a lane
startup check retries within a bound.

## Known limitations

Recovery and locks:

- Clear a manual-review hold before its plan is 90 days old. After that
  nobody can (HAMCP-878). Look for a held undo first if every governed change
  is refused with `lock_conflict`: a multi-step undo whose plan is gone keeps
  every key, `home_assistant:core` included. Until HAMCP-878 is fixed, a
  never-sent change whose lock stays undetermined can also block unrelated
  changes through a shared key.
- A finished add-on restart that still has its lock after its plan is gone,
  and is not waiting for the 24-hour release, is held for good. It blocks
  governed restarts of that one add-on, is counted in `permanent_holds`, and
  nobody can release it until HAMCP-878. If
  that add-on is ha-mcp itself, it blocks all governed add-on restarts.
- One corrupt task record stops every start (HAMCP-879), as can an unreadable
  plan record that still has a lock. The way back is restoring an add-on
  backup. Never delete a record.
- HAMCP-888: an exact undo cut off after its first step, before the next step
  was claimed, keeps the first step's locks if an update that changes the
  policy version comes in between. Every new governed change is then refused,
  health says "initializing" without a reason, and a restart does not help.
  The update from 2.19 to 2.20.0 does not reach it. HAMCP-888 must be fixed
  before any release that changes `POLICY_VERSION`,
  `APPROVAL_AUTHORITY_VERSION` or how a stored plan is judged.
- After a crash at the wrong moment, a finished change can show its PLAN as
  failed with nothing written. The task shows the true result. Check the task
  before trying again (HAMCP-883).
- If a recovery file was lost and restored from a backup, check the affected
  item in Home Assistant before changing it again (HAMCP-882). While a
  recovery file of an unfinished change is missing, no new governed change is
  accepted. The way back is restoring an add-on backup. Never delete a record.
- While a recovery file is damaged, other open changes wait as well. A change
  that waited past its own deadline may need a manual check once the file is
  back.
- A configuration change that may have been sent can show its plan as expired
  if it is still open after 2 hours. Check the item in Home Assistant before
  trying again.
- A crash in a very short window can leave a never-sent change holding its
  locks, with a readiness fault (HAMCP-880, 2.21).
- If only some of a stopped step's lock rows were recorded, the unknown row
  is not released; it stays blocked and health shows a fault. A lock whose
  owner cannot be proven, or that differs from its record, stays, is counted
  in `undetermined_lock_count`, and blocks a downgrade.
- While Core restarts, if very many sent changes wait (65 on the build host;
  fewer on a slower one), an open change that discovery does not reach within
  5 seconds waits until fewer changes wait or the window closes. This is a
  time limit, not a count. Nothing is lost and nothing is sent. Reading plans
  takes most of that time (HAMCP-890).
- The list of changes seen waiting is kept in memory and is now emptied only
  when the recovery cursor moves on or the add-on restarts. While the cursor
  stays in place it can grow slowly (HAMCP-890).
- Core's record of lost connections is in memory only. If this add-on itself
  restarts before the outage is stored, a Core restart that worked can end in
  manual review. A restart that is never confirmed reaches manual review up
  to 30 minutes later than before.
- After a crash an audit entry can appear twice.
- With several operations in one change, the whole change counts as sent from
  the first stored intent.
- A health readiness fault can show for about a second when a second recovery
  pass meets an ending undo, and clears by itself, as in beta.24.
- An administrator's release or a deep health call that overlaps a recovery
  pass that writes is refused or fails, and has to be repeated. After a
  refused release, reload the Ingress page.
- A forced "plan applied" state on a change that is still open could mark its
  task verified too early. Normal operation does not write that state
  (HAMCP-886).

Other:

- **Secrets split across lines and bare `ghp_` or `sk-` tokens can pass the
  shared screen.** This is planned for 2.21. In audit records, such a token
  sent as an identifier is recorded, and so is other printable text sent as
  `unique_id`.
- A root-level domain whose value is `!secret` is not marked as unread, so an
  entity it defines can be reported as not found (HAMCP-872, 2.21).
- Leave `ha_mcp_release_registry_enabled` off (the default). With it on, later
  calls in a session use the first request's record, and in a local test a
  call was still sent after Core authority was withdrawn (HAMCP-877).
- The health counters `dispatch_attempts`, `dispatch_successes` and
  `post_dispatch_failures` stay 0 for F3 operations (HAMCP-873).
- At very small reply limits (about 2,768 characters and below) a YAML read's
  `limitations` can be left out before its last value keys.
- Scene create and scene update do not trim a padded device class as other
  readers now do. They treat it as unresolved, so the change is protected.
- A handoff calls a plan in `verification_required` an unrecognized state
  (HAMCP-885).
- After a restart, restored version 2 plans can show stale receipt fields
  (HAMCP-889).
- Why one earlier plan never settled is not proven (HAMCP-884).
- Creating a plan gets slower with more open plans, as in beta.24
  (HAMCP-887).
- `list_automations`, `search_entities`, `list_devices`,
  `list_entity_registry` and `search_services` can, in an unlikely case where
  redaction markers lengthen a page a lot, skip rows behind `next_cursor`, as
  in beta.24 (HAMCP-876).

Found after release (installed acceptance, D166b):

- Full `get_server_health` can leave out
  `/data/governance/operational_administration` for size. It names the
  section but gives no way to read it (HAMCP-893, Low).
- `dashboard_integrity_analysis` refuses with `capacity_busy` while another
  dashboard analysis is running, or while two snapshots are still live. A
  snapshot lives for five minutes. The limits are by design, but the error
  does not say which one was met or when to retry (HAMCP-894, Low). Wait up
  to five minutes and try again.
- Standard Home Assistant cards are among the dashboard parts counted as
  unsupported, and the tools do not return the type of such a part. F005 stays
  open (HAMCP-895, proposed for 2.22).

## Evidence

Unit pull requests ran the Fast checks and CI. The release Evidence ran on
the final release head, 5bccd71d. On that head:

- integration review: agy, round 1, READY_PENDING_EVIDENCE, no Critical, High
  or Medium finding and three Low ones. Two were corrected in the
  description of #821; the third is HAMCP-892. Josh's answer to the open
  checks is recorded with his merge (D165b);
- Evidence tier: passed, all 20 steps, 22,794 tests run and 27 skipped
  (2026-12-25, 07:46 to 09:27 CST). It ran without `-ReuseCiRun`, because R1
  and R4 changed `ci/unit-test-shards.json` and R2 changed
  `.github/workflows/ci.yml`. It includes the loop-block probe: saving a new
  task on apply blocked for 784.1 ms. Starting the service on the 450-plan
  test store blocks the loop for 21,743 ms (2.19 build: 23,444 ms); that
  path has no time bound (HAMCP-793). Another job was active on the host for
  about 3.5 of the probe's 17 minutes;
- release pull request CI 51790374590: 22 of 22 jobs; Core evidence
  51790374524: 19 jobs passed and 3 main-only jobs skipped; Policy locks
  51790374509 and 51811634800 succeeded;
- full-tier `ci.yml` run 51791545330, started by Josh: 23 of 23 jobs,
  including real Core 2026.12.1, 2026.12.2 and 2026.12.3, each with one
  governed restart that ended verified with no locks left;
- startup comparison against beta.24: ready after both measured starts on
  each version, no startup-budget hit in them, mean open time +0.6% (evidence
  only). Another job was active during the beta.24 half;
- readiness sweep: 3 of 3.

Publication: publisher run 51821986903, attempt 1, succeeded. It published
annotated tag `v2.4.2-beta.25` (tag object b2d8e027) on 5cbc80f9, the GitHub
Release as a prerelease on 2026-12-25 at 12:01:56 CST, and the images
`ghcr.io/jeter-1/hass-mcp-engineering-beta:2.4.2-beta.25` and
`:sha-5cbc80f9f23b69f0ef5c030bad16e6878cf4088c` with the digest above.
Watchdog run 51826037463 succeeded (acceptance, section 3).

Installed acceptance: the Home Assistant admin session observed it installed
on Core 2026.12.2, and Josh accepted it with notes (D166b, 2026-12-25). Heavy
reads sent at the same time from two chats all answered, so HAMCP-580,
HAMCP-748 and HAMCP-749 are closed. F005 stays open. The governed Core restart
of HAMCP-436 was not run (acceptance, section 4).

## Tool catalog

The source catalog is 118 tools (115 registered by Engineering and 3
delegated reads), the same counts as beta.24. The definitions of the 115
Engineering tools (inputs, outputs, descriptions) are identical in the two
versions. The tests that pin the catalog passed in the full-tier CI run.

## Deploy

The Home Assistant admin session observed build 5cbc80f9 (2.4.2-beta.25)
installed on Core 2026.12.2 (acceptance, section 4). These notes do not record
the install time or method.

## Rollback

The rollback target is 2.4.2-beta.24 (tag `v2.4.2-beta.24` on 713e6c03,
image digest
`sha256:5d0772e6a367b8ce96e082e7b351327ceca7afd3f2de38a2bedc6a288b37f1ab`).
What a rollback requires:

- Before a downgrade to 2.4.2-beta.24, call `get_server_health` with
  `detail="compact"` and stop the add-on while
  `governance.f3.downgrade_inventory.status` is `drained`. An error, a
  missing inventory and `not_checked` all mean "not drained".
- Only 2.4.2-beta.24 was tested as the older version. It ignores the new
  files; whatever they still stand for at that moment (audit entries, or a
  lock to be held or released) is lost.
- A Core restart that is waiting at the moment of a downgrade can go to
  manual review.
