# Engineering 2.4.2-beta.26 release notes

**Status: in progress.** Engineering 2.4.2-beta.26 is the 2.21.0 build. It
builds on 2.4.2-beta.25 (the 2.20.0 build, HAMCP-866, #821). Its content
lands through item pull requests into the `release/2.21.0` integration
branch, and the final release pull request completes these notes.

The owner approved the 2.21.0 plan (D171b). It covers the removal of every
use of the ha-mcp add-on, native add-on list, stats and restart, recovery
when a stored record is damaged or a lock outlives its plan, shared secret
screening, small read fixes and checks, and a newer Core binding only if one
is needed.

Acceptance: [`V2_4_2_BETA26_ACCEPTANCE.md`](V2_4_2_BETA26_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.21.0`, created from `main` at
a1ccce95 (unit D0, HAMCP-896). No other item has landed yet. Nothing is published or
deployed. Until the removal units land, this branch still uses ha-mcp as
2.4.2-beta.25 does.

## Items

**Pending.** Each item is listed by its pull request once it lands.

## Known limitations

**Pending.** The release documentation (unit N1) states them.

## Uninstalling ha-mcp

**Pending.** Unit N1 writes the steps. Do not uninstall ha-mcp on the
strength of this document while this section is pending.

## Evidence

**Pending.** The Evidence tier runs once, on the final release head.

## Tool catalog

**Pending.** The final release pull request states the CI-observed catalog.

## Deploy

**Pending.** See the acceptance contract.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe.
