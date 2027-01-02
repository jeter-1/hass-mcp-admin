# Engineering 2.4.2-beta.28 release notes

**Status: in progress.** Engineering 2.4.2-beta.28 is the 2.22.0 build. It
builds on 2.4.2-beta.27 (the 2.21.1 build, HAMCP-902, #844). Its content
lands through item pull requests into the `release/2.22.0` integration
branch, and the final release pull request completes these notes.

The owner approved the 2.22.0 plan (D317b). It is a recovery release. It covers
a faster start, damaged or missing stored records that no longer stop other
changes, what the next start does after a stop, truthful answers about restarts
and other governed changes, the release of a held lock whose plan is gone, and
the newest stable Core in CI.

Acceptance: [`V2_4_2_BETA28_ACCEPTANCE.md`](V2_4_2_BETA28_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.22.0`, created from `main` at
d42a80bc, and CI is bound to Core 2026.12.4 (unit 1). No other unit has landed
yet. Nothing is published or deployed. Until the other units land, this branch
behaves as 2.4.2-beta.27 does.

## Items

- **Core 2026.12.4 in CI (HAMCP-950).** The support window runs Core 2026.12.4
  as current and 2026.12.3 as rollback. This changes no runtime behavior and no
  admission: [evidence](evidence/hamcp950/README.md).

**Pending.** Every other item is listed by its pull request once it lands.

## Known limitations

**Pending.** The release documentation (unit 8) states them.

## Evidence

**Pending.** The Evidence tier runs once, on the final release head.

## Tool catalog

**Pending.** The final release pull request states the CI-observed catalog.

## Deploy

**Pending.** See the acceptance contract.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe.
