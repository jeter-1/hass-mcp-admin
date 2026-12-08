# Engineering 2.4.2-beta.20 release notes

**Status: in progress.** Engineering 2.4.2-beta.20 is the 2.16.0 build. It
builds on 2.4.2-beta.19 (the 2.15.0 build, HAMCP-608, #652). Its content
lands through item pull requests into the `release/2.16.0` integration
branch. The final release pull request completes these notes before it is
offered for review.

Acceptance: [`V2_4_2_BETA20_ACCEPTANCE.md`](V2_4_2_BETA20_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

In progress. Nothing is published or deployed. The repository tracker for
this build is HAMCP-637; the version declaration is HAMCP-659.

## What this build plans

The 2.16.0 plan, as approved by the owner, aims to:
- move every capability ha-mcp provides into native Engineering paths, except
  add-on inventory and management, so ha-mcp can be removed later;
- bind Home Assistant Core 2026.12.0 in CI (already on this branch: #654,
  #655 and #656);
- add completeness and gap labels to results;
- design add-on inventory and management, E054 and Z-Wave and Zigbee health.

Except for the CI binding above, this list is a plan, not a claim. An item that has not landed is not part of
this release. The final release pull request replaces this section with the
landed items, their pull requests, the tool catalog, the disclosures and the
rollback.

## Before you upgrade

**Pending.** The final release pull request states what changes for an
existing installation.

## Not in this build

**Pending.**
