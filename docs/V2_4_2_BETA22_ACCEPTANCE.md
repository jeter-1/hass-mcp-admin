# Engineering 2.4.2-beta.22 acceptance

**Status: items landed; stages 2-4 pending.** This contract covers the
2.17.1 hotfix, released as 2.4.2-beta.22. It follows 2.4.2-beta.21 (the
2.17.0 build, HAMCP-709, #724). Its content landed through item pull
requests #726, #727 and #728 into the `release/2.17.1` integration branch.
The final release pull request into `main` (#729) completes every section
marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA22_RELEASE_NOTES.md`](V2_4_2_BETA22_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.22`, following 2.4.2-beta.21. The owner
named this version for the 2.17.1 hotfix: decisions D32 (Josh, 2026-12-13,
"J27 yes") and D33 (Josh, 2026-12-13, "And 2.17.1"), recorded in the owner
decision record kept outside this repository. The change to `config.yaml`
and `version.py` is a protected-file edit, limited to the version line, and
D32 names it. "2.17.1" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.21
(#724), and CI validates every pull request against `origin/main`, whatever
its base (`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`):
a pull request that changes Engineering runtime files must carry a version
newer than `main`. So 2.4.2-beta.22 is materialized once on
`release/2.17.1`, created from `main` at 284d0ea1, and item pull requests
carry no version change of their own.

The version is materialized in all three version authorities
(`config.yaml`, `version.py` and `scripts/validate_addon_metadata.py`), with
no staged declaration left. Nothing is published or deployed.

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

**Pending.** The final release pull request into `main` binds the final head:
its Cursor integration review over `main..release/2.17.1`, the single
Evidence tier log, the readiness sweep and `2.4.2-beta.22` materialized with
exact document resolution.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Pending.**

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Pending.**

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. **Pending.** It is the architect's post-release verify, run by the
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
