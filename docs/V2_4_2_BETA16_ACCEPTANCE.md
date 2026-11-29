# Engineering 2.4.2-beta.16 acceptance

**Status: in progress.** This contract covers the 2.12.0 build, released as
2.4.2-beta.16. It follows 2.4.2-beta.15 (the 2.11.0 build, HAMCP-526, #549).
Its content lands through item pull requests into the `release/2.12.0`
integration branch. The final release pull request completes every section
marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA16_RELEASE_NOTES.md`](V2_4_2_BETA16_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.16`, following 2.4.2-beta.15. Josh approved
the 2.12.0 decision sheet on 2026-11-28 and opening 2.12.0 at this version
the same day; the value is authorized on the 2.12.0 release path only.
"2.12.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.15 (#549),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.16 is materialized once on `release/2.12.0`, created from `main`
at eaa79b1d, and item pull requests carry no version change of their own.

The release is materialized in all three version authorities, with no staged
declaration left. Nothing is published or deployed.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item is reviewed in its own pull request into `release/2.12.0`. An item
that has not landed is not part of this release, and this contract makes no
claim about its behavior. Landed items are listed by their pull request; the
final release pull request binds their evidence.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-543 | Helper settings page flags follow their rows | not landed |
| HAMCP-551 | Timer and counter stored settings read | not landed |
| HAMCP-539 | History oversize branch redaction | not landed |
| HAMCP-535 | `get_audit_log` argument refusals keep their code | not landed |
| HAMCP-548 | Dashboard ceiling of 55,000 bytes with named plan-store bounds | not landed |
| HAMCP-528 | List paging for more list tools; cursor-free audit records | not landed |
| HAMCP-444 | Dashboard analysis rule profile | not landed |
| HAMCP-346, HAMCP-552 | Governed edits for more helper types; signing readiness lane | not landed |
| HAMCP-446, HAMCP-546 | Runtime trace evidence and trace-watch lifetime | not landed |
| HAMCP-547 | Long-window statistics and state-run reads | not landed |

## 1. Source and offline acceptance

**Pending.** The final release pull request binds, for each landed item:
- its owner decision and scope;
- its item pull request, reviewed head and review record;
- its required offline evidence, success and refusal paths, and negative
  reachability tests;
- a security section for each provider, write, workflow, public-schema or
  persistence change.

It also binds:
- `2.4.2-beta.16` materialized, with exact document resolution;
- the final head SHA, its `validate` run and the single Evidence tier log
  named in the release pull request.

No item evidence is recorded here yet. The Evidence tier runs once, on the
final release head.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Pending.**

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Pending.**

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. Josh approves each step, and the final release pull request states
which steps are reads.

1. **Identity.** `server_info` and `get_server_health` report:
   - `2.4.2-beta.16`;
   - the merged release SHA as build SHA;
   - `dirty: false`.
2. **Item checks.** **Pending.** One read per landed item, named by the
   final release pull request from the landed source.

   Lifecycle steps, if any landed item needs one, are named there too.
3. **Tool catalog.** A fresh `tools/list` matches the catalog the final
   release pull request declares, counting optional delegated tools
   separately from the automatic ones. **Pending.**

PASS needs every check. If a step fails, record the response in the release
task. Whether to roll back is Josh's decision.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe, from the storage, provider and option changes
that actually landed.
