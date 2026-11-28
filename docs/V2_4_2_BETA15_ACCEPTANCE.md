# Engineering 2.4.2-beta.15 acceptance

**Status: items landed; not yet released.** This contract covers the 2.11.0
build, released as 2.4.2-beta.15. It follows 2.4.2-beta.14 (the 2.10.0 build,
HAMCP-500, #522). Every item pull request into the `release/2.11.0`
integration branch has merged; the items, the installed checks and the
rollback are stated below (HAMCP-532). The final release pull request
completes every section still marked **pending** before it is offered for
review.

See also the release notes:
[`V2_4_2_BETA15_RELEASE_NOTES.md`](V2_4_2_BETA15_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.15`, following 2.4.2-beta.14. Josh approved
the 2.11.0 plan on 2026-11-25, including this version, and the kickoff on
2026-11-27; the value is authorized on the 2.11.0 release path only.
"2.11.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.14 (#522),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.15 is materialized once on `release/2.11.0`, created from `main`
at 54627e35, and item pull requests carry no version change of their own.

The release is materialized in all three version authorities, with no staged
declaration left. Nothing is published or deployed.

**Merge provenance.** HAMCP-521 changed the merge provenance check on
`main` (#525), and `release/2.11.0` merged `main` in #540 (a97b6680).

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item was reviewed in its own pull request into `release/2.11.0`. Every
item below has landed; the State column names its merge and its tests. The
final release pull request binds their evidence.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-526 | Version declaration | landed, #524 (ea2dc63b) |
| HAMCP-510 | Fixed gateway readers without a parent request | landed, #527 (9acc79f5); `tests/test_hamcp510_reader_parent.py` |
| HAMCP-495 | Batch lifecycle reasons | landed, #530 (8bd5d9f1) and #531 (666b7753); `tests/test_hamcp495_batch_lifecycle_reason.py` |
| HAMCP-471 | JSON exponent overflow refused as non-finite | landed, #528 (f2275ab1); `tests/test_hamcp471_json_exponent_overflow.py` |
| HAMCP-321 | Reliability condition-stop step | landed, #529 (a914e846); `tests/test_hamcp321_condition_stop_step.py` |
| HAMCP-346 | Governed edits for more helper types: design only | landed, #526 (551ab25e); `docs/HAMCP_346_HELPER_EDITS_DESIGN.md` |
| HAMCP-512 | `ha_eval_template` completeness | landed, #533 (81cce6b7); `tests/test_hamcp319_parity_config.py` |
| HAMCP-431, HAMCP-524, HAMCP-389 | Trace watch connection, skips and eviction | landed, #535 (53b5b88e); `tests/test_hamcp431_trace_watch_session.py` |
| HAMCP-518 | `get_audit_log` summary | landed, #534 (bf818976); `tests/test_hamcp518_audit_log_summary.py` |
| HAMCP-514 | Provider named in Core-unavailable refusals | landed, #536 (d8bfa3bd); `tests/test_hamcp514_core_unavailable_provider.py` |
| HAMCP-521 | Merge provenance | landed on `main` (#525), merged in #540 (a97b6680) |
| HAMCP-515 | Collision reporting | landed, #538 (c3a9506e); `tests/test_hamcp515_collision_indicators.py` |
| HAMCP-531 | Governed undo for storage helpers | landed, #539 (bfdc77e9); `tests/test_hamcp531_helper_undo_id.py` |
| HAMCP-425, HAMCP-432, HAMCP-492, HAMCP-359 | List paging, bare-object lists, compact page budget, reconciliation audit bound | landed, #537 (c3f48124); `tests/test_hamcp425_list_cursor.py`, `tests/test_hamcp432_bare_list_page.py`, `tests/test_hamcp492_compact_page_budget.py`, `tests/test_hamcp255_reconciliation_audit.py` |
| HAMCP-522, HAMCP-523, HAMCP-525, HAMCP-520 | Native search follow-ups | landed, #532 (539d84ed); the native search tests `tests/test_hamcp481_*` and `tests/test_hamcp501_*` |
| HAMCP-378, HAMCP-394, HAMCP-429 | Created-object rollback plan form, script-only evidence gaps, dependency cap | landed, #541 (53c3dbba); `tests/test_hamcp378_rollback_downgrade.py`, `tests/test_hamcp394_provable_dependency_gaps.py`, the seq13 lane in `tests/test_alarmo_interval_observer.py` |
| HAMCP-511, HAMCP-527, HAMCP-513, HAMCP-517 | Native history slices, read slots, refusal naming and request count | landed, #542 (6405d125); `tests/test_hamcp511_native_history_slices.py`, `tests/hamcp511_parity.py`, `tests/fixtures/hamcp511/history_slices_parity_goldens.json` |
| HAMCP-447 | Native search dashboards and flow-helper ids | landed, #544 (d53a7ca5); `tests/test_hamcp447_native_dashboard_search.py` |
| HAMCP-519 | Input helper stored settings read | landed, #545 (ede9f884); `tests/test_hamcp519_helper_settings.py` |
| HAMCP-542 | Plan effect data withholds credentials | landed, #546 (7d440d17); `tests/test_hamcp209_fast_dependency_index.py`, `tests/test_hamcp285_group_membership_hold.py` |
| HAMCP-477 | Dashboard-write sensitive-data guard | landed, #543 (e98945ef); `tests/test_hamcp477_dashboard_write_guard.py` |
| HAMCP-273, HAMCP-291 | Exact refusals for dashboards too large to read or read back | landed, #547 (2609810b); `tests/test_hamcp291_dashboard_read_failure_mapping.py` |

Not in this release, as in the release notes: planned for 2.12.0,
HAMCP-444, 346 (increment 1), 446, 546, 547, 548, 528, the history
oversize-path redaction of 539, 533, 535 and 543; planned for 2.13.0,
HAMCP-445, 530, 537 and 541, with 544, 529, 538 and 540 held for 2.13.0;
not yet scheduled, HAMCP-534, 536 and 545; deferred, HAMCP-516. HAMCP-486
was withdrawn and closed. HAMCP-296 has no change here; the trace watch
lifecycle shipped in 2.6.0 (#401).

## 1. Source and offline acceptance

**Pending.** The final release pull request binds, for each landed item:
- its owner decision and scope;
- its item pull request, reviewed head and review record;
- its required offline evidence, success and refusal paths, and negative
  reachability tests;
- a security section for each provider, write, workflow, public-schema or
  persistence change.

It also binds:
- `2.4.2-beta.15` materialized, with exact document resolution;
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
   - `2.4.2-beta.15`;
   - the merged release SHA as build SHA;
   - `dirty: false`;
   - `upstream_version` `9.2.0` and `core_version` `2026.11.3`.
2. **Item checks.** Reads only, in one Engineering process, since signed
   cursors, read slots and the trace-watch counters are per process:
   - **HAMCP-515.** The `ha_get_blueprint` capability row has
     `collision: false`, and the gateway reports `collision_count: 0` and
     `collision_mappings: []`.
   - **HAMCP-425.** One list (for example `list_entity_registry`) is
     followed to its end: each page has `has_more`, `next_cursor` and
     `page_limit_reason`; the pages' `returned` values add up to `total`;
     no id repeats; the rows are in `entity_id` order. A cursor sent with a
     different filter is refused with `INVALID_CURSOR`, reason
     `query_mismatch`.
   - **HAMCP-492.** Every compact `configuration_integrity_analysis` page
     is at most 24000 characters and reports `clamp_reason`
     `compact_page_budget` where it was cut.
   - **HAMCP-511.** A `get_history_slices` read reports
     `provider.upstream_tool` `core_history_period` and `data_providers`
     `["direct_ha_api"]`.
   - **HAMCP-519.** `get_helper_settings` reports
     `coverage: storage_collections_only`, and an input_text initial value
     shows only its presence and length.
   - **HAMCP-431, 524, 389.** Trace watch rows carry `skipped_polls` and the
     related fields, and `get_server_health` reports `trace_watches.session`.
   - **HAMCP-518.** `get_audit_log` with `summary=true` returns one
     `_summary` line whose event counts add up to `records`, with no
     `_page` trailer. `summary=true` with a cursor, and `summary="yes"`, are
     each refused as a tool error (`isError` true, "Request validation
     failed.") with `validation_failure`.
   - **HAMCP-512.** A successful `ha_eval_template` render reports
     `metadata.completeness: complete`, `data.unavailable_fields`
     `["evaluation_time", "request_id"]`, and the warning that discloses
     them.
   - **HAMCP-447.** A dashboard search returns records of `url_path`,
     `title`, `score`, `match_in_config` and `match_in_references`, with no
     body, and reports `yaml_dashboards_skipped` when there is a YAML
     dashboard.
   - **HAMCP-522, 523.** The area modes list only entities that have a
     state, and `metadata.warning_codes` follows the order of
     `data.warnings`.
   - **HAMCP-273, 291.** Every storage dashboard reads with
     `get_dashboard_config`; the sizes are recorded, not gated.
   - **HAMCP-542.** The audit log holds one
     `governance_effect_record_upgrade` record (counts only) with
     `records_failed` 0, and readiness reports `execution_ready` true.

   Not checked live; the offline tests cover them: HAMCP-514 (the provider
   in a Core-unavailable refusal), HAMCP-389 churn, HAMCP-431 close
   reasons, HAMCP-510, HAMCP-471, HAMCP-531, HAMCP-378, 394 and 429,
   HAMCP-477, the HAMCP-273 and 291 plan refusals, cursor expiry,
   HAMCP-432, HAMCP-359, HAMCP-525, HAMCP-520 and HAMCP-521.

   There are no lifecycle steps.
3. **Tool catalog.** A fresh `tools/list` lists 115 tools: 89 Engineering
   (64 native and 25 canonical) and 26 delegated reads, including
   `get_helper_settings`.

PASS needs every check. If a step fails, record the response in the release
task. Whether to roll back is Josh's decision.

## Rollback

Rollback is restore-first. The target is 2.4.2-beta.14 (tag
`v2.4.2-beta.14`, commit 54627e35dcfd8e972d468aec8745fd918db53ad3, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-54627e35dcfd8e972d468aec8745fd918db53ad3`),
with ha-mcp 9.2.0, reached only by restoring the full Home Assistant backup
or the VM snapshot taken before the deploy. An in-place downgrade is not
supported. Restoring removes the stored plans and the audit log written
since the backup, so export `get_audit_log` first. The helper plans the first
start removes (HAMCP-542) come back only from that backup. See the release
notes' Rollback section for the persisted-format details. Whether to
restore, and which, is Josh's decision.
