# Single-automation reliability analysis

Beta 12 added the read-only `automation_reliability_analysis` tool. Beta 13 stabilized
correlation and grouping; Beta 14 unifies trace retrieval and request time. It accepts one
Home Assistant internal automation ID and returns bounded, evidence-backed findings;
it never triggers an automation, calls a service, creates a change plan, or changes
configuration.

## Input contract

- `automation_id` is required and must be the internal ID returned by
  `list_automations`, not an `automation.*` entity ID.
- `lookback_hours` defaults to 168 and is bounded to 1-720.
- `trace_limit` defaults to 10 and is bounded to 1-50.
- `detail_level` is `summary`, `standard`, or `evidence`.
- `limit` defaults to 20 and is bounded to 1-100 findings.
- `cursor` is an opaque, fingerprint-bound continuation token. It reads from a
  sanitized five-minute pagination snapshot and never repeats HA trace collection.
  Missing, expired, or mismatched snapshots return `stale_cursor`.

## Facilitator and provider architecture

The MCP handler calls `AutomationReliabilityAnalysisService`; it has no REST or
WebSocket client dependency. The service requests `reliability_analysis` from the
engineering orchestration provider. That provider composes explicitly approved,
read-only direct Home Assistant sources and attributes every source to
`direct_ha_api`. Standard HA MCP coverage is not claimed.

The `single_automation_reliability_read` policy permits only:

| Source | Exact purpose | Bound |
| --- | --- | --- |
| Automation config | One internal automation ID | One config |
| Automation state | Match the internal ID to current state | One matched automation |
| Blueprint source | Resolve actual behavior when `use_blueprint` is present | One local read-only source |
| Entity state | Check deduplicated exact references | At most 100 unique entities, concurrency at most 10 |
| Entity registry | Determine disabled/hidden status for selected references | One read, filtered before output |
| Traces | Detect observed stops and errors | 1-50 runs in the requested lookback |
| System Log | Correlate sanitized explicit identifiers | At most 20 matched entries |

There is no fallback, write permission, service execution, automation trigger,
restart, reload, delete, or physical action. Logbook/history is not fetched because no
initial deterministic rule requires it; coverage therefore reports `not_requested`.

## Deterministic rules

Each finding has a stable rule and finding ID, severity, confidence, status,
occurrence count, affected target, bounded evidence references, operational impact,
next investigation, and whether remediation would require governance.

| Rule ID | Evidence and interpretation |
| --- | --- |
| `automation_disabled` | Current state is off/disabled; informational because this may be intentional. |
| `missing_referenced_entity` | Exact structured reference returned not found. |
| `unavailable_referenced_entity` | Exact reference currently reports `unavailable`. |
| `unknown_referenced_entity` | Exact reference currently reports `unknown`. |
| `disabled_referenced_entity` | Exact reference is registry-disabled. |
| `repeated_trace_failure` | At least two traces fail at the same step with the same normalized error. |
| `repeated_condition_stop` | At least two traces stop at the same condition; explicitly not assumed defective. |
| `repeated_action_error` | At least two traces contain the same explicit action/service error. |
| `correlated_system_log_error` | Sanitized System Log evidence names the automation, or a dependency also named by a trace error. |
| `mode_concurrency_conflict` | Trace evidence reports max-exceeded/overlap rejection; mode configuration alone is insufficient. |
| `unresolved_dynamic_reference` | A dynamic template target cannot be resolved statically; coverage is incomplete. |
| `blueprint_evidence_unavailable` | The actual blueprint source cannot be read. |
| `no_recent_execution_evidence` | No trace exists in the lookback; this is an evidence gap, never an unreliable verdict. |
| `trace_evidence_unavailable` | Trace retrieval or timestamp parsing was incomplete; this is a source limitation, never proof that no run occurred. |

Beta 12 intentionally has no opaque reliability score, subjective complexity rule,
trigger-should-have-fired speculation, or threshold recommendation.

## Result and partial-evidence contract

The facilitator envelope includes the automation identity, timestamp, requested
lookback, assessment, counts by severity, bounded findings, configuration and evidence
fingerprints, source/trace/entity/System Log coverage, limitations, pagination,
timing, request ID, and success/partial state.

`no_findings` means only that no deterministic findings were detected within the
reported evidence. It is not a guarantee of health. `partial_evidence` is used when a
source is unavailable, fails, or is truncated; a dynamic reference is unresolved; a
blueprint is unavailable; or more finding pages remain. Confirmed findings remain
useful when another source fails independently.

Summary mode omits evidence details. Standard mode includes compact evidence
summaries. Evidence mode expands stable references but never returns full traces,
automation configuration, blueprint source, entity attribute dumps, or unrestricted
logs.

## Security and performance

All source content is untrusted data. System Log content passes through the Beta 11
recursive sanitizer before correlation. Returned automation identity text is also
sanitized. Evidence text cannot authorize a tool call or action. Audits contain bounded
request arguments, resource IDs, result status and request ID—not findings,
trace/configuration content, or evidence payloads.

Exact entity lookups are deduplicated and bounded, reads use bounded concurrency,
trace and log retrieval are capped, individual entity/trace failures do not abort
other evidence, and the total analysis has a configured timeout. Beta 12 does not
cache reliability results. Beta 13 reports `cache_supported: false`,
`cache_counters_active: false`, and per-response `cache.status: not_configured`
instead of presenting zero counters as an active cache.

## Beta 13 correlation and timestamp contract

Every public reliability timestamp is an RFC 3339 UTC string ending in `Z`. Trace
intervals use the stable `started_at` and `finished_at` keys. Missing timestamps remain
absent, malformed values are omitted, and neither case is replaced with the current
time. `first_observed` is the earliest parsed occurrence and `last_observed` is the
latest, regardless of source ordering.

System Log correlation is deterministic. Accepted bases are
`automation_entity_id_exact`, `automation_internal_id_exact`,
`failed_dependency_entity_id_exact`, and `trace_service_error_signature`. Canonical
identifiers use token boundaries. Friendly names, temporal proximity, generic task or
executor text, and substrings are insufficient. Evidence exposes only the bounded
basis enum and derived confidence, never the matched secret-bearing text.

`system_log/list` is a bounded, deduplicated, in-memory snapshot. Coverage therefore
distinguishes `snapshot_completeness` from `retention_coverage`; retention for the
requested lookback is reported `unknown`. This auxiliary limitation is always visible
but does not make independently supported trace/config findings fail or disappear.

## Root causes, timing, and pagination

Distinct rule findings remain available, but findings with the same automation,
failure step, sanitized error signature, affected dependency, and overlapping runs
share a stable `root_cause_group_id`. Standard/evidence responses include bounded
`root_cause_groups`. RC2dev5 summary responses include the deduplicated group,
bounded representative paths and evidence IDs, exact reference counts, and at
most a few intentional-use informational notes rather than repeating every
path-level finding. Standard and evidence modes retain linked path findings and
stable pagination. Root-cause severity and counts are based on unique causes,
not reference multiplicity.

Each summary group also gives the cause's location and state where the evidence
has them (HAMCP-493):

- `affected_step` is the group's trace step: the failing step of a repeated trace
  or action failure, or the condition a repeated condition stop ended at. A
  `mode_concurrency_conflict` finding names no step itself, so the group takes the
  first trace step cited by its evidence references. It is `null` when no member
  or evidence reference has a trace step, as for an entity reference or a
  correlated System Log error.
- `current_state` is `missing`, `unavailable`, `unknown` or `disabled` for a
  referenced-entity cause, and `disabled` for `automation_disabled` (the automation
  is off or disabled). It is `null` for a cause whose evidence carries no state,
  such as a trace failure or a System Log error.
- `representative_configuration_paths` lists at most three member configuration
  paths, and is empty when no member has one.

`home_assistant_ms` remains the shared cumulative duration of all HA attempts for
compatibility. The unambiguous companion fields are
`home_assistant_cumulative_attempt_ms`, `home_assistant_wall_clock_span_ms`,
`home_assistant_request_count`, and `provider_operations_concurrent`. Cumulative work
can exceed request wall time when reads overlap. Cursor pages count as calls but only
the first page updates cumulative finding, root-cause, source, trace, and entity
aggregates.

## Beta 14 analysis time and shared trace contract

The service captures exactly one injected, timezone-aware UTC instant at request start.
The normalized RFC 3339 `Z` value is reused for the inclusive lookback cutoff, result
metadata, provider request, evidence fingerprint, and every cursor page. An invalid or
naive clock value fails closed before Home Assistant access; a successful or partial
analysis can never return a null `analysis_timestamp`.

`list_automation_traces` and reliability collection call the same `trace/list` payload
and sanitizer-backed normalizer. Accepted starts include `Z`, explicit offsets,
fractional seconds, permitted numeric epochs, and Home Assistant `{start, finish}`
intervals. Valid starts are converted to UTC instants before comparison. A missing
finish is allowed; missing, malformed, or naive starts are counted as parsing loss and
never replaced with the current time. Runs exactly on the cutoff are included.

**Breaking in 2.4.2-beta.14 (HAMCP-508 SI-5).** `list_automation_traces` returns an
object instead of a bare list. Clients that read the list must read `traces`:

- `traces`: the headers, unchanged (`run_id`, `timestamp`, `started_at`, `finished_at`,
  `state`, `script_execution`, `last_step`, `error`).
- `returned`: how many headers are in `traces`.
- `source_truncated`: true when Core sent more than the normalizer's 100-header bound.
- `retention`: the list is Core's stored trace ring, not every recent run. Core keeps
  each automation's newest traces in two rings, runs and not-triggered, of
  `default_stored_traces` (5) each unless the automation's `trace.stored_traces`
  overrides it. The tool reads only `trace/list`, so `stored_traces_read` is false.
  `runs_ring_returned` and `not_triggered_ring_returned` count each ring, and
  `ring_full` is true when either holds at least the default cap, which means older
  runs were probably evicted and are not in the list. For an automation with a trace
  watch, `ring_full` instead follows the ring size the watch learned from the
  automation's `trace.stored_traces` (`retention.watch.ring_size` and
  `ring_size_source`; `stored_traces_read` stays false), and a list that is
  `source_truncated` stays full, because a count cut at 100 cannot show spare
  capacity. When the ring is full and the automation is not watched,
  `retention.watch` says the older runs may have rotated and offers
  `set_automation_trace_watch` as a suggestion only; nothing is dispatched.

Normalized headers are deduplicated by run ID, ordered by instant and run ID, bounded
before detail retrieval, filtered before `trace/get`, and capped by `trace_limit`.
Coverage reports `collection_state`, `trustworthy_empty`, the normalized cutoff, and
bounded counts for upstream, considered, parsed, inside-lookback, selected, retrieved,
failed, malformed, missing-start, bad-start, bad-finish, and duplicate runs.

`no_recent_execution_evidence` is permitted only for a successful zero-run list or a
successful parsed list whose runs are all outside the lookback. Malformed headers,
list failure, timeout, detail loss, or unexplained filtering cannot produce that
finding. Malformed/detail/truncation loss is partial. A foundational trace-list failure
without an independent finding fails the analysis; independent findings may remain a
truthful partial result.

Reliability-result caching remains unsupported. A cursor may reuse only a bounded,
sanitized public-output pagination snapshot (maximum 16, five-minute TTL); it cannot
serve a new analysis and is removed after the final page. This prevents repeated HA
reads and aggregate counter inflation without concealing new evidence on a new call.

## Core trace retention (HAMCP-503)

Home Assistant Core keeps only the newest `trace.stored_traces` traces per
automation and evicts the oldest first. The default is 5 (Core 2026.11.3
`homeassistant/components/trace/const.py:19`, `DEFAULT_STORED_TRACES`), and Core
validates the setting with `cv.positive_int`, so 0 is allowed. Core keeps two
separate rings of that size: runs, and not-triggered traces (list items with
`"not_triggered": true`). Before HAMCP-503, an automation that ran more often than
its ring held inside the lookback returned a `complete` trace source, although
older runs inside the lookback had been evicted.

Reliability collection now reads the cap from the automation configuration it
already fetches, with no extra Home Assistant read
(`reliability/provider.py`, `_stored_traces_cap` and `_ring_retention`):

- A missing `trace` block or a missing `stored_traces` key means Core's default of 5.
  A whole-number value, numeric string, float or boolean is coerced as Core
  coerces it. Anything else, including a negative value, a non-dict `trace`
  block or an unreadable configuration, makes the cap unknown.
- A ring is full when it holds at least the cap and its oldest trace starts after
  the lookback cutoff. Each ring is checked on its own.
- `collection_state` adds three values. Malformed and truncated lists keep
  precedence over all three.
  - `retention_limited`: at least one ring is full. The source is `partial`, its
    `retention_coverage` is `partial`, and the batch reason is `retention_partial`.
  - `retention_disabled`: the cap is 0, so Core keeps no traces. The source is
    `partial`, so an empty list is no longer a trustworthy empty and cannot
    produce `no_recent_execution_evidence`.
  - `retention_unknown`: the cap could not be read. The source is `partial` with
    `retention_coverage` `unknown`, and the batch reason is `retention_unknown`.
- Each state adds one warning that names `trace.stored_traces`.
- Coverage counts add `runs_ring_returned`, `not_triggered_ring_returned`,
  `stored_traces_cap` (when known) and `rings_full_inside_lookback` (when the
  cap is above 0). The public counts stay within their 20-key bound.

A full ring whose oldest run Core happened not to evict is still reported as
`retention_limited`. Without the evicted runs, the two cases cannot be told
apart, so the result fails toward partial.

## Known limitations

- Static extraction cannot resolve every dynamic Jinja target.
- Trace shape varies across Home Assistant releases; only explicit errors, stops and
  concurrency signals are classified.
- No-event evidence is unavailable, so the analyzer cannot prove that a trigger
  should have fired.
- Logbook/history is intentionally unused by the initial deterministic rule set.
- Home Assistant retains only a bounded trace history, so a successful lookback query
  cannot prove that older executions never occurred.
- Beta 14 does not change the 34-tool manifest; connector recreation is not required.

## Additive static lifecycle inspection

The owner-approved first lifecycle increment adds `data.lifecycle_analysis` for
one automation's triggers and inline actions, using the same captured config.
It distinguishes eligible conditional interruption hazards, informational review
notes, suppression and explicit coverage gaps. Stored script bodies, blueprint
expansion, historical downtime and verified recovery remain outside this scope.
See [the exact rules, response table, bounds and source authority](AUTOMATION_LIFECYCLE_ANALYSIS.md).

The tool arguments/count and provider reads remain unchanged. Legacy finding
arrays, severity/root-cause counters and pagination count only legacy findings;
a lifecycle-only positive uses its own `hazard_count`. Partial lifecycle evidence
makes the response partial without discarding positive counts. Summary display
omission is not processing truncation. Cursor pages freeze the same bounded
lifecycle object without recollection. The existing foundational trace-failure
gate remains unchanged; static hazards cannot bypass it. Neither these findings
nor startup syntax establish actual execution, failure or durable recovery.

## Bounded batch analysis (HAMCP-229)

`automation_reliability_batch_analysis` covers a set of automations in one read-only call
(audit HAAC-E005 needed 113 separate calls). The batch reuses this single-item analysis for
every item through the same reviewed reliability provider. It adds no Core command,
provider, fallback, or write path.

- `automation_ids`: 1-20 internal automation IDs, the same grammar as `automation_id`.
  A dotted `automation.*` entity ID, a non-string, more than 20 entries (before
  de-duplication), or an empty list refuses the whole request before any read.
  Duplicates collapse to their first occurrence and are listed in
  `request.duplicates_removed`.
- `lookback_hours` defaults to 168 and is bounded to 1-720. `trace_limit` defaults to 5
  and is bounded to 1-10 per item.
- The raw arguments are checked before the MCP SDK validates or coerces them: an
  unknown or missing argument name, a boolean, numeric string or float bound, or any
  value refused above returns the tool's own `invalid_request` failure naming only a
  fixed field, reason, bounds or offending indexes. A supplied value or unknown name
  is never echoed, and no service or provider call is made.
- At most two items run at once, and all items share one analysis instant. The batch has
  one 45-second budget. An item is not started with less than 5 seconds left; it is
  reported `skipped_budget` with reason `time_budget`. A started item that the budget
  cuts is reported `failed` with reason `time_budget_exceeded`.
- One failed item does not abort the others. Failure reasons are
  `automation_not_found`, `provider_timeout`, `analysis_unavailable`,
  `time_budget_exceeded`, and `internal_error`.
- Each analyzed item is a digest: target, overall assessment, result status, finding
  counts by severity, unique root-cause count, at most three root-cause summaries,
  lifecycle hazard and coverage flags, per-source completeness, and the configuration and
  evidence fingerprints. Call `automation_reliability_analysis` for an item's findings
  and evidence (`drill_down`).
- Each root-cause summary carries the values the single tool returns for that group at
  `detail_level` `summary` (HAMCP-474 D6): `root_cause_group_id`, `title`,
  `affected_dependency`, `severity`, `reference_count`, `confidence`, `current_state`,
  `representative_configuration_paths` (at most three), `affected_step` (HAMCP-493),
  `recommended_investigation` and `governed_change_required`. Finding IDs, evidence references and
  `intentional_trigger_context` stay with the single tool.
- `root_cause_detail` is `full` when every analyzed digest fits the response bound with
  that detail. Otherwise it is `reduced`: every summary keeps only the first five keys
  (the 2.6 shape), a fixed warning says so, and the output budget below then applies as
  in 2.6. Detail is reduced before any item is skipped.
- `source_limitations` names each evidence source that limited an analyzed item
  (HAMCP-474 D5). Each entry has `source_type`, `reason`, `affects_result_status` and
  `item_count`, the number of analyzed items in the response with that limit. Reasons
  are `source_unavailable`, `source_failed`, `items_failed`, `truncated`,
  `retention_unknown`, `retention_partial` and `source_partial` (a limit no other reason
  explains). A source type the batch does not know is reported as `other_source`. The
  test is the single tool's coverage-limitation test. So `system_log`, an in-memory
  snapshot whose retention for the lookback is unknown, is named with
  `retention_unknown` and `affects_result_status` false, although it does not change the
  item's result status. The list is empty when no analyzed item has a limited source; otherwise
  a fixed warning points to it. It covers only items whose digest is in the response.
- An item can also be partial because its static lifecycle inspection is incomplete,
  which no evidence source explains (HAMCP-495). The item's `lifecycle` then names why,
  from the same inspection the single tool runs: `limiting_reasons`, the inspection
  bounds it reached (the single tool's `lifecycle_analysis.limiting_reasons`), and
  `gap_categories`, the structures it could not resolve (the keys of the single tool's
  `lifecycle_analysis.coverage.gap_counts`). Each list is sorted and holds at most 32
  names. Both are empty when `coverage_complete` is true. When any analyzed item in the
  response has incomplete lifecycle coverage, a fixed warning points to these fields.
- The response stays under 60,000 characters. When the digests do not fit, the items
  that do not fit are reported `skipped_budget` with reason `output_budget`. Every
  requested ID appears exactly once in `items`. `source_limitations`,
  `root_cause_detail`, their warnings and the lifecycle coverage warning are charged
  against the same bound, so near the bound a response can hold one item fewer than in 2.6. In the synthetic worst case
  tested offline (20 IDs of 128 characters, three root causes each with long
  configuration paths, and a long friendly name), one more item becomes `skipped_budget`
  and is listed in `remaining_automation_ids`.
- `batch_result_status` is `success` only when every item is analyzed with complete
  evidence. It is `failed` when no item is analyzed, and `partial` otherwise.
  `coverage.remaining_automation_ids` lists, in request order, the budget-skipped and
  budget-cut IDs. Resubmitting them is stateless; no batch cursor is stored.
- Only one batch runs at a time in a process. A concurrent request is refused with the
  retryable `rate_limit_exceeded` code before any read.

These bounds and the explicit-ID selector are implementation defaults, pending Josh. The
batch has no query or "tier" selector.
