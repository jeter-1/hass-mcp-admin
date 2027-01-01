# Engineering 2.4.2-beta.26 release notes

**Status: released; not accepted by itself. Its acceptance is carried by
2.4.2-beta.27 (by the owner, 2027-01-01).**

Engineering 2.4.2-beta.26 is the 2.21.0 build. It builds on 2.4.2-beta.25
(the 2.20.0 build, HAMCP-866, #821). Its items have landed in the
`release/2.21.0` integration branch. The release pull request's description
states the Evidence result, release CI, tool catalog, start-up times, rollback
target and publication. It is published as tag `v2.4.2-beta.26` (a prerelease).
What happened on the installed system is in section 4 of the acceptance contract.

The owner approved the 2.21.0 plan (D171b). It covers the removal of every
use of the ha-mcp add-on, native add-on list, stats and restart, recovery
when a stored record is damaged, keeping a plan and its task while a lock needs
them, shared secret screening, and small read fixes and checks. No newer Core
was bound; the CI support window moved to Core 2026.12.3.

**One announced part is not in this release:** an administrator still cannot
release a lock whose plan is already gone. That is planned for 2.22.0; see
[Plans stay while a lock needs them](#plans-stay-while-a-lock-needs-them-unit-f2a-hamcp-880-hamcp-892-hamcp-878-in-part).

Acceptance: [`V2_4_2_BETA26_ACCEPTANCE.md`](V2_4_2_BETA26_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.21.0`, created from `main` at
a1ccce95 (unit D0, HAMCP-896). The items listed below landed there; the last
one with product code is #843 (eb460b0e). The code that could connect to ha-mcp is
deleted (unit H3), and so are the ha-mcp settings, checks and CI lanes (unit H4).

## Before you upgrade

1. **Finish your changes first.** Let every governed change end, or let its plan
   expire, before you make the backup.
2. **Make a backup of the whole Engineering add-on.** Apply no change from the
   start of that backup until the health check after the first start of this
   version. A backup made before a change was sent does not know about it. If
   you restore such a backup while the approval is still valid, the change is
   sent a second time.
3. **The rule for restoring.** Restore an add-on backup only when more than 24
   hours have passed since that backup finished. If not, stop the add-on and
   wait before you restore. The add-on starts by itself after a restore.
4. **Leave ha-mcp installed until the checks after the update are done.** This
   version does not need it, but going back to 2.4.2-beta.25 does. See
   [Uninstalling ha-mcp](#uninstalling-ha-mcp).
5. **Read [Rollback](#rollback).** Only 2.4.2-beta.25 is a supported way back.

After the update:

- **Start a new session in your AI client.** Two tools are gone, and an AI client
  that was connected during the update may have to connect again. With the
  old option `ha_mcp_release_registry_enabled` on, the server used to keep
  sessions; it no longer does, and the option is gone.
- **Open the Engineering panel again.** A panel page that was open during the
  update does not work any more.
- **More text is hidden.** Replies, logs and approval pages now hide secrets that
  earlier versions missed. A plan stored before the update can show a marker on
  its approval page.
- **Some old plans must be made again.** A stored plan can be refused as out of
  date, because its evidence held text that is now hidden, or because Engineering
  now finds more automations that a change can affect. A plan that was made with
  ha-mcp and not carried out is always refused (unit H3 below). Make a new plan.
- **Some undos are refused.** An undo of a change made before the update is
  refused when it would store text that looks like a secret. Make that change in
  Home Assistant itself.
- **`config_hash` can be missing.** For an automation, script or scene it is `null`
  whenever the reply hides text in it, and `config_hash_unavailable_reason` beside it
  is `redacted`. There is no value to compare then.
- **An automation baseline from before the update** can report a field as changed
  only because it is hidden now.
- **Some "reviewed" marks go stale once.** A "reviewed" mark goes stale once for a record that holds the name of an approval event which is hidden, because a configured secret is that name, with or without whitespace inside. The same holds for any other fixed word of a record that is a configured secret with whitespace inside. A record keeps its fingerprint, so its mark stays valid, when its complete fingerprinted inspection projection remains unchanged. That every event name is visible is not enough. Example: a configured value with whitespace inside that matches `configuration_change` hides `plan_family` and changes the fingerprint. Nothing is executed. Look at the record and set the mark again.
- **Some helper text is refused.** Text that looks like a redaction marker is no
  longer accepted.
- **Counters can jump.** The counts of sent changes were too low. They can go from 0
  to a real number.
- **How long a start takes.** The release pull request's description states the
  start-up times of this version against 2.4.2-beta.25, measured on a made-up house.
  A real house was not measured.

## Items

Each item is described under its unit, below this table. "Review on record" is the
verdict of the independent review as it stands. Where it is not a ready verdict, the
note says what was open. An architect's check is made by a model of the author's
family and is not an independent review. Every CI run named here ended in success.
GitHub runs it on its own test merge, which had the same files as the pull request's
last head, except for #828, whose head was older than the branch it was merged into.

| Unit | Item | Pull request (merge) | Review on record | CI run on its last head |
| --- | --- | --- | --- | --- |
| D0 | HAMCP-896: version declaration | #823 (de2e50fa) | agy round 1, READY_PENDING_EVIDENCE; the open checks were CI and the owner's decision on the version (D171b) | 51890854200 |
| A1 | HAMCP-860 (part), HAMCP-858, HAMCP-460: native add-on list and stats | #824 (89c7d07e) | agy round 2, READY_PENDING_EVIDENCE; the open checks were CI, Policy locks and the protected-file check, which ran at the author only | 51903165806 |
| F4 | HAMCP-881, HAMCP-886, HAMCP-888 (case 1), HAMCP-889: leftover steps | #827 (2e0b9877) | agy round 2, READY_PENDING_EVIDENCE; the open check was CI. A later merge of the release branch was checked by the architect only | 51944294691 |
| S1a | HAMCP-859 (part): generated ha-mcp path | #825 (8093d70a) | Codex round 2, READY_PENDING_EVIDENCE, on the same product code; then two agy mutation checks (D177b): CHANGES_REQUIRED for missing tests, and READY on the final head | 51951777069 |
| T1 | HAMCP-872, HAMCP-876, HAMCP-885, HAMCP-558, HAMCP-893, HAMCP-894: small read fixes | #826 (29cc31e3) | agy round 3 (the third approved in D177b), READY_PENDING_EVIDENCE; the open check was CI | 51970107296 |
| T2 | HAMCP-873, HAMCP-884, HAMCP-870 (part), HAMCP-891: small checks | #828 (f721aee8) | agy round 2, READY_PENDING_EVIDENCE. It was merged by mistake after round 1 (CHANGES_REQUIRED) and its corrections; the owner kept it (D197b), and round 2 read the merged commit. CI on that merged code came with #829 | 51919711861 |
| A2 | HAMCP-860 (part), HAMCP-857 (part), HAMCP-250, HAMCP-151, HAMCP-436 (part), HAMCP-900 (part): native add-on restart | #829 (a4afad18) | Codex round 2, READY_PENDING_EVIDENCE; then one agy test run (D191b), READY. A later merge of the release branch and one test correction were checked by the architect only | 51992071061 |
| F1a | HAMCP-879: a start with a damaged record | #830 (e4d66ee1) | agy round 2, READY_PENDING_EVIDENCE; the open checks were CI and one test module, which ran in CI | 52007866141 |
| - | HAMCP-910: automations that reach an entity by label, area or template | #831 (521b9e16) | agy round 2, READY_PENDING_EVIDENCE; the open check was CI. One later test row and a merge of the release branch were checked by the architect only | 52025100965 |
| H1 | HAMCP-731, HAMCP-675, HAMCP-897 (part): stop contacting ha-mcp | #832 (73e43388) | agy round 2, READY_PENDING_EVIDENCE; the open checks were CI, Policy locks and Core evidence | 52039176745 |
| F2a | HAMCP-878 (part), HAMCP-880, HAMCP-892: plans stay while a lock needs them | #833 (faa16345) | Codex round 3, READY_PENDING_EVIDENCE; then one agy test run (D191b), READY, on the final head, which adds one test file | 52079572246 |
| H2 | HAMCP-652 (part), HAMCP-877: delete the read gateway | #835 (95afa44d) | agy round 1, READY_PENDING_EVIDENCE; the open checks were CI, Policy locks, Core evidence and the protected-file check. A later merge of the release branch was checked by the architect only (D209b) | 52103431995 (attempt 2) |
| S1 | HAMCP-779, HAMCP-761, HAMCP-859: shared sanitizer | #834 (d0eca0ae) | Codex round 2, READY_PENDING_EVIDENCE; then agy rounds 1 and 2, CHANGES_REQUIRED, and round 3, READY_WITH_FOLLOW_UP (D191b, D208b, D212b). agy, not Codex, reviewed the last product change | 52184650062 |
| F3 | HAMCP-882, HAMCP-883, HAMCP-911, HAMCP-912: outcomes after a crash | #836 (359746cb) | agy round 3 (approved in D215b), READY | 52230931558 |
| H3 | HAMCP-652 (part), HAMCP-898, HAMCP-897 (rest), HAMCP-826, HAMCP-559, HAMCP-470: delete the transport and its providers | #837 (ab9ecc8a) | agy round 2, READY_PENDING_EVIDENCE; the open check was CI. A later merge of the release branch was checked by the architect only (D219b) | 52290308808 |
| H4 | HAMCP-652 (rest), HAMCP-465, HAMCP-467, HAMCP-468, HAMCP-899: delete policy, registry, options and CI lanes | #838 (583f531b) | agy round 2, READY_PENDING_EVIDENCE; the open checks were CI with its container lanes, and the author's Fast run | 52347411270 |
| F1b | HAMCP-777, HAMCP-829, HAMCP-830, HAMCP-833, HAMCP-913: other changes go on beside a damaged one | #839 (97594ae7) | Codex round 3, READY_PENDING_EVIDENCE, on the final product code; then agy mutation runs (D191b, D227b), three times CHANGES_REQUIRED for missing tests and last READY_PENDING_EVIDENCE. Two missing tests came with #840 | 52478033849 |
| F2b | HAMCP-878 (part), HAMCP-900 (part): damaged files at the start, the page of one record | #840 (9640eaf7) | agy round 1, READY_WITH_FOLLOW_UP, on the final, smaller version. Three Codex rounds on an earlier, larger version ended CHANGES_REQUIRED; the owner then moved the larger part to 2.22.0 (D231b) | 52630473625 |
| N1 | HAMCP-901: these documents | #841 (1ee71bf5) | agy round 2, READY_PENDING_EVIDENCE; the open checks were CI, the recalculation of the test timing file (repeated by a Claude session only) and the owner's decisions; the owner accepted them | 52666102565 |
| - | HAMCP-953: a stored file that holds another change than its name says is refused | #843 (eb460b0e) | Codex round 2, READY_PENDING_EVIDENCE; then one agy evidence run on the same head, READY_PENDING_EVIDENCE. One real-start test was red once there because its network port was taken, and green when run again alone; the owner accepted this | 52741963538 |

### Native add-on list and statistics (unit A1: HAMCP-860 part, HAMCP-858, HAMCP-460)

- **`ha_get_app` no longer uses ha-mcp.** Engineering asks Supervisor directly.
  The list also works while Home Assistant Core is down. `include_stats` adds
  CPU and memory use for at most 32 started add-ons on the page. The list is
  paged: 50 add-ons by default, `next_offset` gives the next page.
- **A larger permission.** The add-on's Supervisor role goes from
  `homeassistant` to `manager`. Supervisor has no smaller role for these reads.
  The role would also allow installing and removing add-ons, deleting backups
  and changing host settings; Engineering's own code has no way to do those,
  but Supervisor would not stop it. Home Assistant shows a lower security
  rating for the add-on because of this role.
- **Two add-ons hold that role for a time.** ha-mcp keeps its own `manager`
  role until you uninstall it.
- **Add-on options are not shown.** `include_options` is refused. It is planned
  for a later release.
- **Clearer failures.** When an add-on is not found, the reply names the
  provider that was asked, instead of always naming ha-mcp.

### Native add-on restart (unit A2: HAMCP-250, HAMCP-151; HAMCP-860, HAMCP-857, HAMCP-436 and HAMCP-900 in part)

- **Add-on restarts no longer use ha-mcp.** `create_addon_restart_plan` makes the
  same kind of plan as before, and you still approve it. Applying it now asks
  Supervisor directly, for any add-on and for Engineering itself. An ha-mcp
  address does not matter any more.
- **ha-mcp is an ordinary add-on here.** Engineering can restart it like any
  other. The result then says only that Supervisor confirmed the restart and that
  the add-on is running again.
- **Nothing else was switched on.** Engineering still cannot start, stop or
  update an add-on or change its options.
- **A wrong argument is refused.** The tool used to ignore an argument it does
  not know, so a request with `action: stop` made a plan to restart. Now it is
  refused and no plan is made.
- **Plans made before the update** through ha-mcp are refused; make a new one.
  See unit H3 below.

### No more calls to ha-mcp (unit H1: HAMCP-731, HAMCP-675, HAMCP-897 in part)

- **Engineering does its own work.** It no longer contacts ha-mcp when it starts,
  for its health or in any tool. All 116 tools are Engineering's own.
- **Two tools are gone.** Use `get_blueprint` instead of `ha_get_blueprint`, and
  `get_system_health` instead of `ha_get_system_health`. Start a new session in
  your AI client after the update so that it loads the new tool list.
- **Health says `retired`.** The three ha-mcp blocks in `get_server_health` hold
  only that word. It is not an error, and it does not matter whether an ha-mcp
  address was set before the update.
- **A faster start.** Engineering no longer waits up to 20 seconds for ha-mcp.

### The old read path is deleted (unit H2: HAMCP-652 in part, HAMCP-877)

- **Nothing to do for most people.** No tool changes its name, inputs or reply.
- **Each call stands alone.** With the option `ha_mcp_release_registry_enabled` on,
  later calls of a session used the first call's record and could pass an outdated
  Core check. That mode is gone, and unit H4 removes the option.

### The connection to ha-mcp is deleted (unit H3: HAMCP-652 in part, HAMCP-898, HAMCP-897 in part, HAMCP-826, HAMCP-559, HAMCP-470)

- **Engineering cannot reach ha-mcp any more.** The code that could connect to it is
  gone, also for old plans.
- **You can still read old plans.** Plans and tasks that an older version made with
  ha-mcp stay in the list and in the audit record. A finished one keeps its result.
- **They are not carried out any more.** Approving or applying one is refused and
  nothing is sent. The reply says `retryable: false`, because the same call can never
  succeed later. Make the plan again.
- **One that you applied but that was not sent** ends as not sent. The target is free
  then. Make the plan again.
- **One that was sent and has no result yet** goes to manual review when its time for a
  result has passed. Engineering neither sends it again nor reads the result. Look at
  the result in Home Assistant before you make a new plan. The target of a backup, a
  reload or a restart is free again 24 hours after the send; that of a dashboard as
  soon as the change is in manual review.
- **One name is corrected.** `list_capabilities`, in its section `beta_native`, names
  `core_dashboard` as the provider of `create_dashboard_update_plan`. It has saved that way since
  2.4.2-beta.20; only the label was old.

### The rest of ha-mcp (unit H4: HAMCP-652 in part, HAMCP-465, HAMCP-467, HAMCP-468, HAMCP-899)

- **Five add-on options are gone:** `upstream_dashboard_mcp_url`,
  `upstream_trust_registry_enabled`, `upstream_trust_registry_public_key`,
  `ha_mcp_release_registry_enabled` and `ha_mcp_release_registry_public_key`. You
  do not have to clear them first. A wrong ha-mcp address can no longer stop the
  start. [Uninstalling ha-mcp](#uninstalling-ha-mcp) says what happens to saved
  values.
- **The checks of ha-mcp versions are deleted:** the read policy, the ha-mcp release
  registry and the stored 9.2.0 contracts. An ha-mcp update no longer matters to
  Engineering. Home Assistant Core keeps its own signed registry.
- **CI no longer tests against ha-mcp.** The ha-mcp lanes and the two workflows that
  prepared ha-mcp registry entries are deleted.
- **An old tool name gets a clear answer.** A call to a read that once came from
  ha-mcp is refused, and the reply says to use a native tool that
  `list_capabilities` names.
- **`call_service` and `reload_domain` stay refused,** as before. `list_capabilities`
  now shows them without a provider (`provider: null`, `routing: "unavailable"`).

### Secrets are found in more shapes (units S1a and S1: HAMCP-859, HAMCP-779, HAMCP-761)

- **The generated ha-mcp path is hidden without a setting.** ha-mcp makes its own
  private path when you set none. Whoever knows it can use ha-mcp's access to
  Home Assistant. Engineering now recognizes it by its shape in replies, errors,
  its log and its approval pages.
- **A configured secret split by whitespace is found.** A line break or a space inside
  it no longer lets it through, when it has at least 8 other characters.
- **Tokens without a label are found.** This covers GitHub tokens and the known
  `sk-` forms.
- **Each rule reads the original text.** Before, one rule could change the text so
  that the next one missed a secret.
- **A new plan that would store such text is refused.** The reason is
  `plan_contains_prohibited_sensitive_data` or
  `plan_contains_text_like_a_redaction_marker`. It names the resource, never the
  text. An older plan for the same thing stays as it was.
- **Stored plans keep working.** An existing record is read, approved, applied and
  undone as before, apart from the cases under
  [Before you upgrade](#before-you-upgrade). Nothing on disk is rewritten.
- **Speed.** The limit for hiding text is 1.75 times the old time plus 5 ms. Measured on the development machine, before and
  after: a whole reply of 51 KB 3.0 and 4.4 ms, of 3 MB 197 and 281 ms.

### Reads that no longer say "all" or "none" too early (unit T1: HAMCP-872, HAMCP-876, HAMCP-885, HAMCP-558, HAMCP-893, HAMCP-894)

- **"Not sure" is said.** Where a configuration holds a reference to another file
  or a hidden value that cannot be read, the reply says that it is incomplete.
- **Fuller pages.** `search_entities`, `list_automations`, `list_devices`,
  `list_entity_registry` and `search_services` hide secrets before they fill a
  page, so a page no longer loses rows because hiding made it longer.
- **Handoffs name unfinished checks.** A change that is still
  `verification_required` is listed as outstanding.
- **`ha_search` counts all records on the page** in `count`.
- **A shortened health answer says whether the rest can be read.** If operation
  counters were left out, `response_completeness.retrieval` in `get_server_health` names
  the call for them. `retrieval_note` says that any other part has no separate read.
- **A busy dashboard analysis says when to try again.** With the reason `capacity_busy`,
  `dashboard_integrity_analysis` now gives `limit`, `retry_after_seconds` and
  `retry_guidance`. Other tools that answer `capacity_busy` do not have these fields.

### Counters and an old question (unit T2: HAMCP-873, HAMCP-884, HAMCP-870 in part, HAMCP-891)

- **Sent backups, reloads and restarts are counted.** `dispatch_attempts`,
  `dispatch_successes`, the failure counts and `backup_applies_attempted` left
  out the changes that newer versions carry out as tasks, so they read 0. `counter_sources.dispatch` says what a count covers. A change
  that was sent and got no answer counts as an attempt without a success.
- **The add-on update of 2026-10-31 was sent once.** Its first check failed, and an
  older recovery step then closed the task before the right one could look. That
  step was corrected before this release. This answer comes from the source and
  the recorded times. The old record stays as it is.

### Steps that were left open (unit F4: HAMCP-881, HAMCP-886, HAMCP-888 in part, HAMCP-889)

- **A change no longer ends as done while one of its steps is open**, even if its
  plan says applied. Nothing more is sent. The change waits until 10 minutes after
  the approval ends and then asks for a manual check. During that wait
  `execution_ready` is false and other new changes are refused. Afterwards its
  locks are free and the server is ready again.
- **After 24 hours an open step also ends in a manual check.** The plan can still
  say applied; health counts the task in `manual_review_count`.
- **An ended change no longer keeps locks for a step that never started.**
- **A plan that is put back after a restart** loses the marks "not run after restart"
  that the start itself had written.

### Damaged stored records (unit F1a: HAMCP-879)

- **The server starts anyway.** Before, one damaged stored record could stop the
  add-on from starting. Now it starts, and reads work. The rare exceptions are under
  [Recovery and stored records](#recovery-and-stored-records).
- **One damaged plan or task** usually blocks only its own change; see the next item.
  Governed changes and new direct control writes are all off only when the server
  cannot prove which locks the damaged change needs, for example when a list of steps
  (manifest), a step record or the lock store is damaged, or when a record folder
  cannot be listed. The rest of this item is about that state.
- **Health names the damage** (up to ten records) and the next step. When a folder
  cannot be listed, it says that records may be missing from its list.
- **What to do.** Restart the add-on once. If the state stays, restore the whole
  add-on backup from before the damage, not one file. The rule for restoring is
  under [Before you upgrade](#before-you-upgrade).
- **Never delete a stored record or its quarantine copy.** The server can then
  open as if nothing were missing.
- **While this state lasts,** old records are not cleaned up, and notifications of a
  watched automation trace are not sent. A storage error at the start that has
  already passed also leaves changes off until the next restart.
- **After a restore,** a change that was sent more than 24 hours ago and never
  confirmed ends in a manual check. Its locks are released and nothing is sent
  again.

### Other changes go on beside a damaged one (unit F1b: HAMCP-777, HAMCP-829, HAMCP-830, HAMCP-833, HAMCP-913)

- **Only the damaged change is set aside.** This happens at the start, when the plan
  or the task of one change cannot be used and the other records prove which locks it
  needs. The change is never sent, continued or approved again. Reading its plan or
  its task is refused. All other changes go on.
- **What counts as damaged:** a file that cannot be read, a file that holds the
  record of another change, and a record of which only a quarantine copy is left. (A
  copy of a plan that can be read again is put back first.) A task with a quarantine
  copy is not used either, even when its live file is good. An unfinished plan that
  holds the access secret or the Home Assistant token counts too.
- **Its locks stay reserved.** A new change or a direct control that needs one of them
  is refused. The refusal of a change names the damaged change and the way back.
- **When the locks end.** For a backup, a reload, an add-on restart and a Home Assistant
  restart they end 24 hours after the send, or later when the time to check the
  result or the claim of the step runs longer. When the result was already stored,
  they end within minutes. Both hold only while the stored locks are exactly the ones
  that the step recorded. For every other change, for every undo and for a step that
  was never sent, they stay until the backup is restored.
- **Health shows it.** `governance.status` is `degraded`, `damaged_records` names up to
  ten records, `damaged_record_count` counts them all, and
  `damaged_records_next_step` says what to do. The plan list shows a damaged plan as a
  failure and says `partial: true`. An old plan that no longer matches the approval
  policy is listed there too, with `policy_snapshot_mismatch`; it is not damaged.
- **The way back** is the whole add-on backup from before the damage. One file put back
  does not help. Never delete a stored record or its quarantine copy. The rule for
  restoring is under [Before you upgrade](#before-you-upgrade).
- **One bad file no longer fails the whole answer** of health or of the plan list
  (HAMCP-829, HAMCP-830).
- **A file that holds the record of another change** is refused and stays where it is
  (HAMCP-833). A damaged file never replaces an older quarantine copy.
- **An interrupted set-up of a change** is finished at the next change or the next
  start, before anything else is set up (HAMCP-913).
- **A record that is damaged while the server runs** has its own limit, which the owner
  accepted (D217b), under [Recovery and stored records](#recovery-and-stored-records).

### Plans stay while a lock needs them (unit F2a: HAMCP-880, HAMCP-892; HAMCP-878 in part)

- **A record stays while something needs it.** A plan and its task used to be removed
  after 90 days even if a lock, an unfinished step or an owed audit entry still
  needed them. Now they stay, so an administrator can still check and release such
  a change after 90 days.
- **A lock whose plan is already gone has no administrator release,** as in
  2.4.2-beta.25. The clean-up of this version makes no new cases, but it does not
  help an existing one. The way back is the whole add-on backup from before the loss,
  by the rule under [Before you upgrade](#before-you-upgrade).
- **What was announced and is not here.** The 2.4.2-beta.25 notes say of two cases
  that they last until HAMCP-878: a change that was never sent and whose lock stays
  undetermined, and a finished add-on restart that keeps its lock after its plan is
  gone. This version does not meet that; both can still be there. The pull request of
  the add-on restart (#829) announced that an administrator can release such a lock, and
  that of the set-aside changes (#839) announced an administrator page for them.
  Neither is in this version. Both are planned for 2.22.0 (owner decision D231b).
- **Never delete a stored record to get rid of a lock.**
- **A backup, reload or restart that stopped before it was sent** gives its lock
  back at the next recovery.
- **An owed audit entry is counted at once** in health.
- **A start can take longer** when a record older than 90 days exists, and so does
  every later start while one is kept. Measured on the development machine with the
  largest allowed store and the files in memory: 41, 42 and 43 ms before, 1,210,
  1,286 and 1,238 ms now. Two made-up stores were slower: 2.8 to 3.5 seconds and
  1.8 to 2.4 seconds, measured on an earlier version of this change, for this check
  alone. A slower disk was not measured.
- **If the server cannot tell what is still needed, it removes nothing** and logs
  `governance_retention_skipped`, at every start until that is repaired. Nothing
  is lost by that. Never delete the file.

### Damaged files at the start, and the page of one record (unit F2b: HAMCP-878 and HAMCP-900, each in part)

- **Two more kinds of damage no longer stop the start.** When a step record, a list of
  steps (manifest) or the lock file has a bad encoding (it is not valid UTF-8) or is
  nested too deep, the server now opens with governed changes off, as for other damage
  in these files. Before, it did not start. The locks stay, and nothing is written to
  Home Assistant. What to do is under
  [Damaged stored records](#damaged-stored-records-unit-f1a-hamcp-879).
- **The page of one stored record says when a lookup failed.** Before, it said that no
  such record exists, also when nobody could look. Now it says that the server could not
  look up the record and that it is not known whether it exists (503). With governed
  changes off it answers 503 too, like the other pages for governed changes.
- **One case is left (HAMCP-920);** it is under
  [Recovery and stored records](#recovery-and-stored-records).

### Changes with several steps after a restart (unit F3: HAMCP-882, HAMCP-883, HAMCP-911, HAMCP-912)

The rule that the owner approved (D201b), word for word: "After a restart, the change continues, and each step is sent at most once. It only continues while your approval is valid. If the approval runs out, or a step fails or is refused, the remaining steps are not sent. The plan then shows which steps were done and which weren't, and asks for a manual check."

The rule has exceptions in which the change does not continue. The main one is the
first limit below. The owner accepted it as a known limit of this release (D215b); a
fix has its own task for a later release. The others are a step whose send was recorded
but not carried out, and a change that 2.4.2-beta.25 had already ended as failed before
the update.

- **A change that was stopped part way goes on (HAMCP-911).** Before, it stopped
  without saying so. The first open step goes out within about three and a half
  minutes after the start, then one step every 30 seconds. On made-up data, the last of
  three steps went out four and a half minutes after the start at the latest. An
  approval near its end can run out part way.
- **This also holds for a change that is running during the update.** The exception: if
  2.4.2-beta.25 itself had already ended it as failed after its first step, it stays
  ended, and the remaining steps are not sent. Check it by hand.
- **A finished change whose plan said something else is corrected (HAMCP-883).** After a
  crash, a change could be done while its plan said "applying", "failed" or "expired".
  The next start corrects the plan. It first writes `f3_plan_result_corrected` to the
  audit log. Nothing is read from Home Assistant and nothing is sent. While the audit
  log is off, the plan stays as it is and a later start tries again.
- **Locks stay when the record of a step disappears while it is sent (HAMCP-882).**
  Before, they were released although nothing showed whether the change had reached
  Home Assistant. New governed changes are refused while the record is missing. The way
  back is an add-on backup with that record in it, by the rule for restoring under
  [Before you upgrade](#before-you-upgrade).
- **You see the real reason (HAMCP-912).** If the approval or the plan ends while a step
  is being prepared, the answer is `external_approval_expired` or `change_plan_expired`,
  not a storage error. `provider_dispatch_occurred` says whether an earlier step was
  sent.

Limits. HAMCP-934 and HAMCP-935 are also in 2.4.2-beta.25, and HAMCP-932 is older than
this unit.

- **A stop at one exact moment holds up all changes for a time (HAMCP-934).** The
  moment is when an approval is already recorded as used on the plan, but not yet on
  the task.
  - That change does not go on, and nothing is sent.
  - The server is not ready and refuses other approved changes, until just after the
    approval of the stuck change ends. A plan and its approval last 2 hours by
    default, 24 at most. Then the stuck change is recorded as failed, and the server is
    ready again.
  - **Way out:** cancel the stuck task (`cancel_execution_task`) and wait about five
    minutes. Another restart does not help.
    1. Find the task: call `list_execution_tasks` with the `plan_id` of the change
       that was being applied when the server stopped. Its state is `created` or
       `preflight`.
    2. Call `cancel_execution_task` with its `task_id`. The answer is
       `cancelled_pre_dispatch`. Nothing was sent, so there is nothing to undo. If a
       step was already sent, the tool refuses and cancels nothing.
    3. Wait about five minutes. The server is not ready right after the cancel: the
       stuck step waits up to 300 seconds between two looks.
    4. Apply the changes that were refused meanwhile again, each while its own approval
       is valid. They stay approved, but they are not sent later by themselves.
    5. If you still want the cancelled change, make a new plan and approve it. The old
       plan cannot be applied again.
  - Without a cancel, the refused changes also have to be applied again, once the server
    is ready.
- **A plan can wait for ever after a long stop (HAMCP-932).** If the add-on was off
  for more than a day after a change was sent, the task asks for a manual check, but
  the plan can keep saying `verification_required`, or `expired` once you open it after
  its expiry. Nothing more is sent, and no lock stays.
- **An old text can stay on a change that succeeded (HAMCP-935).** A change that
  2.4.2-beta.25 had started can end as applied and still show the old text that
  execution was not resumed.
- **A plan can miss the ending of its task (HAMCP-935).** When a task ends in manual
  review, its plan may not show that. Nothing more is sent, and the task shows the
  true state.
- **A step can be recorded as sent and never sent.** This needs a stop between the two.
  The server cannot tell, so it never sends that step again. A stop at the first step
  ends as `failed_post_dispatch`, at a later step as `manual_review_required`. The
  earlier steps show as done. Check the item in Home Assistant.
- **A refused step can hold up new changes.** The server can refuse them until just after
  the approval of that change ends. If the approval ended while the step was being
  prepared, it takes about ten minutes more.
- **`plan.rollback.status`** can say `unavailable_no_verified_dispatched_change` for a
  change that ended part way with one step done.

### Automations that a change can affect (HAMCP-910)

- **Changes to a label or an area now show the automations that use it.** Before, an
  automation that reaches an entity through a label, an area, a floor or a template
  was missed.
- **Some of these changes are now rated HIGH instead of LOW.** This happens only when
  the automation does something physical or safety-related.
- **"Possible" is said when it is not certain.** The plan lists these as possible
  consumers and gives the reason. `possible_consumer_count` counts them.

### CI support window (HAMCP-901)

CI now tests on Core 2026.12.3 as current and 2026.12.2 as rollback. There is no
candidate, and 2026.12.1 left the window. ha-mcp is no longer part of the window
(unit H4). This decides only what CI tests, not which Core versions Engineering
accepts. Core 2026.12.4 came out on 2026-12-28. It is not bound, and CI has not
tested this version with it.

## Known limitations

### Recovery and stored records

- **A stop in the middle of a change** has its own limits (HAMCP-934, HAMCP-932 and
  HAMCP-935), under
  [Changes with several steps after a restart](#changes-with-several-steps-after-a-restart-unit-f3-hamcp-882-hamcp-883-hamcp-911-hamcp-912).
- **A stored record that goes bad while the server runs (HAMCP-937).**
  There are two cases. The owner accepted the second one as a known limit of this
  release (D217b); a fix is considered for a later release.
  - **The disk cannot read the file.** While the disk cannot read a stored plan, health answers and names that plan. If its change has not ended, new plans are usually refused. If its change has started and has not ended, other approved changes are refused too, from the next recovery check on (about every 30 seconds). Once the file can be read, both end without a restart: usually after the next recovery check, at the latest after about five minutes. Health names the plan as damaged until the next start.

    In a rarer fault the disk cannot even look up the file. Then health gives no answer, and the list of plans can fail too, until the disk works again.

  - **The content of the file is damaged.** If a stored plan is damaged while the server runs, no further change is made until you restart the add-on once. Health names the plan. If this stays after the restart, restore the whole add-on backup from before the damage. In a rare case another unfinished change ends and asks for a manual check. 2.20.0 usually does not start again after such damage. If the file holds another plan's record, it may start, and it can then write into that other plan's record. (2.20.0 is 2.4.2-beta.25.)
  - **The rule for damaged content also holds for a damaged task record** of an older
    change that has no stored list of steps (manifest).
  - **Before you restore,** read the rule for restoring under
    [Before you upgrade](#before-you-upgrade).
- **A stopped change can get in the way of another one (HAMCP-940).** After a restart, a change that was stopped before its send can wait up to about five minutes for its next try. Another change applied in that time can end with lock_conflict; nothing of it was sent, and it needs a new plan.
- **A plan file that is gone without a trace blocks all changes (HAMCP-915).** This
  needs a stop between the result and the release of the lock, and then the loss of
  that one file. The way back is the whole add-on backup.
- **Locks stay when the file of a step is missing or damaged** (HAMCP-888, second
  case). The server cannot prove that the step never ran. Health says
  `storage_read`.
- **A lock whose plan is already gone cannot be released by an administrator**
  (HAMCP-878). Some of these locks end by themselves, for example that of a backup, a
  reload or a restart 24 hours after a send that was never confirmed. Every other one
  stays. The way back is the whole add-on backup from before the loss, by the rule under
  [Before you upgrade](#before-you-upgrade). The release of such a lock is planned for
  2.22.0. Never delete a stored record to get rid of a lock.
- **Some rare damage still stops the start, as in 2.4.2-beta.25:** the record of a direct
  control (fan, power, helper value, device configuration) with a bad encoding or nested
  too deep. A list of steps (manifest) that is valid JSON but not an object can stop the
  start. The way back is the whole add-on backup from before the damage, by the rule under
  [Before you upgrade](#before-you-upgrade).
- **A list of steps (manifest) that holds the list of another change counts as damaged**
  (HAMCP-956). After the next start governed changes and new direct control writes are
  all off, also when the change ended long ago. Stored governed plans, tasks and records
  cannot be shown, and their pages give an error. A finished or running direct control can
  still be looked up. Health, the audit log and reads of Home
  Assistant still work. A further restart does not help. Health says that governed
  changes are off, but its list of damaged records does not name this file. The same is
  true for a list of steps whose checksum is wrong. A limit of this check: an empty list
  of steps passes it. The way back is the whole add-on
  backup from before the damage, by the rule under
  [Before you upgrade](#before-you-upgrade).
- **Damaged files can still give an unhelpful answer (unit F2b):**
  - **The page of one stored record** can still say that no such record exists when the
    folder of the records cannot be listed (HAMCP-920).
  - **A press on the page of a held change (`/f3/<step>`)** whose step record or lock file
    is damaged or cannot be read gives a bare server error (500). It does not say what
    was done.
  - **The release page of a direct control** answers 409 instead of 400 when the lock file
    has a bad encoding.
  - **Checking an earlier configuration change again** (`reverify_configuration_task`)
    answers `concurrent_change` when the lock file has a bad encoding or is nested too
    deep. The word does not describe a damaged file; a better one is planned for 2.22.0.
- **Going back to 2.4.2-beta.25 with a damaged record is not supported.** That
  version does not start then, or it starts and can write into another plan's
  record. Restore the whole add-on backup, even if this version later shows no
  fault.
- **Three rare states** need the whole add-on backup from before the damage. Nothing
  is sent in any of them.
  - **A damaged task whose plan file is gone too.** While the server runs, health
    names the task. After the next start all governed changes and new direct control
    writes are off.
  - **A change with several steps that stopped after its approval and before its first
    step took a lock, and whose plan is then damaged.** After the next start all
    governed changes and new direct control writes are off.
  - **An approval that runs out while the task of its change is damaged.** The change
    stays set aside, and its locks stay reserved, also after restarts. A new change to
    the same target ends with `failed_pre_dispatch` and `lock_conflict`. Changes that
    need none of its locks work.
- **A set-aside change and a disk error together can stop all changes (HAMCP-943).**
  When a new change is refused because another one holds its lock, and a second
  reading of the lock file then fails, further changes are refused until the add-on is
  restarted.
- **Applying a finished change again when its task is damaged (HAMCP-939)** answers
  `internal_server_error` without a reason. Nothing is sent.
- **A Home Assistant restart can go ahead** beside the damaged plan of a finished change
  when the damage came while the server ran.
- **One page of the plan list can miss rows** when the server first meets a damaged plan
  on that page. The page says `partial: true`, and the next page has the rows.
- **A plan from before the credential fix of an older version (HAMCP-542)** is still
  removed at the start. A plan that is already damaged at the start is left where it
  is. Only a plan that becomes damaged during the start itself, and cannot be moved to
  quarantine, can be deleted in this step.
- **The list of finished changes has an end (HAMCP-919).** Finished lists of steps
  are never removed. At 1,024 the server refuses new governed changes.
- **An unfinished plan with the access secret or the Home Assistant token inside** is
  set aside at the start. When its locks cannot be proven, all governed changes stay
  off, and health may not name that plan, because its file can be read.

### Add-on, Home Assistant and Engineering restarts and reloads

- **Some add-ons cannot be restarted here:** a name of 200 characters or more, or a
  version that is missing or longer than 64 characters.
- **A restart that was sent and never confirmed** asks for a manual check. Its lock is
  released 24 hours after the send, also when the plan is gone.
- **The hold of a confirmed restart whose plan was gone first stays,** and an
  administrator cannot release it in this version. Then that one add-on cannot be
  restarted here, and `native_addon_holds` is not 0.
- **The replies do not show how a restart was proven.** After a restart or reload that
  Engineering has confirmed, `get_change_plan` still shows `operational.verification.status`
  as `not_run` and `restart_dispatch_confirmed` as false. The result is in
  `get_execution_task`: `state`, `verification_summary` and `f3_children`.
  `authoritative_verification_field` in `get_change_plan` names the right place too. A
  restart or reload that was not confirmed does not say which check was missing.

### Secrets

- **Still visible:**
  - a configured secret of fewer than 8 characters, when it arrives with whitespace
    inside;
  - a token that is not configured here, when it arrives with whitespace inside:
    all of it or a part can stay visible. This gap is also in 2.4.2-beta.25. New in
    this version: in a shortened text the end of such a token can show where
    2.4.2-beta.25 cut it off, while its front is now hidden. The owner accepted this
    limit for this version (D214b); a fix is considered for 2.22.0 (HAMCP-933);
  - an `sk-` value of an unknown form, or one directly after `-` or `_`, without a
    label;
  - a token whose own characters run into the text after it;
  - a secret in an encoding that the rules do not decode;
  - a value after a label such as `password=` in a live option of a select entity,
    on its approval page;
  - a piece of a secret that 2.4.2-beta.25 had already cut before storing it.
- **Hidden without need:** a harmless word that starts with `sk-` and goes on with 32
  or more letters and digits, and a mixed-case name of the same shape as the
  generated ha-mcp path.
- **Not recognized as the generated ha-mcp path:** a piece without its beginning, a
  short cut piece, the path in lower case, and a path directly followed by `-` or
  `_`. A path that you chose yourself is not recognized. Only a value under the old
  option name `upstream_dashboard_mcp_url` is still hidden.
- **`redaction_applied` can be false beside a marker** for that path. Two such paths
  used as names in one reply become one name.
- **Files on disk keep their text.** The audit file can also hold a lower-case copy of
  a secret in a target name; the audit tool hides it in its reply.
- **A text shortened twice in one pass can keep a token (HAMCP-931).** Nothing in this
  release does that.
- **The stored text of a failed configuration check is withheld whole** when it names a
  secret. The error that you see at once keeps the words around it.
- **A dashboard's `config_hash` covers the whole dashboard,** also when a part is hidden.
- **A very large plan blocks the server for some seconds,** as before.

### Reads and counters

- **Two lists can hold too few rows (HAMCP-907).** `list_change_plans` and
  `list_execution_tasks` lose rows when a configured secret is shorter than its
  marker and stands in the text many times.
- **A history reply can lose data to a short secret (HAMCP-938).** The history tools
  size their rows before a known secret is masked. A reply that holds a short known
  secret can then end up too long and get cut. Nothing leaks, and
  `response_completeness` names the cut, but the data itself can be missing. Measured
  in `get_history`; a second place in the code (`_fit_history`) was read, not run.
  The gap is older than this version.
- **Some reads can still say "complete" too early (HAMCP-908).** A name or
  `unique_id` that is given as a reference is reported as not found or unmatched. An
  `!include` that is itself a name under `homeassistant` hides packages.
- **`ha_search` searches the raw text of dashboards and helpers (HAMCP-909).** So it can find a
  record by text that the reply then hides.
- **`last_failure_category` and `last_operational_failure_category` stay empty** for
  most governed changes. `verification_failures` counts plans that ask for a
  manual check.

### Automations that a change can affect

- **An exclusion is not always seen (HAMCP-917).** When a call names the entity
  itself, or all entities, and excludes others by label or area, the plan does not
  show that exclusion.
- **Scripts, templates and dashboards are not searched** for such a target.
- **A new or cleared gap makes an approval go stale.** Make a new plan.
- **An entity without a registry entry** can show an automation that is not affected.

### Unchanged since 2.4.2-beta.25

The [2.4.2-beta.25 notes](V2_4_2_BETA25_RELEASE_NOTES.md) describe these. They still
apply: HAMCP-793, HAMCP-887, HAMCP-890 and HAMCP-895. The recount of HAMCP-863 is due
after 2026-12-29. Also unchanged: an audit entry can appear twice; a change can
show as expired after two hours; and a release or a full health check that falls
into a recovery run is refused, so repeat it.

## Uninstalling ha-mcp

**This version does not need ha-mcp. Going back to 2.4.2-beta.25 does:** that
version uses it for add-on restarts, for the add-on list and for some reads. So
uninstall ha-mcp only when the checks below have passed and you do not expect to go
back. The acceptance contract has the checks.

1. **Update first.** Follow [Before you upgrade](#before-you-upgrade). ha-mcp stays
   installed at 9.2.0.
2. **Test with ha-mcp still installed.** Do the reads, then the reload, the add-on
   restart and the Home Assistant restart of the acceptance contract.
3. **Stop ha-mcp and repeat the reads.** Nothing may change.
4. **Uninstall.** First the ha-mcp add-on, then its integration `ha_mcp_tools`, which
   needs a Home Assistant restart. Then remove the ha-mcp connector from your AI
   client, and any dashboard card that shows ha-mcp's own entities.

- **Do not remove the separate add-on "Webhook Proxy for HA MCP"** when it carries
  Engineering's remote connection. It does so when its option `mcp_server_url` is
  set and points at Engineering. If that option is empty, the proxy looks for a
  running ha-mcp add-on and stops working without one. The option holds a secret
  path: never paste it anywhere.
- **The way back.** Before step 4, restore the Engineering backup. After step 4 you
  must also install ha-mcp again.
- **If a restart through Engineering fails,** you can still restart add-ons in Home
  Assistant itself.
- **Saved ha-mcp options.** This is read in the source of Supervisor 2026.12.4 and was
  not tried. After the update Supervisor leaves the five old options out of what it
  gives the add-on, and its log warns with the name of the option, not its value. The
  update and the start go on. The old values stay stored in Supervisor until you save
  the add-on's options the next time; then they are gone.
  - If you go back to 2.4.2-beta.25 before such a save, it finds the old values again.
    After a save it starts with its defaults and does not know your ha-mcp address.
    Restore the add-on backup, or enter the address again.
  - The old ha-mcp address holds a secret path. When you are sure that you will not go
    back, save the options once to clear it.
- **An ha-mcp address with a path that you chose yourself is no longer hidden**
  after the update, because Engineering does not know it any more. Only under the old
  option name `upstream_dashboard_mcp_url` is it still hidden. A generated path is
  still recognized by its shape.
- An ha-mcp add-on whose name does not contain ha_mcp is no longer recognized. Its log
  can then be read, like that of any other add-on, and a custom ha-mcp path in it is not
  hidden. Engineering does not show or change add-on settings in this release.

## Evidence

The Evidence tier runs once, on the final release head; the release pull request's
description states that head, its CI run and the Evidence result. Unit pull requests
ran the Fast checks and CI. #838 changed `.github/workflows/ci.yml` and this build
changes `ci/unit-test-shards.json`, so Evidence cannot reuse the unit test results of
the release pull request's own CI run. It runs without `-ReuseCiRun`.

## Tool catalog

The release pull request's description states the CI-observed catalog.

## Deploy

The release pull request's description states publication. The outcome is recorded in
sections 3 and 4 of the [acceptance contract](V2_4_2_BETA26_ACCEPTANCE.md). A deployment
is the owner's separate decision; the contract has its steps.

## Rollback

The rollback target is 2.4.2-beta.25 (tag `v2.4.2-beta.25` on 5cbc80f9, image
digest
`sha256:db4a2b9ed1e64fe44ba81e477fd189c8ec083e306d01f8b9aae228958b10ae3f`).

The release pull request's description states whether rolling back is safe.

**The supported way back is 2.4.2-beta.25 only** (owner decision D190b), and only
when all three are true:

- `governance.f3.downgrade_inventory` in the compact health says
  `status: drained`;
- its `native_addon_holds` is 0;
- no damaged or set-aside record exists.

Otherwise restore the whole add-on backup made before the update. Restore an
add-on backup only when more than 24 hours have passed since that backup finished.
If not, stop the add-on and wait before you restore. The add-on starts by itself
after a restore.

2.4.2-beta.25 needs ha-mcp again: for add-on restarts, the add-on list and some reads. See [Uninstalling ha-mcp](#uninstalling-ha-mcp) for its saved options. If you need 2.4.2-beta.24, go to 2.4.2-beta.25 first.
[`OBSERVABILITY.md`](../hass_mcp_engineering_beta/OBSERVABILITY.md), "Before a
downgrade", has the steps and what an older version does with a restart that was
planned here.

A set-aside record is the plan or the task of a change that the server no longer uses
because it is damaged; see
[Other changes go on beside a damaged one](#other-changes-go-on-beside-a-damaged-one-unit-f1b-hamcp-777-hamcp-829-hamcp-830-hamcp-833-hamcp-913).
Health names it in `governance.damaged_records`, and `status` in
`downgrade_inventory` then stays `pending`, also when its change finished long ago.
After a start with governed changes off it is `not_checked`. If a damaged record was
found at any time, or if you are not sure, use the backup.
