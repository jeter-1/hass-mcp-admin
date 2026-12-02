# Engineering 2.4.2-beta.17 release notes

**Status: released.** Engineering 2.4.2-beta.17 is the 2.13.0 build. It
builds on 2.4.2-beta.16 (the 2.12.0 build, HAMCP-549, #572). Its content
landed through item pull requests into the `release/2.13.0` integration
branch, and these notes describe what landed (HAMCP-573). Release pull
request #598 carried it to `main`.

Josh approved the 2.13.0 decision sheet on 2026-11-30, including opening the
release at this version.

Acceptance: [`V2_4_2_BETA17_ACCEPTANCE.md`](V2_4_2_BETA17_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.13.0`, created from `main` at
3cbbda7f (2.4.2-beta.16), by #580 (merged at 0c827e0e). HAMCP-572 reached the
release branch through `main`: #578 merged it to `main` at 877824fb, and #579
(merged at 02d35df2) merged that into `release/2.13.0`. The last item pull
request, #593 (HAMCP-537), merged at a0d22eac, and the release docs (#597)
merged at 6345f4d9, the final release head. Release pull request #598
carried 6345f4d9 to `main`, merged as db4555ad on 2026-12-01. It was
published the same day: tag `v2.4.2-beta.17`, image digest
`sha256:04cc8dee86c9e3f8f07cd1adc7289958398758ce1d792300772b625c3dc0592e`
(acceptance, section 3). Josh deployed it, and accepted the installed
release on 2026-12-02 after the installed read-only acceptance (acceptance,
section 4), PASS WITH NOTES.

## Before you upgrade

- Take a full Home Assistant backup and, on a VM, a snapshot before the
  first start of this release. They are the only way back (see Rollback).
- A client that matched a builtin exception class name in
  `FailureResponse.error` (for example `RuntimeError`) now sees
  `InternalError`. `failure_category`, `error_category` and health
  `last_error_category` are snake_case categories, not class names, and
  `invalid_request` and `internal_server_error` details carry `reason`
  instead of `exception_type` (HAMCP-570).
- A client that reads `get_automation_config` must read the structured
  envelope (`success`, `data`, `metadata`) (HAMCP-541).
- A client that handled the `get_logbook` refusal `name_matched_no_entity`
  will not see it again: a name that matches no current entity now reads
  the window and matches by line name (HAMCP-577).
- A client that handled the `ha_search` reasons
  `automation_subcall_incomplete`, `script_subcall_incomplete` or
  `scene_subcall_incomplete` will not see them again; see Changed for the
  new closed codes (HAMCP-537).
- A client that reads the `get_audit_log` summary `scope` will see
  `retained_audit_files` instead of `current_audit_file` (HAMCP-555).

## After you upgrade

- No tool is added, removed or renamed. Refresh the connector so the client
  sees the changed descriptions, inputs and outputs (`ha_search`,
  `get_entity`, `get_automation_config`, `get_history_slices`,
  `list_entity_registry` and `set_automation_trace_watch`). A client can
  keep its cached tool list until then.
- `ha_search` matches automation and script bodies as saved in the
  configuration files. Until Home Assistant reloads an edited file, results
  can differ from the loaded configuration (HAMCP-537).

## Items

Every item below landed through its own reviewed pull request into
`release/2.13.0`, except where the table says otherwise. Register row
numbers are not pull request numbers.

| Item | Scope | Pull request |
| --- | --- | --- |
| HAMCP-567 | Read-coverage matrix cites code by file and unique anchor, not line | #576 |
| HAMCP-537 | Secret-safe `ha_search` bodies design, revision 3 (docs only) | #577 |
| HAMCP-572 | Closed publication skip for a merge whose base moved with no release transition | #578 to `main`, #579 into `release/2.13.0` |
| HAMCP-573 | Version declaration: 2.4.2-beta.17 materialized on `release/2.13.0` | #580 |
| HAMCP-307 | Inventory reads projected so a 10,000-entry house fits | #581 |
| HAMCP-565 | History slices keep a state exactly 1 ms before a slice start | #583 |
| HAMCP-566, HAMCP-571 | One trace-watch audit list per snapshot; committed Core evidence pinned to the journal | #584 |
| HAMCP-482 | Configuration integrity reads scripts and templates (E003) | #585 |
| HAMCP-541 | Field-parity matrix for pairs 1 and 2 (tests only) | #587 |
| HAMCP-537 | The configuration file reader, unwired (PR 1) | #588 |
| HAMCP-583 | `get_history_slices` descriptions state the HAMCP-565 reads (text only) | #589 |
| HAMCP-570 | Closed error names and reasons in client-facing failures; microsecond times | #586 |
| HAMCP-570 | Release tip fix for the #586 and #588 class pins (Q25 a) | #590 |
| HAMCP-555 | `get_audit_log` reads past a log rotation | #591 |
| HAMCP-568 | A caller's cancellation is no longer reported as an upstream `internal_error` | #582 |
| HAMCP-577 | `get_logbook` name filter keeps rows matched by their own name | #592 |
| HAMCP-578 | `entity_category` on `list_entity_registry` rows | #594 |
| HAMCP-541 | Native `get_entity` local times; `get_automation_config` by entity_id | #595 |
| HAMCP-389 | A removed watch can drop its own trace snapshots; stuck watches flagged | #596 |
| HAMCP-537 | Native secret-safe automation, script and scene bodies for `ha_search` (PR 2) | #593 |

HAMCP-564, approved for this build only if HAMCP-565 needed it, did not
land.

## Added

- **Dropping a removed watch's snapshots (HAMCP-389, #596).**
  `set_automation_trace_watch` gains `drop_snapshots`, a `remove` input
  only (strict boolean, default false). Sent on any other action, false
  included, it is refused as `invalid_arguments`, with no Core call.
  - `remove` with `drop_snapshots: true` also deletes that watch's own held
    snapshots from Engineering's trace store, in the same store
    transaction. Manual snapshots, other watches' snapshots and Home
    Assistant data are never touched, and no Core frame is sent. This is a
    newly reachable deletion of Engineering-local data (Josh, B6).
  - Every `remove` reply carries `dropped_snapshot_count`. The required
    remove audit row adds `drop_snapshots` and the sorted
    `dropped_snapshot_ids`; when it cannot be written, nothing is removed or
    deleted.
  - Watch rows add `oldest_held_at`, `recent_protected_count` and `stuck`
    (the watch holds its whole quota and refused a run as
    `failures_protected` in the last hour). Server health adds `stuck` (the
    first 10 watches, the most protected first) and `stuck_count`.
    `recent_protected_count` and `stuck` are runtime only and reset when
    Engineering restarts. `recent_protected_count` counts the runs the
    watch refused as `failures_protected` in the last hour of the current
    process, not the snapshots it holds. After Engineering starts, a watch
    already at its full quota of 20 reports `stuck` false and
    `recent_protected_count` 0 until its automation fails again and the
    run is refused.
  - A lapsed watch cannot be removed: renew it, then remove it with the
    flag. Without the flag, `remove` keeps the snapshots until the 90-day
    retention, as before.
- **Local times on `get_entity` (HAMCP-541, #595).** `get_entity` returns
  `last_changed_local`, `last_updated_local` and `last_reported_local` in
  Home Assistant's local time next to the unchanged UTC values, and
  `metadata.home_assistant_timezone`. It makes one extra read-only request
  (`GET /config`). If that request fails, the copies are absent and the zone
  is null; the call still succeeds.
- **`get_automation_config` by entity_id (HAMCP-541, #595).** It accepts an
  automation entity_id (`automation.<object_id>`) as well as an internal id,
  and echoes the identifier as `metadata.automation_id`.
  - By entity_id it takes two reads: the read-only `automation/config`
    WebSocket command, then, when that carries an id, the stored
    `/config/automation/config/<id>`, which is returned (a blueprint
    automation keeps `use_blueprint`).
  - `metadata.config_source` says which body was returned: `stored` or
    `loaded`. `loaded` is Home Assistant's loaded config: a blueprint
    automation comes back expanded without `use_blueprint`, and it can lag a
    just-saved edit until reload. It is returned when there is no valid id
    or nothing is stored under it (a YAML automation). Any other failure of
    the stored read fails the call. `metadata.config_source` is dropped
    when nothing of the configuration is left in the reply.
- **`entity_category` on registry rows (HAMCP-578, #594).** Each
  `list_entity_registry` row has a new key, `entity_category`, as Core sends
  it (null, `config` or `diagnostic`). `get_entity` does not return it,
  because that would need a registry read that was not approved (option 1);
  its description points callers to `list_entity_registry`.
- **Scripts and templates in configuration integrity (HAMCP-482, #585).**
  `configuration_integrity_analysis` now checks scripts (loaded, stored and
  YAML-only, including the calls a script makes) and YAML template entities
  for references to missing entities (gap E003).
  - Script and template findings are `medium` at most. An automation's call
    to a script, through `script.turn_on` or `action: script.<key>`, keeps
    the automation's severity.
  - A YAML-only script with no entity reference (a device target, for
    example) still counts as read: the script row is `partial`, not
    `failed`. The script row is `partial` while any script evidence was
    read and `failed` when none was; it is never `complete`.
  - New bounds: 10,000 script references and 1,000 script dynamic
    references per analysis; templates share the 10,000-reference partition
    budget.
  - The template coverage row is now real (`partial`, or `failed` without
    the YAML reader) instead of `not_supported`. Orphan candidates are now
    qualified by the script row.

## Changed

- **Native configuration bodies in `ha_search` (HAMCP-537, #588 and
  #593).** `ha_search` matches automation and script bodies from the
  configuration files as saved, read natively from the add-on's read-only
  configuration mount. It no longer calls the ha-mcp automation, script and
  scene sub-calls, and there is no runtime fallback to them. The reply
  metadata says `config_bodies: "files_as_saved"`, and the tool description
  says it too.
  - Numeric values in automation and script bodies are searchable again.
  - `!secret` and `!env_var` reference names are matchable. Their values
    never are, because neither is resolved and `secrets.yaml` is never
    opened, and neither are values under credential keys.
  - Scenes are matched natively from Core state attributes and the entity
    registry. The flow-helper sub-call is unchanged.
  - New closed codes: `not_searched` gains `body_source_failed` (the whole
    files read failed; matching is by name only) and `body_not_read` (the
    count of loaded entities with no single readable body), and a new
    warning, `config_files_differ`, marks file items with no loaded entity.
    The `automation_subcall_incomplete`, `script_subcall_incomplete` and
    `scene_subcall_incomplete` reasons no longer occur.
  - A configuration whose read takes longer than 10 s fails closed with
    cause `deadline` and is reported, not partly searched. The YAML reader
    stops a large repeated-alias merge as `search_nodes`, or at the
    deadline, while it expands; ordinary merges are unchanged.
  - `ha_search` metadata `data_providers`, and its `list_capabilities`
    catalog row, list the closed provider name `mounted_configuration`
    (B5, Q24 a).
  - Blueprint instances: an instance whose input visibility depends on a
    value withheld from search (a credential-keyed input or default, a known
    secret, or a `!secret`/`!env_var` reference) is refused as
    `blueprint_refused`. So is an instance whose blueprint carries any
    visibility declaration that is withheld from search, whether or not
    that declaration decides a substitution (Q29 c). Public visibility is
    unchanged. See Known limitations.
  - The audit record carries a closed `config_files` summary: outcome,
    basis, file and byte counts, skips per cause, duration, and item and
    mapped counts. It never holds a path, name or content.
- **Closed error names and reasons (HAMCP-570, #586 and #590).**
  - `FailureResponse.error` is a closed set: the name of an exception class
    Engineering defines (the `EngineeringServerError` family and, by Q20 A,
    every other Engineering class, for example `DashboardTransportError`),
    `InvalidRequest`, or `InternalError`. A builtin or third-party class
    name is no longer shown. Engineering class names are unchanged from
    beta.16. The five private failure classes of the configuration file
    read (HAMCP-537) are in the set (Q25 a).
  - An Engineering class outside the `EngineeringServerError` family still
    reports `internal_server_error` or `invalid_request` as its category.
  - `failure_category`, `error_category` and health `last_error_category`
    values are snake_case categories, not class names (`RuntimeError` to
    `internal_server_error`, `TimeoutError` to `timeout`, `OSError` to
    `io_error`, `ValueError` to `invalid_request`).
  - `invalid_request` and `internal_server_error` details carry `reason`,
    not `exception_type`. Audit and log copies keep the class name; an
    unexpected failure in the configuration file read logs
    `config_bodies_read_failed` with its class name as `error_type`.
  - The shared timestamp parser accepts up to six fraction digits: a start
    rounds down and an end rounds up to whole milliseconds.
  - Literal error labels in `routing.py` (for example `RateLimitExceeded`)
    were already closed and are unchanged. The beta.16 acceptance line that
    quoted a class name is left as history.
- **`get_logbook` name filter (HAMCP-577, #592).** `get_logbook(name=...)`
  now also returns rows whose own logbook name contains the text, such as
  rows with no entity, or for an entity renamed or removed since.
  - A name that matches no current entity now reads the window and matches
    by line name. It used to be refused with `name_matched_no_entity`, a
    refusal reason that no longer occurs.
  - `filter.match_basis` changes to
    `casefold_substring_of_current_entity_id_or_friendly_name_or_line_name`.
    Name mode adds the completeness notes `name_matches_line_names` and
    `name_filter_bounds_apply_to_whole_window`.
  - In name mode the size caps apply to the whole window before the filter.
    A busy window can refuse with `logbook_response_limit_exceeded`; narrow
    the window.
  - A logbook row whose `entity_id` is not a string can match only by its
    own name; it no longer fails the read.
- **`get_audit_log` across a rotation (HAMCP-555, #591).** `get_audit_log`
  reads the rotated `audit.jsonl.1` as well as the current file, in walks
  and in `summary=true`.
  - The last page's trailer may carry
    `"retention": "older_generations_deleted"`. The summary `scope` is now
    `retained_audit_files` and may carry the same `retention`. A walk can
    return a trailer-only page that hands over to the rotated file.
  - A cursor survives one rotation and goes stale after the second.
  - New refusal: `read_busy` with `reason` `audit_log_rotating` when
    rotations keep racing the read (retryable). Its message says the log
    rotated while it was being opened.
  - If `audit.jsonl.1` is the same file as `audit.jsonl` (a hard link or a
    symlink; the writer never makes one), it is read once, as the current
    file only.
  - Records older than `audit.jsonl.1` are deleted by the writer and cannot
    be read; `retention` says so.
- **Large houses in inventory reads (HAMCP-307, #581).**
  - `dashboard_integrity_analysis` works on houses with up to 10,000
    entity-registry entries and states. It used to fail with
    `structural_limit` at about 2,000 to 2,400 registry entries (gap E059).
  - `capture_automation_baseline` reads device, state and registry
    inventories of up to 10,000 rows. It used to fail at about 4,000.
  - Inventory read caps: 16 MiB per read (was 4 MiB) and 36 MiB per
    dashboard analysis (was 10 MiB). Only the needed fields are kept from
    each row. Audit `bounded()` checks kept values only; duplicate keys,
    nonfinite numbers, lexical depth and elements are still checked on
    every byte.
  - No tool schema, registration or reply-shape change. See Known
    limitations for the capture total.
- **`get_automation_config` replies (HAMCP-541, #595).** Replies use the
  structured envelope (`success`, `data`, `metadata`).
  - A configuration too large for the 60,000-character reply is cut and
    marked: `data` holds the leading part with `data.response_completeness`
    (`truncated` true, `reason` `response_size_limit`, the omitted paths,
    or, for a long action list, `projection` `list_first_page` with the kept
    count), and the source coverage is `partial` with the bounded-response
    warning. Before, it came back as success with `data` null and complete
    coverage.
  - A configuration whose action list had to be paged used to be reported
    complete with only its first actions; it is now reported partial.
  - About 4,096 characters of the reply budget are held back for the
    dispatcher's routing metadata, so a cut configuration is somewhat
    shorter than the limit alone would allow. If the cut configuration
    still does not fit, the call fails with `internal_invariant_violation`.
- **`get_history_slices` descriptions (HAMCP-583, #589).** The tool
  description, route scope, capability `security_justification`,
  `SECURITY.md` and the read-coverage matrix state the HAMCP-565
  window-start read, made on each page until slice 0 has been checked, and
  the at-most-one slice-0 re-read, both within the 12-read cap. Text only;
  the input and output schemas did not change.
- **Trace-watch capture audit (HAMCP-566, #584).** In the
  `trace_watch_capture` audit event, a snapshot that a watch poll stored and
  then evicted in the same poll is listed once, in `evicted_snapshot_ids`,
  not also in `snapshot_ids`. The new optional field
  `same_poll_store_evict_count` gives how many there are. Watch counters,
  eviction and the quota are unchanged.

## Fixed

- **History slice start (HAMCP-565, #583).**
  - `get_history_slices` returns the correct `state_at_window_start` when a
    changed state is exactly 1 ms before the window start. Before, it
    reported the state before that one.
  - A read no longer ends at a 6 h seam as `continuity_broken`, or has its
    continuation refused as a stale cursor, when the previous slice's last
    state is exactly 1 ms before the slice start. Such a slice reports
    `coverage.slices[].requested_from` 1 µs earlier.
  - A first page makes one more Core request (the window-start read), or
    two when slice 0 must be read again. A continuation makes that read
    again only when the first page failed before it checked slice 0 (a
    retry); the retry reports `state_at_window_start`, and is refused as
    stale if the start state changed in between. Other continuation pages
    are unchanged.
  - History-slices cursors are version 2. Cursors issued before an upgrade
    were already unusable across a restart (per-process keys).
  - The HAMCP-511 parity exception is widened, by Josh's Q14 a and Q17:
    `state_at_window_start` and slice 0's coverage row (`requested_from`,
    `offset_from`, `offset_to`, `upstream_total`, `entries_before_slice`,
    each +1 only) may differ from the delegated golden; page-1 calls are at
    most delegated + 2 and total calls at most delegated + 1. The goldens
    are not edited. One new `limitations` string.
- **Cancellation (HAMCP-568, #582).** A call cancelled by the client while
  the upstream session is closing now ends as a cancellation. It is no
  longer counted or reported as an upstream `internal_error`. This applies
  to dashboard discovery, reads and writes, dashboard analysis reads and
  isolated generic upstream reads. A deadline set by the caller around these
  exchanges now surfaces as a timeout instead of `internal_error`. The
  beta.16 limitation for HAMCP-568 is retired.

## Merge and CI

- **Publication skip for a moved base (HAMCP-572, #578 and #579).** The
  owner-authorized merge workflow no longer fails its bind step when `main`
  moved after the pull request's base and the pull request is not a release.
  It records a closed skip with no publication authority, uploads it, and
  deletes the head branch as usual. Release transitions on a moved base
  still refuse, as before: merge `main` into a release pull request before
  Ready. Script and tests only; no workflow change. It applies to pull
  requests whose recorded base includes this change.
- **Version declaration (HAMCP-573, #580).** The version is materialized
  once on `release/2.13.0`, with no runtime change.

## Tests and design only

- **Read-coverage citations (HAMCP-567, #576).** Read-coverage citations no
  longer carry line numbers. Each cites a file and a text anchor that must
  be unique in that file. `--write` refuses, writing nothing, on any
  citation that does not resolve to exactly one place, so a source edit that
  makes an anchor ambiguous or removes it fails the matrix test instead of
  silently moving a line.
- **Committed Core evidence (HAMCP-571, #584).** Tests and committed
  evidence, with no runtime change: the decision sheet called HAMCP-571
  tests only, and these four data files under `upstream-trust/evidence/`
  are its only other change. Four Core review evidence
  files the signed journal references are committed, and a test pins every
  committed evidence file to the journal. The 2026.9.4 envelope-3 evidence
  (`ed5535b6…`) is held by no branch, and the test lists it as absent.
- **Parity matrix (HAMCP-541, #587).** Tests only. The matrix found the
  native `get_entity` and `get_automation_config` not yet field-equivalent
  to their delegated pairs; #595 moved the Q19 (a) rows to parity (see Known
  limitations for the rest).
- **HAMCP-537 design (#577).** Docs only: design revision 3.

## Known limitations

- **Blueprint refusal is broad (HAMCP-537, Q29 c).** A blueprint instance
  whose blueprint has a withheld visibility declaration is refused as
  `blueprint_refused` even where that declaration cannot change the body.
  HAMCP-584 (2.14) narrows the refusal to declarations that decide a
  substitution.
- **Files as saved (HAMCP-537).** `ha_search` bodies come from the files as
  saved and can differ from the loaded configuration until a reload. The
  design's differential fixtures do not cover blueprints or duplicate
  automation ids; unit tests do.
- **HAMCP-537 review evidence (Q31 a′).** The one Codex round's final
  delta (r3) found R1-01 resolved and no new implementation defect, but its
  read-only sandbox could not run a mutation in a disposable copy. Josh
  accepted that limitation (Q31 a′); the mutation evidence was run by the
  author under both YAML loaders and cross-checked by the orchestrator, and
  the final Cursor integration review ran mutations on the R1-01 guard,
  which the tests caught (acceptance, section 1).
- **Oversized entity state (pre-existing).** `get_entity` returns through
  the structured runner; a state over the 60,000-character reply limit loses
  `data` and is returned as success with no truncation marker. The
  `get_automation_config` equivalent is fixed in this release (Changed).
- **Parity gaps (HAMCP-541).** One new pair-2 gap,
  `loaded_config_served_when_nothing_is_stored`: where nothing is stored
  under the id (a YAML automation), native serves the loaded config and
  ha-mcp 9.2.0 reports the automation not found. The other gaps go to
  HAMCP-582 (Q19 b); the projection counts and pair 2's `success` and
  `action` are accepted gaps (Q19 c). The delegated pairs stay.
- **First-slice residuals (HAMCP-565, HAMCP-576).** The ha-mcp (delegated)
  history route has the same first-slice defect, and it is not fixed here.
  `get_state_runs` keeps its first-slice residual (HAMCP-576, 2.14).
- **Capture total (HAMCP-307).** The 32 MiB capture total is unchanged.
  With 10,000 entities, Core's compact inventory replies alone fit up to
  about 6,680 devices; the configuration reads lower that by an amount not
  measured. Beyond the limit, `capture_automation_baseline` refuses with
  `response_limit`.
- **Integrity coverage (HAMCP-482).** Service and device reference checks
  are not in this release (HAMCP-579, 2.14), nor are itemized template
  dynamic references (HAMCP-580, unscheduled).
- **`entity_category` (HAMCP-578).** `get_entity` does not return it; use
  `list_entity_registry`.
- **Trace watch audit (HAMCP-389).** The `tool_call` audit parameters do not
  record the `drop_snapshots` value; the remove audit row does (HAMCP-585,
  2.14).
- **Stuck watches after a restart (HAMCP-389).** `stuck` needs a new
  `failures_protected` refusal to reappear after Engineering restarts.
- **Audit retention (HAMCP-555).** Records older than `audit.jsonl.1` are
  deleted by the writer and cannot be read.
- **Error-name pin (HAMCP-570).** A future class that reuses an existing
  name does not fail the name-set pin.

## Not in this release

- The native scene list and visibility policy (HAMCP-445, 530), custom-card
  and over-bound automation analysis (HAMCP-430, 487) and the Class B native
  reads: planned for 2.14.
- Service and device checks for every analysis source (HAMCP-579), the
  `get_state_runs` first-slice residual (HAMCP-576), narrowing the blueprint
  refusal (HAMCP-584) and the `drop_snapshots` audit parameter (HAMCP-585):
  2.14 rows.
- A side-effect-free read of UI template helpers (HAMCP-580, unscheduled).
- The held items HAMCP-544, 538, 540 and 529.

## Evidence

**Passed.** Release pull request #598 binds each landed item's merged head,
merge commit and head CI run, and the integration review (acceptance,
section 1). The Evidence tier passed on the final release head 6345f4d9
(base `main` 877824fb) on its second run, 2026-12-01 20:43-21:37 CST:
16,180 tests run once and 21 skipped, in 11 shards, and every other step
passed. `validation.json` sha256
`e59fd3a45fed7a7ac4ac89be01e3091eec547eb294b3a02487c92cde2e483b59`. The
first run, on the same head, failed on one load-sensitive test
(HAMCP-587; acceptance, section 1). Release CI passed on the same head (CI
run 46804148011 and full-tier run 46809757074, Core evidence run
46804148062, Policy locks runs 46804147957 and 46812535543; acceptance,
section 2). The readiness sweep was ready, 3 of 3 (acceptance, section 1).
The exact-version gates (F2) are covered by the version-gate lint in the
Evidence run and in CI (acceptance, section 1).

## Tool catalog

117 tools, or 118 with the optional `ha_config_get_yaml` enabled: 91
Engineering (66 native and 25 canonical) and 26 delegated reads, or 27 with
that tool, with ha-mcp 9.2.0. That is unchanged from 2.4.2-beta.16: no tool
is added, removed or renamed. The 117 comes from `scripts/codex-context.py`
(`expected_connector_total`); the 118 adds the one optional delegated read
and is not counted in code. After upgrading, refresh the connector in the
client to see the changed descriptions, inputs and outputs.

## Rollback

There is no in-place rollback. Recovery is restoring the pre-deploy full
Home Assistant backup, or the VM snapshot, both taken before the deploy.
That returns Engineering 2.4.2-beta.16 with ha-mcp 9.2.0.

- **Target.** Tag `v2.4.2-beta.16`, commit
  7508887230e02f385ab5847f8d076e218bd96c2b, image
  `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-7508887230e02f385ab5847f8d076e218bd96c2b`
  (OCI manifest digest
  `sha256:ce9a8fc7724fd52d55ae4abd0661c1b9191cb1c9542d353f13527e201e011c24`;
  2.4.2-beta.16 acceptance, section 3).
- **Restoring removes** the stored plans and the audit log written under
  `/data` since the backup. Export `get_audit_log` before any restore.
- **In-place downgrade** to 2.4.2-beta.16 is not supported and is unproven.
  CI runs no in-place rollback lane (HAMCP-405, HAMCP-406, restore-first
  recovery).
- **Persisted formats.**
  - No new stored shape. HAMCP-389 leaves the stored watch keys and the
    stored snapshot shape unchanged; its runtime fields are never persisted
    (a test pins it).
  - Audit records written by this release can carry the new optional
    fields (`same_poll_store_evict_count`, `drop_snapshots`,
    `dropped_snapshot_ids` and the `config_files` summary) and closed
    categories instead of class names in client-facing copies. They are
    not migrated in either direction.
  - History-slices cursors are version 2; cursors are per process, so none
    survives a restore or a restart.
  - No add-on option changed; `config.yaml` changes only its version.
- **Safety.** Restoring the backup or snapshot returns Engineering, its
  storage and Home Assistant together to the backed-up state. It also
  reverts every Home Assistant change made since it was taken. Whether to
  restore, and which, is Josh's decision.
