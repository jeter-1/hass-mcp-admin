# Engineering 2.4.2-beta.18 acceptance

**Status: all items landed; not yet released.** This contract covers the
2.14.0 build, released as 2.4.2-beta.18. It follows 2.4.2-beta.17 (the
2.13.0 build, HAMCP-573, #598). Its content landed through item pull
requests into the `release/2.14.0` integration branch. The final release
pull request completes every section marked **pending** before it is
offered for review.

See also the release notes:
[`V2_4_2_BETA18_RELEASE_NOTES.md`](V2_4_2_BETA18_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.18`, following 2.4.2-beta.17. On
2026-12-02 Josh answered the 2.14.0 decision sheet "Approve sheet as
recommended"; its item A1 names this version declaration, so the value is
authorized on the 2.14.0 release path only. "2.14.0" names the build, not the
version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.17 (#598),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.18 is materialized once on `release/2.14.0`, created from `main`
at a1d317cb, and item pull requests carry no version change of their own.

The release is materialized in all three version authorities, with no staged
declaration left. Nothing is published or deployed.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item was reviewed in its own pull request into `release/2.14.0`. The
State column names each item's merge and its tests. The final release pull
request binds their evidence.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-156, 575, 580 | Compatibility design; `caller_id` disclosure; template-helper named gap (docs only) | landed, #601 (efcbccdc) |
| HAMCP-587, 588, 589, 593 | Tests and tooling | landed, #602 (08ba2170); `tests/test_hamcp587_bucket_drain.py`, `tests/test_hamcp593_dashboard_row_risk_matrix.py`, `tests/test_release_readiness.py` |
| HAMCP-590 | Version declaration | landed, #603 (b12b244f) |
| HAMCP-463 | Alarmo per-read shape checks | landed, #604 (6d76f6b0); `tests/test_hamcp463_alarmo_shape_checks.py` |
| HAMCP-596 | `body_id_withheld` in `ha_search` | landed, #605 (3208e55d); `tests/test_hamcp596_body_id_withheld.py` |
| HAMCP-592 | Class A parity matrices, pairs A1-A9 (tests only) | landed, #606 (3b2563a2); `tests/test_hamcp592_parity_matrix.py` |
| HAMCP-591, HAMCP-445 | Native `list_scenes`, `list_labels`, `list_categories`, `list_groups` | landed, #607 (3abc0729); `tests/test_hamcp591_native_lists.py`, `tests/test_hamcp591_native_registry_lists.py`, `tests/test_hamcp591_search_unchanged.py` |
| HAMCP-576, 585, 595, 574 | `get_state_runs` first slice; `drop_snapshots` audit; persisted `stuck`; `approval_effect` | landed, #608 (da36402c); `tests/test_hamcp576_state_runs_first_slice.py`, `tests/test_hamcp585_trace_audit_fields.py`, `tests/test_hamcp595_trace_watch_stuck_persisted.py`, `tests/test_hamcp574_approval_effect.py` |
| HAMCP-594 | `view` and `card_path` slices of `get_dashboard_config` | landed, #609 (00a2e597); `tests/test_hamcp594_dashboard_slice.py`, `tests/test_hamcp594_dashboard_audit_fields.py` |
| HAMCP-592 | Entity registry lookup (A1); floors view (A7) | landed, #610 (72af06ab); `tests/test_hamcp592_registry_reads.py` |
| HAMCP-586 | CI cache and retries | landed, #611 (c3383066); `tests/test_hamcp586_ci_external_reads.py`, `tests/test_hamcp586_core_evidence_retry.py` |
| HAMCP-592 | Device detail, filters and lookup (A8) | landed, #612 (40354da0); `tests/test_hamcp592_device_reads.py` |
| HAMCP-591 | Native `list_helpers` | landed, #613 (a86a5075); `tests/test_hamcp591_native_helper_list.py` |
| HAMCP-591 | Native `list_dashboard_resources`, `get_assistant_exposure` | landed, #614 (eb497323); `tests/test_hamcp591_native_resources_exposure.py` |
| HAMCP-592 | History and statistics, template envelope, services paging (A2, A3, A9) | landed, #615 (5a748190); `tests/test_hamcp592_history_template_services.py` |
| HAMCP-591 | Native `list_zones`, `list_todo_lists` | landed, #616 (aae1444f); `tests/test_hamcp591_native_zones_todo.py` |
| HAMCP-591 | Native `get_system_health` | landed, #617 (e80be29e); `tests/test_hamcp591_native_system_health.py`, `tests/test_hamcp591_system_health_transport.py` |
| HAMCP-592 | Automation trace paging, sections and entity ids | landed, #618 (fd863a63); `tests/test_hamcp446_trace_path_summary.py`, `tests/test_hamcp508_incomplete_results.py` |
| HAMCP-591 | Native `get_overview` | landed, #619 (87ce9712); `tests/test_hamcp591_native_overview.py` |
| HAMCP-582 | `get_entity` lists; `get_automation_config` enrichment; multi-error validation audit | landed, #620 (22ff1aad); `tests/test_hamcp582_automation_family.py`, `tests/test_hamcp582_validation_audit.py` |
| HAMCP-592 | Native `get_script_config`; native stored script dependency reads; dependency exit sanitizer | landed, #621 (19e4d796); `tests/test_hamcp592_script_config.py`, `tests/test_hamcp592_script_dependency_reader.py`, `tests/test_hamcp592_dependency_exit_sanitizer.py` |
| HAMCP-591 | Visibility-filter disclosure; parity re-check (docs only) | landed, #622 (8f3e2b8b) |
| HAMCP-592 | `get_blueprint` parsed fields and sanitized `data` (A6) | landed, #623 (a6ad5740); `tests/test_hamcp592_blueprint_envelope.py`; the A6 get rows in `tests/test_hamcp592_parity_matrix.py` (path, domain, metadata, inputs and config at parity; name, used_by and yaml_source stay named gaps) |
| HAMCP-530 | Native visibility policy design note (docs only; the policy is not built in 2.14) | landed, #624 (0512c1ad); `docs/HAMCP_530_NATIVE_VISIBILITY_POLICY_DESIGN_NOTE.md` |

Did not land: the retirement of delegated twins (sheet B8), and the
native visibility policy that the HAMCP-530 design note recommends (only
the note landed). Josh chose to keep all nine B8
candidates in 2.14 ("Qp 1"). Design section 15.1 records the label,
category and group twins at full parity with named exclusions; the other
candidates keep named gaps. The retirement goes to 2.15 under HAMCP-601.

## 1. Source and offline acceptance

**Pending.** The final release pull request binds, for each landed item:
- its owner decision and scope;
- its item pull request, reviewed head and review record;
- its required offline evidence, success and refusal paths, and negative
  reachability tests;
- a security section for each provider, write, workflow, public-schema or
  persistence change.

It also binds:
- `2.4.2-beta.18` materialized, with exact document resolution;
- the integration review of the release branch (`a1d317cb` to the final
  head), which covers at least: the `get_dashboard_config` refusal audit's
  canonical `url_path` (Q-E2); the bounds of the dependency exit
  sanitizer; the #621 source-cache digest check; the dependency exit
  sanitizer (Josh, "QM 2"); the multi-error validation audit (Josh, "QH
  a"); the #623 numeric-secret handling; each protected file mapped to its
  named approval; no new Home Assistant reachability; and the
  numeric-secret known issue (Josh, "QO 1"). Round 1 of that review
  found that the dependency exit sanitizer has no known secrets and no
  length bound (R1-H1). Josh: "3 and then in 2.15 do the recommendation from 2", that is, accept and disclose it in
  2.14 and give the exit both configured secrets and a length bound in
  2.15 (HAMCP-607). The #626 review (Cursor r1) found that the tool's
  final reply screen already withholds both configured secrets, so what
  can still leave is an oversized path or a secret that matches no screen
  rule;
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
   - `2.4.2-beta.18`;
   - the merged release SHA as build SHA;
   - `build_dirty: false`;
   - `home_assistant.version` equal to
     `home_assistant_core_authority.observed_core_version`, with
     `identity_agreement` true, and `upstream_server_version` `9.2.0` from
     the read gateway and `upstream_dashboard`.
2. **Item checks.** Reads only, in one Engineering process (the trace-watch
   `list` below can save a local expiry sweep; see its line):
   - **HAMCP-591 lists.** `list_scenes`, `list_labels`,
     `list_categories` (with `scope`), `list_groups`, `list_helpers`,
     `list_dashboard_resources`, `list_zones` and `list_todo_lists` each
     return a page. `list_zones` rows carry no coordinates;
     `list_todo_lists` rows carry counts and no item text;
     `list_dashboard_resources` URLs carry no query string.
   - **HAMCP-591, `get_assistant_exposure`.** One entity returns its
     exposure, or null.
   - **HAMCP-591, `get_overview`.** Returns the Core version and entity
     counts by domain and by area, with no location or URL.
   - **HAMCP-591, `get_system_health`.** Returns versions and status
     flags, with no URLs. Reading it makes Core check that it can reach the
     Home Assistant Cloud and version servers; Josh approves this step
     separately or skips it.
   - **HAMCP-592, `list_entity_registry`.** A lookup by one `entity_ids`
     value returns the full row with effective area and floor names.
   - **HAMCP-592, `list_areas`.** `view="floors"` returns floors and their
     areas.
   - **HAMCP-592, `list_devices`.** `detail_level="full"` with one
     `device_id` returns the row with `integration_type`,
     `integration_sources` and `effective_area_id`.
   - **HAMCP-592, `get_history`.** `source="statistics"` for one
     statistics-backed sensor over the default window returns rows.
   - **HAMCP-592, `render_template`.** `{{ 1 + 1 }}` returns
     `result` `2` in the envelope.
   - **HAMCP-592, `list_services`.** `query` with one domain name returns a
     page with `has_more` and `next_offset`.
   - **HAMCP-592, traces.** `list_automation_traces` by an automation
     entity_id with `limit` 1 returns `total_available` and `has_more`.
   - **HAMCP-592, `get_script_config`.** One UI script returns
     `config_source` `stored` and a `config_hash`.
   - **HAMCP-592, `get_blueprint`.** One automation blueprint returns
     `metadata.path`, `metadata.domain` and `metadata.inputs`.
   - **HAMCP-582.** `get_entity` with two entity_ids returns both;
     `get_automation_config` of one UI automation returns `config_hash`
     and `category` (or `enrichment_not_admitted`).
   - **HAMCP-594.** `get_dashboard_config` of one storage dashboard with
     `view` 0 returns `selection`, `configuration_scope` and `view_index`.
   - **HAMCP-595.** `set_automation_trace_watch` with `action` `list`
     reports `stuck` and `stuck_basis` on each watch row. `list` does not
     call Home Assistant and does not add, renew or remove a watch by
     request, but it runs the local retention sweep: a watch past its
     expiry or a snapshot past retention is removed and the local index is
     saved.
   - **HAMCP-463** (only if Alarmo is installed).
     `get_integration_inspection` reports `source_binding` `reply_shape_checks` and the installed
     version in `observed_manifest_version`.

   Not checked live; the offline tests cover them: HAMCP-576 (it needs a
   change 1 ms before a window), HAMCP-574 (it needs a fully approved
   plan), HAMCP-585 (`remove` with `drop_snapshots` deletes
   Engineering-local snapshots, so it is not a read), HAMCP-596, the
   multi-error validation audit and the dependency exit sanitizer (they
   need a refusal or a secret-like key), HAMCP-586 and HAMCP-587, 588, 589
   and 593.

   There are no lifecycle steps.
3. **Tool catalog.** A fresh `tools/list` lists 129 tools, or 130 with the
   optional `ha_config_get_yaml` enabled: 103 Engineering (78 native and 25
   canonical) and 26 delegated reads, or 27 with that tool. That is 12
   native tools more than 2.4.2-beta.17; none is removed.

PASS needs every check. If a step fails, record the response in the release
task. Whether to roll back is Josh's decision.

## Rollback

Rollback is restore-first. The target is 2.4.2-beta.17 (tag
`v2.4.2-beta.17`, commit db4555ad3db8a2daba356cc7bf29183f9f1c0dbd, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-db4555ad3db8a2daba356cc7bf29183f9f1c0dbd`),
with ha-mcp 9.2.0, reached only by restoring the full Home Assistant backup
or the VM snapshot taken before the deploy. An in-place downgrade is not
supported. Restoring removes the stored plans and the audit log written
since the backup, so export `get_audit_log` first. This release adds no new
stored shape; `list_devices` cursors minted with the new inputs do not open
on 2.4.2-beta.17. See the release notes' Rollback section for the
persisted-format details. Whether to restore, and which, is Josh's decision.
