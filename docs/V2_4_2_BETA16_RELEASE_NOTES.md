# Engineering 2.4.2-beta.16 release notes

**Status: in progress.** Engineering 2.4.2-beta.16 is the 2.12.0 build. It
builds on 2.4.2-beta.15 (the 2.11.0 build, HAMCP-526, #549). Its content lands
through item pull requests into the `release/2.12.0` integration branch, and
the final release pull request completes these notes.

Josh approved the 2.12.0 decision sheet on 2026-11-28 and opening the release
at this version the same day.

Acceptance: [`V2_4_2_BETA16_ACCEPTANCE.md`](V2_4_2_BETA16_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.12.0`, created from `main` at
eaa79b1d (2.4.2-beta.15). Nothing is published or deployed.

## Items

An item that has not landed is not part of this release, and these notes
make no claim about its behavior. The final release pull request describes
each landed item's behavior from the landed source.

Planned:

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-543 | Helper settings page flags follow their rows | not landed |
| HAMCP-551 | Stored settings of timers and counters in the helper settings read | not landed |
| HAMCP-539 | The history oversize branch redacts like the others | not landed |
| HAMCP-535 | `get_audit_log` argument refusals keep their code | not landed |
| HAMCP-548 | Governed dashboard edits up to 55,000 bytes; plan-store bounds refuse by name | not landed |
| HAMCP-528 | Paging for more list tools; audit records note a cursor without storing it | not landed |
| HAMCP-444 | Dashboard analysis rule profile for the current frontend | not landed |
| HAMCP-346, HAMCP-552 | Governed edits for more helper types, and the lane that readies their signing | not landed |
| HAMCP-446, HAMCP-546 | Compact trace summaries and a longer trace-watch lifetime | not landed |
| HAMCP-547 | `get_statistics` and `get_state_runs` for long windows | not landed |

Not in this build: unchanged dashboard risk findings no longer blocking an
edit (HAMCP-554, a 2.13 design) and the owner's signing of the new helper
profile, which is Josh's own action after deploy.

## Evidence

**Pending.** The final release pull request binds each landed item's
evidence and the single Evidence tier log of the final release head.

## Tool catalog

**Pending.** The final release pull request states the expected connector
tool counts from the landed source. After upgrading, refresh the connector
in the client to see new tools.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe, from the storage, provider and option changes
that actually landed.
