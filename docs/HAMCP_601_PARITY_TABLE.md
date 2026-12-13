# HAMCP-601 / HAMCP-621: parity table for retiring the delegated `ha_*` reads (2.16.0)

Status: draft record, docs only, updated for the 2.16.0 release head `b66e63aa` (HAMCP-696). The per-row text in "The table" is the plan as of `7884d777`; "Final dispositions at the release head" below is the record of what landed and supersedes any row text that disagrees. The twin check and the "not re-measured" statements below stay pinned to `acb43b4f`. 2.17.0 (2.4.2-beta.21): the dispositions marked 2.17 landed in `release/2.17.0` through #722 (HAMCP-730) at `6423f46c`; see the 2.4.2-beta.21 release notes.

Decision record: Josh answered the 2.16.0 build sheet (rev 8, sha `de6d331662ce`) with P1 "Yes" and S1-S11 as recorded in
`architect-outbox/release-2160-named-oks.md` (D20). The goal (D2) is to remove ha-mcp with nothing lost.
S5 scope as built: Josh's D28 ("QQ 1 yes") applies, so the native `ha_get_skill_guide` serves the full ha-mcp skill library
verbatim at commit 166defa51c606b3c77d45a9b29a459d1f993f357 (`SKILL.md` plus 15 reference files, with `MANIFEST.json`,
`LICENSE` and `ATTRIBUTION.md`; HAMCP-640, #677). The earlier draft limit to two files, and the 13-file loss it named, no longer apply.

## Parity rule (architect ruling, relayed by the orchestrator 2026-12-08; not Josh's words)

Parity for a retirement is judged on DATA: fields, caps, filters, timestamps and completeness. ha-mcp's response envelope
shape and its prose hints (`guidance_text`) are "ha-mcp presentation, not carried" and do not block a retirement. A hint that
carries real information (for example "results truncated, use offset") must survive as a native field, and each such hint is
named below. This replaces the 2.14 open question on envelope and `guidance_text`; no `[JOSH]` marker remains for it. A twin may
retire on data parity alone. The 2.16.0 release notes disclose this rule (data parity; envelope and prose hints are not carried).

## Final dispositions at the release head (HAMCP-696; b66e63aa)

Derived from #689 (HAMCP-652; D74, D77, D81) and the item pull requests. Ten delegated reads are retired. `ha_get_hacs_info`
was retired earlier (HAMCP-290), so the `RETIRED_DELEGATED_READ_TOOLS` set has eleven names. Everything else is still
delegated in 2.16. `DELEGATED_CORE_REQUIREMENTS` has 20 keys (was 30). In 2.17, HAMCP-690 (D77) also retires
`ha_get_operation_status`: the set has twelve names and `DELEGATED_CORE_REQUIREMENTS` has 19 keys.

HAMCP-730 (2.17, D10) retires fourteen more delegated reads, the rows marked `retired (2.17, HAMCP-730)` below: every read
whose gap row merged, `ha_config_get_script`, `ha_get_state`, `ha_list_services`, after the eval gate `ha_eval_template`, and after train 2 `ha_get_overview` (HAMCP-684) and `ha_get_integration` (HAMCP-685 and HAMCP-669).
`RETIRED_DELEGATED_READ_TOOLS` then has 26 names and `DELEGATED_CORE_REQUIREMENTS` has 5 keys. `ha_get_app` and `ha_get_system_health` stay until 2.18. HAMCP-699 updates
the other rows.

| # | Delegated tool | Disposition | Native twin / reason |
|---|---|---|---|
| 1 | `ha_config_get_automation` | retired (2.17, HAMCP-730) | `get_automation_config` carries the full registry entry and the validation issue (HAMCP-680, #705) |
| 2 | `ha_config_get_calendar_events` | retired (2.17, HAMCP-730) | `get_calendar_events` returns uid, rrule, recurrence_id and status (HAMCP-678, #701) |
| 3 | `ha_config_get_category` | retired | `list_categories` (text 8192, #667) |
| 4 | `ha_config_get_label` | retired | `list_labels` (text 8192, #667) |
| 5 | `ha_config_get_scene` | retired (2.17, HAMCP-730) | `get_scene_config` returns the stored or YAML scene body and `config_hash` (HAMCP-681, #711) |
| 6 | `ha_config_get_script` | retired (2.17, HAMCP-730) | dependency analysis reads stored scripts natively (`script_config.script_dependency_reader`, HAMCP-592 Q-I); `get_script_config` is the twin (HAMCP-687) |
| 7 | `ha_config_get_yaml` | retired | native `ha_config_get_yaml` (#668) |
| 8 | `ha_config_list_dashboard_resources` | retired (2.17, HAMCP-730) | `list_dashboard_resources`; the five missing items are presentation (Q5: HAMCP-682 dropped as a row) |
| 9 | `ha_config_list_groups` | retired | `list_groups` (member cap 1000, #667) |
| 10 | `ha_config_list_helpers` | retired (2.17, HAMCP-730) | `list_helpers` lists persons, config-flow helpers and YAML helpers (HAMCP-676, #710) |
| 11 | `ha_eval_template` | retired (2.17, HAMCP-730) | `render_template` with variables, timeout, strict, report_errors and the condition test (HAMCP-710, #714); the eval gate passed on CI Core 2026.12.2 (run 49043544791) |
| 12 | `ha_get_app` | kept delegated (D4) | add-on paths move to 2.18 |
| 13 | `ha_get_automation_traces` | retired | `list_automation_traces`, `get_automation_trace` (#672) |
| 14 | `ha_get_blueprint` | kept delegated until 2.18 (HAMCP-731) | alias of upstream `ha_manage_blueprints`; the retirement tuple matches upstream names; `used_by` is native through `list_blueprints include_used_by=true` (HAMCP-686, #719); `file_stem_name`, `list_count`, `request_echoes` and `yaml_source` are not served (presentation) |
| 15 | `ha_get_device` | retired (2.17, HAMCP-730) | Matter diagnostics are native on `list_devices` (HAMCP-673, #686); `ieee_address` and zwave_js `node_id` are native on every `list_devices` row (HAMCP-677, 2.17.0); Z2M `friendly_name` equals the row's `name`; `bridge` and the hint strings are presentation (D6); the zha and zwave_js radio diagnostics are 2.18 (D3) |
| 16 | `ha_get_entity` | retired | `list_entity_registry` (100 ids, D43, #681) |
| 17 | `ha_get_entity_exposure` | retired (2.17, HAMCP-730) | `get_assistant_exposure` and `list_assistant_exposure` carry legacy exposure and the enrichment (HAMCP-683, #712); `should_expose` false outside the registry is an accepted loss (D5) |
| 18 | `ha_get_history` | retired | `get_history` (relative times, #681) |
| 19 | `ha_get_integration` | retired (2.17, HAMCP-730) | `list_config_entries` lists every entry with a domain/title query, opt-in stored options and subentries (HAMCP-685 and HAMCP-669, #718); `include_schema` and `include_subentry_schema` stay a disclosed loss (D31(3)) |
| 20 | `ha_get_operation_status` | retired (HAMCP-690, 2.17) | the canary's held route; HAMCP-690 (D77) retired the canary and this read with it, and nothing dispatches the held entry |
| 21 | `ha_get_overview` | retired (2.17, HAMCP-730) | `get_overview` returns Core's state, area names, a repair's `learn_more_url` and `translation_placeholders` and opt-in entity rows (HAMCP-684, #720); the registry `name` on entity rows stays withheld |
| 22 | `ha_get_skill_guide` | retired | native `ha_get_skill_guide`, full library (D28, #677) |
| 23 | `ha_get_state` | retired (2.17, HAMCP-730) | `get_entity` (D81); the native read passed on CI Core 2026.12.2 (run 49043544791) |
| 24 | `ha_get_system_health` | kept delegated | radio health is not native yet; theme names are native in `list_themes` (#688) |
| 25 | `ha_get_todo` | retired (2.17, HAMCP-730) | `get_todo_items` keeps the item uid and completed (HAMCP-679, #701) |
| 26 | `ha_get_zone` | retired | `list_zones` (member cap 1000, #667) |
| 27 | `ha_list_floors_areas` | retired | `list_areas` |
| 28 | `ha_list_services` | retired (2.17, HAMCP-730) | `list_services` with translations (HAMCP-674, #687; D81); the native read passed on CI Core 2026.12.2 (run 49043544791) |
| 29 | `ha_search` (internal) | native | flow-helper rows are native (#682); the ha-mcp sub-call route is retired; replies still carry `subcall_route: "not_admitted"` until the 2.18 pin-machinery cleanup (#700) |
| - | themes | native, new | `list_themes` (#688) |

Retiring rows 11, 23 and 28 is a 2.17 decision after the live check (D81). HAMCP-730 retires them in 2.17: the native reads passed on CI Core 2026.12.2 (run 49043544791, job 150855509891, the `Core tool coverage reads` line; that job failed later on its backup-apply check, not on the reads). Real-Core coverage of the native reads that have unit
and fixture evidence only is HAMCP-697 (D82).

## How to read this table

- **Identifiers (HAMCP601-R1).** `HAMCP-NNN` is a task-register id. In the "Retires in" column, "HAMCP-NNN PR" names the pull
  request that row will open; none of those is opened yet unless a `#` number is given. Every task id in this file is written with
  the `HAMCP-` prefix. Do not read a task id here as the GitHub pull request of the same number: #601, #621, #641 (HAMCP-599,
  personal-data reads), #642, #643, #645, #646 and #652 are earlier merged pull requests (see `V2_4_2_BETA18_RELEASE_NOTES.md` and
  `V2_4_2_BETA19_RELEASE_NOTES.md`), and none of them did this work.
- **Delegated tool** is the key in `ha_core_readmission/routes.py` `DELEGATED_CORE_REQUIREMENTS` (30 keys at the draft base, 20 at the release head; `ha_search` is
  internal-only, so 29 public candidates then). The upstream and exposed names differ for one pair (below).
- **Native twin** is the Engineering tool that answers the same question, checked against `providers/routing.py`
  `TOOL_CAPABILITY_POLICY` and the tool modules at `acb43b4f`.
- **Known differences** come from the 2.14.0 measurement on `a6ad5740`
  (`~/handoffs/hass-mcp-admin-2.14.0-twin-parity-a6ad.md`) and the HAMCP-601 register row. They were NOT re-measured at
  `acb43b4f` for this draft; each retirement PR re-measures its own row and replaces "known" with "closed" or "accepted, disclosed".
- **Disposition** is a proposal until the row's PR is reviewed. `[JOSH]` marks a decision only Josh can make.
  The 2.14 envelope and `guidance_text` gaps (`V2_4_2_BETA18_RELEASE_NOTES.md`) are settled by the parity rule above.

## Name reconciliation (checked in source and policy JSON)

- `ha_manage_blueprints` is the upstream name; the policy JSON exposes it as `ha_get_blueprint`
  (`providers/upstream_blueprint.py:55` requires the pairing). Both are `routes.py` keys. Only `ha_get_blueprint` appears in
  the live listing (ChatGPT exercise on beta.19, ha-mcp 9.2.0).
- `ha_get_operation_status` is `held_for_canary` in the policy JSON and is absent from the live listing. The public
  catalog does not list it. `providers/upstream_read_gateway.py` `run_held_read_canary` dispatches it while the policy entry is
  `held_for_canary`; it also appears in `routes.py`, the policy and registry JSON, tests, fixtures, two scripts and docs.
  `providers/operational_lifecycle.py` uses only `ha_manage_app` / `ha_get_app`. HAMCP-690 (2.17; D77) retired the canary and its held dispatch path; the policy entry stays `held_for_canary` and nothing dispatches it.
- `ha_config_get_yaml` has a `routes.py` key and no policy JSON entry (optional reader, HAMCP-162). Live: present.
- Live count: 27 of the 29 candidates (26 policy-JSON tools plus `ha_config_get_yaml`). The C5 triage counted 26 passthroughs;
  that figure is the orchestrator's and I did not reconcile it line by line against this table.

## The table

| # | Delegated tool | Native twin (acb43b4f) | Known differences (2.14 measurement unless noted) | Disposition for 2.16 | Retires in |
|---|---|---|---|---|---|
| 1 | `ha_config_get_automation` | `get_automation_config` | `config_hash` also when redacted (register row; Codex noted) | close in the HAMCP-601 PR, then retire | HAMCP-730 (2.17) |
| 2 | `ha_config_get_calendar_events` | `get_calendar_events` (new, HAMCP-645) | none measured; twin has no native today | build in HAMCP-645 | HAMCP-730 (2.17) |
| 3 | `ha_config_get_category` | `list_categories` | design 15.1: full parity with named exclusions (paging max 200 vs one reply; long text shortened; hidden-entity text served natively but refused by the twin under enforce) | named exclusions disclosed | HAMCP-601 PR |
| 4 | `ha_config_get_label` | `list_labels` | same as category | named exclusions disclosed | HAMCP-601 PR |
| 5 | `ha_config_get_scene` | `get_scene_config` (new, HAMCP-645) + `list_scenes` | none measured | build in HAMCP-645 | HAMCP-730 (2.17) |
| 6 | `ha_config_get_script` | `get_script_config` | `config_hash` also when redacted; neither read profile attests the script config routes | close in the HAMCP-601 PR, then retire | HAMCP-730 (2.17) |
| 7 | `ha_config_get_yaml` | native YAML reader (HAMCP-642, Builder C) | returns more (includes, packages); same redaction (S9) | C builds | HAMCP-601 PR after HAMCP-642 |
| 8 | `ha_config_list_dashboard_resources` | `list_dashboard_resources` | query strings stay redacted (S6 = A, Josh) | accepted by Josh, disclosed | HAMCP-730 (2.17) |
| 9 | `ha_config_list_groups` | `list_groups` | member cap 200 vs uncapped; page 200 vs 500; entity_id vs friendly_name order; cursor vs offset; hidden listed | close or disclose per gap | HAMCP-601 PR |
| 10 | `ha_config_list_helpers` | `list_helpers` | no type `all`; no helper flows; no person rows; page 200 vs 500; cursor; hidden ids listed | closed by HAMCP-676 (#710): `list_helpers` lists persons, config-flow helpers and YAML helpers; the rest per gap | HAMCP-730 (2.17) |
| 11 | `ha_eval_template` | `render_template` (HAMCP-646) | secret-class input passes through and the output is redacted with the class named (architect ruling under D26, HANDOFF.md:335, not Josh's words); listeners via `read_template_render` (S4 = A); REST and WebSocket render separately; no `timeout`/`report_errors` inputs (HAMCP-710 in 2.17.0 adds `variables`, `timeout`, `strict`, `report_errors` and the admin-only `condition` test; the template error line stays an accepted loss) | closed in HAMCP-646 (Codex); remaining gaps disclosed | HAMCP-730 (2.17) |
| 12 | `ha_get_app` | none; kept | inventory and add-on paths are not retired in 2.16 (D4) | kept until 2.18 | not in 2.16 |
| 13 | `ha_get_automation_traces` | `list_automation_traces`, `get_automation_trace` | `script_ids` refused; timestamp text differs; no detailed logbook entries; dedupe default True vs False; list hint (see hints below) | close or disclose per gap | HAMCP-601 PR |
| 14 | `ha_get_blueprint` / `ha_manage_blueprints` | `get_blueprint`, `list_blueprints` | `used_by` (RCG-095); raw YAML source; 5 more matrix data gaps (file_stem_name, list_count, request_echoes, get_metadata, parsed_config) | close `used_by`; raw YAML [JOSH] | HAMCP-601 PR |
| 15 | `ha_get_device` | `list_devices` | integration diagnostics (register row) | closed by HAMCP-673 (D32, D74, D75): `list_devices include_matter_diagnostics=true` on an exact device_id or entity_id lookup adds `matter_diagnostics` (complete, partial, unavailable with reason, or not_applicable); never by default; no new `get_device` tool. HAMCP-677 (2.17.0) adds `ieee_address` and zwave_js `node_id` to every `list_devices` row (summary, full and lookup), derived from ha-mcp 9.2.0 `_get_device_info` but only from reviewed-format pairs (null otherwise), with a fixed zha, Z2M, connection precedence and null for conflicting zwave_js nodes (accepted B2 choices 3-4) | HAMCP-730 (2.17) |
| 16 | `ha_get_entity` | `list_entity_registry` | native cap raised 50 to 100 ids (D43, Josh "Q-AE all"; ha-mcp 9.2.0 takes 100 per the architect relay); one `get_entries` frame of 100 ids on a real Core is not measured | closed by D43 | HAMCP-601 PR |
| 17 | `ha_get_entity_exposure` | `get_assistant_exposure`, `list_assistant_exposure` | full exposure list was moved to 2.15 (HAMCP-600); not re-measured | re-measure | HAMCP-730 (2.17) |
| 18 | `ha_get_history` | `get_history` | history note and timestamp-format rows (see hints below); 1-8 ids; 168 h window vs twin's 30-day statistics default; 10,000-row plan cap; relative `start_time`/`end_time` added by D43 (`min`, `h`, `d`, `w`, `m` = 30 days; the 168 h window still refuses `1m`, with the chaining recipe) | close or disclose per gap | HAMCP-601 PR |
| 19 | `ha_get_integration` | `get_integration_inspection` + `list_config_entries` (new, HAMCP-645) | config-entry status for all entries is the missing piece | build in HAMCP-645; `include_subentries` (admin token, id/type/title only) in the HAMCP-601 subentries PR (D31(4)); `include_options` in the HAMCP-643 options-reader follow-up; `include_schema` and `include_subentry_schema` are a disclosed 2.16 loss (D31(3)); the substring filter closed by HAMCP-685 (#718) | HAMCP-730 (2.17) |
| 20 | `ha_get_operation_status` | none | `held_for_canary`; absent from the public catalog and the live listing; dispatched only on the held-canary path (`run_held_read_canary`, retired by HAMCP-690); no add-on use | retired, nothing lost to callers (never exposed) | HAMCP-652 |
| 21 | `ha_get_overview` | `get_overview` | personal-data fields moved to 2.15 (HAMCP-599); `OVERVIEW_WITHHELD` names unserved fields | closed by HAMCP-684 (#720): the fields the cautious overview withheld, except the entity rows' registry `name` | HAMCP-730 (2.17) |
| 22 | `ha_get_skill_guide` | none (S5 scope) | only `SKILL.md` and `references/dashboard-guide.md` ship (Builder C owns that wiring); 13 reference files not carried. **Also a governed-write prerequisite (HAMCP601-R2):** `clients/mcp.py` `execute_best_practices_read` calls it for `references/dashboard-guide.md`, and `best_practices_acknowledgement_key` keeps the text only when it matches `I-HAVE-READ-THE-BEST-PRACTICES-GUIDE-[0-9a-f]{8}`; `best_practice_key` runs that read before a governed dashboard write (`providers/upstream_dashboard.py`, `f3_dashboard/gateway.py`). "Unused" describes the assistant-facing skill catalog only. | **Public tool retired unconditionally, disclosed** (architect ruling relayed; unused as an assistant-facing tool per the architect's reading of the HA Admin audit) [JOSH to confirm loss of the 13 files]. Acknowledgement-key ruling (architect, relayed 2026-12-08): the key is ha-mcp's own precondition. Builder C's native dashboard save (HAMCP-641) removes the step, and the key and the upstream call retire together: `clients/mcp.py` `execute_best_practices_read`, the key regexes (`providers/upstream_dashboard.py` `best_practices_acknowledgement_key`, `clients/mcp.py` `validate_dashboard_write_arguments`, and the adapter refusal `ephemeral_bps_receipt_missing` in `f3_dashboard/adapter.py`) and the `routes.py` row are removed by HAMCP-652 only after HAMCP-641 lands. HAMCP-601 and HAMCP-621 do not edit `clients/mcp.py` or `upstream_dashboard.py`. Until HAMCP-641 lands the governed dashboard write still runs the guide read internally; retiring the public `routes.py` entry does not change that. Test required with HAMCP-652: no governed dashboard write sends a guide read, and none fails for lack of a key. | HAMCP-601 PR (public tool); HAMCP-652 (upstream call and key, after HAMCP-641) |
| 23 | `ha_get_state` | `get_entity` | 50 vs 100 ids (Q19(c) accepted by Josh); all-missing error shape | accepted, disclosed | HAMCP-730 (2.17) |
| 24 | `ha_get_system_health` | `get_system_health` | keeps typed values; pending-vs-complete fix is the orchestrator's | orchestrator | HAMCP-601 PR |
| 25 | `ha_get_todo` | `list_todo_lists` + `get_todo_items` (new, HAMCP-645) | personal-data fields moved to 2.15 | build in HAMCP-645 | HAMCP-730 (2.17) |
| 26 | `ha_get_zone` | `list_zones` | personal-data fields moved to 2.15 | re-measure | HAMCP-601 PR |
| 27 | `ha_list_floors_areas` | `list_areas` | none beyond presentation; areas message (see hints below) | presentation not carried | HAMCP-601 PR |
| 28 | `ha_list_services` | `list_services`, `search_services` | translations: applied in `list_services` (HAMCP-674; ha-mcp 9.2.0 fallback chain, placeholders, sections; `translations` reply key); `search_services` is unchanged | closed in HAMCP-674 | HAMCP-730 (2.17) |
| 29 | `ha_search` (internal) | native `ha_search` | flow-helper rows come from the delegated route today | HAMCP-643 | HAMCP-643 PR (before HAMCP-652) |
| - | themes (HAMCP-621) | `list_themes` (new) | no delegated twin in `routes.py`; names, defaults and `themes_not_loaded` only, no CSS bodies | built in HAMCP-621 (draft PR into `release/2.16.0`); the system-health `themes` section stays until HAMCP-601/652 | HAMCP-621 PR; removal in HAMCP-601 / HAMCP-652 |

## Gaps this table cannot yet close

- Row 14: raw YAML source is a named gap since 2.14.
- Row 22: closed. The native skill guide serves the full library (D28), so no reference file is lost. The acknowledgement key was
  ha-mcp's own precondition: HAMCP-641's native save removed the step (row 22, HAMCP601-R2).
- Every "known difference" must be re-measured on the retirement head; this draft does not claim parity for any row.

## ha-mcp presentation not carried, and the hints to name

Envelope shape (`data.success` and the wrapper keys) is not carried for any row. The `guidance_text` rows the 592 parity matrix
(`tests/test_hamcp592_parity_matrix.py`) lists are the hints that need an information check. For each, the retirement PR reads
the hint text from the pinned ha-mcp 9.2.0 source (not read for this draft) and either names the native field that carries the
information or records the loss:

| Row | Matrix paths | Information to confirm survives as a native field |
|---|---|---|
| 18 `ha_get_history` | `metadata.note`, `metadata.timestamp_format` (states and statistics) | timestamp format and timezone: native serves local plus UTC times and `home_assistant_timezone` (matrix PARITY rows); the note text is unread |
| 13 `ha_get_automation_traces` | list `hint` | what the hint points the caller to; unread |
| 27 `ha_list_floors_areas` | `message` | what the message says; unread |
| 15 `ha_get_device` | A8 list reply `usage_hint` (`guidance_text`; `GAPS["A8"]` also has a separate `offset_paging` gap) | re-measured (7359f56c): the three hint strings (`usage_hint`, `mqtt_topic_hint`, `zha_trigger_hint`) are prose; the information is the fields they point at. Native `list_devices` now carries `ieee_address` and zwave_js `node_id` on every row (HAMCP-677); Z2M `friendly_name` equals the row's `name`; `bridge` is presentation (D6); the `zha` and `zwave_js` diagnostics are 2.18 (D3) and the `matter` diagnostics are HAMCP-673 |

Any other hint found while re-measuring a row is added here by that row's PR. Every `guidance_text` path in the 592 matrix module
should have a row here (HAMCP601-R3).

## What the HAMCP-652 negative tests will prove

- The add-on-only allowlist equals the upstream names the retained reviewed release's response contract names for the add-on
  tools (currently `ha_manage_app`, `ha_get_app`); it is derived, not hard-coded.
- No request reaches ha-mcp for any other tool, including the two `ha_call_service` label literals (actual sends tested).

## Notes for the release docs

- `ha_get_operation_status` stayed with the canary until HAMCP-690 (2.17) retired both the canary and its held dispatch path; it was never listed live. The skill-guide upstream call
  is retired (#689) and the native skill guide carries the full library.
- Parity is judged on data (fields, caps, filters, timestamps, completeness). ha-mcp's envelope and prose hints are
  "presentation, not carried"; hints that carried real information are named in this table and kept as native fields.
- Counts in docs derive from `python scripts/codex-context.py --format json` at the release head (118 = 115 registered + 3
  delegated reads), not from this table or remembered values.

## Not checked

- The per-row differences above are the draft record. The final dispositions come from #689 and the item pull requests, and a
  retirement's data parity is stated there, not re-measured here.
- No re-measurement of any row at `acb43b4f`; no live Home Assistant; ha-mcp source and runtime caps not read; the C5 count of 26
  is unreconciled; row 17, 21 and 26 statuses come from release notes, not a fresh read.
