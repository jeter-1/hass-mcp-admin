# Engineering 2.4.2-beta.20 acceptance

**Status: released and accepted with notes (D88, Josh, 2026-12-11).** This
contract covers the 2.16.0 build, released as 2.4.2-beta.20. It follows
2.4.2-beta.19 (the 2.15.0 build, HAMCP-608, #652).
Its content landed through item pull requests #654-#689 into the
`release/2.16.0` integration branch (#654, #655 and #656 had base `main` and
merged there first; `release/2.16.0` contains them through a merge of `main`).
Section 1 records the item pull requests. The release pull request (#691)
completed the final-head records before it was offered for review; the
publication and installed-acceptance records below were filled in after
release (post-release documentation pull request).

See also the release notes:
[`V2_4_2_BETA20_RELEASE_NOTES.md`](V2_4_2_BETA20_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.20`, following 2.4.2-beta.19. The approved
2.16.0 plan names this version. The change to `config.yaml` and `version.py`
is a protected-file edit. The owner named it: decision D21 (Josh, 2026-12-08,
"QJ - yes"), recorded in the owner decision record kept outside this
repository. "2.16.0" names the build, not the version string.

**Why the version was materialized early.** When `release/2.16.0` was cut,
`main` carried 2.4.2-beta.19 (#652), and CI validates every pull request
against `origin/main` with a materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.20 was materialized once on `release/2.16.0`, created from `main`
at d2f636bc, and item pull requests carried no version change of their own
(#663 declared it).

The release is materialized in all three version authorities, with no staged
declaration left. It is published (tag `v2.4.2-beta.20`, release pull request
#691, `main` 487a5de1) and Josh accepted it with notes (D88).

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages. It does not lift the hold on
ha-mcp 9.4.0 or the `ha_mcp_tools` component.

## Items

Each item was reviewed in its own pull request into `release/2.16.0` (or
`main`, for #654, #655 and #656). Section 1 binds each pull request's
evidence. Outside this build: the work the release notes list under "Not in
this build".

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-636, 653, 656, 663 | Core 2026.12.0 and 2026.12.1 CI bindings; evidence-group anchors; per-Core owner signing retired for CI | landed (#654, #655, #656, #676) |
| HAMCP-659 | Version declaration 2.4.2-beta.20 | landed (#663) |
| HAMCP-649, 650, 651, 601 | Add-on, E054 and radio-health designs; parity table | landed, docs only (#657, #658, #659, #661) |
| HAMCP-644, 638, 641 | Native reload, restart and backup create; native fan, power and helper controls; native dashboard save | landed (#665, #670, #684) |
| HAMCP-645, 601, 621, 642, 640, 646, 673, 674 | Native reads and bounds: eight reads, group lists, subentries, four Core reads, themes, YAML, dashboard reads and skill guide, `render_template`, Matter opt-in, service translations | landed (#666, #667, #674, #675, #677, #668, #688, #683, #686, #687) |
| HAMCP-643 | Config-entry options reader; native flow-helper search rows; search option tests | landed (#671, #682, #685) |
| HAMCP-647, 648, 632, 633, 634, 635, 666, 661 | Completeness and result-quality labels, trace config id, change plan listing, bulk exposure read, docs sweep, analysis paging, deterministic absence checks | landed (#660, #673, #664, #672, #662, #679, #680, #678, #669) |
| HAMCP-601 (D43) | Relative history times; 100-id entity lookup | landed (#681) |
| HAMCP-652 | Retire delegated reads whose native twin is equal or better | landed (#689) |
| HAMCP-689 | Delegated-read lease sweep (recorded, not fixed; D79, D80) | recorded in the release notes; review copy `cursor-hass-mcp-admin-class-sweep-lease-delta-r1.md` (sha256 prefix 7692e575) |

## 1. Source and offline acceptance

**Recorded.** The final-head rows are under "Final release head" below.

### Item pull requests

Each item pull request merged with its own `validate` run green on the merged
head. Pull requests into `release/2.16.0` run the Fast checks and CI under the
`release/*` base exception in `AGENTS.md`, with no per-item Evidence. #654,
#655 and #656 had base `main`; their runs are listed the same way. The review
record follows the table.

| PR | Item | Merged head | Merge commit | `validate` run |
| --- | --- | --- | --- | --- |
| #654 | HAMCP-636 Core 2026.12.0 CI binding | `c2b0c353` | `77f6c4f4` | 47917351604 |
| #655 | HAMCP-653 evidence-group anchors | `e484eb63` | `0720697e` | 47947767528 |
| #656 | HAMCP-656 per-Core owner signing retired for CI | `7629786d` | `acb43b4f` | 47999181667 |
| #657 | HAMCP-649 add-on design (docs) | `3d92ace9` | `d479df5e` | 48387390970 |
| #658 | HAMCP-650 E054 design (docs) | `173477b1` | `5fde580f` | 48403491951 |
| #659 | HAMCP-651 radio health design (docs) | `99b4ce33` | `066efc07` | 48434500432 |
| #660 | HAMCP-647a impact coverage label | `cb5a3232` | `da033add` | 48083890052 |
| #661 | HAMCP-601 parity table (docs) | `1c97d888` | `1ed06902` | 48094577621 |
| #662 | HAMCP-633 change plan listing | `76b9472b` | `c068907f` | 48083897569 |
| #663 | HAMCP-659 version declaration | `c6262d55` | `7884d777` | 48077202158 |
| #664 | HAMCP-648 result-quality labels | `7918b6a6` | `c93746ab` | 48088054318 |
| #665 | HAMCP-644 native reload, restart, backup | `c6d233dc` | `edfb663e` | 48316982704 |
| #666 | HAMCP-645 eight native reads | `0b11991d` | `5da5b9ee` | 48125028660 |
| #667 | HAMCP-601 group lists, text uncut | `2bac67f7` | `f3f06929` | 48152684987 |
| #668 | HAMCP-642 native YAML read | `4a83fea0` | `beb36343` | 48193955412 |
| #669 | HAMCP-661 deterministic absence checks (tests) | `391ab460` | `3ed8c861` | 48137530781 |
| #670 | HAMCP-638 native fan, power, helper controls | `e7f97758` | `d9f12bd9` | 48213261361 |
| #671 | HAMCP-643 options reader | `6a87bbba` | `d95d4c0f` | 48447295858 |
| #672 | HAMCP-632 trace config id | `4a295d0f` | `2281444c` | 48228563248 |
| #673 | HAMCP-647b completeness labels | `605bb997` | `2bedc77b` | 48175852138 |
| #674 | HAMCP-601 include_subentries | `07267e79` | `2b9eceeb` | 48227095070 |
| #675 | HAMCP-601 four native Core reads | `ef471461` | `2a4ad91a` | 48339710640 |
| #676 | HAMCP-663 Core 2026.12.1 CI binding | `7910a877` | `cf3df709` | 48227995558 |
| #677 | HAMCP-640 native dashboard reads, skill guide | `09d4cb40` | `448b4670` | 48377674878 |
| #678 | HAMCP-666 analysis paging | `8b7dbb9b` | `1892831d` | 48295554928 |
| #679 | HAMCP-634 bulk exposure read | `991ab90e` | `df210c17` | 48466462573 |
| #680 | HAMCP-635 docs sweep | `5885d8cc` | `9a1c55b1` | 48462279498 |
| #681 | HAMCP-601 relative times, 100-id lookup | `7b9f923b` | `a96f838d` | 48479393199 |
| #682 | HAMCP-643 flow-helper search | `89a94714` | `d1c1b216` | 48502922092 |
| #683 | HAMCP-646 render_template parity | `fcbb9c74` | `b17c2810` | 48632698554 |
| #684 | HAMCP-641 native dashboard save | `93c77fa1` | `819bf7c3` | 48574388289 |
| #685 | HAMCP-643 search option tests | `374bdb27` | `6b02974a` | 48552980912 |
| #686 | HAMCP-673 Matter diagnostics opt-in | `a19db435` | `9f8e6c3a` | 48651825010 |
| #687 | HAMCP-674 service translations | `25cf557c` | `2490f794` | 48660672413 |
| #688 | HAMCP-621 native list_themes | `3106bd24` | `7e04f0f6` | 48690173777 |
| #689 | HAMCP-652 retire delegated reads | `f82df45a` | `b66e63aa` | 48730555332 |

### Review record

One reviewer per pull request for its whole life. Cursor means grok-4.7-xhigh-fast
through the hardened launcher; Codex is the reviewer of record only where a
real security control was at stake, and the model is in each review copy.
CR is CHANGES_REQUIRED and RWFU is READY_WITH_FOLLOW_UP. "Change after the last
review" lists what the merged head holds beyond the last reviewed head, apart
from the tip of `release/2.16.0` merged in. A check by the architect or the
orchestrator is a self-family check, not independent review. The source is the
review copies and the architect's ready notes and handoff entries in the
owner's handoff store. Nothing here records a
READY from the reviewer of record for #659, #661, #665, #671, #683 or #684;
the closures are in the exceptions below.

| PR | Reviewer of record | Rounds | Last reviewed head | Change after the last review | Who checked it |
| --- | --- | --- | --- | --- | --- |
| #654 | Cursor | r1 CR, r2 RWFU | `c2b0c353` | none | n/a |
| #655 | Cursor | r1 RWFU | `e484eb63` | none | n/a |
| #656 | Cursor | r1 CR, r2 READY | `7629786d` | none | n/a |
| #657 | Codex | r1 CR, r2 READY | `8ba0b1bc` | docs only: D50-D55 recorded (78caa651), two tip merges (auto-clean) | architect, self-family; the decisions sections were not re-reviewed |
| #658 | Codex | r1 CR, r2 RWFU | `3293a93d` | docs only: D56 recorded (85eeb2bd), wording aligned (03a6c2fc), three tip merges (one hand-resolved in `docs/README.md`) | architect, self-family; not re-reviewed |
| #659 | Cursor | r1 CR, r2 CR (round 2 of 2) | `04baac26` | docs only: r2 findings fixed (20749ccd), D57-D62 recorded (47f4b2b0), tip merges (one hand-resolved in `docs/README.md`) | architect, self-family; no READY on file |
| #660 | Cursor | r1 READY | `aeb31d9e` | base merge only (auto-clean) | architect, checked |
| #661 | Cursor | r1 CR, r2 CR (round 2 of 2) | `22cc6fba` | docs only: r2 findings fixed (1c97d888) | architect, self-family; no READY on file |
| #662 | Cursor | r1 RWFU | `c1fa5f19` | docs and test only (f556ddfc), base merge auto-clean | architect, self-family; not re-reviewed |
| #663 | Cursor | r1 CR, r2 READY | `c6262d55` | none | n/a |
| #664 | Cursor | r1 CR, r2 READY | `7918b6a6` | none | n/a |
| #665 | Codex (Cursor mutation-only passes) | r1 CR, r2 CR, r3 BLOCKED on independent mutation evidence | `0a783649` | tests only (5cd7f6c2, D41, nine mutants) and two tip merges (one hand-resolved: 39 files differ from the automatic merge of its two parents, namely the two matrix docs, the `errors.py` name union of `NativeOperationalError` with the tip's `NativeEnvelopeFailed` and `SealFailed`, 35 test files of registered-count literals and `tests/test_hamcp319_no_redirect.py`, which drops both parents' client rows (corrected in 2.17, D85); no other source file differs) | architect, self-family; merges recomputed; the Cursor mutation re-run on c6d233dc reports all nine mutants killed |
| #666 | Cursor | r1 CR, r2 READY | `240f2fe7` | base merge only (auto-clean) | architect, checked |
| #667 | Cursor | r1 CR, r2 CR, r3 READY (owner-authorized extra round, D34) | `2bac67f7` | none | n/a |
| #668 | Cursor | r1 CR, r2 READY | `f678a614` | base merge only, hand-resolved in the two matrix docs | architect: no source change beyond the automatic merge |
| #669 | Cursor | r1 READY | `391ab460` | none | n/a |
| #670 | Cursor | r1 CR, r2 CR, r3 READY (owner-authorized extra round, D39/D40) | `005b8cf1` | base merge only, hand-resolved in `ci/version-gate-allowlist.json` and the two matrix docs | architect: no source change |
| #671 | Codex (Cursor mutation-only passes) | r1 CR, r2 BLOCKED on mutation verification | `05893bf4` | tests only (445a0c2a, 98ecabc9; D36, D44, D48) and one tip merge hand-resolved in `tests/test_hamcp537_config_files.py` | architect, self-family: recomputed the tip merge 6a87bbba (only `tests/test_hamcp537_config_files.py` hand-resolved; `options_reader.py` byte-identical to the Codex-reviewed 05893bf4). Cursor mutation-only pass r4 (D48): the nine survivors killed |
| #672 | Cursor | r1 CR, r2 RWFU | `5829b35a` | tool-description text and two tests (4a295d0f), tip merge hand-resolved in a test file | architect, self-family (D45); no Cursor round |
| #673 | Cursor | r1 READY | `605bb997` | none | n/a |
| #674 | Cursor | r1 CR, r2 READY | `6c845668` | base merge only, hand-resolved in the two matrix docs | architect: no source change |
| #675 | Cursor | r1 RWFU | `ccdf253e` | a docstring, a doc and a test (0fd850ef) and tip merges (one hand-resolved in `core_reads.py` and one test) | architect, self-family; the hand merge is a pure union |
| #676 | Cursor | r1 READY | `7910a877` | none | n/a |
| #677 | Cursor | r1 CR, r2 RWFU | `385a94be` | one docstring (68694b3f) and a tip merge hand-resolved in matrix docs, `capabilities.py` (4 lines in its own rows) and test count literals | architect, verified |
| #678 | Cursor | r1 READY | `8b7dbb9b` | none | n/a |
| #679 | Cursor | r1 CR, r2 READY | `e714bbfa` | base merge only (auto-clean) | architect, self-family: recomputed the tip merge 991ab90e, identical to the automatic merge |
| #680 | Cursor | r1 READY | `b09c2a6d` | base merge only (auto-clean) | architect, self-family: recomputed the tip merge 5885d8cc, identical to the automatic merge |
| #681 | Cursor | r1 RWFU | `3d1b6ab6` | docs and tests, plus a comment-only source edit (7b9f923b) | architect, self-family: verified 7b9f923b (docs fix b8d1d1a1 with a pin test, automatic tip merge a485387c, D35 comment-only commit) |
| #682 | Cursor | r1 CR, r2 RWFU | `67614c8f` | docs and tests only (89a94714) | architect, self-family: verified 89a94714 (matrix phrase on four lines plus one pin test); the orchestrator reproduced the `:1578` mutant |
| #683 | Codex (Cursor mutation-only pass) | r1 CR, r2 CR, r3 CR, r4 BLOCKED on mutation evidence | `96585159` | base merges only (one hand-resolved in `docs/READ_COVERAGE_MATRIX.md`) | architect recomputed the merge: the one hand-resolved hunk is in `docs/READ_COVERAGE_MATRIX.md` and no source file differs from the automatic merge |
| #684 | Codex | r1 CR, r2 CR, r3 CR, r4 CR (test-coverage High R3-M1 open) | `00b55233` | tests only (93c77fa1, D71) and an auto-clean tip merge | architect and orchestrator, self-family; D71 |
| #685 | Cursor | r1 RWFU | `d080ff6b` | tests only (374bdb27) | architect, self-family: verified the 374bdb27 diff (one test file); the orchestrator reproduced Builder D's four mutants, all killed (`:342`, `:276`, `:170`, `:196`) |
| #686 | Cursor | r1 CR, r2 RWFU | `a19db435` | none | n/a |
| #687 | Cursor | r1 RWFU | `47c250b4` | docs and one test (97128590), comment-only source edits (25cf557c, D78), tip merge hand-resolved in matrix docs and two tests | architect, verified; orchestrator AST check: comment-only |
| #688 | Cursor | r1 CR, r2 READY | `3106bd24` | none | n/a |
| #689 | Cursor | r1 RWFU, r2 READY | `f82df45a` | none | n/a |

### Owner-accepted exceptions

- **Mutation assurance closed by a separate Cursor pass.** The Codex-reviewed
  #665, #671, #683 and #684 ended a Codex round BLOCKED or
  CHANGES_REQUIRED on mutation assurance or coverage. They were closed by the
  owner decisions D36 and D41 (#665), D36, D44 and D48 (#671), D68, D70 and D72
  (#683) and D67, D69 and D71 (#684), with Codex still the reviewer of record.
  They are not recorded as READY.
- **Docs-only follow-ups.** #659 and #661 each ended a second Cursor round
  CHANGES_REQUIRED, both on docs findings. The corrections landed after the
  review (#659: 20749ccd; #661: 1c97d888) and the architect checked them as a
  self-family check, with no delta round. There is no READY from the reviewer
  of record for either.
- **Class sweep (HAMCP-689, D79, D80).** Ten delegated-read lease paths: four
  leased by a nested acquire, six declaration gaps scheduled for 2.17. None is
  fixed in 2.16.
- **Evidence Core (D83).** The Evidence tier runs on the CI-bound Core
  2026.12.1, not on the production Core 2026.12.2; the release notes disclose
  this. Binding 2026.12.2 in CI is a 2.17 row.
- **Real-Core coverage (D82, HAMCP-697).** Eight native reads (D82's list: six twins plus native `ha_config_get_yaml`
  and `ha_get_skill_guide`) have unit and
  fixture evidence only, and 2.17 adds the real-Core checks.
- **Reads kept delegated (D74, D77, D81).** See the release notes.

### Final release head

Head 240108c2 (the `release/2.16.0` tip). Every row below is for that head.
- Integration review over `main..release/2.16.0`: Cursor (grok-4.7-xhigh-fast, hardened launcher), READY_WITH_FOLLOW_UP, round
  1. Findings R2160-01 (Medium) to R2160-04 (Low), all non-blocking; the
  architect accepted R2160-01 as a 2.17 follow-up with the head unchanged, and
  R2160-01 to R2160-04 are in HAMCP-699 and HAMCP-700. Copy:
  `cursor-hass-mcp-admin-release-2160-integration-r1.md` in the architect
  review store.
- Evidence tier, on Core 2026.12.1 (D83): local Evidence passed 18/18 steps,
  18,638 tests, 21 skipped (validation.json sha256 prefix abea4bb4). Josh
  dispatched the full-tier `ci.yml` run 48833924103 on the head: 22 of 22
  jobs succeeded. Core evidence run 48831777669 and Policy locks run
  48831777603 succeeded.
- Release pull request CI, run 48831777507 attempt 2 (Josh's full rerun, D86):
  21 of 21 jobs succeeded. Attempt 1 had cancelled unit shard 9 at its
  30-minute limit (HAMCP-702).
- Readiness sweep (`release-planning`, `release_readiness.py`): 2 of 3. The
  support window and the contract matrix are ready; Core evidence reports
  "fixture 2026.12.1: absent" because the checker expects the fixture named
  for the current Core while the workflow names it for the newest signed
  entry (2026.11.3). In Core evidence run 48831777669, 19 jobs succeeded and 3
  were skipped (none failed). Josh accepted 2 of 3 for this release (D87); the
  checker fix is HAMCP-701.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Met.** Release pull request #691 (head 240108c2) ran CI
run 48831777507 attempt 2 (21 of 21 jobs) and the dispatched full-tier run
48833924103 (22 of 22); it merged to `main` as 487a5de1 on 2026-12-11.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.** Publish run 48858372560 attempt 2 succeeded
(attempt 1 was cancelled at unit shard 8, HAMCP-702). It published tag `v2.4.2-beta.20` on
487a5de1, the prerelease "HA MCP Engineering Server 2.4.2-beta.20" and image
`ghcr.io/jeter-1/hass-mcp-engineering-beta` digest
`sha256:275512915e52307450e41b56134160777d0fd5b04969605adf021f7b962171e6`.
The post-publication watchdog run 48872616340 succeeded.

## 4. Installed read-only acceptance (separately authorized, after deploy)

Josh installed 2.4.2-beta.20 on Core 2026.12.2 (a VM 400 snapshot and a cloud
backup were taken first). CI evidence is on Core 2026.12.1; production runs
2026.12.2 (D83). Josh accepted the release with notes on 2026-12-11 (D88). The
results below come from the architect's record and Home Assistant admin's
reports; this document does not re-observe them.
- Post-release verify: PASS. The catalog is 133 tools (116 Engineering and 17
  delegated) and admission was 40 compatible and 0 withheld on Core 2026.12.2.
  The wording of item 10's refusal is a 2.17 polish; D43 is met.
- Read sweep of 61 reads: 59 PASS, 0 FAIL, 1 REFUSED, 1 SKIPPED.
- Dashboard follow-up: the startup dependency prewarm cannot list Core
  dashboards, so analyses omit dashboard evidence until the first
  user-triggered build after a restart (HAMCP-703; workaround: one analysis
  with `refresh_index=true` after a restart). The effect is confirmed live;
  the cause is inferred from source.

## Rollback

There is no in-place rollback; restore the pre-deploy full Home Assistant
backup or VM snapshot (release notes, "Rollback"). The target is
2.4.2-beta.19: tag `v2.4.2-beta.19`, commit
cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c`,
OCI manifest digest
`sha256:661f3f4fea51cdc3f62abdcd31155f4d93e145425972cb3dd95ed4636dcda519`.
Restoring removes the stored plans and the audit log written since the
backup. The release notes ("Rollback") state this from the storage,
provider and option changes that landed.
