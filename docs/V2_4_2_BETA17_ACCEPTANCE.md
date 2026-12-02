# Engineering 2.4.2-beta.17 acceptance

**Status: released.** This contract covers the 2.13.0 build, released as
2.4.2-beta.17. It follows 2.4.2-beta.16 (the 2.12.0 build, HAMCP-549,
#572). Its content landed through item pull requests into the
`release/2.13.0` integration branch, and release pull request #598 carried
it to `main`. Sections 1 to 4 are recorded below. Josh deployed it and
accepted the installed release on 2026-12-02 (section 4).

See also the release notes:
[`V2_4_2_BETA17_RELEASE_NOTES.md`](V2_4_2_BETA17_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.17`, following 2.4.2-beta.16. Josh approved
the 2.13.0 decision sheet on 2026-11-30, including opening 2.13.0 at this
version; the value is authorized on the 2.13.0 release path only. "2.13.0"
names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.16 (#572),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.17 is materialized once on `release/2.13.0`, created from `main`
at 3cbbda7f, and item pull requests carry no version change of their own
(#580).

The release is materialized in all three version authorities, with no staged
declaration left. It was published on 2026-12-01 (section 3), then
deployed and accepted on 2026-12-02 (section 4).

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item was reviewed in its own pull request into `release/2.13.0`, except
HAMCP-572, which was reviewed and merged into `main` by #578 (877824fb) and
reached `release/2.13.0` when #579 (02d35df2) merged `main` into it. The
State column names each item's merge and its tests. Release pull request
#598 binds their evidence (section 1).

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-567 | Read-coverage code citations by file and unique anchor | landed, #576 (2be31d84); `tests/test_read_coverage_matrix.py`, `tests/read_coverage_inventory.py` |
| HAMCP-537 | Design revision 3 (docs only) | landed, #577 (73aed21f) |
| HAMCP-572 | Publication skip for a moved-base merge with no release transition | landed, #578 to `main` (877824fb), #579 into `release/2.13.0` (02d35df2); `tests/test_publication_handoff.py` |
| HAMCP-573 | Version declaration | landed, #580 (0c827e0e) |
| HAMCP-307 | Projected inventory reads for large houses | landed, #581 (d0af32cc); `tests/test_inventory_projection.py`, `tests/test_dashboard_analysis_transport.py`, `tests/test_automation_baseline_transport.py` |
| HAMCP-565 | History slice start seam | landed, #583 (3e50d023); `tests/test_hamcp565_seam_class.py`, `tests/test_hamcp511_native_history_slices.py` |
| HAMCP-566, HAMCP-571 | Trace-watch store-and-evict audit; committed Core evidence pinned to the journal | landed, #584 (6bf0b466); `tests/test_hamcp566_trace_audit_class.py`, `tests/test_hamcp571_core_evidence_files.py` |
| HAMCP-482 | Integrity analysis of scripts and templates | landed, #585 (0bb652d8); `tests/test_hamcp482_integrity_scripts_templates.py` |
| HAMCP-541 | Field-parity matrix, pairs 1 and 2 (tests only) | landed, #587 (77e5f1c1); `tests/test_hamcp541_parity_matrix.py` |
| HAMCP-537 | Configuration file reader, unwired (PR 1) | landed, #588 (5f817a8f); `tests/test_hamcp537_config_files.py` |
| HAMCP-583 | History-slices descriptions of the HAMCP-565 reads | landed, #589 (1e9b2b3e); `tests/test_hamcp583_history_slice_disclosure.py` |
| HAMCP-570 | Closed error names and reasons; microsecond times | landed, #586 (622f45ee); `tests/test_hamcp570_reason_class.py` |
| HAMCP-570 | Release tip fix for the class pins (Q25 a) | landed, #590 (58a0dabe); `tests/test_hamcp537_config_files.py` |
| HAMCP-555 | Audit log read past rotation | landed, #591 (1ac0ddc2); `tests/test_hamcp555_audit_rotation_class.py` |
| HAMCP-568 | Cancellation not reported as an internal error | landed, #582 (53548cd2); `tests/test_hamcp568_caller_cancel_class.py` |
| HAMCP-577 | Logbook name filter keeps rows matched by line name | landed, #592 (44ad528b); `tests/test_hamcp577_logbook_name_class.py`, `tests/test_logbook_bounds.py` |
| HAMCP-578 | `entity_category` on registry rows | landed, #594 (0be6878c); `tests/test_hamcp578_entity_category_class.py` |
| HAMCP-541 | Native `get_entity` local times; `get_automation_config` by entity_id | landed, #595 (de1ea8ac); `tests/test_hamcp541_native_q19a_class.py`, `tests/test_hamcp541_parity_matrix.py` |
| HAMCP-389 | Dropping a removed watch's snapshots; stuck-watch signal | landed, #596 (035b1e59); `tests/test_hamcp389_drop_watch_snapshots.py` |
| HAMCP-537 | Native secret-safe configuration bodies for search (PR 2) | landed, #593 (a0d22eac); `tests/test_hamcp537_wiring.py`, `tests/test_hamcp537_differential.py`, `tests/test_hamcp537_config_files.py`, `docs/evidence/hamcp537/` |

HAMCP-564, approved for this build only if HAMCP-565 needed it, did not
land.

## 1. Source and offline acceptance

**Recorded.** Scope and authority come from the 2.13.0 decision sheet Josh
approved (release target, above), and the named owner decisions relayed for
single items, as the release notes describe. Each item pull request's body
carries its owner decision and scope, its validation tier, its tests and
its review record, and a security section where the change needs one.

Release pull request #598 binds each item's merged head, merge commit and
head CI run (table below). The review rounds are summarized from #598, which
took them from each item pull request and the review copies under
`~/handoffs/architect/reviews/`. The Cursor rounds ran `grok-4.7-xhigh-fast`
on the hardened review launcher; the Codex rounds ran `gpt-6-astra` at high
effort in a read-only sandbox. Cursor and Codex are non-Claude reviewers.
The architect's and the orchestrator's checks are Claude self-family
checks, not independent review. "Relayed" marks a decision of Josh's or a
check by the architect, as the architect relayed it.

| PR | Scope | Merged head, merge | Reviewer and final round | CI on the merged head |
| --- | --- | --- | --- | --- |
| #576 | HAMCP-567, read-coverage citations by file and anchor | fcb7add6, 2be31d84 | Cursor r1 READY | 46541969995 success |
| #577 | HAMCP-537, design revision 3 (docs only) | 33390839, 73aed21f | Cursor r1 CHANGES_REQUIRED; r2 READY | 46545330923 success |
| #579 | HAMCP-573, merge of `main` 877824fb (#578, HAMCP-572) | 547cf916, 02d35df2 | no separate review: it brings reviewed `main` content, and the integration review covers the branch | 46564099650 success |
| #580 | HAMCP-573, the 2.4.2-beta.17 declaration | 29fabd2d, 0c827e0e | Cursor r1 CHANGES_REQUIRED; r2 READY | 46568952981 (attempt 2) success |
| #581 | HAMCP-307, projected inventory reads | d79e8045, d0af32cc | Cursor r1 CHANGES_REQUIRED; r2 READY | 46578737785 success |
| #583 | HAMCP-565, history slice start | 487311be, 3e50d023 | Cursor r1 CHANGES_REQUIRED; r2 READY_WITH_FOLLOW_UP | 46591657136 success |
| #584 | HAMCP-566 and HAMCP-571, one audit list per snapshot; committed Core evidence | 2ae29e31, 6bf0b466 | Cursor r1 READY_WITH_FOLLOW_UP | 46584800025 success |
| #585 | HAMCP-482, integrity reads scripts and templates | 9124f379, 0bb652d8 | Cursor r1 CHANGES_REQUIRED; r2 CHANGES_REQUIRED (R2-01 High, a test gap), closed by the test-only commit 9124f379, verified by the orchestrator; no r3 | 46594464370 success |
| #587 | HAMCP-541, field-parity matrix (tests only) | 15420992, 77e5f1c1 | Cursor r1 READY | 46594096763 success |
| #588 | HAMCP-537 PR 1, configuration file reader, unwired | 843bff51, 5f817a8f | Cursor r1 CHANGES_REQUIRED; r2 CHANGES_REQUIRED (R2-01 High, a test gap), closed by the orchestrator's verification of the test-only commit 843bff51, per Josh's Q23 a (relayed); no r3 | 46644831833 success |
| #589 | HAMCP-583, `get_history_slices` text | f0a246e7, 1e9b2b3e | Cursor r1 CHANGES_REQUIRED; r2 READY_WITH_FOLLOW_UP | 46651238302 success |
| #586 | HAMCP-570, closed error names; microsecond times | a0098238, 622f45ee | Cursor r1 READY_WITH_FOLLOW_UP; r2 READY_WITH_FOLLOW_UP | 46653674937 success |
| #590 | HAMCP-570, release tip fix (Q25 a) | 779435be, 58a0dabe | Cursor r1 READY | 46666543800 success |
| #591 | HAMCP-555, audit log rotation | e47c799d, 1ac0ddc2 | Cursor r1 READY_WITH_FOLLOW_UP; r2 READY_WITH_FOLLOW_UP | 46694736644 success |
| #582 | HAMCP-568, cancellation | 1284ce57, 53548cd2 | Cursor r1 READY; r2 READY | 46722138837 success |
| #592 | HAMCP-577, logbook name filter | fff72fb6, 44ad528b | Cursor r1 CHANGES_REQUIRED; r2 READY | 46726943707 success |
| #594 | HAMCP-578, `entity_category` | 86fa2360, 0be6878c | Cursor r1 READY | 46739350766 success |
| #595 | HAMCP-541, native `get_entity` and `get_automation_config` | 8447f5b5, de1ea8ac | Cursor r1 CHANGES_REQUIRED; r2 READY | 46751884943 success |
| #596 | HAMCP-389, `drop_snapshots`; stuck watches | da200ffd, 035b1e59 | Cursor r1 READY_WITH_FOLLOW_UP on ff9146fc, with no correction by Josh's Q30 a (relayed); R1-001 became HAMCP-585 (2.14). da200ffd is ff9146fc plus a merge of the release tip de1ea8ac | 46759993119 success |
| #593 | HAMCP-537 PR 2, native bodies for `ha_search` | f15d566a, a0d22eac | Codex (security control) r1 and r2 CHANGES_REQUIRED; r3 BLOCKED on evidence only (its read-only sandbox could not run a mutation), closed by Josh's Q28 a, Q29 c and Q31 a′ (relayed); the integration review r1 ran the Q31 a′ mutation | 46771107991 success |
| #597 | HAMCP-573, release docs (docs only) | 095ed0f1, 6345f4d9 | Cursor r1 READY_WITH_FOLLOW_UP; its one Low, DOC-573-01, fixed in 095ed0f1 and checked by the architect (relayed) | 46783563150 success |

#597's merge commit 6345f4d9 is the final release head. GitHub's record of
the #593 merge lagged after an HTTP 502 on the merge command, so its
`merged_at` reads after #596's; the merge commit a0d22eac is on the branch,
with the pinned head f15d566a as its second parent.

**Integration review.** Josh approved an early Cursor review of the whole
branch (relayed), and the release step added a final one. Both ran with
base `main` 877824fb:
- r0 on 58a0dabe: READY, no findings.
- r1 on the final head 6345f4d9: READY, no findings. It reviewed the delta
  58a0dabe..6345f4d9 and its interactions with the rest of the branch. It
  met Josh's Q31 a′ requirement: in a disposable copy it ran seven
  mutations, and the tests caught each one: the HAMCP-537 R1-01 guard (the
  withheld visibility declaration refusal in `search/config_files.py`)
  forced off, under both YAML loaders, and forced to refuse every
  declaration; section `visible` recording removed; the R1-02 sequence
  merge without `compose()`; the HAMCP-389 `drop_snapshots` filter ignoring
  `watch_id`; the HAMCP-568 caller-cancel check forced off, on all three
  client paths; and the HAMCP-555 rotated audit open forced off. Each
  mutation was restored, and the restored runs passed.

No change followed r1.

**Runtime changes.** Between `main` at 877824fb and the release head
6345f4d9, 46 protected files changed: 45 under
`hass_mcp_engineering_beta/ha_mcp_engineering/` and `config.yaml`. Each came
in through the item pull request #598 names for it, under that pull
request's named protected authorization, and was declared to the Evidence
run with `-AuthorizedProtectedPath`, one exact file each. #598 lists every
file with its pull request. #576, #577, #579, #587 and #597 change no
protected file. There is no change to `.github/`, `.release/`,
`hass_mcp_admin/`, `repository.yaml`, `.coderabbit.yaml`,
`ci/support-window.yaml`, `support_window.py` or the Dockerfile.
`upstream-trust/` gains only the four committed Core evidence files of
HAMCP-571 (#584), under `upstream-trust/evidence/`; the journal is
unchanged. HAMCP-571 is tests and committed evidence, with no runtime
change.

**Release head.**
- `2.4.2-beta.17` is materialized on `release/2.13.0` (#580). On 6345f4d9,
  against `main` 877824fb, the release transition checks passed
  (`validate_addon_metadata.py --base-ref origin/main`,
  `promote_next_release.py --validate-transition 2.4.2-beta.16
  2.4.2-beta.17` and `validate_promotion_candidate.py
  --require-materialized`), and document resolution is `exact` for this
  document.
- **Evidence tier: passed** on the final release head 6345f4d9 (base `main`
  877824fb), on its second run, 2026-12-01 20:43-21:37 CST. It ran
  `check.ps1 -Tier Evidence -Parallel 4 -BaseRef origin/main` with
  `-AuthorizedProtectedPath` for the 46 protected files, under a 3 GiB
  memory cap. 16,180 tests ran once and 21 were skipped, in 11 shards, and
  every other step passed. `validation.json` sha256
  `e59fd3a45fed7a7ac4ac89be01e3091eec547eb294b3a02487c92cde2e483b59`.
- **The first Evidence run failed** on the same head, base and flags,
  2026-12-01 19:47-20:41 CST. 10 of 11 shards passed. Shard 6 had one
  error: `tests/test_hamcp350_startup_readiness.py`,
  `test_secret_path_and_rate_limit_still_apply_after_deadline`, 200 where
  429 was expected. The test empties the rate-limit bucket's tokens but not
  its refill time, so a pause of half a second or more under four parallel
  workers refills a token. Run alone, the test passed 20 of 20 times; its
  file is the same on `main` 877824fb. No code changed between the runs.
  The architect accepted one more run on the same head (relayed).
  HAMCP-587 (2.14) covers this test and two others that empty the bucket
  the same way.
- **Readiness sweep: ready, 3 of 3.** `scripts/release_readiness.py
  --head 6345f4d9… --core-run 46804148062` returned rc 0 at 22:48 CST: the
  support window (Core 2026.11.3 with ha-mcp 9.2.0), the contract matrix,
  on the full-tier run 46809757074 Josh dispatched (section 2, relayed), and
  Core evidence, on #598's own `core-release-evidence.yml` run 46804148062
  (`success`), whose coverage and fixture proved Core 2026.11.3. An earlier
  sweep at 22:01 CST returned 2 of 3: the script takes the head's newest
  `ci.yml` run, which was then #598's pull request run, and that run has no
  rollback lane. HAMCP-588 (2.14) covers that limit.
- **Exact-version gates (F2).** The new runtime version literals fall inside
  the support window, which is unchanged: `search/config_files.py` cites
  its port from Core 2026.11.3, and `capabilities.py`,
  `providers/routing.py`, `search/subcalls.py` and `tools/compatibility.py`
  cite ha-mcp 9.2.0. `tests/test_version_gate_lint.py` (HAMCP-456) ran in
  the Evidence run above and in CI.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Passed.** Release pull request #598 (`release/2.13.0`
at 6345f4d9 into `main` at 877824fb):
- CI 46804148011 (`pull_request`, 6345f4d9): `success` at 22:00 CST, 21 of
  21 jobs. Core evidence 46804148062 (`pull_request`, 6345f4d9): `success`
  at 21:56 CST. Policy locks 46804147957 and 46812535543, both on
  6345f4d9: `success`. GitHub's check rollup for #598 shows 43 successful
  and 5 skipped, none failed.
- Full-tier CI 46809757074 (`workflow_dispatch` on `release/2.13.0` at
  6345f4d9, run by Josh, relayed): `success` at 22:47 CST, 22 of 22 jobs,
  among them `validate`, Real HA `ha-2026-11-3` (current) and `ha-2026-11-0`
  (rollback). An earlier full-tier dispatch on the same head, 46791035532,
  also succeeded, at 20:14 CST.
- The head carries three `validate` checks, all `success`: 143206286774
  from the pull request run, and 143161515885 and 143225457240 from the two
  dispatches. The merge run (section 3) checked them with
  `validate_ci_provenance.py` before it merged and accepted all three
  (`status` `success`, HAMCP-521), along with `policy-workflow-lint`.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.**
- The Ready action on #598 (`jeter-1`, 2026-12-01 at 22:58 CST) started the
  head-bound merge workflow, run 46813732057 (`success`). It merged #598 at
  22:59 CST as `main` db4555ad3db8a2daba356cc7bf29183f9f1c0dbd, with parents
  877824fb and 6345f4d9; its tree is 6345f4d9's.
- Workflow run 46813869033 ("Publish reviewed Engineering release",
  `success`, 23:00-23:26 CST, 32 of 32 jobs) published that commit:
  - version image `ghcr.io/jeter-1/hass-mcp-engineering-beta:2.4.2-beta.17`;
  - commit image
    `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-db4555ad3db8a2daba356cc7bf29183f9f1c0dbd`;
  - OCI manifest digest
    `sha256:04cc8dee86c9e3f8f07cd1adc7289958398758ce1d792300772b625c3dc0592e`,
    for amd64 and arm64, built 2026-12-02T05:20:51Z, not dirty;
  - annotated tag `v2.4.2-beta.17` at db4555ad;
  - a GitHub pre-release, published at 23:26 CST.
- The publication watchdog, run 46817163151 (`success`, started by the
  publish run), found `main` at db4555ad advertising 2.4.2-beta.17 with
  every platform present.
- Deploying it was Josh's separate decision (section 4).

## 4. Installed read-only acceptance (separately authorized, after deploy)

**Ran on 2026-12-02.** The result is recorded at the end of this section.

This stage runs only after Josh separately authorizes deploying this
release. Josh approves each step; every step below is a read except the
optional `drop_snapshots` removal named in step 2.

1. **Identity.** `server_info` and `get_server_health` report:
   - `2.4.2-beta.17`;
   - the merged release SHA as build SHA;
   - `build_dirty: false`;
   - `home_assistant.version` equal to
     `home_assistant_core_authority.observed_core_version`, with
     `identity_agreement` true, and `upstream_server_version` `9.2.0` from
     the read gateway and `upstream_dashboard`.
2. **Item checks.** Reads only, in one Engineering process, since the
   trace-watch counters are per process:
   - **HAMCP-537.** `ha_search` for a word in one automation's actions
     returns that automation with a body match, `metadata.config_bodies`
     `files_as_saved` and `mounted_configuration` in
     `metadata.data_providers`; `list_capabilities` lists
     `mounted_configuration` on the `ha_search` row. No reply carries
     `automation_subcall_incomplete`, `script_subcall_incomplete` or
     `scene_subcall_incomplete` (`helper_subcall_incomplete` can still
     occur and does not fail this check).
   - **HAMCP-541, `get_entity`.** One entity returns
     `last_changed_local`, `last_updated_local` and `last_reported_local`
     next to the UTC values, and `metadata.home_assistant_timezone`.
   - **HAMCP-541, `get_automation_config`.** One UI automation read by its
     entity_id returns the structured envelope (`success`, `data`,
     `metadata`), `metadata.automation_id` and `metadata.config_source`
     `stored`.
   - **HAMCP-578.** `list_entity_registry` rows carry `entity_category`.
   - **HAMCP-577.** `get_logbook` with `name` over a short window reports
     `filter.match_basis`
     `casefold_substring_of_current_entity_id_or_friendly_name_or_line_name`.
   - **HAMCP-555.** `get_audit_log` with `summary=true` reports `scope`
     `retained_audit_files`.
   - **HAMCP-389.** `set_automation_trace_watch` with `action` `list`
     reports `oldest_held_at`, `recent_protected_count` and `stuck` on each
     watch row; `get_server_health` reports `stuck` and `stuck_count`.
     `stuck` is true only for a watch at its full quota of 20 snapshots
     with refused runs (`recent_protected_count` above 0) in the last hour
     of the current process. Just after Engineering starts, `stuck` false
     with `recent_protected_count` 0 on a full watch is not established
     either way and does not fail this check; the check is that the fields
     are present.
   - **HAMCP-482.** `configuration_integrity_analysis` reports a script
     coverage row and a template coverage row that is not `not_supported`.
     The script row is `partial` when any script evidence was read and
     `failed` when none was; it is never `complete`, and `partial` passes
     this check.
   - **HAMCP-307.** `dashboard_integrity_analysis` of one storage dashboard
     completes without `structural_limit`.
   - **HAMCP-565.** `get_history_slices` of one entity over a window that
     starts inside its history reports `state_at_window_start`.
   - **HAMCP-570.** `get_history_slices` with `start` `"not-a-time"` is
     refused before any read: `error` `InvalidRequest`, `error_code`
     `invalid_request` and `details` `{"reason": "invalid_arguments"}`, with
     no Python class name in the reply.

   Not checked live; the offline tests cover them: the HAMCP-537 refusals
   (blueprint, deadline, merge expansion) and secret non-interference,
   the other HAMCP-570 error names and reasons, the HAMCP-565 1 ms seam, HAMCP-568,
   HAMCP-566, HAMCP-571, HAMCP-567, HAMCP-572 and HAMCP-583.
   `remove` with `drop_snapshots: true` (HAMCP-389) deletes Engineering-local
   snapshots, so it is not a read; Josh approves it separately or skips it.

   There are no lifecycle steps.
3. **Tool catalog.** A fresh `tools/list` lists 117 tools, or 118 with the
   optional `ha_config_get_yaml` enabled: 91 Engineering (66 native and 25
   canonical) and 26 delegated reads, or 27 with that tool, unchanged from
   2.4.2-beta.16.

PASS needs every check. If a step fails, record the response in the release
task. Whether to roll back is Josh's decision.

### Result: accepted by Josh

HA Admin ran this stage on 2026-12-02 and reported at 01:03 CST, after Josh
deployed the release (first start at about 00:57:35 CST). It ran from a
private read block of 14 numbered reads, which cover the steps above in a
different order: read 1 is identity and catalog, reads 2 to 11 and 13 are
the item checks, read 12 is a spare that was not used, and read 14 repeats
the catalog at the end. The values are HA Admin's report as the architect
relayed it, with the architect's check. The architect holds the full report,
and the author of this record did not observe the values. Only closed fields
and counts are recorded here.

- **Before the first start.** All three recovery copies came before the
  first start:
  - an audit export from 2.4.2-beta.16, 00:40-00:42 CST, 709 records;
  - a Home Assistant backup, done by 00:48 CST. Josh reports it as full;
    Home Assistant's own label for it differs;
  - a VM snapshot completed at 00:56:12 CST, from the Proxmox admin agent's
    report (relayed), about a minute and a half before the first start.
- **Results.** Every read passed except read 10, which is "not
  established" by design (below); read 12 was the unused spare.
  - **Identity and catalog (steps 1 and 3, reads 1 and 14).** Passed. The
    catalog listed 118 tools, with the optional `ha_config_get_yaml`
    admitted, and read 14 matched read 1. The read gateway reports
    `upstream_server_version` 9.2.0.
  - **Item checks (step 2).** HAMCP-537, both HAMCP-541 checks, HAMCP-578,
    HAMCP-577, HAMCP-555, HAMCP-482, HAMCP-307, HAMCP-565 and HAMCP-570
    passed. The HAMCP-570 argument refusal is the first live check of that
    reply shape. HAMCP-307's registry was examined complete, 2,906 entries.
  - **HAMCP-389 (read 10).** The fields are present, so the check passed as
    worded. One watch was at its full quota of 20 snapshots with 0 evicted,
    and `stuck` was not established, as expected right after a start.
- **Notes (none blocks acceptance).**
  - HAMCP-537: the search reply was `partial`, with one `partial_reasons`
    row (`not_searched`, `automation`, `body_not_read`, count 1). One loaded
    automation was searched by name only, because no single matching body
    was found for it in the configuration files. The cause is not
    identified; a read-only follow-up has been asked for.
  - HAMCP-482: script coverage was `partial`, with
    `script_include_not_followed` 2. Template coverage was `partial`, with
    `ui_template_helpers_not_read` 6, the count-only gap already filed. The
    analysis reported 6 findings, `review_required`.
  - HAMCP-389: 6 other trace watches lapsed (expired) just after the
    start. Renewing them is HA Admin's choice. Clearing the
    full watch is a separate write that Josh would approve.
- **Not established live.** The steps' own not-checked list above, and
  read 10's `stuck` true case. The optional `drop_snapshots` removal was not
  run.
- **Reviewer family.** HA Admin, the architect and the author of this
  record are all Claude models. No reviewer from another model family
  observed the installed run, and the architect did not re-read it live.
- **Result.** PASS WITH NOTES, with no FAIL (the architect's check).
  Accepted by Josh on 2026-12-02, relayed by 06:29 CST: he answered "Q32 yes" to the
  architect's question "Accept 2.13.0?"; the architect relayed it.

## Rollback

Rollback is restore-first. The target is 2.4.2-beta.16 (tag
`v2.4.2-beta.16`, commit 7508887230e02f385ab5847f8d076e218bd96c2b, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-7508887230e02f385ab5847f8d076e218bd96c2b`),
with ha-mcp 9.2.0, reached only by restoring the full Home Assistant backup
or the VM snapshot taken before the deploy. An in-place downgrade is not
supported. Restoring removes the stored plans and the audit log written
since the backup, so export `get_audit_log` first. This release adds no new
stored shape; see the release notes' Rollback section for the
persisted-format details. Whether to restore, and which, is Josh's decision.
