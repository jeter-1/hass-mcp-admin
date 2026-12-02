# Engineering 2.4.2-beta.18 acceptance

**Status: in progress.** This contract covers the 2.14.0 build, released as
2.4.2-beta.18. It follows 2.4.2-beta.17 (the 2.13.0 build, HAMCP-573, #598).
Its content lands through item pull requests into the `release/2.14.0`
integration branch. The final release pull request completes every section
marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA18_RELEASE_NOTES.md`](V2_4_2_BETA18_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.18`, following 2.4.2-beta.17. On
2026-12-02 Josh answered the 2.14.0 decision sheet "Approve sheet as
recommended"; its item A1 names this version declaration, so the value is
authorized on the 2.14.0 release path only. "2.14.0" names the build, not the
version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.17 (#598),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.18 is materialized once on `release/2.14.0`, created from `main`
at a1d317cb, and item pull requests carry no version change of their own.

The release is materialized in all three version authorities, with no staged
declaration left. Nothing is published or deployed.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item is reviewed in its own pull request into `release/2.14.0`. An item
that has not landed is not part of this release, and this contract makes no
claim about its behavior. Landed items are listed by their pull request; the
final release pull request binds their evidence.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-591, HAMCP-445 | Native reads with no native twin, including the scene list | not landed |
| HAMCP-592, HAMCP-582 | Remaining native parity pairs and native gaps | not landed |
| HAMCP-592 | Retirement of delegated twins at full parity | not landed |
| HAMCP-530 | Native visibility policy (design note) | not landed |
| HAMCP-463 | Alarmo per-read shape checks | not landed |
| HAMCP-156, 575, 580 | Compatibility design; `caller_id` disclosure; template-helper named gap (docs) | draft (#601) |
| HAMCP-587, 588, 589, 593 | Test and tooling fixes | draft (#602) |
| HAMCP-576 | `get_state_runs` first-slice residual | not landed |
| HAMCP-595 | Trace watch `stuck` after a restart | not landed |
| HAMCP-585 | `drop_snapshots` in the audit parameters | not landed |
| HAMCP-574 | Additive `approval_effect` | not landed |
| HAMCP-594 | Partial dashboard read | not landed |
| HAMCP-596 | Closed sub-reason for a withheld automation body | not landed |
| HAMCP-586 | CI cache and retries | not landed |

## 1. Source and offline acceptance

**Pending.** The final release pull request binds, for each landed item:
- its owner decision and scope;
- its item pull request, reviewed head and review record;
- its required offline evidence, success and refusal paths, and negative
  reachability tests;
- a security section for each provider, write, workflow, public-schema or
  persistence change.

It also binds:
- `2.4.2-beta.18` materialized, with exact document resolution;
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
   - `2.4.2-beta.18`;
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
