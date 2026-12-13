# Engineering 2.4.2-beta.22 acceptance

**Status: in progress.** This contract covers the 2.17.1 hotfix, released as
2.4.2-beta.22. It follows 2.4.2-beta.21 (the 2.17.0 build, HAMCP-709,
#724). Its content lands through item pull requests into the
`release/2.17.1` integration branch. The final release pull request
completes every section marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA22_RELEASE_NOTES.md`](V2_4_2_BETA22_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.22`, following 2.4.2-beta.21. The owner
named this version for the 2.17.1 hotfix: decisions D32 (Josh, 2026-12-13,
"J27 yes") and D33 (Josh, 2026-12-13, "And 2.17.1"), recorded in the owner
decision record kept outside this repository. The change to `config.yaml`
and `version.py` is a protected-file edit, limited to the version line, and
D32 names it. "2.17.1" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.21
(#724), and CI validates every pull request against `origin/main`, whatever
its base (`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`):
a pull request that changes Engineering runtime files must carry a version
newer than `main`. So 2.4.2-beta.22 is materialized once on
`release/2.17.1`, created from `main` at 284d0ea1, and item pull requests
carry no version change of their own.

The version is materialized in all three version authorities
(`config.yaml`, `version.py` and `scripts/validate_addon_metadata.py`), with
no staged declaration left.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item is reviewed in its own pull request into `release/2.17.1`. An item
that has not landed is not part of this release, and this contract makes no
claim about its behavior.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-736 | Bounded governance read for `handoff_generation`, so a large governance history no longer runs whole on the event loop (owner decisions D30, D31) | in progress on its branch; not landed; evidence pending |
| HAMCP-739 | The approval panel's review inbox and review page no longer rebuild the plan projection index on the event loop before they load (owner decision D34); the stuck-records page and `list_change_plans` are not included | planned; not landed; evidence pending |

## 1. Source and offline acceptance

**Pending.** The final release pull request binds each landed item's
owner decision and scope, its pull request, reviewed head and review record,
its offline evidence (success and refusal paths and negative reachability),
and its security section. It also binds `2.4.2-beta.22` materialized with
exact document resolution, the final head SHA, its `validate` run and the
single Evidence tier log. The Evidence tier runs once, on the final release
head.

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
whether rolling back is safe.
