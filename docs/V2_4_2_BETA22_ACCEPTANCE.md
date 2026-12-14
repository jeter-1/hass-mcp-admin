# Engineering 2.4.2-beta.22 acceptance

**Status: released and accepted (D37, Josh, 2026-12-13).** This contract
covers the 2.17.1 hotfix, released as 2.4.2-beta.22. It follows
2.4.2-beta.21 (the 2.17.0 build, HAMCP-709, #724). Its content landed through
item pull requests #726, #727 and #728 into the `release/2.17.1` integration
branch. Release pull request #729 merged it to `main` as 01da738d on
2026-12-13, and it is published (section 3). The publication and
installed-acceptance records, and the Core evidence record (D36), were
filled in after release by the post-release documentation pull request.

See also the release notes:
[`V2_4_2_BETA22_RELEASE_NOTES.md`](V2_4_2_BETA22_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.22`, following 2.4.2-beta.21. The owner
named this version for the 2.17.1 hotfix: decisions D32 (Josh, 2026-12-13,
"J27 yes") and D33 (Josh, 2026-12-13, "And 2.17.1"), recorded in the owner
decision record kept outside this repository. The change to `config.yaml`
and `version.py` is a protected-file edit, limited to the version line, and
D32 names it. "2.17.1" names the build, not the version string.

**Why the version was materialized up front.** When `release/2.17.1` was
cut from `main` at 284d0ea1, `main` carried 2.4.2-beta.21 (#724). CI
validates every pull request against `origin/main`, whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`): a pull
request that changes Engineering runtime files must carry a version newer
than `main`. So 2.4.2-beta.22 was materialized once on `release/2.17.1`, and
item pull requests carried no version change of their own.

The version is materialized in all three version authorities
(`config.yaml`, `version.py` and `scripts/validate_addon_metadata.py`), with
no staged declaration left. It is published (section 3) and installed
(section 4).

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages. It does not lift the hold on
ha-mcp 9.4.0 or the `ha_mcp_tools` component.

## Items

Each item was reviewed in its own pull request into `release/2.17.1`.
Section 1 binds each pull request's evidence.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-741 | Version declaration 2.4.2-beta.22 (owner decisions D32, D33) | landed (#727) |
| HAMCP-736 | Bounded governance read for `handoff_generation`, so a large governance history no longer runs whole on the event loop (owner decisions D30, D31) | landed (#726) |
| HAMCP-739 | The approval panel's review inbox and review page no longer rebuild the plan projection index on the event loop before they load (owner decision D34); the stuck-records page and `list_change_plans` are not included | landed (#728) |

## 1. Source and offline acceptance

### Item pull requests

Pull requests into `release/2.17.1` run the Fast checks and CI under the
`release/*` base exception in `AGENTS.md`, with no per-item Evidence. Each
row gives the pull request's last head, its merge commit into
`release/2.17.1`, and the CI run on that last head.

| PR | Item | Last head | Merge commit | CI run |
| --- | --- | --- | --- | --- |
| #727 | HAMCP-741 version declaration | `bf75a6b7` | `bbf0af70` | 49172723717 (21 of 21 jobs) |
| #726 | HAMCP-736 bounded governance read | `6f368e16` | `6aeb84d2` | 49175400287 (21 of 21 jobs) |
| #728 | HAMCP-739 panel skips the projection rebuild | `774f38b7` | `984d2513` | 49188296253 (21 of 21 jobs) |

Full unit suite runs: #726 on 6f368e16, 19,408 tests, 90 skipped; #728 on
95fb49c7 (its authored commit; 774f38b7 merges it with the tip 6aeb84d2 and
its remerge-diff is empty), 19,377 tests, 90 skipped.

Offline evidence for each item covers success and refusal paths and negative
reachability:
- **#726** (`tests/test_hamcp736_handoff_bounded_governance.py`) covers:
  - the 20-plan limit and the 2 MiB budget;
  - a stale navigation or projection index disclosed, not rebuilt;
  - unsafe, unreadable, absent and over-budget plans counted under their own
    reasons;
  - a requested plan outside the newest page;
  - no "not found" item for a requested plan that was withheld, unreadable
    or over the budget;
  - a safety-detector exception on one stored plan withholds only that plan
    while its siblings still read (r1 finding HAMCP736-R1-CRASH-TEST);
  - the withheld marker is never serialized
    (`test_marker_is_never_serialized`).
- **#728** (`tests/test_hamcp739_panel_projection_bound.py`) covers:
  - no index rebuild on either panel load, and no event-loop stall from one;
  - every candidate still validated through `_load_for_projection`;
  - a tampered or projection-failed candidate still excluded while the index
    is stale;
  - `list_plans` still refreshing the index after panel use;
  - `/records` output unchanged by P1.

Each guard in both modules has a mutant that the module's tests detect.

### Review record

One reviewer per pull request for its whole life. Cursor means
grok-4.7-xhigh-fast through the hardened launcher. CR is CHANGES_REQUIRED and
RWFU is READY_WITH_FOLLOW_UP. The source is the review copies in the
architect review store, kept outside this repository. A check by the
architect or the orchestrator is a self-family check, not independent
review.

| PR | Reviewer of record | Rounds | Last reviewed head | Change after the last review | Who checked it |
| --- | --- | --- | --- | --- | --- |
| #727 | Cursor | r1 RWFU | `1fab89af` | beta.21 release notes item 12 only (bf75a6b7, r1 finding R727-01) | architect, self-family; no delta round |
| #726 | Cursor | r1 CR, r2 READY | `6f368e16` | none | n/a |
| #728 | Cursor | r1 READY | `774f38b7` | none | n/a |

The #726 r1 findings were HAMCP736-R1-CRASH-TEST (High) and
HAMCP736-R1-NOT-FOUND-ITEM (Medium); r2 found both resolved.

### Final release head

Head 0a960001 (the `release/2.17.1` tip, tree bdaf1a47). Every row below is
for that head unless it says otherwise.
- Integration review over `main..release/2.17.1`: Cursor (grok-4.7-xhigh-fast,
  hardened launcher), READY_WITH_FOLLOW_UP, round 1, on 984d2513 (the tip
  after #728). It found no runtime defect. One finding, R729-01 (Low,
  non-blocking): the changelog, these notes and this acceptance still said
  HAMCP-736 and HAMCP-739 had not landed. Docs pull request #730 (HAMCP-744)
  corrected it and completed the release notes, and merged into
  `release/2.17.1` as 0a960001. #730 changes documentation only
  (`984d2513..0a960001`). The architect reported checking it, a self-family
  check; no Cursor round was run on #730 and there was no delta round on
  #729. Copy:
  `cursor-hass-mcp-admin-729-r1.md` in the architect review store.
- Evidence tier: local Evidence passed 18/18 steps. The unit suite was reused
  from the release pull request CI run 49199657468 attempt 1 for tree
  bdaf1a47 (HAMCP-365): 19,434 results over 11 shards, 21 skipped, no unit
  test run locally (validation.json sha256 prefix 07f4a59a). Five protected
  paths were declared: `config.yaml`, `version.py`, `handoff/provider.py`,
  `governance/storage.py` and `governance/service.py`. The image build,
  multi-architecture build, real Home Assistant lanes and exact-image lanes
  are CI evidence.
- Release pull request CI, run 49199657468 attempt 1: 21 of 21 jobs
  succeeded. Policy locks runs 49199653624 and 49203696653, both
  `pull_request_target` runs on head 0a960001, succeeded.
- Full-tier `ci.yml` run 49201042229, dispatched by Josh on
  `release/2.17.1`: 22 of 22 jobs succeeded, including Real HA ha-2026-12-2
  (current) and Real HA ha-2026-12-1 (rollback), and both exact-image lanes
  with the manifest gate.
- Core evidence: **not applicable** (D36). `main..release/2.17.1` changes no
  path in the pull-request path filter of `core-release-evidence.yml`, so no
  Core evidence run exists for this head. The runtime change is covered by
  the release pull request CI run 49199657468 (Real HA ha-2026-12-2 and both
  exact-image lanes) and the full-tier dispatch 49201042229 (current Core
  2026.12.2 and rollback Core 2026.12.1). The last Core evidence run of the
  runtime base is 2.17.0's run 49122401154 (on d232173d, succeeded). No
  `core-release-evidence.yml` dispatch was run.
- Readiness sweep (`release-planning`, `release_readiness.py` with the
  contract run 49201042229): 2 of 3. The support window (Core 2026.12.2,
  ha-mcp 9.2.0) and the contract matrix are ready; Core evidence reports no
  run of this head, recorded as not applicable (D36).
- `2.4.2-beta.22` is materialized with exact document resolution
  (`scripts/codex-context.py` at 0a960001: active acceptance this document,
  118 tools, no inconsistencies).

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Met.** Release pull request #729 (head 0a960001) ran CI
run 49199657468 attempt 1 (21 of 21 jobs) and the dispatched full-tier run
49201042229 (22 of 22); it merged to `main` as
01da738d127561222e3d710e6950260cdf24181c on 2026-12-13.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.** Publish run 49206008800 attempt 1 succeeded
(32 of 32 jobs). It published tag `v2.4.2-beta.22` (tag object
dd190bc4d4b59fed32f224dd03d707927916ce69) on 01da738d, the prerelease "HA MCP
Engineering Server 2.4.2-beta.22" and image
`ghcr.io/jeter-1/hass-mcp-engineering-beta` digest
`sha256:09be10ec08e7da90794bee97c281a0f6869f28b991760e500db9d8d853e8836c`
(image tags `2.4.2-beta.22` and `sha-01da738d127561222e3d710e6950260cdf24181c`).
The second publish run, 49206034782 (`workflow_run`), succeeded with its
publishing jobs skipped; a third, 49206016650, was cancelled by the
workflow's concurrency group. The post-publication watchdog runs 49209255560
and 49209325162 succeeded.

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. **Accepted (D37).** It is the architect's post-release verify, run by the
Home Assistant admin session and reported back to Josh, with identifiers
withheld. Every step is a read, except the optional step 5:
0. **Server health.** Engineering 2.4.2-beta.22, the Core version and
   authority disposition, and 118 tools. The Core authority recovery counts
   (retirements, `retired_at`, `last_restored_at`) are the baseline for the
   later steps.
1. **`handoff_generation` with default arguments (HAMCP-736).** Report the
   call time, the size, the items returned against the total, and the
   `governance_plans` coverage row with any reasons. Walk every page with
   the cursor: each item exactly once, and no `stale_cursor`. Run it a second
   time and time it again. Then read server health: no new Core authority
   retirement during or right after the calls.
2. **`handoff_generation` with `change_plan_ids`.** Pass one real plan id
   and one well-formed id that does not exist. Expect the real plan, and one
   "Requested change plan was not found" item naming only the made-up id.
3. **Approval panel load (HAMCP-739).** Josh opens the approval inbox and
   reports roughly how long it took to load (40+ s on beta.21). Then read
   server health: no new retirement.
4. **Audit log.** Any Core authority reconcile event (trigger
   `failure_retry`) since the install, and when.
5. **Optional governed backup, only if Josh approves it in the normal
   governed flow.** One `create_backup_plan`, the same as the beta.21
   acceptance item 12. Josh approves it in the panel and it is applied right
   away. Expect `succeeded_verified`, with no new retirement. This would prove
   HAMCP-713 and HAMCP-739 live.

`list_change_plans` is not called in this run: it is not fixed (HAMCP-738).

**Results.** The Home Assistant admin session observed Engineering
2.4.2-beta.22 (build 01da738d) installed on Core 2026.12.2, and Josh
accepted that installed release on 2026-12-13 (D37, "Yes"). The
results below come from the Home Assistant admin session's report and the
architect's record; this document does not re-observe them. The verify ran
on 2026-12-13, 22:08-22:16 CST. Every step passed:
- Step 0: Engineering 2.4.2-beta.22, build 01da738d; Core 2026.12.2; Core
  authority 41 compatible and 0 withheld; 118 tools (115 and 3). Retirements
  0, index generation 1 (the startup reconcile at 22:07:15).
- Step 1 (HAMCP-736): the first call took 2,790 ms server-side (3,272 ms in
  the audit log; beta.21 took 46.5 s, and timed out after 89.9 s in the read
  sweep), with no Home Assistant request. Page 1 was 59,860 characters with
  20 of 25 items; page 2 returned the other 5 in 14 ms with `has_more` false.
  The walk returned 25 unique items, none twice, and no `stale_cursor`. The
  second call took 2,935 ms. The `governance_plans` row was partial, with
  only the reason `governance_projection_failure` (`items_examined` 20,
  `failed_items` 27; see the notes below). No new retirement after the calls.
- Step 2: one real plan and one made-up id returned in 2,143 ms with 7
  items: the real plan, and exactly one "Requested change plan was not
  found" item, naming only the made-up id.
- Step 3 (HAMCP-739): Josh reported that the approval inbox opened
  near-instantly (40+ s on beta.21). No new retirement after it.
- Step 4: one Core authority reconcile only (the startup one); no
  `failure_retry`.
- Step 5 (run; Josh approved the test backup in the panel): the governed
  `create_backup_plan` plan was created at 22:11:11, approved at 22:11:25,
  applied at 22:11:35 and dispatched at 22:11:38, and reached
  `succeeded_verified` at 22:15:31 (3 min 57 s). The backup inventory went
  from 9 to 10 with the exact name. No retirement before or after. This
  proves HAMCP-713 (2.17.0) and HAMCP-739 live: beta.21's same test was
  refused before dispatch.

Not read: the panel load time (Josh's report only) and the byte sizes of
page 2 and of step 2's reply.

Unexpected observations, accepted as 2.18 notes (D37), none of which blocks
acceptance:
1. The `governance_plans` row counts 27 failed items against a 20-plan
   window. By design, projection failures come from the store-wide
   projection index (see the release notes, What changed), but the row
   reads as if 27 of 20 plans failed (HAMCP-743).
2. Applied, verified change plans are listed in the handoff as "pending: not
   verified completed work", and `items_by_status` shows 0 verified,
   including for a plan whose verification is `verified` (HAMCP-745,
   Medium). It is not new: read from the source, beta.21's handoff counts a
   plan as verified only when its verification status is `passed`, which
   governed operational plans and contract-v2 applies never write.
3. The runtime health in the handoff was captured without an active Home
   Assistant probe. This matches the source: the handoff records runtime
   health as captured without an active Home Assistant probe, with cached
   coverage (`handoff/provider.py`).
4. The backup task was observed for 3 min 51 s although Home Assistant had
   finished by 22:13:35; it was verified at the next reconcile, about 2
   minutes later (the existing cadence; HAMCP-743).
5. Reprobes went from 0 to 5 and verification attempts from 1 to 6 during
   the backup; recovery stayed stable, with no retirement (HAMCP-743).
6. `lease_commits` (40) exceeds `lease_attempts` (35) (HAMCP-743).

The failed beta.21 test backup plan is still shown as a failed, unconsumed
plan. That is accurate, and needs no action.

## Rollback

As in the release notes, Rollback. There is no in-place rollback. Recovery is
restoring the pre-deploy full Home Assistant backup, or the VM snapshot, both
taken before the deploy; that returns Engineering 2.4.2-beta.21 (tag
`v2.4.2-beta.21`, commit 0b8dd9a4, image digest
`sha256:6c5cd7d4d06d65dd79df3a00ec67313d692c74fb25cb068d6b525cb604d4c1a1`)
with ha-mcp 9.2.0. No stored format changed and no add-on option changed;
beta.22 writes nothing under `/data` that beta.21 does not already write
(checked against the diff; see the release notes). Restoring reverts every
Home Assistant change made since the backup or snapshot; whether to restore,
and which, is Josh's decision.
