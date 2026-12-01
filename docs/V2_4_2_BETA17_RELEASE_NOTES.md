# Engineering 2.4.2-beta.17 release notes

**Status: in progress.** Engineering 2.4.2-beta.17 is the 2.13.0 build. It
builds on 2.4.2-beta.16 (the 2.12.0 build, HAMCP-549, #572). Its content lands
through item pull requests into the `release/2.13.0` integration branch, and
the final release pull request completes these notes.

Josh approved the 2.13.0 decision sheet on 2026-11-30, including opening the
release at this version.

Acceptance: [`V2_4_2_BETA17_ACCEPTANCE.md`](V2_4_2_BETA17_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.13.0`, created from `main` at
3cbbda7f (2.4.2-beta.16). Nothing is published or deployed.

## Items

An item that has not landed is not part of this release, and these notes
make no claim about its behavior. The final release pull request describes
each landed item's behavior from the landed source.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-567 | Read-coverage matrix cites code by file and unique anchor, not line | landed (#576) |
| HAMCP-572 | Closed publication skip for a merge whose base moved with no release transition | landed (#578 to `main`, #579 into `release/2.13.0`) |
| HAMCP-537 | Native secret-safe automation, script and scene bodies for search | not landed |
| HAMCP-482 | Configuration integrity analysis of scripts and templates | not landed |
| HAMCP-307 | Dashboard integrity analysis of large registries | not landed |
| HAMCP-541 | First native parity pairs for delegated reads | not landed |
| HAMCP-568 | Cancellation in the reply window is not reported as an internal error | not landed |
| HAMCP-565 | History slices keep a row that falls exactly at a slice start | not landed |
| HAMCP-570 | Closed reasons instead of internal error names in refusal details | not landed |
| HAMCP-566, HAMCP-571 | Trace-watch audit of a same-poll store and evict; evidence-directory test | not landed |
| HAMCP-555 | `get_audit_log` reads past a log rotation | not landed |
| HAMCP-389 | Clearing one trace watch's held snapshots; stuck-snapshot signal | not landed |
| HAMCP-577 | `get_logbook` name filter keeps log lines that have no entity | not landed |
| HAMCP-578 | `entity_category` in native `get_entity` and `list_entity_registry` | not landed |

Not in this build: the native scene list and visibility policy (HAMCP-445,
530), custom-card and over-bound automation analysis (HAMCP-430, 487),
service and device checks for every analysis source (HAMCP-579), the
`get_state_runs` first-slice residual (HAMCP-576), a side-effect-free read of
UI template helpers (HAMCP-580, unscheduled), and the held items HAMCP-544,
538, 540 and 529.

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
