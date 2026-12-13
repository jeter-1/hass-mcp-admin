# Engineering 2.4.2-beta.21 acceptance

**Status: released and accepted with notes (D30, Josh, 2026-12-13).** This
contract covers the
2.17.0 build, released as 2.4.2-beta.21. It follows 2.4.2-beta.20 (the 2.16.0
build, HAMCP-637, #691). Its content landed through item pull requests
#694-#722 into the `release/2.17.0` integration branch, except #713 (B11,
moved to 2.18 under D26) and #698, which merged to `main` and reached the
branch through the main-sync pull request #707. Release pull request #724
merged it to `main` as 0b8dd9a4 on 2026-12-13, and it is published (section
3). The release pull request completed the final-head records; the
publication and installed-acceptance records were filled in after release
(post-release documentation pull request #725).

See also the release notes:
[`V2_4_2_BETA21_RELEASE_NOTES.md`](V2_4_2_BETA21_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.21`, following 2.4.2-beta.20. The approved
2.17.0 plan names this version. The change to `config.yaml` and `version.py`
is a protected-file edit. The owner named it: decision D17 (Josh,
2026-12-12, "J12 yes"), recorded in the owner decision record kept outside
this repository. "2.17.0" names the build, not the version string.

**Why the version was materialized up front.** When `release/2.17.0` was
cut from `main` at 1732732e, `main` carried 2.4.2-beta.20 (#691). CI
validates every pull request against `origin/main` with a materialized,
unstaged release whatever its base (`scripts/validate_addon_metadata.py`,
`.github/workflows/ci.yml`). So 2.4.2-beta.21 was materialized once on
`release/2.17.0`, and item pull requests carried no version change of their
own.

The release is materialized in all three version authorities, with no staged
declaration left. It is published (section 3) and installed (section 4).

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages. It does not lift the hold on
ha-mcp 9.4.0 or the `ha_mcp_tools` component.

## Items

Each item was reviewed in its own pull request into `release/2.17.0`
(#707 is a sync of reviewed `main` work and was not reviewed again). Seven
items landed through merge train 1 (#715) and three through merge train 2
(#721). Section 1 binds each pull request's evidence. Outside this build: the
work the release notes list under "Not in this build", including B11 (D26).

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-698, 723 | Core 2026.12.2 CI binding (current 2026.12.2, rollback 2026.12.1); sync of #698's unit-test shard plan from `main` | landed (#695, #707) |
| HAMCP-716 | Version declaration 2.4.2-beta.21 | landed (#699) |
| HAMCP-701 | Release readiness judges the Core evidence fixture at the Core the workflow runs | landed (#696, in train #715) |
| HAMCP-704, 703, 712, 713, 707 | 2.16 acceptance fixes: pages sized to the reply ceiling; dependency build as `dependency_index`; reload lock key lower-cased; backup create reads inside the pre-dispatch window; refusal, bound and description fixes | landed (#694, #702, #697, #703, #708, #704) |
| HAMCP-700, 706 | `ha_search` provider disclosure; Core log colour codes stripped | landed (#700, #706, in train #715) |
| HAMCP-676, 678, 679, 683 | `list_helpers` people, config-flow and YAML helpers; calendar and to-do fields; assistant exposure | landed (#710, #701, #712) |
| HAMCP-677, 680, 681, 710 | `list_devices` radio ids; automation registry entry and issues; YAML scenes and `config_hash`; `render_template` arguments and condition test | landed (#709, #705, #711, #714, in train #715) |
| HAMCP-685, 669, 686, 684 | `list_config_entries` `query` and `include_options`; `list_blueprints include_used_by` and `get_blueprint` bounds; `get_overview include_entities` | landed (#718, #719, #720, in train #721) |
| HAMCP-729, 734 | Merge trains 1 and 2 (D27, D28) | landed (#715, #721) |
| HAMCP-690 | Held-read canary removed | landed (#716) |
| HAMCP-697 | Real-Core tool lane, first slice | landed (#717) |
| HAMCP-730 | Retire 14 delegated reads (plan unit B12) | landed (#722) |
| HAMCP-711 | Config-entry diagnostics read (plan unit B11) | not landed; moved to 2.18 (D26) |
| HAMCP-699 | Release notes, this acceptance and the 2.16 doc corrections | landed (#723) |

## 1. Source and offline acceptance

**Recorded.** The final-head rows are under "Final release head" below.

### Item pull requests

Pull requests into `release/2.17.0` run the Fast checks and CI under the
`release/*` base exception in `AGENTS.md`, with no per-item Evidence. Each row
gives the pull request's last head, the commit that brought it into
`release/2.17.0`, and the `validate` run on that last head. For a train
constituent the merge commit is the train branch's merge of that head; the
train's own CI run tested the merged result. The review record follows the
table.

| PR | Item | Last head | Merge commit | `validate` run |
| --- | --- | --- | --- | --- |
| #694 | HAMCP-704 pages sized to the reply ceiling | `df1fbe6d` | `efd454e3` | 48944186271 |
| #695 | HAMCP-698 Core 2026.12.2 CI binding | `cdc2665f` | `272dbab5` | 48939445512 |
| #696 | HAMCP-701 readiness fixture Core | `541954e7` | `1da70158` (train #715) | 48975675636 |
| #697 | HAMCP-703 `dependency_index` caller | `5971f2d3` | `d81e5242` | 48992500765 |
| #699 | HAMCP-716 version declaration | `4ee4d441` | `aa196be1` | 48948635619 |
| #700 | HAMCP-700 `ha_search` provider disclosure | `a4a7fe9d` | `956f7409` (train #715) | 48975789875 |
| #701 | HAMCP-678, 679 calendar and to-do fields | `eb5b87fb` | `334f0164` | 48999177674 |
| #702 | HAMCP-704 handoff and reliability pages | `ffb414e3` | `62c50b36` | 48996625579 |
| #703 | HAMCP-712 reload lock key | `a3aaec71` | `6f12b700` | 48983805575 |
| #704 | HAMCP-707 refusal, bound and description fixes | `54090fec` | `09794d6b` | 49014815305 |
| #705 | HAMCP-680 automation registry entry and issues | `121b90bd` | `aa8bfd31` (train #715) | 48977080806 |
| #706 | HAMCP-706 Core log colour codes | `5e543f5f` | `d3ec4f6d` (train #715) | 48975802896 |
| #707 | HAMCP-723 sync of #698's shard plan | `dab80220` | `475844d3` | 48975467530 |
| #708 | HAMCP-713 backup pre-dispatch reads | `0a3b4a6e` | `ba8370f3` | 48987486860 |
| #709 | HAMCP-677 `list_devices` radio ids | `0039b98f` | `9d1a2231` (train #715) | 48976544882 |
| #710 | HAMCP-676 `list_helpers` | `02262cf3` | `c8773061` | 49024338137 |
| #711 | HAMCP-681 YAML scenes, `config_hash` | `2cae0dba` | `1a1974e5` (train #715) | 48986318440 |
| #712 | HAMCP-683 assistant exposure | `51a9ff5e` | `832d1712` | 49007207029 |
| #714 | HAMCP-710 `render_template` | `92684f0f` | `b5e5a912` (train #715) | none on this head (see exceptions) |
| #715 | HAMCP-729 merge train 1 | `1da70158` | `fa90ff9c` | 49035647763 |
| #716 | HAMCP-690 canary removed | `138b8398` | `9767e025` | 49050372181 |
| #717 | HAMCP-697 real-Core tool lane | `f7fb77f6` | `fe2fc6ee` | 49045501564 |
| #718 | HAMCP-685, 669 `list_config_entries` | `661a7d20` | `1de42a4c` (train #721) | 49044331053 |
| #719 | HAMCP-686 blueprints | `42d98fca` | `9daf13ab` (train #721) | 49051500670 |
| #720 | HAMCP-684 `get_overview` | `3814d9d9` | `6914bbde` (train #721) | none on this head (see exceptions) |
| #721 | HAMCP-734 merge train 2 | `6914bbde` | `dbbd6c34` | 49076902984 |
| #722 | HAMCP-730 retire 14 delegated reads | `4e5c2615` | `6423f46c` | 49102560565 |

### Review record

One reviewer per pull request for its whole life. Cursor means
grok-4.7-xhigh-fast through the hardened launcher. CR is CHANGES_REQUIRED and
RWFU is READY_WITH_FOLLOW_UP. "Change after the last review" lists the pull
request's own commits on its last head beyond the last reviewed head; merges
of the `release/2.17.0` tip are named only when they were resolved by hand. A
check by the architect or the orchestrator is a self-family check, not
independent review. The source is the review copies in the architect review
store and the orchestrator's build record (`hass-mcp-admin-agent-release-2.17.0`),
both kept outside this repository. Nothing here records a READY from the
reviewer of record for #720; its closure is in the exceptions below.

| PR | Reviewer of record | Rounds | Last reviewed head | Change after the last review | Who checked it |
| --- | --- | --- | --- | --- | --- |
| #694 | Cursor | r1 RWFU | `787157f9` | docstring only (da5a7b6e, r1 finding) | architect, self-family; no delta round |
| #695 | Cursor | r1 RWFU | `ec875280` | README only (cdc2665f, r1 finding R1-01) | architect, self-family; no delta round (ruling) |
| #696 | Cursor | r1 CR, r2 READY | `917f346c` | tip merges only | orchestrator, self-family; train #715 build accepted by the architect |
| #697 | Cursor | r1 RWFU | `8b45deee` | tests only (079a91bb, r1 batch); matrix docs (e2e3e720) | architect, self-family; tip merge 5971f2d3 remerge-diff empty |
| #699 | Cursor | r1 RWFU | `7712db4b` | acceptance doc only (9fdb1b0a, r1 finding R1-01) | architect, self-family; no delta round |
| #700 | Cursor | r1 CR, r2 READY | `17723538` | tip merges only | orchestrator, self-family; train #715 |
| #701 | Cursor | r1 CR, r2 READY | `ede4bda7` | tip merges only | architect, self-family: three tip merges, each remerge-diff empty |
| #702 | Cursor | r1 CR, r2 READY | `723d57cb` | tip merges only | architect, self-family: remerge-diffs empty |
| #703 | Cursor | r1 READY | `0cf4f90f` | one test allowlist line (3c326c78) | architect, self-family; no r2 |
| #704 | Cursor | r1 CR, r2 READY | `001f2b7f` | matrix docs (b83212aa); test-only CI fix (a14c7137); tip merge 4af1a933 hand-resolved in the two provider-registry fingerprint hunks | architect, self-family; no r3; the architect cleared the hand merge |
| #705 | Cursor | r1 RWFU | `fdc59dc7` | tests only (d1826738, r1 finding R705-01) | architect, self-family; train #715 |
| #706 | Cursor | r1 CR, r2 READY | `7e8970f1` | tip merges only | orchestrator, self-family; train #715 |
| #707 | none (sync of #698's reviewed change) | none | n/a | n/a | architect, self-family: sync diff and the unit-shard machinery equal to `main` |
| #708 | Cursor | r1 READY | `3c0ca9a3` | tip merge 0a3b4a6e hand-resolved in `tests/test_f3_packaging_boundaries.py` (both lines kept) | architect, self-family |
| #709 | Cursor | r1 RWFU | `0039b98f` | none (the follow-up was green CI on this head) | architect, self-family; train #715 |
| #710 | Cursor (Codex additionally on D22's scope) | Cursor r1 RWFU; Codex r1 CR, r2 BLOCKED on execution evidence | `4effaefb` (Cursor) | docs only (3866d2b2, r1 finding R1-02); tip merge 02262cf3 hand-resolved in the fingerprint, matrix docs and a `service.py` import block | architect, self-family; the architect cleared the hand merge |
| #711 | Cursor (Codex additionally on D22's scope) | Cursor r1 CR, r2 READY; Codex as #710 | `2cae0dba` | none | n/a; train #715 |
| #712 | Cursor | r1 CR, r2 READY | `878087d9` | tip merges only; 51a9ff5e hand-resolved in the two fingerprint hunks | architect verified 81049557; architect and orchestrator verified 51a9ff5e; self-family |
| #714 | Cursor | r1 CR, r2 READY | `8bf6c9e4` | tests only (dda38741, 92684f0f; mutant kills) | architect, self-family; no r3; train #715 |
| #715 | none (train) | none | n/a | n/a | architect accepted the train build; per-merge remerge-diffs in the review store |
| #716 | Cursor | r1 RWFU, r2 RWFU | `879a443d` | README only (138b8398, r2 finding HAMCP690-DOC-2) | architect, self-family; no r3 |
| #717 | Cursor | r1 CR, r2 RWFU | `f7fb77f6` | none | n/a |
| #718 | Cursor | r1 CR, r2 READY | `661a7d20` | none | n/a; train #721 |
| #719 | Cursor | r1 RWFU | `42d98fca` | none | n/a; train #721 |
| #720 | Cursor | r1 CR, r2 CR (round 2 of 2) | `efbd2b21` | tests and docs (90ee7278, r2 findings); routing cursor map entry and its pin (8a0ed20f, 3814d9d9; D29) | architect, self-family (ruling (a)); train #721 |
| #721 | none (train) | none | n/a | n/a | architect, self-family; per-merge remerge-diffs in the review store |
| #722 | Cursor | r1 RWFU, r2 RWFU | `4e5c2615` | none | n/a |

### Exceptions and rulings

These are architect rulings or owner decisions as labelled; none is an
independent review.
- **#720 closed without a READY.** Cursor r2 (round 2 of 2) was
  CHANGES_REQUIRED (a test gap and a docs finding). The architect ruled one
  test-and-doc batch with no third round (90ee7278); the orchestrator
  reproduced the mutant kill. Train 2's CI then needed the two `get_overview`
  cursor-map lines in `routing.py`, which Josh approved as D29 ("Okay");
  8a0ed20f and 3814d9d9 were architect-verified with no review round.
- **Codex on #710 and #711 (D22).** Codex round 2 ended BLOCKED on
  execution evidence. The architect ruled no third round; Builder C added the
  401 to `admin_required` test and ran the selectors and the D1-D4 mutants.
  Cursor stays the reviewer of record.
- **No CI on the last head of #714 or #720.** #714's only CI run on its branch
  (48980056565, at the earlier head 52bfedd5) failed; #720 had no CI run on its
  branch. Each was tested only as part of its train: train 1 CI 49035647763
  and train 2 CI 49076902984, both green.
- **No Cursor review of #707, #715 or #721.** #707 is a sync of #698's
  reviewed change on `main`. The trains merge reviewed heads; each merge's
  remerge-diff went to the architect.
- **B11 moved to 2.18 (D26).** The fourth Codex round on #713 found new leaks;
  under Josh's D26 the item moved to 2.18 and is not in this build.
- **Strict-full lane error contract (architect ruling, 2026-12-13).** With
  the 14 reads retired, the ha-mcp 9.2.0 strict-full lanes no longer probe the
  gateway error contract on a kept read; unit tests cover it. See the release
  notes, Known limitations.
- **Backup timeout (architect ruling).** Classified as not a defect; see the
  release notes, Evidence.
- **Real-Core coverage.** #717 is the first slice of the real-Core tool lane;
  the receipt for the admission disposition is HAMCP-733 (2.18).

### Final release head

Head d232173d (the `release/2.17.0` tip, tree 69ab7b83). Every row below is
for that head.
- Integration review over `main..release/2.17.0`: Cursor (grok-4.7-xhigh-fast,
  hardened launcher), READY_WITH_FOLLOW_UP, round 1. One finding, R724-01
  (Low, non-blocking): `CAPABILITY_PROVIDER_MATRIX` in `capabilities.py` still
  lists the retired `ha_get_integration` (release notes, Known limitations).
  The architect deferred it to 2.18 as HAMCP-735 with the head unchanged.
  Copy: `cursor-hass-mcp-admin-724-r1.md` in the architect review store.
- Evidence tier: local Evidence passed 18/18 steps. The unit suite was reused
  from the release pull request CI run 49122401110 attempt 1 for tree 69ab7b83
  (HAMCP-365): 19,351 results over 11 shards, 21 skipped, no unit test run
  locally (validation.json sha256 prefix ad92ffa6). The image build,
  multi-architecture build, real Home Assistant lanes and exact-image lanes
  are CI evidence.
- Release pull request CI, run 49122401110 attempt 1: 21 of 21 jobs
  succeeded. Core evidence run 49122401154 (19 jobs succeeded, 3 skipped) and
  Policy locks run 49122401116 succeeded.
- Full-tier `ci.yml` run 49133070694, dispatched by Josh on
  `release/2.17.0`: 22 of 22 jobs succeeded, including Real HA ha-2026-12-2
  (current) and Real HA ha-2026-12-1 (rollback).
- Readiness sweep (`release-planning`, `release_readiness.py`): 3 of 3. The
  contract matrix comes from run 49133070694; Core evidence run 49122401154
  proved coverage on Core 2026.12.2 and ran the fixture over Core 2026.11.3
  (the HAMCP-701 fix).

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Met.** Release pull request #724 (head d232173d) ran CI
run 49122401110 attempt 1 (21 of 21 jobs) and the dispatched full-tier run
49133070694 (22 of 22); it merged to `main` as
0b8dd9a44327a45e8456df902b5f94560d98a103 on 2026-12-13.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.** Publish run 49135834394 attempt 1 succeeded
(32 of 32 jobs). It published tag `v2.4.2-beta.21` (tag object
0c509834671cf173be1fd6089f74e7717d8e00f7) on 0b8dd9a4, the prerelease "HA MCP
Engineering Server 2.4.2-beta.21" and image
`ghcr.io/jeter-1/hass-mcp-engineering-beta` digest
`sha256:6c5cd7d4d06d65dd79df3a00ec67313d692c74fb25cb068d6b525cb604d4c1a1`
(image tags `2.4.2-beta.21` and `sha-0b8dd9a44327a45e8456df902b5f94560d98a103`).
The post-publication watchdog run 49138631220 succeeded.

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. **Accepted with notes.** Josh installed 2.4.2-beta.21 (build
0b8dd9a4) on Core 2026.12.2 and accepted it with notes on 2026-12-13 (D30,
"j25 yes"): no rollback, and a 2.17.1 hotfix for HAMCP-736. The results below
come from the architect's record and Home Assistant admin's reports (reads
only: no plans, approvals, writes, reloads or restarts); this document does
not re-observe them.
- Post-release verify (2026-12-13, 11:22-11:31 CST): items 0, 1, 2, 4a-4f,
  4h, 4j and 6-11 PASS; item 3 FAIL for `handoff_generation` (its batch
  analysis PASS); 4i PARTIAL; 4g not testable (the house has no Zigbee or
  Z-Wave radio); item 5 two PASS and two FAIL; item 12 (the HAMCP-713 backup
  live proof) not run at acceptance, Josh's separate call. Run later the
  same day, it failed before dispatch (known issue below).
  - Item 0: the catalog is 118 tools (115 Engineering and 3 delegated:
    ha_get_app, ha_get_blueprint, ha_get_system_health); ha-mcp 9.2.0
    `admitted_exact`; Core authority 41 compatible and 0 withheld.
  - Item 1: no retired delegated read is served, and 14 are listed
    `retired_delegated_read`; the held-read canary is gone (held-read count 0).
  - Item 2 (HAMCP-703): the first analysis after a restart, with no
    `refresh_index`, includes dashboard evidence with no failed dashboard
    read; the default dashboard reads as no saved configuration.
  - Item 4i: `used_by` is empty on both of the house's blueprints and
    `get_blueprint` serves no `used_by` (by design, HAMCP-686).
  - Item 5: arithmetic rendering and strict-undefined refusal PASS. A list
    `condition` FAIL: the schema accepts a list but Core tests one condition
    and refuses it (`condition_invalid`; closed and typed; HAMCP-737, 2.18).
    An unknown argument was not refused (unresolved whether the client
    dropped it; a 2.18 question).
- Read sweep (2026-12-13, 11:47-11:56 CST), 64 reads: 62 PASS, 1 FAIL
  (`handoff_generation`, `provider_timeout` after 89.9 s), 0 REFUSED,
  1 SKIPPED.
- Known issue (HAMCP-736, 2.17.1 hotfix): `handoff_generation` is slow on a
  large house. In the verify, page 1
  returned in 46.5 s with correct totals, and Core authority retired the same
  second the call finished, twice, recovering after 19 s and about 1 minute;
  other analysis calls were refused `core_authority_recovering` meanwhile.
  The recovery replaced the index generation, so the page-2 cursor was refused
  `stale_cursor`. The audit log records no retirement event or reason. The
  likely cause, inferred and not yet measured, is a synchronous scan of the
  whole governance plan history in the handoff's fetch, which blocks the
  event loop; that code is unchanged since 2.4.2-beta.20, so the slowness is
  not shown to be new in this release. HAMCP-704's page planning was measured
  and is not the cause. Nothing unsafe is done and no data is lost.
- Known issue (HAMCP-739, 2.17.1 candidate; found after D30, which stands):
  item 12, the governed test backup (2026-12-13, 12:08-12:14 CST), was
  refused at apply preflight with `dispatch_authority_unavailable` (check
  `dispatch_authority`) about 2 s after the apply started. The task ended
  `failed_pre_dispatch` with no provider attempt. Nothing was sent, no backup
  was created, and the approval was not consumed. A later health read showed
  Core authority retired at 12:13:05 and restored at 12:13:27 CST, and the
  apply ran inside that window; the audit log does not record retirements
  (HA Admin's follow-up, 2026-12-13). HAMCP-713's outcome, a governed
  backup apply that succeeds on real Core, is therefore not proven live.
  The refusal came from the dispatch-authority check that every governed
  write shares, not from anything specific to backups: any governed apply
  made inside a Core authority retirement window is refused the same way.
  Which of that check's internal refusal points fired is not recorded on the
  task.

## Rollback

As in the release notes, Rollback. There is no in-place rollback. Recovery is
restoring the pre-deploy full Home Assistant backup, or the VM snapshot, both
taken before the deploy; that returns Engineering 2.4.2-beta.20 (tag
`v2.4.2-beta.20`, commit 487a5de1, image digest
`sha256:275512915e52307450e41b56134160777d0fd5b04969605adf021f7b962171e6`)
with ha-mcp 9.2.0. No stored format changed and no add-on option changed. Two
changes still matter after a rollback: finish or discard config-entry reload
plans first (the lower-cased lock key, architect ruling of 2026-12-12), and
beta.20's audit readers tolerate the four new audit values (HAMCP-699's
check, with its not-checked list in the release notes). Restoring reverts
every Home Assistant change made since the backup or snapshot; whether to
restore, and which, is Josh's decision.
