# Engineering 2.4.2-beta.25 acceptance

**Status: released and accepted with notes (D166b, 2026-12-25).**
This contract covers the 2.20.0 build, released as 2.4.2-beta.25. It follows
2.4.2-beta.24 (the 2.19.0 build, HAMCP-816, #793). Its content landed through
item pull requests into the `release/2.20.0` integration branch. Release pull
request #821 merged it to `main` as 5cbc80f9 on 2026-12-25.

See also the release notes:
[`V2_4_2_BETA25_RELEASE_NOTES.md`](V2_4_2_BETA25_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.25`, following 2.4.2-beta.24. The owner
named this version for the 2.20.0 build: decision D132b (Josh, 2026-12-22,
"Beta 25, agreed."), and approved the plan that starts the build: decision
D135b (Josh, 2026-12-22, "Approved"). Both are recorded in the owner decision
record kept outside this repository. The change to `config.yaml` and
`version.py` is a protected-file edit, limited to the version line, and D132b
names it. "2.20.0" names the build, not the version string.

**Why the version was materialized on the release branch.** When the branch
was cut, `main` carried 2.4.2-beta.24 (#793), and CI validates every pull
request against `origin/main`, whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`): a pull
request that changes any file under `hass_mcp_engineering_beta/` other than
its `AGENTS.md` must carry a version newer than `main`. So 2.4.2-beta.25 was
materialized once on `release/2.20.0`, created from `main` at b33a4a98, and
item pull requests carried no version change of their own. The version is materialized in all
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
| N1 | HAMCP-868 | Release documentation | landed, #820; post-release update in a pull request into `main` |

The shared sanitizer unit S1 (HAMCP-779, HAMCP-761, HAMCP-859) moved to 2.21
(D141b) and is not part of this release.

## 1. Source and offline acceptance

The description of release pull request #821 lists each item's pull request,
reviewed head, review on record, CI run and owner decisions. Each item's
scope and offline evidence are in its own pull request. The Evidence tier
ran once, on the final release head
5bccd71de7389849eaf10d83f0757784f69110da, and passed. The release notes,
Evidence, state the results on that head.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Met.** On head 5bccd71d, pull request CI run
51790374590 passed 22 of 22 jobs and the full-tier run 51791545330 passed 23
of 23. #821 merged to `main` as 5cbc80f9f23b69f0ef5c030bad16e6878cf4088c on
2026-12-25 at 11:28:29 CST; its tree is the tree of 5bccd71d.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.** Publisher run 51821986903 succeeded on
attempt 1. It published annotated tag `v2.4.2-beta.25` (tag object
b2d8e027f489929fa81be4fa6aac0369984ef1f0) on 5cbc80f9, the prerelease "HA MCP
Engineering Server 2.4.2-beta.25" (2026-12-25 12:01:56 CST) and image
`ghcr.io/jeter-1/hass-mcp-engineering-beta` with digest
`sha256:db4a2b9ed1e64fe44ba81e477fd189c8ec083e306d01f8b9aae228958b10ae3f`
(tags `2.4.2-beta.25` and
`sha-5cbc80f9f23b69f0ef5c030bad16e6878cf4088c`). Post-publication watchdog
run 51826037463 succeeded.

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. **Accepted with notes (D166b).** Every read below is read-only,
apart from the Core restart of HAMCP-436, which is a change and needs its own
approval. That restart was not part of this acceptance.

| Row | What is checked |
| --- | --- |
| HAMCP-580, HAMCP-748, HAMCP-749 | A `configuration_integrity_analysis` with `counts_only=true` and a `change_impact_analysis`, sent at the same time from two chats, both answer; both durations, any timeout, any admin-role failure, "Dashboards read: X of Y" and any Core authority retirement are recorded. For HAMCP-580, UI template helpers are covered from their stored options, with no options flow opened, and a helper that could not be read is counted under its closed gap key, and the row stays partial. For HAMCP-748, the counts-only answer and one `group_by` walk are complete within their bounds and say what they omit. For HAMCP-749, scripts in `scripts.yaml`, in included files and in a packages directory are covered, and any unread file is counted under its closed gap key, and the row stays partial. |
| HAMCP-863 | The plans with a drifted policy decision that are not yet broken down are identified and counted again after 2026-12-29. A nonterminal one goes to the owner and the next triage. |
| F005 | HA Admin sorts the unsupported dashboard parts (308 at planning) by type, read-only (D133b). F005 closes only if every remaining gap is named, counted and either by design or outside this project's control. A standard Home Assistant card that is not read is this project's gap and gets its own row for 2.22. |
| HAMCP-436 | The restart clause and clause (f) close only on a governed Core restart of the installed system, which the owner must approve separately. Without it they stay open. |
| Lock upgrade | Locks that 2.4.2-beta.24 stored for unconfirmed backups, reloads, add-on restarts or Core restarts are gone once 24 hours have passed since the send. The tasks stay in manual review. The owner will see old locks disappear; that is expected. |

**Results.** The Home Assistant admin session observed Engineering
2.4.2-beta.25 (build 5cbc80f9, clean) installed on Core 2026.12.2, and Josh
accepted it with notes on 2026-12-25 (D166b, "Yes"). The results below come
from HA Admin's reports of that day (reads from 13:55 to 14:04 CST, and an
overlap retest from 14:46 to 14:51 CST) and the architect's record, with
identifiers withheld. This document does not observe them again. The
architect's reading of them is a Claude review of Claude work, not an
independent review. All calls were read-only, and no plan was created.

1. **Health, PASS.** Ready, no faults, no locks held, nothing corrupt or
   quarantined. `downgrade_inventory` said `drained`. No Core authority
   retirement since the start. Manual review counted 1 in F3 and 2 in tasks,
   both acknowledged as historical. Engineering was ready about 51 s after it
   started, 42.6 s of that loading its store. 118 tools were registered.
2. **Full health (HAMCP-869), PASS with a note.** It returns data again:
   48,466 characters, cut from 85,969 to fit the 60,000 limit. It names the
   one section it left out but gives no way to read it (HAMCP-893).
3. **Heavy reads at the same time (HAMCP-580, HAMCP-748, HAMCP-749), PASS on
   the retest.** In the first try the two chats did not really overlap, so it
   proved nothing about overlap. In the retest, 18 of 18 calls answered: 16
   `change_impact_analysis` calls with a forced index rebuild, and 2
   `configuration_integrity_analysis` calls with `counts_only=true` that ran
   during three of them. There was no timeout, no admin-role failure and no
   Core authority retirement. Every call read 6 of 7 dashboards; the seventh
   has no saved configuration. The two counts-only calls took 30.9 s and
   26.4 s of server time. The three overlapping impact calls took 18.2 to
   27.1 s, against 11.7 to 13.6 s for the others.
   - A `group_by` read answered in one reply and said what it left out: 1,006
     of 1,059 groups, for size. That mode has no cursor to reach them.
   - The reports do not separately show that no options flow was opened, or
     which script files were read. Those points rest on the tests and CI.
   - The three rows are closed (D166b). Coverage stays `partial`.
4. **Drifted plans (HAMCP-863), not done yet.** The recount is due after
   2026-12-29. `projection_failure_count` was 27, the same as in the
   2.4.2-beta.24 acceptance. `get_change_plan` refused two old plans with
   `policy_snapshot_mismatch`; `inspect_governance_record` reads them.
5. **Dashboard parts (F005), stays open.** The count is still 308. HA Admin
   typed 78 of them by hand, and all 78 are standard Home Assistant cards or
   parts of them: entities-card rows, heading, picture-entity, thermostat,
   the sections view, alarm-panel, weather-forecast and map. The other 230
   are untyped, because the tools do not return the type. Not reading a
   standard card is this project's gap, so F005 cannot close (HAMCP-895,
   proposed for 2.22).
6. **Governed Core restart (HAMCP-436), not run.** The restart clause and
   clause (f) stay open.
7. **Lock upgrade.** No lock was held, and no old lock was waiting for its
   24-hour release. The reports do not say whether 2.4.2-beta.24 had stored
   such locks, so the release of one was not observed.
8. **Audit records.** Recent entries hold identifiers, such as a plan ID. That
   is by design ([`AUDIT_LOG.md`](AUDIT_LOG.md)).

Also reported: `dashboard_integrity_analysis` refused three calls with
`capacity_busy` and did not say why or when to retry (HAMCP-894).

**Notes (D166b).** F005 stays open. HAMCP-893 and HAMCP-894 (both Low) are
filed for triage. The separate "Webhook Proxy for HA MCP" add-on must stay
installed when ha-mcp is removed, until it is known what it carries. No
hotfix is needed.

## Rollback

The rollback target is 2.4.2-beta.24. See the release notes, Rollback, for
its identity, the check required before a downgrade (`downgrade_inventory`
must say `drained`) and what is lost.
