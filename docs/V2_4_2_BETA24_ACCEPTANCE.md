# Engineering 2.4.2-beta.24 acceptance

**Status: released and accepted with notes (D125b, 2026-12-21).**
This contract covers the 2.19.0 build, released as 2.4.2-beta.24. It
follows 2.4.2-beta.23 (the 2.18.0 build, HAMCP-758, #764). Its content
landed through item pull requests into the `release/2.19.0` integration
branch. Release pull request #793 merged it to `main` as 713e6c03 on
2026-12-21.

See also the release notes:
[`V2_4_2_BETA24_RELEASE_NOTES.md`](V2_4_2_BETA24_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.24`, following 2.4.2-beta.23. The owner
named this version for the 2.19.0 build: decision D91b (Josh, 2026-12-16,
"Yes"), and approved the plan that starts the build: decision D96b (Josh,
2026-12-17, "Yes"). Both are recorded in the owner decision record kept
outside this repository. The change to `config.yaml` and `version.py` is a
protected-file edit, limited to the version line, and D91b names it.
"2.19.0" names the build, not the version string.

**Why the version was materialized on the release branch.** When the
branch was cut, `main` carried 2.4.2-beta.23 (#764), and CI validates every
pull request against `origin/main`, whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`): a pull
request that changes any file under `hass_mcp_engineering_beta/` other than
its `AGENTS.md` must carry a version newer than `main`. So 2.4.2-beta.24
was materialized once on `release/2.19.0`, created from `main` at
14469502, and item pull requests carried no version change of their own.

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
| A1, A2 | HAMCP-809 | Native add-on management (options design, then build) | A1 (design only) landed: #770 (4cba291c). A2 built but not enabled in 2.19 (D124b): #782 (6ae176f1), #795 (64d59851), #796 (1cce18fc); enablement, the manager role and the secret-handling redesign moved to 2.20 (HAMCP-860) |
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
| - | HAMCP-817 | Release documentation | landed: #788 (f339498a), #794 (fc8b0fa2), #797 (52cc2841); post-release update in a pull request into `main` |

States are as of `release/2.19.0` at 52cc2841, the merge of #797 and the
release head. The release notes state each landed item's changes and the
known limitations.

## 1. Source and offline acceptance

### Item pull requests

Pull requests into `release/2.19.0` ran the Fast checks and CI under the
`release/*` base exception in `AGENTS.md`, with no per-item Evidence. Each
row gives the pull request, its merge commit into `release/2.19.0`, its
reviewer of record and its rounds, as release pull request #793 lists
them. The CI run on each pull request's last head is in that pull request,
not restated here. Merge trains (D90b): #770 then #788; #795 then #794;
#796 then #797. The architect checked each train's combined tree.

| PR | Item | Merge commit | Reviewer of record | Rounds |
| --- | --- | --- | --- | --- |
| #766 | HAMCP-816 version declaration (D0) | `a8cb78a5` | agy | r1 |
| #768 | HAMCP-668 provider matrix at live size (A0) | `63354c15` | agy | r1 |
| #767 | HAMCP-812 retained-task re-apply guard pin (test only) | `501a6d7e` | agy | r1 |
| #775 | HAMCP-822 Core dispatch gate pins (test only) | `001859d2` | agy | r1 |
| #769 | HAMCP-782 refused revalidation at every lane site | `c3991407` | agy | r1, r2 |
| #773 | HAMCP-781 trace-watch poller supervision (W2) | `9239e06a` | agy | r1, r2 |
| #776 | HAMCP-790, HAMCP-794, HAMCP-761 sanitizer subset (S1) | `5780c749` | agy; Codex (security) | agy r1, r2; Codex r1 |
| #772 | HAMCP-778, HAMCP-800 radio stub lane; system health scope (R1) | `9484d56c` | agy | r1, r2 |
| #774 | HAMCP-792, HAMCP-814 task index in-place rewrites (V3) | `30f69465` | agy | r1, r2 |
| #777 | HAMCP-691 to HAMCP-695 every Core read under a lease (L1) | `0433ce46` | agy | r1, r2 |
| #771 | HAMCP-811, HAMCP-813 compact health pending governance (V1) | `5bd6b620` | agy | r1, r2 |
| #778 | HAMCP-801, HAMCP-804 bounded bulk executor (E1) | `614f4d2c` | agy | r1, r2 |
| #779 | HAMCP-834 recovery lease check fails closed | `92dd9b69` | Codex (read-only) | r1, r2 (with D113b mutation evidence) |
| #780 | HAMCP-845 test harness and cursor clock (test only) | `c2d07a03` | agy | r1, r2 |
| #781 | HAMCP-836 blank scene update device class (D110b) | `308f3c30` | agy | r1 |
| #783 | HAMCP-805 integrity inventories projected and sliced (E3) | `32d1ad43` | agy | r1, r2 |
| #784 | HAMCP-798 `core_authority_retired` audit (E2) | `be99c471` | agy | r1-r3 (D116b) |
| #785 | HAMCP-847 padded scene device class (D112b) | `367a79e2` | agy | r1, r2 |
| #786 | HAMCP-430, HAMCP-483 custom dashboard cards (C2) | `d31f8bda` | agy | r1, r2 |
| #790 | HAMCP-807, HAMCP-765 integration scenes, labeled scene keys (C3) | `ae34735e` | agy | r1, r2 |
| #789 | HAMCP-818 incident and handoff inventories sliced | `2b72e3b0` | agy | r1, r2 |
| #791 | HAMCP-308, HAMCP-764 bounded-source evidence loss (C4) | `61795840` | agy | r1, r2 |
| #787 | HAMCP-802, HAMCP-806, HAMCP-766 script coverage (C1) | `8c46eaec` | agy | r1-r3 (D120b) |
| #792 | HAMCP-819, HAMCP-855 scoped finding caps, dynamic references | `0f40078b` | agy | r1, r2 |
| #782 | HAMCP-809 governed add-on management (A2) | `6ae176f1` | agy; Codex (security) | agy r1, r2; Codex r1-r3 (D114b) |
| #770 | HAMCP-809 A1 add-on options design (docs only, D102b) | `4cba291c` | agy; Codex (design) | agy r1; Codex r1, r2 |
| #788 | HAMCP-817 release docs | `f339498a` | agy | r1, r2 |
| #795 | HAMCP-809 integration review r1 H1 and H2 fixes (D122b) | `64d59851` | agy (integration round 2 on #793) | n/a; 18 of 18 mutants killed |
| #794 | HAMCP-817 integration review r1 H3 rollback docs | `fc8b0fa2` | agy | r1, r2 |
| #796 | HAMCP-809 A2 dormant, the beta.23 add-on surface (D124b) | `1cce18fc` | agy (focused, D123b) | r1; 12 of 12 mutants killed |
| #797 | HAMCP-817 release docs for D124b | `52cc2841` | agy | r1, r2 |

Each item pull request's owner decision, scope, offline evidence (success
and refusal paths and negative reachability) and security section are in
its own pull request description.

### Review record

One reviewer per pull request for its whole life. agy is the reviewer of
record for every unit (D95b) unless the row says otherwise; Codex means a
read-only `codex exec` run. The source is the review copies in the
architect review store, kept outside this repository.

### Final release head

Head 52cc28419cc4c1c368af67799ea49d59c3b3e2fc (the `release/2.19.0` tip,
the #797 merge). It differs from 1cce18fc by documentation only. Every row
below is for that head unless it says otherwise.
- Integration review over `main..release/2.19.0`, agy, two rounds. Round
  1 (14469502..f339498a): CHANGES_REQUIRED; H1 and H2 were fixed by #795
  and H3 by #794; M1 is HAMCP-858. Round 2 (f339498a..fc8b0fa2):
  CHANGES_REQUIRED, with three Highs in A2. Owner decisions D123b and D124b
  resolved them by shipping A2 dormant (#796, agy READY_WITH_FOLLOW_UP),
  not by a third round. Follow-ups: HAMCP-857 to HAMCP-861. Copies:
  `agy-hass-mcp-admin-793-r1.md`, `agy-hass-mcp-admin-793-r2.md` and
  `agy-hass-mcp-admin-796-r1.md` in the architect review store.
- Evidence tier: passed (2026-12-21, 00:54 to 02:17 CST), base 14469502,
  with the 74 protected paths of #793 declared: 11 shards, 21,821 tests
  run and 24 skipped. It includes the house loop-block probe; the rows
  over the hard bound (startup, plan creation) were over it in 2.18 too.
- Release pull request CI, run 50746644865: 21 of 21 jobs succeeded.
  Policy locks runs 50746642992 and 50746901339 succeeded.
- Full-tier `ci.yml` run 50746684333, dispatched by Josh on
  `release/2.19.0`: 22 of 22 jobs succeeded, including Real HA on Core
  2026.12.2 (current) and 2026.12.1 (rollback).
- Core evidence run 50746644857 succeeded: coverage on Core 2026.12.2 and
  the fixture case on Core 2026.11.3. The radio stub receipt (job
  156594133264) passed on Core 2026.12.2.
- Readiness sweep (`release_readiness.py --contract-run 50746684333`,
  runtime virtual environment): 3 of 3 ready.
- Exact-version gate: the only version literal added to runtime source in
  14469502..52cc2841 is `SERVER_VERSION = "2.4.2-beta.24"`.
- Startup comparison against beta.23 (45958a39): ready after startup 2 of
  2 on both; no startup-budget hit; mean open wall time 22.07 s on beta.23
  and 22.66 s on beta.24 (+2.7%), under the 20% gate.
- Tool catalog: no separate CI observation was made; the catalog and
  read-coverage matrix pins passed in the Evidence unit suite.
- `2.4.2-beta.24` is materialized with exact document resolution
  (`scripts/codex-context.py` at 713e6c03, read for this update: active
  acceptance this document, 118 tools, no inconsistencies).

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Met.** Release pull request #793 (head 52cc2841) ran
CI run 50746644865 (21 of 21 jobs) and the dispatched full-tier run
50746684333 (22 of 22); it merged to `main` as
713e6c03259868ab58eb477728c16462e6c64984 on 2026-12-21.

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Done.** Push publisher run 50798647853 succeeded (32
of 32 jobs). It published annotated tag `v2.4.2-beta.24` (tag object
c386e31c6e493377b21e0eed79eced8aa8a8ad33) on 713e6c03, the prerelease "HA
MCP Engineering Server 2.4.2-beta.24" (published 2026-12-21 06:48:45 CST)
and image `ghcr.io/jeter-1/hass-mcp-engineering-beta` digest
`sha256:5d0772e6a367b8ce96e082e7b351327ceca7afd3f2de38a2bedc6a288b37f1ab`
(image tags `2.4.2-beta.24` and
`sha-713e6c03259868ab58eb477728c16462e6c64984`). The post-publication
watchdog runs 50799525000, 50804193684 and 50804283239 succeeded.

## 4. Installed read-only acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. **Accepted with notes (D125b).** The release pull request did not
name the reads beforehand; the list below is the reads the Home Assistant
admin session reported, with identifiers withheld. Every read was
read-only, and no plan was created.

**Results.** The Home Assistant admin session observed Engineering
2.4.2-beta.24 (build 713e6c03, clean) installed on Core 2026.12.2, after a
restart at about 06:57 CST, and Josh accepted that installed release with
notes on 2026-12-21 (D125b, "Yes"). The results below come from HA Admin's
report (2026-12-21, 07:03 CST) and the architect's record; this document
does not re-observe them.
1. **Health, PASS.** Ready, no faults. No legacy, corrupt or quarantined
   records, and no backlog. `last_retirement_close_cause` and its time
   were null: the restart reset them and no retirement happened, so the
   E2 retirement fields (HAMCP-798) were not tested. Manual review counted
   1 in F3 and 2 in tasks (both acknowledged and historical), the same
   mismatch as before.
2. **Load (HAMCP-801), PASS.** `configuration_integrity_analysis` with
   `counts_only` took 28.7 s, including an in-call index build of 11.5 s;
   "Dashboards read: 6 of 7 listed; 1 with no saved configuration
   (auto-generated default)". No timeout, no admin-role failure and no
   retirement. `dashboard_integrity_analysis` took 1.1 s. A later
   integrity read that hit the cache took 18.0 s.
3. **Leases (L1), PASS.** 42 runtime profiles compatible (41 before).
   `create_config_entry_reload_plan` is listed, available and unchanged.
4. **Add-ons (A2 dormant, D124b), PASS.** No native add-on start, stop,
   update or options tool. `ha_get_app` through `upstream_read_gateway`
   (ha-mcp 9.2.0) read one add-on. `create_addon_restart_plan` is as in
   beta.23.
5. **Coverage (F005), not closable.** Scripts partial: 88 examined, 1
   failed (`script_yaml_redacted_fields`, at source level), and the
   warning "6 dynamic reference(s) at 6 location(s), 4 distinct
   template(s)". Scenes complete: 2 provided by an integration. Dashboards
   partial: 6 of 7, with `custom_card_unparsed` 187 (by type),
   `unsupported_component` 308 and `dynamic_value` 2. Templates partial: 6
   dynamic references unresolved. Closed since 2026-12-02: the
   `scripts.yaml` and includes gap, integration-provided scenes, and the
   auto-generated default dashboard.
6. **Stage f:** not run.

Also reported as unexpected:
- `governance.projection_failure_count` 27 (26
  `current_policy_decision_drift`, 1 superseded), first looked at on this
  day: HAMCP-863 (not a 2.19 regression);
- "6 locations" for 4 distinct paths (two paths counted twice under
  different finding ids): HAMCP-862;
- 2 add-ons were updated, not by the Home Assistant admin session;
- `last_task_failure_category` `dispatch_authority_unavailable` survived
  the restart;
- the cache-hit integrity read (18 s) is slow.

**Notes (D125b).** HAMCP-801 is fixed live: 6 of 7 dashboards read, no
admin-role failure and no retirement. L1 admits 42 profiles. A2 is dormant
as designed (D123b, D124b); native add-on management moves to 2.20. F005
is not closable: the remaining gaps are mostly by design, and its closure
rule is to be settled in 2.20. The retirement health fields are untested.
HAMCP-862 (Low) and HAMCP-863 (Medium) target 2.20 (see the release notes,
Known limitations). No hotfix is needed.

## Rollback

See the release notes, Rollback. The target is 2.4.2-beta.23 (tag
`v2.4.2-beta.23` on 45958a39, image digest
`sha256:17db6ea53f26365d792697aa19d25e16d05a612ce1e303b1a68716aa12a2bbb5`).
Release pull request #793 states rollback for the add-on operations only
(below); it does not state whether rolling back is safe for the other
stored formats.

### Rollback to beta.23

A2 is built but not enabled in 2.19 (D124b, #796). This contract records
the conditions that follow:

- **No add-on precondition.** No beta.24 plan or task can carry
  `restart_self_addon`, `start_addon`, `stop_addon`, `update_addon` or
  `set_addon_options`, every `restart_addon` plan names
  `upstream_operational_lifecycle` (beta.23's provider), and no add-on
  outcome record is written. The add-on operations put no precondition on
  a rollback to beta.23, and `AddonOutcomeStore`
  (`<governance_path>/addon_outcome/`) and A2 records carry no rollback
  burden.
- **Superseded.** The precondition, the open-task recovery and the
  quarantine conditions recorded here for an A2-enabled build (#794) are
  superseded by D124b for 2.19. They apply again when 2.20 enables A2
  (HAMCP-860); HAMCP-857 tracks downgrade safety for those tasks.

The release notes, Rollback, Evidence, say which of these claims come from
source and tests, and what was not checked.
