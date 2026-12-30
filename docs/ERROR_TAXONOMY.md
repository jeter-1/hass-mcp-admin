# Beta error taxonomy

The native logbook reader returns non-retryable
`logbook_response_limit_exceeded` when acquisition or useful projection exceeds
its resource bounds. Safe details contain only `endpoint_category=logbook`, a
numeric `limit`, and one of `response_bytes`, `record_count`, `structure_depth`
or `structure_items`. The byte reason applies to the downloaded body or the
configured public projection budget; its numeric limit identifies the bound.
Reduce `hours` or select one entity; do not repeat the same oversized request or
invent offset-based pagination. A useful whole-record prefix is instead a
successful **partial** result, with explicit returned/omitted counts.

Invalid logbook arguments use non-retryable `invalid_request`. A concurrent read
uses retryable `logbook_busy` (HTTP classification 409), preserving the instruction
to wait for the active read to finish. Neither refusal makes an HTTP request or
counts as a provider attempt. Retryability permits a later client request; the
server adds no queue or automatic retry. HAMCP-294 `name` filters are the one
exception: name resolution reads current states first, so a name matching more
than 10 entities, or IDs joining past 512 characters, returns
non-retryable `invalid_request` after that one states read and before any
logbook request, with safe `details.reason`
`name_matched_too_many` or `name_matches_exceed_filter_bound`, a numeric
`match_count` and at most 10 `matched_entity_ids`. Pass `entity_ids` instead.
Since HAMCP-577 a name matching no current entity reads the window and
matches rows by their own name. Invalid, unexpectedly
encoded or malformed Core responses use `home_assistant_api_error` with fixed
safe prose. Connection, HTTP and timeout failures retain their established
categories. No raw upstream body or exception text is reflected.

Beta 2 adds bounded operational lifecycle errors.
`operational_validation_failed`, `operational_contract_mismatch`, and
`operational_provider_unavailable` are pre-dispatch outcomes: no action
occurred, fallback is none, and approval remains unconsumed.
`operational_dispatch_indeterminate` and
`operational_verification_pending` mean dispatch evidence is durable and only
readback may continue. `operational_verification_failed` is post-dispatch and
terminal for that approval. Public details contain only the safe failure stage,
dispatch/action booleans, fallback status, bounded category, and required
operator action.

An operation that is carried out as a task does not answer with these last three codes.
Its result is the `state` of the task in `get_execution_task`: `observing`,
`failed_post_dispatch`, or `manual_review_required` with `manual_review_reason`.

HAMCP-400 adds the bounded category `provider_held`. A reviewed ha-mcp release
whose lifecycle or backup provider disposition is held is refused before
dispatch with this category, not as an unknown version. The public codes are
unchanged: lifecycle refusals stay `operational_contract_mismatch` and backup
refusals stay `backup_provider_unavailable`. Provider health and diagnostics
carry the held release's compatibility entry ID
(`selected_compatibility_entry_id`). `upstream_version_mismatch` is reserved
for a version with no reviewed registry row. Since 2.21.0 no provider uses ha-mcp
(HAMCP-652), so these two categories can only appear in records that
2.4.2-beta.25 or an earlier version stored.

For the exact reviewed `ha_get_entity` single-entity-ID registry lookup, its
reviewed missing-registry `SERVICE_CALL_FAILED` combination maps to
non-retryable `entity_not_found`. The argument shape must be one syntactically
valid entity ID with no resolver filters. Resolver, bulk, malformed, other-tool,
and future argument forms remain untrusted and follow the generic
provider-error path. The handled domain outcome retains upstream attribution
but does not degrade provider health.

Beta 31 preserves `self_addon_identity_unavailable` as the top-level
fail-closed operational result while correcting the shared Supervisor self-info
resolver for legitimate larger responses. Advisory notification health may
expose only the bounded internal reason `configuration_unavailable`,
`response_too_large`, `http_status`, `malformed_response`, `timeout`, or
`transport_failure`. These categories never include an HTTP body, status text,
options, configuration, translation, token, or endpoint, and they never change
approval authority.

Beta 2 corrective `addon_not_found` is a non-retryable installed-add-on domain
outcome. It creates no plan or approval, attempts no lifecycle action, leaves
fallback at zero, and does not change the last available/exact operational
provider contract state or increment provider operational failures. It is
tracked separately as a domain outcome. `self_addon_identity_unavailable` is a
bounded fail-closed pre-dispatch error used when Supervisor's caller-relative
self metadata is unavailable, malformed, incomplete, or conflicts with the
exact installed-add-on read. Neither category reflects raw Supervisor or
upstream error prose. Authentication, connection, timeout, malformed response,
protocol, catalog, reviewed-contract, and provider-internal failures remain
operational failures.

RC2 adds no public error or failure category. Invalid or unbounded optional
build provenance is safely represented by the established `unknown` value and
does not become a new tool, provider, health, or audit error contract.

Beta 23 separates terminal tool errors from provider outcomes. An
`invalid_request`, `invalid_cursor`, authentication failure, or pre-dispatch rate
limit rejection may increment its tool/transport error category, but it does not
increment provider requests or failures. Provider failure categories require an
attempted, attributable provider operation. A selected provider in routing
metadata is not an attempted provider.

Beta 22 validation returns `invalid_request` with bounded field/reason/operation
details before HA, provider, governance-storage, index or snapshot work. Signed
cursor tampering/mismatch uses `invalid_cursor`; unavailable/expired snapshots or
replaced index state use `stale_cursor`. Partial or unsupported coverage is not a
failure category.

The public `error_code` is the terminal client-facing category. Provider
`source_coverage.failure_category` describes where evidence acquisition failed; the two
fields are related but not interchangeable.

| Situation | Public error | Source-coverage failure | Upstream attempted | HA time |
| --- | --- | --- | --- | ---: |
| Invalid input rejected locally | `invalid_request` | `request_validation` | false | 0 ms |
| Home Assistant entity is absent | `entity_not_found` | `provider_upstream_error` | true | measured |
| Home Assistant rejects another request | `home_assistant_api_error` | `provider_upstream_error` | true | measured |
| Provider times out | provider/public timeout code | `provider_timeout` where applicable | true | measured |
| Policy rejects a route or fallback | `provider_prohibited` | `provider_prohibited` | false | 0 ms |

Raw validation exceptions and upstream bodies are never returned. Safe details are
limited to categories such as method, status, endpoint category, operation, resource
identifier, and exception type.

Beta 16 change-impact validation uses a stable field-level contract:

```json
{
  "field": "replacement_entity_id",
  "reason": "required_for_rename",
  "operation": "rename_entity"
}
```

Stable reasons cover a missing, malformed, same-as-source, or operation-forbidden
replacement; malformed target IDs; unsupported operations or sources; bounded
numeric/detail fields; and cursor use with first-page-only refresh. These details
contain no raw exception, stack trace, filesystem path, upstream body, cursor,
secret, or authenticated URL. Validation performs no Home Assistant request,
dependency-index lookup/build, or pagination-snapshot creation.

`get_server_health.data.metrics.recent_error_counts` counts terminal public tool
results, not internal exception propagation. One failed `tools/call` increments its
final public error code once. Provider request/failure counters record actual
dispatched provider operations separately. Retry attempts, if introduced, belong in retry telemetry
and do not masquerade as additional user-visible failures.

This contract is beta-only. Production v1.1.2 behavior is unchanged.

Beta 25 adds external-approval governance errors. `external_approval_required`
means MCP requested review but no valid authority-version-2 Ingress approval is
available for the exact hash and kind. `approval_authority_mismatch` means an
active legacy plan must be recreated. `external_approval_invalid` covers a
wrong/replayed challenge, kind or one-time CSRF; `external_approval_expired`
covers challenge expiry; and `change_plan_rejected` is terminal. These are local
governance outcomes: before apply/rollback dispatch they have zero HA time and do
not increment provider failures. Safe details contain only bounded resource and
reason categories, never CSRF, cookies, headers, notes, or secrets.

For reliability analysis, malformed internal automation IDs fail local validation
before any HA request. A syntactically valid missing internal ID remains
`automation_not_found`. Provider/source failures, retry attempts, and terminal public
errors retain separate counters. Invalid cursors and terminal failures increment the
reliability failure category once; cursor continuation pages do not repeat finding or
root-cause aggregates.

Beta 14 distinguishes a trustworthy empty trace result from evidence loss. A
successful zero-run list or a successfully parsed list with no in-window run may
return a successful evidence-gap finding. Malformed/filter/detail loss returns partial.
A failed or timed-out foundational trace list with no independent finding returns
`analysis_unavailable` or `provider_timeout`. Clock normalization failure maps to the
bounded `internal_server_error` before any upstream attempt. These terminal categories
increment once; trace-source/provider counters remain separate.

For change-impact pagination, `invalid_cursor` means the opaque value failed
format, field, offset, or signature validation. `stale_cursor` means the signed
value is intact but its snapshot expired/disappeared, its result-shaping query no
longer matches, or its committed dependency-index generation was replaced or
invalidated. Cursor failures have dedicated health counters and are not terminal
failures of new analyses. `refresh_index=true` is valid only without a cursor.

`configuration_integrity_analysis` uses the same cursor categories. Its
first-page validation returns `invalid_request` with stable `field`, `reason`,
and `operation` details for invalid detail level, 1–100 limit, source type,
finding type, Boolean orphan flag, or incompatible continuation options.
Validation occurs before provider dispatch, HA access, dependency-index access,
or snapshot creation. An intact cursor bound to changed query semantics, an
expired snapshot, or a replaced index returns `stale_cursor`; malformed or
tampered cursor material returns `invalid_cursor`.

RC2dev4 separates rejected validation, expected domain outcomes, authorization,
cursor errors, provider operational failures, and internal defects. Exact
`entity_not_found`, `automation_not_found`, `dashboard_not_found`, and
`change_plan_not_found` outcomes are non-retryable domain answers and do not
degrade provider reachability. Connection, authentication, timeout, protocol,
invalid-response, and upstream-internal failures remain operational failures.

RC2dev5 also applies that distinction to `source_coverage`. Expected misses use
`domain_outcome_entity_not_found`, `domain_outcome_automation_not_found`,
`domain_outcome_dashboard_not_found`, or
`domain_outcome_change_plan_not_found`; they are never labeled as upstream
provider failures. Global recent error counts may retain the returned error code
for operational visibility, while domain, validation, authorization, cursor,
provider-operational, and terminal-analysis counters remain independent.

Until 2.4.2-beta.25, an exact reviewed ha-mcp missing-dashboard envelope mapped to
`dashboard_not_found` and leaves reachability, contract status, and session state
healthy. Similar free-text errors do not receive this classification. Real
authentication, connection, timeout, protocol, invalid-response, and internal
upstream errors continue to update provider health.
