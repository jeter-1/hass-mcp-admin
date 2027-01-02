# Engineering 2.4.2-beta.28 acceptance

**Status: in progress.** This contract covers the 2.22.0 build, released as
2.4.2-beta.28. It follows 2.4.2-beta.27 (the 2.21.1 build, HAMCP-902, #844).
Its content lands through item pull requests into the `release/2.22.0`
integration branch. The final release pull request completes every section
marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA28_RELEASE_NOTES.md`](V2_4_2_BETA28_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.28`, following 2.4.2-beta.27. The owner approved
it with the 2.22.0 plan (decision D317b, 2027-01-01), recorded in the owner
decision record kept outside this repository. "2.22.0" names the build, not the
version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.27, and CI
validates every pull request against `origin/main`, whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`): a pull
request that changes any file under `hass_mcp_engineering_beta/` other than its
`AGENTS.md` must carry a version newer than `main`. So 2.4.2-beta.28 is
materialized once on `release/2.22.0`, created from `main` at d42a80bc, and item
pull requests carry no version change of their own. The version is materialized
in all three version authorities (`config.yaml`, `version.py` and
`scripts/validate_addon_metadata.py`), with no staged declaration left.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance, then the separately approved live steps.

It authorizes none of the later stages.

## Items

Each unit is reviewed in its own pull request into `release/2.22.0`. A unit that
has not landed is not part of this release, and this contract makes no claim
about its behavior.

| Unit | Item | Scope | State |
| --- | --- | --- | --- |
| 1 | Release declaration, HAMCP-950 | Version 2.4.2-beta.28; Core 2026.12.4 in CI | in review |
| 2 | HAMCP-388, HAMCP-793, HAMCP-973, HAMCP-919 (display) | Faster start | planned; not landed |
| 3 | HAMCP-974, HAMCP-964 | Page cursors and the audit check of a restart | planned; not landed |
| 4 | HAMCP-937, HAMCP-956, HAMCP-957, HAMCP-965, HAMCP-920 | One bad record does not stop the rest | planned; not landed |
| 5 | HAMCP-934, HAMCP-915, HAMCP-944, HAMCP-943, HAMCP-940 | After a stop | planned; not landed |
| 6 | HAMCP-971, HAMCP-972, HAMCP-978, HAMCP-979, HAMCP-970 | Restarts and replies tell the truth | planned; not landed |
| 7 | HAMCP-878, HAMCP-900, HAMCP-904, HAMCP-905, HAMCP-948, HAMCP-949 | Release of a held lock | planned; not landed |
| 8 | Release documentation | What shipped, limits, way back | planned; not landed |

## 1. Source and offline acceptance

**Pending.** The final release pull request binds each landed item's scope, its
pull request, reviewed head and review record, its offline evidence (success and
refusal paths and negative reachability), and its security section. It also
binds `2.4.2-beta.28` materialized with exact document resolution, the final head
SHA, its `validate` run and the single Evidence tier log. The Evidence tier runs
once, on the final release head.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Pending.**

## 3. Publication

Publication happens only through the owner's Ready action and the repository's
head-bound workflow. **Pending.**

## 4. Installed acceptance (separately authorized, after deploy)

This stage runs only after the owner separately authorizes deploying this
release. It starts with reads. Each live step needs the owner's own approval,
one at a time. **Pending.** Unit 8 names each read and each live step.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe.
