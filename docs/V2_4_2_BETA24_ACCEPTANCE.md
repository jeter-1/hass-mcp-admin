# Engineering 2.4.2-beta.24 acceptance

**Status: in progress.** This contract covers the 2.19.0 build, released as
2.4.2-beta.24. It follows 2.4.2-beta.23 (the 2.18.0 build, HAMCP-758,
#764). Its content lands through item pull requests into the
`release/2.19.0` integration branch. The final release pull request
completes every section marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA24_RELEASE_NOTES.md`](V2_4_2_BETA24_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.24`, following 2.4.2-beta.23. The owner
named this version for the 2.19.0 build: decision D91b (Josh, 2026-12-16,
"Yes"), and approved the plan that starts the build: decision D96b (Josh,
2026-12-17, "Yes"). Both are recorded in the owner decision record kept
outside this repository. The change to `config.yaml` and `version.py` is a
protected-file edit, limited to the version line, and D91b names it.
"2.19.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.23
(#764), and CI validates every pull request against `origin/main`, whatever
its base (`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`):
a pull request that changes Engineering runtime files must carry a version
newer than `main`. So 2.4.2-beta.24 is materialized once on
`release/2.19.0`, created from `main` at 14469502, and item pull requests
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

Each item is reviewed in its own pull request into `release/2.19.0`, or in a
merge train under the owner's standing rule (D90b). An item that has not
landed is not part of this release, and this contract makes no claim about
its behavior. Each unit names its protected files in its design note, for
that unit's stated purpose only (D92b), and edits none before the note is
accepted.

| Unit | Item | Scope | State |
| --- | --- | --- | --- |
| D0 | HAMCP-816 | Version declaration 2.4.2-beta.24 | in review |
| E1 | HAMCP-801, HAMCP-804, HAMCP-805 | Load starvation under heavy reads: bounded executor, no degraded dashboard generation, phase timings; the 2026-12-16 authority retirement's cause | planned; not landed |
| E2 | HAMCP-798 | Diagnosable Core authority retirement (`close_cause`) | planned; not landed |
| C1 | HAMCP-802, HAMCP-806, HAMCP-766 | Script coverage: one true warning, coverage counters | planned; not landed |
| C2 | HAMCP-430, HAMCP-483 | Custom-card dashboard references; auto-generated default dashboard | planned; not landed |
| C3 | HAMCP-807, HAMCP-765 | Scenes with no configuration in Home Assistant; labeled scene keys | planned; not landed |
| C4 | HAMCP-308, HAMCP-764 | Bounds disclosure; integrity audit fields | planned; not landed |
| W1 | HAMCP-808 | Durable trace-watch design (design only) | planned; not landed |
| W2 | HAMCP-781 | Trace-watch poller supervision | planned; not landed |
| A0 | HAMCP-668 | Capability provider matrix headroom | planned; not landed |
| A1, A2 | HAMCP-809 | Native add-on management (options design, then build) | planned; not landed |
| R1 | HAMCP-778, HAMCP-800 | Z-Wave and Zigbee readers on real Core through stubs | planned; not landed |
| G1 | HAMCP-662 | Config-flow schema reads | planned; not landed |
| V1-V3 | HAMCP-811, HAMCP-812, HAMCP-813, HAMCP-814, HAMCP-792 | Review-found fixes and test gaps | planned; not landed |
| S1 | HAMCP-779, HAMCP-790, HAMCP-761, HAMCP-794 | Sanitizer | planned; not landed |
| F1 | HAMCP-789, HAMCP-797, HAMCP-777 | F3 correctness | planned; not landed |
| L1 | HAMCP-691 to HAMCP-695 | Lease gaps | planned; not landed |
| T1 | HAMCP-784, HAMCP-785, HAMCP-782 | Test-only | planned; not landed |

## 1. Source and offline acceptance

**Pending.** The final release pull request binds each landed item's
owner decision and scope, its pull request, reviewed head and review record,
its offline evidence (success and refusal paths and negative reachability),
and its security section. It also binds `2.4.2-beta.24` materialized with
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
