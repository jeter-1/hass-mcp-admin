# Engineering 2.4.2-beta.17 acceptance

**Status: in progress.** This contract covers the 2.13.0 build, released as
2.4.2-beta.17. It follows 2.4.2-beta.16 (the 2.12.0 build, HAMCP-549, #572).
Its content lands through item pull requests into the `release/2.13.0`
integration branch. The final release pull request completes every section
marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA17_RELEASE_NOTES.md`](V2_4_2_BETA17_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.17`, following 2.4.2-beta.16. Josh approved
the 2.13.0 decision sheet on 2026-11-30, including opening 2.13.0 at this
version; the value is authorized on the 2.13.0 release path only. "2.13.0"
names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.16 (#572),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.17 is materialized once on `release/2.13.0`, created from `main`
at 3cbbda7f, and item pull requests carry no version change of their own.

The release is materialized in all three version authorities, with no staged
declaration left. Nothing is published or deployed.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item is reviewed in its own pull request into `release/2.13.0`, except
HAMCP-572, which was reviewed and merged into `main` by #578 (877824fb) and
reached `release/2.13.0` when #579 (02d35df2) merged `main` into it. An item
that has not landed is not part of this release, and this contract makes no
claim about its behavior. Landed items are listed by their pull request; the
final release pull request binds their evidence.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-567 | Read-coverage code citations by file and unique anchor | landed (#576) |
| HAMCP-572 | Publication skip for a moved-base merge with no release transition | landed (#578 to `main`, #579 into `release/2.13.0`) |
| HAMCP-537 | Native secret-safe configuration bodies for search | not landed |
| HAMCP-482 | Integrity analysis of scripts and templates | not landed |
| HAMCP-307 | Dashboard integrity analysis of large registries | not landed |
| HAMCP-541 | First native parity pairs | not landed |
| HAMCP-568 | Cancellation not reported as an internal error | not landed |
| HAMCP-565 | History slice start seam | not landed |
| HAMCP-570 | Closed refusal reasons; microsecond times normalized | not landed |
| HAMCP-566, HAMCP-571 | Trace-watch store-and-evict audit; evidence-directory test | not landed |
| HAMCP-555 | Audit log read past rotation | not landed |
| HAMCP-389 | Clearing held trace snapshots; stuck-snapshot signal | not landed |
| HAMCP-577 | Logbook name filter keeps entity-less lines | not landed |
| HAMCP-578 | `entity_category` in native entity reads | not landed |

## 1. Source and offline acceptance

**Pending.** The final release pull request binds, for each landed item:
- its owner decision and scope;
- its item pull request, reviewed head and review record;
- its required offline evidence, success and refusal paths, and negative
  reachability tests;
- a security section for each provider, write, workflow, public-schema or
  persistence change.

It also binds:
- `2.4.2-beta.17` materialized, with exact document resolution;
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
   - `2.4.2-beta.17`;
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
