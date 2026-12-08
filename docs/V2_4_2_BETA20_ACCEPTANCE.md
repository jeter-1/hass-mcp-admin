# Engineering 2.4.2-beta.20 acceptance

**Status: in progress.** This contract covers the 2.16.0 build, released as
2.4.2-beta.20. It follows 2.4.2-beta.19 (the 2.15.0 build, HAMCP-608, #652).
Its content lands through item pull requests into the `release/2.16.0`
integration branch. The final release pull request completes every section
marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA20_RELEASE_NOTES.md`](V2_4_2_BETA20_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.20`, following 2.4.2-beta.19. The approved
2.16.0 plan names this version. The change to `config.yaml` and `version.py`
is a protected-file edit. The owner named it: decision D21 (Josh, 2026-12-08,
"QJ - yes"), recorded in the owner decision record kept outside this
repository. "2.16.0" names the build,
not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.19 (#652),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.20 is materialized once on `release/2.16.0`, created from `main`
at d2f636bc (#654, #655 and #656 have since merged into it), and item pull requests carry no version change of their own.

The release is materialized in all three version authorities, with no staged
declaration left. Nothing is published or deployed.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item is reviewed in its own pull request into `release/2.16.0`. An item
that has not landed is not part of this release, and this contract makes no
claim about its behavior. The final release pull request lists the landed
items by pull request and binds their evidence.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-636 (#654) | Core 2026.12.0 CI binding | on `release/2.16.0` at this declaration |
| HAMCP-653 (#655) | Core 2026.12.0 evidence-group anchors | on `release/2.16.0` at this declaration |
| HAMCP-656 (#656) | Per-Core owner signing retired for CI; Core current 2026.12.0 in `ci/support-window.yaml` | on `release/2.16.0` at this declaration |
| Other 2.16.0 items | See the final release pull request | not landed |

## 1. Source and offline acceptance

**Pending.** The final release pull request binds, for each landed item:
- its owner decision and scope;
- its item pull request, reviewed head and review record;
- its required offline evidence, success and refusal paths, and negative
  reachability tests;
- a security section for each provider, write, workflow, public-schema or
  persistence change.

It also binds `2.4.2-beta.20` materialized with exact document resolution,
the final head SHA, its `validate` run and the single Evidence tier log named
in the release pull request. No item evidence is recorded here yet. The
Evidence tier runs once, on the final release head.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Pending.**

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Pending.**

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. **Pending.** The final release pull request names each read.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe, from the storage, provider and option changes
that actually landed.
