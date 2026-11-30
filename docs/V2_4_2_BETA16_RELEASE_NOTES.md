# Engineering 2.4.2-beta.16 release notes

**Status: released.** Engineering 2.4.2-beta.16 is the 2.12.0 build. It
builds on 2.4.2-beta.15 (the 2.11.0 build, HAMCP-526, #549). Its content
landed through item pull requests into the `release/2.12.0` integration
branch, and these notes describe what landed (HAMCP-569). Release pull
request #572 carried it to `main`.

Josh approved the 2.12.0 decision sheet on 2026-11-28 and opening the release
at this version the same day.

Acceptance: [`V2_4_2_BETA16_ACCEPTANCE.md`](V2_4_2_BETA16_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.12.0`, created from `main` at
eaa79b1d (2.4.2-beta.15). #567 merged at d06e5379, and #566 merged after
it at c67d69f5. #568, merged at cb67bcf0,
merges `main` at ca0f8bdc into the release branch, so it carries #551 (the
2.4.2-beta.15 installed acceptance and catalog corrections), and fixes the
TOOL_AUDIT catalog counts (IR-2120-001) with a doc-pin test. #568 changes
docs and one test only, with no runtime change. #569 (HAMCP-552, the signing
lane for the new helper profile) merged after it at c777db54; it changes
lane scripts, CI mappings and tests only, with no runtime change. #571
(HAMCP-568, tests only) merged at 95162cf7, and the release docs (#570)
merged at 2817c92a, the final release head. Release pull request #572
carried 2817c92a to `main`, merged as 75088872 on 2026-11-29. It was
published the same day: tag `v2.4.2-beta.16`, image digest
`sha256:ce9a8fc7724fd52d55ae4abd0661c1b9191cb1c9542d353f13527e201e011c24`
(acceptance, section 3). Josh deployed it, and accepted the installed
release on 2026-11-29 after the installed read-only acceptance (acceptance,
section 4), PASS WITH NOTES.

## Before you upgrade

- Take a full Home Assistant backup and, on a VM, a snapshot before the
  first start of this release. They are the only way back (see Rollback).
- A client that reads `get_automation_trace`, `get_script_trace` or
  `get_trace_snapshot` and needs the 2.11.0 body must now pass
  `view="full"` (HAMCP-446).
- A client that treats `isError: true` as the only refusal signal from
  `get_audit_log` must also check `success: false` (HAMCP-535).
- A client that retries a dashboard plan refused with
  `CHANGE_PLAN_STORAGE_ERROR` will now see the plan-store bounds refused as
  `CONFIGURATION_VALIDATION_FAILED`, which is not retryable (HAMCP-548).

## After you upgrade

- Refresh the connector so the client sees the new tools (`get_statistics`
  and `get_state_runs`). A client can keep its cached tool list until then.
- Governed edits for the six new helper types stay refused until the owner
  signs the new helper profile. Signing is Josh's own action and is not part
  of this release (HAMCP-346 and HAMCP-552; see Governance and plans).

## Items

Every item below landed through its own reviewed pull request into
`release/2.12.0`, except where the table says otherwise.

| Item | Scope | Pull request |
| --- | --- | --- |
| HAMCP-549 | Version declaration: 2.4.2-beta.16 materialized on `release/2.12.0` | #552 |
| HAMCP-543 | Helper settings page reasons follow their rows | #553 |
| HAMCP-539 | The history oversize branch redacts like the others | #554 |
| HAMCP-346 | Governed edits for six more helper types (increment 1, dormant until signed) | #555 |
| HAMCP-551 | Stored settings of timers and counters in the helper settings read | #556 |
| HAMCP-446 | Trace summary view | #557 |
| HAMCP-547 | `get_statistics` | #558 |
| HAMCP-444 | Dashboard analysis rule profile for frontend 20261028.4 | #559 |
| HAMCP-535 | `get_audit_log` structured refusals | #560 |
| HAMCP-548 | Governed dashboard edits up to 55,000 bytes; plan-store bounds refuse by name | #561 |
| HAMCP-562 | Test-only: random hex and timestamps masked in the HAMCP-209 checks | #562 |
| HAMCP-547 | `get_state_runs` | #563 |
| HAMCP-546 | Trace watch lifetime, eviction order and notice | #564 |
| HAMCP-528 | Paging for five more list tools; audit records note a cursor without storing it | #565 |
| HAMCP-563 | Undo plans bound to the verified fingerprint | #566 |
| HAMCP-546 | Condition-blocked watch capture | #567 |
| HAMCP-549 | Merge of `main` (#551) and the TOOL_AUDIT catalog counts (IR-2120-001) | #568 |
| HAMCP-552 | Signing-readiness lane for the new helper profile | #569 |

Not in this build: unchanged dashboard risk findings no longer blocking an
edit (HAMCP-554, a 2.13 design) and the owner's signing of the new helper
profile, which is Josh's own action.

## Signing-readiness lane (HAMCP-552, #569)

The new local lane `storage_helper_configuration` proves HAMCP-346's helper
profile `core.storage_collection_helper_configuration_operation` on Core
2026.11.0 and 2026.11.3 (Q13, Josh: "both"), one run per Core. Each run
edits one helper of each of the six storage types and undoes the edit,
refuses a stale edit after out-of-band drift, refuses an edit after an
entity_id rename, and shows the pre-signing refusal
`pending_signed_registry_admission`. Engineering's only writes in the lane
are the six `<kind>/update` commands.

- It makes signing possible; it does not sign. Signing is two manual
  `extend-capabilities` rounds, one per Core entry (2026.11.0 and
  2026.11.3), each against its own lane receipt. Both receipts passed, 14
  of 14 scenarios each, on the merged head c74009cc. Both rounds are Josh's
  action [JOSH], and neither is part of this release. Until then the new
  helper types stay refused.
- No runtime change: no file under `hass_mcp_engineering_beta/` changes, and
  there is no signing, registry or journal change. The receipts are not
  committed.
- CI maps the new group but, until the profile is signed, its lane proof
  refuses the group and reports it as WITHHELD, and the run still passes,
  because CI cannot prove a group outside the signed baseline (observed on
  c74009cc in the "Automated Core release evidence" run).

## Added

- **Recorder statistics (HAMCP-547, #558).** The new read-only tool
  `get_statistics` reads long-term statistics for at most 8 statistic ids
  with three fixed Core WebSocket reads (`recorder/statistics_during_period`,
  `recorder/get_statistics_metadata` and `recorder/list_statistic_ids`).
  - Bounds: at most 10,000 rows, 2,500 rows per Core command and 8 row
    commands; a page holds at most 1,000 rows, 500 by default. The reply
    carries per-series `types` and a `bounds` object (`planned_rows`,
    `row_ceiling`, `core_commands`). Times are UTC
    `YYYY-MM-DDTHH:MM:SSZ`, with `.mmm` only when it is not zero; a start
    before 1970 is refused.
  - A window too large for its period is refused; narrow the window or use
    a longer period. There is no continuation for this case.
  - An inventory id that fails the strict id shape, or that the sanitizer
    would change, is withheld and counted (`inventory_ids_withheld`) instead
    of failing the call.
  - A Core reply frame over the 1 MiB bound fails as `core_read_failed`
    with detail `response_too_large`; a close and a non-text frame share
    that label. A disconnect fails as `core_read_unavailable`, or as
    `provider_authority_changed` when the authority has changed.
  - The audit record holds the raw parameters, as top-level routing's
    default record does; the cursor is recorded as `cursor_present`
    (HAMCP-528).
- **State runs (HAMCP-547, #563).** The new read-only tool `get_state_runs`
  reports how long one entity spent in given states over a long window.
  - `source` `history` reads up to 92 days in at most 24 Core history
    requests (the HAMCP-511 request), sliced from 7 days down to 1 hour;
    `source` `statistics` reads up to 416 days through the `get_statistics`
    reader.
  - At most 8 states of at most 255 characters, and at most 20 top runs, 5
    by default.
  - An oversize body, a disconnect, a redirect and a Unicode error all halve
    a slice; a 1-hour slice still refused fails as `core_read_unavailable`.
  - A statistics window with no UTC hour start is partial with
    `no_hour_in_window`, never a complete zero.
  - `start` and `end` accept at most 3 fractional digits. A run start or end
    with microseconds must be truncated to milliseconds before it is passed
    back.
  - For `below` and `above`, a state matches only in plain decimal form;
    `unknown`, `unavailable` and non-finite values never match.
- **Shared read slots (HAMCP-547).** `get_statistics` and `get_state_runs`
  admit through one shared set of read slots: per caller 1 running and 3
  waiting up to 10 s, 2 running globally, then the shared `read_busy`. They
  are separate from the history slices' slots, so concurrent long-window
  Core reads are capped at 4 (2 history slices and 2 statistics or state
  runs), not 6. A state-runs call and a statistics call wait for each other.
- **Timers and counters in the helper settings read (HAMCP-551, #556).**
  `get_helper_settings` also lists stored `timer` and `counter` helpers; its
  `domains` input grows from six to eight values, and omitting `domains`
  reads all eight. A timer reports `duration` and `restore`; a counter
  reports `initial`, `minimum`, `maximum`, `step` and `restore`. A counter's
  `initial` is its reset value and a timer's `duration` its configured
  length; neither is live state. A stored timer `duration` that is not a
  string is reported as `field_drift` with a null value, never coerced.
  `schedule` helpers are not read, and YAML-defined timers and counters are
  not listed. The published provider matrix and route scope now name
  `timer/list` and `counter/list`.
- **Condition-blocked watch capture (HAMCP-546, #567).**
  `set_automation_trace_watch` gains `include_condition_failures`, a strict
  boolean, default `false`, on `add` only; sending it on `remove`, `list` or
  `renew`, `false` included, is refused as `invalid_arguments` with no Core
  call. A replacing `add` sets the flag again; leaving it out clears it.
  - A flagged watch also captures `failed_conditions` runs, in either mode.
    `not_triggered` runs are never captured.
  - A `failed_conditions` run without an `error` field whose path the watch
    already holds is not stored and evicts nothing. Its outcome is
    `duplicate_condition_blocked`, counted in the runtime-only
    `duplicate_condition_blocked_count`.
  - A blocked run is a non-failure in both modes, so it never evicts a
    distinct failure.
  - `capture_automation_trace` already had this flag in 2.11.0; only the
    watch is new.
  - The flag is stored; see Rollback for a downgrade after it has been used.

## Changed

- **Trace summary view (HAMCP-446, #557).** `get_automation_trace`,
  `get_script_trace` and `get_trace_snapshot` default to `view="summary"`:
  a compact, bounded summary of one run with the trigger, the branch each
  `choose` or `if` took, and one row per step, without variable values,
  service data or configuration. `view="full"` returns the 2.11.0 body byte
  for byte, pinned against goldens generated by the 2.11.0 code
  (`tests/fixtures/hamcp446/full_view_goldens.json`).
  - The two trace gets take an optional `cursor` for the summary view.
  - An unknown view is refused as `validation_failure` with `details.field`
    `view`, reason `not_a_view`; a cursor with `view="full"` is refused with
    `details.field` `cursor`, reason `not_allowed_with_full_view`.
  - `list_trace_snapshots` gains `include_path` (with a `limit` of at most
    20, the page trimmed to 40,000 bytes), and `list_automation_traces` rows
    gain `trigger` and `not_triggered`.
- **Trace watch lifetime, eviction order and notice (HAMCP-546, #564).**
  - A watch lasts 1 to 2,160 hours, 168 by default (was 1 to 168, default
    24). A value above the maximum is refused as `invalid_arguments` with no
    Core call, and a renewal never passes now plus 2,160 hours.
  - The expiry warning window is `min(clamp(term/10, 24 h, 168 h), term/2)`,
    where the term runs from the later of creation and renewal to the
    expiry. One best-effort `trace_watch_expiring` audit row is written per
    term.
  - New fields: `warning_window_hours`, `ring_size` and `ring_size_source`
    (`assumed_default`, 5, before the first fetched detail and after a
    restart), and `unreadable_evicted_count`. The watch list adds
    `counter_scopes`, `limits.default_duration_hours` and `watch_notice`.
    `watch_notice` (at most 10 items) also appears on
    `list_trace_snapshots` and in `get_server_health`
    (`trace_watches.watch_notice`), never on a get.
  - Eviction for a watch over its quota, one snapshot at a time: an
    unreadable record first; then the oldest duplicate path (outcome, last
    step and branches); then, in `executed` mode, the oldest non-failure.
    When only distinct failures are left, a new failure evicts the oldest
    failure, and anything else is refused as `failures_protected`. A run
    with a trace `error` and no failure `script_execution` now counts as a
    failure.
  - There is no persistent notification, no automatic renewal and no larger
    cap: 20 watches, 20 snapshots each, 400 snapshots and 100 MiB.
  - Stored watch keys are unchanged.
- **Cursor pre-check and cursor-free audit (HAMCP-528, #565).** A present but
  invalid cursor (wrong type, over its length) on any tool with a
  continuation cursor, including `get_statistics`, `get_automation_trace`
  and `get_script_trace`, is refused at the gateway before dispatch with the
  fixed reply "Invalid cursor argument.". Every tool with a continuation
  cursor audits `<name>_present`, never the value; a refused call's audit has
  the shared rejected shape (field names and `validation: rejected`, no flag
  and no value). Old audit records are not migrated. Other arguments of the
  wrong type are still refused by the SDK, whose message may quote the value
  (HAMCP-561).
- **Paging for five more list tools (HAMCP-528, #565).** `search_services`,
  `get_unregistered_entities`, `list_change_plans`, `get_backup_inventory`
  and `list_dashboards` take an optional `cursor` and return `returned`,
  `total`, `has_more`, `next_cursor` and `page_limit_reason`. Pass
  `next_cursor` back as `cursor`, with the same filter, while `has_more` is
  true. A changed filter is refused (`invalid_cursor`, `query_mismatch`); a
  changed set is refused (`stale_cursor`, `list_continuity_broken`); a
  restart makes earlier cursors invalid.
  - `search_services` is in service order, and `truncated` means more pages
    remain or a row was omitted; an exact-`limit` result is no longer
    truncated.
  - `list_change_plans` pages newest first; `total` counts the plans the
    store's index holds for the filter, so a page can hold fewer rows than
    `limit`.
  - `get_backup_inventory` later pages hold the backups and the whole-read
    facts (completeness, omissions, redaction, sources), not the summary.
  - `list_dashboards` is in `url_path` order and reports completeness per
    page; its warning says why a page was cut.
  - `get_unregistered_entities` later pages describe that page and the rows
    after it.
- **`get_audit_log` structured refusals (HAMCP-535, #560).** Refusals are
  structured failures: `isError: false`, `success: false`, the closed
  `error_code` (`validation_failure`, `invalid_cursor` or `stale_cursor`),
  the catalog message, and `details.field` and `details.reason`. Before,
  they were `isError: true` with the SDK's text only, and audited as
  `internal_server_error`. The audit record now carries the closed code; old
  audit rows keep their old code. The two `validation_failure` refusals
  (`not_a_boolean`, `not_allowed_with_summary`) are audited in the
  gateway's generic shape `{"validation": "rejected", "argument_fields":
  [...]}`; the cursor refusals keep the `get_audit_log` shape. SDK schema
  errors, such as `lines="abc"`, are unchanged.
- **Dashboard analysis on Core 2026.11.x (HAMCP-444, #559).**
  `dashboard_integrity_analysis` on Core 2026.11.0 and 2026.11.3 applies its
  default rules again, from a reviewed profile of frontend 20261028.4 (and
  20261028.8 for 2026.11.3). It reports controls that exist only by
  default: inferred card actions, helper rows, call-service rows without
  `tap_action`, and the header toggle. The header reports the mapped
  `frontend_commit` and `default_rules_applicable: true`. Any other Core
  keeps the default rules off with `source_gate_pending` until its frontend
  build is reviewed.
  - A `state` or `numeric_state` condition with a Core-form `entity_id`, a
    condition whose `enabled` is not `true`, and a section with nested
    `sections` are reported as coverage gaps.
  - A single condition object under `and`, `or` or `not` is walked, and the
    tile icon slots are always reported.
- **Helper settings page reasons (HAMCP-543, #553).** In
  `get_helper_settings`, `field_drift` and `options_truncated` describe only
  the helpers on that page, returned in `helpers` or named in `omitted_ids`.
  A page reads `complete` unless something else applies; the page that
  holds the helper still reports it. Request-wide reasons, including the
  entity registry's `field_drift`, still appear on every page.

## Governance and plans

- **Governed edits for six more helper types (HAMCP-346 increment 1, #555).**
  `create_configuration_plan` accepts `operations[].helper_type`
  `counter`, `input_button`, `input_datetime`, `input_select`, `input_text`
  and `timer`, beside `input_boolean` and `input_number`, and a new optional
  `operations[].keep_current_fields: ["initial"]` (`input_text` only).
  - **Dormant.** Every plan for a new type is refused at plan time with
    `pending_signed_registry_admission` until the owner signs the new
    runtime profile `core.storage_collection_helper_configuration_operation`.
    The signing-readiness lane (HAMCP-552, #569) has landed; the signing is
    Josh's own action and is not part of this release.
  - R1 (Josh): a stricter-than-Core rule refuses only where the value would
    break the helper. Every other stricter rule is a hash-bound plan
    warning. Q1 (Josh): a blank or over-long name, or an over-long icon, on
    `input_boolean` and `input_number` is now a warning, as it is for the new
    types; Core's own rules still refuse.
  - Q10 b (Josh), an owner-accepted exception to R1: `input_datetime`
    spellings that only ciso8601 reads stay refused (a date-only value in
    date-and-time mode, the compact `20000102T030405`, hour-only, week
    dates, `24:00:00` and a lowercase `t`).
  - An omitted `initial` on `input_select`, `input_text` and `input_boolean`
    is planned and disclosed as clearing the stored value;
    `keep_current_fields: ["initial"]` keeps it on `input_text`. Plans
    disclose the stored start value, hash-bound.
  - A renamed helper fails closed as not found. An unrecognized stored field
    is named (never its value) in a hash-bound forward warning, and an undo
    of such a plan refuses. A timer duration above 50,000,000 hours is
    refused.
  - Two older `input_number` defects are closed: a list or mapping `mode`
    raised `TypeError`, and a `step` below 1e-9 was accepted.
- **Undo bound to the verified fingerprint (HAMCP-563, #566).** The undo
  plan builder's own read is compared with the verified
  `resulting_fingerprint`. A target that was edited or removed between the
  two reads refuses with `CONFIGURATION_CONFLICT`, with `resource_id` and
  `operation_id`, before any plan is stored and with nothing dispatched.
  This covers the general undo path and the created-object rollback's
  restores-only route (HAMCP-298). The legacy single-automation undo branch
  is not bound (see Known limitations).
- **Dashboard ceiling of 55,000 bytes (HAMCP-548, #561).** Governed dashboard
  edits accept raw and resulting configurations up to 55,000 bytes (was
  40,000). The artifact bound is not raised.
  - The three plan-store bounds refuse as `CONFIGURATION_VALIDATION_FAILED`
    (not retryable), `details.reason` `dashboard_artifact_storage_error`,
    with `constraint` (`artifact_json_nodes`, `artifact_json_depth` or
    `artifact_bytes`), `stage`, `observed` and `limit`. They were a
    retryable `CHANGE_PLAN_STORAGE_ERROR` with no size.
  - A plan whose payload exceeded the JSON node bound failed with an
    uncaught error at plan creation; it now refuses by name.
  - Planning JSON-bound refusals (`invalid_dashboard_patch`) name
    `constraint`, `stage`, `limit` and `observed_status`
    `not_measured_at_plan_time`. A pre-read over the raw byte, JSON node or
    depth bound (`invalid_raw_dashboard_evidence`) names `constraint`
    (`raw_config_bytes`, `raw_json_nodes` or `raw_json_depth`), `observed`,
    `limit` and `stage` `preread`.
  - See `docs/F3_DASHBOARD_WRITE_CONTRACT.md`.

## Fixed

- **History oversize branch redaction (HAMCP-539, #554).** With a secret path
  configured, an oversize `get_history` reply carries `[REDACTED:token]` in
  place of the path everywhere, including the cursor and the continuation,
  as a reply that fits already did. The returned rows, `returned_states`,
  `metadata.cursor` and the `get_history_slices` continuation follow the
  redacted rows, so a few more or fewer rows can be returned, and the reply
  fits the response limit by itself. Without a configured secret path the
  output is unchanged byte for byte.

## Merge and CI

- **Merge of `main` (#568, HAMCP-549).** `release/2.12.0` merges `main` at
  ca0f8bdc, so this release carries #551 (HAMCP-526: the 2.4.2-beta.15
  installed acceptance and catalog corrections). The merge also fixes
  IR-2120-001: the two HAMCP-546 sections of `TOOL_AUDIT.md` said the
  catalog stays at 89 tools, and now state 91 Engineering tools, 117 with
  the 26 upstream tools, pinned by `tests/test_tool_audit_catalog_counts.py`.
  It changes docs and one test only, with no runtime change, so the
  integration review of c67d69f5 stays valid.
- **Signing-readiness lane in CI (HAMCP-552, #569).** The new
  `storage_helper_configuration` group is mapped in
  `ci/core-evidence-groups.json` and reported as WITHHELD until signed (see
  Signing-readiness lane).

## Tests and design only

- **HAMCP-209 check masks (HAMCP-562, #562).** Test-only: the HAMCP-209
  code-absence checks ignore chance matches inside random 64- or 32-hex
  runs and ISO timestamps. No user-visible change.
- **Version declaration (HAMCP-549, #552).** The version is materialized on
  `release/2.12.0`, with no runtime change.

## Known limitations

- **State runs on the synthetic history model (HAMCP-547, Q6 a).** By Josh's
  choice (Q6 option (a)), `get_state_runs`'s history shapes rest on the
  synthetic sim `tests/history_slices_sim.py`, with no Core capture. The
  seam fix rests on the sim's model of Core, read from Core's source. A live
  parity check of `get_state_runs` against `get_history_slices` on one real
  entity, with a seam probe, is part of the installed acceptance.
- **First-slice row (HAMCP-547, HAMCP-565).** A row stamped exactly at
  `start - 1 ms` that differs from the state before it is not seen by the
  first slice: the reply reports the older state over `[start, next change)`
  and can drop the first return to it, with no partial reason. A test pins
  today's reply. The same first-slice exposure exists in the unchanged
  `get_history_slices` (HAMCP-565, Medium, 2.13.0).
- **Statistics capture.** The `get_statistics` fixtures were captured from a
  disposable Core 2026.11.3 container over the WebSocket only; the spring
  clock change was not captured.
- **Legacy undo branch (HAMCP-563).** The legacy single-automation undo
  branch still passes no verified fingerprint to the plan builder.
- **Dashboard edits near the cap (HAMCP-548).** On a dashboard near the cap
  with many action findings, one plan that replaces a lot of content can be
  refused at plan time, by name, before any write; the same change made as
  two separately approved plans goes through. There is no single size
  limit: how much fits depends on the kind of finding. At the measured
  shapes a pair of 6,000-byte replacements stores for every kind that
  leaves room for one, and a larger plan can be refused by the 262,144-byte
  artifact bound or first by the 16,384-byte patch bound
  (`docs/F3_DASHBOARD_WRITE_CONTRACT.md`). A dashboard with more than 256
  risk findings still cannot be edited (HAMCP-554).
- **Dashboard analysis residuals (HAMCP-444).** Two owner questions recorded
  in #559 stay open [JOSH]: optional `models.py` reason values, and pinning
  `CORE`.
- **New helper types (HAMCP-346).** They are refused until the new profile
  is signed (see Governance and plans).
- **No positive rename control (HAMCP-552).** Refusing an edit after an
  entity_id rename is the approved HAMCP-346 behavior, so the lane proves the
  refusal and has no positive control for a rename.
- **SDK argument errors (HAMCP-561).** An argument of the wrong type other
  than a cursor is refused by the SDK, whose message may quote the value.
- **Cursor audit (HAMCP-528).** Audit records written before this release
  keep the raw cursor; they are not migrated. The general audit-contents
  class is HAMCP-540, held for 2.13.0.
- **Cancellation reported as an upstream error (HAMCP-568).** A call that is
  cancelled just as its upstream reply arrives, while the client is closing
  its upstream session, can be reported as an upstream `internal_error`
  instead of a cancellation. The window is narrow. It is reproduced on the
  dashboard analysis read path and on the governed dashboard write. A write
  caught in the window is recorded as a dispatch whose outcome is uncertain:
  it is never sent again, and the plan is settled by reading the dashboard
  back. The backup and lifecycle gateways share the same handling and treat
  the failure the same way: verification is required and nothing is sent
  again. The cancellation itself is lost, so the apply goes on to its
  read-back instead of stopping. A test marked as an expected failure
  detects the defect; the class-wide fix is planned for 2.13.0.

## Not in this release

- The owner's signing of the new helper profile: two `extend-capabilities`
  rounds, Josh's own action.
- HAMCP-554: unchanged dashboard risk findings no longer blocking an edit (a
  2.13 design).
- Planned for 2.13.0: HAMCP-565 (the first-slice exposure in
  `get_history_slices`), the HAMCP-568 runtime fix (a cancellation reported
  as an upstream `internal_error`; see Known limitations) and HAMCP-540 (the
  audit-contents class).

## Evidence

**Passed.** Release pull request #572 binds each landed item's merged head,
merge commit and head CI run (acceptance, section 1). The Evidence tier
passed on the final release head 2817c92a (base `main` ca0f8bdc),
2026-11-29 14:01-14:56 CST: 15,800 tests run once and 21 skipped, in 11
shards, and every other step passed. `validation.json` sha256
`8f0405c5c32a93b3eb387468ec106d6b914a82f4d64ab980447b2edec0d2102d`. Release
CI passed on the same head (CI run 46304565205 and full-tier run
46305812609, Core evidence run 46304565234, Policy locks runs 46304565343
and 46309514936; acceptance, section 2). The readiness sweep was ready, 3
of 3, with Core evidence from #572's own run (acceptance, section 1). The
exact-version gates (F2) are covered by the version-gate lint in the
Evidence run and in CI (acceptance, section 1).

## Tool catalog

117 tools, or 118 with the optional `ha_config_get_yaml` enabled: 91
Engineering (66 native and 25 canonical) and 26 delegated reads, or 27 with
that tool, with ha-mcp 9.2.0. 2.4.2-beta.15 had 115, or 116 with that tool
(89 Engineering and 26 delegated). The new tools are `get_statistics` and
`get_state_runs` (HAMCP-547); no tool is removed or renamed. The 117 comes
from `scripts/codex-context.py` (`expected_connector_total`); the 118 adds
the one optional delegated read and is not counted in code. After
upgrading, refresh the connector in the client to see the new tools.

## Rollback

There is no in-place rollback. Recovery is restoring the pre-deploy full
Home Assistant backup, or the VM snapshot, both taken before the deploy.
That returns Engineering 2.4.2-beta.15 with ha-mcp 9.2.0.

- **Target.** Tag `v2.4.2-beta.15`, commit
  0d322932d1d11b813ee3bac7be0881fae4493786, image
  `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-0d322932d1d11b813ee3bac7be0881fae4493786`
  (OCI manifest digest
  `sha256:268283d79b12740b5d30865b0d23b00ad949a9459ec6c573e5303419059dad95`;
  2.4.2-beta.15 acceptance, section 3).
- **Restoring removes** the stored plans and the audit log written under
  `/data` since the backup. Export `get_audit_log` before any restore.
- **In-place downgrade** to 2.4.2-beta.15 is not supported and is unproven.
  CI runs no in-place rollback lane (HAMCP-405, HAMCP-406, restore-first
  recovery).
- **Downgrade to 2.11.0 after the condition flag (HAMCP-546, #567).**
  Downgrade to 2.11.0: if `include_condition_failures` has been used on any
  trace watch, 2.11.0 treats the new sidecar slot as damage and resets the
  whole trace-watch sidecar. Priority, renewal and lapsed records and the
  flag are lost, and watches 11-20 and snapshot index entries past the v1
  index bounds (200 snapshots / 32 MiB) become unreachable. The watches and
  snapshots in the v1 index.json stay readable. Clearing the flag before
  downgrading does not avoid this until later writes have replaced both
  sidecar slots. Accepted by Josh with disclosure (Q12).

  The overflow loss is read from the source (`trace_snapshots/store.py`),
  not executed. A store that never set the flag keeps the exact 2.11.0
  shape.
- **Persisted formats.**
  - The trace-watch sidecar slot `condition_capture`
    (`trace-watch-sidecar-v2`) is the only new stored shape; it is written
    only while some watch holds the flag. Other stored watch keys are
    unchanged.
  - Audit records written by this release hold `<name>_present` instead of
    the cursor, and the closed `get_audit_log` refusal codes; neither is
    migrated in either direction.
  - Cursors are per process, so none survives a restore.
  - No add-on option or `config.yaml` value changed. The dashboard edit caps
    rose from 40,000 to 55,000 bytes in code (`f3_dashboard/constants.py`),
    and the trace-watch lifetime limits changed (Changed).
- **Safety.** Restoring the backup or snapshot returns Engineering, its
  storage and Home Assistant together to the backed-up state. It also
  reverts every Home Assistant change made since it was taken. Whether to
  restore, and which, is Josh's decision.
