# Engineering 2.4.2-beta.18 release notes

**Status: in progress.** Engineering 2.4.2-beta.18 is the 2.14.0 build. It
builds on 2.4.2-beta.17 (the 2.13.0 build, HAMCP-573, #598). Its content lands
through item pull requests into the `release/2.14.0` integration branch, and
the final release pull request completes these notes.

On 2026-12-02 Josh answered the 2.14.0 decision sheet "Approve sheet as
recommended"; its item A1 names this version declaration.

Acceptance: [`V2_4_2_BETA18_ACCEPTANCE.md`](V2_4_2_BETA18_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.14.0`, created from `main` at
a1d317cb (2.4.2-beta.17). Nothing is published or deployed.

## Items

An item that has not landed is not part of this release, and these notes
make no claim about its behavior. The final release pull request describes
each landed item's behavior from the landed source.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-591, HAMCP-445 | Native read-only tools for delegated reads with no native twin, including the scene list | not landed |
| HAMCP-592, HAMCP-582 | Remaining native parity pairs and their native gaps | not landed |
| HAMCP-592 | Retirement of delegated twins whose native read returns everything the twin returns | not landed |
| HAMCP-530 | Native visibility policy for native search (design note) | not landed |
| HAMCP-463 | Alarmo inspection: per-read shape checks replace the exact version pin | not landed |
| HAMCP-156 | Capability-based compatibility policy (design document) | draft (#601) |
| HAMCP-575 | Disclosure that `caller_id` is derived from the client address (docs) | draft (#601) |
| HAMCP-580 | Side-effect-free read of UI template helpers, closed as a named gap (docs) | draft (#601) |
| HAMCP-587, 588, 589, 593 | Test and tooling fixes | draft (#602) |
| HAMCP-576 | `get_state_runs` first-slice residual | not landed |
| HAMCP-595 | Trace watch `stuck` for a full stale watch after a restart | not landed |
| HAMCP-585 | `drop_snapshots` in the `tool_call` audit parameters | not landed |
| HAMCP-574 | Additive `approval_effect` on approvals of plans refused before dispatch | not landed |
| HAMCP-594 | Partial dashboard read | not landed |
| HAMCP-596 | Closed sub-reason for an automation body withheld by the credential-word screen | not landed |
| HAMCP-586 | CI cache and retries for the pinned Core source and image pulls | not landed |

Not in this build, moved to 2.15: personal-data fields of the native zone,
to-do and overview reads (HAMCP-599), the full assistant exposure list
(HAMCP-600), the remaining parity gaps of the delegated twins that stay
(HAMCP-601), per-client caller identity (HAMCP-602), the HAMCP-156 build
(HAMCP-603), the dashboard risk class fix (HAMCP-597), HAMCP-584, the
HAMCP-596 internal tie (HAMCP-598), HAMCP-487 and HAMCP-579. HAMCP-564 is
parked.

## Evidence

**Pending.** The final release pull request binds each landed item's
evidence and the single Evidence tier log of the final release head.

## Tool catalog

**Pending.** The final release pull request states the expected connector
tool counts from the landed source, and which delegated tools retired. After
upgrading, refresh the connector in the client to see new tools.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe, from the storage, provider and option changes
that actually landed.
