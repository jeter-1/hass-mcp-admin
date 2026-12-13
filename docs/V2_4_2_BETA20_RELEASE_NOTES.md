# Engineering 2.4.2-beta.20 release notes

**Status: released and accepted with notes.** Engineering 2.4.2-beta.20 is
the 2.16.0 build. It builds on 2.4.2-beta.19 (the 2.15.0 build, HAMCP-608,
#652). Its content landed through item pull requests #654-#689 into the
`release/2.16.0` integration branch, and release pull request #691 merged it
to `main` as 487a5de1 on 2026-12-11. It is published as tag `v2.4.2-beta.20`
(a prerelease) and image
`sha256:275512915e52307450e41b56134160777d0fd5b04969605adf021f7b962171e6`.
Josh accepted it with notes on 2026-12-11 (decision D88); the notes are
2.17 register rows (HAMCP-697 to HAMCP-708).

Acceptance: [`V2_4_2_BETA20_ACCEPTANCE.md`](V2_4_2_BETA20_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

Released and accepted with notes. The repository tracker for this build is
HAMCP-637 (closed); the version declaration is HAMCP-659 (#663, owner decision
D21). Release pull request #691 merged `release/2.16.0` (head 240108c2) to
`main` as 487a5de1a617506ac9e79a91322b0ac366741fe3. The tag
`v2.4.2-beta.20` points at that commit. Josh installed it and accepted it
with notes (D88).

This release does not remove ha-mcp. ha-mcp 9.2.0 stays installed and
delegated reads stay behind the Engineering endpoint. The ha-mcp uninstall is a
2.17 step: D4 made add-on management design-only in 2.16, and under D3 the
uninstall waits for native add-on management (D7 adds the Z-Wave health
gate). In 2.16 the read retirement was narrowed to reads
whose native twin is equal or better (D74, D81); the add-on build and the
remaining reads move to 2.17. ha-mcp 9.4.0 and the `ha_mcp_tools` component
stay held.

## Before you upgrade

- **Tool catalog.** 133 tools (see Tool catalog): 12 native tools are new
  and 10 delegated reads are retired. Refresh the connector in the client
  after upgrading. A client that calls a retired delegated read by name must
  call its native twin instead (the table under "Retired delegated reads").
- **Plans prepared before the upgrade.** An un-dispatched plan for a reload,
  a Home Assistant restart or a backup create (HAMCP-644, #665) and a plan
  for `control_fan`, `control_power` or `control_helper` (HAMCP-638, #670)
  must be planned again. A dashboard-save plan made before the change is
  refused (HAMCP-641, #684). Receipts already written stay readable; an old
  fan-contract receipt is readable but not re-dispatchable
  (`fan_contract_retired`).
- **Backup needs a backup password.** A Core with no default backup password
  refuses backup create with `backup_password_unavailable` until one exists
  (#665).
- **Dashboard save is native.** The dashboard write goes to Core's
  `lovelace/config/save`, governed approved-plan path only (HAMCP-641, #684).
  It is admitted only through capability checks against a fresh signed
  release registry, or a signed reference. With the release registry
  disabled (compiled-exact-only authority), a dashboard save fails closed.
- **Admin token.** `list_config_flows`, `get_scene_config` and
  `list_config_entries include_subentries` need an admin token (Core
  `require_admin`; #666, #674).
- **`list_services` needs a websocket profile.** It reads Core's configured
  language and its service texts, so it needs `core.basic_websocket_read`
  and refuses when that profile is unavailable, where beta.19 answered
  untranslated (HAMCP-674, #687).
- **Changed answers.**
  - `change_impact_analysis` no longer says "complete coverage" for a real
    analysis. An analysis with no findings reads
    `no_known_impacts_with_incomplete_coverage` and carries a
    `source_coverage_incomplete` finding naming `unindexed_target_kinds`,
    until device, area, label and floor targets are read (HAMCP-647a,
    #660; HAMCP-619, 2.17).
  - Every `ha_search` reply that asks for helpers is partial (reason
    `helper_domain_scope`, null count) and audits `partial`: flow helpers of
    integrations outside the 17 searched domains are not searched (#682).
  - `render_template` no longer takes `timeout` or `report_errors` (#683).
  - The `dashboard_analysis` header `authority` object drops six keys
    (`upstream_authority_hash`, `upstream_contract`, `upstream_image_digest`,
    `upstream_source_commit`, `upstream_version`, `upstream_protocol`) and
    keeps `core_generation` and `core_authority_hash` (#677). A client that
    reads the dropped keys must stop.
  - Integrity continuation pages are short: the analysis metadata is on the
    first page only (`envelope: "continuation"`; #664).
  - `list_change_plans` lists `projection_failures` once, on the first page
    (#662).
  - Analysis pages that exceed the response bound are now shorter instead of
    silently lossy: a client that walks the cursor receives every finding
    once, and a row that cannot fit returns `ANALYSIS_UNAVAILABLE`
    (`complete_page_exceeds_response_budget`; #678).
  - `MAX_ENTITY_LOOKUP_IDS` is 100 (was 50) and also sets the `get_entries`
    chunk size (#681).
- **New Core reads.** `zha/devices` (admin only), `zwave_js/node_status`,
  `frontend/get_translations`, `frontend/get_themes`, `core_config`,
  `config_entries/subentries/list`, `lovelace/config/save` (the one write),
  and, only on explicit opt-in, `matter/node_diagnostics` (see Tool catalog
  and Known limitations).
- **Options come from the stored file.** Config-entry options are read from
  the stored file, not live Core. They can lag live state by about a second
  (#671). No public reply, including `ha_search`, carries `options_source`
  or the file mtime (see Known limitations).

## Items

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-636, HAMCP-653, HAMCP-656 | Core 2026.12.0 CI binding, evidence-group anchors; per-Core owner signing retired for CI | landed (#654, #655, #656) |
| HAMCP-663 | Core 2026.12.1 CI binding; support window current 2026.12.1, rollback 2026.12.0 | landed (#676) |
| HAMCP-659 | Version declaration 2.4.2-beta.20 | landed (#663) |
| HAMCP-649, HAMCP-650, HAMCP-651 | Designs: add-on inventory and management, E054, radio health | landed, docs only (#657, #658, #659); not built |
| HAMCP-601, HAMCP-621 | Parity table (docs); native twins and bounds for the delegated reads | landed (#661, #667, #674, #675, #681, #688) |
| HAMCP-642, HAMCP-640 | Native `ha_config_get_yaml`; native dashboard list/read and skill guide | landed (#668, #677) |
| HAMCP-643 | Native config-entry options reader; native flow-helper search rows | landed (#671, #682, #685) |
| HAMCP-644, HAMCP-638, HAMCP-641 | Native reload, restart, backup create; native fan, power and helper controls; native dashboard save | landed (#665, #670, #684) |
| HAMCP-645, HAMCP-646, HAMCP-673, HAMCP-674 | Eight native reads; `render_template` parity; Matter diagnostics opt-in; `list_services` translations | landed (#666, #683, #686, #687) |
| HAMCP-647, HAMCP-648, HAMCP-632, HAMCP-633, HAMCP-634, HAMCP-635, HAMCP-666 | Completeness labels, result-quality labels, trace config id, change plan listing, bulk exposure read, docs sweep, analysis paging | landed (#660, #673, #664, #672, #662, #679, #680, #678) |
| HAMCP-652 | Retire delegated reads whose native twin is equal or better | landed (#689) |
| HAMCP-621 | Native `list_themes` | landed (#688) |
| HAMCP-661, HAMCP-689 | Test-only absence-check fix; delegated-read lease sweep | landed (#669); sweep recorded in this document (HAMCP-689) |

HAMCP-659 declared the version. The 2.17 rows listed under "Not in this
build" and "Known limitations" carry the work this build did not do.

Not in this build (planned for 2.17 unless stated):
- the add-on inventory and management build, E054 and the radio-health build
  (designs only: #657, #658, #659; D50-D62);
- ha-mcp removal. The read gateway and ha-mcp 9.2.0 stay (HAMCP-652; D74);
- the delegated reads that stay until their native gap closes (see
  "Delegated reads that stay until 2.17");
- the 2.17 gap rows HAMCP-668 (a 2.17 must), 669, 670, 671, 672, 675, 687,
  688, 689, 690, 691, 692, 693, 694, 695, 697 and 698 (Core 2026.12.2 CI binding; see Known limitations);
- real-Core coverage of the native twins that have only unit and fixture
  evidence (HAMCP-697, D82).

## What changed

- **Core 2026.12.0 and 2026.12.1 in CI (HAMCP-636, HAMCP-653, HAMCP-656,
  HAMCP-663; #654, #655, #656, #676).** CI binds Core 2026.12.0, then
  2026.12.1: the support window is current 2026.12.1, rollback 2026.12.0, no
  candidate. Per-Core owner signing is retired for CI: rotating a Core to
  current needs a reviewed binding and passing evidence groups, not a
  signature (D13, D17, D18). Holds, revocation and DENY_ONLY still refuse; CI
  blocks only on a signed revocation, and the runtime `surface_denied` state
  is invisible to CI. The Core evidence handoff is record only: it pushes
  `registry-candidates/<v>` and dispatches nothing. Two workflow files
  changed, each by owner-approved hunks: `ci.yml` (the kitchen_sink gate is
  now "Core 2026.9 or later", D15) and `core-release-evidence.yml` (the
  `handoff` job lost `actions: write`, D18). No add-on option changed.
- **Native Core controls and writes (HAMCP-644, HAMCP-638, HAMCP-641; #665,
  #670, #684).**
  - Reload, Home Assistant restart and backup create run through a native
    Core provider. One exact `entry_id` per reload plan; no list form and no
    title lookup (D22). Restart verification (D24) is proven on one restart of
    a default install; a busy logbook window (more than 2000 entries, or more
    than 5 start entries) gives "unverified", never a false pass. A backup
    rejected after the send is a confirmed failure
    (`BACKUP_CREATION_REJECTED`). The ha-mcp backup provider is removed.
    `restart_addon` stays on ha-mcp until 2.17.
  - `control_fan`, `control_power` and `control_helper` read and write Core
    directly under the same signed Core authority and readback. ha-mcp is no
    longer involved in them. The unsigned Core 2026.9.2 route does not
    dispatch new fan or power commands.
  - The dashboard write is Core's `lovelace/config/save` (arguments exactly
    `{type, url_path, config}`), governed approved-plan path only (D63, D65).
    A default dashboard with no listed row reads mode `unknown` at the
    pre-read and is refused; the write path refuses it by name
    (`dashboard_default_not_updatable`). The BestPracticeKey step is removed;
    `dashboard_integrity_analysis` stays the content check. The 55,000-byte
    save limit is kept. The profile states that rollback is unavailable.
    Relay evidence against the real image is CI-only (the exact-image lanes).
- **Native reads for what ha-mcp served (HAMCP-645, HAMCP-601, HAMCP-640,
  HAMCP-642, HAMCP-621; #666, #667, #674, #675, #677, #668, #688).** Twelve
  new native tools (Tool catalog). Parity is judged on data (fields, caps,
  filters, timestamps, completeness); the ha-mcp envelope and prose hints are
  presentation and are not carried (an architect ruling relayed by the
  orchestrator, not Josh's words). Bounds: groups, scenes, zones and a
  person's device trackers return up to 1000 members (`member_list_truncated`
  names a cut); label and category text up to 8192 characters
  (`truncated_text`); an oversized row is cut and disclosed, and only a row
  nothing can fit is named in `omitted_ids`. `list_themes` returns names and
  `invalid_fields` only, with `default_theme` and `default_dark_theme`; in
  safe or recovery mode Core returns no themes and the reply is partial
  (`themes_not_loaded`). `ha_config_get_yaml` is native and returns more than
  the delegated read did; the delegated one is retired. `ha_get_skill_guide`
  is native and serves the full ha-mcp skill library verbatim at commit
  166defa51c606b3c77d45a9b29a459d1f993f357 (SKILL.md and 15 reference files,
  plus its MANIFEST.json, LICENSE and ATTRIBUTION.md; D28).
- **History, statistics and lookups (HAMCP-601, #681; D43).** History and
  statistics reads accept relative times (`24h`, `7d`, `2w`); the per-call
  caps are unchanged and disclosed. Entity lookup accepts up to 100 ids on
  three tools.
- **`render_template` and `list_services` (HAMCP-646, HAMCP-674; #683,
  #687).** `render_template` passes any template to Core and redacts the
  reply with the class named; it reports `listeners` and `redaction`. A
  failing template fails with Core's classified reason. `list_services`
  applies Core's service translations: `query` matches the translated text
  and the native `domain.service` key (under a non-English language the
  English Core text no longer matches), a service gains `description: ""`
  when nothing else supplies one, and the reply carries
  `translations: {language, status}`. It reads `GET /api/services` and, for the translation overlay, two more Core
  reads (`get_config`, then `frontend/get_translations`). The
  facilitator's `source_coverage` stays `complete` while
  `translations.status` is `partial` or `unavailable` (#687).
  `render_template` worst case is `seconds + 5 * grace`. A residual remains:
  a Core preflight that outlasts the command's own timeout (a stalled Core)
  can still register a template subscription after the connection closes.
  Passing any template through and redacting the reply is the architect's
  ruling under D26, not Josh's words. The evidence for R683-02 is Cursor's
  mutation-only pass on the Codex-reviewed head (D72), not a Codex READY
  (#683).
- **Matter diagnostics opt-in (HAMCP-673, #686; D32, D75).** `list_devices`
  gains `include_matter_diagnostics` (default false, boolean only). On an exact
  `device_id` or `entity_id` lookup it adds `matter_diagnostics` for that one
  node, read once. Per D46 ("Matter and  ssid leave it") `mac_address` and a
  Wi-Fi `network_name` (the SSID) are returned. Thread mesh-local addresses
  are withheld; fabric and vendor names are capped and sanitized. It reverses
  Josh's 2026-11-08 Matter exclusion for this purpose only. The opt-in is on
  `list_devices` and not on a new `get_device` tool, an architect ruling under
  D32 and D74 that Josh was informed of.
- **Search (HAMCP-643, #671, #682, #685; D29, D31).** Config-entry options
  come from the stored file. `ha_search` builds flow-helper rows from Core's
  `config_entries` read and matches by title or screened stored options, so it
  no longer reaches ha-mcp for them. Withheld option names are counted
  (`fields_withheld`). The reader does not withhold digit-joined keys
  (`password1`, `hmac2`) and a denied word under five encoding layers stays
  visible; ha-mcp 9.2.0 hides values matching `secrets.yaml` but not by key
  name (D64).
- **Result-quality labels (HAMCP-647, HAMCP-648, HAMCP-633, HAMCP-666, HAMCP-634,
  HAMCP-632, HAMCP-635; #660, #673, #664, #662, #678, #679, #672, #680).**
  Additive text or fields, no change to counts, row sets, routing or writes.
  - Integrity: `pagination.how_to_walk`, short continuation pages.
  - `get_backup_inventory` names why a report is partial in
    `completeness_reasons`; `entity_dependency_analysis` and
    `change_impact_analysis` carry `count_notes`.
  - Recorder settings and configuration definitions state the pinned
    reference Core and whether it matches the running Core; defaults taken
    from the reference are marked `inferred_from_reference`. When the
    response bound removes `config_source`, `metadata.configuration_omitted`
    says so.
  - The legacy hours form of `get_history` forces `significant_changes_only`
    and does not echo it; a structured `effective_query` key is a 2.17
    candidate.
  - `list_assistant_exposure` reads a page's exposure with one `get_entries`
    request per 50 ids instead of one per row.
  - Trace reads called with an automation's config id (the storage id) now
    name the automation entity, or give `automation_id_unresolved_reason`,
    at the cost of one extra registry-list read.
  - The CHANGELOG records beta.18 and beta.19 as published and the to-do
    descriptions say "up to 15 items of each list".
- **Designs, parity table and tests (HAMCP-649, HAMCP-650, HAMCP-651,
  HAMCP-601; #657, #658, #659, #661, #669).** Docs and tests only. The
  designs set the 2.17 plan: `hassio_role: manager`; governed start, stop and
  update of other add-ons, never self-update; `include_radios` as an opt-in
  on `get_system_health`; Zigbee2MQTT as a labelled gap; E054 full build in
  2.17 (D50-D62). #669 makes an absence check over random hex deterministic.

## Retired delegated reads

Ten delegated reads are retired and are no longer exposed, aliased or
dispatched (HAMCP-652, #689). `ha_get_hacs_info` was retired earlier
(HAMCP-290) and is not one of the ten; its native inventory read
(`get_marketplace_inventory`) is not a parity twin. The `RETIRED_DELEGATED_READ_TOOLS`
set therefore has eleven names. Health reports them as
`retired_delegated_read`; the optional YAML reader reports
`withheld:delegated_read_retired`.

| Retired delegated read | Native twin | Shipped since | Changed in 2.16 |
| --- | --- | --- | --- |
| `ha_get_entity` | `list_entity_registry` | beta.1 | lookup cap 100 (#681) |
| `ha_list_floors_areas` | `list_areas` | beta.1 | no |
| `ha_get_zone` | `list_zones` | beta.18 | member cap 1000 (#667) |
| `ha_config_list_groups` | `list_groups` | beta.18 | member cap 1000 (#667) |
| `ha_get_history` | `get_history` | beta.1 | relative times (#681) |
| `ha_get_automation_traces` | `list_automation_traces`, `get_automation_trace` | beta.1 | config id resolved (#672) |
| `ha_config_get_category` | `list_categories` | beta.18 | text cap 8192 (#667) |
| `ha_config_get_label` | `list_labels` | beta.18 | text cap 8192 (#667) |
| `ha_config_get_yaml` | `ha_config_get_yaml` (native) | new in 2.16 (#668) | new |
| `ha_get_skill_guide` | `ha_get_skill_guide` (native) | new in 2.16 (#677) | new |

For the last two rows the native twin is new in 2.16: unit and fixture
evidence only before the post-release live check, and its delegated copy is
already retired; rollback is the prior beta. Envelope or shape differences
(no Core fact is lost): `ha_get_entity` response envelope; `ha_get_history`
`note` text and `timestamp_format` prose; `ha_list_floors_areas` `message`
string; `ha_get_automation_traces` `hint` text and timestamp encoding; the
native YAML read returns more (includes) and has a YAML 1.1 versus 1.2
scalar edge. Seven h4 tests were removed and mapped to native pins
(`tests/test_hamcp652_native_yaml_screen.py`).

## Delegated reads that stay until 2.17

The read gateway stays in 2.16. These reads stay delegated because their
native twin still differs (HAMCP-652; D74, D77, D81):

| Delegated read | Why it stays |
| --- | --- |
| `ha_get_system_health` | radio health is not native yet (2.17 radio-health build; D7, D57); theme names are native in `list_themes` (#688) |
| `ha_config_list_helpers` | person and config-flow helpers (template, group, utility_meter, "all") are not listed natively |
| `ha_get_device` | Matter node diagnostics are native on `list_devices` (opt-in); ieee, mqtt and bridge fields have no native device read |
| `ha_config_get_calendar_events` | native twin omits uid, rrule, recurrence_id, status |
| `ha_get_todo` | native twin omits item uid |
| `ha_config_get_automation` | native twin omits registry fields and validation; hash is null when the body is redacted or not stored |
| `ha_config_get_scene` | native twin lacks the config body and `config_hash` and refuses YAML scenes |
| `ha_config_list_dashboard_resources` | native twin lacks by_type, content_truncated, inline_count, migration_hint, note |
| `ha_get_entity_exposure` | native twin lacks legacy YAML exposure and the enrichment fields |
| `ha_get_overview` | native twin withholds 14 fields (named in `withheld`) |
| `ha_get_integration` | native twin has no substring query filter |
| `ha_get_blueprint` | native twin lacks used_by, file_stem_name, yaml_source, list_count, request_echoes |
| `ha_config_get_script` | kept by an architect ruling whose reason was wrong: dependency analysis already reads scripts natively (since beta.19). It retires in 2.17 (HAMCP-687, HAMCP-730; D85) |
| `ha_get_operation_status` | held route that the held-read canary dispatches; it leaves with the canary (HAMCP-690) |
| `ha_eval_template`, `ha_list_services`, `ha_get_state` | kept as a fallback until the post-release Home Assistant admin live check confirms each native twin (`render_template`, `list_services`, `get_entity`); they retire in 2.17 (D81, "Qb-C a") |
| `ha_get_app` | add-on inventory moves to 2.17 (D4) |

`ha_manage_app` is a delegated action, not a read; add-on management moves
with it (D4).

`run_held_read_canary` and its routing, registry and providers entries are
unchanged (D77, "QAZ a"). HAMCP-690 removes the canary with promotion item
19 in 2.17.

## Owner decisions in this build

Josh's words are quoted exactly, as recorded in the 2.16.0 decision record
(`release-2160-named-oks`). Architect rulings and recommendations are not
Josh's words and are labelled where this document mentions them.
- D1, "All as planned with the caveat that if anything doesn't land as
  expected we fix those also if feasible", and D11, "Start 2.16": the plan and
  its start.
- D2, "Yes x 2", and D4, "Design": ha-mcp removal with nothing lost, narrowed
  so the add-on path is a design only in 2.16 (D74 and D81 narrow the read
  side further).
- D7, "I am adding zwave after Christmas, I don't want to lose that health.",
  and D8, "Keep.it, Aqara runs my zigbee today, but that doesn't mean it will
  always": radio health stays a requirement.
- D13, "1. A": Core 2026.12.0 enters CI as candidate, not current. D15,
  "Q-F a": the one `ci.yml` change. D17, "Qh a", and D18, "Qi yes": per-Core
  owner signing retired for CI; the `core-release-evidence.yml` hunks.
- D20, build sheet P1 "Yes"; S1-S6 "A"; S7 "A now b later?"; S8 "A"; S9 "A";
  S10 "Yes"; S11 "Yes": the build sheet and its protected files, each for its
  stated purpose. D21, "QJ - yes": the version declaration.
- D22, "(i) For builder D", and D24, "QM b": one exact `entry_id` per reload
  plan; restart verification.
- D23, "Qk approve all", and D25, "Yes. Qn approved": the off-P1 files.
- D26, "Q-O b  and tes - no loss to remove hamcp is the expectation": the
  no-loss test for removing ha-mcp.
- D28-D30, "QQ 1 yes", "QR A", "QS yes": the skill library, the native options
  reader method and the core reads.
- D34, "Q-W A A"; D40, "QAA 3 yea": a narrow third review round; the standing
  rule of one narrow extra Cursor round for an unresolved High.
- D65, "Qam yes": the `f3_runtime/registry.py` dashboard registration entry
  moves to native values for #684. D67, "Q-AO yes", and D69, "Q-AQ b": one
  narrow third and one narrow fourth Codex round on #684. D68, "Q-AP a", and
  D70, "A": one narrow third and one narrow fourth Codex round on #683
  (R683-01 to R683-03, then R683-02 only). D73, "Q-AV yes": the tip merge
  that put #684 into #683.
- D36, "Qy b", D41, "Qab b", D44, "Q-AC b", D48, "Q-AH a, all 9", D71, "Qas b",
  D72, "Q-AT b": mutation-assurance closures for the Codex-reviewed pull
  requests (see the acceptance, section 1).
- D43, "Q-AE all": the history and lookup caps.
- D46, "Matter and  ssid leave it", and D47, "Yes to both".
- D50, "A", D51 "Yes", D52 "Yes", D53 "Never", D54 "Keep", D55 "2.17": the
  add-on design. D56, "I like the idea of full build but how to we do it
  safely? Push it to 2.17": E054 full build moves to 2.17.
- D57, "As recommended", D58 "Option", D59 "Yes", D60 "Gap", D61 "As planned",
  D62 "Keep": radio health and the 2.18 tool-sprawl row.
- D63, "Q-AK yes": native dashboard save files. D64, "No, they should stay how
  they were in ha-mcp", then "Q-AL A": the options reader stays
  as built, with the disclosure above. D66, "Qan a": `helper_domain_scope`.
- D74, "QAu (a) plus the three small ones: also build the theme list and
  connect Matter diagnostics and service translations in 2.16.", and D75,
  "Q-AW yes all 4": the retirement scope and the three small builds.
  D76, "Qax a": a text-only trim of the capability matrix. D77, "QAZ a": the
  canary stays. D78, "Q-AY yes".
- D79, "Yes", authorized a fix of the two gaps introduced by #665. D80, "Qbb
  a", moved them to 2.17 (HAMCP-695) once the fix proved to need a new Core
  profile. D79 is not used: the HAMCP-689 lease sweep is recorded, not fixed,
  in 2.16.
- D81, "Qb-C a": `ha_eval_template`, `ha_list_services` and `ha_get_state`
  stay delegated in 2.16. D82, "Yes": file a 2.17 row for real-Core coverage of
  the native reads that have only unit and fixture evidence (HAMCP-697).
- D83, "Qbd b": release 2.16.0 with the Evidence tier on the CI-bound Core
  2026.12.1, and disclose that production runs Core 2026.12.2 (below). Binding
  2026.12.2 in CI is a 2.17 row.

## Known limitations

- **Native twins with unit and fixture evidence only.** `render_template`,
  `list_services`, `get_entity` (bulk), `get_history`, `list_themes`, the
  `list_devices` Matter opt-in, native `ha_config_get_yaml` and native
  `ha_get_skill_guide` (the eight tools D82 names) have unit and fixture
  evidence only; no real-Core run in CI or Evidence covers them. HAMCP-697
  (2.17, D82) adds the real-Core checks. The `ha_get_history` delegated-offset guard is not
  exercised on ha-mcp 9.2.0 (the read is retired); it is not coverage.
- **Lease finding (HAMCP-689).** Defect class: a read dispatched by a tool body
  whose own `STATIC_TOOL_CORE_REQUIREMENTS` row (plus the argument additions
  in `static_tool_requirements()`) does not declare the Core capability
  profile the read needs. The sweep found 10 such paths. Four are leased by a
  nested acquire, not by the tool's row. Six are declaration gaps in the
  per-call lease, scheduled for 2.17 (HAMCP-691 to HAMCP-694 pre-date 2.16;
  HAMCP-695 covers two introduced by #665); none is fixed in 2.16. Home
  Assistant permissions and each tool's declared admission still apply. The
  delta over the release tip (b17c2810 to b66e63aa) found 3 new callers, all
  declared (`list_themes`, the `list_devices` Matter opt-in, `list_services`).
  The review copy is `cursor-hass-mcp-admin-class-sweep-lease-delta-r1.md`
  (sha256 prefix 7692e575).
- **Radio health and Matter.** Radio health and the add-on build are not in
  this build. Zigbee2MQTT is a labelled gap. Z-Wave live proof follows after
  2026-12-25, before the ha-mcp uninstall (D57-D62).
- **ha_search (HAMCP-643).** A purely numeric query matches flow-helper names
  only. `options_source: "stored_file"` and the file mtime are not in the
  `ha_search` reply (HAMCP-670, 2.17). The `options_reader.py` docstring
  claims every reply discloses `options_source`; `ha_search` does not. The
  file is protected, so this is disclosed here and not edited.
- **`change_impact_analysis` (HAMCP-647a).** Results read `incomplete`
  coverage until HAMCP-619 (2.17).
- **Dashboard save (HAMCP-641).** `ci/core-contract-read-files.json` is not
  changed (frozen at signed 2026.10.3), so the new save profile is not in it.
- **Backup and restart (HAMCP-644).** `restart_addon` stays on ha-mcp until the
  2.17 add-on build. The audit record `failure_stage` is HAMCP-660 (2.17).
  Config-entry ids are 26-character upper-case ULIDs or older 32-character
  lowercase hex; the id pattern is `^[A-Za-z0-9]{20,40}$`.
- **Controls (HAMCP-638).** The legacy fan branch is kept for legacy receipts.
  Seven `ci/version-gate-allowlist.json` entries for fan and power labels
  were removed with the transport.
- **`list_services` (HAMCP-674).** Placeholders follow ha-mcp
  (`\{([A-Za-z0-9_]+)\}`, keys Core supplies with non-None values,
  stringified). An unusable language tag, or a failed `get_config`, reads
  `en` with status `partial`.
- **`list_themes` (HAMCP-621).** Safe-mode replies are partial; a blank or
  oversized theme name is dropped and disclosed (`malformed_rows`). No
  fallback to ha-mcp.
- **Bounds.** Group, zone, scene and person-tracker members cap at 1000;
  label and category text caps at 8192 characters (#667). Names of bounded
  fields are in the replies.
- **CI acceptance script (HAMCP-652, #689).**
  `scripts/exact_image_read_gateway_acceptance.py` leaves `diagnostics`
  unredacted and `error_code` uncapped, and holds the `message`, `observed` and
  `expected` strings of `AcceptanceFailure` to 4096 characters. The real-image lanes verify retired-read counts (17
  exposed, 9 retired read routes withheld); the exact names are pinned by unit
  and acceptance tests. Four CI-only lane failures were fixed across pushes
  before #689 merged.
- **Oversize websocket frames (D42).** A websocket frame over 4 MiB reports
  `response_too_large` (`clients/websocket.py`). This applies to the #645 batch
  reads as well as the dashboard reads.
- **Core evidence workflow.** The `handoff` job's reduced permission (no
  `actions: write`) is not exercised in CI, because that job is skipped on
  pull requests. Its first real exercise is the first scheduled run on `main`
  that accepts a Core.
- **Test-count and capability-matrix pins.** The `provider_matrix` section of
  `list_capabilities` measures 55,967 of its 56,000-character bound (33 characters of headroom); the
  next matrix row needs a budget decision (HAMCP-621, D76).

## Core 2026.12.0, 2026.12.1 and 2026.12.2 changes to disclose

2026.12.0: see "Core 2026.12.0 changes to disclose" in the
[2.4.2-beta.19 release notes](V2_4_2_BETA19_RELEASE_NOTES.md#core-2026120-changes-to-disclose).
Added by this build's review (#654, #655): a stored or initial `input_text`
value that fails its length or pattern is cleared after the upgrade; the
`http/config` store gains `ssl_peer_certificate_remote` (minor 1 to 2), which
Engineering ignores and which, when set, also requires a peer certificate for
remote access; Matter splits `OnOffPlugInUnit` endpoints into child devices
(source reading only); recorder `statistics_during_period` `change` differs
for offset units; `lovelace.mode: yaml` without `resource_mode` reports
`resource_mode: storage`.

2026.12.1: the CI evidence is a source comparison, not an executed run.
Of the 535 contract-read files, 4 differ from 2026.12.0 (#676): a selector
`min` fix in `light/services.yaml` (`light.turn_on` brightness is -255, not
-225; no Engineering schema reads it), four tilt fields in the stored extra
data of `template/cover.py` (a restore drops a saved tilt value whose option
was removed), the patch number in `const.py`, and the unserializable-data
finder in `helpers/json.py`. No pinned reader or lane code reads a changed
symbol (a source search). The other 134 files of the upstream range (59
commits, 138 files) were not reviewed here. The architect reports that Home
Assistant admin's live check of 2026.12.1 on production beta.19 passed
(`admitted_compatible`, 39 compatible, 0 withheld); that is the architect's
report, not something run for this document. #676 did not cover the frontend
profile or live Home Assistant behavior, and it ran neither the Full nor the
Evidence tier.

Production runs Core 2026.12.2, which CI does not bind: this release's
Evidence tier runs on the CI-bound Core 2026.12.1 (D83). The 2026.12.2 CI
binding is a 2.17 row. Until it lands, the scheduled `main` run reports the
designed `core-release-refused-2026.12.2`. What is known about 2026.12.2 comes
from the architect and was not checked for this document: its diff against
2026.12.1 has no core-framework change and only integration fixes, with one
change that replaces `orjson` with the patched `meteorjson` fork, maintained
until 2027-05-31. Home Assistant admin's check on 2026-12-11 07:33 CST shows
beta.19 (not this build) admitted on 2026.12.2: `admitted_compatible`, 39
compatible, 0 withheld, with no read refused. That check recorded a 44 s
`core_probe_connection_failed` window with no Home Assistant restart and no
explained cause; the architect treats it as a watch item, not a release
blocker. On 2026-12-11, after Josh installed 2.4.2-beta.20 on 2026.12.2, the
post-release verify passed (admission 40 compatible, 0 withheld) and a 61-read
sweep gave 59 PASS, 0 FAIL, 1 REFUSED and 1 SKIPPED (acceptance, section 4).

## Evidence

The acceptance, section 1, binds each item pull request's merged head, merge
commit, `validate` run and review record. On the final head (240108c2):
- integration review: Cursor READY_WITH_FOLLOW_UP (three Low findings and one
  Medium, all non-blocking; HAMCP-699 and HAMCP-700);
- Evidence tier on Core 2026.12.1: 18/18 steps, 18,638 tests, 21 skipped;
- full-tier `ci.yml` dispatch 48833924103: 22 of 22 jobs;
- release pull request CI 48831777507 attempt 2: 21 of 21 jobs;
- Core evidence 48831777669: success;
- readiness sweep 2 of 3, accepted by Josh (D87); the Core evidence fixture
  name gap is HAMCP-701.

Installed acceptance: Josh installed it on Core 2026.12.2 and accepted it with
notes (D88); see the acceptance, section 4. The notes are HAMCP-697 to
HAMCP-708 (2.17).

## Tool catalog

133 tools: 116 registered by Engineering (91 native and 25 canonical) and 17
delegated reads, with ha-mcp 9.2.0. The 133 comes from
`scripts/codex-context.py` (`expected_connector_total`). In beta.19 the count
was 130 (104 Engineering and 26 delegated), or 131 with the optional
delegated `ha_config_get_yaml`. The native `ha_config_get_yaml` replaces the
optional delegated one.

Twelve native tools are new: `create_config_entry_reload_plan`,
`get_calendar_events`, `get_scene_config`, `get_todo_items`,
`ha_config_get_yaml`, `ha_get_skill_guide`, `list_config_entries`,
`list_config_flows`, `list_dead_entities`, `list_persons`, `list_repairs`,
`list_themes`. Ten delegated reads are retired (see above). The 17 delegated
reads are `ha_config_get_automation`, `ha_config_get_calendar_events`,
`ha_config_get_scene`, `ha_config_get_script`,
`ha_config_list_dashboard_resources`, `ha_config_list_helpers`,
`ha_eval_template`, `ha_get_device`, `ha_get_entity_exposure`,
`ha_get_overview`, `ha_get_state`, `ha_get_todo`, `ha_list_services`,
`ha_get_blueprint`, `ha_get_integration`, `ha_get_system_health` and
`ha_get_app`. `ha_get_operation_status` is a held route for the canary and is
not counted. `DELEGATED_CORE_REQUIREMENTS` has 20 keys (was 30). After
upgrading, refresh the connector in the client.

## Rollback

There is no in-place rollback. Recovery is restoring the pre-deploy full
Home Assistant backup, or the VM snapshot, both taken before the deploy.
That returns Engineering 2.4.2-beta.19 with ha-mcp 9.2.0.

- **Target.** Tag `v2.4.2-beta.19`, commit
  cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c, image
  `ghcr.io/jeter-1/hass-mcp-engineering-beta:sha-cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c`
  (OCI manifest digest
  `sha256:661f3f4fea51cdc3f62abdcd31155f4d93e145425972cb3dd95ed4636dcda519`;
  2.4.2-beta.19 acceptance, section 3).
- **Restoring removes** the stored plans and the audit log written under
  `/data` since the backup. Export `get_audit_log` (with `export=true`)
  before any restore.
- **In-place downgrade** to 2.4.2-beta.19 is not supported and is unproven.
  CI runs no in-place rollback lane (HAMCP-405, HAMCP-406, restore-first
  recovery).
- **Persisted formats.** Stored plans, receipts and the audit log are not
  migrated in either direction.
  - Plans and receipts for the native reload, restart, backup and control
    providers carry the new contracts; a restart task persists its recorded
    send time. Whether 2.4.2-beta.19 reads them is not tested.
  - Old-contract fan receipts stay readable on this release but are not
    re-dispatchable.
  - Dashboard saves go through a new governed profile; plans for it exist
    only on this release.
  - Search reads config-entry options from the stored file; nothing new is
    written.
  - No add-on option changed; `config.yaml` changes only its version.
- **Safety.** Restoring the backup or snapshot returns Engineering, its
  storage and Home Assistant together to the backed-up state. It also reverts
  every Home Assistant change made since it was taken. Whether to restore,
  and which, is Josh's decision.
