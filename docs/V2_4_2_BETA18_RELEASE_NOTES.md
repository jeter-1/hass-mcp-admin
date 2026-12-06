# Engineering 2.4.2-beta.18 release notes

**Status: released.** Engineering 2.4.2-beta.18 is the 2.14.0 build. It
builds on 2.4.2-beta.17 (the 2.13.0 build, HAMCP-573, #598). Its content
landed through item pull requests into the `release/2.14.0` integration
branch, and these notes describe what landed (HAMCP-590). Release pull
request #627 carried it to `main`.

On 2026-12-02 Josh answered the 2.14.0 decision sheet "Approve sheet as
recommended"; its item A1 names this version declaration.

Acceptance: [`V2_4_2_BETA18_ACCEPTANCE.md`](V2_4_2_BETA18_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.14.0`, created from `main` at
a1d317cb (2.4.2-beta.17), by #603 (merged at b12b244f). The last item pull
request, #624 (HAMCP-530 design note), merged at 0512c1ad on 2026-12-03.
The release docs (#625) merged at 6c2dd0b4, and the R1-H1 disclosure (#626)
merged at e1b7bdb7, the final release head. Release pull request #627
carried e1b7bdb7 to `main`, merged as b63899e9 on 2026-12-03. It was
published the same day: tag `v2.4.2-beta.18`, image digest
`sha256:0b9509d87c0e0560974782f085171f208f54a353b0b80cdcd7c9cb4225a98cd3`
(acceptance, section 3). Josh deployed it, and accepted the installed
release on 2026-12-03 after the installed read-only acceptance (acceptance,
section 4).

## Before you upgrade

- Take a full Home Assistant backup and, on a VM, a snapshot before the
  first start of this release. They are the only way back (see Rollback).
- A client that reads `render_template` as the rendered text must read
  `result`: the reply is now an envelope, for example
  `{"success": true, "result": "2", "template": "{{ 1 + 1 }}"}` where 2.13
  returned `2`. `result` is Core's rendered text, never parsed (HAMCP-592,
  #615).
- A client that reads `get_blueprint` must read the structured envelope:
  `data` is still the file text, now after the strict sanitizer, and
  `path`, `domain`, `name`, `blueprint_metadata`, `inputs` and `config` are
  in `metadata` (HAMCP-592, #623).
- A client that handled the Alarmo refusal `integration_version_unsupported`
  will not see it again: Alarmo inspection reads any release whose replies
  match the reviewed shapes. `source_binding` is `reply_shape_checks`, and
  `adapter_contract_sha256` changes value once (HAMCP-463, #604).
- A client that reads the `entity_dependency_analysis` provider will see
  `direct_ha_api` where an analysis used stored scripts: the stored script
  source is now `stored_native`, read natively instead of through ha-mcp's
  `ha_config_get_script` (HAMCP-592, #621).

## After you upgrade

- Twelve native read-only tools are added: `list_scenes`, `list_labels`,
  `list_categories`, `list_groups`, `list_helpers`,
  `list_dashboard_resources`, `get_assistant_exposure`, `list_zones`,
  `list_todo_lists`, `get_system_health`, `get_overview` and
  `get_script_config`. No tool is removed or renamed, and no delegated read
  retires (Josh, "Qp 1"). Refresh the connector so the client sees the new
  tools and the changed descriptions, inputs and outputs. A client can keep
  its cached tool list until then.
- The new native reads do not apply ha-mcp's opt-in visibility filter. In a
  house with that filter's enforce mode on, they list or count entities the
  delegated twins would refuse (see Known limitations).

## Items

Every item below landed through its own reviewed pull request into
`release/2.14.0`. Register row numbers are not pull request numbers.

| Item | Scope | Pull request |
| --- | --- | --- |
| HAMCP-590 | Version declaration: 2.4.2-beta.18 materialized on `release/2.14.0` | #603 |
| HAMCP-587, 588, 589, 593 | Tests and tooling | #602 |
| HAMCP-156, 575, 580 | Capability-compatibility design; `caller_id` disclosure; UI template helpers as a named gap (docs only) | #601 |
| HAMCP-463 | Alarmo reads bound to reply shapes, not one Alarmo release | #604 |
| HAMCP-596 | `ha_search` counts file items whose id or key was withheld | #605 |
| HAMCP-592 | Class A parity matrices for pairs A1-A9 (tests only) | #606 |
| HAMCP-576, 585, 595, 574 | `get_state_runs` first slice; `drop_snapshots` audit parameter; persisted `stuck`; `approval_effect` | #608 |
| HAMCP-592 | Native entity registry lookup (A1) and floors view (A7) | #610 |
| HAMCP-586 | CI cache and retries for pinned public reads | #611 |
| HAMCP-592 | Native device detail, filters and lookup in `list_devices` (A8) | #612 |
| HAMCP-592 | Native history with statistics, template envelope, services paging (A2, A3, A9) | #615 |
| HAMCP-594 | `view` and `card_path` slices for `get_dashboard_config` | #609 |
| HAMCP-591, HAMCP-445 | Native `list_scenes`, `list_labels`, `list_categories`, `list_groups` | #607 |
| HAMCP-591 | Native `list_helpers` | #613 |
| HAMCP-591 | Native `list_dashboard_resources` and `get_assistant_exposure` | #614 |
| HAMCP-591 | Native `list_zones` and `list_todo_lists` | #616 |
| HAMCP-591 | Native `get_system_health` | #617 |
| HAMCP-592 | Automation trace paging, sections, deduplicate and entity ids | #618 |
| HAMCP-591 | Native `get_overview` | #619 |
| HAMCP-582 | `get_entity` lists, `get_automation_config` enrichment, value-free multi-error validation audit | #620 |
| HAMCP-592 | Native `get_script_config` and native stored script dependency reads | #621 |
| HAMCP-591 | Visibility-filter disclosure per tool; parity re-check (docs only) | #622 |
| HAMCP-592 | `get_blueprint` parsed fields; `data` passes the sanitizer (A6) | #623 |
| HAMCP-530 | Native visibility policy design note (docs only; the policy is not built) | #624 |

The retirement of delegated twins at full parity (sheet B8) did not happen:
Josh chose to keep all nine candidates in 2.14 ("Qp 1"). Section 15.1 of
`docs/HAMCP_591_NATIVE_LISTS_DESIGN.md` records the label, category and
group twins at full parity, with named exclusions (the group twin's
`limit`, `offset` and `next_offset` paging); the other candidates keep
named gaps.
The retirement branch and the per-twin gap lists go to 2.15 (HAMCP-601).
The HAMCP-530 design note (sheet B7) landed as a document only. The
native visibility policy it describes is not built in 2.14; its build is
planned for 2.15.

## Added

- **Native lists (HAMCP-591, HAMCP-445, #607, #613, #614, #616).** Each is
  a read-only native tool with cursor paging:
  - `list_scenes` is the first way a client can list scenes; scene bodies
    stay out.
  - `list_labels`, `list_categories` (scope required) and `list_groups`.
  - `list_helpers` lists the 11 UI (storage) helper types with id, entity
    id and name; stored settings stay out. It does not list `person` or
    config-flow helpers, so `ha_config_list_helpers` stays.
  - `list_dashboard_resources` returns resource URLs without the query
    string, fragment or user information (`url_withheld` says which).
  - `get_assistant_exposure` is per entity; null means nothing is stored,
    not "not exposed".
  - `list_zones` lists zones without coordinates or member ids, with
    occupancy as counts. `zone.home`'s name is returned like every other
    zone's.
  - `list_todo_lists` gives item counts by status; item text is not
    returned.
- **`get_system_health` (HAMCP-591, #617).** The platform summary:
  versions, installation and status flags, and the other domains' names.
  It returns no URLs, dates or error text. Reading it makes Core check that
  it can reach the Home Assistant Cloud and version servers, the same as
  `ha_get_system_health`, which stays for its repair and network sections.
- **`get_overview` (HAMCP-591, #619).** The Core version, entity counts by
  domain and by area, active repair issues and the update entities that
  are on. It returns no location, URL, entity name or state text
  (decisions C8 and B1). `ha_get_overview` stays.
- **`get_script_config` (HAMCP-592, #621).** One script's stored config, or
  its loaded config when nothing is stored, with `config_source`,
  `config_hash` (null with a reason for a loaded or redacted body),
  `category`, and the storage key resolved from the entity registry. It is
  admitted through the existing basic REST and WebSocket read profiles
  (Josh, "QJ a"), which do not attest the script config reads themselves;
  the tool description says so. The registry read runs under the tool's
  own lease; when that is not admitted, `category` is null with
  `enrichment_not_admitted`. `ha_config_get_script` stays.
- **Dashboard slices (HAMCP-594, #609).** `get_dashboard_config` takes an
  optional `view` (a position or an exact path) and `card_path` (a JSON
  pointer inside that view, at most 16 parts). The whole configuration is
  still read, verified and sanitized; both hashes, the redaction counts
  and completeness cover all of it. A slice adds `selection`,
  `configuration_scope` and `view_index`. A selection that names nothing
  is refused as `invalid_request` (`invalid_selection`). Without `view`,
  nothing changes.
- **`approval_effect` (HAMCP-574, #608).** Change plans add
  `approval_effect`, null unless fully approved. It says whether the
  approval still authorizes dispatch under the check for its approval kind
  (apply or rollback) and names the last refused apply. It is decision
  support only: apply makes its own check, and `approval_bundle_state`
  keeps its stored value.

## Changed

- **Entity registry lookup (HAMCP-592, #610).** `list_entity_registry`
  has an exact lookup by `entity_ids` (up to 50) or `unique_id`, returning
  the full registry row with effective area, floor and label names.
  `domain` and `platform` filter list mode exactly. Entity `options` are
  served only from a closed allowlist (display precision and units,
  assistant exposure, switch_as_x); `options_withheld` counts the rest.
- **Floors view (HAMCP-592, #610).** `list_areas(view="floors")` lists
  floors and their areas. Areas with no floor and areas pointing at a
  missing floor are listed separately.
- **Device detail (HAMCP-592, #612).** `list_devices` adds
  `detail_level="full"` (registry fields, labels, config entries, reviewed
  connections and identifiers, entities), exact lookup by `device_id` or
  `entity_id`, and `area_id`, `integration` and `manufacturer` filters.
  Every row now has `integration_type`, `integration_sources`,
  `effective_area_id`, `sw_version` and `via_device_id`.
  `integration=mqtt` includes zigbee2mqtt devices; `integration=unknown`
  returns an empty page. Connections and identifiers outside the reviewed
  HAMCP-319 formats are withheld and counted in `registry_pairs_withheld`.
  A plain `list_devices` cursor keeps its 2.13 binding.
- **History (HAMCP-592, #615).** `get_history` gains a structured reply
  and `source="statistics"`. The plain 2.13 call and its text reply are
  unchanged. Structured refusals are Engineering's structured errors
  (`InvalidRequest` with `field` and `reason`, or `PROVIDER_PROHIBITED`
  for the statistics policy). With no `statistic_types` named, the
  statistics reply lists all six types; each row carries only the types
  its id holds. The statistics default window is the last 24 hours.
  `fields` and `statistic_types` are closed lists. `entity_id` is no longer
  schema-required. If `/config` cannot be read, `home_assistant_timezone`
  is null and the `_local` copies are absent. A row too large for any page
  is skipped and its offset listed in that entity's new `omitted_offsets`,
  with a warning.
- **Template envelope (HAMCP-592, #615).** `render_template` returns an
  envelope (see Before you upgrade).
- **Services paging (HAMCP-592, #615).** `list_services` keeps the default
  of the first 50 services and all its 2.13 keys, and adds paging (up to
  200), `query`, `detail_level` (default `full`), `service_fields` and
  `fields`. A service too large for any page is skipped and named in the
  new `omitted_services`. When a page has no room for even one row or
  service beside the envelope, `get_history` and `list_services` fail with
  `page_exceeds_response_limit` instead of returning a page whose
  `next_offset` repeats its own offset.
- **Automation traces (HAMCP-592, #618).** `list_automation_traces` and
  `get_automation_trace` accept an automation entity_id, which costs one
  read-only entity registry read. `list_automation_traces` pages (`limit`
  1-100, default 100; `offset`; `order` newest or oldest) and adds
  `total_available`, `has_more`, `offset`, `order` and `automation_id`.
  `get_automation_trace`'s full view accepts `sections` and `deduplicate`.
  Core sends no logbook entries in `trace/get`, so `logbook` selects
  nothing.
- **`get_entity` lists (HAMCP-582, #620).** `get_entity` reads a list of up
  to 50 entity_ids, with `fields` and `attribute_keys` projections. A list
  where no id exists fails `entity_not_found`, naming the ids.
- **`get_automation_config` enrichment (HAMCP-582, #620).** It adds
  `config_hash` (null with a reason for a loaded or redacted body), the
  entity registry row, category, references and related items, and
  resolves a storage id to its entity_id. These reads run under the tool's
  own lease, adding `core.basic_websocket_read` and
  `core.non_device_registry_read` to what the tool uses; when that is not
  admitted they are null with `enrichment_not_admitted` and the config is
  still returned. Cost: up to 3 extra read-only WebSocket frames per read.
- **`get_blueprint` (HAMCP-592, #623; Josh, "QN 1").** It serves the
  parsed fields in `metadata` (see Before you upgrade). `!secret` names
  stay in `data`; a name is not a value, and the parsed fields show `None`
  for it. If the sanitizer's scan of the file text fails, `data` is
  `"[REDACTED:sanitization_failure]"` and a warning says unsafe fields were
  replaced. A known secret written as an unquoted number is redacted in
  the parsed fields. Refusals and not-found are unchanged.
- **Script dependency reads (HAMCP-592, #621; Josh, "QI approve").**
  Dependency analysis reads stored scripts natively, labelled
  `stored_native` with provider `direct_ha_api`, instead of through the
  upstream gateway. An analysis that used both loaded and stored scripts
  reports provider `direct_ha_api` alone; the source counts still tell
  them apart. The stored script read no longer refuses a body the
  sanitizer would redact (Josh, "QL a"); such a body is analyzed. A value
  the exit sanitizer would change leaves as a digest; an ordinary
  reference is returned unchanged (limits: see Known limitations). Cost: one extra read-only WebSocket frame
  per call, plus `script/config` for a YAML script.
- **Alarmo (HAMCP-463, #604).** Alarmo inspection no longer requires
  Alarmo 1.10.19. Identity checks are unchanged: a manifest, config-entry
  or Alarmo-entity reply that does not fully match still refuses the
  inspection. `observed_manifest_version` shows the installed version, or
  `unrecognized`. A reply with the wrong top-level shape makes only that
  read unavailable (`malformed_response`).
- **`ha_search` (HAMCP-596, #605).** `not_searched` adds
  `body_id_withheld`: the number of automation and script file items whose
  id or key was withheld (counted in items; `body_not_read` counts
  entities). Such an item is still never tied or shown. A reply whose only
  gap is such an item is now `partial`.
- **Audit (HAMCP-585, HAMCP-594).** The `tool_call` audit row for trace
  snapshot tools records `drop_snapshots` (#608). `get_dashboard_config`
  rows record `view` and `card_path`, null when absent or invalid; a
  refused read's row also records `url_path` when the provider's canonical
  check accepts it, else null (#609; Q-E2).

## Fixed

- **Security: multi-error validation audit (HAMCP-582, #620; Josh, "QH
  a").** A tool call refused with more than one input validation error
  (for example two bad fields) wrote the raw caller arguments into the
  audit record, because only the single-error wording was recognized as a
  validation refusal. Both are now audited with field names only. The leak
  shipped in earlier releases; audit records written before the upgrade
  are not rewritten.
- **Security: dependency analysis exit (HAMCP-592, #621; Josh, "QM 2").**
  `entity_dependency_analysis` returned a configuration path and a
  blueprint input name built from a script body's mapping keys without
  sanitizing them, so a secret-like key could appear in its output. This
  was pre-existing for loaded scripts and, with the native stored read,
  also applied to stored scripts. Those values, the script call graph's
  path evidence and the dynamic-reference warning path now leave through
  the strict sanitizer; a value it would change is shown as a `sha256:`
  digest. The entity is still reported. The exit check itself has no
  known secrets and no length bound; see Known limitations.
- **Security: `get_blueprint` raw file text (HAMCP-592, #623).** The
  blueprint file's raw text was returned, so a credential written in the
  file was returned as is. The file now passes the strict sanitizer before
  it leaves, and such a value is replaced by a `[REDACTED:...]` marker. A
  clean file is returned byte-identical.
- **`get_state_runs` first slice (HAMCP-576, #608).** A state change
  stamped exactly 1 ms before the window start is no longer missed. It
  costs one extra read at the window start.
- **Persisted `stuck` (HAMCP-595, #608).** A trace watch's `stuck`
  survives a restart and the one-hour window. The new `stuck_basis` says
  why; a store read error reports not stuck.

## Merge and CI

- **Version declaration (HAMCP-590, #603).** The version is materialized
  once on `release/2.14.0`, with no runtime change.
- **CI cache and retries (HAMCP-586, #611).** CI and Core evidence fetch
  their pinned public source tarballs through a digest-verified, exact-key
  cache, with authenticated reads that retry on 429 or 5xx. Digest-pinned
  image pulls retry up to 4 times within 15 minutes. TLS failures and
  other 4xx fail at once. One new pinned action, `actions/cache` v6.1.0.
  No change to permissions, secrets or triggers, and nothing in the add-on
  runtime.

## Tests and design only

- **Readiness sweep (HAMCP-588, #602).** The sweep prefers the head's
  full-tier `ci.yml` run, and `--contract-run <id>` can name it.
- **Dashboard risk rows (HAMCP-593, #602).** Tests prove the E032 closure
  per row and card shape; no runtime change. HAMCP-587 and HAMCP-589 are
  test-only.
- **Parity matrices (HAMCP-592, #606).** Tests only: field matrices for
  the nine Class A pairs. The native read pull requests flipped their rows
  to parity as they landed.
- **Capability-compatibility design (HAMCP-156, #601).** Docs only. The
  build is planned for 2.15. Admission basis B and read-only scope C are
  decided ("QC B+C"); the supersession of ADR-007 and the registry
  exact-version rule still need Josh's word at the 2.15 build.
  *(Annotation, 2.15.0: Josh gave that word on 2026-12-04, "Q3 156 replaces it,
  close it", and revised the write scope to read-back writes (D2). See
  [ADR-025](architecture/ADR-025-CAPABILITY-BASED-CORE-COMPATIBILITY.md). This
  note is unchanged history.)*
- **`caller_id` (HAMCP-575, #601).** Docs only: `caller_id` in audit
  records is a hash of the client address. Every client behind the same
  relay peer, such as the Nabu Casa path, shares one value and one
  rate-limit bucket. External approval does not use it.
- **UI template helpers (HAMCP-580, #601).** Docs only: they are counted,
  not read, and reported as the named gap `ui_template_helpers_not_read`.
- **Visibility disclosure (HAMCP-591, #622).** Docs only: the per-tool
  visibility-filter list (design section 15.2) and a parity re-check.
- **Visibility policy design note (HAMCP-530, #624).** Docs only:
  `docs/HAMCP_530_NATIVE_VISIBILITY_POLICY_DESIGN_NOTE.md` records the
  native reads' current visibility behavior, the gap to ha-mcp's filter,
  the open choices for Josh and a recommended 2.15 build plan. It decides
  nothing, and nothing in it is built in 2.14.

## Known limitations

- **Numeric and boolean known secrets (Josh, "QO 1").** The shared
  sanitizer returns numbers and booleans without reading them
  (pre-existing, every tool). A known secret that YAML or JSON reads as a
  number or a boolean therefore passes through it unredacted. #623 fixes
  this for `get_blueprint`'s parsed fields only. If a known secret were
  literally `true` or `false`, that word would still appear in existing
  envelope flags (`success`, `source_coverage[].upstream_attempted`).
  2.15 is planned to fix the class and refuse at startup an access secret
  made only of digits or equal to `true` or `false` (HAMCP-605).
- **Dependency analysis exit (Josh, "3 and then in 2.15 do the recommendation from 2").** The exit sanitizer added by
  #621 ("QM 2") checks configuration paths, blueprint input names, call
  graph path evidence and the dynamic-reference warning path against the
  fixed secret patterns only. It is not given the access secret or the
  Home Assistant token, and it has no length bound. The tool's final
  reply screen checks both of those secrets and withholds a value that
  contains either one. An oversized path, and a secret other than those
  two that matches no screen rule, can still leave
  `entity_dependency_analysis` unchanged. Found by the 2.14 integration
  review (finding R1-H1); the #626 review found the final reply screen's
  withhold of the Home Assistant token. Josh accepted it for 2.14; 2.15 is
  planned to give these exits both secrets and a length bound
  (HAMCP-607).
- **Visibility filter (HAMCP-591, #619, #622).** Every new native read
  ignores ha-mcp's opt-in visibility filter, so hidden entities are listed
  or counted. In particular, `list_labels` and `list_categories` return
  label and category text even when it names a hidden entity id; under
  enforce, the delegated twin refuses such a reply (Josh, "QV 1"). The
  HAMCP-530 design note (#624) recommends a native visibility policy; the
  policy is not built in 2.14, and its build is planned for 2.15.
- **Text fields.** A label's `color` and a dashboard resource URL's host
  are returned as text (#622, Cursor r2).
- **`get_blueprint` (#623).**
  - `used_by` is not served; a warning says so (RCG-095, HAMCP-601).
  - The tool description still says it reads the raw YAML source; `data`
    is the sanitized file text. The description is a pinned public
    descriptor, left for a later descriptor pull request.
  - A numeric secret in a different spelling (underscores, hex) stays in
    `data` as file text, as before; the canonical value never appears.
  - A clean file containing `"\n... [truncated]"` returns
    `data` = `"[REDACTED:redaction_marker_collision]"` with
    `blueprint_parse_failed`.
  - The whole file is served in `data` up to about 58,575 characters
    (about 58,821 at 2.4.2-beta.17 for the same synthetic file), because
    the new fields take room beside it. The reply's outer bound is
    unchanged: above that size, `data` is omitted and the read is reported
    partial, as at 2.4.2-beta.17. A cut can end inside a redaction marker;
    no secret bytes are served.
  - The whole-file sanitize has no time bound.
- **Debug logging (pre-existing, #620 Cursor r1).** When the process root
  logger is at DEBUG, `sse_starlette` logs every SSE body, including
  successful results. The add-on's `log_level` option sets Engineering's
  own logger, not the process root (`logging_config.py`).
- **Parity gaps.** Apart from the label, category and group reads (design
  section 15.1: full parity with named exclusions), the B8 candidates keep
  named gaps against their delegated twins (paging limits, caps, ordering,
  envelope, guidance text, script trace ids, and others); they are recorded
  on HAMCP-601 for 2.15.
  The engineering envelope and `guidance_text` gaps stay open for Josh
  [JOSH].
- **Dashboard risk (HAMCP-593).** A switch tile's default icon toggle and
  a tile with a `toggle` card feature are not flagged; a bare lock id in a
  glance or heading card gets no display-only finding. One class fix is
  planned for 2.15 (HAMCP-345).
- **Script config attestation (#621).** Neither read profile attests the
  script config routes `get_script_config` uses.
- **`list_devices` cursors (#612).** A cursor minted with a filter, lookup
  or `detail_level="full"` does not open after a rollback to 2.13.
- **Two equivalent mutants (#620).** Two sentinel mutants in the
  `get_automation_config` enrichment are equivalent: the refused reply
  fails closed through `_entity_malformed`.
- **Process.** `heavy-admit`'s owner count does not include Cursor review
  units, so one session briefly ran two heavy units (#609).

## Not in this release

- The native visibility policy itself (HAMCP-530): only its design note
  landed (#624); the build is planned for 2.15.
- The retirement of delegated twins (sheet B8; Josh, "Qp 1"): all nine
  candidates stay; the retirement branch and the per-twin gap lists go to
  HAMCP-601.
- Moved to 2.15: personal-data fields of the native zone, to-do and
  overview reads (HAMCP-599), the full assistant exposure list
  (HAMCP-600), the remaining parity gaps of the delegated twins that stay
  (HAMCP-601), per-client caller identity (HAMCP-602), the HAMCP-156 build
  (HAMCP-603), the dashboard risk class fix (HAMCP-597), HAMCP-584, the
  HAMCP-596 internal tie (HAMCP-598), HAMCP-487, HAMCP-579 and the
  numeric-secret class fix (HAMCP-605), and the dependency analysis exit
  secrets and bound (HAMCP-607). HAMCP-564 is parked.

## Evidence

**Passed.** Release pull request #627 binds each landed item's merged head,
merge commit and head CI run, and the integration review (acceptance,
section 1). The Evidence tier passed on the final release head e1b7bdb7
(base `main` a1d317cb), 2026-12-03 16:25-17:21 CST: 17,203 tests run once
in 11 shards, 21 skipped, 2 expected failures and 0 failures, and every
other step passed. `validation.json` sha256
`97e50322865939411ba6ae965c7fe36d5afe2428d61b70518eca716cd652f686`. Release
CI passed on the same head (CI run 47226677335 and full-tier run
47242953701, Core evidence run 47226677595, Policy locks run 47226677349;
acceptance, section 2). The readiness sweep was ready, 3 of 3 (acceptance,
section 1).

Two observations from the release, neither a failure of this release:
- **Descriptor growth.** With the 12 new tools, the provider matrix
  renders 47,334 of its 56,000-character budget, with nothing omitted
  (integration review r1).
- **An order-dependent test.** In `tests/test_hamcp191_shared_sanitizer.py`,
  `test_dependency_snapshot_record_survives_for_analysis` failed once, in
  one CI shard order on a6ad5740. No module that leaks state into it has
  been identified.

## Tool catalog

129 tools, or 130 with the optional `ha_config_get_yaml` enabled: 103
Engineering (78 native and 25 canonical) and 26 delegated reads, or 27 with
that tool, with ha-mcp 9.2.0. That is 12 native tools more than
2.4.2-beta.17 (117); no tool is removed or renamed and no delegated read
retires. The 129 comes from `scripts/codex-context.py`
(`expected_connector_total`); the 130 adds the one optional delegated read
and is not counted in code. After upgrading, refresh the connector in the
client to see the new tools.

## Rollback

There is no in-place rollback. Recovery is restoring the pre-deploy full
Home Assistant backup, or the VM snapshot, both taken before the deploy.
That returns Engineering 2.4.2-beta.17 with ha-mcp 9.2.0.

- **Target.** Tag `v2.4.2-beta.17`, commit
  db4555ad3db8a2daba356cc7bf29183f9f1c0dbd, image
  `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-db4555ad3db8a2daba356cc7bf29183f9f1c0dbd`
  (OCI manifest digest
  `sha256:04cc8dee86c9e3f8f07cd1adc7289958398758ce1d792300772b625c3dc0592e`;
  2.4.2-beta.17 acceptance, section 3).
- **Restoring removes** the stored plans and the audit log written under
  `/data` since the backup. Export `get_audit_log` before any restore.
- **In-place downgrade** to 2.4.2-beta.17 is not supported and is
  unproven. CI runs no in-place rollback lane (HAMCP-405, HAMCP-406,
  restore-first recovery).
- **Persisted formats.**
  - No new stored shape. HAMCP-595 reads the existing persisted watch
    index and snapshot records; HAMCP-574's `approval_effect` is computed
    on read and not stored. Alarmo inspection snapshots are held in memory
    only and expire after five minutes.
  - Audit records written by this release can carry the new optional
    fields (`drop_snapshots` on trace snapshot `tool_call` rows; `view`,
    `card_path` and `url_path` on `get_dashboard_config` rows). They are
    not migrated in either direction.
  - `list_devices` cursors minted with the new inputs do not open on
    2.4.2-beta.17.
  - No add-on option changed; `config.yaml` changes only its version.
- **Safety.** Restoring the backup or snapshot returns Engineering, its
  storage and Home Assistant together to the backed-up state. It also
  reverts every Home Assistant change made since it was taken. Whether to
  restore, and which, is Josh's decision.
