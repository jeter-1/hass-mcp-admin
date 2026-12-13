# Engineering 2.4.2-beta.22 release notes

**Status: in progress.** Engineering 2.4.2-beta.22 is the 2.17.1 hotfix. It
builds on 2.4.2-beta.21 (the 2.17.0 build, HAMCP-709, #724). Its content
lands through item pull requests into the `release/2.17.1` integration
branch, and the final release pull request completes these notes.

The owner authorized the hotfix when accepting 2.4.2-beta.21 with notes
(D30), and named its version (D32) and its release name (D33). The hotfix is
narrow, with two planned items:
- `handoff_generation` on a large house reads the whole governance history
  on the event loop, which can time out the call and retire Core authority
  (HAMCP-736, D30, D31).
- Loading the approval panel's review inbox or review page rebuilds the
  plan projection index on the event loop. On a large house that can retire
  Core authority, so an apply made right after approving fails
  pre-dispatch. That is how 2.4.2-beta.21's installed governed test backup
  (item 12) failed (inferred from the code and the owner's report of a 40+ s
  page load; not measured). The owner added it to this hotfix (HAMCP-739,
  D34).

Acceptance: [`V2_4_2_BETA22_ACCEPTANCE.md`](V2_4_2_BETA22_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized at the base of `release/2.17.1` (`main` at
284d0ea1). No item has landed yet. Nothing is published or deployed. The
version declaration is HAMCP-741.

## Items

**Pending.** Each item is listed by its pull request once it lands.

## Evidence

**Pending.** The Evidence tier runs once, on the final release head.

## Tool catalog

**Pending.** The final release pull request states the CI-observed catalog.

## Deploy

**Pending.** See the acceptance contract.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe.
