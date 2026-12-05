# Engineering 2.4.2-beta.19 release notes

**Status: in progress.** Engineering 2.4.2-beta.19 is the 2.15.0 build. It
builds on 2.4.2-beta.18 (the 2.14.0 build, HAMCP-590, #627). Its content lands
through item pull requests into the `release/2.15.0` integration branch, and
the final release pull request completes these notes.

On 2026-12-05 Josh answered the 2.15.0 decision sheet "All as recommended";
its item A1 names this version declaration.

Acceptance: [`V2_4_2_BETA19_ACCEPTANCE.md`](V2_4_2_BETA19_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.15.0`, created from `main` at
9ef2a6b5 (2.4.2-beta.18). Nothing is published or deployed.

## Items

An item that has not landed is not part of this release, and these notes
make no claim about its behavior. The final release pull request describes
each landed item's behavior from the landed source.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-603 | HAMCP-156 build: capability-based compatibility for Core reads and readback-verified writes | not landed |
| HAMCP-609, HAMCP-487 | Dependency analysis stops at the analysis bounds; over-bound location context | not landed |
| HAMCP-610 | Trace watch expiry notice | not landed |
| HAMCP-611, HAMCP-504 | Trace retention for automations nobody watches | not landed |
| HAMCP-612 | Apply verifier reads back nested `if` and `parallel` blocks | not landed |
| HAMCP-579 | Integrity analysis service and device checks for every source type | not landed |
| HAMCP-607 | Dependency analysis exit sanitizer parity | not landed |
| HAMCP-614 | `render_template` refusal reason; Core write-rejection errors | not landed |
| HAMCP-600 | Native assistant exposure list | not landed |
| HAMCP-599 | Native personal-data reads for zones, to-do items and the overview | not landed |
| HAMCP-584, HAMCP-598 | Blueprint visibility refusal narrowed; search tie for a withheld automation | not landed |
| HAMCP-615 | Audit export in one step with a checksum | not landed |
| HAMCP-602 | Session label marked non-authoritative | not landed |
| HAMCP-605 | Sanitizer scans numbers and booleans; startup refusal of a weak secret | not landed |

Not in this build: ha-mcp 9.4.0 admission and the ha-mcp parts of the
read-provider gates (ha-mcp stays on 9.2.0 until 2.16.0 removes it), and the
nine delegated fail-open guards (unreachable while ha-mcp stays on 9.2.0).

## Core 2026.12.0 changes to disclose

**Draft.** These are Home Assistant Core 2026.12.0 changes, recorded by an
independent review of ha-mcp 9.2.0 on that Core. They are not caused by
Engineering. They matter only once a later, separately authorized step admits
Core 2026.12.0. The final release pull request confirms each one from the
landed source.

- Reference reads now include trigger and condition `entity_id` and
  `device_id` values.
- Statistics `change` converts offset units as a difference (10 °C is 18 °F,
  not 50 °F).
- An `input_text` value that is invalid reads back as empty.
- Legacy assistant-exposure rows are deleted after 30 days missing.
- The repairs set shrinks when a config subentry is deleted, and
  `system_health` reachability can change.
- The helper-flow catalog gains `compensation`.
- Every authenticated read makes Core record `last_used_at` and
  `last_used_ip` on the long-lived access token, saved to Core storage. This
  is a write caused by reads; it exposes no secret.

Capability checks prove that a response has the expected shape, not that its
values mean the same thing as before. The value changes above are the kind
no shape check sees.

## Evidence

**Pending.** The final release pull request binds each landed item's
evidence and the single Evidence tier log of the final release head.

## Tool catalog

**Pending.** The final release pull request states the expected connector
tool counts from the landed source. After upgrading, refresh the connector in
the client to see new tools.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe, from the storage, provider and option changes
that actually landed.
