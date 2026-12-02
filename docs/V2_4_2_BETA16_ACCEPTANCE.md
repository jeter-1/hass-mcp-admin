# Engineering 2.4.2-beta.16 acceptance

**Status: released.** This contract covers the 2.12.0 build, released as
2.4.2-beta.16. It follows 2.4.2-beta.15 (the 2.11.0 build, HAMCP-526,
#549). Its content landed through item pull requests into the
`release/2.12.0` integration branch, and release pull request #572 carried
it to `main`. Sections 1 to 4 are recorded below. Josh deployed it and
accepted the installed release on 2026-11-29 (section 4).

See also the release notes:
[`V2_4_2_BETA16_RELEASE_NOTES.md`](V2_4_2_BETA16_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.16`, following 2.4.2-beta.15. Josh approved
the 2.12.0 decision sheet on 2026-11-28 and opening 2.12.0 at this version
the same day; the value is authorized on the 2.12.0 release path only.
"2.12.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.15 (#549),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.16 is materialized once on `release/2.12.0`, created from `main`
at eaa79b1d, and item pull requests carry no version change of their own
(#552).

The release is materialized in all three version authorities, with no staged
declaration left. It was published on 2026-11-29 (section 3), then
deployed and accepted the same day (section 4). `release/2.12.0` merges
`main` at ca0f8bdc in #568 (merged at cb67bcf0), which brings #551 (the
2.4.2-beta.15 installed acceptance and catalog corrections).

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item was reviewed in its own pull request into `release/2.12.0`. The
State column names each item's merge and its tests. Release pull request
#572 binds their evidence (section 1).

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-549 | Version declaration | landed, #552 (a8768b28) |
| HAMCP-543 | Helper settings page reasons follow their rows | landed, #553 (4551a23d); `tests/test_hamcp519_helper_settings.py` |
| HAMCP-539 | History oversize branch redaction | landed, #554 (0842963b); `tests/test_hamcp411_truthfulness.py` |
| HAMCP-346 | Governed edits for six more helper types, increment 1 (dormant until signed) | landed, #555 (3f6e8e04); `tests/test_hamcp346_storage_helper_edits.py`, `tests/hamcp346_descriptor_changes.py`, `docs/evidence/hamcp346/` |
| HAMCP-551 | Timer and counter stored settings read | landed, #556 (675d929b); `tests/test_hamcp519_helper_settings.py` |
| HAMCP-446 | Trace summary view | landed, #557 (20d67440); `tests/test_hamcp446_trace_path_summary.py`, `tests/support/hamcp446_full_view.py`, `tests/fixtures/hamcp446/full_view_goldens.json` |
| HAMCP-547 | `get_statistics` | landed, #558 (d6587b37); `tests/test_hamcp547_statistics_read.py`, `tests/test_hamcp547_statistics_replay.py`, `tests/fixtures/hamcp547/` |
| HAMCP-444 | Dashboard analysis rule profile | landed, #559 (c277914b); `tests/test_hamcp444_dashboard_rule_profile.py` |
| HAMCP-535 | `get_audit_log` structured refusals | landed, #560 (77d86c35); `tests/test_hamcp535_audit_log_refusals.py` |
| HAMCP-548 | Dashboard ceiling of 55,000 bytes with named plan-store bounds | landed, #561 (7a38a05b); `tests/test_hamcp548_dashboard_ceiling.py` |
| HAMCP-562 | Test-only: HAMCP-209 check masks | landed, #562 (8810782e); `tests/test_hamcp209_fast_dependency_index.py` |
| HAMCP-547 | `get_state_runs` | landed, #563 (5348a80c); `tests/test_hamcp547_state_runs.py`, `tests/history_slices_sim.py` |
| HAMCP-546 | Trace watch lifetime, eviction order and notice | landed, #564 (4788a0cc); `tests/test_hamcp546_trace_watch_survival.py`, `tests/hamcp546_descriptor_changes.py` |
| HAMCP-528 | Paging for five more list tools; cursor-free audit records | landed, #565 (b9175ac6); `tests/test_hamcp528_list_cursor.py`, `tests/test_hamcp528_plan_list_cursor.py`, `tests/test_hamcp528_dashboard_cursor.py`, `tests/test_hamcp528_backup_inventory_cursor.py` |
| HAMCP-563 | Undo plans bound to the verified fingerprint | landed, #566 (c67d69f5); `tests/test_hamcp563_undo_fingerprint_binding.py` |
| HAMCP-546 | Condition-blocked watch capture | landed, #567 (d06e5379); `tests/test_hamcp546_condition_blocked.py`, `tests/fixtures/hamcp546_v2_11_0_trace_store/` |
| HAMCP-549 | Merge of `main` (#551) and the TOOL_AUDIT catalog counts (IR-2120-001) | landed, #568 (cb67bcf0); `tests/test_tool_audit_catalog_counts.py` |
| HAMCP-552 | Signing-readiness lane for the new helper profile | landed, #569 (c777db54); `tests/test_core_created_object_local.py`, `tests/test_core_lane_host.py`, `tests/test_core_lane_proof.py`, `tests/test_core_evidence_lane_group.py`, `tests/test_core_release_evidence.py`, `tests/test_core_lane_read_list.py`, `tests/test_hamcp364_lane_raw_clients.py`, `tests/test_hamcp364_lane_redirects.py` |

Not in this release, as in the release notes: the owner's signing of the
new helper profile, which is Josh's own action; HAMCP-554, a 2.13 design;
and, planned for 2.13.0, HAMCP-565, 568 and 540.

### HAMCP-552: signing-readiness lane

HAMCP-552 changes lane scripts, CI mappings and tests only, with no runtime
change. Its two local lane receipts (Core 2026.11.0 and 2026.11.3, both
PASS on c74009cc) are recorded in #569 and are not committed. CI reports the
new group as WITHHELD until the profile is signed. Signing is two manual
`extend-capabilities` rounds, one per Core entry, each against its receipt,
and is Josh's own action [JOSH]; it is not part of this contract. There is no section 4 check of the lane;
the HAMCP-346 dormancy step in section 4 shows the pre-signing refusal.

## 1. Source and offline acceptance

**Recorded.** Scope and authority come from the 2.12.0 decision sheet Josh
approved (release target, above), as the release notes describe. Each item
pull request's body carries its owner decision and scope, its validation
tier, its tests and its review record, and a security section where the
change needs one.

Release pull request #572 binds each item's merged head, merge commit and
head CI run (table below). The review rounds are summarized from #572, which
took them from each item pull request and the review copies under
`~/handoffs/architect/reviews/`. The Cursor rounds ran `grok-4.7-xhigh-fast`
on the hardened review launcher; the Codex rounds ran `gpt-6-astra` at high
effort in a read-only sandbox. Cursor and Codex are non-Claude reviewers.
The architect's checks are Claude self-family checks, not independent
review. "Relayed" marks a decision of Josh's or a check by the architect,
as the architect relayed it.

| PR | Scope | Merged head, merge | Reviewer and final round | CI on the merged head |
| --- | --- | --- | --- | --- |
| #552 | HAMCP-549, the 2.4.2-beta.16 declaration | c2644722, a8768b28 | no independent review (version declaration) | 46205599880 success |
| #554 | HAMCP-539, history oversize redaction | b8cc2118, 0842963b | Cursor r1 READY | 46207976346 success |
| #553 | HAMCP-543, helper settings page reasons | 84e14b31, 4551a23d | Cursor r1 CHANGES_REQUIRED; r2 READY_WITH_FOLLOW_UP | 46209359369 success |
| #558 | HAMCP-547, `get_statistics` | dc9f3dbc, d6587b37 | Cursor r1 READY_WITH_FOLLOW_UP | 46217161860 success |
| #560 | HAMCP-535, `get_audit_log` structured refusals | 6ba99618, 77d86c35 | Cursor r1 READY | 46217755009 success |
| #559 | HAMCP-444, dashboard rule profile | 977c1ee8, c277914b | Cursor r2 READY on the HAMCP-444 branch; the option B delta verified by the architect (relayed) | 46221430494 success |
| #562 | HAMCP-562, HAMCP-209 check masks (tests only) | 708a83c5, 8810782e | Cursor r1 READY | 46221807607 success |
| #561 | HAMCP-548, dashboard ceiling of 55,000 bytes | 57b3ceb9, 7a38a05b | Cursor r1 READY_WITH_FOLLOW_UP | 46225088117 success |
| #557 | HAMCP-446, trace summary view | f8088caf, 20d67440 | Cursor r1 CHANGES_REQUIRED; the correction is tests only, each shown to kill its mutant, with no delta rereview (architect, relayed) | 46224835986 success |
| #556 | HAMCP-551, timer and counter settings | 1e24690b, 675d929b | Cursor r1 READY_WITH_FOLLOW_UP | 46228285555 success |
| #565 | HAMCP-528, five list tools paged; cursor-free audit | 2b252f99, b9175ac6 | Cursor r1 READY_WITH_FOLLOW_UP | 46230821413 success |
| #564 | HAMCP-546, watch lifetime, eviction order and notice | bbe787de, 4788a0cc | Cursor r1 READY_WITH_FOLLOW_UP; r2 CHANGES_REQUIRED (R2-001 and R2-002, missing tests), closed by the architect (relayed) | 46235665007 success |
| #555 | HAMCP-346, six more helper types, increment 1 (dormant) | 5a4d9275, 3f6e8e04 | Codex r2 CHANGES_REQUIRED: R1 resolved; R2's open part closed by Josh's Q10 b decision, his exception to R1 (relayed) | 46271685910 success |
| #567 | HAMCP-546, condition-blocked watch capture | a7a88072, d06e5379 | Cursor r2 READY_WITH_FOLLOW_UP | 46268483575 success |
| #563 | HAMCP-547, `get_state_runs` | 20c8c048, 5348a80c | Cursor r1 CHANGES_REQUIRED; r2 READY_WITH_FOLLOW_UP | 46274847131 success |
| #566 | HAMCP-563, undo bound to the verified fingerprint | 09995c00, c67d69f5 | Codex r1 BLOCKED on acceptance evidence only, "No material source defect found"; Josh's Q11 answer (relayed) | 46275947295 success |
| #568 | HAMCP-549, merge of `main` ca0f8bdc (#551) and IR-2120-001 | ac7ca7cb, cb67bcf0 | no independent review; the delta verified by the architect (relayed) | 46282935194 success |
| #569 | HAMCP-552, signing-readiness lane | c74009cc, c777db54 | Cursor r1 CHANGES_REQUIRED (one High, fixed); r2 READY | 46292078881 success |
| #571 | HAMCP-568, cancel-window tests (tests only) | ff0099c5, 95162cf7 | Cursor r1 READY | 46299806427 success |
| #570 | HAMCP-569, release docs (docs only) | 83487162, 2817c92a | Cursor r1 READY_WITH_FOLLOW_UP on 4eebc502; its three Lows fixed in b4839492, and 83487162 adds the HAMCP-568 limitation; the delta checked by the architect, with no r2 (relayed) | 46300038168 success |

#570's merge commit 2817c92a is the final release head.

**Integration review.** Cursor reviewed the release branch on c67d69f5
(base 9926c7da): READY_WITH_FOLLOW_UP, with one Low, IR-2120-001, fixed in
#568. Josh approved that review (relayed). #568 to #571 landed after it and
change no runtime file: #568 is docs and a doc-pin test, #569 is lane
scripts, CI mappings and tests, #570 is docs and #571 is tests.

**Runtime changes.** Between `main` at ca0f8bdc and the release head
2817c92a, 58 protected files changed: 57 under
`hass_mcp_engineering_beta/ha_mcp_engineering/` and `config.yaml`. Each came
in through the item pull request #572 names for it, under that pull
request's named protected authorization, and was declared to the Evidence
run with `-AuthorizedProtectedPath`, one exact file each. #572 lists every
file with its pull request. #562, #568, #569, #570 and #571 change no
protected file. There is no change to `.github/`, `.release/`,
`hass_mcp_admin/`, `repository.yaml`, `.coderabbit.yaml`, `upstream-trust/`,
`ci/support-window.yaml`, `support_window.py` or the Dockerfile.

**Release head.**
- `2.4.2-beta.16` is materialized on `release/2.12.0` (#552). On 2817c92a,
  against `main` ca0f8bdc, the release transition checks passed
  (`validate_addon_metadata.py --base-ref origin/main`,
  `promote_next_release.py --validate-transition 2.4.2-beta.15
  2.4.2-beta.16` and `validate_promotion_candidate.py
  --require-materialized`), and document resolution is `exact` for this
  document.
- **Evidence tier: passed** on the final release head 2817c92a (base `main`
  ca0f8bdc), 2026-11-29 14:01-14:56 CST. It ran
  `check.ps1 -Tier Evidence -Parallel 4 -BaseRef origin/main` with
  `-AuthorizedProtectedPath` for the 58 protected files, under a 3 GiB
  memory cap. 15,800 tests ran once and 21 were skipped, in 11 shards, and
  every other step passed. `validation.json` sha256
  `8f0405c5c32a93b3eb387468ec106d6b914a82f4d64ab980447b2edec0d2102d`.
- **Readiness sweep: ready, 3 of 3.** `scripts/release_readiness.py
  --head 2817c92a… --core-run 46304565234` returned rc 0: the support
  window (Core 2026.11.3 with ha-mcp 9.2.0), the contract matrix, on the
  full-tier run Josh dispatched (section 2, relayed), and Core evidence, on
  #572's own `core-release-evidence.yml` run 46304565234 (`success`), whose
  coverage and fixture proved Core 2026.11.3.
- **Exact-version gates (F2).** The new runtime version literals fall inside
  the support window: `dashboard_analysis/rules.py` maps the frontend
  commits for Core 2026.11.0 and 2026.11.3, and `statistics_read/native.py`
  uses the `core-2026.11.3` read-contract label, as
  `history_slices/native.py` does. `tests/test_version_gate_lint.py`
  (HAMCP-456) ran in the Evidence run above and in CI.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Passed.** Release pull request #572 (`release/2.12.0`
at 2817c92a into `main` at ca0f8bdc):
- CI 46304565205 (`pull_request`, 2817c92a): `success` at 14:24 CST, 21 of
  21 jobs. Core evidence 46304565234 (`pull_request`, 2817c92a): `success`
  at 14:23 CST. Policy locks 46304565343 and 46309514936, both on 2817c92a:
  `success`. GitHub's check rollup for #572 showed 42 successful and 4
  skipped, none failed.
- Full-tier CI 46305812609 (`workflow_dispatch` on `release/2.12.0` at
  2817c92a, run by Josh, relayed): `success` at 14:40 CST, 22 of 22 jobs,
  among them `validate`, Real HA `ha-2026-11-3` (current) and `ha-2026-11-0`
  (rollback).
- The head carries two `validate` checks, 141482468322 from the pull
  request run and 141486966707 from the dispatch.
  `scripts/validate_ci_provenance.py` accepts the dispatch's as the extra
  check (HAMCP-521).

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.**
- The Ready action on #572 (`jeter-1`, 2026-11-29 at 15:15 CST) started the
  head-bound merge workflow, run 46311133406 (`success`). It merged #572 at
  15:16 CST as `main` 7508887230e02f385ab5847f8d076e218bd96c2b, with parents
  ca0f8bdc and 2817c92a; its tree is 2817c92a's.
- Workflow run 46311225538 ("Publish reviewed Engineering release",
  `success`, 15:16-15:46 CST, 32 of 32 jobs) published that commit:
  - version image `ghcr.io/jeter-1/hass-mcp-engineering-beta:2.4.2-beta.16`;
  - commit image
    `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-7508887230e02f385ab5847f8d076e218bd96c2b`;
  - OCI manifest digest
    `sha256:ce9a8fc7724fd52d55ae4abd0661c1b9191cb1c9542d353f13527e201e011c24`,
    built 2026-11-29T21:40:18Z, not dirty;
  - annotated tag `v2.4.2-beta.16` at 75088872;
  - a GitHub pre-release, published at 15:46 CST.
- The publication watchdog, run 46314040393 (`success`, started by the
  publish run), found `main` at 75088872 advertising 2.4.2-beta.16 with
  every platform present.
- Deploying it was Josh's separate decision (section 4).

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. Josh approves each step, and the final release pull request states
which steps are reads.

**Ran on 2026-11-29.** The result is recorded at the end of this section.

1. **Identity.** `server_info` and `get_server_health` report:
   - `2.4.2-beta.16`;
   - the merged release SHA as build SHA;
   - `build_dirty: false`;
   - `home_assistant.version` and
     `home_assistant_core_authority.observed_core_version` `2026.11.3`, with
     `identity_agreement` true, and `upstream_server_version` `9.2.0` from
     the read gateway and `upstream_dashboard`.
2. **Item checks.** Reads only, in one Engineering process, since signed
   cursors, read slots and the trace-watch counters are per process:
   - **HAMCP-547, statistics.** A `get_statistics` read of one statistic id
     over a short window reports per-series `types`, a `bounds` object
     (`planned_rows`, `row_ceiling`, `core_commands`), `provider`
     `engineering` and `fallback` `none`.
   - **HAMCP-547, state runs (live parity, Q6 a).** On one real entity, over
     a history window longer than 7 days so that at least one slice seam
     falls inside it, `get_state_runs` with `source` `history` and one state
     reports a `matched_seconds` and a `run_count` that agree with the
     durations worked out from `get_history_slices` rows for the same
     entity, window and state. The probe includes a seam: a run that crosses
     a slice boundary is counted once, as one run. A partial reply names its
     `partial_reasons`. Any difference is recorded with both replies.
   - **HAMCP-446.** `get_automation_trace` on one stored run, with no
     `view`, returns the summary (trigger, branches and one row per step, no
     variable values, service data or configuration); the same run with
     `view="full"` returns the full body.
   - **HAMCP-546, lifetime and notice.** `set_automation_trace_watch` with
     `action` `list` reports `limits.default_duration_hours` 168, and each
     watch row reports `warning_window_hours`, `ring_size` and
     `ring_size_source`; `get_server_health` reports
     `trace_watches.watch_notice`.
   - **HAMCP-528.** One of the five new paged lists (for example
     `list_dashboards`) is followed to its end: each page has `returned`,
     `total`, `has_more`, `next_cursor` and `page_limit_reason`; the pages'
     `returned` values add up to `total`, and no row repeats. A
     `get_statistics` call with a cursor that is not a string is refused
     with "Invalid cursor argument.", and its audit record has the shared
     rejected shape (`argument_fields` `["cursor"]` and `validation`
     `rejected`), with no flag and no value. An admitted call's audit
     record holds `cursor_present`, never the cursor.
   - **HAMCP-535.** `get_audit_log` with `summary="yes"` returns `isError`
     false, `success` false, `error_code` `validation_failure`,
     `details.field` `summary` and `details.reason` `not_a_boolean` (in
     2.4.2-beta.15 this was a tool error).
   - **HAMCP-551.** `get_helper_settings` with `domains` `["timer",
     "counter"]` lists the stored timers and counters, a timer with
     `duration` and `restore`, a counter with `initial`, `minimum`,
     `maximum`, `step` and `restore`.
   - **HAMCP-444.** `dashboard_integrity_analysis` of one storage dashboard
     on Core 2026.11.3 reports the mapped `frontend_commit` and
     `default_rules_applicable` true.
   - **HAMCP-346, dormant.** A `create_configuration_plan` request for one
     `counter` edit is refused at plan time with
     `pending_signed_registry_admission`, and no plan is stored. This step
     is a refused request, not a read; Josh approves it separately or skips
     it.

   Not checked live; the offline tests cover them: HAMCP-543 page reasons,
   HAMCP-539 (it needs a configured secret path), the HAMCP-548 ceiling and
   plan-store refusals, HAMCP-563, the HAMCP-546 eviction order, the
   HAMCP-546 condition flag (setting it changes what a downgrade keeps; see
   Rollback), the HAMCP-528 cursors on the other four lists, the
   `get_statistics` window refusals, and HAMCP-562.

   There are no lifecycle steps.
3. **Tool catalog.** A fresh `tools/list` lists 117 tools, or 118 with the
   optional `ha_config_get_yaml` enabled: 91 Engineering (66 native and 25
   canonical) and 26 delegated reads, or 27 with that tool, including
   `get_statistics` and `get_state_runs`.

PASS needs every check. If a step fails, record the response in the release
task. Whether to roll back is Josh's decision.

### Result: accepted by Josh

HA Admin ran this stage on 2026-11-29 and reported at 17:50 CST, after Josh
deployed the release (first start at about 17:39 CST). It ran from a private
read block whose reads are numbered differently from the steps above; the
results below are grouped by step. The values are HA Admin's report as the
architect relayed it, with the architect's check. The architect holds the
full report, and the author of this record did not observe the values. Only
closed fields and counts are recorded here.

- **Before the first start.** All three recovery copies came before the
  first start:
  - an audit export from 2.4.2-beta.15, 16:06-16:08 CST, 224 records,
    complete;
  - a Home Assistant backup at 17:27:46 CST. Core labels it partial, not
    the full backup the Rollback below assumes: it holds the Home Assistant
    configuration and database, all 15 add-ons (Engineering included) and
    `ssl`, but not `media` or `share`. The architect reads it as sufficient
    for an Engineering rollback, since it holds everything Engineering
    writes, and the VM snapshot covers the rest;
  - a VM snapshot at 16:12:33 CST, from the Proxmox admin agent's report
    (HA Admin did not see it).
- **Identity and catalog (steps 1 and 3).** Passed. The running process is
  bound to 75088872, build time 2026-11-29T21:40:18Z, not dirty. The
  catalog listed 118 tools, 91 Engineering and 27 delegated, with the
  optional `ha_config_get_yaml` enabled. The Core authority withheld the
  new helper profile (`core.storage_collection_helper_configuration_operation`)
  with `positive_authority_missing`, as expected before signing.
- **Item checks (step 2).**
  - **HAMCP-547, statistics.** The inventory and a one-statistic read
    passed.
  - **HAMCP-547, state runs (live parity, Q6 a).** Passed. `get_state_runs`
    and the runs worked out from `get_history_slices` agreed: 109 runs,
    2055 matched seconds, and the same five longest runs. Both tools take
    times to the millisecond only, so an exact hit on a stored change with
    sub-millisecond digits is not possible. At the nearest millisecond both
    tools were correct in the three seam cases: a run starting on the
    `get_state_runs` seam, a change on a `get_history_slices` seam, and
    the HAMCP-565 first-slice case.
  - **HAMCP-446.** The summary view, the full view and both refusals
    passed.
  - **HAMCP-551.** Helper settings passed, and every stored initial matched
    the recorded expectations.
  - **HAMCP-528.** Paging passed. The audit records passed: a string cursor
    refused at decode carries `cursor_present` true, and a refusal at schema
    validation has the shared rejected shape.
  - **HAMCP-535.** `summary=true` with a cursor returned the structured
    refusal; passed.
  - **HAMCP-444.** Passed: the default rules apply on Core 2026.11.3.
  - **Dashboard sizes.** Three of six storage dashboards were read; all
    passed.
  - **HAMCP-346, dormant.** Passed: the helper edit plan request was
    refused before signing, as this step expects.
  - **Startup and lifecycle (health).** Passed.
- **Not established live.**
  - HAMCP-546: the trace-watch steps were skipped, so the lifetime, the
    lapse notice and `trace_watches.watch_notice` were not checked live.
  - HAMCP-548: the 55,000-byte cap step was skipped; it creates a plan and
    is not a read.
  - HAMCP-528: this client cannot send a non-string cursor, so the "Invalid
    cursor argument." refusal was not sent live.
  - HAMCP-535: this client cannot send `summary="yes"`, so that refusal was
    not sent live.
  - The sizes of the other three storage dashboards.
- **Follow-ups (outside acceptance).** These go to next-release triage as
  register rows or notes:
  - HAMCP-570 (Low): `get_history_slices` refuses a microsecond timestamp
    with `details.exception_type` `"ValueError"`, an internal class name in
    a client reply. The shared error mapping does this for every tool.
  - HAMCP-565: because the tools take millisecond times only, the
    first-slice residual needs a stored row with zero sub-millisecond
    digits exactly 1 ms before the window start. That is rarer than first
    stated.
  - `governance.f3.manual_review_count` is 1. HA Admin's follow-up read
    listed two historical manual-review tasks: a configuration plan from
    2026-09-27 (`f3_sequence_incomplete`) and a dashboard plan from
    2026-10-31 (`dispatched_task_has_no_readback_reconciler`). Josh
    acknowledged both as historical on 2026-11-03 (relayed). Neither was
    written by this release. `active_conflict_hold_count` and
    `nonterminal_execution_count` are 0, so no hold is live. The count
    covers F3 execution records only; why it is 1 against two listed tasks
    was not resolved.
  - `list_change_plans` still cannot show four older plans
    (`policy_snapshot_mismatch`), as before this release.
- **Reviewer family.** HA Admin, the architect and the author of this
  record are all Claude models. No reviewer from another model family
  observed the installed run, and the architect did not re-read it live.
- **Result.** PASS WITH NOTES, with no FAIL (the architect's check).
  Accepted by Josh on 2026-11-29 at 18:06 CST: he answered "1 yes" to the
  architect's question "Accept 2.12.0?"; the architect relayed it.

## Rollback

Rollback is restore-first. The target is 2.4.2-beta.15 (tag
`v2.4.2-beta.15`, commit 0d322932d1d11b813ee3bac7be0881fae4493786, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-0d322932d1d11b813ee3bac7be0881fae4493786`),
with ha-mcp 9.2.0, reached only by restoring the full Home Assistant backup
or the VM snapshot taken before the deploy. An in-place downgrade is not
supported. Restoring removes the stored plans and the audit log written
since the backup, so export `get_audit_log` first. If
`include_condition_failures` has been used on a trace watch, a 2.11.0 store
resets the trace-watch sidecar; see the release notes' Rollback section for
that sentence and the persisted-format details. Whether to restore, and
which, is Josh's decision.

## After signing (2026-11-29)

- Core registry sequence 20 (registry@6c6c74aa, journal sha256 3571e7c5…8172) extends Core 2026.11.3 with `core.storage_collection_helper_configuration_operation` (HAMCP-346). It is signed for 2026.11.3 only: Josh decided there will be no 2026.11.0 extension, so on 2026.11.0 helper configuration edits stay refused (fail-closed). main's CI trust root moved to sequence 20 in #575.
- Activation on 2.4.2-beta.16: after an add-on restart, sequence 20 was accepted, nothing was withheld, and the disposition was admitted_compatible. (Installed observation by HA Admin, relayed; not by the author.)
- Governed helper edits, the first live use: two input_select helpers each had their stored `initial` removed. Each plan changed only `initial`. Josh approved both in the panel, with principal separation enforced. Both tasks ended succeeded_verified with one dispatch each, and the read-back matched.
- Restart test: across a Home Assistant restart, both helpers kept their pre-restart values and `initial` stayed absent. PASS.
- F066 is closed: the input_boolean initials were cleared on 2026-11-28, and the input_select initials on 2026-11-29.
- Follow-up: HAMCP-571 (Low, 2.13.0), a class test for `upstream-trust/evidence/`.
