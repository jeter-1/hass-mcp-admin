# Engineering 2.4.2-beta.19 acceptance

**Status: released.** This contract covers the 2.15.0 build, released as
2.4.2-beta.19. It follows 2.4.2-beta.18 (the 2.14.0 build, HAMCP-590, #627).
Its content landed through item pull requests #629-#651 into the
`release/2.15.0` integration branch, and release pull request #652 carried
it to `main`. Sections 1 to 4 are recorded below. Josh deployed it and
accepted the installed release on 2026-12-06 (section 4).

See also the release notes:
[`V2_4_2_BETA19_RELEASE_NOTES.md`](V2_4_2_BETA19_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.19`, following 2.4.2-beta.18. On
2026-12-05 Josh answered the 2.15.0 decision sheet "All as recommended"; its
item A1 names this version declaration, so the value is authorized on the
2.15.0 release path only. "2.15.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.18 (#627),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.19 is materialized once on `release/2.15.0`, created from `main`
at 9ef2a6b5, and item pull requests carry no version change of their own.

The release is materialized in all three version authorities, with no staged
declaration left. It was published on 2026-12-06 (section 3), then
deployed and accepted the same day (section 4).

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages. It did not lift the hold on Core
2026.12.0, ha-mcp 9.4.0 or the ha_mcp_tools component. After acceptance,
Josh updated Core alone to 2026.12.0 for the HAMCP-156 check (section 4);
ha-mcp 9.4.0 and ha_mcp_tools stay held.

## Items

Each item was reviewed in its own pull request into `release/2.15.0`.
Section 1 binds each pull request's evidence. Outside this build: the work
the release notes list under "Not in this build".

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-603 | Capability-based Core compatibility (reads and readback-verified writes) | landed: PR1 #636, PR3 #644, PR4 #643, PR5 #649; PR2a and PR2b dropped (D12, D11) |
| HAMCP-609, 487 | Dependency analysis bounds; over-bound location context | landed (#642) |
| HAMCP-610 | Trace watch expiry notice | landed (#640) |
| HAMCP-611, 504 | 5-run retention disclosure and watch hint | landed (#646) |
| HAMCP-612 | Apply verifier depth and single/list forms, exact readback | landed (#639) |
| HAMCP-579 | Integrity coverage gap stated; service checks | landed (#648, #650) |
| HAMCP-607 | Dependency exit values over 512 bytes digested | landed (#638) |
| HAMCP-614 | Core's reason on `render_template` and automation/script write rejections | landed (#645) |
| HAMCP-600 | Native assistant exposure list | landed (#634) |
| HAMCP-599 | Native personal-data reads | landed (#641) |
| HAMCP-584, 598 | Blueprint refusal narrowed; search tie | landed (#633, #635) |
| HAMCP-615 | Audit export with a checksum | landed (#637) |
| HAMCP-602 | Non-authoritative session label | landed (#631) |
| HAMCP-605 | Startup refusal of an all-digit access secret (the sanitizer class fix is not in this build) | landed (#630) |
| HAMCP-597 | Dashboard tile `toggle` feature warning (gap 2) | landed (#632) |
| HAMCP-626 | `list_change_plans` page building bounded | landed (#647) |

Owner-accepted behavior change, landed with HAMCP-609/487 (#642): rolling back or
resuming a governed plan prepared before the upgrade whose target has a
configuration path longer than about 109 bytes is refused with
`EXECUTION_TASK_STORAGE_ERROR` (fail closed). Josh accepted this on
2026-12-05 ("1. 642 3 2. 626 a"). The historical-rollback tests expect that
refusal; it is not a failure of this contract.

Owner-accepted behavior, landed with HAMCP-603 PR1 (#636): Josh decided on
2026-12-06 "Pins c". On a Core that is not listed and not held, with a fresh
signed registry, integration reload, add-on restart and Home Assistant
restart are admitted on capability checks; each still needs an approved
plan. Backup stops only because ha-mcp 9.2.0 holds it. Notify has no Core
version pin, and never had one. A held or revoked Core gets no admission.
For 2.15 this replaces the decision sheet's O5 (notify, backup creation, reload, add-on restart
and Home Assistant restart keeping an exact-version pin). HAMCP-630 (2.16.0) decides whether these operations need
a Core version pin at all, and how. A test that admits them on such a Core
is evidence of this decision, not a failure of this contract.

## 1. Source and offline acceptance

- **Version.** `2.4.2-beta.19` is materialized in all three version
  authorities. `scripts/codex-context.py` on the notes head reports this
  contract and the beta.19 notes as the active documents, with
  `resolution_status` `exact`, and no staged declaration.
- **Base.** `release/2.15.0` was created from `main` at 9ef2a6b5
  (2.4.2-beta.18). Its tip after the last item is c8ad615a.

### Item pull requests

Each item pull request merged into `release/2.15.0` with its own `validate`
run green on the merged head, under the `release/*` base exception in
`AGENTS.md` (Fast checks and CI; no per-item Evidence). "Reviewed head" is the
head the last independent review read. Commits after it are listed with who
checked them; "architect, self-family" means the HA Architect, a Claude
session, checked them under the small-follow-up rule. That is a
self-family check, not independent review.

| PR | Item | Merged head | Merge commit | `validate` run | Reviewer | Last round, reviewed head | After the review |
| --- | --- | --- | --- | --- | --- | --- | --- |
| #629 | HAMCP-608 version | 7b645d5b | 48ebdd06 | 47557236743 | Cursor, grok-4.7-xhigh-fast | r2 READY, 7b645d5b | none |
| #630 | HAMCP-605 | dcb052bb | 6468eb41 | 47560304555 | Cursor, grok-4.7-xhigh-fast | r1 READY, b5acb692 | release-tip merge only |
| #631 | HAMCP-602 | c185682d | 71c1593e | 47561845369 | Cursor, grok-4.7-xhigh-fast | r2 READY, c185682d | none |
| #632 | HAMCP-597 | 7a3269e2 | cf2b50d3 | 47571019663 | Cursor, grok-4.7-xhigh-fast | r2 READY, 79ceff37 | release-tip merge only |
| #633 | HAMCP-584 | 842ccebd | ddb2f5f2 | 47605170339 | Cursor, grok-4.7-xhigh-fast | r3 READY_WITH_FOLLOW_UP, 272b5bd5 (third round by D16) | 272b5bd5..842ccebd, architect, self-family |
| #634 | HAMCP-600 | c931163e | c7133f0a | 47646248276 | Cursor, grok-4.7-xhigh-fast | r2 READY, ca33cc35 | release-tip merge, architect, self-family |
| #635 | HAMCP-598 | f09a3bca | 64a9aff2 | 47583099157 | Codex, gpt-6-astra, high | r3 CHANGES_REQUIRED, b6b13b45 | owner-accepted exception D20; test-only ec6a5f4d and CI fix f09a3bca, architect, self-family |
| #636 | HAMCP-603 PR1 | 2b00bdfa | 8cd8be10 | 47580323615 | Codex, gpt-6-astra, high | r2 BLOCKED (R2-E1 only), 2b00bdfa | owner-accepted exception D23 (a) |
| #637 | HAMCP-615 | a0cb4ba3 | cef5b857 | 47572384063 | Cursor, grok-4.7-xhigh-fast | r2 READY_WITH_FOLLOW_UP, a0cb4ba3 | none |
| #638 | HAMCP-607 | bbe705e4 | cffcafd2 | 47572257445 | Cursor, grok-4.7-xhigh-fast | r1 READY, bbe705e4 | none |
| #639 | HAMCP-612 | 37879758 | 716ab72d | 47583133223 | Cursor, grok-4.7-xhigh-fast | r2 READY, 819fd553 | CI fix 37879758, architect, self-family |
| #640 | HAMCP-610 | bee4504c | ad6762cf | 47585881887 | Cursor, grok-4.7-xhigh-fast | r2 READY_WITH_FOLLOW_UP, d5e0e508 | R2-1 docs fix bee4504c, architect, self-family |
| #641 | HAMCP-599 | c4cc43af | ab704989 | 47582351328 | Codex, gpt-6-astra, high | r2 CHANGES_REQUIRED (R641-02), de98f7c9 | correction c4cc43af, architect, self-family (D21) |
| #642 | HAMCP-609, HAMCP-487 | 9f32f264 | a718d02d | 47609317307 | Cursor, grok-4.7-xhigh-fast | r2 READY, 734378c4 | D24 test-only rollback updates 3ea8b157..9f32f264, architect, self-family |
| #643 | HAMCP-603 PR4 | 6fec22ad | ad1f08a9 | 47608155885 | Cursor, grok-4.7-xhigh-fast | r2 CHANGES_REQUIRED (R2-01), 8b5fd4fd | fix and the D23 `errors.py` entry, 8b5fd4fd..6fec22ad, architect, self-family |
| #644 | HAMCP-603 PR3 | 62616a99 | 3a9f56fc | 47585108016 | Cursor, grok-4.7-xhigh-fast | r1 READY_WITH_FOLLOW_UP, 48f171da | docs commit 62616a99, architect, self-family |
| #645 | HAMCP-614 | d90c3500 | ebc283ca | 47598280899 | Cursor, grok-4.7-xhigh-fast | r2 CHANGES_REQUIRED (R2-CARRIED, R2-SITE), 36be1b38 | corrections d90c3500, architect, self-family; D25 (a) |
| #646 | HAMCP-611, HAMCP-504 | 84462c4f | 4b320d7d | 47645987452 | Cursor, grok-4.7-xhigh-fast | r2 READY_WITH_FOLLOW_UP, 6733f3fb | 6733f3fb..84462c4f, architect, self-family |
| #647 | HAMCP-626 | 3e7d2908 | 79574858 | 47599246865 | Cursor, grok-4.7-xhigh-fast | r1 READY_WITH_FOLLOW_UP, 3e7d2908 | none |
| #648 | HAMCP-579 (limitation) | 4ae9797f | e4a50682 | 47609881941 | Cursor, grok-4.7-xhigh-fast | r1 READY, 4ae9797f | none |
| #649 | HAMCP-603 PR5 | 30529cac | c8ad615a | 47654429234 | Cursor, grok-4.7-xhigh-fast | r2 READY_WITH_FOLLOW_UP, 070cf206 | 070cf206..30529cac, architect, self-family |
| #650 | HAMCP-579 (service checks) | 8cc7867a | 603c927a | 47652644877 | Cursor, grok-4.7-xhigh-fast | r2 READY, 8cc7867a | none |

Review records are kept outside the repository, at
`~/handoffs/architect/reviews/<reviewer>-hass-mcp-admin-<PR>-r<N>.md`. Each item
pull request body states its tests, its refusal and negative-reachability
cases, what was not checked, and a security section where it changed a
provider, write, public-schema or persistence surface.

### Owner-accepted exceptions

Josh's words are quoted exactly from the 2.15.0 decision record.
- **D20, #635 (HAMCP-598).** Josh, 2026-12-05, "R4 a r5 a". #635 merged
  although its third Codex round ended CHANGES_REQUIRED. R4: an inline
  literal secret that is neither a configured known secret nor
  pattern-matched stays searchable (HAMCP-624, 2.16). R5: `body_id_withheld`
  counts a repeated withheld key once.
- **D23, #636 (HAMCP-603 PR1).** Josh, 2026-12-05, "1. What your of pre
  upgrade changes 2.  A 3. Yes 4.  Done". Codex round 2 blocked only on R2-E1,
  independent mutation execution; it found no material source defect. In its
  place: CI, the Core evidence, Builder A's mutation log and the
  orchestrator's own mutation pass (self-family; 15 of 15 mutants killed).
- **D24, #642 (HAMCP-609, HAMCP-487).** Josh, 2026-12-05, "1. 642 3 2. 626 a".
  The digested path context stays, and only the historical-rollback tests
  that fail were updated to expect the refusal of older plans (see Items).
- **D31, #636 (HAMCP-603 PR1).** Josh, 2026-12-06, "Pins c". Write admission
  on capability checks, as landed (see Items); it replaces the decision
  sheet's O5 for 2.15, and HAMCP-630 decides the 2.16.0 rule.

Other owner decisions bound to item pull requests: D16 (a third Cursor round
for #633, the HAMCP-600 and PR4 files), D17 and D18 (HAMCP-598 option D and
its Codex round 3; HAMCP-612 forms), D19 and D21 (the HAMCP-599, HAMCP-612
and PR4 files), D22 (the #644 header keys), D25 (HAMCP-626's budget;
HAMCP-614 without the F3 path), D26 (the HAMCP-584 edge refusal) and D27 to
D30 (HAMCP-579 service checks). The release notes list them under "Owner
decisions in this build".

### Final release head

The final release head is b5ab9fc6, the merge of #651 into
`release/2.15.0`. #651 carried the final notes and acceptance and the two
integration-review corrections. Its tree, 86a18143, equals the tree of
#651's head a8a8f75a.
- **Integration review: READY.** One Cursor review (grok-4.7-xhigh-fast) of
  the whole branch, `main` 9ef2a6b5 to the head. Round 1, on 2df02e8c,
  returned READY_WITH_FOLLOW_UP with two findings. R-INT-01 (Medium): the
  provider policy scope text of the three HAMCP-599 reads still described
  the 2.4.2-beta.18 rows; corrected in a8a8f75a under owner decision D32
  (Josh, 2026-12-06, "Routing scope yes"). R-INT-02 (Low): changelog, README
  and rollback text; corrected in 4f14a5ba. Round 2, on a8a8f75a, returned
  READY.
- **Evidence tier: passed** on a8a8f75a (base `main` 9ef2a6b5), 2026-12-06
  13:26-14:34 CST. It ran `check.ps1 -Tier Evidence -Parallel 4 -BaseRef
  origin/main` with `-AuthorizedProtectedPath` for the 55 protected files,
  one exact file each, under a 3 GiB memory cap. 18 of 18 steps passed. The
  unit suite ran 17,749 tests once in 11 shards, 21 skipped.
  `validation.json` sha256
  `cbadf81dced2ca333cffeb47ce5e33b9319c89e12b212d855a6138837ded8442`.
- **Readiness sweep: ready, 3 of 3.** `scripts/release_readiness.py
  --contract-run 47705245418 --core-run 47700650571` on b5ab9fc6 returned
  rc 0 at 16:05 CST: the support window, the contract matrix on the
  full-tier run (section 2) and Core evidence on #652's own run. Earlier
  sweeps returned 1 of 3 (14:54 CST, before the runs) and 2 of 3 (15:21 CST,
  against the pull request run, which has no rollback lane).

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Passed.** Release pull request #652 (`release/2.15.0`
at b5ab9fc6 into `main` at 9ef2a6b5):
- CI 47700650562 (21 jobs), Core evidence 47700650571 and Policy locks
  47700650648 (`pull_request`, b5ab9fc6, first attempt): all `success`, by
  15:19 CST.
- Full-tier CI 47705245418 (`workflow_dispatch` on `release/2.15.0` at
  b5ab9fc6, started by Josh, relayed): `success`, 15:39-16:02 CST, 22 of 22
  jobs, among them `validate`, Real HA `ha-2026-11-3` (current) and
  `ha-2026-11-0` (rollback), and the exact-image lanes for amd64 and arm64.
- The head carries two `validate` checks, both `success`: 146251317450
  from the pull request run and 146265430981 from the dispatch. The merge
  run (section 3) checked the pull request run's check before it merged,
  with the dispatch check among its `dispatch_runs`, and required
  `validate`, `policy-workflow-lint` and `policy-secret-scan`.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.**
- The Ready action on #652 (`jeter-1`, 2026-12-06 at 17:27 CST) started the
  head-bound merge workflow, run 47716283671 (`success`, first attempt). It
  merged #652 at 17:28 CST as `main`
  cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c, with parents 9ef2a6b5 and
  b5ab9fc6; its tree is b5ab9fc6's. The workflow skipped deleting
  `release/2.15.0`, which is protected.
- Workflow run 47716399617 ("Publish reviewed Engineering release",
  `success`, first attempt, 17:28-17:57 CST, 32 of 32 jobs) published that
  commit:
  - version image `ghcr.io/jeter-1/hass-mcp-engineering-beta:2.4.2-beta.19`;
  - commit image
    `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c`;
  - OCI manifest digest
    `sha256:661f3f4fea51cdc3f62abdcd31155f4d93e145425972cb3dd95ed4636dcda519`,
    for linux/amd64 and linux/arm64;
  - annotated tag `v2.4.2-beta.19` at cb8e6d9f;
  - a GitHub pre-release, published at 17:57 CST.
- The publication watchdog, run 47719247440, succeeded at 17:58 CST.
- Deploying it was Josh's separate decision (section 4).

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. Josh approves each step. Every step below is a read; none creates a
plan, applies a change or sends a notification.

1. **Identity.** `server_info` and `get_server_health` report:
   - `2.4.2-beta.19`;
   - the merged release SHA as build SHA;
   - `dirty: false`.
2. **Item checks.** Reads only, in one Engineering process:
   - **HAMCP-600.** `list_assistant_exposure` returns a page whose page
     metadata says `legacy_yaml_exposure: not_read` and
     `entities_without_registry_entry: not_listed`.
   - **HAMCP-599.** `list_zones` rows carry latitude, longitude and person
     and tracker ids with `personal_data`; `list_todo_lists` rows carry at
     most 15 `items` without `uid`; `get_overview` returns the location
     name, time zone and language.
   - **HAMCP-615.** `get_audit_log` with `export` true returns a first page
     whose trailer carries the export id, page number and the sha256 of its
     rows. Following the chain to its last page is optional.
   - **HAMCP-610, HAMCP-611.** `list_automation_traces` for one watched
     automation returns `retention.watch`. `watch_notice` is server-wide: it
     appears when any watch on the server is in its warning window or has
     lapsed, whichever automation the call names, and lists up to 10 of
     them.
   - **HAMCP-579.** `configuration_integrity_analysis` with its default
     query returns `explicit_limitations` naming the coverage gap and a
     `service_name_check` block.
   - **HAMCP-609, HAMCP-607.** `entity_dependency_analysis` of one entity
     returns a result; any coverage failure names its bound, not
     `unclassified`.
   - **HAMCP-603 PR3.** `dashboard_integrity_analysis` of one storage
     dashboard returns a header with `frontend_profile_basis` and
     `frontend_profile_core`: `exact` on a listed Core,
     `newest_reviewed_at_or_below` on a newer one.
   - **HAMCP-603 PR1, PR5.** `get_server_health` reports the Core admission
     state; `signed_reference_stale` appears only when a signed reference
     is stale.
   - **HAMCP-598.** `ha_search` for one known automation alias returns that
     automation.
   - **HAMCP-626.** `list_change_plans` returns a page; a page cut short by
     the time budget says `page_limit_reason` `time_limit`.
   - **HAMCP-614.** `render_template` with a template Core rejects (for
     example `{{ 1 + }}`) is refused with Core's reason as
     `provider_reason`. For a template, Core sends a `message` only; the
     `errors` entries with a path and code come only from automation and
     script configuration writes on Core 2026.12.0.

   Not checked after deploy, because each needs a write, a plan or a
   client-side setting: the HAMCP-603 PR4 `input_text` readback, the HAMCP-612
   verifier forms, the HAMCP-597 toggle finding, the HAMCP-584 blueprint read,
   the HAMCP-614 configuration write rejection, the HAMCP-602 session label and the
   HAMCP-605 startup refusal. Their offline evidence is in section 1.
3. **Tool catalog.** A fresh `tools/list` returns 130 tools with ha-mcp
   9.2.0, or 131 with the optional `ha_config_get_yaml` enabled: 104
   Engineering (79 native, 25 canonical) and 26 delegated reads (27 with
   that tool). `list_assistant_exposure` is present. Runtime admission is
   per tool and can expose fewer.

PASS needs every check. If a step fails, record the response in the release
task. Whether to roll back is Josh's decision.

### Result: accepted by Josh

HA Admin ran this stage on 2026-12-06 and reported at 19:18 CST, after Josh
deployed the release. The values are HA Admin's report as Josh relayed it,
with the architect's check. The architect holds the full report, and the
author of this record did not observe the values. Only closed fields and
results are recorded here. The deploy steps before the first start are not
recorded here.

- **Identity (step 1).** Passed: `2.4.2-beta.19`, build cb8e6d9f, not
  dirty, ha-mcp 9.2.0, Core 2026.11.3. Core admission `admitted_compatible`
  with 39 compatible profiles and no `signed_reference_stale`.
- **Tool catalog (step 3).** Passed: 131 tools with the optional
  `ha_config_get_yaml` enabled.
- **Item checks (step 2).** Every check passed against this contract:
  - **HAMCP-600.** Passed.
  - **HAMCP-599.** Passed. A row reported `partial` only because one
    token-like value was redacted, which is the truthful result.
  - **HAMCP-615.** Passed.
  - **HAMCP-610, HAMCP-611.** Passed on `retention.watch`. `watch_notice`
    listed lapsed watches of other automations. That is the server-wide
    notice HAMCP-610 built; this contract's earlier wording, "only if that
    watch is in its warning window", was wrong about the scope and is
    corrected above. When the call named the automation by its
    configuration id, the reply's `automation_id` was null (a note for
    2.16).
  - **HAMCP-579.** Passed, with no missing services.
  - **HAMCP-609, HAMCP-607.** Passed; the automation source was complete.
  - **HAMCP-603 PR3.** Passed: `exact`, 2026.11.3.
  - **HAMCP-598.** Passed on the return: the automation came back by its
    name. The body tie itself was not exercised, because the searched word
    is not in that automation's body. With `include_config`, the bodies
    were withheld; that is the earlier HAMCP-454 behavior, not HAMCP-598.
  - **HAMCP-626.** Passed: `limit` 100 returned each page in about 2.2 s,
    cut short with `page_limit_reason` `time_limit`. Before this release
    the same read took 29-71 s. Both pages carried the same 4
    `projection_failures` (a note for 2.16).
  - **HAMCP-614.** Passed: refused with `provider_reason` carrying Core's
    `message`, and no code, as the corrected step above states.
- **Not established live.** The steps' own not-checked list above.
- **Reviewer family.** HA Admin, the architect and the author of this
  record are all Claude models. No reviewer from another model family
  observed the installed run, and the architect did not re-read it live.
- **Result.** PASS WITH NOTES (the architect's check, against this
  contract). Accepted by Josh on 2026-12-06 (relayed): asked "accept 2.15",
  Josh answered, verbatim, "Yes".

### HAMCP-156 check on Core 2026.12.0

After acceptance, Josh updated Home Assistant Core alone from 2026.11.3 to
2026.12.0, with a VM snapshot and his full backup taken about 25 minutes
before as the rollback point. ha-mcp 9.2.0 and the ha_mcp_tools component
were not changed. HA Admin checked Engineering 2.4.2-beta.19 on the new Core
and reported at 19:46 CST, relayed by Josh with the architect's check; the
author of this record did not observe it.

- **Engineering was not restarted.** Core authority was retired for 77 s
  while Core restarted, then restored. Stored plans were kept, and no plan
  was rejected as stale.
- **Admission.** The unsigned Core 2026.12.0 was admitted on capability
  checks: `admitted_compatible`, 39 compatible profiles, none withheld,
  reason `verified_capability_checks`, no `signed_reference_stale`.
- **Reads.** All passed, including `dashboard_integrity_analysis` reporting
  `newest_reviewed_at_or_below` with 2026.11.3, `list_change_plans` cut
  short by `time_limit` in about 2.2 s, and one delegated ha-mcp 9.2.0
  read.
- **Governed write.** An icon change on a test helper and its revert, each
  approved in the panel, both `succeeded_verified` with exact readback; the
  fingerprint returned to its earlier value.
- **Not run** (D31): backup, integration reload, add-on restart and Home
  Assistant restart.
- **Result.** PASS. This is the HAMCP-156 check that routine Core updates
  keep working without an Engineering release. The hold on ha-mcp 9.4.0 and
  ha_mcp_tools stays until the 2.16.0 ha-mcp removal.

## Rollback

There is no in-place rollback. Recovery is restoring the pre-deploy full
Home Assistant backup, or the VM snapshot, both taken before the deploy. The
target is 2.4.2-beta.18: tag `v2.4.2-beta.18`, commit
b63899e9460e6e9857045450654ad9f2f56467cf, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-b63899e9460e6e9857045450654ad9f2f56467cf`
(OCI manifest digest
`sha256:0b9509d87c0e0560974782f085171f208f54a353b0b80cdcd7c9cb4225a98cd3`).

- No add-on option or delegated read changed; `config.yaml` changes only
  its version. Routing changed: the native `list_assistant_exposure` read
  policy and its cursor entries (HAMCP-600, #634), the session-label audit
  fields (HAMCP-602, #631) and the audited `export` flag (HAMCP-615, #637).
  Restoring the backup returns the 2.4.2-beta.18 routing.
- Storage written by this release: audit records may carry
  `session_label`, `session_label_authoritative` and the routing `export`
  flag; governed plans prepared on it may store a digested path context
  (HAMCP-609). Neither is migrated, and whether 2.4.2-beta.18 reads such
  plans is not tested.
- Trace-watch disclosure state and audit export state are in memory only.
- In-place downgrade is not supported and is unproven.

Restoring the backup or snapshot also reverts every Home Assistant change
made since it was taken. Whether to restore is Josh's decision.
