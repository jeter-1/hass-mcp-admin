# Engineering 2.4.2-beta.19 acceptance

**Status: in progress.** This contract covers the 2.15.0 build, released as
2.4.2-beta.19. It follows 2.4.2-beta.18 (the 2.14.0 build, HAMCP-590, #627).
Its content lands through item pull requests into the `release/2.15.0`
integration branch. The final release pull request completes every section
marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA19_RELEASE_NOTES.md`](V2_4_2_BETA19_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.19`, following 2.4.2-beta.18. On
2026-12-05 Josh answered the 2.15.0 decision sheet "All as recommended"; its
item A1 names this version declaration, so the value is authorized on the
2.15.0 release path only. "2.15.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.18 (#627),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.19 is materialized once on `release/2.15.0`, created from `main`
at 9ef2a6b5, and item pull requests carry no version change of their own.

The release is materialized in all three version authorities, with no staged
declaration left. Nothing is published or deployed.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages. It does not lift the hold on Core
2026.12.0, ha-mcp 9.4.0 or the ha_mcp_tools component.

## Items

Each item is reviewed in its own pull request into `release/2.15.0`. An item
that has not landed is not part of this release, and this contract makes no
claim about its behavior. Landed items are listed by their pull request; the
final release pull request binds their evidence. Outside this build: the
work the release notes list under "Not in this build".

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-603 | Capability-based Core compatibility (reads and readback-verified writes) | PR1 #636, PR3 #644, PR4 #643 landed; PR5 not landed |
| HAMCP-609, 487 | Dependency analysis bounds; over-bound location context | landed (#642) |
| HAMCP-610 | Trace watch expiry notice | landed (#640) |
| HAMCP-611, 504 | 5-run retention disclosure and watch hint | not landed |
| HAMCP-612 | Apply verifier depth and single/list forms, exact readback | landed (#639) |
| HAMCP-579 | Integrity coverage gap stated; service checks | coverage gap landed (#648); service checks not landed |
| HAMCP-607 | Dependency exit values over 512 bytes digested | landed (#638) |
| HAMCP-614 | Core's reason on `render_template` and automation/script write rejections | landed (#645) |
| HAMCP-600 | Native assistant exposure list | not landed |
| HAMCP-599 | Native personal-data reads | landed (#641) |
| HAMCP-584, 598 | Blueprint refusal narrowed; search tie | landed (#633, #635) |
| HAMCP-615 | Audit export with a checksum | landed (#637) |
| HAMCP-602 | Non-authoritative session label | landed (#631) |
| HAMCP-605 | Startup refusal of an all-digit access secret (the sanitizer class fix is not in this build) | landed (#630) |
| HAMCP-597 | Dashboard tile `toggle` feature warning (gap 2) | landed (#632) |
| HAMCP-626 | `list_change_plans` page building bounded | landed (#647) |

Owner-accepted behavior change, once HAMCP-609/487 lands: rolling back or
resuming a governed plan prepared before the upgrade whose target has a
configuration path longer than about 109 bytes is refused with
`EXECUTION_TASK_STORAGE_ERROR` (fail closed). Josh accepted this on
2026-12-05 ("1. 642 3 2. 626 a"). The historical-rollback tests expect that
refusal; it is not a failure of this contract.

Owner-accepted behavior, landed with HAMCP-603 PR1 (#636): Josh decided on
2026-12-06 "Pins c". On a Core that is not listed and not held, with a fresh
signed registry, integration reload, add-on restart and Home Assistant
restart are admitted on capability checks; each still needs an approved
plan. Backup stops only because ha-mcp 9.2.0 holds it. Notify has no Core
version pin, and never had one. A held or revoked Core gets no admission.
For 2.15 this replaces the decision sheet's O5 (notify, backup creation, reload, add-on restart
and Home Assistant restart keeping an exact-version pin). HAMCP-630 (2.16.0) decides whether these operations need
a Core version pin at all, and how. A test that admits them on such a Core
is evidence of this decision, not a failure of this contract.

## 1. Source and offline acceptance

**Pending.** The final release pull request binds, for each landed item:
- its owner decision and scope;
- its item pull request, reviewed head and review record;
- its required offline evidence, success and refusal paths, and negative
  reachability tests;
- a security section for each provider, write, workflow, public-schema or
  persistence change.

It also binds:
- `2.4.2-beta.19` materialized, with exact document resolution;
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
   - `2.4.2-beta.19`;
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
