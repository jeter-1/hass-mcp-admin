# Engineering 2.4.2-beta.17 acceptance

**Status: all items landed; not yet released.** This contract covers the
2.13.0 build, released as 2.4.2-beta.17. It follows 2.4.2-beta.16 (the
2.12.0 build, HAMCP-549, #572). Its content landed through item pull
requests into the `release/2.13.0` integration branch. The final release
pull request completes every section marked **pending** before it is
offered for review.

See also the release notes:
[`V2_4_2_BETA17_RELEASE_NOTES.md`](V2_4_2_BETA17_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.17`, following 2.4.2-beta.16. Josh approved
the 2.13.0 decision sheet on 2026-11-30, including opening 2.13.0 at this
version; the value is authorized on the 2.13.0 release path only. "2.13.0"
names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.16 (#572),
and CI validates every pull request against `origin/main` with a
materialized, unstaged release whatever its base
(`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`). So
2.4.2-beta.17 is materialized once on `release/2.13.0`, created from `main`
at 3cbbda7f, and item pull requests carry no version change of their own
(#580).

The release is materialized in all three version authorities, with no staged
declaration left. Nothing is published or deployed.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance.

It authorizes none of the later stages.

## Items

Each item was reviewed in its own pull request into `release/2.13.0`, except
HAMCP-572, which was reviewed and merged into `main` by #578 (877824fb) and
reached `release/2.13.0` when #579 (02d35df2) merged `main` into it. The
State column names each item's merge and its tests. The final release pull
request binds their evidence.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-567 | Read-coverage code citations by file and unique anchor | landed, #576 (2be31d84); `tests/test_read_coverage_matrix.py`, `tests/read_coverage_inventory.py` |
| HAMCP-537 | Design revision 3 (docs only) | landed, #577 (73aed21f) |
| HAMCP-572 | Publication skip for a moved-base merge with no release transition | landed, #578 to `main` (877824fb), #579 into `release/2.13.0` (02d35df2); `tests/test_publication_handoff.py` |
| HAMCP-573 | Version declaration | landed, #580 (0c827e0e) |
| HAMCP-307 | Projected inventory reads for large houses | landed, #581 (d0af32cc); `tests/test_inventory_projection.py`, `tests/test_dashboard_analysis_transport.py`, `tests/test_automation_baseline_transport.py` |
| HAMCP-565 | History slice start seam | landed, #583 (3e50d023); `tests/test_hamcp565_seam_class.py`, `tests/test_hamcp511_native_history_slices.py` |
| HAMCP-566, HAMCP-571 | Trace-watch store-and-evict audit; committed Core evidence pinned to the journal | landed, #584 (6bf0b466); `tests/test_hamcp566_trace_audit_class.py`, `tests/test_hamcp571_core_evidence_files.py` |
| HAMCP-482 | Integrity analysis of scripts and templates | landed, #585 (0bb652d8); `tests/test_hamcp482_integrity_scripts_templates.py` |
| HAMCP-541 | Field-parity matrix, pairs 1 and 2 (tests only) | landed, #587 (77e5f1c1); `tests/test_hamcp541_parity_matrix.py` |
| HAMCP-537 | Configuration file reader, unwired (PR 1) | landed, #588 (5f817a8f); `tests/test_hamcp537_config_files.py` |
| HAMCP-583 | History-slices descriptions of the HAMCP-565 reads | landed, #589 (1e9b2b3e); `tests/test_hamcp583_history_slice_disclosure.py` |
| HAMCP-570 | Closed error names and reasons; microsecond times | landed, #586 (622f45ee); `tests/test_hamcp570_reason_class.py` |
| HAMCP-570 | Release tip fix for the class pins (Q25 a) | landed, #590 (58a0dabe); `tests/test_hamcp537_config_files.py` |
| HAMCP-555 | Audit log read past rotation | landed, #591 (1ac0ddc2); `tests/test_hamcp555_audit_rotation_class.py` |
| HAMCP-568 | Cancellation not reported as an internal error | landed, #582 (53548cd2); `tests/test_hamcp568_caller_cancel_class.py` |
| HAMCP-577 | Logbook name filter keeps rows matched by line name | landed, #592 (44ad528b); `tests/test_hamcp577_logbook_name_class.py`, `tests/test_logbook_bounds.py` |
| HAMCP-578 | `entity_category` on registry rows | landed, #594 (0be6878c); `tests/test_hamcp578_entity_category_class.py` |
| HAMCP-541 | Native `get_entity` local times; `get_automation_config` by entity_id | landed, #595 (de1ea8ac); `tests/test_hamcp541_native_q19a_class.py`, `tests/test_hamcp541_parity_matrix.py` |
| HAMCP-389 | Dropping a removed watch's snapshots; stuck-watch signal | landed, #596 (035b1e59); `tests/test_hamcp389_drop_watch_snapshots.py` |
| HAMCP-537 | Native secret-safe configuration bodies for search (PR 2) | landed, #593 (a0d22eac); `tests/test_hamcp537_wiring.py`, `tests/test_hamcp537_differential.py`, `tests/test_hamcp537_config_files.py`, `docs/evidence/hamcp537/` |

HAMCP-564, approved for this build only if HAMCP-565 needed it, did not
land.

## 1. Source and offline acceptance

**Pending.** The final release pull request binds, for each landed item:
- its owner decision and scope;
- its item pull request, reviewed head and review record;
- its required offline evidence, success and refusal paths, and negative
  reachability tests;
- a security section for each provider, write, workflow, public-schema or
  persistence change.

It also binds:
- `2.4.2-beta.17` materialized, with exact document resolution;
- the integration review of the release branch, which applies at least one
  mutation to the HAMCP-537 R1-01 guard (the withheld visibility
  declaration refusal in `search/config_files.py`) and reports whether the
  tests catch it (Josh, Q31 a′);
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
   - `2.4.2-beta.17`;
   - the merged release SHA as build SHA;
   - `build_dirty: false`;
   - `home_assistant.version` equal to
     `home_assistant_core_authority.observed_core_version`, with
     `identity_agreement` true, and `upstream_server_version` `9.2.0` from
     the read gateway and `upstream_dashboard`.
2. **Item checks.** Reads only, in one Engineering process, since the
   trace-watch counters are per process:
   - **HAMCP-537.** `ha_search` for a word in one automation's actions
     returns that automation with a body match, `metadata.config_bodies`
     `files_as_saved` and `mounted_configuration` in
     `metadata.data_providers`; `list_capabilities` lists
     `mounted_configuration` on the `ha_search` row. No reply carries
     `automation_subcall_incomplete`, `script_subcall_incomplete` or
     `scene_subcall_incomplete` (`helper_subcall_incomplete` can still
     occur and does not fail this check).
   - **HAMCP-541, `get_entity`.** One entity returns
     `last_changed_local`, `last_updated_local` and `last_reported_local`
     next to the UTC values, and `metadata.home_assistant_timezone`.
   - **HAMCP-541, `get_automation_config`.** One UI automation read by its
     entity_id returns the structured envelope (`success`, `data`,
     `metadata`), `metadata.automation_id` and `metadata.config_source`
     `stored`.
   - **HAMCP-578.** `list_entity_registry` rows carry `entity_category`.
   - **HAMCP-577.** `get_logbook` with `name` over a short window reports
     `filter.match_basis`
     `casefold_substring_of_current_entity_id_or_friendly_name_or_line_name`.
   - **HAMCP-555.** `get_audit_log` with `summary=true` reports `scope`
     `retained_audit_files`.
   - **HAMCP-389.** `set_automation_trace_watch` with `action` `list`
     reports `oldest_held_at`, `recent_protected_count` and `stuck` on each
     watch row; `get_server_health` reports `stuck` and `stuck_count`.
   - **HAMCP-482.** `configuration_integrity_analysis` reports a script
     coverage row and a template coverage row that is not `not_supported`.
   - **HAMCP-307.** `dashboard_integrity_analysis` of one storage dashboard
     completes without `structural_limit`.
   - **HAMCP-565.** `get_history_slices` of one entity over a window that
     starts inside its history reports `state_at_window_start`.

   Not checked live; the offline tests cover them: the HAMCP-537 refusals
   (blueprint, deadline, merge expansion) and secret non-interference,
   HAMCP-570 (it needs a failure), the HAMCP-565 1 ms seam, HAMCP-568,
   HAMCP-566, HAMCP-571, HAMCP-567, HAMCP-572 and HAMCP-583.
   `remove` with `drop_snapshots: true` (HAMCP-389) deletes Engineering-local
   snapshots, so it is not a read; Josh approves it separately or skips it.

   There are no lifecycle steps.
3. **Tool catalog.** A fresh `tools/list` lists 117 tools, or 118 with the
   optional `ha_config_get_yaml` enabled: 91 Engineering (66 native and 25
   canonical) and 26 delegated reads, or 27 with that tool, unchanged from
   2.4.2-beta.16.

PASS needs every check. If a step fails, record the response in the release
task. Whether to roll back is Josh's decision.

## Rollback

Rollback is restore-first. The target is 2.4.2-beta.16 (tag
`v2.4.2-beta.16`, commit 7508887230e02f385ab5847f8d076e218bd96c2b, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-7508887230e02f385ab5847f8d076e218bd96c2b`),
with ha-mcp 9.2.0, reached only by restoring the full Home Assistant backup
or the VM snapshot taken before the deploy. An in-place downgrade is not
supported. Restoring removes the stored plans and the audit log written
since the backup, so export `get_audit_log` first. This release adds no new
stored shape; see the release notes' Rollback section for the
persisted-format details. Whether to restore, and which, is Josh's decision.
