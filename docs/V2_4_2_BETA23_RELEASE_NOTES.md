# Engineering 2.4.2-beta.23 release notes

**Status: in progress.** Engineering 2.4.2-beta.23 is the 2.18.0 build. It
builds on 2.4.2-beta.22 (the 2.17.1 hotfix, HAMCP-744, #729). Its content
lands through item pull requests into the `release/2.18.0` integration
branch, created from `main` at 6e7f7acf. The final release pull request
completes these notes with its Evidence, catalog, deploy and rollback.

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
alone (D40, D75b). Nothing is published or deployed. The repository
tracker for these notes is HAMCP-799.

As in beta.22, ha-mcp 9.2.0 stays installed. ha-mcp 9.4.0 and the
`ha_mcp_tools` component stay held.

## Before you upgrade

- **No tool is added, removed or renamed by an item pull request.** New
  behavior is opt-in on existing tools (`get_system_health`
  `include_radios`, `get_server_health` `detail="compact"`,
  `configuration_integrity_analysis` `counts_only` and `group_by`,
  `get_logbook` `name_only`, `set_automation_trace_watch` `path_filter` and
  the `clear` action). The final release pull request states the
  CI-observed catalog (see Tool catalog).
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
| HAMCP-799 | These release notes, the acceptance and the release pull request | this pull request (pending) |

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

## Known limitations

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
- **`list_change_plans` timing.** About 1 s per page and about 45 s for a
  full walk of 450 plans (the cache that would shorten it is HAMCP-767,
  2.19). After a restart, the first walk takes about 55 s while the index
  rebuilds. If a page reports `moved_candidates` greater than 0, call that
  page again and replace it, or de-duplicate by `plan_id`. A walk-level
  completeness signal is HAMCP-791 (target 2.19.0).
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
- **Startup.** Ready in about 25 s on a house-sized store (the release-tip
  comparison measured 22.26 s, against 22.45 s for beta.22); health may
  say initializing for about 30 s more under load. The startup recovery
  sweep measured about 4.2 s against its 5.0 s budget on a 450-plan store
  (HAMCP-793, target 2.19.0).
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

**Pending.** The release Evidence is a local full suite on the final
release head, without reusing a CI run (`-Tier Evidence -Parallel 4`, no
`-ReuseCiRun`; architect rule, 2026-12-14): the release CI machinery
differs from `main` by design, and the loop-block probe gate runs only
there. Release CI runs the full tier on the same head.

## Tool catalog

**Pending.** The final release pull request states the CI-observed catalog.

## Deploy

**Pending.** See the acceptance contract.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe over the store files beta.23 writes.
