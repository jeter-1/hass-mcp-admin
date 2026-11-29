# Engineering 2.4.2-beta.16 acceptance

**Status: all items landed; not yet released.** This contract
covers the 2.12.0 build, released as 2.4.2-beta.16. It follows
2.4.2-beta.15 (the 2.11.0 build, HAMCP-526, #549). Its content landed
through item pull requests into the `release/2.12.0` integration branch. The
final release pull request completes every section marked **pending** before
it is offered for review.

See also the release notes:
[`V2_4_2_BETA16_RELEASE_NOTES.md`](V2_4_2_BETA16_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.16`, following 2.4.2-beta.15. Josh approved
the 2.12.0 decision sheet on 2026-11-28 and opening 2.12.0 at this version
the same day; the value is authorized on the 2.12.0 release path only.
"2.12.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.15 (#549),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.16 is materialized once on `release/2.12.0`, created from `main`
at eaa79b1d, and item pull requests carry no version change of their own
(#552).

The release is materialized in all three version authorities, with no staged
declaration left. Nothing is published or deployed. `release/2.12.0` merges
`main` at ca0f8bdc in #568 (merged at cb67bcf0), which brings #551 (the
2.4.2-beta.15 installed acceptance and catalog corrections).

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item was reviewed in its own pull request into `release/2.12.0`. The
State column names each item's merge and its tests. The final release pull
request binds their evidence.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-549 | Version declaration | landed, #552 (a8768b28) |
| HAMCP-543 | Helper settings page reasons follow their rows | landed, #553 (4551a23d); `tests/test_hamcp519_helper_settings.py` |
| HAMCP-539 | History oversize branch redaction | landed, #554 (0842963b); `tests/test_hamcp411_truthfulness.py` |
| HAMCP-346 | Governed edits for six more helper types, increment 1 (dormant until signed) | landed, #555 (3f6e8e04); `tests/test_hamcp346_storage_helper_edits.py`, `tests/hamcp346_descriptor_changes.py`, `docs/evidence/hamcp346/` |
| HAMCP-551 | Timer and counter stored settings read | landed, #556 (675d929b); `tests/test_hamcp519_helper_settings.py` |
| HAMCP-446 | Trace summary view | landed, #557 (20d67440); `tests/test_hamcp446_trace_path_summary.py`, `tests/support/hamcp446_full_view.py`, `tests/fixtures/hamcp446/full_view_goldens.json` |
| HAMCP-547 | `get_statistics` | landed, #558 (d6587b37); `tests/test_hamcp547_statistics_read.py`, `tests/test_hamcp547_statistics_replay.py`, `tests/fixtures/hamcp547/` |
| HAMCP-444 | Dashboard analysis rule profile | landed, #559 (c277914b); `tests/test_hamcp444_dashboard_rule_profile.py` |
| HAMCP-535 | `get_audit_log` structured refusals | landed, #560 (77d86c35); `tests/test_hamcp535_audit_log_refusals.py` |
| HAMCP-548 | Dashboard ceiling of 55,000 bytes with named plan-store bounds | landed, #561 (7a38a05b); `tests/test_hamcp548_dashboard_ceiling.py` |
| HAMCP-562 | Test-only: HAMCP-209 check masks | landed, #562 (8810782e); `tests/test_hamcp209_fast_dependency_index.py` |
| HAMCP-547 | `get_state_runs` | landed, #563 (5348a80c); `tests/test_hamcp547_state_runs.py`, `tests/history_slices_sim.py` |
| HAMCP-546 | Trace watch lifetime, eviction order and notice | landed, #564 (4788a0cc); `tests/test_hamcp546_trace_watch_survival.py`, `tests/hamcp546_descriptor_changes.py` |
| HAMCP-528 | Paging for five more list tools; cursor-free audit records | landed, #565 (b9175ac6); `tests/test_hamcp528_list_cursor.py`, `tests/test_hamcp528_plan_list_cursor.py`, `tests/test_hamcp528_dashboard_cursor.py`, `tests/test_hamcp528_backup_inventory_cursor.py` |
| HAMCP-563 | Undo plans bound to the verified fingerprint | landed, #566 (c67d69f5); `tests/test_hamcp563_undo_fingerprint_binding.py` |
| HAMCP-546 | Condition-blocked watch capture | landed, #567 (d06e5379); `tests/test_hamcp546_condition_blocked.py`, `tests/fixtures/hamcp546_v2_11_0_trace_store/` |
| HAMCP-549 | Merge of `main` (#551) and the TOOL_AUDIT catalog counts (IR-2120-001) | landed, #568 (cb67bcf0); `tests/test_tool_audit_catalog_counts.py` |
| HAMCP-552 | Signing-readiness lane for the new helper profile | landed, #569 (c777db54); `tests/test_core_created_object_local.py`, `tests/test_core_lane_host.py`, `tests/test_core_lane_proof.py`, `tests/test_core_evidence_lane_group.py`, `tests/test_core_release_evidence.py`, `tests/test_core_lane_read_list.py`, `tests/test_hamcp364_lane_raw_clients.py`, `tests/test_hamcp364_lane_redirects.py` |

Not in this release, as in the release notes: the owner's signing of the
new helper profile, which is Josh's own action; HAMCP-554, a 2.13 design;
and, planned for 2.13.0, HAMCP-565, 568 and 540.

### HAMCP-552: signing-readiness lane

HAMCP-552 changes lane scripts, CI mappings and tests only, with no runtime
change. Its two local lane receipts (Core 2026.11.0 and 2026.11.3, both
PASS on c74009cc) are recorded in #569 and are not committed. CI reports the
new group as WITHHELD until the profile is signed. Signing is two manual
`extend-capabilities` rounds, one per Core entry, each against its receipt,
and is Josh's own action [JOSH]; it is not part of this contract. There is no section 4 check of the lane;
the HAMCP-346 dormancy step in section 4 shows the pre-signing refusal.

## 1. Source and offline acceptance

**Pending.** The final release pull request binds, for each landed item:
- its owner decision and scope;
- its item pull request, reviewed head and review record;
- its required offline evidence, success and refusal paths, and negative
  reachability tests;
- a security section for each provider, write, workflow, public-schema or
  persistence change.

It also binds:
- `2.4.2-beta.16` materialized, with exact document resolution;
- the integration review of the release branch;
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
   - `2.4.2-beta.16`;
   - the merged release SHA as build SHA;
   - `build_dirty: false`;
   - `home_assistant.version` and
     `home_assistant_core_authority.observed_core_version` `2026.11.3`, with
     `identity_agreement` true, and `upstream_server_version` `9.2.0` from
     the read gateway and `upstream_dashboard`.
2. **Item checks.** Reads only, in one Engineering process, since signed
   cursors, read slots and the trace-watch counters are per process:
   - **HAMCP-547, statistics.** A `get_statistics` read of one statistic id
     over a short window reports per-series `types`, a `bounds` object
     (`planned_rows`, `row_ceiling`, `core_commands`), `provider`
     `engineering` and `fallback` `none`.
   - **HAMCP-547, state runs (live parity, Q6 a).** On one real entity, over
     a history window longer than 7 days so that at least one slice seam
     falls inside it, `get_state_runs` with `source` `history` and one state
     reports a `matched_seconds` and a `run_count` that agree with the
     durations worked out from `get_history_slices` rows for the same
     entity, window and state. The probe includes a seam: a run that crosses
     a slice boundary is counted once, as one run. A partial reply names its
     `partial_reasons`. Any difference is recorded with both replies.
   - **HAMCP-446.** `get_automation_trace` on one stored run, with no
     `view`, returns the summary (trigger, branches and one row per step, no
     variable values, service data or configuration); the same run with
     `view="full"` returns the full body.
   - **HAMCP-546, lifetime and notice.** `set_automation_trace_watch` with
     `action` `list` reports `limits.default_duration_hours` 168, and each
     watch row reports `warning_window_hours`, `ring_size` and
     `ring_size_source`; `get_server_health` reports
     `trace_watches.watch_notice`.
   - **HAMCP-528.** One of the five new paged lists (for example
     `list_dashboards`) is followed to its end: each page has `returned`,
     `total`, `has_more`, `next_cursor` and `page_limit_reason`; the pages'
     `returned` values add up to `total`, and no row repeats. A
     `get_statistics` call with a cursor that is not a string is refused
     with "Invalid cursor argument.", and its audit record holds
     `cursor_present`, not the value.
   - **HAMCP-535.** `get_audit_log` with `summary="yes"` returns `isError`
     false, `success` false, `error_code` `validation_failure`,
     `details.field` `summary` and `details.reason` `not_a_boolean` (in
     2.4.2-beta.15 this was a tool error).
   - **HAMCP-551.** `get_helper_settings` with `domains` `["timer",
     "counter"]` lists the stored timers and counters, a timer with
     `duration` and `restore`, a counter with `initial`, `minimum`,
     `maximum`, `step` and `restore`.
   - **HAMCP-444.** `dashboard_integrity_analysis` of one storage dashboard
     on Core 2026.11.3 reports the mapped `frontend_commit` and
     `default_rules_applicable` true.
   - **HAMCP-346, dormant.** A `create_configuration_plan` request for one
     `counter` edit is refused at plan time with
     `pending_signed_registry_admission`, and no plan is stored. This step
     is a refused request, not a read; Josh approves it separately or skips
     it.

   Not checked live; the offline tests cover them: HAMCP-543 page reasons,
   HAMCP-539 (it needs a configured secret path), the HAMCP-548 ceiling and
   plan-store refusals, HAMCP-563, the HAMCP-546 eviction order, the
   HAMCP-546 condition flag (setting it changes what a downgrade keeps; see
   Rollback), the HAMCP-528 cursors on the other four lists, the
   `get_statistics` window refusals, and HAMCP-562.

   There are no lifecycle steps.
3. **Tool catalog.** A fresh `tools/list` lists 117 tools, or 118 with the
   optional `ha_config_get_yaml` enabled: 91 Engineering (66 native and 25
   canonical) and 26 delegated reads, or 27 with that tool, including
   `get_statistics` and `get_state_runs`.

PASS needs every check. If a step fails, record the response in the release
task. Whether to roll back is Josh's decision.

## Rollback

Rollback is restore-first. The target is 2.4.2-beta.15 (tag
`v2.4.2-beta.15`, commit 0d322932d1d11b813ee3bac7be0881fae4493786, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-0d322932d1d11b813ee3bac7be0881fae4493786`),
with ha-mcp 9.2.0, reached only by restoring the full Home Assistant backup
or the VM snapshot taken before the deploy. An in-place downgrade is not
supported. Restoring removes the stored plans and the audit log written
since the backup, so export `get_audit_log` first. If
`include_condition_failures` has been used on a trace watch, a 2.11.0 store
resets the trace-watch sidecar; see the release notes' Rollback section for
that sentence and the persisted-format details. Whether to restore, and
which, is Josh's decision.
