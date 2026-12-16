# Engineering 2.4.2-beta.23 release notes

**Status: released and accepted with notes (D83b, 2026-12-16).**
Engineering 2.4.2-beta.23 is the 2.18.0 build. It builds on 2.4.2-beta.22
(the 2.17.1 hotfix, HAMCP-744, #729). Its content landed through item pull
requests into the `release/2.18.0` integration branch, created from `main`
at 6e7f7acf. Release pull request #764 merged it to `main` as 45958a39 on
2026-12-15. It is published as tag `v2.4.2-beta.23` (a prerelease) and
image
`sha256:17db6ea53f26365d792697aa19d25e16d05a612ce1e303b1a68716aa12a2bbb5`.
The Home Assistant admin session observed it installed on Core 2026.12.2,
and Josh accepted it as installed with notes (D83b); two issues found
after release are listed under Known limitations.

The owner approved the 2.18.0 plan (D48) after re-cutting it around the
house-audit blockers (D38, D39). It covers native radio and Thread health,
a usable global integrity read, runtime evidence that survives, the load
stalls on large stores (HAMCP-738 and related rows) and two security fixes
(HAMCP-728 with HAMCP-727, and HAMCP-726).

Acceptance: [`V2_4_2_BETA23_ACCEPTANCE.md`](V2_4_2_BETA23_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized at the base of `release/2.18.0` (#732,
HAMCP-758). Every planned item below has landed in `release/2.18.0`; the
CI-machinery pull request #758 (HAMCP-755 and HAMCP-324) landed last and
alone (D40, D75b). The repository tracker for these notes is HAMCP-799.
Release pull request #764 merged `release/2.18.0` (head 61b8f13f) to `main`
as 45958a3908d351b4dbba192bfdca3002a3c02483. The tag `v2.4.2-beta.23`
points at that commit.

As in beta.22, ha-mcp 9.2.0 stays installed. ha-mcp 9.4.0 and the
`ha_mcp_tools` component stay held.

## Before you upgrade

- **No tool is added, removed or renamed by an item pull request.** New
  behavior is opt-in on existing tools (`get_system_health`
  `include_radios`, `get_server_health` `detail="compact"`,
  `configuration_integrity_analysis` `counts_only` and `group_by`,
  `get_logbook` `name_only`, `set_automation_trace_watch` `path_filter` and
  the `clear` action). The catalog stays at 118 tools (see Tool catalog).
- **Default replies are unchanged** for `get_server_health` (full stays the
  default, D59b) and for `configuration_integrity_analysis` without the new
  options.
- **`list_change_plans` pages are built in short slices** and can now say
  `partial: true` with a `moved_candidates` count (see Known limitations
  for how to read them).
- **Applies inside a Core restart window** are refused at entry with a
  retryable `core_authority_recovering` refusal and create no task
  (HAMCP-742).
- **Stored formats.** The final release pull request states which plan and
  task store files beta.23 adds or changes, and whether rolling back to
  beta.22 over them is safe (see Rollback).

## Items

| Item | Scope | Pull request (merge commit) |
| --- | --- | --- |
| HAMCP-758 | Version declaration 2.4.2-beta.23 (D45) | #732 (c967048e) |
| HAMCP-747, HAMCP-333 | A1: Thread radio health in `get_system_health`; `error_class` on delegated system health sections (D51) | #737 (7646a0bf) |
| HAMCP-747 | Real-Core lane step for `include_radios` (ruling E0 (i)) | #748 (77599f42) |
| HAMCP-735 | Retired `ha_get_integration` row removed from the provider matrix (D61b) | #742 (34ee96b4) |
| HAMCP-747 | A2: Matter health: topology summary, derived partitions, node pages (D51, D60b) | #750 (63ae84a9) |
| HAMCP-675, HAMCP-677 (e), (f) | A3: Z-Wave and Zigbee health; `entry_id` input and echo (D51, D66b) | #753 (745d59d6) |
| HAMCP-770 | Radio-health read files in the Core drift inventory | #757 (b0ae52fc) |
| HAMCP-748 | B1: integrity `counts_only`, `group_by`, slimmer compact rows (D53) | #739 (f28c7e36) |
| HAMCP-749 | B2: `scripts.yaml`, includes and labeled top-level keys (D53) | #738 (96042481) |
| HAMCP-580 | B3: UI template helpers from their stored options (D53, D54, D57) | #749 (00394a67) |
| HAMCP-619 | B4: device, area, floor and label targets as consumers (D53, D58b, D64b) | #743 (7391ea44) |
| HAMCP-750 | C1a: trace-watch path filter and `clear` action (D49, D50) | #740 (10516434) |
| HAMCP-750 | C1b: trace watches catch up after a Core authority retirement; audit fields (D49, D60b) | #747 (ae0f7a39) |
| HAMCP-751 | C2a: `get_logbook` window split and `name_only` (D49) | #735 (30c099d8) |
| HAMCP-751 | C2b: incident logs read a 7-day window (D49) | #736 (59b7259e) |
| HAMCP-759 | Approval-panel loop-lag test made count-based (test only) | #733 (d5fe4b3b) |
| HAMCP-738 | D0: house-scale fixture, per-call store-count pins, Evidence loop-block probe (test and check script only) | #734 (06e88fb5) |
| HAMCP-738, HAMCP-705 | D1a: bounded `list_change_plans` and `GET /records`, no rebuild on the event loop (D42, D56) | #745 (02f7cc28) |
| HAMCP-738, HAMCP-760 | D2: task store pages from its navigation index (D65b) | #754 (fc3b97ca) |
| HAMCP-742, HAMCP-752 | D3: apply refused in a Core restart window; prompt readback of observation-only children (D71b, D79b) | #760 (90c99a7d) |
| HAMCP-753, HAMCP-754 | D4: opt-in compact `get_server_health`; impact analysis sanitizes only the registry entries it uses (D59b, D74b, D76b) | #759 (195db136) |
| HAMCP-768 | D1h: HAMCP-171 health verdict cache hardening (D52, D77b, D78b, D81b) | #761 (d3f89e54) |
| HAMCP-728, HAMCP-727 | E1: provider reasons never carry part of a known secret (D44, D62b, D67b) | #746 (0e41d81e) |
| HAMCP-726 | E2: one known-secret set for every screen (D63b, D68b) | #756 (4d3c6a79) |
| HAMCP-783 | Package-read test proves off-loop work without timing it; trace-watch retirement tests wait on structure, not time (test only) | #751 (05ef2602), #762 (9509b7a8) |
| HAMCP-755, HAMCP-324 | Core-evidence retry per new reviewed binding; publish summary names a verified digest only after verification (D75b, D76b) | #758 (ae3a38d8) |
| HAMCP-799 | These release notes, the acceptance and the release pull request | #764 (45958a39); post-release update #765 |

Merge trains under the owner's standing rule (D40) carried some items:
#741 (train 1), #744 (train 2), #752 (train 4) and #755 (train 5).

Not in 2.18 (owner decisions or architect rulings, each with its own row):
- the stored-plan safety-verdict cache (D1b, D42), HAMCP-767, target 2.19.0;
- HAMCP-705 parts (1) and (2), HAMCP-788, target 2.19.0 (D69b);
- the audit record of Core-authority retirements (H3), HAMCP-798, target
  2.19.0 (D82b);
- HAMCP-545 (shared sanitizer code and pin keys), target 2.19.0 (D43);
- the add-on Log tab readability cleanup (D41, "Later").

## What changed

### Radio and Thread health (HAMCP-747, 333, 675, 677, 735, 770)

`get_system_health` gains an opt-in `include_radios` with
`radio="thread"`, `"matter"`, `"zwave"` or `"zigbee"`. Each radio is read
over the plain Core WebSocket under the basic read profile:
- **Thread** (#737): `thread/list_datasets`, `otbr/info` and the border
  routers seen in a bounded `thread/discover_routers` window.
- **Matter** (#750): a topology summary, derived partitions and node
  pages, with a continuation cursor (D60b adds `get_system_health` to the
  cursor argument set).
- **Z-Wave and Zigbee** (#753): network health from Core's Z-Wave JS and
  ZHA handlers, plus a public `entry_id` input with `entry_not_found`, and
  `entry_id` echoed on the radio rows (HAMCP-677 (e), (f)). They are
  unit-tested; their live proof is planned with the ha-mcp uninstall in
  2.19 (D39).
- **Delegated system health** (#737, HAMCP-333) keeps
  `{"error": "section_unavailable"}` for an unavailable section and adds a
  closed `error_class`.
- #748 runs the Thread read on the real-Core lane at Core 2026.12.2.
  #757 adds the radio handlers' import closure to the Core drift inventory
  (manifest 535 to 603 paths). #742 removes the retired `ha_get_integration`
  row from the provider matrix; the gateway already neither registered nor
  dispatched it.

### Global integrity read (HAMCP-748, 749, 580, 619)

- `configuration_integrity_analysis` (#739) gains `counts_only` (totals and
  coverage, no findings, no cursor) and, with it, `group_by`
  (`target_entity` or `source_object`, at most 100 groups). Compact rows
  omit keys equal to the declared `compact_row_defaults`.
- The native YAML reader (#738) reads `scripts.yaml`, included files and
  labeled top-level keys as Core 2026.12.2 loads each domain.
- The dependency index (#749) builds UI template helpers from their stored
  config-entry options, through the existing read-only options reader.
- Device, area, floor and label targets are indexed as consumers (#743).
  An entity dependency cursor is refused as `invalid_cursor` when the
  target membership changed.

### Runtime evidence (HAMCP-750, 751)

- `set_automation_trace_watch` (#740) gains `path_filter` (1 to 4 step
  paths), `filter_failures` and a `clear` action that deletes that watch's
  own held snapshots older than a cutoff, each deleted id in the audit row
  (D50). Watches catch up after a Core authority retirement (#747), and the
  gateway audit names the three new arguments.
- `get_logbook` (#735) re-reads an oversized window as sub-windows and
  gains `name_only` lines. `get_incident_logs` (#736) reads up to 7 days for
  every source.

### Load stalls on large stores (HAMCP-738, 705, 760, 742, 752, 753, 754)

- **Plan store (#745).** `list_change_plans` and the stuck-records page
  (`GET /records`) no longer rebuild a stale projection index on the event
  loop. The list page is built in short slices; a row whose record moved
  while the page was built is dropped and counted in `moved_candidates`,
  and the page says `partial: true`. `GET /records` stays write-free and
  says "rebuilding" instead of scanning in the call.
- **Task store (#754).** `list_execution_tasks` pages from the task
  navigation index, and new-task ownership is checked from the index.
- **Apply during recovery (#760, HAMCP-742).** An apply inside an open Core
  restart window is refused at entry, retryably, before any task, child,
  manifest or lock store changes. A retained pre-intent task met by a
  recovery sweep in a window waits instead of being terminalized.
- **Prompt readback (#760, HAMCP-752).** For 10 minutes after its dispatch
  intent, a pending observation-only child (a backup or lifecycle readback)
  is read again when its lock lease expires (about every 120 s), instead of
  on the doubling backoff.
- **Compact health (#759, HAMCP-753).** `get_server_health` accepts
  `detail="compact"`; the default reply is byte-identical to beta.22's.
- **Impact analysis (#759, HAMCP-754).** `change_impact_analysis`
  sanitizes only the entity registry entries it uses.
- #733, #734 and #751 replace wall-clock test bounds with counts or thread
  probes, and add the Evidence-only loop-block probe.

### Security fixes (HAMCP-728, 727, 726, 768)

- **Provider reasons (#746, HAMCP-728 and 727).** Core's bounded provider
  reason is screened before whitespace is collapsed, so a known secret that
  holds whitespace or is wrapped across lines is no longer published in
  pieces, and the cut never ends inside a redaction marker. Where a safe
  cut is not possible the whole reason is withheld (see Known limitations).
  Reviewed by Codex in three rounds (D67b granted the third).
- **One known-secret set (#756, HAMCP-726).** The access secret, the Core
  token and the upstream endpoint's credential parts now reach every
  redaction and screening primitive, including the audit sink, structured
  log events and dependency analysis. Endpoint query key names are no
  longer treated as secrets (D68b).
- **Health verdict cache (#761, HAMCP-768).** The HAMCP-171 health verdict
  cache is keyed to a captured validation context (secret paths and the
  known-secret set). A plan is re-scanned before any lifecycle save, and a
  result whose context moved is refused as the existing
  `CHANGE_PLAN_STORAGE_ERROR` with reason `health_snapshot_superseded`.

### CI machinery (HAMCP-755, 324; #758)

The scheduled Core-evidence run retries a refused release once per new
reviewed binding. The publish run summary prints `verified_digest` only
when image verification succeeded. 2026.12.2 was refused once (run
48701409054, 2026-12-11) before its binding commit; after #758 reaches
`main`, the next scheduled run retries it if it is still the newest
unpublished stable release.

## Owner decisions in this build

Josh's words are quoted exactly, as recorded in the decision record
(`release-2170-named-oks`, kept outside this repository). The meaning after
each quote is the record's reading of the question it answered. Architect
rulings are not Josh's words.
- D38, "Yes, I guess. We gotta get off ha-mcp,  but we're not progressing
  any of the auditblockers": the 2.18/2.19 split, accepted reluctantly.
- D39, "Yes": the re-cut, with radio and Thread health back in 2.18.
- D40, "Agreed": merge trains are the 2.18 default; security-critical and
  CI-machinery pull requests land alone.
- D41, "Later": the add-on Log tab cleanup is not in 2.18.
- D42, "Yes": the safety-verdict cache and its named files (the cache
  itself moved to 2.19, HAMCP-767).
- D43, "Yes": HAMCP-545 targets 2.19.
- D44, "Yes": HAMCP-727 is fixed with HAMCP-728.
- D45, "Yes": 2.18.0 ships as 2.4.2-beta.23, version lines only.
- D46, "Yes": per-unit named OKs as each design note lands.
- D47, "Sure": the builder layout.
- D48, "Yes": the 2.18 plan as written.
- D49, "J-C1 yes", and D50, "J-c2 Approved": Builder C's files and the
  trace-watch `clear` action.
- D51, "2. Yes", and D66b, "Yes": the radio files, also for HAMCP-677.
- D52, "3. Yes": the HAMCP-171 health cache hardening.
- D53, "Yes"; D54, "2. Yes"; D57, "Yes"; D58b, "Yes"; D64b, "2. Yes":
  Builder B's integrity files, the options reader purpose, one
  `application.py` line and the target-consumer files.
- D55, "B": a third Codex design round for D1b.
- D56, "Yes": `tools/governance.py` and `approval_web.py` for D1a.
- D59b, "A": `get_server_health` keeps full as the default.
- D60b, "Yes": two small `routing.py` edits (C1b audit fields; A2 cursor).
- D61b, "Yes": HAMCP-735 in 2.18.
- D62b, "Yes"; D63b, "Yes"; D67b, "Yes"; D68b, "Yes": Builder E's files and
  the third Codex round on #746.
- D65b, "Yes": the task-store files for D2.
- D69b, "I guess. Is this a planning error?": HAMCP-705 parts (1) and (2)
  move to 2.19, disclosed here.
- D70b, "Yes": a standing Cursor plan-coverage check, from 2.19.
- D71b, "Jd3 yes", and D79b, "Jdb3 yes": the D3 files and the pre-intent
  recovery branch.
- D72b, "2.19.0": HAMCP-789 targets 2.19.0, disclosed here.
- D73b, "2.19": the HAMCP-792 conflict-visibility half targets 2.19,
  disclosed here.
- D74b, "Yes"; D75b, "Yes"; D76b, "Go ahead": the D4 and CI files, and
  their move to Builders C and A.
- D77b, "Yes", and D78b, "Yes": Builder E continues D1h, with one
  `errors.py` line.
- D80b, "1. Fix it", then D81b, "Shit it without" (read in the record as
  "Ship it without"): D1h ships without the records-page fix, with the
  disclosure below.
- D82b, "Yes": the H3 audit record moves to 2.19.0.
- D83b, "Yes": 2.18.0 (Engineering 2.4.2-beta.23) is accepted as
  installed, with notes (HAMCP-801, HAMCP-802 and HAMCP-803 below;
  HAMCP-803 later closed: not a defect).
- D84b, "A": there is no 2.18.1. HAMCP-801 and HAMCP-802 target 2.19.0 as
  an early 2.19 unit, with the workaround below until then.

## Known limitations

Found after release (installed acceptance, D83b; target 2.19.0, D84b):
- **Dashboards on an index rebuild (HAMCP-801).** A dependency index
  rebuild (generation 2, built at 06:11:40 CST in 41.9 s) read 0 of 7
  dashboards, with a read timeout on each and the scan budget exhausted;
  generation 1, used by a read at 06:10:58, had read 6 of 7. Integrity
  and impact results that depend on dashboards can then miss dashboard
  consumers until the next refresh. The rebuild was the background
  refresh after the index's 600 s soft TTL, and it ran while other heavy
  calls were in flight. A later build, in a later `counts_only` call,
  read 6 of 7 in 1.47 s, and the timeouts were confined to generation 2.
  The root cause is not yet confirmed.
- Workaround until 2.19: if an integrity or impact result says
  'Dashboards read: 0 of 7' (dashboard_read_timeout), wait about 10
  minutes and run it again before trusting dashboard coverage.
- **Stale script warning (HAMCP-802).** An integrity reply can carry both
  the old HAMCP-264 warning that `scripts.yaml` and other included files
  are not followed and the current warning that they are. The current one
  is correct.
- The 6-of-7 dashboard count is expected: the auto-generated default
  dashboard has no saved configuration, so there is nothing to read.
  Partial dashboard coverage comes from unsupported components (495 on
  the house) and dynamic values (HAMCP-803, closed: not a defect).

Known at release:
- **Provider reasons and the shared sanitizer (HAMCP-779, High, target
  2.19.0; pre-existing).** `sanitize_untrusted_data` replaces exact known
  secrets before its credential rules run, so a neighbouring cookie or
  password value can be missed, and overlapping known secrets replaced in
  order can leave fragments. #746 fixes the provider-reason path only. #756
  removes one trigger (endpoint query key names on the secret list).
- **Wrapped secrets in other screens (HAMCP-761, target 2.19.0).** A known
  secret wrapped across lines by the upstream is caught on the provider
  reason path (#746) but can be missed by exact matching in other screens
  (warnings, log windows). On the template and condition refusal path its
  class is not named, and a withheld reason carries no redaction notice
  (R746-03).
- **Withheld reasons (#746, fail closed).** A reason is replaced by one
  marker when a safe cut is not possible: a split present secret, a secret
  containing another, a cut that would drop every marker, or a long text
  holding a secret. The refusal keeps its code and class, not its text.
- **`list_change_plans` timing.** On the house, about 2 s per page, with
  pages cut at the 2 s budget (installed acceptance, step 5). The earlier
  figures here, about 1 s per page and about 45 s for a full walk of 450
  plans, were measured on the test fixture. The cache that would shorten
  it is HAMCP-767 (2.19). After a restart, the first walk takes about 55 s
  while the index rebuilds. If a page reports `moved_candidates` greater than 0, call that
  page again and replace it, or de-duplicate by `plan_id`. A walk-level
  completeness signal is HAMCP-791 (target 2.19.0).
- **Creating a plan (HAMCP-767, target 2.19.0; pre-existing).** Creating
  a plan holds the event loop for about 6 s on a 450-plan house with 70
  active plans: plan creation loads and re-checks every active plan to
  supersede it. Unchanged from beta.22. The safety-verdict cache that
  removes this is HAMCP-767 (2.19). The house probe on the final head
  (report 6b07d7aa) measured 5877 ms, 71 plan reads and 0 index rebuilds;
  it is a pinned, report-only path (architect ruling, 2026-12-15). On the
  house the create took 0.36 s (installed acceptance, step 10); the about
  6 s is the 450-plan fixture.
- **Records page after the first acknowledgement (D81b).** After the first
  acknowledgement on an install, the stuck-records page says "Index stale;
  the next plan list rebuilds it" until the next `list_change_plans`.
  `GET /records` stays write-free.
- **Core-authority retirements are not in the audit log** (HAMCP-798,
  target 2.19.0, D82b).
- **Governance record projections (HAMCP-788, target 2.19.0, D69b).** A
  `succeeded_verified` task can still show a `legacy_projection` of
  `not_started` or `approved`, and an applied plan's inspect record ends at
  approval.
- **Long backups (HAMCP-789, target 2.19.0, D72b; pre-existing).** An F3
  child whose 128-event record fills (a backup past about 2.3 h, inside the
  24 h deadline) is never settled or sent to manual review.
- **Readback in a restart window (HAMCP-797, target 2.19.0;
  pre-existing at 4d3c6a79).** An apply stopped after its dispatch intent
  and recovered during a Core restart window settles as
  `manual_review_required` with no read. Both outcomes fail safe; nothing
  is sent again.
- **Restart window race (742-b, architect ruling (B)).** A window that
  opens after an apply's entry check but before preflight ends the task as
  in beta.22. Create a fresh plan after recovery.
- **Task file edited on disk (HAMCP-792, target 2.19.0, D73b).** An
  in-place rewrite of a task file can hide a nonterminal task from the
  duplicate-apply conflict check while the index says terminal.
- **`secret_paths` key collision (HAMCP-790, target 2.19.0;
  pre-existing since HAMCP-288).** `redact_tree` collapses two distinct
  mapping keys that redact to the same text.
- **Startup.** Ready in about 25 s on a house-sized store; health may say
  initializing for about 30 s more under load. On the final head, on a
  quiet host with a 450-plan store, two opens each measured 21.75 and
  21.98 s, against 21.96 and 21.75 s for beta.22, all of it before the
  listener starts. The startup recovery sweep measured 4.08 and 4.16 s
  against its 5.0 s budget (beta.22: 4.10 and 3.99 s), with the budget not
  hit (HAMCP-793, target 2.19.0).
- **Impact analysis differences (#759, HAMCP-754).** Reference-marker
  numbers can differ when a non-target registry entry held a secret, and
  `items_examined` counts a well-formed id that holds a known secret.
- **Scene labeled keys (HAMCP-765, target 2.19.0).** `scene <label>:` keys
  are not read by the integrity and dependency YAML readers.
- **`get_system_health` policy text (HAMCP-800, target 2.19.0, R764-01).**
  The policy scope for `get_system_health` names only the Thread reads.
  With `include_radios=true` the tool also sends the Matter, Z-Wave and
  Zigbee (ZHA) reads that its capability entry lists. The text is
  descriptive, not the allowlist; `include_radios` defaults to false and
  the tool makes no writes.

## Evidence

The release Evidence is a local full suite on the final release head,
without reusing a CI run (`-Tier Evidence -Parallel 4`, no `-ReuseCiRun`;
architect rule, 2026-12-14): the release CI machinery differs from `main`
by design, and the loop-block probe gate runs only there. Release CI runs
the full tier on the same head. The acceptance, section 1, binds each item
pull request's merge commit and review record. On the final head
(61b8f13f):
- integration review: Cursor READY_WITH_FOLLOW_UP, round 1, over
  6e7f7acf..ae3a38d8, with no runtime defect. Its one Low finding (R764-01,
  policy text) is HAMCP-800 (2.19.0), with a Known limitations line (#763,
  documentation only, architect-checked: a self-family check);
- Evidence tier: passed, 11 shards, 20,556 tests run and 22 skipped
  (validation.json sha256 prefix 5db792eb). It includes the house probe
  (loop-block report 6b07d7aa): every bounded path within its bound; pinned
  paths are report-only (see Known limitations);
- release pull request CI 49709990997: 21 of 21 jobs; Policy locks runs
  49710583836, 49721593368 and 49724437639 succeeded;
- full-tier `ci.yml` dispatch 49711516700: 22 of 22 jobs, including the
  Real HA lanes on Core 2026.12.2 (current) and 2026.12.1 (rollback);
- Core evidence 49709991096 succeeded;
- readiness sweep: 3 of 3 (support window, contract matrix and Core
  evidence ready).

Publication: publish run 49725460019 attempt 1 (32 of 32 jobs), tag
`v2.4.2-beta.23` on 45958a39, watchdog runs 49725460014 and
49729545560 succeeded (acceptance, section 3).

Installed acceptance: the Home Assistant admin session observed it
installed on Core 2026.12.2, and Josh accepted it as installed with notes
(D83b, 2026-12-16). Radio and Thread health, the logbook, trace watch,
impact analysis (1.15 s, 16.9 s before), the audit log, plan creation
and a governed backup (verified 47 s after Home Assistant finished, about
4 min before) passed; the integrity read was partial (HAMCP-801 and HAMCP-802);
the plan and task lists were sampled (acceptance, section 4).

## Tool catalog

118 tools: 115 registered by Engineering (90 native and 25 canonical) and 3
delegated reads, with ha-mcp 9.2.0, the same as beta.22. The 118 comes from
`scripts/codex-context.py` (`expected_connector_total`) at the merge commit
45958a39. No tool is added, removed or renamed; new behavior is opt-in on
existing tools (see Before you upgrade). The installed tool count is not
stated in the installed acceptance report.

## Deploy

Josh deployed it on 2026-12-16; its startup reconcile ran at 05:38:27 CST
(Home Assistant admin session's report). See the acceptance, section 4.

## Rollback

There is no in-place rollback. Recovery is restoring the pre-deploy full
Home Assistant backup, or the VM snapshot, both taken before the deploy.
That returns Engineering 2.4.2-beta.22 with ha-mcp 9.2.0.

- **Target.** Tag `v2.4.2-beta.22`, commit
  01da738d127561222e3d710e6950260cdf24181c, image
  `ghcr.io/jeter-1/hass-mcp-engineering-beta` digest
  `sha256:09be10ec08e7da90794bee97c281a0f6869f28b991760e500db9d8d853e8836c`
  (2.4.2-beta.22 acceptance, section 3).
- **Restoring removes** the stored plans and the audit log written under
  `/data` since the backup. Export `get_audit_log` (with `export=true`)
  before any restore.
- **In-place downgrade** to 2.4.2-beta.22 is not supported. CI runs no
  in-place rollback lane.
- **Persisted formats** (from the integration review of #764, accepted by
  the architect):
  - the plan projection index, the plan navigation index and the task
    index are process memory only, rebuilt from existing files.
    `governance/models.py` and `task_models.py` are unchanged, and
    `task_schema_version` stays 1;
  - the acknowledgement ledger path and format are unchanged
    (`{plan root}/hamcp253-record-acknowledgement-v1/acknowledgements.json`),
    and beta.22's plan scan skips that directory;
  - one new format, `trace-watch-sidecar-v3`, is written only for a watch
    with a `path_filter`. beta.22 treats it as damage, resets the sidecar
    and keeps the v1 index and snapshots. Without a filter the bytes match
    beta.22 (`tests.test_hamcp750_beta22_downgrade`).

  Not run: a beta.22 process booted over beta.23 data.
- **Safety.** Restoring the backup or snapshot returns Engineering, its
  storage and Home Assistant together to the backed-up state. It also
  reverts every Home Assistant change made since it was taken. Whether to
  restore, and which, is Josh's decision.
