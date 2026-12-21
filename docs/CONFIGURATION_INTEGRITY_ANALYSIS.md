# Configuration Integrity Analysis

`configuration_integrity_analysis` is the Beta 17 Engineering-native,
read-only system-wide configuration audit. Beta 18 hardens the shared reference
classifier used by this tool and the other dependency-index consumers. It
correlates the shared dependency index with one complete current-state inventory
and one entity-registry inventory. It does not mutate Home Assistant, execute a
service, generate a cleanup command, or create a governance plan.

## Input contract

```json
{
  "source_types": [
    "automation",
    "blueprint",
    "script",
    "scene",
    "group",
    "template",
    "dashboard"
  ],
  "finding_types": [
    "missing_entity_reference",
    "disabled_entity_reference",
    "registry_only_entity_reference",
    "unavailable_entity_reference",
    "orphan_registry_candidate",
    "unresolved_dynamic_reference"
  ],
  "include_orphan_candidates": true,
  "detail_level": "standard",
  "limit": 20,
  "cursor": "",
  "refresh_index": false,
  "severities": []
}
```

Empty `source_types`, `finding_types` and `severities` arrays select every
supported value. `detail_level` is `summary`, `standard`, `evidence`, or
`compact`. `limit` is 1–100; detail-specific response caps may lower the
effective page size and are reported explicitly. `cursor` is an opaque signed
continuation token. `refresh_index=true` is valid only on a first-page request.
`severities` may contain `high`, `medium`, `low`, and `info`.

### Walking every finding (HAMCP-473)

To walk the whole result, request `detail_level=compact` with `limit=100` and
follow `next_cursor` until it is `null`. Narrow the walk with `severities`,
`finding_types`, or `source_types`.

- **Compact records.** A compact finding keeps only `finding_id`,
  `finding_type`, `severity`, `confidence`, `target_entity_id`, `source_type`,
  `source_id`, `source_entity_id`, `configuration_paths` (at most three),
  `disabled_classification`, `manual_review_required`, and
  `remediation_required`, plus `configuration_path_count`, the number of paths
  a `standard` read of the same finding returns (at most 20). Since HAMCP-748
  the count appears only when it is above three, that is when the compact list
  is short; read the finding with `standard` for the rest. Since HAMCP-748 a
  compact row also omits the four keys whose value equals the page's
  `compact_row_defaults` (see below). It carries no explanation, remediation text, evidence
  records, or excerpts. `evidence_references` is empty. The dynamic reference
  summary keeps its counts and reports `review_items_omitted: true` in place of
  `review_items`. Use `standard` or `evidence` with a narrowed query to read the
  text for chosen findings.
- **Page size.** Compact pages hold up to 100 findings (the detail cap is 100).
  A synthetic walk of 1,282 findings under a 60,000-character limit returns 13
  pages, each full except the last, from one provider read.
- **Severity filter.** The filter applies after classification and before the
  2,000-finding whole-analysis bound. `finding_count`, `findings_by_severity`,
  and the other finding totals describe the filtered result (the dynamic
  reference count does not; see below), and a narrowed query says
  so: `counter_semantics.finding_count` is
  `selected_severity_findings_within_whole_bounded_analysis` and
  `counter_semantics.findings_by_severity` is `selected_severities_only`. A
  zero in `findings_by_severity` for a severity that was not selected means
  "not counted", not "none found"; read `severity_filter.excluded_by_severity`
  for those. A filtered walk still reads the same evidence: the provider call
  is unchanged.
- **Dynamic reference count under a filter.** `unresolved_dynamic_reference_count`
  and `dynamic_reference_summary.unresolved_in_requested_scope_count` are not
  filtered: they count every in-scope dynamic reference, before the severities
  filter and before equal references coalesce (HAMCP-491). They feed the
  assessment, which is taken before the filter too, so
  `severities=["high"]` can return `finding_count: 0` with a nonzero dynamic
  count. `counter_semantics.unresolved_dynamic_reference_count` is
  `in_scope_dynamic_references_before_severity_filter` on every response, with
  or without a filter. `dynamic_reference_summary.reported_finding_count` is
  the filtered finding count.
- **Assessment under a filter.** Findings the filter hides still need review.
  `final_assessment` and `manual_review_required` are taken before the filter,
  so `severities=["info"]` over a result with only high findings returns no
  findings and `review_required`, never `no_confirmed_integrity_findings`. A
  narrowed query adds `severity_filter` on every page: the `severities`
  requested, `excluded_finding_count`, `excluded_by_severity` (the excluded
  count for each severity not selected), `truncated_selected_count` (selected
  findings dropped by the 2,000-finding bound, `0` unless the bound was
  reached, which also makes the result `partial`), and
  `assessment_includes_excluded_findings: true`. `finding_count`,
  `excluded_finding_count` and `truncated_selected_count` add up to the
  classified total. A query without a filter has no `severity_filter` key and
  keeps the unfiltered `counter_semantics`.
- **Health counters and audit.** The cumulative integrity counters in health
  output add the counts of each analysis's query, so a filtered query adds its
  filtered `finding_count` and `findings_by_severity`, not the classified
  totals. The tool's audit arguments keep `detail_level` but not
  `severities`. Changing either needs a file outside this item's authorized
  set. HAMCP-764 (2.19.0) records `severities`; see Observability and audit.
- **Cursor binding.** `severities` and `detail_level` are part of the query
  fingerprint. Changing either during a walk returns `stale_cursor`; the
  original arguments resume the walk.
- **Unchanged rules.** Omitting `severities`, or passing an empty array or all
  four values, gives the same result as before. Refusals, the credential
  screen, partial status, ordering, totals, the snapshot TTL and capacity, and
  `summary`/`standard`/`evidence` output are unchanged.

### Migration review (HAMCP-473 public input schema)

Josh authorized this additive schema change (2.9.1 C/E build block,
2026-11-24 decision 2).

- **Change.** One optional input, `severities` (array of the four severities,
  default `[]`), and one new `detail_level` value, `compact`. No input is
  removed, renamed, retyped or made required. No output field is removed from
  `summary`, `standard` or `evidence`. The new output keys,
  `severity_filter` and `counter_semantics.findings_by_severity`, and the
  filtered `counter_semantics.finding_count` value, appear only when the new
  input narrows the query. `configuration_path_count` appears only on
  `compact` findings (since HAMCP-748, only when the list was cut).
- **Existing clients.** A call that omits both returns the same findings,
  evidence, totals and summaries as before
  (`test_standard_detail_is_unchanged_by_the_new_inputs`). The default
  `detail_level` stays `standard`.
- **Cursors.** A cursor issued before the upgrade does not survive it in any
  case (the snapshot store is in memory). A cursor issued after it is bound to
  both new inputs.
- **Persisted formats.** None change. Snapshots are in memory only.
- **Catalog and descriptors.** The tool count, category, risk, route,
  provider and policy are unchanged. The descriptor gains the input and two
  description lines; the historical descriptor pins remove exactly those
  through `tests/hamcp473_descriptor_changes.py` and must otherwise match.
- **Rollback.** Rolling back removes the inputs from the descriptor. How an
  older build treats a client that still sends them was not tested here; a
  client should re-read `tools/list` after a rollback.


### Counts, per-type paging and slimmer pages (HAMCP-748)

Release 2.18.0 adds two optional inputs and makes compact walks shorter
(architect ruling for the 2.18.0 build, E1a-E1d).

- **`counts_only`.** `counts_only=true` returns the first page's whole-analysis
  totals and coverage (`finding_count`, `findings_by_type`,
  `findings_by_severity`, `findings_by_source_type`, the unique counts, the
  coverage matrix and limitations) with `findings: []`. It makes one provider
  read, keeps no pagination snapshot and issues no cursor.
  `pagination.mode` is `counts_only`; `pagination.how_to_walk` names the
  compact walk that reads the rows (`null` when there are no findings). It is
  valid only on a first page: with a `cursor` it is refused
  (`invalid_request`, `first_page_only_when_cursor_absent`).
- **`group_by`.** With `counts_only`, `group_by=target_entity` or
  `group_by=source_object` adds `groups`: the largest groups first (ties by
  id), at most 100. A target group is `target_entity_id`, `finding_count` and
  `source_object_count`; a source group is `source_type`, `source_id`,
  `finding_count` and `target_entity_count`. `total_groups`,
  `returned_groups`, `omitted_groups`, `clamped` and `clamp_reason`
  (`maximum_group_limit`, or the page bound when long ids make 100 groups too
  large) say what was cut. `ungrouped_finding_count` counts findings without
  that key (for example dynamic references have no target). Without
  `counts_only` it is refused (`counts_only_required`); an unknown value is
  `unsupported_value`.
- **Per-type paging.** There is no separate per-type mode: `finding_types`
  and `severities` narrow the walk to one type or severity, and its
  `finding_count` and cursor cover only that selection.
- **Slimmer compact rows.** A compact page carries `compact_row_defaults`
  (`confidence: exact`, `disabled_classification: not_disabled`,
  `manual_review_required: true`, `remediation_required: true`). A compact
  row omits each of those keys when its value equals the default; fill them
  in from `compact_row_defaults`. A row whose value differs keeps the key.
  `configuration_path_count` now appears only when the compact list cut
  paths (more than three). `standard` and `evidence` rows are unchanged.
- **Continuation pages.** A page read with `next_cursor` carries
  `envelope: continuation`, its findings and their evidence, the cursor,
  `final_assessment`, `result_status`, the scalar totals
  (`finding_count`, `findings_by_severity`, `findings_by_source_type`, the
  unique counts, `unresolved_dynamic_reference_count`,
  `manual_review_required`), any `severity_filter`, and
  `compact_row_defaults` on compact pages. It no longer repeats
  `service_name_check` or the `bounded_sources` fields (it already omitted the
  coverage matrix, limitations, counter semantics, index provenance,
  dynamic-reference summary, `findings_by_type` and timing details); they are
  on the first page. Its metadata keeps only `routing`.
- **Fewer renders.** The wrapper tells the service its page budget, and the
  service sizes the page from the exact compact size of each row. A page is
  usually rendered twice (before: eight or nine times). The page returned is
  still the largest the final screen accepts.
- **Full-walk measurement.** Synthetic house, 1,394 findings with long ids,
  in process with a fake provider (no Home Assistant, no network, no MCP
  transport), on scriptbox, with the same script before (at `d5fe4b3b`) and
  after. The 1,394 times are the median of three runs; the other rows are one
  run each. Byte totals vary by a few bytes between runs (generated ids):

  | Walk | Calls | Bytes returned | Time in process | Renders per page |
  | --- | --- | --- | --- | --- |
  | 1,394 findings, before | 34 | 791,632 | 5.5 s | 8-9 |
  | 1,394 findings, after | 24 | 568,433 | 1.1 s | 2 |
  | 2,000 findings (the bound), before | 48 | 1,137,289 | 7.9 s | 8-9 |
  | 2,000 findings (the bound), after | 35 | 816,477 | 1.6 s | 2 |
  | `counts_only` (1,394) | 1 | 13,160 | 0.10 s | 1 |
  | `counts_only` + `group_by=target_entity` | 1 | 21,591 | 0.06 s | 2 |

  The first page holds about 37 rows, a continuation page 55-64. A real walk
  adds one provider read (first page only) and the transport time of each
  call; neither was measured here. Shorter ids give more rows per page.

### Migration review (HAMCP-748 public input schema)

- **Change.** Two optional inputs, `counts_only` (boolean, default `false`)
  and `group_by` (`""`, `target_entity` or `source_object`, default `""`).
  No input is removed, renamed, retyped or made required. A call that omits
  both returns the same findings and totals as before.
- **Output changes for existing calls.** Compact rows omit their default
  values and drop `configuration_path_count` when nothing was cut; compact
  pages add `compact_row_defaults`; continuation pages drop
  `service_name_check` and the `bounded_sources` fields and add the warning
  naming them. A client that reads a compact row's `confidence`,
  `disabled_classification`, `manual_review_required` or
  `remediation_required` must fall back to `compact_row_defaults`.
- **Cursors.** Cursors are in memory and do not survive the upgrade.
  `counts_only` issues none.
- **Audit.** The tool's audit arguments do not record `counts_only` or
  `group_by` (nor `severities`, as before). The allowlist lives in
  `ha_mcp_engineering/routing.py`, outside this item's file scope; this is a
  follow-up. HAMCP-764 (2.19.0) records both; see Observability and audit.
- **Catalog and descriptors.** Tool count, category, risk, route, provider
  and policy are unchanged. The descriptor gains the two inputs and four
  description lines; the historical descriptor pins remove exactly those
  through `tests/hamcp748_descriptor_changes.py` and must otherwise match.
- **Rollback.** Rolling back removes the inputs from the descriptor and
  restores the longer pages; a client should re-read `tools/list`.

The capability catalog declares category `analysis`, lifecycle
`beta_native`, risk `read`, route `engineering_native`, provider
`engineering`, and policy `global_configuration_integrity_read`. Standard HA
MCP has no exact global integrity mapping and no fallback is allowed.

## Evidence collection and source coverage

A new analysis performs, at most:

1. one lookup or build of the shared dependency index;
2. one bounded complete `/states` read;
3. one `config/entity_registry/list` WebSocket read; and
4. deterministic local classification over sanitized normalized sets.

There is no request per reference or entity. Provider activity is bounded and
concurrent inventory timing distinguishes cumulative attempts from current
wall-clock time. Every response reports current states, entity registry,
automation, blueprint, script, scene, group, template, and dashboard coverage
as `complete`, `partial`, `not_supported`, `not_requested`, or `failed`.
Unsupported requested sources prevent a complete assessment. Unsupported but
unrequested sources do not make a deliberately scoped assessment partial.

The current dependency provider supports automation and bounded blueprint
evidence. Scripts and templates come from the index's script diagnostic and
reference partition (HAMCP-482); scenes, groups and dashboards from the
partition (HAMCP-267). Included YAML files, custom-integration
configuration, external systems, and runtime history are reported honestly
when unsupported. The server never turns absent evidence from an unsupported
source into a clean conclusion.

### Scene, group and dashboard references (HAMCP-267)

Scene, group and dashboard references come from the HAMCP-227 diagnostic
partition that the dependency index build already read
(`snapshot.global_sources`, after its authority check). The analysis makes no
request of its own for them. Scene and group references are loaded
membership from state attributes (`$.attributes.entity_id[n]`), not stored
configuration, and keep that label. Dashboard references carry the exact
card path and the `upstream_dashboard` provider. Membership state never
raises a finding's severity: an `on` group is not an enabled consumer.

- Each partition row maps to the source row: `complete` stays complete,
  `partial` stays partial with its counted warnings, and `unavailable`
  becomes `failed` with its reason (for example
  `dashboard_scan_budget_exhausted: 1`, a list failure, or a missing
  reader). Templates join the partition as described under HAMCP-482.
- When dashboard provider authority changes, cached dashboard evidence is
  withheld and the dashboard row is `failed`; the cached reader is not
  re-read.
- At most 10,000 partition references are evaluated; any overflow is counted
  as `integrity_partition_reference_limit: N` and makes the affected row
  partial.
- Orphan candidates are suppressed by any partition reference. While a
  requested partition source is incomplete, the response warns that orphan
  candidates may include entities that source references.
- `source_types` scoping applies: an excluded source contributes nothing.
- A cursor is bound to the partition's visible fingerprint, folded with the
  visible script fingerprint (HAMCP-482). A partition or script evidence
  change, an authority change or a failed identity read makes a
  continuation `STALE_CURSOR` (`diagnostic_evidence_changed`); the same
  change between collection and snapshot commit refuses the page
  (`ANALYSIS_UNAVAILABLE`, `index_changed_before_snapshot_commit`).
- When no partition exists (an older snapshot), the rows stay
  `not_supported` as before.

The partition and the script diagnostic are outside the snapshot fingerprint
and the helper obligation ledger, so none of this changes a governance
binding.

### Script and template references (HAMCP-482)

Script references come from the script diagnostic the dependency index build
already read (`snapshot.script_diagnostics`, HAMCP-212) and from YAML-only
scripts in the partition (HAMCP-264). Template references are the YAML
template entities in the partition. The analysis reads each diagnostic once
through its authority check and makes no request of its own; it opens no
options flow and sends no write.

- **Each script once.** A loaded or stored read is authoritative for its
  script; a YAML copy of the same script is skipped. A YAML-only script is
  added once. A literal script invocation (`script.turn_on` with a target,
  or `script.<key>` for a known script) replaces any other copy at the same
  source, path and target, as in `entity_dependency_analysis`.
- **Own budgets.** At most 10,000 script references
  (`MAX_SCRIPT_REFERENCES`, after deduplication, script invocations first)
  and 1,000 script dynamic references (`MAX_SCRIPT_DYNAMIC_REFERENCES`) are
  evaluated. Overflow is counted on the script row as
  `integrity_script_reference_limit: N` or
  `integrity_script_dynamic_reference_limit: N` and makes it partial.
  Dropped scripts are named, with the bound and its value, in
  `bounded_sources`, the list of at most 50 entries that every bounded
  source shares; `bounded_sources_omitted` and the row's count cover the
  rest. An automation's invocation of a script is an automation reference
  and does not use the script budget. It carries the calling automation's
  name and state, so its severity does not change: from the copy it
  replaces, else from another finding of that automation in the same
  index, else the automation's current state (the state only). Templates
  share the 10,000-reference partition budget with scenes, groups and
  dashboards.
- **Severity.** A script entity's `on` or `off` is not consumer enablement,
  and a template entity has no consumer state, so neither raises or lowers
  a finding: their missing references are medium, without `source_enabled`.
- **Coverage.** The script row is `partial` while any script evidence was
  read; its warnings name what is not read (blueprint bodies, dynamic
  invocations and the like). When script provider authority changes, loaded
  and stored script evidence is withheld and YAML-only scripts, including
  YAML copies of withheld scripts, remain. The row stays `partial` while
  any YAML script was read, even one with no entity reference (a device or
  area target is not resolved), and is `failed` when none was read. It is
  never reported as unavailable.
- **Dynamic references.** A script template is an
  `unresolved_dynamic_reference` with no invented target. A YAML template's
  dynamic expression stays a count on the template row
  (`template_dynamic_reference_unresolved: N`) and is not itemized.
- **Orphans.** A script or template reference clears an orphan candidate.
  While the script or template row is incomplete, the orphan warning names
  it among the incompletely read sources.
- **Not checked.** Whether a called service exists, and device or area
  targets, are not checked by this analysis.

## Entity-reference classification

Dotted syntax alone is not evidence of an entity reference. Beta 17 scanned
generic dotted tokens inside some bracketed templates, which allowed decimals
and member expressions such as `1.1`, `c.id`, and `ns.lines` to enter the shared
index as exact edges. Beta 18 removes that global scan at the shared extraction
boundary. Ignoring confirmed non-entity text is not a coverage failure.

An exact reference requires both a trusted context and a canonical literal ID.
Trusted structured contexts are explicit `entity_id` values, including bounded
lists, under triggers, conditions, action targets/data, nested choose/if/repeat
structures, group membership, scenes, and supported blueprint inputs. Service,
device, area, message, description, and arbitrary variable fields are not
promoted merely because their values contain a period.

The centralized literal helper list is:

- `states('sensor.example')`
- `is_state('binary_sensor.example', 'on')`
- `is_state_attr('climate.example', 'hvac_mode', 'cool')`
- `state_attr('sensor.example', 'unit_of_measurement')`
- `expand('group.example')`

Literal `states['sensor.example']` and `states.sensor.example` lookups remain
supported. The bounded tokenizer examines only template code outside comments
and quoted prose; it never executes Jinja. A recognized helper or `states[...]`
lookup with a dynamic argument becomes target-free
`unresolved_dynamic_reference` evidence. General attribute access such as
`c.name`, URLs, hostnames, IP addresses, versions, filenames, package names,
service names, UUIDs, MAC addresses, and free-form prose are ignored.

Canonical IDs contain exactly one period, non-empty lowercase ASCII
alphanumeric/underscore components, at least one letter in each component, and
at most 255 characters. Whitespace, uppercase, extra periods, numeric-only
components, template syntax, URLs, versions, and IP addresses are rejected.
Domains are not allow-listed, so valid custom-integration domains remain
supported. Context plus validation establishes exact evidence; the validator is
never used as a free-text detector.

## Finding classifications

`missing_entity_reference` is an exact canonical static reference whose target
is absent from both the state machine and entity registry. Arbitrary text,
malformed values, service names, device or area IDs, and unresolved templates
cannot create this finding.

`disabled_entity_reference` is an exact static reference to an entity-registry
entry with `disabled_by`. Results distinguish user-disabled,
integration-disabled, and other disabled entries. This is a review risk, not a
claim that the reference is broken.

`registry_only_entity_reference` is an exact static reference to a registry
entry with no current state and no explicit disabled classification. It may be
unloaded, temporarily absent, or stale; the evidence cannot decide safely.

`unavailable_entity_reference` (HAMCP-226) is an exact static reference to
an entity that exists in the state machine, is not registry-disabled, and whose
current state is `unavailable` or `unknown`. The finding carries
`target_state` (`unavailable` or `unknown`) and `target_last_changed`, the
state's ISO 8601 `last_changed` when Home Assistant reports a well-formed one
(omitted otherwise; a malformed value is never shown). Precedence is
deterministic: an absent target is `missing_entity_reference`, a
registry-disabled target is `disabled_entity_reference`, a registry entry with
no state is `registry_only_entity_reference`, and an available target creates
no finding. One finding is reported per source object and target.

`orphan_registry_candidate` is a registry entry with no state and no exact
inbound reference in the inspected full dependency scope. It is only a manual
review candidate. A state value of `unavailable` still means the entity exists
and never creates this candidate. Candidate generation is omitted when source
filtering hides possible consumers or the foundational inventories fail.

`unresolved_dynamic_reference` is a requested-scope template or expression
capable of selecting entity IDs that cannot be resolved statically. It has
limited confidence, preserves a bounded source ID and configuration path, and
never invents a target entity ID.

## Severity and assessment

- High: an exact missing reference from an enabled consumer.
- Medium: a missing reference from a disabled or unknown-state consumer; a
  disabled or registry-only target; an `unavailable` target referenced by an
  enabled consumer; an unresolved requested-scope dynamic reference; or
  incomplete required coverage.
- Low: a conservative orphan-registry candidate; an `unavailable` target
  referenced by a disabled consumer; an `unknown` target referenced by an
  enabled consumer.
- Info: an `unknown` target referenced by a disabled consumer; otherwise
  reserved for useful non-defect relationships.

Script and template references are medium at most: neither carries consumer
enablement (HAMCP-482). Repeated paths do not increase severity. Final
assessments are `review_required`, `no_confirmed_integrity_findings`, or
`assessment_incomplete`. The tool deliberately avoids “safe” and “clean”.

## Deduplication and result counters

Exact findings are deterministically grouped by finding type, target entity,
source type, and source ID. All unique bounded configuration paths remain on
that one finding. Different source objects remain different findings. Orphan
candidates are one per registry entry. Dynamic findings are one per source
object, path, and distinct evidence: equal references at one path coalesce,
and references at one path that differ (for example in excerpt or upstream
evidence ID) stay separate findings. Every finding has its own `finding_id`
(HAMCP-490). The first dynamic finding at a path keeps the path-based ID; each
other finding at that path adds its evidence reference ID to the hash, so
compact rows, which omit evidence, still differ by `finding_id`. Finding IDs and
ordering are deterministic.

Whole-analysis fields are:

- `finding_count` and totals by severity, finding type, and source type;
- `unique_source_object_count`;
- `unique_target_entity_count`;
- `unique_orphan_candidate_count`;
- `unresolved_dynamic_reference_count`, the in-scope dynamic references as
  read, before equal references coalesce, so it can exceed the number of
  `unresolved_dynamic_reference` findings;
- `manual_review_required`, `final_assessment`, and `result_status`.

Severity and type totals each sum to `finding_count`. Source totals cover only
findings that have a source object; orphan candidates intentionally have none.
Pagination never changes whole-analysis totals.

## Named bound overruns

A source whose configuration exceeded a dependency-analysis bound (for example
a template over `MAX_TEMPLATE_SOURCE_CHARS`, or more than
`MAX_DOCUMENT_OBLIGATIONS` obligations) could reference any target, so it is
named (HAMCP-226). `bounded_sources` lists at most 50 entries
`{source_type, source_id, source_entity_id, reason_code, bound, bound_value}`
in deterministic order, one per source and reason code. `bound` and
`bound_value` are the name and value of the enforcing constant; an unknown
reason code is listed with `bound: "unclassified"` and `bound_value: null`.
Read failures are coverage failures, not bounds, and are not listed.
`bounded_sources_omitted` counts entries after the first 50,
`bounded_sources_withheld` counts sources whose identifier the credential
screen withheld (counted, never named), and `bounded_source_total` is the
whole count. The accounting is exact at the production limits (review 1,
M3): scripts keep one coverage-failure terminal per distinct source and reason
code, so a scan of `MAX_SCRIPT_SOURCES` scripts is never cut before naming,
and the listed, omitted and withheld entries always sum to the total. A
non-zero total adds a fixed warning and makes the result partial. The same fields appear in `entity_dependency_analysis` (for every
requested-scope bounded source, whatever the target) and in the helper
dependency binding, where they are disclosure only and outside
`evidence_fingerprint`.

HAMCP-308: each entry also carries `bound_cause` and `extraction_reason`.
When an obligation's own evidence lost target detail and its own reason names
no bound, `bound_cause` is `{field, kind, constant, bound_value,
observed_bytes}`. `field` is the evidence list that lost detail
(`exact_entity_ids`, `literal_selectors`, `context_provenance` or
`possible_entity_domains`). `kind` is `value` (one value over
`MAX_OBLIGATION_VALUE_BYTES`; `observed_bytes` is its size), `aggregate` (the
list over its aggregate bound; `observed_bytes` is the total it would have
reached) or `sanitized` (a value the sanitizer replaced whole). A sanitized
loss is not a bound, so its `constant`, `bound_value` and `observed_bytes`
are `null`. `constant` and `bound_value` come from the same bound table as
`bound`. `bound_cause` is `null` when the entry's reason already names its
bound or no evidence was lost. `extraction_reason` is the obligation's own
reason code (`unclassified` when it cannot be shown). The warning counts
size-bound pairs and sanitized pairs separately. The helper dependency
binding leaves both fields out, so its approval material and plan hash are
unchanged.

## Credential screen for Home Assistant names

Home Assistant's own identifiers and names (automation and script IDs and
aliases, entity IDs and names, configuration paths, excerpts) are screened
with the shared configuration-definitions screen in its default mode, the
HAMCP-132 shape-based checks: a credential URL, a known secret, a PEM
private-key header, and invisible or format characters, in the decoded, NFKC,
confusable-folded and squashed forms. The screen reads the complete original
value before any redaction or bound; a screened value is replaced whole by
`[withheld:credential_text]` or `[withheld:unverifiable_text]`. The journal's
labelled keyword mode (HAMCP-224) is for third-party log text only, so an
ordinary name such as `Token refresh` is shown (owner direction, Josh,
2026-10-26). A withheld name keeps its finding; a withheld source identifier
fails closed as a sanitization or coverage failure, so the result is partial
and nothing is ruled out.

The screen also covers every registry- and state-derived value the analysis
reads (review 1, H1), including the registry `platform` and `disabled_by`
values and the state `state` and `last_changed` values, screened when the
inventory is collected. A withheld text value is replaced whole and adds a
fixed warning; a withheld entity ID drops that inventory record, counts it as
a failed item and makes that inventory partial. As a backstop, each analysis
tool's final response envelope (`configuration_integrity_analysis`,
`entity_dependency_analysis`, and the helper dependency's named bounded
sources) passes the same screen again, so a field added later cannot return
Home Assistant text unscreened: a withheld value adds the warning
"N response field(s) were withheld whole by the final credential screen." and
makes the result partial; a withheld mapping key refuses the response
(`analysis_unavailable`).

## Dynamic references and orphan safeguards

The dynamic summary distinguishes requested-scope unresolved references,
out-of-scope unresolved references, reported dynamic findings, and the manual
review decision. Requested-scope unresolved references prevent an absolute
no-finding conclusion even if a finding filter omits their detailed rows.

No candidate is automatically safe to delete. State absence alone is not proof
of obsolescence. Unsupported sources, external clients, dynamic templates, and
integrations may still consume an entity. Disabled entries may be intentional,
and Home Assistant may recreate an entry after an integration reload. Static
YAML and packages are not claimed as inspected without actual bounded support.

## Pagination lifecycle and provenance

The first page is classified against the generation selected by the dependency
freshness contract. A soft-expired generation may be used immediately only when
the response labels its exact age and stale status while the shared background
refresh runs. Hard-expired or explicitly invalidated evidence is not used. The
immutable sanitized snapshot binds the
active generation and full index fingerprint, query fingerprint, evidence
fingerprint, original analysis timestamp, snapshot ID, and offset. Its fixed
TTL is 300 seconds.

Continuation excludes `refresh_index` from its query fingerprint, reads only
the snapshot, and performs no HA call, provider dispatch, index lookup/build,
or new classification. It retains the original timestamp, coverage, totals,
and index provenance. A tampered token returns `invalid_cursor`; an expired
snapshot or replaced/invalidated index returns `stale_cursor`; changed query
semantics fail closed. A pagination snapshot is not a general result cache.

The public tool checks the complete serialized page against the configured
character and UTF-8 response budget before advancing or retiring its snapshot.
It can lower `effective_limit`, with `clamp_reason=response_size_limit`; follow
the returned cursor, whose offset includes only delivered findings. This also
applies when an oversized first page would otherwise contain every finding.
HAMCP-473: the lowered page is the largest that fits, found by a bounded binary
search (at most seven further renders of a 100-finding page), not by repeated
halving.
Totals, evidence, coverage disclosures, ordering, and the snapshot's 300-second
TTL and 16-entry capacity are unchanged. A final snapshot is retired only after
its complete response fits. If even one finding with its disclosures cannot fit,
the read returns `analysis_unavailable`; an existing cursor remains usable within
its original fences and lifetime. This is a response-construction guarantee,
not acknowledgement that a remote client received the response.

The response reports cache hit/refresh state, index generation, fingerprint,
build timestamp, current lookup/build duration, original build duration,
snapshot TTL, current-request timing, HA cumulative attempt time, HA wall-clock
span, request count, and maximum concurrency.

## Validation and errors

Validation failures use `invalid_request` with bounded details:

```json
{
  "field": "finding_types",
  "reason": "unsupported_value",
  "value": "unknown_type",
  "operation": "configuration_integrity_analysis"
}
```

Invalid detail level, limit, source or finding type, cursor form, query binding,
and continuation-only options fail before HA access, provider dispatch,
dependency lookup, classification, or snapshot creation. Raw exceptions,
filesystem paths, secrets, and stack traces are never returned.

## Observability and audit

`get_server_health` has a `configuration_integrity_analysis` group containing
request, success, partial, failure, finding, severity/type/source, unique source
and target, orphan candidate, dynamic reference, manual-review, source failure,
truncation, cursor, index-cache, and last-outcome counters. Request count
includes continuations. Terminal outcomes and whole-analysis aggregates count
new analyses only. Cursor failures use cursor-specific counters and are not
failed new analyses. Validation failures add a failed request but no findings.

Audit records contain the tool and read/Engineering classifications, requested
source and finding types, orphan flag, detail, limit, refresh flag, cursor
presence as a Boolean, bounded terminal summary, endpoint categories, request
ID, and server version. They never contain raw cursor material, configuration,
unbounded evidence, authentication material, or secrets.

HAMCP-764 (2.19.0) adds `counts_only`, `group_by` and `severities` to the
audit arguments. Each is recorded only when the caller passed it, and only in
a validated form: `counts_only` as a Boolean, `group_by` as `target_entity`,
`source_object` or `""`, and `severities` filtered to `high`, `medium`, `low`
and `info`, without duplicates, in that order. Any other value is recorded as
`"unsupported"` and never copied. A read that fails for another reason (for
example Home Assistant unavailable) is audited with the same keys. As before, a
request refused as invalid is audited by field name only, and a request whose
arguments the MCP argument schema rejects never reaches the tool. Before 2.19.0
a `counts_only` read was audited like a findings page.

## What is not checked (HAMCP-579)

The analysis classifies entity references only. A service or action name that an
automation, script or template calls is not checked against Home Assistant's
service list, and a `device_id` is not checked against the device registry, so a
call to a service that does not exist, or a reference to a deleted device, is
not reported. Every reply says so in one `explicit_limitations` sentence: "Only
entity references are checked: service names and device IDs are not." A clean
reply is therefore not proof that those references are valid. A service check and a
device check (HAMCP-619) are tracked work, not part of this reply.

### Device, area, floor and label targets (HAMCP-619)

When a requested source has a service call with a `device_id`, `area_id`,
`floor_id` or `label_id` target, the reply carries a `target_references`
coverage note. It is not required for assessment, raises no finding and is kept
out of the evidence fingerprint. It counts the calls, names the reasons the
read is partial (the same reasons as the `target_kinds` row of
`change_impact_analysis`, including dashboards requested on a home with saved
dashboards, HAMCP-771) and lists unknown target ids. No note appears when no
such call is in scope. The calls in the scripts the script reader analysed are
counted while that reader is current; a YAML script it also analysed is counted
once. While the reader's authority is withdrawn its calls are not counted and
the note is partial with the reader-script reason.

## Read-only guarantees

The implementation has no service execution, entity-registry update,
automation write, governance creation/approval/apply, reload, restart, or
general-result-cache path. It returns evidence and limitations only. It never
generates deletion commands or an automatic cleanup plan.

## Deployed Beta 18 acceptance

This procedure is entirely read-only:

1. Call `server_info`; verify `2.0.0-beta.18`, 36 tools, and 25 canonical tools.
2. Call `list_capabilities`; verify the unchanged beta-native tool and provider matrix.
3. Call `get_server_health`; record clean integrity/provider baselines.
4. Confirm `configuration_integrity_analysis` appears in real `tools/list` and is callable.
5. Run an automation-only summary request with `include_orphan_candidates=false`, `refresh_index=true`, low `limit`, and default finding types.
6. Follow at least two cursor pages when present.
7. Confirm every page retains the timestamp, totals, coverage, and provenance; continuation reports zero HA requests and no index build; cursor counters rise while terminal aggregates count once.
8. Confirm `1.1`, `8.8`, `c.id`, `c.limit`, `c.name`, `grace.get`, `ns.bad`, `ns.ids`, and `ns.lines` never appear as exact target entity IDs.
9. Inspect every remaining `missing_entity_reference` and cross-check selected targets with `get_entity`, `list_entity_registry`, and `entity_dependency_analysis`.
10. Verify dynamic references are separate, bounded, target-free, and require review in requested scope.
11. Send an invalid limit or unsupported value outside the MCP enum path; verify field-level `invalid_request` and no upstream activity.
12. Alter one cursor character and verify fail-closed `invalid_cursor`.
13. Recheck health counters and bounded audit records.
14. Verify no Home Assistant state, registry, service, automation, plan, reload, or restart mutation occurred.

Beta 18 adds no tool and changes no input schema, so connector recreation is not
normally required. Refresh only the beta connector if a client caches server
version or an older 35-tool manifest; never expose the authenticated URL.
