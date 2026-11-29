# Engineering 2.4.2-beta.15 release notes

**Status: released.** Engineering 2.4.2-beta.15 is the 2.11.0 build. It
builds on 2.4.2-beta.14 (the 2.10.0 build, HAMCP-500, #522). Its content
landed through item pull requests into the `release/2.11.0` integration
branch, and these notes describe what landed (HAMCP-532). Release pull
request #549 carried it to `main`.

Josh approved the 2.11.0 plan on 2026-11-25 and its kickoff on 2026-11-27:
big answers come back whole, with the native search follow-ups and
correctness fixes.

Acceptance: [`V2_4_2_BETA15_ACCEPTANCE.md`](V2_4_2_BETA15_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.11.0`, created from `main` at
54627e35 (2.4.2-beta.14). The last item pull request, #547, merged at
2609810b, and the docs rows (#548) merged at 9926c7da, the final release
head. Release pull request #549 carried 9926c7da to `main`, merged as
0d322932 on 2026-11-28. It was published the same day: tag
`v2.4.2-beta.15`, image digest
`sha256:268283d79b12740b5d30865b0d23b00ad949a9459ec6c573e5303419059dad95`
(acceptance, section 3). Josh deployed it on 2026-11-28, and HA Admin ran
the installed read-only acceptance (acceptance, section 4) the same day.
Josh accepted the release on 2026-11-28.

## Before you upgrade

- Take a full Home Assistant backup and, on a VM, a snapshot before the
  first start of this release. They are the only way back (see Rollback).
- Apply, or let expire, every pending and approved change plan of these
  kinds, then plan again after the upgrade:
  - created-object rollback plans made on 2.4.2-beta.8 to beta.14
    (HAMCP-378);
  - helper plans whose effect list has entries. The first start removes
    the stored ones before execution is ready, applied plans included, so
    they read as not found (HAMCP-542);
  - dashboard plans that hold a value the new dashboard sensitivity rule
    covers. Their `semantic_diff_sha256` changes, so they fail closed
    (HAMCP-477).
- After every restart, plan again any helper plan whose effects include a
  withheld value. Its digests use a per-process key, so it fails closed once
  the process that made it is gone (HAMCP-542).

## After you upgrade

- Refresh the connector so the client sees new tools
  (`get_helper_settings`). A client can keep its cached tool list until
  then.

## Items

Every item below landed through its own reviewed pull request into
`release/2.11.0`.

| Item | Scope | Pull request |
| --- | --- | --- |
| HAMCP-526 | Version declaration: 2.4.2-beta.15 materialized on `release/2.11.0` | #524 |
| HAMCP-510 | Fixed gateway readers refuse without a parent request | #527 |
| HAMCP-495 | Batch lifecycle reasons | #530, #531 |
| HAMCP-471 | JSON exponent overflow refused as non-finite | #528 |
| HAMCP-321 | Reliability condition-stop step | #529 |
| HAMCP-346 | Governed edits for more helper types: design only | #526 |
| HAMCP-512 | `ha_eval_template` completeness | #533 |
| HAMCP-431, HAMCP-524, HAMCP-389 | Trace watches: one shared connection, skip reasons and eviction | #535 |
| HAMCP-518 | `get_audit_log` summary | #534 |
| HAMCP-514 | Provider named in Core-unavailable refusals | #536 |
| HAMCP-521 | Merge provenance accepts passing dispatch `validate` checks | landed on `main` (#525), merged into `release/2.11.0` (#540) |
| HAMCP-515 | Consistent collision reporting | #538 |
| HAMCP-531 | Governed undo for storage helpers | #539 |
| HAMCP-425, HAMCP-432, HAMCP-492, HAMCP-359 | List paging, bare-object lists, compact page budget, reconciliation audit bound | #537 |
| HAMCP-522, HAMCP-523, HAMCP-525, HAMCP-520 | Native search area modes, closed warning codes, `body_numeric_query` wording, engine cleanup | #532 |
| HAMCP-378, HAMCP-394, HAMCP-429 | Created-object rollback plan form, script-only evidence gaps, dependency cap | #541 |
| HAMCP-511, HAMCP-527, HAMCP-513, HAMCP-517 | Native history slices, read slots, refusal naming and request count | #542 |
| HAMCP-447 | Native search dashboards and flow-helper ids | #544 |
| HAMCP-519 | Read-only view of input helper stored settings | #545 |
| HAMCP-542 | Plan effect data withholds credentials | #546 |
| HAMCP-477 | Dashboard-write sensitive-data guard | #543 |
| HAMCP-273, HAMCP-291 | Exact refusals for dashboards too large to read or read back | #547 |

Planned at kickoff, not in this release:
- HAMCP-444, the dashboard analysis rule profile for the current frontend:
  planned for 2.12.0 (see Known limitations).
- HAMCP-445, scene list rows: planned for 2.13.0, as a native scene list.
- HAMCP-486 was withdrawn and closed.
- HAMCP-296: no change in this release. The trace watch lifecycle shipped in
  2.6.0 (#401).

## Added

- **List paging (HAMCP-425).** `search_entities`, `list_automations`,
  `list_devices`, `list_entity_registry` and `list_execution_tasks` accept a
  `cursor` (at most 2048 characters, empty by default) and return
  `has_more`, `next_cursor` (null on the last page) and `page_limit_reason`
  (`limit`, `response_size_limit` or null), plus `omitted_oversized` and
  `omitted_ids`. `search_entities` and `list_execution_tasks` add
  `returned` and `total`. `count` is the rows on the page, and `truncated`
  equals `has_more` where it is present; `list_execution_tasks` has no
  `truncated`.
  - Order: `list_automations` and `list_entity_registry` by `entity_id`;
    `list_devices` by device `id`; `list_execution_tasks` newest first, with
    a `task_id` tie-break.
  - A cursor lives one hour, in one server process; a restart refuses every
    older cursor.
  - Refusals name the tool as `feature` and never echo the cursor:
    `INVALID_CURSOR` (`integrity_or_format_invalid`, or `query_mismatch`;
    a change of letter case only continues), `STALE_CURSOR`
    (`cursor_expired` or `list_continuity_broken`; a change to row values
    only continues) and `INTERNAL_SERVER_ERROR`
    (`page_exceeds_response_limit`, below about 4.5 KB with the 4096-byte
    reserve). A row without a string id fails closed with
    `malformed_response`.
- **Bare-object lists (HAMCP-432).** In a reply that is a bare object, the
  largest top-level list (never the root `warnings` or the receipt
  branches) gets the first-page bound, with `completeness.count_note`. The
  notice says the rows are "in the order returned".
- **Helper settings (HAMCP-519).** The new read-only tool
  `get_helper_settings` lists the stored settings of UI-created
  input_boolean, input_number, input_select, input_text, input_datetime and
  input_button helpers. Each helper comes with its entity id, name, icon,
  initial value and settings. Select options are capped at 100, with their
  total. An input_text initial value is shown only as present or absent,
  and its length. The other initial values are shown in full. Helpers
  defined in YAML are not listed (`coverage: storage_collections_only`).
  The tool pages with `cursor` and `limit` (up to 200, default 100). An
  unreadable source or an unexpected field makes the result partial, with
  reasons. The tool never creates, changes, reloads or deletes a helper.
  The tool catalog grows by one.
- **Audit log summary (HAMCP-518).** `get_audit_log` accepts
  `summary=true`: one bounded response with per-event and per-tool counts
  for the whole current audit file (`scope: current_audit_file`). It is
  derived on each call; nothing new is persisted, so it restarts when the
  file rotates. `summary` must be a JSON boolean; it cannot be combined with
  `cursor`.

## Changed

- **Native history slices (HAMCP-511, 527, 513, 517).**
  `get_history_slices` reads Home Assistant Core directly: one
  `GET /api/history/period/<start>` per slice, for one entity, significant
  changes only, no attributes, in ascending order. The read lease is checked
  before and after each request and at the transport. Each request is one
  attempt, with no retry or redirect and a 1 MiB body bound. It no longer
  dispatches the delegated `ha_get_history` tool, with no fallback; that
  delegated read stays in the catalog.
  - Attribution: `provider.upstream_tool` is `core_history_period` at
    `core-rest-history-period-v1` (was `ha_get_history`); `data_providers`
    is `["direct_ha_api"]` (was `["upstream_read_gateway"]`);
    `direct_ha_coverage` is `reviewed_fixed_reads` (was `not_used`); and
    `upstream_calls` counts Core reads.
  - Read slots: per caller 1 running and 3 waiting, 2 running globally,
    first come first served, with a 10 s wait counted from arrival. A fifth
    concurrent call from one caller is refused at once. The wait is under
    the documented 60 s Codex and Claude Code client timeouts.
  - The new error `read_busy` (409, retryable, "Another read is in
    progress. Retry after it completes.") carries `details.scope` `caller`
    or `global`. The incident-log `read_in_progress` and Core-log
    `core_log_read_in_progress` refusals move from `rate_limit_exceeded` to
    `read_busy`.
  - Read failures come from a closed set: `representation_invalid`,
    `provider_authority_changed`, `core_read_timeout`, `core_read_failed`,
    `core_read_unavailable` and `sanitization_failed`.
  - Cursors from earlier releases are stale (`provider_contract_changed`):
    start a new read without the cursor.
  - Verification: at most 40 verification reads per page, then
    `continuation_verification_limit`. A page makes at most 12 Core reads
    plus 40 verification reads.
  - Attribute-only updates: climate, humidifier, thermostat and
    water_heater keep them as repeated equal states. `input_datetime` rows
    are full, but its attribute-only updates are omitted. Other domains
    collapse consecutive equal states. An excluded or purged entity reads as
    no states.
  - The `history_slice_read` audit event is gone. The new health key
    `provider_routing.upstream_read_gateway_requests_by_consumer` counts the
    held read canary as `held_read_canary`.
  - Parity: goldens from f2275ab1 over a synthetic recorder. The native
    reply matches on every key except `provider`, `upstream_calls`,
    `verification_calls`, `bounds`, `limitations` and `next_cursor`
    (presence only).
- **Native search (HAMCP-522, 523, 525, 520).**
  - **Area modes list states only.** `area_only` and `area_filtered_query`
    list entities that have a state, as ha-mcp 9.2.0 does. A registry
    entity with no state is no longer listed as `unknown`, and a state with
    no registry row is not listed by an area mode.
  - **Closed warning codes.** Every successful `ha_search` reply carries
    `metadata.warning_codes`, one closed code per warning in the order of
    `data.warnings`: `entity_search_skipped`, `config_search_skipped` or
    `ambiguous_floor_match`. The list is empty when there is no warning; a
    refusal carries none. `partial` and `partial_reasons` do not change.
  - **`body_numeric_query` wording.** Under `body_numeric_query` and the two
    degraded-sanitizer codes, the sub-call pages are still read, for the
    name rescore only; `not_searched` there means the bodies were not
    matched. Wording only: behavior, codes and the tool description are
    unchanged.
  - **Engine cleanup.** Dead code is removed (`entities.PAGE_FILTERED_MODES`,
    the unreachable `state_filter_note` branch, and the duplicate route name
    tier), so route names use the shared `scoring.name_tier`. No behavior
    change.
- **Dashboard search (HAMCP-447).** Dashboards are searched natively. A
  record returns the dashboard's `url_path`, `title`, score and match flags,
  never a body. The default dashboard is searched when Core lists no
  dashboard in its place (`url_path` `default`). YAML dashboards are not
  searched (`not_searched` `yaml_dashboards_skipped`), and
  `dashboard_subcall_incomplete` is retired (`read_failed`). Flow-helper
  rows carry `entry_id`. A dashboard search needs
  `core.dashboard_configuration_read`; without it the search is refused
  whole (`source_unavailable`).
- **Compact integrity pages (HAMCP-492).** A compact
  `configuration_integrity_analysis` page holds at most 24000 characters
  (equal to bytes, since the reply is ASCII-escaped) when that is below
  `response_size_limit`, with `clamp_reason` `compact_page_budget`.
  `limit` 1 still gives the whole-analysis counts.
- **Trace watches (HAMCP-431, 524, 389).** Watches share one Core
  connection, report why polls were skipped, and evict churning watches; see
  `TOOL_AUDIT.md`.

## Governance and plans

- **Dashboard edits refuse credentials (HAMCP-477).** A credential in a
  dashboard edit is refused before any write. Examples: `apiKey`,
  `api_token`, `passcode`, `pin`, an `alarm-panel` `code`, `?apikey=`,
  `&key=`, `#token=`, `https://user:pass@host` and `https:user:pass@host`.
  A query look-alike is refused too, which fails closed: `see ?token=`,
  `#key=1`, `%26key%3D`, or a string still percent-encoded after three
  decodings. The remedy is to remove or re-word the value; nothing is
  stored or written.
  - The refusal is `dashboard_contains_prohibited_sensitive_data`, with
    `details.sensitive_paths` (at most 16 JSON pointers, never a value).
  - `semantic_diff_sha256` changes for newly redacted inputs, so a
    dashboard plan built before the upgrade that holds such a value no
    longer matches and fails closed. A list insert or remove before a
    sensitive item refuses.
- **Dashboards too large to read or read back (HAMCP-273, 291).**
  - A pre-read over the response limit refuses with
    `UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE` (HTTP 413, not retryable),
    reason `dashboard_read_exceeds_response_limit`. It was a retryable
    `OPERATIONAL_PROVIDER_UNAVAILABLE`.
  - A plan whose resulting configuration could not be read back within the
    limit is refused at plan creation, with reason
    `dashboard_read_back_exceeds_response_limit`, before any plan or write.
  - Each reason carries `estimated_serialized_size` and `response_limit`.
    `dashboard_provider_identity_unavailable` adds
    `details.failure_category`.
  - A pre-read without a usable size fails closed
    (`configuration_validation_failed`, `invalid_raw_dashboard_evidence`).
  - No limit was raised: `config.yaml` is unchanged, and the 40,000-byte
    edit caps stay (`f3_dashboard/constants.py`).
- **Plan effect data withholds credentials (HAMCP-542).**
  - Withheld: `code`, `pin`, `passcode`, `password` and `access_code` at any
    depth, plus free-form service fields (an alarm or lock `code`, a notify
    `message`). The value is never shown or stored in the plan. A notify
    `message` shows as `withheld`; a nested value (for example
    `data.data.pin`) stays in the step's keyed `redacted_sha256:` digest;
    ordinary numbers are unchanged.
  - Every effect digest and fingerprint is an HMAC. A per-process random
    key, made when the add-on starts and never stored or shown, covers
    withheld values; the installation-secret-derived key covers the others.
    The prefixes keep their names, and digests are not comparable across
    installations.
  - Re-plan after a restart: a helper plan whose effects include a withheld
    value fails closed with `dependency_risk_drift` and "Re-read the target
    and create a fresh plan."
  - These fingerprints change on upgrade: `effect_data`, `effect_targets`,
    `effect_structure`, `effect_projection`, `action_domains`, `services`,
    `reason_codes`, the overflow fingerprints, the profile
    `evidence_fingerprint` and the helper binding `evidence_fingerprint`.
    Helper plans from before the upgrade whose effect list has entries are
    removed at the first start, before execution is ready (next bullet). A
    pre-upgrade helper plan the first start keeps, such as one deferred mid
    apply or mid recovery, fails closed at dispatch with
    `dependency_risk_drift` (`dependency_risk_fingerprint`), because its
    binding was made under another key.
  - **Stored helper plans are removed at the first start.** Every stored
    helper plan from an earlier version whose effect list has entries is
    removed, pending, approved and applied alike, whatever the entries
    hold. It reads as not found, and its history is gone from
    `get_change_plan`; the audit log keeps its entries. A plan that is mid
    apply or mid recovery (`applying`, `verification_required`,
    `rollback_pending`) is deferred: it stays readable until it settles, and
    it still fails closed at dispatch. One audit record,
    `governance_effect_record_upgrade`, holds counts only
    (`records_removed`, `records_deferred`, `records_quarantined`,
    `records_quarantine_removed`, `records_quarantine_retained`,
    `records_failed`, `records_scanned`). Only a pre-upgrade backup restores
    the removed plans.
  - An unparseable quarantine record, or a quarantine copy over the 16 MiB
    restoration bound, stays in quarantine and is never restored.
    `quarantine_retained` does not fault readiness.
- **Governed undo for storage helpers (HAMCP-531).** `rollback_change` now
  plans an undo for `input_boolean` and `input_number` helper changes.
  Before, planning refused because the reverse proposal copied the helper's
  storage `id`, which no helper validator accepts. The fix is at both undo
  sites: an undo of a plan that only updated helpers; and the restore step
  of an undo of a plan that also created objects, both when it restores and
  then deletes the created object and when it only restores because the
  created object is already gone. Only the storage `id` is left out. The
  undo is still a new plan with its own exact-hash approval, governed apply
  and read-back. A captured field the helper validator does not accept
  still refuses the undo and is named.
- **Created-object rollback plans (HAMCP-378).** Before upgrading, apply or
  let expire any pending or approved created-object rollback plans. A
  pending or approved created-object rollback plan made on 2.4.2-beta.8 to
  beta.14 cannot be approved or applied after the upgrade. While it is
  live, `rollback_change` returns that plan again. Request the rollback
  again after the old plan expires (by default, 120 minutes); the new plan
  applies. The refusal reports `policy_replan_required: false`. Old-form
  applied rollback plans are no longer readable through `get_change_plan`
  and status, and each counts in `list_change_plans`'s
  `projection_failures`, which is then partial. The audit log, readiness
  and the forward create plan are unaffected. The 90-day cleanup removes
  these plans. Rollback plans made by this release carry a new policy form,
  so an older runtime refuses them instead of running them. An in-place
  downgrade is still unsupported; recovery is a full Home Assistant backup
  restore.
- **Script-only evidence gaps (HAMCP-394).** When script evidence is
  unavailable, bounded, or partly unreadable, an entity disable, a
  configuration delete or a created-object delete still discloses the gap
  with its own statement. The gap no longer raises the plan's risk by
  itself, because a missing script finding cannot change how the delete is
  classified. Other plan types are unchanged. A plain configuration delete
  with only a script evidence gap is now `medium` with an empty basis;
  before, it was `high` with `delete_protected_dependency`. A delete that
  removes a protected effect stays `high`, with only
  `delete_removes_protected_effect`.
- **Dependency cap (HAMCP-429).** The cap stays at 8, with no schema or
  behavior change.

## Fixed

- **`ha_eval_template` (HAMCP-512).** A successful render is reported as
  complete. `unavailable_fields` (`evaluation_time`, `request_id`) and the
  warning that discloses them are unchanged.
- **Core-unavailable refusals (HAMCP-514).** When a Core-bound tool is
  refused because Core is unavailable, and there is no pending admission or
  restart window, the refusal's `details` now name the provider
  (`home_assistant_core`) and the Core capabilities the tool needs
  (`core_capabilities`). Before, `details` were empty.
- **Collision reporting (HAMCP-515).** A delegated read's capability row
  reports `collision: true` only for an alias forced by a name clash,
  matching `collision_count` and `collision_mappings`. The reviewed rename
  `ha_get_blueprint` (upstream `ha_manage_blueprints`) now reports
  `collision: false`.
- **Fixed gateway readers (HAMCP-510).** The fixed gateway readers (script,
  and YAML for every purpose) refuse with `failure_category`
  `provider_authority_changed` when there is no parent request, or the
  parent has no Core dispatch authorizer. The refusal comes before any child
  request, dispatch or audit. Every production caller has an authorized
  parent. History is no longer a gateway reader (HAMCP-511): the native
  history read refuses with `provider_authority_changed` when the request
  does not hold the tool's own `core.basic_rest_read` lease, checked before
  and after each Core request.
- **JSON exponent overflow (HAMCP-471).** Strict JSON decoders that refuse
  `NaN` and `Infinity` also refuse an overflowing exponent such as `1e999`,
  with the same failure, at 16 sites. Finite floats such as `1.5e300` are
  unchanged. No new error code.
- **Condition-stop step (HAMCP-321).** The reliability trace names a
  condition stop only at the step where the run stopped: the deepest key on
  `last_step`'s path whose last trace entry is false. A false branch that a
  `choose` or `if` routed past is not a stop, and neither is an abort by an
  erroring stop action or a wait timeout. A stop found from the detail is
  the bare step key (for example `action/1`), bounded to 160 characters.
  This feeds `repeated_condition_stop` and `automation_condition_failed`.
- **Batch lifecycle reasons (HAMCP-495).** Each batch item's `lifecycle`
  adds `limiting_reasons` and `gap_categories`: sorted, at most 32 names of
  1 to 64 characters, and empty when coverage is complete. A fixed warning
  appears when any item's lifecycle inspection was incomplete: "Lifecycle
  inspection was incomplete for some items; each item's
  lifecycle.limiting_reasons and lifecycle.gap_categories name why."
  `result_status` and the schema are unchanged.

## Merge and CI

- **Merge provenance (HAMCP-521).** The protected-base merge validator
  accepts passing full-tier dispatch `validate` checks beside the pull
  request's own `validate` check. Every check, run and job must pass: a
  pending extra waits, and a failed extra refuses with `unsuccessful_ci`.
  Before, any second `validate` check refused. No runtime change; see
  `docs/CODEX_WORKFLOW.md`.

## Tests and design only

- **Reconciliation audit bound (HAMCP-359).** Tests only: the
  reconciliation audit record stays within its bound.
- **Governed edits for more helper types (HAMCP-346).** Design only:
  `docs/HAMCP_346_HELPER_EDITS_DESIGN.md`. Its first increment is planned
  for 2.12.0.
- **Version declaration (HAMCP-526).** The version is materialized on
  `release/2.11.0`, with no runtime change.

## Known limitations

- **Dashboard analysis on Core 2026.11.x (HAMCP-444).** Until HAMCP-444
  ships, dashboard analysis withholds its inferred default actions on Core
  2026.11.x: they apply only when Core is exactly 2026.9.4
  (`dashboard_analysis/rules.py:12` and `:44`, `provider.py:92`). Where
  defaults are withheld, the result has a `coverage_gap` with reason
  `source_gate_pending` instead of a guessed finding. Explicit actions (for
  example an explicit `tap_action`) and entity references are still
  reported. HAMCP-444 is planned for 2.12.0.
- **Dashboard-write guard (HAMCP-477).** What stays out of reach: free text
  with no URL shape (`my key is abc123`); an opaque token with no name
  (`?abc123`); a known secret in a different letter case (HAMCP-529, held
  for 2.13.0); and a lock-service `data.code` in a card action. WHATWG URL
  parsing is covered only through the explicit forms; the referee is
  Python's `urlsplit` and `parse_qsl`.
  - Over-refusals: `?q=a%26key%3Dx`; `see ?token=` or `#key=`; text encoded
    four or more levels deep; `? the token=` or `#k#ey=`; tab, LF and CR are
    deleted, so a query-like shape split across lines refuses; and `//` or
    `http:`, `https:`, `ws:`, `wss:` or `ftp:` followed by `a:b@` before the
    next `/`, `?` or `#`.
  - The shared pre-read detector over-refuses markdown such as `Token: 5`,
    `Password: reset Monday`, `Secret = santa` and `session_id: 3`. A
    dashboard whose current configuration already holds a named key cannot
    be edited.
- **Installation-key digests (HAMCP-542).** An `event_data` leaf under a
  non-credential key, or an unknown field on a known service, is digested
  with the installation key, so a short value could be brute-forced by a
  connector caller. Moving every effect digest to the per-process key is
  HAMCP-544, held for 2.13.0.
- **Dashboard read-back near the bound (HAMCP-273, 291).**
  - Content-dependent warnings, the ha-mcp 9.2.0 default-withhold counts
    and sanitizer redaction in the apply read-back can leave a plan near the
    bound unverified.
  - The request-ID length can differ between plan creation and apply by up
    to 120 characters (request IDs are 8 to 128 characters), and no margin
    is reserved for it.
  - At very low limits (about 9 K in the tests), the inventory read refuses
    first (`invalid_raw_dashboard_evidence`).
  - The check is skipped only for a reader without `response_limit` or an
    envelope, which is the non-measuring test fake.
- **Dashboard bodies in search (HAMCP-447).** Storage dashboard bodies, and
  the default dashboard's when it is read, are still matched as substrings,
  so a text can be confirmed by a matching query. No body is returned.
- **Helper settings (HAMCP-519).** `field_drift` and `options_truncated`
  are window-level, not per helper (HAMCP-543, planned for 2.12.0).
  Coverage is the storage collections only.
- **Raw list cursors in the audit record (HAMCP-519, HAMCP-425).** Six
  tools write the raw signed `cursor` argument into their audit record:
  `get_helper_settings`, `search_entities`, `list_automations`,
  `list_devices`, `list_entity_registry` and `list_execution_tasks`. The
  cursor carries no entity identifier and no credential, only a list
  position and keyed digests. Its key is per process: it expires after one
  hour and is void after a restart. Within that hour, an authenticated
  caller who reads the audit log could reuse it. Reducing it to a
  `cursor_present` flag is planned for 2.12.0 (HAMCP-528); the general
  audit-contents class is HAMCP-540, held for 2.13.0.
- **claude.ai timeout.** A history read can wait up to 10 s for a read slot.
  The claude.ai tool-call timeout is unknown.
- **Old-form applied rollback plans (HAMCP-378).** They are not readable
  through `get_change_plan` and status. A read-only view is HAMCP-534, not
  yet scheduled.

## Not in this release

- Planned for 2.12.0: the dashboard analysis rule profile for the current
  frontend (HAMCP-444); the first increment of governed edits for more
  helper types (HAMCP-346: timer, input_select, input_text, input_datetime,
  input_button and counter, including clearing a stored `initial`);
  readable trace detail (HAMCP-446); trace watches that warn before they
  lapse and can be renewed (HAMCP-546); a long-window statistics read
  (HAMCP-547); a higher governed dashboard write ceiling (HAMCP-548);
  cursors for the remaining list tools (HAMCP-528); redaction on the history
  read's oversize path (part of HAMCP-539); `CoreCapabilityUnavailable`
  refusals sent as tool errors (HAMCP-533); `get_audit_log` argument
  refusals no longer shown as `internal_server_error` (HAMCP-535); and
  per-helper `get_helper_settings` `field_drift` and `options_truncated`
  (HAMCP-543).
- Planned for 2.13.0: a native scene list (HAMCP-445); a native visibility
  policy for search, which replaces the ha-mcp visibility filter approach
  of HAMCP-499 (HAMCP-530); native automation, script and scene bodies for
  search (HAMCP-537); native reads at parity with the delegated reads
  (HAMCP-541); and, held for 2.13.0, every effect digest on the per-process
  key (HAMCP-544), a known secret in a different letter case in the
  dashboard-write guard (HAMCP-529), a sensitivity screen for template
  results (HAMCP-538) and an audit log that defaults to field names and
  bounded ids (HAMCP-540).
- Not yet scheduled: a read-only view of old-form applied rollback plans
  (HAMCP-534); a shared sensitivity rule for configuration reads and
  automation plans (HAMCP-536, design kept); teaching the shared sanitizer
  bare `code` and `pin` (HAMCP-545, which depends on HAMCP-536); governed
  restart, reload and backup; and native flow helpers.
- Deferred: the upstream fingerprint difference HAMCP-516, until its cause
  is confirmed.

## Evidence

**Passed.** Release pull request #549 binds each landed item's merged head,
merge commit and head CI run (acceptance, section 1). The Evidence tier
passed on the final release head 9926c7da (base `main` 2e59cf04),
2026-11-28 10:50-11:43 CST: 18 of 18 steps, 15,064 tests run once and 20
skipped. `validation.json` sha256
`51d6ba0744c43f452fd8aac856c4810d9faaa9de07ca028dfa663b68e392bbfd`. Release
CI passed on the same head (CI run 46172157880 and full-tier run
46183796375, Policy locks runs 46172157864, 46172338099, 46172557220 and
46172751806; acceptance, section 2). The readiness sweep was not ready on
Core evidence only, which has no run of this head; #549 named that as an
exception for Josh, accepted by his Ready action (acceptance, section 1).
The exact-version gates (F2) are covered by the version-gate lint in CI
(acceptance, section 1).

## Tool catalog

115 tools, or 116 with the optional `ha_config_get_yaml` enabled: 89
Engineering (64 native and 25 canonical) and 26 delegated reads, or 27 with
that tool, with ha-mcp 9.2.0. 2.4.2-beta.14 had 114 (88 Engineering and 26
delegated), or 115 with that tool. The one new tool is `get_helper_settings` (HAMCP-519); no tool
is removed or renamed.

CI-observed lane values for 9926c7da (CI run 46172157880 and full-tier run
46183796375, the ha-mcp 9.2.0 exact-image lanes on amd64 and arm64):
Engineering 2.4.2-beta.15, upstream 9.2.0, 26 delegated, catalog
fingerprint `0f1a2c75a766a111a83053733c6803ca14d60357137f4ecc7bc7978061982147`
(the beta.12 and beta.13 value). No lane reports the Engineering native
count. The live catalog listed 116 tools, 89 Engineering and 27
delegated, with the optional tool enabled (acceptance, section 4, result).

## Rollback

There is no in-place rollback. Recovery is restoring the pre-deploy full
Home Assistant backup, or the VM snapshot, both taken before the deploy.
That returns Engineering 2.4.2-beta.14 with ha-mcp 9.2.0.

- **Target.** Tag `v2.4.2-beta.14`, commit
  54627e35dcfd8e972d468aec8745fd918db53ad3, image
  `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-54627e35dcfd8e972d468aec8745fd918db53ad3`
  (OCI digest
  `sha256:b5fc468825dbbae77ae8b6496373864db95f33889def143dde926e25004890c4`).
- **Restoring removes** the stored plans and the audit log written under
  `/data` since the backup. Export `get_audit_log` before any restore.
- **In-place downgrade** to 2.4.2-beta.14 is not supported and is unproven.
  CI runs no in-place rollback lane: #461 retired it (HAMCP-405) and allows
  an empty rollback slot (HAMCP-406, restore-first recovery).
- **Persisted formats.**
  - The helper plans removed at the first start (HAMCP-542) come back only
    from the backup.
  - An older runtime refuses rollback plans in the new policy form
    (HAMCP-378).
  - Cursors are per process, so none survives a restore.
  - `semantic_diff_sha256` (HAMCP-477) and the effect fingerprints
    (HAMCP-542) differ between the versions, so a plan made by one fails
    closed on the other.
  - No add-on option, `config.yaml` value or limit changed.
- **Safety.** Restoring the backup or snapshot returns Engineering, its
  storage and Home Assistant together to the backed-up state. It also
  reverts every Home Assistant change made since it was taken. Whether to
  restore, and which, is Josh's decision.
