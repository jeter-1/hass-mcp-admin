# Engineering 2.4.2-beta.18 acceptance

**Status: released.** This contract covers the 2.14.0 build, released as
2.4.2-beta.18. It follows 2.4.2-beta.17 (the 2.13.0 build, HAMCP-573,
#598). Its content landed through item pull requests into the
`release/2.14.0` integration branch, and release pull request #627 carried
it to `main`. Sections 1 to 4 are recorded below. Josh deployed it and
accepted the installed release on 2026-12-03 (section 4).

See also the release notes:
[`V2_4_2_BETA18_RELEASE_NOTES.md`](V2_4_2_BETA18_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.18`, following 2.4.2-beta.17. On
2026-12-02 Josh answered the 2.14.0 decision sheet "Approve sheet as
recommended"; its item A1 names this version declaration, so the value is
authorized on the 2.14.0 release path only. "2.14.0" names the build, not the
version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.17 (#598),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.18 is materialized once on `release/2.14.0`, created from `main`
at a1d317cb, and item pull requests carry no version change of their own.

The release is materialized in all three version authorities, with no staged
declaration left. It was published on 2026-12-03 (section 3), then
deployed and accepted the same day (section 4).

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item was reviewed in its own pull request into `release/2.14.0`. The
State column names each item's merge and its tests. Release pull request
#627 binds their evidence (section 1).

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-156, 575, 580 | Compatibility design; `caller_id` disclosure; template-helper named gap (docs only) | landed, #601 (efcbccdc) |
| HAMCP-587, 588, 589, 593 | Tests and tooling | landed, #602 (08ba2170); `tests/test_hamcp587_bucket_drain.py`, `tests/test_hamcp593_dashboard_row_risk_matrix.py`, `tests/test_release_readiness.py` |
| HAMCP-590 | Version declaration | landed, #603 (b12b244f) |
| HAMCP-463 | Alarmo per-read shape checks | landed, #604 (6d76f6b0); `tests/test_hamcp463_alarmo_shape_checks.py` |
| HAMCP-596 | `body_id_withheld` in `ha_search` | landed, #605 (3208e55d); `tests/test_hamcp596_body_id_withheld.py` |
| HAMCP-592 | Class A parity matrices, pairs A1-A9 (tests only) | landed, #606 (3b2563a2); `tests/test_hamcp592_parity_matrix.py` |
| HAMCP-591, HAMCP-445 | Native `list_scenes`, `list_labels`, `list_categories`, `list_groups` | landed, #607 (3abc0729); `tests/test_hamcp591_native_lists.py`, `tests/test_hamcp591_native_registry_lists.py`, `tests/test_hamcp591_search_unchanged.py` |
| HAMCP-576, 585, 595, 574 | `get_state_runs` first slice; `drop_snapshots` audit; persisted `stuck`; `approval_effect` | landed, #608 (da36402c); `tests/test_hamcp576_state_runs_first_slice.py`, `tests/test_hamcp585_trace_audit_fields.py`, `tests/test_hamcp595_trace_watch_stuck_persisted.py`, `tests/test_hamcp574_approval_effect.py` |
| HAMCP-594 | `view` and `card_path` slices of `get_dashboard_config` | landed, #609 (00a2e597); `tests/test_hamcp594_dashboard_slice.py`, `tests/test_hamcp594_dashboard_audit_fields.py` |
| HAMCP-592 | Entity registry lookup (A1); floors view (A7) | landed, #610 (72af06ab); `tests/test_hamcp592_registry_reads.py` |
| HAMCP-586 | CI cache and retries | landed, #611 (c3383066); `tests/test_hamcp586_ci_external_reads.py`, `tests/test_hamcp586_core_evidence_retry.py` |
| HAMCP-592 | Device detail, filters and lookup (A8) | landed, #612 (40354da0); `tests/test_hamcp592_device_reads.py` |
| HAMCP-591 | Native `list_helpers` | landed, #613 (a86a5075); `tests/test_hamcp591_native_helper_list.py` |
| HAMCP-591 | Native `list_dashboard_resources`, `get_assistant_exposure` | landed, #614 (eb497323); `tests/test_hamcp591_native_resources_exposure.py` |
| HAMCP-592 | History and statistics, template envelope, services paging (A2, A3, A9) | landed, #615 (5a748190); `tests/test_hamcp592_history_template_services.py` |
| HAMCP-591 | Native `list_zones`, `list_todo_lists` | landed, #616 (aae1444f); `tests/test_hamcp591_native_zones_todo.py` |
| HAMCP-591 | Native `get_system_health` | landed, #617 (e80be29e); `tests/test_hamcp591_native_system_health.py`, `tests/test_hamcp591_system_health_transport.py` |
| HAMCP-592 | Automation trace paging, sections and entity ids | landed, #618 (fd863a63); `tests/test_hamcp446_trace_path_summary.py`, `tests/test_hamcp508_incomplete_results.py` |
| HAMCP-591 | Native `get_overview` | landed, #619 (87ce9712); `tests/test_hamcp591_native_overview.py` |
| HAMCP-582 | `get_entity` lists; `get_automation_config` enrichment; multi-error validation audit | landed, #620 (22ff1aad); `tests/test_hamcp582_automation_family.py`, `tests/test_hamcp582_validation_audit.py` |
| HAMCP-592 | Native `get_script_config`; native stored script dependency reads; dependency exit sanitizer | landed, #621 (19e4d796); `tests/test_hamcp592_script_config.py`, `tests/test_hamcp592_script_dependency_reader.py`, `tests/test_hamcp592_dependency_exit_sanitizer.py` |
| HAMCP-591 | Visibility-filter disclosure; parity re-check (docs only) | landed, #622 (8f3e2b8b) |
| HAMCP-592 | `get_blueprint` parsed fields and sanitized `data` (A6) | landed, #623 (a6ad5740); `tests/test_hamcp592_blueprint_envelope.py`; the A6 get rows in `tests/test_hamcp592_parity_matrix.py` (path, domain, metadata, inputs and config at parity; name, used_by and yaml_source stay named gaps) |
| HAMCP-530 | Native visibility policy design note (docs only; the policy is not built in 2.14) | landed, #624 (0512c1ad); `docs/HAMCP_530_NATIVE_VISIBILITY_POLICY_DESIGN_NOTE.md` |

Did not land: the retirement of delegated twins (sheet B8), and the
native visibility policy that the HAMCP-530 design note recommends (only
the note landed). Josh chose to keep all nine B8
candidates in 2.14 ("Qp 1"). Design section 15.1 records the label,
category and group twins at full parity with named exclusions; the other
candidates keep named gaps. The retirement goes to 2.15 under HAMCP-601.

## 1. Source and offline acceptance

**Recorded.** Scope and authority come from the 2.14.0 decision sheet Josh
approved (release target, above), and the named owner decisions relayed for
single items, as the release notes describe. Each item pull request's body
carries its owner decision and scope, its validation tier, its tests and
its review record, and a security section where the change needs one.

Release pull request #627 binds each item's merged head, merge commit and
head CI run (table below). The review rounds are summarized from #627, which
took them from each item pull request and the review copies under
`~/handoffs/architect/reviews/`. Every item reviewer, and the integration
reviewer, was Cursor `grok-4.7-xhigh-fast` on the hardened review launcher,
a non-Claude reviewer. No Codex round ran in 2.14. The architect's and the
orchestrator's checks are Claude self-family checks, not independent
review. "Relayed" marks a decision of Josh's or a check by the architect,
as the architect relayed it. CR is CHANGES_REQUIRED and RWF is
READY_WITH_FOLLOW_UP.

| PR | Scope | Merged head, merge | Reviewer and final round | CI on the merged head |
| --- | --- | --- | --- | --- |
| #603 | HAMCP-590, the 2.4.2-beta.18 declaration | 527f59f3, b12b244f | Cursor r1 RWF | 46964556915 success |
| #602 | HAMCP-587, 588, 589, 593, tests and tooling | e47633c4, 08ba2170 | Cursor r1 CR; r2 READY on 7c016809; e47633c4 adds only the #603 tip merge | 46970839809 success |
| #601 | HAMCP-156, 575, 580, compatibility design, `caller_id`, template-helper gap (docs only) | 6e01bba7, efcbccdc | Cursor r1 CR; r2 RWF on 34a99bb5; docs follow-up 6e01bba7 verified by the orchestrator, no r3 | 46978515925 success |
| #604 | HAMCP-463, Alarmo reply-shape checks | 662d23bb, 6d76f6b0 | Cursor r1 CR; r2 RWF (R2-01 Low, a test docstring, disclosed) | 46978677120 success |
| #605 | HAMCP-596, `body_id_withheld` | f7576314, 3208e55d | Cursor r1 READY | 46978863510 success |
| #608 | HAMCP-576, 585, 595, 574 | 1cf71dff, da36402c | Cursor r1 RWF; follow-up 252a7254 verified by the architect (relayed), no r2; 1cf71dff adds the #601 tip merge | 46990102126 success |
| #606 | HAMCP-592, Class A parity matrices (tests only) | e973bdf5, 3b2563a2 | Cursor r1 CR; r2 READY on 10af71e7; e973bdf5 adds only the #601 tip merge | 46988135296 success |
| #610 | HAMCP-592, entity registry lookup, floors view | e07d3d6e, 72af06ab | Cursor r1 CR; r2 READY on 933741f7; test-only CI fix e07d3d6e verified by the orchestrator and the architect | 46998113352 success |
| #612 | HAMCP-592, device detail, filters, lookup | 0a358350, 40354da0 | Cursor r1 CR; r2 READY | 47000472814 success |
| #611 | HAMCP-586, CI cache and retries | d7969658, c3383066 | Cursor r1 RWF; r2 READY | 47004200666 success |
| #615 | HAMCP-592, history, template envelope, services paging | 6417c4ea, 5a748190 | Cursor r1 CR; r2 RWF on 1837b4d0; 6417c4ea adds only the c3383066 tip merge | 47023082258 success |
| #609 | HAMCP-594, dashboard slices | c61d5768, 00a2e597 | Cursor r1 CR; r2 RWF on 5a252dde; then tip merges and the Q-E2 commit c61d5768, verified by the orchestrator, no r3 | 47027979815 success |
| #607 | HAMCP-591, 445, native scenes, labels, categories, groups | fd000240, 3abc0729 | Cursor r1 CR; r2 READY on e5da937f; fd000240 adds tip merges and #609's head | 47029466920 success |
| #613 | HAMCP-591, native `list_helpers` | 321d981e, a86a5075 | Cursor r1 RWF; r2 READY on 2afecb8a; merges only after it | 47030554409 success |
| #614 | HAMCP-591, native resources and exposure | d19b352f, eb497323 | Cursor r1 READY on 9f6ba244; merges only after it | 47031681283 success |
| #616 | HAMCP-591, native zones and to-do | f280e0fa, aae1444f | Cursor r1 RWF on ae40317e; then the Q-F commit 0bdd7810 (Josh, "QF 2", relayed), verified by the orchestrator, and merges | 47032795210 success |
| #617 | HAMCP-591, native `get_system_health` | 170f207a, e80be29e | Cursor r1 RWF on 51241ac5; doc and comment corrections and a test bootstrap fix, no r2 | 47046992144 success |
| #618 | HAMCP-592, automation trace paging | 12986776, fd863a63 | Cursor r1 CR; r2 READY on 3648041c; then the test-only 5036d9da, verified by the orchestrator, and the #617 head merge | 47048680573 success |
| #619 | HAMCP-591, native `get_overview` | cf11e3be, 87ce9712 | Cursor r1 CR; r2 READY | 47108448799 success |
| #620 | HAMCP-582, `get_entity` lists, enrichment, multi-error audit | 0ee11474, 22ff1aad | Cursor r1 RWF; r2 READY | 47121643881 success |
| #621 | HAMCP-592, native `get_script_config`, stored script dependency reads | a562b81c, 19e4d796 | Cursor r1 BLOCKED (R1-H1 High; Josh, "QM 2", relayed); r2 READY | 47133047232 success |
| #622 | HAMCP-591, visibility disclosure, parity re-check (docs only) | 6ca4a229, 8f3e2b8b | Cursor r1 CR; r2 RWF on 9aaef55d; R2-F1 docs follow-up 6ca4a229 verified by the orchestrator, no r3 | 47120727915 success |
| #623 | HAMCP-592, `get_blueprint` parsed fields, sanitized `data` | e6bb9d00, a6ad5740 | Cursor r1 CR (a numeric known secret, High); r2 READY | 47156981279 success |
| #624 | HAMCP-530, visibility policy design note (docs only) | d4e33caf, 0512c1ad | Cursor r1 CR; r2 RWF; two Lows (R2-LABELS, R2-ALLOW) carried to 2.15 | 47169057413 (attempt 2) success |
| #625 | HAMCP-590, release docs | 360a28b5, 6c2dd0b4 | Cursor r1 CR; r2 CR; R2-01 fixed in 56ef87e5; the repeated beta.17 bound finding not applied (below); delta verified by the architect (relayed), no r3 | 47182625320 success |
| #626 | HAMCP-590, R1-H1 disclosure, R1-L1 wording (docs only) | 0a4e79ee, e1b7bdb7 | Cursor r1 CR; r2 RWF (a tool-level test, on HAMCP-607 for 2.15) | 47209465672 success |

#626's merge commit e1b7bdb7 is the final release head. Where a merged head
is after the reviewed head, the extra commits are release-tip merges or the
small follow-ups named in the table. #624's CI attempt 1 failed one shard
on a known numeric-canary flake (HAMCP-606, 2.15); Josh reran it in full.

**#625's beta.17 bound.** The #625 review's r2 repeated an r1 finding that
the 2.4.2-beta.17 `get_blueprint` bound was 60,000 characters. It was not
applied: on the public reply path at db4555ad, `data` is whole at 58,821
characters and omitted at 58,822 and above. The architect accepted that
measurement on the condition that the integration review verify it
(relayed), and integration review r1 confirmed it (check 1, below).

**Integration review.** Cursor reviewed the whole branch against base
`main` a1d317cb, in at most two rounds:
- r1 on 6c2dd0b4: CHANGES_REQUIRED.
  - **R1-H1, High.** The dependency analysis exit sanitizer (`_exit_text`,
    `dependency/service.py`) gets no known secrets and no length bound.
    Josh: "3 and then in 2.15 do the recommendation from 2", that is,
    accept and disclose it in 2.14 and give the exits both configured
    secrets and a length bound in 2.15 (HAMCP-607). #626 discloses it. The
    #626 review then found that the tool's final reply screen
    (`tools/analysis.py` `_final_screen`) already withholds both the
    access secret and the Home Assistant token, so r1's claim that the
    token leaves the tool was wrong at the tool level. What can still leave
    is an oversized path, or a secret other than those two that matches no
    screen rule.
  - **R1-L1, Low.** The release notes said every redacted body value
    leaves only as a digest. #626 corrects that wording.
  - It met the other twelve checks: the 2.4.2-beta.17 and 2.4.2-beta.18
    `get_blueprint` bounds on the public path (about 58,821 and about
    58,575 characters); each of the 34 protected paths within its named
    approval; no new Core write; the five new Core reads (`lovelace/info`,
    `lovelace/resources`, `repairs/list_issues`, `system_health/info`,
    `todo/item/list`), each named by the decision sheet's section A;
    Q-E2, Q-H, Q-N, Q-L and the Real HA cache pin; Q-O as a known issue;
    descriptor growth (the provider matrix renders 47,334 of 56,000
    characters, nothing omitted); the documents' counts and quotes; and no
    house identifier.
  - It ran six mutations (the Q-H plural classification, the Q-M digest,
    the Q-N `data`, Q-E2, the cache pin and numeric fields). The tests
    caught each one, and each restored run passed.
- r2 on the delta 6c2dd0b4..e1b7bdb7 (#626, docs only), with R1-H1
  recorded as owner-accepted: READY_WITH_FOLLOW_UP, no new High.
  - **R2-L1, Low, docs.** `docs/SECURITY.md` said nothing on the
    dependency exit path bounds a single value's length. That is wider
    than the code: the exit applies no per-value bound, but the reply still
    passes `to_json(SETTINGS.response_size_limit)` (`tools/analysis.py`;
    default 60,000, `configuration.py`), which can omit a whole subtree.
    The release head did not move; the sentence was corrected after the
    release, in the post-release docs pull request.
  - Carried, not new: the tool-level test that a fake Home Assistant token
    in a script key is absent from the reply (HAMCP-607, 2.15).

**Runtime changes.** Between `main` at a1d317cb and the release head
e1b7bdb7, 34 protected files changed. Each came in through the item pull
request #627 names for it, under that pull request's named protected
authorization (the decision sheet's section A or a named owner decision,
relayed), and was declared to the Evidence run with
`-AuthorizedProtectedPath`, one exact file each. #627 lists every file with
its pull request. #601, #602, #606, #622, #624, #625 and #626 change no
protected file. Under `.github/`, only `ci.yml` and
`core-release-evidence.yml` change (#611, HAMCP-586): four pinned
`actions/cache` uses and a `GH_TOKEN` for authenticated codeload reads, with
no `permissions:` line and no secret. Nothing changes under `.release/`,
`hass_mcp_admin/`, `upstream-trust/` or `ci/`, nor `repository.yaml`,
`.coderabbit.yaml`, the Dockerfile or `support_window.py`.

**Release head.**
- `2.4.2-beta.18` is materialized on `release/2.14.0` (#603). On e1b7bdb7,
  against `main` a1d317cb, the release transition checks passed
  (`validate_addon_metadata.py --base-ref origin/main`,
  `promote_next_release.py --validate-transition 2.4.2-beta.17
  2.4.2-beta.18` and `validate_promotion_candidate.py
  --require-materialized`), and document resolution is `exact` for this
  document.
- **Evidence tier: passed** on the final release head e1b7bdb7 (base `main`
  a1d317cb), 2026-12-03 16:25-17:21 CST. It ran `check.ps1 -Tier Evidence
  -Parallel 4 -BaseRef origin/main` with `-AuthorizedProtectedPath` for the
  34 protected files, under a 3 GiB memory cap. 18 of 18 steps passed. The
  unit suite ran 17,203 tests once in 11 shards: 21 skipped, 2 expected
  failures and 0 failures. `validation.json` sha256
  `97e50322865939411ba6ae965c7fe36d5afe2428d61b70518eca716cd652f686`.
- **Readiness sweep: ready, 3 of 3.** `scripts/release_readiness.py
  --head e1b7bdb7… --contract-run 47242953701 --core-run 47226677595`
  returned rc 0 at 19:42 CST: the support window (Core 2026.11.3 with
  ha-mcp 9.2.0), the contract matrix, on the full-tier run 47242953701
  Josh started (section 2, relayed), and Core evidence, on #627's own
  `core-release-evidence.yml` run 47226677595, which proved Core 2026.11.3.
  An earlier sweep at 17:46 CST, against #627's pull request run, returned
  2 of 3, because a pull request run has no rollback lane.
- **Exact-version gates.** The support window is unchanged.
  `tests/test_version_gate_lint.py` (HAMCP-456) ran in the Evidence run
  above and in CI.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Passed.** Release pull request #627 (`release/2.14.0`
at e1b7bdb7 into `main` at a1d317cb):
- CI 47226677335, Core evidence 47226677595 and Policy locks 47226677349
  (`pull_request`, e1b7bdb7, first attempt): all `success`. The check runs
  were 42 successful and 4 skipped, none failed, at 17:46 CST.
- Full-tier CI 47242953701 (`workflow_dispatch` on `release/2.14.0` at
  e1b7bdb7, started by Josh from the GitHub web UI, relayed): `success` at
  19:41 CST, 22 of 22 jobs, among them `validate`, Real HA `ha-2026-11-3`
  (current) and `ha-2026-11-0` (rollback).
- The head carries two `validate` checks, both `success`: 144695136213
  from the pull request run and 144747989850 from the dispatch. The merge
  run (section 3) checked the pull request run's check with
  `validate_ci_provenance.py` before it merged, with the dispatch check
  among its `dispatch_runs`, and required `validate`,
  `policy-workflow-lint` and `policy-secret-scan`.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.**
- The Ready action on #627 (`jeter-1`, 2026-12-03 at 20:01 CST) started the
  head-bound merge workflow, run 47248402498 (`success`). It merged #627 at
  20:02 CST as `main` b63899e9460e6e9857045450654ad9f2f56467cf, with parents
  a1d317cb and e1b7bdb7; its tree is e1b7bdb7's. The workflow skipped
  deleting `release/2.14.0`, which is protected.
- Workflow run 47248548765 ("Publish reviewed Engineering release",
  `success`, first attempt, 20:03-20:30 CST, 32 of 32 jobs) published that
  commit:
  - version image `ghcr.io/jeter-1/hass-mcp-engineering-beta:2.4.2-beta.18`;
  - commit image
    `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-b63899e9460e6e9857045450654ad9f2f56467cf`;
  - OCI manifest digest
    `sha256:0b9509d87c0e0560974782f085171f208f54a353b0b80cdcd7c9cb4225a98cd3`;
  - annotated tag `v2.4.2-beta.18` at b63899e9;
  - a GitHub pre-release, published at 20:30 CST.
- The publication watchdog, run 47252100588, succeeded at 20:31 CST.
- Deploying it was Josh's separate decision (section 4).

## 4. Installed read-only acceptance (separately authorized, after deploy)

**Ran on 2026-12-03.** The result is recorded at the end of this section.

This stage runs only after Josh separately authorizes deploying this
release. Josh approves each step. Every step is a read, but the
trace-watch `list` can save a local expiry sweep and `get_system_health`
makes Core check that it can reach its cloud and version servers (see their
lines).

1. **Identity.** `server_info` and `get_server_health` report:
   - `2.4.2-beta.18`;
   - the merged release SHA as build SHA;
   - `build_dirty: false`;
   - `home_assistant.version` equal to
     `home_assistant_core_authority.observed_core_version`, with
     `identity_agreement` true, and `upstream_server_version` `9.2.0` from
     the read gateway and `upstream_dashboard`.
2. **Item checks.** Reads only, in one Engineering process (the trace-watch
   `list` below can save a local expiry sweep; see its line):
   - **HAMCP-591 lists.** `list_scenes`, `list_labels`,
     `list_categories` (with `scope`), `list_groups`, `list_helpers`,
     `list_dashboard_resources`, `list_zones` and `list_todo_lists` each
     return a page. `list_zones` rows carry no coordinates;
     `list_todo_lists` rows carry counts and no item text;
     `list_dashboard_resources` URLs carry no query string.
   - **HAMCP-591, `get_assistant_exposure`.** One entity returns its
     exposure, or null.
   - **HAMCP-591, `get_overview`.** Returns the Core version and entity
     counts by domain and by area, with no location or URL.
   - **HAMCP-591, `get_system_health`.** Returns versions and status
     flags, with no URLs. Reading it makes Core check that it can reach the
     Home Assistant Cloud and version servers; Josh approves this step
     separately or skips it.
   - **HAMCP-592, `list_entity_registry`.** A lookup by one `entity_ids`
     value returns the full row with effective area and floor names.
   - **HAMCP-592, `list_areas`.** `view="floors"` returns floors and their
     areas.
   - **HAMCP-592, `list_devices`.** `detail_level="full"` with one
     `device_id` returns the row with `integration_type`,
     `integration_sources` and `effective_area_id`.
   - **HAMCP-592, `get_history`.** `source="statistics"` for one
     statistics-backed sensor over the default window returns rows.
   - **HAMCP-592, `render_template`.** `{{ 1 + 1 }}` returns
     `result` `2` in the envelope.
   - **HAMCP-592, `list_services`.** `query` with one domain name returns a
     page with `has_more` and `next_offset`.
   - **HAMCP-592, traces.** `list_automation_traces` by an automation
     entity_id with `limit` 1 returns `total_available` and `has_more`.
   - **HAMCP-592, `get_script_config`.** One UI script returns
     `config_source` `stored` and a `config_hash`.
   - **HAMCP-592, `get_blueprint`.** One automation blueprint returns
     `metadata.path`, `metadata.domain` and `metadata.inputs`.
   - **HAMCP-582.** `get_entity` with two entity_ids returns both;
     `get_automation_config` of one UI automation returns `config_hash`
     and `category` (or `enrichment_not_admitted`).
   - **HAMCP-594.** `get_dashboard_config` of one storage dashboard with
     `view` 0 returns `selection`, `configuration_scope` and `view_index`.
   - **HAMCP-595.** `set_automation_trace_watch` with `action` `list`
     reports `stuck` and `stuck_basis` on each watch row. `list` does not
     call Home Assistant and does not add, renew or remove a watch by
     request, but it runs the local retention sweep: a watch past its
     expiry or a snapshot past retention is removed and the local index is
     saved.
   - **HAMCP-463** (only if Alarmo is installed).
     `get_integration_inspection` reports `source_binding` `reply_shape_checks` and the installed
     version in `observed_manifest_version`.

   Not checked live; the offline tests cover them: HAMCP-576 (it needs a
   change 1 ms before a window), HAMCP-574 (it needs a fully approved
   plan), HAMCP-585 (`remove` with `drop_snapshots` deletes
   Engineering-local snapshots, so it is not a read), HAMCP-596, the
   multi-error validation audit and the dependency exit sanitizer (they
   need a refusal or a secret-like key), HAMCP-586 and HAMCP-587, 588, 589
   and 593.

   There are no lifecycle steps.
3. **Tool catalog.** A fresh `tools/list` lists 129 tools, or 130 with the
   optional `ha_config_get_yaml` enabled: 103 Engineering (78 native and 25
   canonical) and 26 delegated reads, or 27 with that tool. That is 12
   native tools more than 2.4.2-beta.17; none is removed.

PASS needs every check. If a step fails, record the response in the release
task. Whether to roll back is Josh's decision.

### Result: accepted by Josh

HA Admin ran this stage on 2026-12-03 and reported at 21:46 CST, after Josh
deployed the release. The values are HA Admin's report as the architect
relayed it, with the architect's check. The architect holds the full report,
and the author of this record did not observe the values. Only closed fields
and results are recorded here.

- **Before the first start.** On 2.4.2-beta.17 (build db4555ad, ha-mcp
  9.2.0, Core 2026.11.3):
  - an audit export, 21:12-21:28 CST, complete, with nothing refused, kept
    outside the repository;
  - a VM snapshot at 21:35 CST, from the Proxmox admin agent's report
    (relayed);
  - a full Home Assistant backup, which Josh reported done at 21:39 CST,
    and ha-mcp's automatic update, which he reported off at the same time.

  Josh then reported the add-on updated and the connector refreshed. The
  exact time of the first start is not recorded; it was before 21:46 CST.
- **Identity (step 1).** Passed: `2.4.2-beta.18`, build b63899e9,
  `build_dirty` false, Core 2026.11.3 equal to `observed_core_version`,
  `identity_agreement` true, and `upstream_server_version` 9.2.0 from the
  read gateway and `upstream_dashboard`.
- **Tool catalog (step 3).** Passed: 130 tools with the optional
  `ha_config_get_yaml` enabled, 103 Engineering and 27 delegated. The 12 new
  native tools are present, and none is removed.
- **Item checks (step 2).** Every check passed against this contract:
  - **HAMCP-591 lists.** All eight lists returned a page; `list_categories`
    ran with `scope` `automation`. `list_todo_lists` rows carried counts
    only, `list_dashboard_resources` URLs carried no query string
    (`url_withheld` names the query), and `list_zones` rows carried no
    latitude or longitude. HA Admin marked this check FAIL against an
    expectation the architect had added to its read block, that zone rows
    carry no radius. The contract asks for no coordinates; the radius is
    returned by design (`native_reads/projections.py`). The architect's
    verdict is PASS against the contract.
  - **HAMCP-591, `get_assistant_exposure`, `get_overview` and
    `get_system_health`.** Passed. `get_assistant_exposure` returned the
    exposure for each assistant and `is_exposed_anywhere`.
    `get_system_health` ran with Josh's approval: status ok, with no URLs.
  - **HAMCP-592.** `list_entity_registry`, `list_areas` (floors),
    `list_devices`, `get_history` (statistics), `render_template` (the
    result `2`, returned as text), `list_services` and
    `list_automation_traces` passed. `get_script_config` returned
    `config_source` `stored` and a `config_hash`. `get_blueprint` returned
    `metadata.path`, `metadata.domain` and `metadata.inputs`, with a warning
    that `used_by` is not served (a named gap, HAMCP-601).
  - **HAMCP-582.** `get_entity` with two entity_ids returned both, and
    `get_automation_config` returned `config_hash` and `category`.
  - **HAMCP-594.** `get_dashboard_config` with `view` 0 returned
    `selection`, `configuration_scope` `view` and `view_index`.
  - **HAMCP-595.** `set_automation_trace_watch` `list` ran with Josh's
    approval and reported `stuck` and `stuck_basis` on each row. Its
    retention sweep removed nothing.
  - **HAMCP-463** (only if Alarmo is installed). `get_integration_inspection`
    reported `source_binding` `reply_shape_checks` and set
    `observed_manifest_version`, with no `integration_version_unsupported`.
    Its assessment was `partial`, on allowlist field gaps.
- **Not established live.** The steps' own not-checked list above.
- **Reviewer family.** HA Admin, the architect and the author of this
  record are all Claude models. No reviewer from another model family
  observed the installed run, and the architect did not re-read it live.
- **Result.** PASS (the architect's check, against this contract). HA
  Admin's own overall verdict was FAIL, on the `list_zones` radius
  expectation above only. Accepted by Josh on 2026-12-03 (relayed): the
  architect asked at 21:59 CST "Do you accept release 2.14.0 (Engineering
  2.4.2-beta.18) as deployed?", and Josh answered at 21:59 CST, verbatim,
  "Qr yrs". The architect reads it as "Q-R yes", with "yrs" a typo for yes.

## Rollback

Rollback is restore-first. The target is 2.4.2-beta.17 (tag
`v2.4.2-beta.17`, commit db4555ad3db8a2daba356cc7bf29183f9f1c0dbd, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-db4555ad3db8a2daba356cc7bf29183f9f1c0dbd`),
with ha-mcp 9.2.0, reached only by restoring the full Home Assistant backup
or the VM snapshot taken before the deploy. An in-place downgrade is not
supported. Restoring removes the stored plans and the audit log written
since the backup, so export `get_audit_log` first. This release adds no new
stored shape; `list_devices` cursors minted with the new inputs do not open
on 2.4.2-beta.17. See the release notes' Rollback section for the
persisted-format details. Whether to restore, and which, is Josh's decision.
