# Engineering 2.4.2-beta.15 acceptance

**Status: released.** This contract covers the 2.11.0 build, released as
2.4.2-beta.15. It follows 2.4.2-beta.14 (the 2.10.0 build, HAMCP-500, #522).
Its content landed through item pull requests into the `release/2.11.0`
integration branch (HAMCP-532), and release pull request #549 carried it to
`main`. Sections 1 to 3 are recorded below. Section 4, the installed
read-only acceptance, ran on 2026-11-28 after Josh deployed the release;
its result is recorded at the end of section 4. Josh accepted the release
on 2026-11-28.

See also the release notes:
[`V2_4_2_BETA15_RELEASE_NOTES.md`](V2_4_2_BETA15_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.15`, following 2.4.2-beta.14. Josh approved
the 2.11.0 plan on 2026-11-25, including this version, and the kickoff on
2026-11-27; the value is authorized on the 2.11.0 release path only.
"2.11.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.14 (#522),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.15 is materialized once on `release/2.11.0`, created from `main`
at 54627e35, and item pull requests carry no version change of their own.

The release is materialized in all three version authorities, with no staged
declaration left. It was published on 2026-11-28 (section 3), and Josh
deployed it the same day (section 4).

**Merge provenance.** HAMCP-521 changed the merge provenance check on
`main` (#525), and `release/2.11.0` merged `main` in #540 (a97b6680).

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item was reviewed in its own pull request into `release/2.11.0`. Every
item below has landed; the State column names its merge and its tests.
Release pull request #549 binds their evidence (section 1).

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-526 | Version declaration | landed, #524 (ea2dc63b) |
| HAMCP-510 | Fixed gateway readers without a parent request | landed, #527 (9acc79f5); `tests/test_hamcp510_reader_parent.py` |
| HAMCP-495 | Batch lifecycle reasons | landed, #530 (8bd5d9f1) and #531 (666b7753); `tests/test_hamcp495_batch_lifecycle_reason.py` |
| HAMCP-471 | JSON exponent overflow refused as non-finite | landed, #528 (f2275ab1); `tests/test_hamcp471_json_exponent_overflow.py` |
| HAMCP-321 | Reliability condition-stop step | landed, #529 (a914e846); `tests/test_hamcp321_condition_stop_step.py` |
| HAMCP-346 | Governed edits for more helper types: design only | landed, #526 (551ab25e); `docs/HAMCP_346_HELPER_EDITS_DESIGN.md` |
| HAMCP-512 | `ha_eval_template` completeness | landed, #533 (81cce6b7); `tests/test_hamcp319_parity_config.py` |
| HAMCP-431, HAMCP-524, HAMCP-389 | Trace watch connection, skips and eviction | landed, #535 (53b5b88e); `tests/test_hamcp431_trace_watch_session.py` |
| HAMCP-518 | `get_audit_log` summary | landed, #534 (bf818976); `tests/test_hamcp518_audit_log_summary.py` |
| HAMCP-514 | Provider named in Core-unavailable refusals | landed, #536 (d8bfa3bd); `tests/test_hamcp514_core_unavailable_provider.py` |
| HAMCP-521 | Merge provenance | landed on `main` (#525), merged in #540 (a97b6680) |
| HAMCP-515 | Collision reporting | landed, #538 (c3a9506e); `tests/test_hamcp515_collision_indicators.py` |
| HAMCP-531 | Governed undo for storage helpers | landed, #539 (bfdc77e9); `tests/test_hamcp531_helper_undo_id.py` |
| HAMCP-425, HAMCP-432, HAMCP-492, HAMCP-359 | List paging, bare-object lists, compact page budget, reconciliation audit bound | landed, #537 (c3f48124); `tests/test_hamcp425_list_cursor.py`, `tests/test_hamcp432_bare_list_page.py`, `tests/test_hamcp492_compact_page_budget.py`, `tests/test_hamcp255_reconciliation_audit.py` |
| HAMCP-522, HAMCP-523, HAMCP-525, HAMCP-520 | Native search follow-ups | landed, #532 (539d84ed); the native search tests `tests/test_hamcp481_*` and `tests/test_hamcp501_*` |
| HAMCP-378, HAMCP-394, HAMCP-429 | Created-object rollback plan form, script-only evidence gaps, dependency cap | landed, #541 (53c3dbba); `tests/test_hamcp378_rollback_downgrade.py`, `tests/test_hamcp394_provable_dependency_gaps.py`, the seq13 lane in `tests/test_alarmo_interval_observer.py` |
| HAMCP-511, HAMCP-527, HAMCP-513, HAMCP-517 | Native history slices, read slots, refusal naming and request count | landed, #542 (6405d125); `tests/test_hamcp511_native_history_slices.py`, `tests/hamcp511_parity.py`, `tests/fixtures/hamcp511/history_slices_parity_goldens.json` |
| HAMCP-447 | Native search dashboards and flow-helper ids | landed, #544 (d53a7ca5); `tests/test_hamcp447_native_dashboard_search.py` |
| HAMCP-519 | Input helper stored settings read | landed, #545 (ede9f884); `tests/test_hamcp519_helper_settings.py` |
| HAMCP-542 | Plan effect data withholds credentials | landed, #546 (7d440d17); `tests/test_hamcp209_fast_dependency_index.py`, `tests/test_hamcp285_group_membership_hold.py` |
| HAMCP-477 | Dashboard-write sensitive-data guard | landed, #543 (e98945ef); `tests/test_hamcp477_dashboard_write_guard.py` |
| HAMCP-273, HAMCP-291 | Exact refusals for dashboards too large to read or read back | landed, #547 (2609810b); `tests/test_hamcp291_dashboard_read_failure_mapping.py` |

Not in this release, as in the release notes: planned for 2.12.0,
HAMCP-444, 346 (increment 1), 446, 546, 547, 548, 528, the history
oversize-path redaction of 539, 533, 535 and 543; planned for 2.13.0,
HAMCP-445, 530, 537 and 541, with 544, 529, 538 and 540 held for 2.13.0;
not yet scheduled, HAMCP-534, 536 and 545; deferred, HAMCP-516. HAMCP-486
was withdrawn and closed. HAMCP-296 has no change here; the trace watch
lifecycle shipped in 2.6.0 (#401).

## 1. Source and offline acceptance

**Recorded.** Scope and authority come from the 2.11.0 plan Josh approved
(release target, above), as the release notes describe. Each item pull
request's body carries its owner decision and scope, its validation tier,
its tests and its review record, and a security section where the change
needs one.

Release pull request #549 binds each item's merged head, merge commit and
head CI run (table below). The review rounds are summarized from #549, which
took them from each item pull request and the review copies under
`~/handoffs/architect/reviews/`. The Cursor rounds ran `grok-4.7-xhigh-fast`
on the hardened review launcher; the Codex rounds ran `gpt-6-astra` at high
effort in a read-only sandbox. Cursor and Codex are non-Claude reviewers.
The architect's checks are Claude self-family checks, not independent
review. "Relayed" marks a decision of Josh's or a check by the architect,
as the architect relayed it.

| PR | Scope | Merged head, merge | Reviewer and final round | CI on the merged head |
| --- | --- | --- | --- | --- |
| #524 | HAMCP-526, the 2.4.2-beta.15 declaration | eaee84df, ea2dc63b | no independent review (version declaration) | 46033203235 success |
| #527 | HAMCP-510, fixed gateway readers without a parent request | 66f87234, 9acc79f5 | Cursor r1 READY | 46040757140 success |
| #530 | HAMCP-495, batch lifecycle reasons | 1626c579, 8bd5d9f1 | Cursor r1 READY_WITH_FOLLOW_UP (one Low; the follow-up test is #531) | 46044171494 success |
| #528 | HAMCP-471, JSON exponent overflow refused as non-finite | 808561da, f2275ab1 | Cursor r1 READY | 46042717172 success |
| #529 | HAMCP-321, reliability condition-stop step | 5c3a4280, a914e846 | Cursor r1 CHANGES_REQUIRED; r2 READY_WITH_FOLLOW_UP (one Medium), fixed in 5c3a4280 and verified by the architect (relayed); no r3 | 46048134310 success |
| #531 | HAMCP-495 follow-up (tests only) | 48d677d5, 666b7753 | no independent review (tests only) | 46047784792 success |
| #526 | HAMCP-346, governed edits for more helper types (design only) | b91320d0, 551ab25e | Cursor r1 and r2 CHANGES_REQUIRED; b91320d0 records the decisions, verified by the architect (relayed) | 46048596339 success |
| #533 | HAMCP-512, `ha_eval_template` completeness | 2dbca682, 81cce6b7 | Cursor r1 READY | 46052914114 success |
| #535 | HAMCP-431, 524 and 389, trace watch connection, skips and eviction | a291ed89, 53b5b88e | Cursor r1 READY_WITH_FOLLOW_UP, corrected in c91a7c7c | 46055263384 success |
| #534 | HAMCP-518, `get_audit_log` summary | bbefca62, bf818976 | Cursor r1 CHANGES_REQUIRED; r2 READY | 46056641610 success |
| #536 | HAMCP-514, provider named in Core-unavailable refusals | 0659c853, d8bfa3bd | Cursor r1 READY_WITH_FOLLOW_UP (one Low), comment fix 0659c853 | 46056170618 success |
| #540 | HAMCP-521, catch-up with `main` 2e59cf04 (#525) | 36891947, a97b6680 | #525's record: Codex r1 CHANGES_REQUIRED; the tests-only correction verified by the architect (relayed) | 46059727725 success |
| #538 | HAMCP-515, collision reporting | 1e1fd4eb, c3a9506e | Cursor r1 READY_WITH_FOLLOW_UP | 46056913069 success |
| #539 | HAMCP-531, governed undo for storage helpers | 6478ae85, bfdc77e9 | Cursor r1 READY on aebb4b48; no code change after it | 46061446860 success |
| #537 | HAMCP-425, 432, 492 and 359, list paging, bare-object lists, compact page budget, reconciliation audit bound | 8b79e1c4, c3f48124 | Cursor r1 READY_WITH_FOLLOW_UP (one Medium), fixed in f67aa5df and verified by the architect (relayed); no r2 | 46061822172 success |
| #532 | HAMCP-522, 523, 525 and 520, native search follow-ups | 85acb996, 539d84ed | Cursor r1 READY_WITH_FOLLOW_UP (one Low, docs); the merged head adds only that fix | 46062090217 success |
| #541 | HAMCP-378, 394 and 429, created-object rollback plan form, script-only evidence gaps, dependency cap | ac353661, 53c3dbba | Codex r1 CHANGES_REQUIRED (one High, on HAMCP-486, which was withdrawn); Codex r2 found it resolved and no new defect, blocked on evidence only; the architect supplied the evidence | 46070719972 success |
| #542 | HAMCP-511, 527, 513 and 517, native history slices, read slots, refusal naming and request count | 1a3bba44, 6405d125 | Cursor r1 CHANGES_REQUIRED; r2 READY_WITH_FOLLOW_UP (one docs follow-up, landed in #548) | 46079864457 success |
| #544 | HAMCP-447, native search of dashboards and flow-helper ids | a9984b45, d53a7ca5 | Cursor r1 READY | 46088486499 success |
| #545 | HAMCP-519, input helper stored settings read (`get_helper_settings`) | cda60e09, ede9f884 | Cursor r1 CHANGES_REQUIRED; r2 READY | 46093197804 success |
| #546 | HAMCP-542, plan effect data withholds credentials | f03d787c, 7d440d17 | Codex r1 CHANGES_REQUIRED (two Highs, fixed in f03d787c); after a reviewer change (relayed), Cursor delta r1 READY_WITH_FOLLOW_UP (one Low, to HAMCP-544) | 46103516981 success |
| #543 | HAMCP-477, dashboard-write sensitive-data guard | 9cf74c6f, e98945ef | Codex r1 CHANGES_REQUIRED; after a reviewer change (relayed), Cursor r2 and r3 CHANGES_REQUIRED; r3's open High was a test-lock gap, closed by the test-only batch 9cf74c6f (relayed) with no fourth round; the architect re-ran the mutations | 46137141867 success |
| #547 | HAMCP-273 and 291, exact refusals for dashboards too large to read or read back | c0439ce6, 2609810b | Cursor r1 CHANGES_REQUIRED; r2 READY | 46150570177 success |
| #548 | HAMCP-532, docs rows (docs only) | ea72346c, 9926c7da | Cursor r1 CHANGES_REQUIRED (docs accuracy); one batch, no r2; one later disclosure verified by the architect (relayed) | 46164429174 success |

#548's merge commit 9926c7da is the final release head. Every first-parent
merge tree equals a fresh `git merge-tree` of its two parents.

**Runtime changes.** Between `main` at 2e59cf04 and the release head
9926c7da, 74 protected files changed: 73 under
`hass_mcp_engineering_beta/ha_mcp_engineering/` and `config.yaml`. Each came
in through the item pull request #549 names for it, under that pull
request's named protected authorization, and was declared to the Evidence
run with `-AuthorizedProtectedPath`, one exact file each. #549 lists every
file with its pull request. #526, #531, #540 and #548 change no protected
file. There is no change to `.github/workflows/`, `.github/codex/`,
`.release/`, `hass_mcp_admin/`, `repository.yaml`, `.coderabbit.yaml`,
`upstream-trust/` or the Dockerfile.

**Release head.**
- `2.4.2-beta.15` is materialized on `release/2.11.0` (#524). On 9926c7da,
  against `main` 2e59cf04, the release transition checks passed
  (`validate_addon_metadata.py --base-ref origin/main`,
  `promote_next_release.py --validate-transition 2.4.2-beta.14
  2.4.2-beta.15` and `validate_promotion_candidate.py
  --require-materialized`), and document resolution is `exact` for this
  document.
- **Evidence tier: passed** on the final release head 9926c7da (base `main`
  2e59cf04), 2026-11-28 10:50-11:43 CST. It ran
  `check.ps1 -Tier Evidence -Parallel 4 -BaseRef origin/main` with
  `-AuthorizedProtectedPath` for the 74 protected files: 18 of 18 steps
  passed, and 15,064 tests ran once and 20 were skipped, in 11 shards.
  `validation.json` sha256
  `51d6ba0744c43f452fd8aac856c4810d9faaa9de07ca028dfa663b68e392bbfd`,
  `plan_sha256`
  `741de4949d085a9da6d81b430a14fc351f3732287d984f4ea1646094127c717a`. Peak
  memory was 2.3 GB, under the 3 GiB cap.
- **Readiness sweep: not ready on one part.**
  `scripts/release_readiness.py` returned rc=1 at 14:18 CST. The support
  window (Core 2026.11.3 with ha-mcp 9.2.0) was ready, and so was the
  contract matrix, on the full-tier run Josh dispatched (section 2,
  relayed). Core evidence had no run of this head:
  `core-release-evidence.yml` runs on pull requests only for its path
  filter, none of the 201 changed files is on it, and it cannot be
  dispatched for a head other than `main`. Every file on the filter is
  unchanged since its last run, 45932853029 (success) on the 2.10.0
  release head d16f505c. The seven Core
  evidence lane groups also passed on 9926c7da locally, not by the
  workflow, against the Core 2026.11.0 lane image. #549 named this as an
  exception for Josh, accepted by his Ready action on that head; 2.9.1
  (#500) was accepted the same way. The sweep gap is HAMCP-496.
- **Exact-version gates (F2).** The sweep lists this part as one it cannot
  check, owned by the release orchestrator: "a runtime sweep for version
  literals outside the support window, until the version-gate lint
  (HAMCP-456) is in CI". The lint is in CI. `tests/test_version_gate_lint.py`
  (HAMCP-456, #487) checks every exact Core-like or ha-mcp-like version
  literal in a string constant under
  `hass_mcp_engineering_beta/ha_mcp_engineering/` against
  `ci/support-window.yaml` and `ci/version-gate-allowlist.json`, and fails
  on an unlisted literal, a changed count or a stale entry. Its 20 tests
  passed in the Evidence run above (shard 5) and in CI 46172157880, whose
  unit shards prove every discovered unit test ran once and passed. So no
  separate runtime sweep was run, as the architect directed.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Passed.** Release pull request #549 (`release/2.11.0`
at 9926c7da into `main` at 2e59cf04):
- CI 46172157880 (`pull_request`, 9926c7da): `success` at 12:00 CST, 21 of
  21 jobs, among them `validate`, the unit shards, Real HA `ha-2026-11-3`
  (current) and both exact-image ha-mcp 9.2.0 lanes. Policy locks
  46172157864, 46172338099, 46172557220 and 46172751806, all on 9926c7da:
  `success`. GitHub's check rollup for #549 showed 23 successful and 3
  skipped, none failed.
- Full-tier CI 46183796375 (`workflow_dispatch` on `release/2.11.0` at
  9926c7da, run by Josh, relayed): `success` at 14:17 CST, 22 of 22 jobs,
  among them `validate`, Real HA `ha-2026-11-3` (current) and `ha-2026-11-0`
  (rollback), both exact-image ha-mcp 9.2.0 lanes (amd64 and arm64) and the
  manifest gate.
- The head carries two `validate` checks, 141066840029 from the pull
  request run and 141104623752 from the dispatch.
  `scripts/validate_ci_provenance.py` accepts the dispatch's as the extra
  check (HAMCP-521).

No Core evidence run exists for this head (section 1).

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.**
- The Ready action on #549 (`jeter-1`, 2026-11-28 at 15:48 CST) started the
  head-bound merge workflow, run 46193461981 (`success`). It merged #549 at
  15:49 CST as `main` 0d322932d1d11b813ee3bac7be0881fae4493786, with parents
  2e59cf04 and 9926c7da; its tree is 9926c7da's.
- Workflow run 46193562316 ("Publish reviewed Engineering release",
  `success`, 15:49-16:11 CST, 32 of 32 jobs) published that commit:
  - version image `ghcr.io/jeter-1/hass-mcp-engineering-beta:2.4.2-beta.15`;
  - commit image
    `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-0d322932d1d11b813ee3bac7be0881fae4493786`;
  - OCI manifest digest
    `sha256:268283d79b12740b5d30865b0d23b00ad949a9459ec6c573e5303419059dad95`;
  - annotated tag `v2.4.2-beta.15` at 0d322932;
  - a GitHub pre-release, published at 16:10 CST.
- Josh deployed it separately, on 2026-11-28 (section 4).

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. Josh approves each step, and the final release pull request states
which steps are reads.

**Ran on 2026-11-28.** The result is recorded at the end of this section.
Three expectations below were corrected after the sitting: the field names
in step 1, the audit code in step 2 (HAMCP-518) and the count in step 3.
The step 1 correction is explained in that step, and the other two in the
result.

1. **Identity.** `server_info` and `get_server_health` report:
   - `2.4.2-beta.15`;
   - the merged release SHA as build SHA;
   - `dirty: false`;
   - `home_assistant.version` and
     `home_assistant_core_authority.observed_core_version` `2026.11.3`, with
     `identity_agreement` true, and `upstream_server_version` `9.2.0` from
     the read gateway and `upstream_dashboard`.

   This step first named the fields `upstream_version` and `core_version`.
   Neither tool reports fields with those names: they belong to the
   governance lifecycle's internal runtime snapshot
   (`operational_runtime_snapshot` in `application.py`), which no tool
   returns. The corrected bullet names the fields `get_server_health`
   reports.
2. **Item checks.** Reads only, in one Engineering process, since signed
   cursors, read slots and the trace-watch counters are per process:
   - **HAMCP-515.** The `ha_get_blueprint` capability row has
     `collision: false`, and the gateway reports `collision_count: 0` and
     `collision_mappings: []`.
   - **HAMCP-425.** One list (for example `list_entity_registry`) is
     followed to its end: each page has `has_more`, `next_cursor` and
     `page_limit_reason`; the pages' `returned` values add up to `total`;
     no id repeats; the rows are in `entity_id` order. A cursor sent with a
     different filter is refused with `INVALID_CURSOR`, reason
     `query_mismatch`.
   - **HAMCP-492.** Every compact `configuration_integrity_analysis` page
     is at most 24000 characters and reports `clamp_reason`
     `compact_page_budget` where it was cut.
   - **HAMCP-511.** A `get_history_slices` read reports
     `provider.upstream_tool` `core_history_period` and `data_providers`
     `["direct_ha_api"]`.
   - **HAMCP-519.** `get_helper_settings` reports
     `coverage: storage_collections_only`, and an input_text initial value
     shows only its presence and length.
   - **HAMCP-431, 524, 389.** Trace watch rows carry `skipped_polls` and the
     related fields, and `get_server_health` reports `trace_watches.session`.
   - **HAMCP-518.** `get_audit_log` with `summary=true` returns one
     `_summary` line whose event counts add up to `records`, with no
     `_page` trailer. `summary=true` with a cursor, and `summary="yes"`, are
     each refused as a tool error (`isError` true, "Request validation
     failed."). On this release the audit record of each refusal carries
     `internal_server_error`, not `validation_failure`: the known defect
     HAMCP-535, planned for 2.12.0.
   - **HAMCP-512.** A successful `ha_eval_template` render reports
     `metadata.completeness: complete`, `data.unavailable_fields`
     `["evaluation_time", "request_id"]`, and the warning that discloses
     them.
   - **HAMCP-447.** A dashboard search returns records of `url_path`,
     `title`, `score`, `match_in_config` and `match_in_references`, with no
     body, and reports `yaml_dashboards_skipped` when there is a YAML
     dashboard.
   - **HAMCP-522, 523.** The area modes list only entities that have a
     state, and `metadata.warning_codes` follows the order of
     `data.warnings`.
   - **HAMCP-273, 291.** Every storage dashboard reads with
     `get_dashboard_config`; the sizes are recorded, not gated.
   - **HAMCP-542.** The audit log holds one
     `governance_effect_record_upgrade` record (counts only) with
     `records_failed` 0, and readiness reports `execution_ready` true.

   Not checked live; the offline tests cover them: HAMCP-514 (the provider
   in a Core-unavailable refusal), HAMCP-389 churn, HAMCP-431 close
   reasons, HAMCP-510, HAMCP-471, HAMCP-531, HAMCP-378, 394 and 429,
   HAMCP-477, the HAMCP-273 and 291 plan refusals, cursor expiry,
   HAMCP-432, HAMCP-359, HAMCP-525, HAMCP-520 and HAMCP-521.

   There are no lifecycle steps.
3. **Tool catalog.** A fresh `tools/list` lists 115 tools, or 116 with the
   optional `ha_config_get_yaml` enabled: 89 Engineering (64 native and 25
   canonical) and 26 delegated reads, or 27 with that tool, including
   `get_helper_settings`.

PASS needs every check. If a step fails, record the response in the release
task. Whether to roll back is Josh's decision.

### Result: accepted by Josh

HA Admin ran this stage on 2026-11-28, 17:12-17:39 CST, after Josh deployed
the release at about 16:40 CST. Every call was a read, in one Engineering
process. The values below are HA Admin's report as the architect relayed
it; the architect holds the full report, and the author of this record did
not observe them.

- **Build (step 1).** `2.4.2-beta.15`; `server.build_sha`
  0d322932d1d11b813ee3bac7be0881fae4493786, the merged release SHA (#549),
  and the health `build_sha` matches; `build_time` 2026-11-28T22:05:44Z;
  `build_dirty` false. No image digest is shown by either tool.
  `home_assistant.version` and
  `home_assistant_core_authority.observed_core_version` were `2026.11.3`,
  with `identity_agreement` true; the read gateway (`admitted_exact`) and
  `upstream_dashboard` reported `upstream_server_version` `9.2.0`. The
  release registry was refreshed after the process started, and its
  freshness was current. The Core authority retired briefly at startup and
  was restored. The gateway reported `collision_count` 0 and no withheld
  capabilities, and readiness reported `execution_ready` true with no
  readiness faults. Step 1 passed.
- **HA Admin's verdict.** FAIL on two checks: the tool count (step 3) and
  the audit code of the refused `get_audit_log` calls (step 2, HAMCP-518).
  Two checks were not established live (below).
- **The architect's reading.** PASS WITH NOTES. Both FAILs are errors in
  this contract's expectations, not in the release:
  1. **Tool catalog (step 3).** The live catalog listed 116 tools: 89
     Engineering and 27 delegated. The 27th delegated tool is the optional
     reviewed `ha_config_get_yaml`, which is enabled on this installation.
     The release's 26 counts the automatic delegated reads only, and the
     optional tool never joins that count. So the expectation should have
     been 115 tools, or 116 with the optional tool enabled. 2.4.2-beta.14
     was likewise 115 live (88 Engineering and 27 delegated). The
     Engineering count, 89, is as expected.
  2. **Audit log (step 2, HAMCP-518).** The refused calls behave as
     designed: each is a tool error, "Request validation failed.". Their
     audit record carries `internal_server_error`, the known defect
     HAMCP-535, planned for 2.12.0. So the expectation should have named
     `internal_server_error` for this release, not `validation_failure`.
- **Not established live.**
  - HAMCP-492: the full compact integrity walk did not fit in the sitting.
    Its first page showed the 24000-character budget clamp, and the offline
    tests cover the rest.
  - HAMCP-542: the startup cleanup's audit record was not read by a live
    call, because the audit file rotated during the sitting. HA Admin's
    audit export shows the record with `records_failed` 0 and
    `execution_ready` true, which the architect reads as a pass.
- **Observations.** HA Admin's other observations go to next-release
  triage as register rows; none of them is one of this section's checks. A
  client kept its cached tool list until the connector was refreshed. The
  release notes now say to refresh the connector after upgrading.
- **Recovery copies.** The pre-deploy backup and snapshot that the
  Rollback below assumes were not taken at deploy time. The most recent
  pre-deploy copies were scheduled backups from earlier the same day, so a
  stored record changed after them cannot be restored; a snapshot was taken
  after the first start as a new baseline.
- **Reviewer family.** HA Admin, the architect and the author of this
  record are all Claude models. No reviewer from another model family
  observed the installed run.
- **After acceptance (outside acceptance).** In an optional step after the
  sitting, a governed helper configuration plan whose proposal omitted
  `initial` removed the stored value on a test input_boolean. It was
  applied and verified (`succeeded_verified`), confirming live the
  inference in section 2.1 of the
  [HAMCP-346 design](HAMCP_346_HELPER_EDITS_DESIGN.md) that an update
  replaces the whole stored item. It was not one of this section's checks.
- **Result.** Accepted by Josh on 2026-11-28, at about 18:10 CST, with
  both corrections above. He answered "Yes" to the architect's question
  "Accept 2.11.0?"; the architect relayed it.

## Rollback

Rollback is restore-first. The target is 2.4.2-beta.14 (tag
`v2.4.2-beta.14`, commit 54627e35dcfd8e972d468aec8745fd918db53ad3, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-54627e35dcfd8e972d468aec8745fd918db53ad3`),
with ha-mcp 9.2.0, reached only by restoring the full Home Assistant backup
or the VM snapshot taken before the deploy. An in-place downgrade is not
supported. Restoring removes the stored plans and the audit log written
since the backup, so export `get_audit_log` first. The helper plans the first
start removes (HAMCP-542) come back only from that backup. See the release
notes' Rollback section for the persisted-format details. Whether to
restore, and which, is Josh's decision.
