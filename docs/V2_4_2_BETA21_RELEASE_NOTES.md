# Engineering 2.4.2-beta.21 release notes

**Status: in progress.** Engineering 2.4.2-beta.21 is the 2.17.0 build. It
builds on 2.4.2-beta.20 (the 2.16.0 build, HAMCP-637, #691). Its content
lands through item pull requests into the `release/2.17.0` integration
branch. The final release pull request completes these notes before it is
offered for review.

Acceptance: [`V2_4_2_BETA21_ACCEPTANCE.md`](V2_4_2_BETA21_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

In progress. Nothing is published or deployed. The repository tracker for
this build is HAMCP-709; the version declaration is HAMCP-716.

## What this build plans

The 2.17.0 plan, as approved by the owner, aims to:
- bind Home Assistant Core 2026.12.2 in CI;
- close the remaining gaps between native Engineering reads and the delegated
  ha-mcp reads they replace, so that retiring the delegated reads loses
  nothing, then retire them in one pull request at the end of the build;
- fix the 2.16.0 acceptance findings;
- add the first real-Core CI checks for native reads that today are proven
  only by unit tests and fixtures.

This list is a plan, not a claim. An item that has not landed is not part of
this release. The final release pull request replaces this section with the
landed items, their pull requests, the tool catalog, the disclosures and the
rollback.

## Before you upgrade

**Pending.** The final release pull request states what changes for an
existing installation.

## Not in this build

**Pending.**
