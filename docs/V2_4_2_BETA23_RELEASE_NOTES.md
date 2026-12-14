# Engineering 2.4.2-beta.23 release notes

**Status: in progress.** Engineering 2.4.2-beta.23 is the 2.18.0 build. It
builds on 2.4.2-beta.22 (the 2.17.1 hotfix, HAMCP-744, #729). Its content
lands through item pull requests into the `release/2.18.0` integration
branch, and the final release pull request completes these notes.

The owner approved the 2.18.0 plan (D48) after re-cutting it around the
house-audit blockers (D38, D39). It covers native radio and Thread health,
a usable global integrity read, runtime evidence that survives, the load
stalls on large stores (HAMCP-738 and related rows) and two security fixes
(HAMCP-728 with HAMCP-727, and HAMCP-726).

Acceptance: [`V2_4_2_BETA23_ACCEPTANCE.md`](V2_4_2_BETA23_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized at the base of `release/2.18.0` (`main` at
6e7f7acf). No item has landed yet. Nothing is published or deployed. The
version declaration is HAMCP-758.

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
