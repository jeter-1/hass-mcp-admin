# Engineering 2.4.2-beta.25 acceptance

This contract covers the 2.20.0 build, released as 2.4.2-beta.25. It follows
2.4.2-beta.24 (the 2.19.0 build, HAMCP-816, #793). Its content landed through
item pull requests into the `release/2.20.0` integration branch. The release
pull request's description states the Evidence result, release CI, tool
catalog, rollback target and publication; a documentation pull request after
the release records the outcome.

See also the release notes:
[`V2_4_2_BETA25_RELEASE_NOTES.md`](V2_4_2_BETA25_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.25`, following 2.4.2-beta.24. The owner
named this version for the 2.20.0 build: decision D132b (Josh, 2026-12-22,
"Beta 25, agreed."), and approved the plan that starts the build: decision
D135b (Josh, 2026-12-22, "Approved"). Both are recorded in the owner decision
record kept outside this repository. The change to `config.yaml` and
`version.py` is a protected-file edit, limited to the version line, and D132b
names it. "2.20.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.24
(#793), and CI validates every pull request against `origin/main`, whatever
its base (`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`):
a pull request that changes any file under `hass_mcp_engineering_beta/`
other than its `AGENTS.md` must carry a version newer than `main`. So 2.4.2-beta.25 is materialized once on
`release/2.20.0`, created from `main` at b33a4a98, and item pull requests
carry no version change of their own. The version is materialized in all
three version authorities (`config.yaml`, `version.py` and
`scripts/validate_addon_metadata.py`), with no staged declaration left.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item is reviewed in its own pull request into `release/2.20.0`, or in a
merge train under the owner's standing rule (D136b). An item that has not
landed is not part of this release, and this contract makes no claim about
its behavior. Each unit edits only the protected files its stated purpose
needs, after its file list has been checked (D129b).

| Unit | Item | Scope | State |
| --- | --- | --- | --- |
| D0 | HAMCP-866, HAMCP-864 | Version declaration 2.4.2-beta.25; beta.24 changelog correction | landed, #799 |
| K1 | HAMCP-867 | Core 2026.12.3 reviewed binding and support-window slot | landed, #800 |
| T4 | HAMCP-869 | Oversized structured replies | landed, #807 |
| R1 to R4 | HAMCP-789, HAMCP-797, HAMCP-846, HAMCP-848, HAMCP-732, HAMCP-757, HAMCP-436 (restart clause) | Recovery of governed tasks | landed, #814, #817, #818, #819 |
| S2 | HAMCP-540, HAMCP-861 | Audit records | landed, #808 |
| T1 | HAMCP-854, HAMCP-862, HAMCP-852 | Packages coverage and counts | landed, #811 |
| T2 | HAMCP-745, HAMCP-856, HAMCP-740, HAMCP-574, HAMCP-870 | Handoff and approval state | landed, #810 |
| T3 | HAMCP-849 | Device class readers | landed, #812 |
| M1 | HAMCP-831, HAMCP-832, HAMCP-837, HAMCP-850 | Small runtime follow-ups | landed, #809 |
| M2a to M2c | HAMCP-784, HAMCP-827, HAMCP-785, HAMCP-835 | Test-only | landed, #802, #803, #804 |
| (D140b) | HAMCP-875 | A start that removes old task records | landed, #805 |
| A2 | HAMCP-871 | Design only for enabling native add-on management | finished; not an approved contract; no runtime change |
| N1 | HAMCP-868 | Release documentation | landed, #820 |

The shared sanitizer unit S1 (HAMCP-779, HAMCP-761, HAMCP-859) moved to 2.21
(D141b) and is not part of this release.

## 1. Source and offline acceptance

The release pull request's description binds each landed item's
owner decision and scope, its pull request, reviewed head and review record,
its offline evidence (success and refusal paths and negative reachability),
and its security section. It also binds `2.4.2-beta.25` materialized with
exact document resolution, the final head SHA, its `validate` run and the
single Evidence tier log. The Evidence tier runs once, on the final release
head.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. The release pull request's description states the run.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. A documentation pull request after the release records
the outcome.

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. **Pending.** Every read below is read-only, apart from the Core
restart of HAMCP-436, which is a change and needs its own approval.

| Row | What is checked |
| --- | --- |
| HAMCP-580, HAMCP-748, HAMCP-749 | A `configuration_integrity_analysis` with `counts_only=true` and a `change_impact_analysis`, sent at the same time from two chats, both answer; both durations, any timeout, any admin-role failure, "Dashboards read: X of Y" and any Core authority retirement are recorded. For HAMCP-580, UI template helpers are covered from their stored options, with no options flow opened, and a helper that could not be read is counted under its closed gap key, and the row stays partial. For HAMCP-748, the counts-only answer and one `group_by` walk are complete within their bounds and say what they omit. For HAMCP-749, scripts in `scripts.yaml`, in included files and in a packages directory are covered, and any unread file is counted under its closed gap key, and the row stays partial. |
| HAMCP-863 | The plans with a drifted policy decision that are not yet broken down are identified and counted again after 2026-12-29. A nonterminal one goes to the owner and the next triage. |
| F005 | HA Admin sorts the unsupported dashboard parts (308 at planning) by type, read-only (D133b). F005 closes only if every remaining gap is named, counted and either by design or outside this project's control. A standard Home Assistant card that is not read is this project's gap and gets its own row for 2.22. |
| HAMCP-436 | The restart clause and clause (f) close only on a governed Core restart of the installed system, which the owner must approve separately. Without it they stay open. |
| Lock upgrade | Locks that 2.4.2-beta.24 stored for unconfirmed backups, reloads, add-on restarts or Core restarts are gone once 24 hours have passed since the send. The tasks stay in manual review. The owner will see old locks disappear; that is expected. |

No result is recorded yet.

## Rollback

The release pull request's description states the rollback target and
whether rolling back is safe. The release notes already state the check
required before a downgrade (`downgrade_inventory` must say `drained`).
