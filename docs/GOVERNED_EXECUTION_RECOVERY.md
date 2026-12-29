# Governed execution and bounded response recovery

This behavioral contract describes the local remediation of the RC5 canary
defects. It does not establish publication, deployment or household recovery.
Historical RC5 acceptance and incident receipts remain unchanged.

## Active execution and recovery

An active executor owns pre-dispatch approval consumption and progress.
Recovery defers projection when the executor reports an active ownership
collision. A reused, expired claim is distinct: genuine owner-loss recovery
continues to project progress and terminal outcomes.

Before any child in the sequence has durable dispatch intent, nonterminal
progress must not replace an approved plan with verification-required status.
Terminal outcomes still project normally. After intent, recovery remains
readback-only and cannot redispatch. Approval expiry, principal/hash/policy
binding, current-state and Core authority, and durable ownership checks remain
in force.

The deterministic regression pauses the real governed helper executor at its
Core reconciliation await, runs the real recovery sweep, then resumes the
owner. It requires the original approval to remain valid and exactly one
provider dispatch. Separate controls cover owner loss, cancellation, invalid
approvals, post-intent overlap, terminal parents and settled resources.

## Stored records that cannot be read at a start

A start that finds a damaged record ends in one of two ways. Either it sets that
one change aside and all other changes go on, or it opens in a restricted mode
in which every governed change is refused. Any other error at a start still
stops the start.

### One change is set aside

HAMCP-777. This happens when the stored plan or task of one change cannot be
used, and the records that are left prove the full set of locks that the change
needs. A record cannot be used when it is unreadable, holds another change's
record, exists only as a quarantine copy, or (a task) has a quarantine copy
beside it. A plan that holds a value that is now a known secret counts too.

- The change is never sent, continued or approved again. Reading its plan or
  task answers `change_plan_storage_error` or `execution_task_storage_error`.
  Its step records stay readable.
- Its locks stay reserved. Another change or a direct control that needs one of
  them is refused with a text that names the set-aside change. Everything else
  works.
- Audit entries that are still owed are delivered, and a release that was
  already decided is finished.
- Five operations give their locks back: an add-on restart, the restart of this
  add-on, a Home Assistant restart, a reload and a backup.
  - Sent and never confirmed: the change ends in manual review and its lock is
    released when the last of three times has passed: 24 hours after it was
    sent, the end of the time in which its result could still be observed, and
    the end of the step's last claim.
  - Ended with a known result, but stopped before its locks were released: they
    are released when all of them have expired. The result stays as it is.
  - Both happen only while the stored locks are exactly the ones that the step
    recorded. If one is missing or differs, all of them stay.
- The locks of every other unfinished change stay until the whole add-on backup
  is restored.
- `get_server_health` answers `degraded` and names the record. The plan list
  shows the plan as one failure row, with `partial: true`.
- The damaged file and its quarantine copies are not changed.

### A record is damaged while the server runs

HAMCP-937. This is a known limit: no approved change goes through until the
add-on is restarted once. Reads work, and health and the plan list name the
damaged change. After that one restart the change is set aside as described
above, and new changes work. In a rare case another unfinished change stops
partway: it shows the steps that are done and asks for a manual check.

A plan or task file with unreadable content moves to quarantine when it is
read. A direct read of such a plan answers `change_plan_not_found` until the
next start. A file that holds another change's record stays where it is.

A plan that the disk could not read is not taken for a damaged or a missing
one, and it is not moved. While it cannot be read, it is not on the approval
page.

While the disk cannot read a stored plan, health answers and names that plan. If
its change has not ended, new plans are usually refused. If its change has
started and has not ended, other approved changes are refused too, from the next
recovery check on (about every 30 seconds). Once the file can be read, both end
without a restart: usually after the next recovery check, at the latest after
about five minutes. Health names the plan as damaged until the next start.

In a rarer fault the disk cannot even look up the file. Then health gives no
answer, and the list of plans can fail too, until the disk works again.

### The restricted mode

HAMCP-879. Without that proof, for example when a step record, a step list or
the lock store is damaged, the server opens with governed changes off. This also
covers a file of those three that is not valid UTF-8 or is nested too deep.
Before HAMCP-878 such a file stopped the start. A direct control (fan, power,
helper value, device configuration) that cannot read its own records leads to
the same mode.

In this mode:

- Reads work, and `/ready` answers 200.
- Every governed change is refused with `change_plan_storage_error` or
  `execution_task_storage_error`: create, approve, apply, roll back and cancel.
  The approval pages answer 503 and show the same code.
- New writes of all four direct controls are refused too. Recovery of a direct
  command that was already sent continues, and `get_execution_task` still
  answers for it.
- Recovery of governed changes pauses. From the moment the mode opens, nothing
  governed is sent, released or written, and clean-up of old records does not
  run. Clean-up is the last step of a start that left governed changes on.
- What the start did before it met the damage stays done. It may have marked an
  interrupted plan as interrupted, released a hold whose release an
  administrator had already decided, and removed plan records from before the
  credential fix, so that no old secret stays on disk. None of this sends
  anything.
- The administrator's page that releases the hold of a direct control still
  works. The pages for governed holds answer 503. So does the page of a single
  stored record (`/records/<kind>/<id>`): nobody could look, so it does not say
  that the record does not exist.
- `set_automation_trace_watch` and `capture_automation_baseline` still work.
  They write only on the server. Notifications of a watched trace are not sent
  in this mode.

`get_server_health` reports governance as `unavailable` and F3 readiness as
`faulted` with the fault `governance_storage`. It gives the error code, up to
ten damaged records (kind and id) and the next step. The id is missing where
the file name does not tell it, for example for the lock store. A plan refused
because it holds a value that is now a known secret is not listed. The downgrade
answer is `not_checked`: do not treat it as `drained`.

The mode lasts until the add-on restarts. An error that has passed since the
start also leaves governed changes off until then.

### What to do in both cases

1. Restart the add-on once.
2. If the state stays, restore the add-on backup from before the damage. Restore
   the whole backup, not one file: the first start that meets a damaged plan or
   task file moves it into the `quarantine` folder, so one restored file does
   not bring back the earlier state.
3. Restore an add-on backup only when more than 24 hours have passed since that
   backup finished. If not, stop the add-on and wait before you restore. The
   add-on starts by itself after a restore.

Never delete a stored record or its quarantine copy. The lock of a set-aside
change stays closed, because nothing can prove that the change has ended. The
one exception is the release of the five operations, described above.

After the restore and the start, recovery goes on from the restored records.
Nothing that was sent is sent again. A change that was sent more than 24 hours
ago and was never confirmed ends in manual review, and its locks are released.

## A lock whose plan or task is gone

HAMCP-878. A finished step can still hold its lock when the plan or the task of
its change is no longer stored, for example after a backup without that record
was restored. Then no other action on the page can end the lock. The page
`/f3/<step>` in the add-on panel offers **Release this lock** when the stored
records prove that it is safe:

- The result of the change was verified before. Or the change was sent at least
  24 hours ago, and its operation is one of a fixed list that can never be an
  undo: a backup, a reload, an add-on restart, a Home Assistant restart, an
  on/off helper state or a dashboard save. In the second case the result stays
  unknown, and the page says so.
- The step has ended, and its lock is exactly the one that its record names.
- No other step of the same change is open or has a lock. If two steps of one
  change both hold a lock, neither can be released here.
- The change is not set aside, and every record that was read is readable.
- The missing plan or task is really gone. The server could list the folders
  where it can be, and no file there has its name. A link with that name counts
  as a file, also when it leads nowhere. A folder that is missing or cannot be
  listed proves nothing, so the release is refused.
- A plan or task that is still stored is the one that this step names, by its id
  and its hash. This is checked for every operation, also right after the click.
- A task that is still stored is the only one: its folder holds no second file
  for this plan or this task, and there is no quarantine copy of either. A task
  file that was put back by hand beside its quarantine copy is therefore
  refused. A plan with a quarantine copy beside it is accepted.
- A plan that is still stored has a file with its name in only one of the two
  plan folders. A link in the other folder is refused, also when it leads
  nowhere. These two checks also need folders that can be listed.
- A verified change outside that list that also holds the shared key
  `home_assistant:core` needs its plan to show that it is not an undo.

If the release is not offered, the page says why. Showing the page changes no
lock file or step record. As on other pages, a damaged plan or task file can move
to quarantine when it is read.

While both records are stored, the earlier actions of the page are used. The
earlier release first checks that both records are the ones that this step
names, and that no other file stands beside them, by the same two rules as
above. If not, it is refused before Home Assistant is asked. The other actions
of the page do not check this.

If the server cannot write or read the lock file after such a release was
decided, the answer is **Lock release not finished**: the decision is stored,
the lock may still protect its target, and the server tries again by itself. The
answer links to the page of this step, which shows it until its release is
finished. The list may not reach it.

The server asks Home Assistant nothing and changes nothing there. It first writes
the audit event `f3_hold_release_decided`, with the full lock rows and the proof.
Then it takes the lock out of the step record, then the lock itself. Without the
audit entry nothing is changed. If the record or the lock changed after the page
was shown, the release is refused; open the page again.

The answer says what is stored afterwards:

- **Lock released.** Done.
- **Lock release not confirmed.** The lock is gone, but the server could not
  confirm that this is saved. After a power failure it can come back. Look at
  the page again after the next restart.
- **Lock not released.** The lock still protects its target.
- **Lock result not known.** The lock file could not be read or is missing. Look
  at the page again after the next restart.

A stop in the middle never finishes the release by itself. When the lock is still
there after the restart, the page offers the release again.

The list shows at most 100 records and says when there are more. The hold of a
set-aside change, and one whose step record cannot be read, is shown with the
reason and without an action. The other records stay in the list. A damaged step
record without a hold still stops the whole list.

The page of a plan or task says "not found" only when the server could list the
folders where the record can be, and no file or link there has its name. Otherwise
it says that the record could not be read. A step whose file breaks while its
page is made is an error, not a missing record.

## A stop in the middle of a change

HAMCP-882, HAMCP-883, HAMCP-911. The process can stop at any point of a change
with one or more steps. The next start marks its plan as failed, because it
cannot yet know what happened. Recovery then reads the step records:

- A step that may have been sent is only read, never sent again.
- A step that was not sent goes out once if the approval was used before the
  stop and has not ended. Right before that the plan says `applying` again, so
  nothing is sent while the stored plan says failed. A plan that failed for any
  other reason sends nothing.
- The locks of the stopped process run out after two minutes. With the pause
  between two tries of recovery, the first step goes out within about three and
  a half minutes after the start. Then each pass sends one step, every 30
  seconds. An approval near its end can run out part way.
- If the approval ends, or a step is refused or fails, the rest is not sent. The
  plan then needs a manual review. Its steps say `applied_verified`, `failed` or
  `pending`, and the task lists the completed ones. The locks are given up when
  the outcome of every sent step is known.
- A verified step gives up its own locks before the next step of the same
  change starts. An undo is left to the normal recovery of locks.
- When every step was verified but the stop came before the plan was saved, the
  next start corrects the plan. It first writes the audit event
  `f3_plan_result_corrected`, then saves the plan as an uninterrupted change
  would have. It reads nothing from Home Assistant and sends nothing. While the
  audit log is off or refuses the entry, the plan stays as it is and a later
  start tries again. A plan whose records do not prove every step stays as it
  is. An undo of the corrected plan needs its own approval, as always.

**A step record that disappears.** If the record of a step is gone when its send
fails, the change may have been sent. Its locks stay, and new governed changes
are refused while the record is missing. When the record is back, the change
settles by itself, normally within an hour. The way back is an add-on backup
with that record in it. Restore an add-on backup only when more than 24 hours
have passed since that backup finished. If not, stop the add-on and wait before
you restore. The add-on starts by itself after a restore. Never delete a lock or
another stored record.

## Operational stop

The test helper was last observed ON in the failed RC5 receipt. Offline tests
cannot change or establish its current state. After separate review, release,
deployment and runtime verification, recovery needs current-state reconciliation,
a fresh exact OFF plan, authenticated panel approval, one apply, task inspection
and independent OFF readback. Do not reuse the failed restoration plan or its
approval. Dashboard canaries remain paused.

## Plan verification attribution

For F3-backed plans with a retained task, `get_change_plan` identifies
`execution_task.verification_summary` as its authoritative verification field.
It uses the same parent/child projection as `get_execution_task`, including
terminal zero-dispatch child normalization. A compact plan summary retains this
pointer and its target. Task state and verification remain distinct: created,
pending, failed, or manual-review evidence never becomes verified merely from
an attempt count or a plan's legacy status.

The stored legacy `operational.verification` record is preserved unchanged.
Taskless legacy operational plans continue to identify that record as their
verification authority. These read projections do not change persisted plans,
approvals, tasks, dispatch ownership, or provider behavior. Retrieve the task
and child details for reconciliation; repeated reads cannot authorize a retry.

## Oversized structured responses

Small responses retain their existing JSON representation. Larger responses
first use lossless compact JSON. If that still exceeds the configured bound,
a valid JSON projection retains request/outcome and reconciliation identities,
provider attribution and available dispatch/verification facts. It removes
optional subtrees without modifying the original action result. ASCII escaping
keeps the character limit an upper bound on UTF-8 output bytes as well.

The additive response_completeness object explicitly identifies truncation,
omissions and existing read-only retrieval operations. It does not change the
reported action outcome or grant approval. At small budgets, an explicitly
labelled primary_reconciliation_receipt exposes primary plan/task IDs and hashes
in the data or details object. It is not a complete plan disclosure.
The legacy truncation notice remains inside this JSON object so existing routing
metrics still count bounded output. It is never appended outside the JSON.
The smallest receipts may omit repeated outcome labels and detail-navigation
hints while retaining the exact identities and authoritative task outcome.

Both flat get_execution_task results and nested apply receipts preserve task
state, available attempt accounting, dispatch evidence and bounded verification
outcomes. Attempt counts do not independently prove dispatch. Missing and null
facts remain unknown; they do not become zero, false or verified.

Use get_execution_task for a retained task and get_change_plan with page_size=1
for a plan. Plan detail_sections lists the existing summary, obligation_evidence
and downstream_profiles selections. Follow their returned cursors/fragments
through completion before treating their disclosures as complete. A bounded
receipt is not a replacement for authenticated panel approval. Omitted arbitrary
provider payloads or task event histories are not promised to have a complete
retrieval mechanism. An inadequately small custom budget may prevent complete
detail retrieval; report that gap rather than treating a partial receipt as
complete. No new tool or persistence format is introduced.

Serialization runs after action outcome classification. An encoding problem
must not be mapped to an action failure after a persisted effect. Never repeat
a mutation to recover its response; reconcile the returned plan/task identities.

## Integrity finding coalescing

Identical findings coalesce before analysis caps, totals and pagination. Equality
includes every finding field and its evidence references. Distinct sources,
paths, warnings and excerpts remain visible. A reused dynamic evidence ID does
not overwrite different content; conflicting references receive deterministic
content-qualified IDs. Finding IDs retain their existing source/path meaning
and alone are not a sufficient equality test.

The existing unresolved_dynamic_reference_count and the summary's
unresolved_in_requested_scope_count still count raw references. finding_count
and reported_finding_count count visible coalesced findings. Coverage gaps,
manual-review requirements and cursor continuation semantics remain unchanged.

## Token persistence failure: source repair and operational acceptance

The source candidate separates lock capacity from generic evidence capacity and
adds terminal tokenless configuration-lock settlement. Exact proof and crash
ordering are described in [F3 runtime integration](F3_RUNTIME_INTEGRATION.md#terminal-tokenless-configuration-lock-settlement-source-candidate).
An unresolved ownership proof is surfaced as `ownership_proof_unavailable` with
manual intervention required; storage errors retain bounded retry reporting.
Neither diagnostic is permission to delete a lock file or replay a failed plan.

Before deployment, preserve current execution, declaration and lock evidence;
bind the reviewed artifact and its expected startup behavior; check retained state
against the recovery proof; and establish compatible storage recovery. More than
sixteen persisted tokens are incompatible with the old reader. Binary downgrade
or restoration of older execution records cannot be assumed safe. Publication,
deployment and any live recovery remain separate owner decisions.

After authorized deployment, verify the installed artifact and inspect current
backlog, retained and expired counts, failed-child dispatch count, exact token
binding/settlement and unrelated locks. Observe bounded successful reconciliation
cycles without new failures, while distinguishing historical error totals. The
original failed task must remain failed with zero dispatch and its original plan
non-executable. An affected household change requires fresh configuration reads,
a new exact plan and a new explicit approval. Source tests do not establish live
cleanup or lift any existing household hold.

Offline regression evidence uses synthetic providers and an exact beta.5 writer
fixture under `tests/fixtures/f3_lock_recovery/`, with source hashes and unedited
serialized bytes. No production records, live provider calls, forced cleanup,
restart or device canary are part of source validation.

Installed recovery acceptance must also distinguish lock settlement from audit
completion: a recovered child can have no retained locks while its binding audit
is still pending. Verify that bounded retry converges, that the effective binding
audit entry appears once, and that the failed outcome and zero dispatch persist.
Independent offline regressions cover concurrent conflict auditing, all release/
audit crash windows, and terminal-write plus cleanup/audit failures. These tests
do not establish the corresponding production observations.
