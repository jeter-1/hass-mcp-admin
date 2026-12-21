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
a pull request that changes any file under `hass_mcp_engineering_beta/`
other than its `AGENTS.md` must carry a version newer than `main`. So 2.4.2-beta.24 is materialized once on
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
| D0 | HAMCP-816 | Version declaration 2.4.2-beta.24 | landed: #766 (a8cb78a5) |
| E1, E3 | HAMCP-801, HAMCP-804, HAMCP-805 | Load starvation under heavy reads: bounded executor, no degraded dashboard generation, phase timings; the 2026-12-16 authority retirement's cause | landed: HAMCP-801 and HAMCP-804 (E1) #778 (614f4d2c); HAMCP-805 (E3) #783 (32d1ad43) |
| E2 | HAMCP-798 | Diagnosable Core authority retirement (`close_cause`) | landed: #784 (be99c471) |
| C1 | HAMCP-802, HAMCP-806, HAMCP-766 | Script coverage: one true warning, coverage counters | landed: #787 (8c46eaec) |
| C2 | HAMCP-430, HAMCP-483 | Custom-card dashboard references; auto-generated default dashboard | landed: #786 (d31f8bda) |
| C3 | HAMCP-807, HAMCP-765 | Scenes with no configuration in Home Assistant; labeled scene keys | landed: #790 (ae34735e) |
| C4 | HAMCP-308, HAMCP-764, HAMCP-819 | Bounds disclosure; integrity audit fields; undisclosed caps on direct dependency findings | landed: HAMCP-308 and HAMCP-764 #791 (61795840); HAMCP-819 #792 (0f40078b) |
| W1 | HAMCP-808 | Durable trace-watch design (design only) | moved to 2.20 (D99b); plan outcome 3 not met |
| W2 | HAMCP-781 | Trace-watch poller supervision | landed: #773 (9239e06a) |
| A0 | HAMCP-668 | Capability provider matrix headroom | landed: #768 (63354c15) |
| A1, A2 | HAMCP-809 | Native add-on management (options design, then build) | A2 landed: #782 (6ae176f1); A1 (design only) lands with #770 in this train, #770 first |
| R1 | HAMCP-778, HAMCP-800 | Z-Wave and Zigbee readers on real Core through stubs | landed: #772 (9484d56c) |
| G1 | HAMCP-662 | Config-flow schema reads | moved to 2.20 (D99b) |
| V1-V3 | HAMCP-811, HAMCP-812, HAMCP-813, HAMCP-814, HAMCP-792 | Review-found fixes and test gaps | landed: V1 HAMCP-811 and HAMCP-813 #771 (5bd6b620); V2 HAMCP-812 #767 (501a6d7e, test only); V3 HAMCP-792 and HAMCP-814 #774 (30f69465) |
| S1 | HAMCP-779, HAMCP-790, HAMCP-761, HAMCP-794 | Sanitizer | subset landed: #776 (5780c749), HAMCP-794, HAMCP-790 in part, HAMCP-761 key-truncation class only; HAMCP-779 and the rest of HAMCP-761 moved to 2.20 (D99b) |
| F1 | HAMCP-789, HAMCP-797, HAMCP-777 | F3 correctness | moved to 2.20: HAMCP-789 and HAMCP-797 (D106b), HAMCP-777 (D109b) |
| L1 | HAMCP-691 to HAMCP-695 | Lease gaps | landed: #777 (0433ce46) |
| T1 | HAMCP-784, HAMCP-785, HAMCP-827, HAMCP-782 | Test-only | HAMCP-782 landed: #769 (c3991407); HAMCP-784, HAMCP-785 and HAMCP-827 moved to 2.20 (D121b) |
| - | HAMCP-822 | Core dispatch gate pins (test only) | landed: #775 (001859d2) |
| - | HAMCP-834 | Recovery lease check fails closed at the bound | landed: #779 (92dd9b69) |
| - | HAMCP-845 | Test harness and cursor-clock fixes (test only) | landed: #780 (c2d07a03) |
| - | HAMCP-836 | Blank device class on scene update is unresolved (D110b) | landed: #781 (308f3c30) |
| - | HAMCP-847 | Padded device class on the two scene gateways is unresolved (D112b) | landed: #785 (367a79e2) |
| - | HAMCP-818 | The same whole-list sanitize-on-loop block in the handoff and incident providers | landed: #789 (2b72e3b0) |
| - | HAMCP-855 | Handoff dynamic entity selection open questions restored | landed: #792 (0f40078b) |
| - | HAMCP-817 | Release documentation | pending: this documentation pull request |

States are as of `release/2.19.0` at 6ae176f1, with #770 (A1) merged
first in the same train as this pull request. The release notes state
each landed item's changes and the known limitations.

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

The rollback target is 2.4.2-beta.23. The final release pull request states
whether rolling back is safe for the other stored formats.

### Rollback to beta.23

The release notes, Rollback, give the procedure. This contract records its
conditions:

- **Precondition.** Before a downgrade, no execution task may be in a
  non-terminal state for `restart_self_addon`, `start_addon`, `stop_addon`,
  `update_addon` or `set_addon_options`, nor for a `restart_addon` whose
  plan names the provider `direct_supervisor_addon_lifecycle`
  (`operational.provider` in `get_change_plan`). The check uses
  `get_server_health` once `governance.status` is not `pending`
  (`governance.execution_tasks.nonterminal_tasks` and
  `governance.f3.nonterminal_execution_count` both 0), else
  `list_execution_tasks` by state, following `next_cursor` while
  `has_more` is true and reading each of `omitted_ids`. F3 work counted
  with no open task is waited out.
- **Otherwise.** The #793 integration review (agy, round 1, H3) reports
  that, if such a task is open, beta.23 does not start (new operations) or
  F3 is faulted with `execution_ready: false` (native restart).
  Recovery is to return to beta.24 and let the task end.
- **Quarantine.** beta.23 moves every plan record of the five new operations
  to `<governance_path>/operational-administration-v3/quarantine/<plan_id>.<seconds>.corrupt`
  (`GOVERNANCE_PATH`, by default `/data/governance/change_plans`),
  and deletes it if the move fails. beta.24 restores each verified record
  at its next startup, and reports the result in
  `governance.storage.quarantine_restoration`. A retained record is
  recovered from the backup taken before the downgrade.
- **Follow-up.** beta.23 is shipped, so these conditions hold for any
  rollback to it. HAMCP-857 is the 2.20 follow-up for downgrade safety of
  these tasks in later releases; it does not change these conditions.

The release notes, Rollback, Evidence, say which of these claims come from
source, from the reviews' executed probes, or from this pull request's
offline probe, and what was not checked.
