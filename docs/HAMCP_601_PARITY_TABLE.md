# HAMCP-601 / HAMCP-621: parity table for retiring the delegated `ha_*` reads (2.16.0)

Status: draft, docs only. No runtime file changes here. Branch base: `release/2.16.0` at `7884d777`; the twin check and the "not re-measured" statements below stay pinned to `acb43b4f` (the runtime files cited here are the same bytes at both).

Decision record: Josh answered the 2.16.0 build sheet (rev 8, sha `de6d331662ce`) with P1 "Yes" and S1-S11 as recorded in
`architect-outbox/release-2160-named-oks.md` (D20). The goal (D2) is to remove ha-mcp with nothing lost.
S5 scope (ship only `SKILL.md` and `references/dashboard-guide.md`; no new skill tool) is the architect's ruling relayed by the
orchestrator, not Josh's own words; it is disclosed here and in the PR body.

## Parity rule (architect ruling, relayed by the orchestrator 2026-12-08; not Josh's words)

Parity for a retirement is judged on DATA: fields, caps, filters, timestamps and completeness. ha-mcp's response envelope
shape and its prose hints (`guidance_text`) are "ha-mcp presentation, not carried" and do not block a retirement. A hint that
carries real information (for example "results truncated, use offset") must survive as a native field, and each such hint is
named below. This replaces the 2.14 open question on envelope and `guidance_text`; no `[JOSH]` marker remains for it. A twin may
retire on data parity alone. The 2.16.0 release notes have to disclose this rule; no release note in this tree states it yet (the 2.14 notes still leave the
envelope and `guidance_text` question open for Josh).

## How to read this table

- **Identifiers (HAMCP601-R1).** `HAMCP-NNN` is a task-register id. In the "Retires in" column, "HAMCP-NNN PR" names the pull
  request that row will open; none of those is opened yet unless a `#` number is given. Every task id in this file is written with
  the `HAMCP-` prefix. Do not read a task id here as the GitHub pull request of the same number: #601, #621, #641 (HAMCP-599,
  personal-data reads), #642, #643, #645, #646 and #652 are earlier merged pull requests (see `V2_4_2_BETA18_RELEASE_NOTES.md` and
  `V2_4_2_BETA19_RELEASE_NOTES.md`), and none of them did this work.
- **Delegated tool** is the key in `ha_core_readmission/routes.py` `DELEGATED_CORE_REQUIREMENTS` (30 keys; `ha_search` is
  internal-only, so 29 public candidates). The upstream and exposed names differ for one pair (below).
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
  `providers/operational_lifecycle.py` uses only `ha_manage_app` / `ha_get_app`. It retires with the canary in HAMCP-652.
- `ha_config_get_yaml` has a `routes.py` key and no policy JSON entry (optional reader, HAMCP-162). Live: present.
- Live count: 27 of the 29 candidates (26 policy-JSON tools plus `ha_config_get_yaml`). The C5 triage counted 26 passthroughs;
  that figure is the orchestrator's and I did not reconcile it line by line against this table.

## The table

| # | Delegated tool | Native twin (acb43b4f) | Known differences (2.14 measurement unless noted) | Disposition for 2.16 | Retires in |
|---|---|---|---|---|---|
| 1 | `ha_config_get_automation` | `get_automation_config` | `config_hash` also when redacted (register row; Codex noted) | close in the HAMCP-601 PR, then retire | HAMCP-601 PR |
| 2 | `ha_config_get_calendar_events` | `get_calendar_events` (new, HAMCP-645) | none measured; twin has no native today | build in HAMCP-645 | HAMCP-601 PR after HAMCP-645 |
| 3 | `ha_config_get_category` | `list_categories` | design 15.1: full parity with named exclusions (paging max 200 vs one reply; long text shortened; hidden-entity text served natively but refused by the twin under enforce) | named exclusions disclosed | HAMCP-601 PR |
| 4 | `ha_config_get_label` | `list_labels` | same as category | named exclusions disclosed | HAMCP-601 PR |
| 5 | `ha_config_get_scene` | `get_scene_config` (new, HAMCP-645) + `list_scenes` | none measured | build in HAMCP-645 | HAMCP-601 PR after HAMCP-645 |
| 6 | `ha_config_get_script` | `get_script_config` | `config_hash` also when redacted; neither read profile attests the script config routes | close in the HAMCP-601 PR, then retire | HAMCP-601 PR |
| 7 | `ha_config_get_yaml` | native YAML reader (HAMCP-642, Builder C) | returns more (includes, packages); same redaction (S9) | C builds | HAMCP-601 PR after HAMCP-642 |
| 8 | `ha_config_list_dashboard_resources` | `list_dashboard_resources` | query strings stay redacted (S6 = A, Josh) | accepted by Josh, disclosed | HAMCP-601 PR |
| 9 | `ha_config_list_groups` | `list_groups` | member cap 200 vs uncapped; page 200 vs 500; entity_id vs friendly_name order; cursor vs offset; hidden listed | close or disclose per gap | HAMCP-601 PR |
| 10 | `ha_config_list_helpers` | `list_helpers` | no type `all`; no helper flows; no person rows; page 200 vs 500; cursor; hidden ids listed | flows and persons via HAMCP-645 (`list_config_flows`, `list_persons`); rest per gap | HAMCP-601 PR after HAMCP-645 |
| 11 | `ha_eval_template` | `render_template` (HAMCP-646) | secret-class input passes through and the output is redacted with the class named (architect ruling under D26, HANDOFF.md:335, not Josh's words); listeners via `read_template_render` (S4 = A); REST and WebSocket render separately; no `timeout`/`report_errors` inputs | closed in HAMCP-646 (Codex); remaining gaps disclosed | HAMCP-601 PR after HAMCP-646 |
| 12 | `ha_get_app` | none; kept | inventory and add-on paths are not retired in 2.16 (D4) | kept until 2.17 | not in 2.16 |
| 13 | `ha_get_automation_traces` | `list_automation_traces`, `get_automation_trace` | `script_ids` refused; timestamp text differs; no detailed logbook entries; dedupe default True vs False; list hint (see hints below) | close or disclose per gap | HAMCP-601 PR |
| 14 | `ha_get_blueprint` / `ha_manage_blueprints` | `get_blueprint`, `list_blueprints` | `used_by` (RCG-095); raw YAML source; 5 more matrix data gaps (file_stem_name, list_count, request_echoes, get_metadata, parsed_config) | close `used_by`; raw YAML [JOSH] | HAMCP-601 PR |
| 15 | `ha_get_device` | `list_devices` | integration diagnostics (register row) | closed by HAMCP-673 (D32, D74, D75): `list_devices include_matter_diagnostics=true` on an exact device_id or entity_id lookup adds `matter_diagnostics` (complete, partial, unavailable with reason, or not_applicable); never by default; no new `get_device` tool | HAMCP-673 PR, then retire in the HAMCP-601 PR |
| 16 | `ha_get_entity` | `list_entity_registry` | native cap raised 50 to 100 ids (D43, Josh "Q-AE all"; ha-mcp 9.2.0 takes 100 per the architect relay); one `get_entries` frame of 100 ids on a real Core is not measured | closed by D43 | HAMCP-601 PR |
| 17 | `ha_get_entity_exposure` | `get_assistant_exposure`, `list_assistant_exposure` | full exposure list was moved to 2.15 (HAMCP-600); not re-measured | re-measure | HAMCP-601 PR |
| 18 | `ha_get_history` | `get_history` | history note and timestamp-format rows (see hints below); 1-8 ids; 168 h window vs twin's 30-day statistics default; 10,000-row plan cap; relative `start_time`/`end_time` added by D43 (`min`, `h`, `d`, `w`, `m` = 30 days; the 168 h window still refuses `1m`, with the chaining recipe) | close or disclose per gap | HAMCP-601 PR |
| 19 | `ha_get_integration` | `get_integration_inspection` + `list_config_entries` (new, HAMCP-645) | config-entry status for all entries is the missing piece | build in HAMCP-645; `include_subentries` (admin token, id/type/title only) in the HAMCP-601 subentries PR (D31(4)); `include_options` in the HAMCP-643 options-reader follow-up; `include_schema` and `include_subentry_schema` are a disclosed 2.16 loss (D31(3)) | HAMCP-601 PR after HAMCP-645 |
| 20 | `ha_get_operation_status` | none | `held_for_canary`; absent from the public catalog and the live listing; dispatched only on the held-canary path (`run_held_read_canary`); no add-on use | retired, nothing lost to callers (never exposed) | HAMCP-652 |
| 21 | `ha_get_overview` | `get_overview` | personal-data fields moved to 2.15 (HAMCP-599); `OVERVIEW_WITHHELD` names unserved fields | re-measure | HAMCP-601 PR |
| 22 | `ha_get_skill_guide` | none (S5 scope) | only `SKILL.md` and `references/dashboard-guide.md` ship (Builder C owns that wiring); 13 reference files not carried. **Also a governed-write prerequisite (HAMCP601-R2):** `clients/mcp.py` `execute_best_practices_read` calls it for `references/dashboard-guide.md`, and `best_practices_acknowledgement_key` keeps the text only when it matches `I-HAVE-READ-THE-BEST-PRACTICES-GUIDE-[0-9a-f]{8}`; `best_practice_key` runs that read before a governed dashboard write (`providers/upstream_dashboard.py`, `f3_dashboard/gateway.py`). "Unused" describes the assistant-facing skill catalog only. | **Public tool retired unconditionally, disclosed** (architect ruling relayed; unused as an assistant-facing tool per the architect's reading of the HA Admin audit) [JOSH to confirm loss of the 13 files]. Acknowledgement-key ruling (architect, relayed 2026-12-08): the key is ha-mcp's own precondition. Builder C's native dashboard save (HAMCP-641) removes the step, and the key and the upstream call retire together: `clients/mcp.py` `execute_best_practices_read`, the key regexes (`providers/upstream_dashboard.py` `best_practices_acknowledgement_key`, `clients/mcp.py` `validate_dashboard_write_arguments`, and the adapter refusal `ephemeral_bps_receipt_missing` in `f3_dashboard/adapter.py`) and the `routes.py` row are removed by HAMCP-652 only after HAMCP-641 lands. HAMCP-601 and HAMCP-621 do not edit `clients/mcp.py` or `upstream_dashboard.py`. Until HAMCP-641 lands the governed dashboard write still runs the guide read internally; retiring the public `routes.py` entry does not change that. Test required with HAMCP-652: no governed dashboard write sends a guide read, and none fails for lack of a key. | HAMCP-601 PR (public tool); HAMCP-652 (upstream call and key, after HAMCP-641) |
| 23 | `ha_get_state` | `get_entity` | 50 vs 100 ids (Q19(c) accepted by Josh); all-missing error shape | accepted, disclosed | after Builder D (HAMCP-601 last) |
| 24 | `ha_get_system_health` | `get_system_health` | keeps typed values; pending-vs-complete fix is the orchestrator's | orchestrator | HAMCP-601 PR |
| 25 | `ha_get_todo` | `list_todo_lists` + `get_todo_items` (new, HAMCP-645) | personal-data fields moved to 2.15 | build in HAMCP-645 | HAMCP-601 PR after HAMCP-645 |
| 26 | `ha_get_zone` | `list_zones` | personal-data fields moved to 2.15 | re-measure | HAMCP-601 PR |
| 27 | `ha_list_floors_areas` | `list_areas` | none beyond presentation; areas message (see hints below) | presentation not carried | HAMCP-601 PR |
| 28 | `ha_list_services` | `list_services`, `search_services` | translations: applied in `list_services` (HAMCP-674; ha-mcp 9.2.0 fallback chain, placeholders, sections; `translations` reply key); `search_services` is unchanged | closed in HAMCP-674 | HAMCP-674 PR |
| 29 | `ha_search` (internal) | native `ha_search` | flow-helper rows come from the delegated route today | HAMCP-643 | HAMCP-643 PR (before HAMCP-652) |
| - | themes (HAMCP-621) | `list_themes` (new) | no delegated twin in `routes.py`; names, defaults and `themes_not_loaded` only, no CSS bodies | built in HAMCP-621 (draft PR into `release/2.16.0`); the system-health `themes` section stays until HAMCP-601/652 | HAMCP-621 PR; removal in HAMCP-601 / HAMCP-652 |

## Gaps this table cannot yet close

- Row 14: raw YAML source is a named gap since 2.14.
- Row 22: the loss of 13 reference files is a disclosed loss; D2 says nothing lost, so Josh should see it named in the release notes.
  The acknowledgement key is ha-mcp's own precondition: HAMCP-641's native save removes the step and the key retires with the upstream call (row 22, HAMCP601-R2).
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
| 15 `ha_get_device` | A8 list reply `usage_hint` (`guidance_text`; `GAPS["A8"]` also has a separate `offset_paging` gap) | what the hint tells the caller; unread |

Any other hint found while re-measuring a row is added here by that row's PR. Every `guidance_text` path in the 592 matrix module
should have a row here (HAMCP601-R3).

## What the HAMCP-652 negative tests will prove

- The add-on-only allowlist equals the upstream names the retained reviewed release's response contract names for the add-on
  tools (currently `ha_manage_app`, `ha_get_app`); it is derived, not hard-coded.
- No request reaches ha-mcp for any other tool, including the two `ha_call_service` label literals (actual sends tested).

## Notes for the release docs

- `ha_get_operation_status` and the skill-guide reference files go away; the first was never listed live. The skill-guide upstream call
  and its acknowledgement key retire together with the ha-mcp write path, in HAMCP-652 after HAMCP-641 lands.
- Parity is judged on data (fields, caps, filters, timestamps, completeness). ha-mcp's envelope and prose hints are
  "presentation, not carried"; hints that carried real information are named in this table and kept as native fields.
- Counts in docs must use this table, not remembered values.

## Not checked

- No re-measurement of any row at `acb43b4f`; no live Home Assistant; ha-mcp source and runtime caps not read; the C5 count of 26
  is unreconciled; row 17, 21 and 26 statuses come from release notes, not a fresh read.
