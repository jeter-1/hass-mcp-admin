# Engineering 2.4.2-beta.23 acceptance

**Status: released and accepted ([[FILL-D: acceptance D-number, date]]).**
This contract covers the 2.18.0 build, released as 2.4.2-beta.23. It
follows 2.4.2-beta.22 (the 2.17.1 hotfix, HAMCP-744, #729). Its content
landed through item pull requests into the `release/2.18.0` integration
branch. Release pull request #764 merged it to `main` as 45958a39 on
2026-12-15.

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
| D4 | HAMCP-753, HAMCP-754, HAMCP-324 | Compact `get_server_health`; faster `change_impact_analysis`; publish summary digest truthfulness | 753 and 754 landed (#759); 324 landed (#758, D76b) |
| D5 | HAMCP-755 | Core-evidence retry after a binding pull request merges | landed (#758) |
| E1 | HAMCP-728, HAMCP-727 | Secret with a newline published in pieces; reason cut exposing part of a secret (D44) | landed (#746) |
| E2 | HAMCP-726 | One known-secret set for every screen | landed (#756) |
| (none) | HAMCP-735 | Retired `ha_get_integration` row removed from the provider matrix (D61b) | landed (#742) |
| (none) | HAMCP-770 | Radio handlers in the Core drift inventory | landed (#757) |

## 1. Source and offline acceptance

### Item pull requests

Pull requests into `release/2.18.0` ran the Fast checks and CI under the
`release/*` base exception in `AGENTS.md`, with no per-item Evidence. Each
row gives the pull request's last head, its merge commit into
`release/2.18.0`, the CI run on that last head, and how it landed. A pull
request that landed in a merge train (D40) landed through the train's pull
request and that pull request's CI: #741
(HAMCP-769) run 49428634302, #744 (HAMCP-775) run 49439549390, #752
(HAMCP-787) run 49471882977 and #755 (HAMCP-787) run 49479820725, all
successful. Three train members' own last-head runs failed (#745, #748,
#751); for them the train's run is the CI of record.

| PR | Item | Last head | Merge commit | CI on the last head | Landed | Reviewer of record | Rounds |
| --- | --- | --- | --- | --- | --- | --- | --- |
| #732 | HAMCP-758 version declaration | `744ad98d` | `c967048e` | 49376495984 success | direct | Cursor | r1 |
| #733 | HAMCP-759 panel loop-lag count-based | `8bb0f1a9` | `d5fe4b3b` | 49365239463 success | direct | Cursor | r1 |
| #734 | HAMCP-738 D0 house fixture, loop-block probe | `295c4df6` | `06e88fb5` | 49411190868 success | train #741 | Cursor | r1, r2 |
| #735 | HAMCP-751 logbook window split | `de036031` | `30c099d8` | 49405910791 success | train #741 | Cursor | r1, r2 |
| #736 | HAMCP-751 incident logs 7-day window | `2c31e867` | `59b7259e` | 49405911703 success | train #741 | Cursor | r1 |
| #737 | HAMCP-747 A1 Thread radio health; HAMCP-333 | `bdd20207` | `7646a0bf` | 49410509620 success | train #744 | Cursor | r1, r2 |
| #738 | HAMCP-749 B2 `scripts.yaml`, includes, labeled keys | `16661f28` | `96042481` | 49415017295 success | train #744 | Cursor | r1, r2 |
| #739 | HAMCP-748 integrity `counts_only`, `group_by` | `ad6ed714` | `f28c7e36` | 49404970811 success | train #741 | Cursor | r1 |
| #740 | HAMCP-750 C1a trace-watch filter and clear | `8a2cc168` | `10516434` | 49417572877 success | train #744 | Cursor | r1, r2 |
| #742 | HAMCP-735 retired provider-matrix row | `c2605860` | `34ee96b4` | 49429814240 success | train #744 | Cursor | r1 |
| #743 | HAMCP-619 B4 targets as consumers | `5ed1dfe9` | `7391ea44` | 49454729086 success | train #752 | Cursor | r1, r2 |
| #745 | HAMCP-738 D1a bounded `list_change_plans`, `/records` | `6c377a21` | `02f7cc28` | 49457201254 failure | train #752 | Cursor | r1, r2 |
| #746 | HAMCP-728 with HAMCP-727 secrets in reasons | `3826d91f` | `0e41d81e` | 49475079099 success | direct | Codex (read-only) | r1-r3 |
| #747 | HAMCP-750 trace watches after retirement | `c9be4b32` | `ae0f7a39` | 49449100741 success | direct | Cursor | r1 |
| #748 | HAMCP-747 lane `include_radios` on real Core | `dc45018a` | `77599f42` | 49448065148 failure | train #752 | Cursor | r1, r2 |
| #749 | HAMCP-580 B3 UI template helpers | `f6f3c56c` | `00394a67` | 49476383657 success | train #755 | Cursor | r1, r2 |
| #750 | HAMCP-747 A2 Matter health | `f16e1e83` | `63ae84a9` | 49475174589 success | train #755 | Cursor | r1, r2 |
| #751 | HAMCP-783 package-volume test (test only) | `93a93a0c` | `05ef2602` | 49452242908 failure | train #752 | architect + orchestrator mutants | n/a |
| #753 | HAMCP-675 A3 Z-Wave and Zigbee health | `976915f5` | `745d59d6` | 49530960662 success | direct | Cursor | r1, r2 |
| #754 | HAMCP-738 D2 with HAMCP-760 task store | `916ab419` | `fc3b97ca` | 49576339579 success | direct | Cursor | r1, r2 |
| #756 | HAMCP-726 one known-secret set | `c6652245` | `4d3c6a79` | 49537460899 success | direct | Codex (read-only) | r1, r2 |
| #757 | HAMCP-770 radio files in the drift inventory | `a4ffe879` | `b0ae52fc` | 49556367155 success | direct | Cursor | r1, r2 |
| #759 | HAMCP-753, HAMCP-754 compact health; impact | `e61fc691` | `195db136` | 49567170739 success | direct | Cursor | r1, r2 |
| #760 | HAMCP-742, HAMCP-752 D3 restart window | `891c9015` | `90c99a7d` | 49647816241 success | direct | Cursor | r1, r2 |
| #761 | HAMCP-768 D1h health cache (D52) | `2b8c1955` | `d3f89e54` | 49661412805 success | direct | Codex (read-only) | r1-r3 |
| #758 | HAMCP-755, HAMCP-324 Core evidence retry | `4555dc3d` | `ae3a38d8` | 49697347133 success | direct | Cursor | r1, r2 |
| #762 | HAMCP-783 trace-watch waits (test only) | `dce19f81` | `9509b7a8` | 49681360429 success | direct | architect + orchestrator mutants | n/a |
| #763 | HAMCP-799 release docs (docs only) | `26a50eb9` | `61b8f13f` | 49704852278 success | direct | architect check (self-family) | n/a |

Each item pull request's owner decision, scope, offline evidence (success
and refusal paths and negative reachability) and security section are in
its own pull request description. Owner decisions are listed in the
release notes.

### Review record

One reviewer per pull request for its whole life. Cursor means
grok-4.7-xhigh-fast through the hardened launcher; Codex means a read-only
`codex exec` run. The source is the review copies in the architect review
store, kept outside this repository. A check by the architect or the
orchestrator is a self-family check, not independent review. The test-only
pull requests #751 and #762 had no Cursor round, by architect ruling; the
architect checked them and the orchestrator ran mutants on them.

### Final release head

Head 61b8f13f6a5c2b7d2b9c2f23abb37b0f95b7a4f8 (the `release/2.18.0` tip,
the #763 merge). It differs from ae3a38d8 by documentation only. Every row
below is for that head unless it says otherwise.
- Integration review over `main..release/2.18.0` (6e7f7acf..ae3a38d8, 268
  files): Cursor (grok-4.7-xhigh-fast, hardened launcher),
  READY_WITH_FOLLOW_UP, round 1. It found no runtime defect. One finding,
  R764-01 (Low, policy text): the `get_system_health` policy scope names
  only the Thread reads. It is HAMCP-800 (2.19.0), with a Known limitations
  line added by #763. There was no round 2. Copy:
  `cursor-hass-mcp-admin-764-r1.md` in the architect review store.
- Evidence tier: passed. `-Tier Evidence -Parallel 4 -BaseRef origin/main`,
  no `-ReuseCiRun`, with the 64 protected paths of #764 declared: 11
  shards, 20,556 tests run and 22 skipped (validation.json sha256 prefix
  5db792eb). It includes the house probe (loop-block report 6b07d7aa):
  every bounded path within its bound, and pinned paths report-only.
- Release pull request CI, run 49709990997: 21 of 21 jobs succeeded. Policy
  locks runs 49710583836, 49721593368 and 49724437639 succeeded.
- Full-tier `ci.yml` run 49711516700, dispatched by Josh on
  `release/2.18.0`: 22 of 22 jobs succeeded, including Real HA on Core
  2026.12.2 (current) and 2026.12.1 (rollback).
- Core evidence run 49709991096 succeeded: coverage on Core 2026.12.2 and
  the fixture case on Core 2026.11.3.
- Readiness sweep (`release_readiness.py --contract-run 49711516700`): 3 of
  3 ready. It was run under the runtime virtual environment
  (`requirements.lock`, Python 3.12); the system Python, without the `mcp`
  package, reads 2 of 3 with a `ModuleNotFoundError`, which is the
  environment, not the release.
- Exact-version gate: the only version literal added to runtime source in
  6e7f7acf..61b8f13f is `SERVER_VERSION = "2.4.2-beta.23"`.
- Startup comparison against beta.22 (6e7f7acf), on a quiet host with a
  450-plan store: ready after startup 2 of 2 on both; startup sweep 4.08
  and 4.16 s against the 5 s budget (beta.22: 4.10 and 3.99 s); open
  21.75 and 21.98 s (beta.22: 21.96 and 21.75 s).
- `2.4.2-beta.23` is materialized with exact document resolution
  (`scripts/codex-context.py` at 45958a39: active acceptance this document,
  118 tools, no inconsistencies).

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Met.** Release pull request #764 (head 61b8f13f) ran
CI run 49709990997 (21 of 21 jobs) and the dispatched full-tier run
49711516700 (22 of 22); it merged to `main` as
45958a3908d351b4dbba192bfdca3002a3c02483 on 2026-12-15.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.** Publish run 49725460019 attempt 1 succeeded
(32 of 32 jobs). It published tag `v2.4.2-beta.23` (tag object
8786a53c1095d5e83c3762d05ca24721e0282b84) on 45958a39, the prerelease "HA
MCP Engineering Server 2.4.2-beta.23" and image
`ghcr.io/jeter-1/hass-mcp-engineering-beta` digest
`sha256:17db6ea53f26365d792697aa19d25e16d05a612ce1e303b1a68716aa12a2bbb5`
(image tags `2.4.2-beta.23` and `sha-45958a3908d351b4dbba192bfdca3002a3c02483`).
The second publish run, 49725476905 (`workflow_run`), succeeded with its
publishing jobs skipped; a third, 49725452133, was skipped. The
post-publication watchdog runs 49725460014 and [[FILL-PUB: 49729545560
result]].

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. [[FILL-INSTALLED: acceptance D-number; the architect's verify
steps; results from the Home Assistant admin session's report, attributed
and with identifiers withheld.]]

## Rollback

See the release notes, Rollback. The target is 2.4.2-beta.22 (tag
`v2.4.2-beta.22` on 01da738d, image digest
`sha256:09be10ec08e7da90794bee97c281a0f6869f28b991760e500db9d8d853e8836c`),
by restoring the pre-deploy backup or VM snapshot. In-place downgrade is
not supported.
