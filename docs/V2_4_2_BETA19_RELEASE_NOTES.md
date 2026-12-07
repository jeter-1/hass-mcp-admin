# Engineering 2.4.2-beta.19 release notes

**Status: released.** Engineering 2.4.2-beta.19 is the 2.15.0 build. It
builds on 2.4.2-beta.18 (the 2.14.0 build, HAMCP-590, #627). Its content
landed through item pull requests #629-#651 into the `release/2.15.0`
integration branch, and release pull request #652 carried it to `main`.

On 2026-12-05 Josh answered the 2.15.0 decision sheet "All as recommended";
its item A1 names this version declaration.

Acceptance: [`V2_4_2_BETA19_ACCEPTANCE.md`](V2_4_2_BETA19_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

Released. #652 merged on 2026-12-06 as `main`
cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c, and the publish workflow published
it the same day: tag `v2.4.2-beta.19`, image
`ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c`
(OCI manifest digest
`sha256:661f3f4fea51cdc3f62abdcd31155f4d93e145425972cb3dd95ed4636dcda519`)
and a GitHub pre-release (acceptance, section 3). Josh deployed it and
accepted the installed release on 2026-12-06 (acceptance, section 4).

This release did not lift the hold on Home Assistant Core 2026.12.0,
ha-mcp 9.4.0 or the ha_mcp_tools component. After acceptance, Josh updated
Core alone to 2026.12.0, and Engineering kept working on it without a
restart (acceptance, section 4, HAMCP-156 check). ha-mcp 9.4.0 and
ha_mcp_tools stay held; ha-mcp stays on 9.2.0 until 2.16.0 removes it.

## Before you upgrade

- **All-digit access secret (HAMCP-605).** Engineering refuses to start
  when `access_secret` is only digits. An install with an all-digit secret of
  24 or more characters fails at startup with that message until the owner
  sets a secret with at least one non-digit character.
- **Personal data in three reads (HAMCP-599).** `list_zones` now returns
  zone coordinates and the ids of each zone's persons and device trackers;
  `list_todo_lists` returns the text of up to 15 items per list;
  `get_overview` returns the location name, time zone and language. In
  beta.18, `list_zones` returned counts only.
- **New tool.** `list_assistant_exposure` is new. Refresh the connector in
  the client after upgrading to see it.
- **New Core reads.** `GET /services` (integrity service checks),
  `GET /states/input_text.<id>` after an `input_text` settings update, and
  `config/entity_registry/get_entries` (the exposure list). All are reads.
- **Changed fingerprint.** The default integrity query's
  `query_fingerprint` changes, because it hashes the finding-type list; a
  fingerprint saved before the upgrade does not match.
- **Governed plans prepared before the upgrade.** Rolling back or resuming
  one whose target has a configuration path longer than about 109 bytes is
  refused (see Known limitations, HAMCP-609).

## Items

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-603 | HAMCP-156 build: capability-based compatibility for Core reads and readback-verified writes | landed: PR1 #636, PR3 #644, PR4 #643, PR5 #649; PR2a and PR2b dropped; checked installed on Core 2026.12.0 |
| HAMCP-609, HAMCP-487 | Dependency analysis stops at the analysis bounds; over-bound location context | landed (#642) |
| HAMCP-610 | Trace watch expiry notice | landed (#640) |
| HAMCP-611, HAMCP-504 | Disclosure that Core keeps only the last 5 runs of an automation nobody watches, with a one-step watch hint | landed (#646) |
| HAMCP-612 | Apply verifier depth raised; the single and list forms Core accepts are accepted, with exact readback | landed (#639) |
| HAMCP-579 | Integrity analysis states its coverage gap in replies and adds service checks | landed (#648, #650) |
| HAMCP-607 | Dependency analysis digests any exit value over 512 bytes | landed (#638) |
| HAMCP-614 | `render_template` and automation/script write rejections show Core's reason | landed (#645) |
| HAMCP-600 | Native assistant exposure list | landed (#634) |
| HAMCP-599 | Native personal-data reads for zones, to-do items and the overview | landed (#641) |
| HAMCP-584, HAMCP-598 | Blueprint visibility refusal narrowed; search tie for a withheld automation | landed (#633, #635) |
| HAMCP-615 | Audit export in one step with a checksum | landed (#637) |
| HAMCP-602 | Session label marked non-authoritative | landed (#631) |
| HAMCP-605 | Startup refusal of an all-digit access secret (the sanitizer class fix for numbers and booleans is not in this build) | landed (#630) |
| HAMCP-597 | Dashboard risk warning for a tile with a `toggle` card feature (gap 2) | landed (#632) |
| HAMCP-626 | `list_change_plans` builds only the rows a page holds | landed (#647) |

HAMCP-608 (#629) declared the version. PR2a (the nine fail-open guards) was
dropped by Josh's "Drop it" (D12); PR2b (ha-mcp capability admission) left
with the ha-mcp 9.4.0 work (D11, "Yes x 2").

Not in this build:
- ha-mcp 9.4.0 admission and the ha-mcp parts of the read-provider gates
  (ha-mcp stays on 9.2.0 until 2.16.0 removes it);
- the nine delegated fail-open guards;
- the HAMCP-605 sanitizer class fix for numbers and booleans; the 2.15.0
  decision kept HAMCP-605 to the startup check;
- integrity device checks (HAMCP-579), the background trace failure sweep
  (HAMCP-611), the other write-rejection sites (HAMCP-614) and default icon
  toggles on dashboards (HAMCP-597 gap 1), all planned as 2.16 rows;
- HAMCP-601 (delegated-twin retirement and the remaining parity gaps) and
  the HAMCP-530 visibility-policy build. The beta.18 notes assigned both to
  2.15; the approved 2.15.0 decision sheet does not include them.

## What changed

- **Core admission by capability (HAMCP-603, #636, #649; ADR-025).** A Core
  version the signed journal does not list is admitted per capability on its
  own checks (`verified_capability_checks`), but only while the signed
  registry is fresh; an expired, stale or never-fetched registry admits
  nothing that way. A signed denial, revocation or hold of the exact version
  still wins. ADR-025 supersedes ADR-007's exact-version rule (D3). A signed
  entry whose reference differs from the compiled profile is treated as no
  reference, and health shows `signed_reference_stale` (D13). When no profile
  is selected for a device-dependent delegated tool, the route is refused
  with `ha_mcp_child_device_contract_unproven`, also on a revoked, denied or
  unobserved Core. The version-gate lint (HAMCP-456) checks the allowlist.
  Installed on 2026-12-06, it admitted the unlisted Core 2026.12.0 this way
  after Josh updated Core, with no Engineering release or restart; reads and
  one governed write with its revert passed (acceptance, section 4,
  HAMCP-156 check). That is the outcome the HAMCP-156 design asked for.
- **Dashboard frontend fallback (HAMCP-603 PR3, #644).** For a Core newer
  than the reviewed ones, dashboard analysis uses the frontend profile of the
  newest listed release at or below it. The report header gains two optional
  keys, `frontend_profile_basis` (`exact`, `newest_reviewed_at_or_below` or
  `none_reviewed`) and `frontend_profile_core` (D22). This is a public output
  schema change: a client that rejects unknown header keys must accept them.
- **`input_text` state readback (HAMCP-603 PR4, #643).** An `input_text`
  settings update reads the entity's state back once. Only its status and
  length are used; the value never reaches evidence, logs or errors. A new
  client error, `StateReadbackIncomplete`, reports an unreadable state.
- **Dependency analysis (HAMCP-609, HAMCP-487, #642; HAMCP-607, #638).** An
  exact obligation's over-bound path context is digested
  (`configuration_path:sha256:...`) instead of becoming a coverage failure,
  and a coverage failure names the bound that fired instead of
  `unclassified`. A body-derived path or blueprint input name over 512 bytes,
  or one containing the configured Home Assistant secret, is returned as its
  `sha256:` digest.
- **Trace watches (HAMCP-610, #640; HAMCP-611, HAMCP-504, #646).**
  Trace-family replies carry `watch_notice` while any watch on the server is
  in its warning window (now at least 48 h) or has lapsed. The notice is
  server-wide: it lists up to 10 such watches, whichever automation the call
  names. With
  `approval_notification_service` configured, a short fixed-text push goes
  out once per watch per window and once on lapse. `list_automation_traces`
  adds `retention.watch` (see Known limitations).
- **Apply verifier (HAMCP-612, #639).** Automation verification (plan
  preflight and readback) accepts action blocks nested up to eight levels, up
  from four, and the single-step and list forms Core accepts, with exact
  readback.
- **Integrity (HAMCP-579, #648, #650).** Replies state the coverage gap in
  `explicit_limitations`. Literal service names are checked against Core's
  service list: new finding type `missing_service_reference` (with
  `target_service`), a `service_name_check` block on every page and a new
  `findings_by_type` key.
- **Core's reason on rejections (HAMCP-614, #645).** A refused
  `render_template` and a rejected automation/script configuration write
  (HTTP 400) state Core's message. On Core 2026.12.0, a rejected automation
  or script configuration write also carries its `errors` entries with path
  and code; a refused template carries the message only.
- **Assistant exposure list (HAMCP-600, #634).** New read-only, paged tool
  `list_assistant_exposure`.
- **Personal-data reads (HAMCP-599, #641).** See "Before you upgrade". The
  trust profile ids of `list_zones`, `list_todo_lists` and `get_overview` are
  now `-v2`; schema and policy ids are unchanged.
- **Blueprint and search (HAMCP-584, #633; HAMCP-598, #635).** A blueprint
  item with a withheld visibility declaration is read when the substituted
  configuration does not depend on it. A withheld declaration is never
  evaluated as written, so neither the outcome nor its cost reveals whether
  an input equals a known secret. Configuration search shows an automation or
  script id and alias unless the global sanitizer changes it; a credential
  word alone no longer withholds it (D17).
- **Audit (HAMCP-615, #637; HAMCP-602, #631).** `get_audit_log` gains
  `export=true`: the whole log as cursor-chained pages, each with its export
  id, page number and the sha256 of its rows; the last page carries
  `records_total` and the sha256 of all pages. An optional `X-Session-Label`
  header is recorded as `session_label` with
  `session_label_authoritative: false`.
- **Dashboard toggle feature (HAMCP-597, #632).** A dashboard plan that adds
  a `toggle` feature to a light or switch tile shows a toggle finding and
  requires elevated review. It is a warning, not a refusal.
- **Change plan listing (HAMCP-626, #647).** `list_change_plans` builds the
  public view once per row and only the rows a page can hold.

## Owner decisions in this build

Josh's words are quoted exactly, as recorded in the 2.15.0 decision record.
- D3, 2026-12-04, "Q3 156 replaces it, close it": ADR-007's exact-version
  rule is superseded (ADR-025).
- D8, 2026-12-04, "Q5b a now b later.": the session label ships marked
  non-authoritative; per-client authentication is a later row (HAMCP-616).
- D10, 2026-12-05, "All as recommended": the decision sheet, including the
  protected files it names.
- D11, 2026-12-05, "Yes x 2", and D12, "Drop it": ha-mcp stays on 9.2.0 and
  its 9.4.0 work leaves 2.15; PR2a is dropped.
- D13, 2026-12-05, "1 QC yes 2. No": a stale signed reference is treated as
  no reference; holds stay version-level.
- D16, 2026-12-05, "1 merged 2. 584 a 3.  600 files yes 4. Pr4 files yes":
  a third Cursor round for #633 and the named files for HAMCP-600 and PR4.
- D17, 2026-12-05, "598 d", D18, "598 codex yes 612 i", and D20,
  "R4 a r5 a": search option D for HAMCP-598, the single and list forms for
  HAMCP-612, and #635 merged as an owner-accepted exception (see Known
  limitations).
- D19, 2026-12-05, "598 - how does that happen, you making this  mistake? 599 a
  612 b Pr4 runtime yes", and D21, "641 entries yes": the named files for
  HAMCP-599, HAMCP-612 and PR4.
- D22, 2026-12-05, "Pr3 a": the two dashboard report header keys.
- D23, 2026-12-05, "1. What your of pre upgrade changes 2.  A 3. Yes 4.  Done":
  #636 merged as an owner-accepted exception (see the acceptance, section 1),
  and `errors.py` for #643.
- D24, 2026-12-05, "1. 642 3 2. 626 a", and D25, "1. 626 time yes 2. 645 a":
  the HAMCP-609 refusal of older plans, HAMCP-626's budget, and HAMCP-614
  shipped without the F3 path.
- D26, 2026-12-05, "584 edge yes": the HAMCP-584 edge refusal.
- D27, 2026-12-05, "A", D28, 2026-12-06, "579 a", D29, "579 1,  analysis a",
  and D30, "579 plumbing yes": HAMCP-579 service checks, their files and the
  `service_name_check` block.
- D31, 2026-12-06, "Pins c": write admission on capability checks for 2.15.

## Known limitations

- HAMCP-612: a plan that only rewrites an action list as a single step (or
  back) shows "Changed action steps"; the call and its safety level are
  unchanged. HAMCP-625 tracks the fix for 2.16.0.
- HAMCP-599: each to-do list returns up to 15 items, and fewer
  when their text is large (at most 30,000 JSON bytes per list). A deployment
  that lowers `response_size_limit` below about 35,000 can still leave out a
  list with maximal item text, named in `omitted_ids`. How much a redaction
  marker expands item text is not proven bounded.
- HAMCP-609: the digest of dropped values joins them with U+001F, as earlier
  releases did, so two different dropped sets can share a digest only when a
  dropped configuration value itself contains that control character.
- HAMCP-609, HAMCP-487: after the upgrade, rolling back or resuming a
  governed plan prepared before the upgrade is refused with
  `EXECUTION_TASK_STORAGE_ERROR` when the plan's target has a configuration
  path longer than about 109 bytes. The refusal fails closed and changes
  nothing. Josh accepted this on 2026-12-05 ("1. 642 3 2. 626 a"); for this
  release it replaces HAMCP-487's goal of leaving stored prepared-task hashes
  unchanged.
- HAMCP-614: automation and script applies through the F3 path do not show
  Core's reason yet; `render_template` and the legacy receipt path do. Scene
  configuration and configuration deletion are unchanged. Josh accepted this
  on 2026-12-05 ("1. 626 time yes 2. 645 a"). HAMCP-618 tracks the F3
  change for 2.16.0.
- HAMCP-584: a blueprint item is also refused when a withheld visibility
  declaration reads an input that its visibility can hide (a declaration of
  its own other than `true`, or a section condition), even where the item
  would have been shown. Nothing is lost against beta.18, but fewer items are
  read in this case than the rest of HAMCP-584 allows. Josh accepted this on
  2026-12-05 ("584 edge yes").
- HAMCP-598: an inline literal secret in an ordinary body field, neither a
  configured known secret nor pattern-matched, stays searchable;
  `get_automation_config` and `get_script_config` already return the same
  literal. `secrets.yaml` is not opened. `body_id_withheld` counts a repeated
  withheld key once; the count is static and no client input changes it.
  Josh accepted both on 2026-12-05 ("R4 a r5 a"). HAMCP-624 covers
  secret-value scrubbing for every read in 2.16.
- HAMCP-603 (PR1, #636): on a Core that is not listed and not held, with a
  fresh signed registry, integration reload, add-on restart and Home
  Assistant restart are admitted on capability checks, not on an exact Core
  version pin; each still needs an approved plan. Backup stops only because
  ha-mcp 9.2.0 holds it. Notify has no Core version pin; it never had one. A
  held or revoked Core gets no admission. Josh accepted this on 2026-12-06
  ("Pins c"); for 2.15 it replaces the decision sheet's O5, which kept an
  exact-version pin on notify, backup creation, reload and the two
  restarts. HAMCP-630 decides for 2.16.0 whether these operations need a
  Core version pin at all, and how.
- HAMCP-603 (PR5, #649): Core admission is by capability (ADR-025). With a
  fresh signed registry, a Core version that has no exact authority gets each
  capability whose own checks pass (`verified_capability_checks`); a signed
  denial or revocation of the exact version still wins. The checks prove
  shape, not meaning: see "Core 2026.12.0 changes to disclose". A Core
  admitted this way has no recorded source commit or image digest; compiled
  exact authority and signed references keep theirs. Digesting real responses
  (HAMCP-604) is superseded and not built.
- HAMCP-603 (PR3, #644): the frontend build a newer Core actually pins was
  not reviewed. Its default controls (inferred card actions, helper rows,
  call-service rows, header toggle) are reported from the 20261028.8 profile
  and could differ from what that frontend creates. A Core older than
  2026.11.0, or a version that is not a plain `YYYY.M.P`, keeps the defaults
  off with `source_gate_pending`. The older header descriptions in
  `TOOL_AUDIT.md`, `docs/SECURITY.md` and earlier release notes list only
  `frontend_commit` and `default_rules_applicable`.
- HAMCP-603 (PR4, #643): Engineering does not evaluate an `input_text`
  `pattern`. An unknown state passes with the diagnostic code
  `runtime_value_cleared`, unless the new `initial` is set and fits min/max.
- HAMCP-579 (service checks): integrity replies gain the finding type
  `missing_service_reference` and a `service_name_check` block on every page
  (Josh, 2026-12-06, "579 plumbing yes"), so a compact reply can need one
  more page. Engineering now reads Core's service list (`GET /services`). The
  default query's `query_fingerprint` changes, because it hashes the
  finding-type list; a fingerprint saved before the upgrade does not match.
  `documents["yaml_script"]` now counts every YAML script, and the new
  `documents["yaml_script_shadowed"]` counts those the script reader also
  holds.
- HAMCP-579 (service checks): once any source drops a service reference at
  the reference cap, every source with documents reports `bounded` instead of
  `checked`; the stored references are still checked. Dynamic, malformed or
  ambiguous service names are reported as not checkable. Device ids
  (HAMCP-619, 2.16.0), entity-level template action keys and blueprint
  scripts without `sequence` are not checked.
- HAMCP-611, HAMCP-504 (#646): `list_automation_traces` adds
  `retention.watch` only when the automation is watched, or when its run ring
  is full and it is not watched; other replies are unchanged. For a full ring
  nobody watches it states that older runs may already be gone and, for a
  stored automation id, offers `set_automation_trace_watch` as a suggestion
  only; the server runs nothing. For a watched automation, `ring_full` uses
  the ring size the watch read from the automation's config. This state is in
  memory only and resets on a restart: until the next watch poll or watch
  change, `watched` is `null` and a watched automation reports
  `ring_size_source: assumed_default`. HAMCP-504's persisted run counter is
  not in this build, and Engineering does not tell whether an unwatched
  automation's failure has already rotated out (HAMCP-617, 2.16).
- HAMCP-610: a restart may repeat a watch warning push. Without
  `approval_notification_service` nothing is pushed.
- HAMCP-615: export state is in memory (8 live exports, 900 s idle). A
  restart or expiry gives a stale-cursor reply and the caller starts a new
  export.
- HAMCP-602: `session_label` is client-supplied, not an identity; do not use
  it to decide who did something. A value that does not fit the pattern is
  ignored.
- HAMCP-600 (#634): the new read-only, paged tool `list_assistant_exposure`
  raises the static tool count from 103 to 104. It reads only the entity
  registry (`config/entity_registry/list`, then one
  `config/entity_registry/get_entries` read per listed entity) and never sends
  `homeassistant/expose_entity/list`. So a legacy YAML-only exposure is not
  read and an entity without a registry entry is not listed; every page says
  so (`legacy_yaml_exposure: not_read`,
  `entities_without_registry_entry: not_listed`). It needs the Core
  capabilities `core.basic_websocket_read` and
  `core.non_device_registry_read`.
- HAMCP-626: `list_change_plans` stops building rows after about 2 seconds
  and returns a shorter page with `page_limit_reason` set to the new value
  `"time_limit"`; follow `next_cursor` for the rest. The work still runs on
  the event loop, so one slow row can still hold it briefly; HAMCP-628 tracks
  moving it off the loop for 2.16.0.

## Core 2026.12.0 changes to disclose

These are Home Assistant Core 2026.12.0 changes, recorded by independent
reviews of Core 2026.12.0 and of ha-mcp 9.2.0 on that Core (the HAMCP-603
C1-C3 evidence); `docs/CORE_RELEASE_REGISTRY.md` lists the value-level ones.
They are not caused by Engineering and were not re-run for this release.
Core applies them whenever Core 2026.12.0 is running. Engineering returns the
changed reads only once it admits Core 2026.12.0. On 2026-12-06, after Josh
updated Core to 2026.12.0, Engineering admitted it on capability checks
(acceptance, section 4, HAMCP-156 check).

- Automation `references` also include trigger and condition
  `options.entity_id` and `options.device_id` values, so the referenced sets
  can gain ids. The shape is unchanged.
- Statistics `change` converts offset units as a difference (10 °C is 18 °F,
  not 50 °F).
- `search/related` for an automation or a script resolves device-action
  entity ids and drops an id that does not resolve.
- Core ignores `lovelace.mode`. An install that sets only
  `lovelace.mode: yaml`, with no `resource_mode`, now reports
  `resource_mode: storage`, serves resources from storage, and no longer has
  the YAML dashboard Core used to synthesize. An install that sets
  `resource_mode` is unchanged.
- A rejected automation or script configuration (HTTP 400) also carries an
  `errors` array beside `message`. Successful saves are unchanged.
- An `input_text` value that is invalid reads back as empty.
- Legacy assistant-exposure rows are deleted after 30 days missing.
- The repairs set shrinks when a config subentry is deleted, and
  `system_health` reachability can change.
- The helper-flow catalog gains `compensation`.
- The HTTP configuration gains the setting `ssl_peer_certificate_remote`
  (default false). Engineering's HTTP security summary drops keys it does not
  know, so its reply is unchanged.
- Every successful authentication makes Core record `last_used_at` and
  `last_used_ip` on the long-lived access token, saved to Core storage. This
  includes Engineering's own Core observation, which authenticates before
  admission is decided, so it happens as soon as Core 2026.12.0 runs. It is a
  write caused by reads; it does not copy the token secret.

Capability checks prove that a response has the expected shape, not that its
values mean the same thing as before. The value changes above are the kind
no shape check sees.

## Evidence

**Passed.** The acceptance, section 1, binds each item pull request's
merged head, merge commit, head CI run and review record, and the final
release head's integration review (READY), Evidence tier (18 of 18 steps,
17,749 tests) and readiness sweep (3 of 3). Section 2 records the release
CI, section 3 the publication and section 4 the installed acceptance and the
HAMCP-156 check on Core 2026.12.0.

## Tool catalog

130 tools, or 131 with the optional `ha_config_get_yaml` enabled: 104
Engineering (79 native and 25 canonical) and 26 delegated reads, or 27 with
that tool, with ha-mcp 9.2.0. That is one native tool more than
2.4.2-beta.18 (129): `list_assistant_exposure`. No tool is removed or renamed
and no delegated read retires. The 130 comes from `scripts/codex-context.py`
(`expected_connector_total`); the 131 adds the one optional delegated read
and is not counted in code. After upgrading, refresh the connector in the
client to see the new tool.

## Rollback

There is no in-place rollback. Recovery is restoring the pre-deploy full
Home Assistant backup, or the VM snapshot, both taken before the deploy.
That returns Engineering 2.4.2-beta.18 with ha-mcp 9.2.0.

- **Target.** Tag `v2.4.2-beta.18`, commit
  b63899e9460e6e9857045450654ad9f2f56467cf, image
  `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-b63899e9460e6e9857045450654ad9f2f56467cf`
  (OCI manifest digest
  `sha256:0b9509d87c0e0560974782f085171f208f54a353b0b80cdcd7c9cb4225a98cd3`;
  2.4.2-beta.18 acceptance, section 3).
- **Restoring removes** the stored plans and the audit log written under
  `/data` since the backup. Export `get_audit_log` (now with `export=true`)
  before any restore.
- **In-place downgrade** to 2.4.2-beta.18 is not supported and is
  unproven. CI runs no in-place rollback lane (HAMCP-405, HAMCP-406,
  restore-first recovery).
- **Persisted formats.**
  - Audit records written by this release can carry the new optional fields
    `session_label` and `session_label_authoritative` (only when a label was
    sent) and the `export` flag on routing entries. They are not migrated in
    either direction.
  - Governed plans prepared on this release whose target has an over-bound
    configuration path store a digested path context (HAMCP-609). Whether
    2.4.2-beta.18 resumes or rolls back such a plan is not tested.
  - HAMCP-579's service references sit outside `snapshot_fingerprint`; a
    test pins the fingerprint and prepared-task hashes against a fixture
    built by the pre-change code (D28).
  - Trace-watch disclosure state (HAMCP-610, HAMCP-611) and audit export
    state (HAMCP-615) are held in memory only.
  - No add-on option changed; `config.yaml` changes only its version.
- **Safety.** Restoring the backup or snapshot returns Engineering, its
  storage and Home Assistant together to the backed-up state. It also
  reverts every Home Assistant change made since it was taken. Whether to
  restore, and which, is Josh's decision.
