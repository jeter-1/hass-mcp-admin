# Engineering 2.4.2-beta.20 acceptance

**Status: in progress.** This contract covers the 2.16.0 build, released as
2.4.2-beta.20. It follows 2.4.2-beta.19 (the 2.15.0 build, HAMCP-608, #652).
Its content landed through item pull requests #654-#689 into the
`release/2.16.0` integration branch (#654, #655 and #656 had base `main` and
merged there first; `release/2.16.0` contains them through a merge of `main`).
Section 1 records the item pull requests. The final release pull request
completes every section marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA20_RELEASE_NOTES.md`](V2_4_2_BETA20_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.20`, following 2.4.2-beta.19. The approved
2.16.0 plan names this version. The change to `config.yaml` and `version.py`
is a protected-file edit. The owner named it: decision D21 (Josh, 2026-12-08,
"QJ - yes"), recorded in the owner decision record kept outside this
repository. "2.16.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.19 (#652),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.20 is materialized once on `release/2.16.0`, created from `main`
at d2f636bc, and item pull requests carry no version change of their own
(#663 declared it).

The release is materialized in all three version authorities, with no staged
declaration left. Nothing is published or deployed.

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

**Partly recorded; the final-head rows are pending.**

### Item pull requests

Each item pull request merged with its own `validate` run green on the merged
head. Pull requests into `release/2.16.0` run the Fast checks and CI under the
`release/*` base exception in `AGENTS.md`, with no per-item Evidence. #654,
#655 and #656 had base `main`; their runs are listed the same way. Reviewer
identities, review rounds, reviewed heads and the commits after each review
come from the register rows and review copies in the owner's handoff store and
are not repeated here; the final release pull request binds them. Review
record: **pending**.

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

### Owner-accepted exceptions

- **Mutation assurance closed by a separate Cursor pass.** The Codex-reviewed
  #665, #671, #683 and #684 ended a Codex round BLOCKED or
  CHANGES_REQUIRED on mutation assurance or coverage. They were closed by the
  owner decisions D36 and D41 (#665), D36, D44 and D48 (#671), D72 (#683) and
  D71 (#684), with Codex still the reviewer of record. They are not recorded as
  READY.
- **Docs-only follow-ups.** Review-closure basis for #659 and #661 (each ended a
  second round CHANGES_REQUIRED): **pending confirmation** from the architect.
- **Class sweep (HAMCP-689, D79, D80).** Ten delegated-read lease paths: four
  leased by a nested acquire, six declaration gaps scheduled for 2.17. None is
  fixed in 2.16.
- **Evidence Core (D83).** The Evidence tier runs on the CI-bound Core
  2026.12.1, not on the production Core 2026.12.2; the release notes disclose
  this. Binding 2026.12.2 in CI is a 2.17 row.
- **Real-Core coverage (D82, HAMCP-697).** Six native twins have unit and
  fixture evidence only, and 2.17 adds the real-Core checks.
- **Reads kept delegated (D74, D77, D81).** See the release notes.

### Final release head

**Pending.**
- Integration review over `main..release/2.16.0`: not run.
- Evidence tier: runs once, on the final release head, on Core 2026.12.1
  (Josh dispatches the full-tier `ci.yml` run in the Actions web UI). Not run.
- Readiness sweep (`release-planning`): not run.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Pending.**

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Pending.**

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. **Pending.** The final release pull request names each read. The
post-release Home Assistant admin live check confirms the native twins that
D81 keeps a delegated fallback for (`render_template`, `list_services`,
`get_entity`).

## Rollback

There is no in-place rollback; restore the pre-deploy full Home Assistant
backup or VM snapshot (release notes, "Rollback"). The target is
2.4.2-beta.19: tag `v2.4.2-beta.19`, commit
cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c`,
OCI manifest digest
`sha256:661f3f4fea51cdc3f62abdcd31155f4d93e145425972cb3dd95ed4636dcda519`.
Restoring removes the stored plans and the audit log written since the
backup. The final release pull request confirms this from the storage,
provider and option changes that landed.
