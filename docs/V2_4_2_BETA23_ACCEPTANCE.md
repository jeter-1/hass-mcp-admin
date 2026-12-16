# Engineering 2.4.2-beta.23 acceptance

**Status: in progress.** This contract covers the 2.18.0 build, released as
2.4.2-beta.23. It follows 2.4.2-beta.22 (the 2.17.1 hotfix, HAMCP-744,
#729). Its content lands through item pull requests into the
`release/2.18.0` integration branch. The final release pull request
completes every section marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA23_RELEASE_NOTES.md`](V2_4_2_BETA23_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.23`, following 2.4.2-beta.22. The owner
named this version for the 2.18.0 build: decision D45 (Josh, 2026-12-14,
"Yes"), and approved the plan that starts the build: decision D48 (Josh,
2026-12-14, "Yes"). Both are recorded in the owner decision record kept
outside this repository. The change to `config.yaml` and `version.py` is a
protected-file edit, limited to the version line, and D45 names it.
"2.18.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.22
(#729), and CI validates every pull request against `origin/main`, whatever
its base (`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`):
a pull request that changes Engineering runtime files must carry a version
newer than `main`. So 2.4.2-beta.23 is materialized once on
`release/2.18.0`, created from `main` at 6e7f7acf, and item pull requests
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

Each item is reviewed in its own pull request into `release/2.18.0`, or in a
merge train under the owner's standing rule (D40). An item that has not
landed is not part of this release, and this contract makes no claim about
its behavior. Each unit names its protected files to the owner when its
design note lands, and edits none before that decision (D46).

| Unit | Item | Scope | State |
| --- | --- | --- | --- |
| A1 | HAMCP-747, HAMCP-333 | Native Thread read from Core: all border routers, datasets, OTBR info; system health keeps radio sections and the upstream error | landed (#737; lane step #748) |
| A2 | HAMCP-747 | Matter mesh read: network topology and node diagnostics | landed (#750) |
| A3 | HAMCP-675 | ZHA and Z-Wave network health readers from Core (unit-tested only on this house) | landed (#753, with HAMCP-677 (e), (f)); Z-Wave and Zigbee unit-tested only |
| B1 | HAMCP-748 | `configuration_integrity_analysis` counts-only and per-type modes with real paging | landed (#739) |
| B2 | HAMCP-749 | Read-only coverage of `scripts.yaml` and included YAML files | landed (#738) |
| B3 | HAMCP-580 | UI template helpers read without the write-capable options flow | landed (#749) |
| B4 | HAMCP-619 | Device, area, label and floor targets indexed | landed (#743) |
| C1 | HAMCP-750 | Trace-watch branch and step filter, stale-snapshot clear, polling across authority retirements | landed (#740, #747) |
| C2 | HAMCP-751 | Logbook name-only lines with a time window and continuation; incident-log search paging | landed (#735, #736) |
| D0 | (fixture) | Seeded house-scale plan and task store, built through the current writers; CI asserts records read per call | landed (#734, HAMCP-738; with #733, #751) |
| D1 | HAMCP-738, HAMCP-705 | Plan store: bounded reads, cooperative rebuilds and the safety-verdict cache (D42) | D1a landed (#745); the D1b cache is not in 2.18 (HAMCP-767, 2.19.0); D1h landed (#761, HAMCP-768); HAMCP-705 parts (1), (2) moved (HAMCP-788, D69b) |
| D2 | HAMCP-738 | Task store: per-store navigation and bounded reads | landed (#754, with HAMCP-760) |
| D3 | HAMCP-742, HAMCP-752 | Apply during recovery; task verification at completion | landed (#760) |
| D4 | HAMCP-753, HAMCP-754, HAMCP-324 | Compact `get_server_health`; faster `change_impact_analysis`; publish summary digest truthfulness | 753 and 754 landed (#759); 324 moved to #758 (D76b), pending |
| D5 | HAMCP-755 | Core-evidence retry after a binding pull request merges | pending (#758) |
| E1 | HAMCP-728, HAMCP-727 | Secret with a newline published in pieces; reason cut exposing part of a secret (D44) | landed (#746) |
| E2 | HAMCP-726 | One known-secret set for every screen | landed (#756) |
| (none) | HAMCP-735 | Retired `ha_get_integration` row removed from the provider matrix (D61b) | landed (#742) |
| (none) | HAMCP-770 | Radio handlers in the Core drift inventory | landed (#757) |

## 1. Source and offline acceptance

**Pending.** The final release pull request binds each landed item's
owner decision and scope, its pull request, reviewed head and review record,
its offline evidence (success and refusal paths and negative reachability),
and its security section. It also binds `2.4.2-beta.23` materialized with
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
