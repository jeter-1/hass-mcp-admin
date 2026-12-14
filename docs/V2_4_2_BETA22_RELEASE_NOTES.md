# Engineering 2.4.2-beta.22 release notes

**Status: released and accepted (D37, 2026-12-13).** Engineering
2.4.2-beta.22 is the 2.17.1 hotfix. It builds on 2.4.2-beta.21 (the 2.17.0
build, HAMCP-709, #724). Its content landed through item pull requests #726,
#727 and #728 into the `release/2.17.1` integration branch, created from
`main` at 284d0ea1. Release pull request #729 merged it to `main` as
01da738d on 2026-12-13. It is published as tag `v2.4.2-beta.22` (a
prerelease) and image
`sha256:09be10ec08e7da90794bee97c281a0f6869f28b991760e500db9d8d853e8836c`.
The Home Assistant admin session observed it installed on Core 2026.12.2,
and Josh accepted it as installed (D37); both
fixes are proven live (see Evidence).

The owner authorized the hotfix when accepting 2.4.2-beta.21 with notes
(D30), and named its version (D32) and its release name (D33). It addresses
two things the beta.21 installed acceptance found:
- `handoff_generation` on a large house read the whole governance plan
  history on the event loop, which could time out the call and retire Core
  authority (HAMCP-736, D30, D31).
- Loading the approval panel's review inbox or review page rebuilt the plan
  projection index on the event loop. On a large house that could retire
  Core authority, so an apply made right after approving failed before
  dispatch. That is how 2.4.2-beta.21's installed governed test backup
  (item 12) failed (inferred from the code and the owner's report of a 40+ s
  page load; not measured). The owner added it to this hotfix (HAMCP-739,
  D34).

Acceptance: [`V2_4_2_BETA22_ACCEPTANCE.md`](V2_4_2_BETA22_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

Both planned items and the version declaration have landed. The repository
tracker for the release pull request and these notes is HAMCP-744; the
version declaration is HAMCP-741 (#727, owner decisions D32 and D33).
Release pull request #729 merged `release/2.17.1` (head 0a960001) to `main`
as 01da738d127561222e3d710e6950260cdf24181c. The tag `v2.4.2-beta.22` points
at that commit.

As in beta.21, ha-mcp 9.2.0 stays installed and three delegated reads stay
behind the Engineering endpoint until 2.18. ha-mcp 9.4.0 and the
`ha_mcp_tools` component stay held.

## Before you upgrade

- **Tool catalog.** 118 tools, unchanged from beta.21 (see Tool catalog).
  No tool is added, removed or renamed.
- **`handoff_generation` governance section.** It now lists at most the 20
  newest change plans, or the requested `change_plan_ids`, and loads at most
  2 MiB of stored plan records per handoff (HAMCP-736). What it leaves out
  it counts in the `governance_plans` coverage row, under new reasons (see
  What changed). A requested plan that exists but was withheld, unreadable
  or over the budget is no longer also reported as "Requested change plan
  was not found".
- **Approval panel.** The review inbox and the review page no longer
  rebuild the plan projection index before they load (HAMCP-739). Every
  approval candidate is still loaded and validated before it is shown.
- **No stored format changes** (see Rollback). No add-on option changes.

## Items

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-741 | Version declaration 2.4.2-beta.22 (D32, D33) | landed (#727) |
| HAMCP-736 | Bounded governance read for `handoff_generation` (D30, D31) | landed (#726) |
| HAMCP-739 | Approval panel skips the projection index rebuild (D34, P1) | landed (#728) |
| HAMCP-744 | These release notes, the acceptance and the release pull request | landed (#730, #729) |

Not in this hotfix (2.18): the stuck-records page (`/records`) and
`list_change_plans`, which still rebuild the projection index (HAMCP-738;
D34 names P1 only).

## What changed

### Bounded governance read for `handoff_generation` (HAMCP-736, #726)

`handoff_generation` runs on the event loop. On beta.21 its governance
section loaded and projected every stored change plan, then kept the 20
newest. It now never scans the plan history:
- **Without `change_plan_ids`**, it takes the newest plan ids from the plan
  navigation index, and only while that index is current. A stale index is
  disclosed, never rebuilt in the handoff.
- **With `change_plan_ids`**, it loads each requested id directly, in place
  of the newest set.
- **Either way**, each record's stored size is read before it is loaded, and
  the section loads at most 2 MiB of stored records. A record larger than the
  whole budget is skipped and counted; once the budget is reached, the
  remaining plans are counted, not loaded.
- **Projection failures** come from the current projection index, without
  reloading those plans. If that index is not current, only the listed plans
  are checked, and the row says so.

The `governance_plans` coverage row is partial when anything was left out,
and names why in its reasons:

| Reason | Meaning |
| --- | --- |
| `governance_projection_failure` | Some plans could not be projected safely (as in beta.21) |
| `requested_plan_not_found`, `newest_plan_not_found` | A plan id had no stored record |
| `requested_plan_unreadable`, `newest_plan_unreadable` | A stored record could not be read or sized |
| `withheld_unsafe_record` | A stored plan failed the stored-plan safety re-scan; it is counted, not shown |
| `governance_byte_budget` | The section reached its 2 MiB stored-byte budget |
| `governance_navigation_not_current` | The newest plans were not listed: the plan index was not current |
| `governance_projection_not_current` | Projection failures were counted only for the plans listed |

The row's warnings give counts; they name no plan ids. An unknown,
unreadable or unsafe plan is counted and omitted instead of failing the
section. A requested plan that was withheld, unreadable or over the budget
no longer also gets the "Requested change plan was not found" item (Cursor
r1 finding HAMCP736-R1-NOT-FOUND-ITEM, corrected before r2). A requested plan
that fails projection validation still gets it, as in beta.21 (see Known
limitations).

In `governance/storage.py`, two read-only methods were added: one returns the
newest plan ids from the navigation index without a rebuild, and one returns
a stored record's size by `stat` without opening it. In
`governance/service.py`, the projection index state can be read without a
rebuild, and the load-time safety re-scan marks its own error, so the handoff
can count the record as withheld instead of as an I/O error. That error's
type, code, message and details are unchanged for every other caller.

### Approval panel skips the projection index rebuild (HAMCP-739, #728)

`pending_external_reviews` (the review inbox) and `pending_external_review`
(the review page) no longer call `_ensure_projection_index_current()`. Each
still loads every approval candidate through `_load_for_projection`, which
re-validates it before it is shown. Approving still goes through
`decide_external_approval`, which this release does not change. Those two
deleted calls are the only runtime change in #728; the rest is tests.

## Owner decisions in this build

Josh's words are quoted exactly, as recorded in the 2.17.0 decision record
(`release-2170-named-oks`, kept outside this repository). The meaning after
each quote is the record's reading of the question it answered. Architect
rulings are not Josh's words; they are listed separately below.
- D30, "j25 yes": 2.4.2-beta.21 accepted with notes, and a 2.17.1 hotfix
  for HAMCP-736 authorized as its own release.
- D31, "j26 yes": for HAMCP-736, the handoff provider and the two governance
  files may change, for the newest-plans read fix only, under the
  architect's design ruling and its conditions.
- D32, "J27 yes": the hotfix declares Engineering 2.4.2-beta.22, as a
  version-line-only change to `config.yaml` and `version.py`.
- D33, "And 2.17.1": the release is named 2.17.1. The record adds that the
  branch is cut from `main` at 284d0ea1.
- D34, "J29 yes": HAMCP-739 P1 is in 2.17.1. Only the two
  `_ensure_projection_index_current()` calls in `pending_external_reviews`
  and `pending_external_review` are deleted, with tests. P2 (`/records`) and
  `list_change_plans` are not included (2.18, HAMCP-738).
- D36, "J30 B": Core evidence for 2.17.1 is recorded as not applicable and
  the readiness sweep reads 2 of 3, with no `core-release-evidence.yml`
  dispatch (see Evidence).
- D37, "Yes": 2.17.1 (Engineering 2.4.2-beta.22) is accepted as installed,
  with the installed acceptance's smaller items noted for 2.18.

Architect rulings this document carries (labelled as rulings, not Josh's
decisions):
- the HAMCP-736 design ruling, conditions C1-C5 and its addenda
  (2026-12-13), including the 20-plan limit and the 2 MiB stored-byte
  budget;
- the HAMCP-739 follow-up triage (2026-12-13), which set P1's tests and
  placed P2 and `list_change_plans` in 2.18;
- the #727 R727-01 correction, verified by the architect with no second
  Cursor round.

## Known limitations

- **`list_change_plans` is still about 45 s on a large house (HAMCP-738,
  2.18).** It still rebuilds the projection index on the event loop, and so
  does the stuck-records page (`/records`).
- **Approval panel and a persistence-unsafe candidate (HAMCP-743, 2.18).**
  A contract-v2 persistence-unsafe approval candidate still fails the panel
  page, as before. This was read from the source in the #728 review, not run.
- **Corrupt records are no longer quarantined by opening the inbox.**
  Opening the approval inbox no longer quarantines corrupt records that are
  not approval candidates (a side effect of the removed whole-store read);
  the startup background validation and health still detect them.
- **Handoff residuals, accepted in the HAMCP-736 design** (listed by the
  #729 integration review, read from the source):
  - a requested plan that fails projection validation is still reported as
    "Requested change plan was not found", as in beta.21 (HAMCP-743);
  - ids after a budget stop are counted as over the budget without checking
    that they exist;
  - a requested-id read of a record whose index entry changed can refresh
    the navigation index token, so files added from outside can be missing
    from a later newest list until the index is next invalidated;
  - contract-v1 records still skip the stored-plan safety re-scan (they
    still use the byte budget);
  - building the service and the startup health check still scan the store.
- **Installed-acceptance notes (2.18, D37).** The installed acceptance
  passed, and noted these for 2.18 (acceptance, section 4):
  - applied, verified change plans are listed in the handoff as "pending:
    not verified completed work", with `items_by_status` showing 0 verified
    (HAMCP-745, Medium; read from the source, beta.21 does the same: the
    handoff counts only a `passed` verification, which governed operational
    plans and contract-v2 applies never write);
  - the `governance_plans` row counts failed items from the store-wide
    projection index, so it can read as 27 failed of 20 plans (HAMCP-743);
  - a governed backup is marked verified at the next reconcile, about 2
    minutes after Home Assistant finished (HAMCP-743);
  - reprobes and verification attempts rose during the backup, and
    `lease_commits` exceeds `lease_attempts`, with no retirement (HAMCP-743);
  - the handoff's runtime health is read from cached health, without an
    active Home Assistant probe (as the source records it,
    `handoff/provider.py`).
- **beta.21's limitations stay**, except the two this hotfix addresses: see
  the [2.4.2-beta.21 release notes](V2_4_2_BETA21_RELEASE_NOTES.md), Known
  limitations.

## Evidence

The acceptance, section 1, binds each item pull request's last head, merge
commit, CI run and review record. On the final head (0a960001):
- integration review: Cursor READY_WITH_FOLLOW_UP, round 1, on 984d2513, no
  runtime defect; its one Low finding (R729-01, docs that said the items had
  not landed) was fixed by docs pull request #730 (documentation only),
  which the architect reported checking (a self-family check; no Cursor
  round on #730);
- Evidence tier: 18/18 steps, with the unit suite reused from CI run
  49199657468 (19,434 results, 21 skipped; HAMCP-365);
- release pull request CI 49199657468 attempt 1: 21 of 21 jobs;
- full-tier `ci.yml` dispatch 49201042229: 22 of 22 jobs, including the
  Real HA rollback lane on Core 2026.12.1;
- Core evidence: not applicable (D36). No path in the pull-request filter of
  `core-release-evidence.yml` changed, so no run exists for this head; the
  last Core evidence run of the runtime base is 2.17.0's 49122401154. No
  `core-release-evidence.yml` dispatch was run;
- readiness sweep: 2 of 3 (support window and contract matrix ready; Core
  evidence not applicable, D36).

Publication: publish run 49206008800 attempt 1 (32 of 32 jobs), tag
`v2.4.2-beta.22` on 01da738d, watchdog runs 49209255560 and 49209325162
succeeded (acceptance, section 3).

Installed acceptance: the Home Assistant admin session observed it installed
on Core 2026.12.2, and Josh accepted it as installed (D37, 2026-12-13).
Steps 0-5 of the post-release verify passed, with no Core authority
retirement throughout:
- `handoff_generation` took 2.8-2.9 s server-side (beta.21: 46.5 s, and a
  timeout after 89.9 s), and its page walk was complete with no
  `stale_cursor` (HAMCP-736);
- Josh reported that the approval inbox opened near-instantly (40+ s on
  beta.21) (HAMCP-739);
- a governed backup applied right after approval reached
  `succeeded_verified` in 3 min 57 s. This proves HAMCP-713 (2.17.0) live.
See the acceptance, section 4, and Known limitations for the 2.18 notes.

Item evidence carried from the item pull requests:
- **#726 (HAMCP-736).**
  - Full unit suite on 6f368e16: 19,408 tests, 90 skipped.
  - CI 49175400287: 21 of 21 jobs.
  - Cursor r1 was CHANGES_REQUIRED (one High, one Medium finding). r2 was
    READY, on 6f368e16.
- **#728 (HAMCP-739).**
  - Full unit suite on 95fb49c7: 19,377 tests, 90 skipped.
  - CI 49188296253 on 774f38b7: 21 of 21 jobs.
  - Cursor r1 was READY, on 774f38b7.
- **#727 (HAMCP-741).**
  - CI 49172723717 on bf75a6b7: 21 of 21 jobs.
  - Cursor r1 was READY_WITH_FOLLOW_UP, on 1fab89af. Its finding R727-01
    was corrected in bf75a6b7.

## Tool catalog

118 tools: 115 registered by Engineering (90 native and 25 canonical) and 3
delegated reads (`ha_get_blueprint`, `ha_get_app`, `ha_get_system_health`),
with ha-mcp 9.2.0, the same as beta.21. The 118 comes from
`scripts/codex-context.py` (`expected_connector_total`) at the release head.
No tool or capability profile changes.

## Rollback

There is no in-place rollback. Recovery is restoring the pre-deploy full
Home Assistant backup, or the VM snapshot, both taken before the deploy.
That returns Engineering 2.4.2-beta.21 with ha-mcp 9.2.0.

- **Target.** Tag `v2.4.2-beta.21`, commit
  0b8dd9a44327a45e8456df902b5f94560d98a103, image
  `ghcr.io/jeter-1/hass-mcp-engineering-beta` digest
  `sha256:6c5cd7d4d06d65dd79df3a00ec67313d692c74fb25cb068d6b525cb604d4c1a1`
  (2.4.2-beta.21 acceptance, section 3).
- **Restoring removes** the stored plans and the audit log written under
  `/data` since the backup. Export `get_audit_log` (with `export=true`)
  before any restore.
- **In-place downgrade** to 2.4.2-beta.21 is not supported and is unproven.
  CI runs no in-place rollback lane.
- **Persisted formats.** Checked against the diff from beta.21 (284d0ea1):
  - `governance/storage.py` adds two read-only methods and changes no
    writer. No new file, index or stored field is written.
  - In `governance/service.py`, the safety re-scan marks an in-memory error
    object, which nothing serializes. The panel change removes a rebuild and
    writes nothing new.
  - The handoff's audit summary (`handoff/service.py`, unchanged) keeps
    beta.21's keys and records counts only. The new coverage reasons appear
    in the reply, not in the audit log.
  - The handoff snapshot behind its page cursor is in memory, as in beta.21.
  - `config.yaml` changes only its version.

  So beta.22 writes nothing under `/data` that beta.21 does not already
  write. Not checked: consumers outside this repository that parse handoff
  replies.
- **Safety.** Restoring the backup or snapshot returns Engineering, its
  storage and Home Assistant together to the backed-up state. It also reverts
  every Home Assistant change made since it was taken. Whether to restore,
  and which, is Josh's decision.
