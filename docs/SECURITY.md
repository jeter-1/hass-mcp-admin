# Beta provider security boundaries

## No tool is delegated to ha-mcp (HAMCP-897)

Since 2.21.0 Engineering opens no connection to ha-mcp when it starts, for its
health or in any tool. Sections below that describe the ha-mcp read gateway, the
delegated reads, the delegated dashboard provider, their admission or the wait
at start describe versions until 2.4.2-beta.25.

- **Retired.** The last two delegated reads, `ha_get_blueprint` and
  `ha_get_system_health`, and the internal route `ha_search` used for sub-call
  pages (G1 and G2). `get_blueprint`, `get_system_health` and `ha_search` read
  Home Assistant Core themselves. No delegated name has a Core requirement any
  more, so the table of them is empty.
- **No fallback.** A retired name is not listed, and a call to it is refused
  before anything is sent. When a native read fails, nothing asks ha-mcp instead.
- **There is no address.** The option `upstream_dashboard_mcp_url` is removed,
  with the four ha-mcp registry options (HAMCP-899). A value that is still saved
  is not read, so it cannot stop the start, and nothing hides it any more: an
  ha-mcp address with a custom path is not hidden after the update. The path
  ha-mcp makes by default still is (HAMCP-859, below). The ha-mcp health blocks,
  `lifecycle_provider` included, say `retired`.
- **Plans stored with ha-mcp (HAMCP-898).** The add-on holds no ha-mcp client and
  no ha-mcp provider any more. A plan or task that an older version stored with
  ha-mcp as its provider still loads and can be read. It is never sent, never
  sent again and never read back through another provider. Not yet sent, it is
  refused by name and gives its locks back. Already sent, it ends in manual
  review with the reason `retired_provider_unverified`. A backup, reload, add-on
  restart or Core restart then keeps its lock until 24 hours after the send; a
  dashboard save gives its lock back at once.
- **ha-mcp visibility.** The hidden set kept by ha-mcp has no effect on any
  Engineering read, because none passes through ha-mcp.
- **How it is held.** `tests/test_hamcp897_no_ha_mcp_call.py` blocks every way to
  open an ha-mcp session and runs the start, health and every tool, also with
  each kind of plan that an older version stored with ha-mcp.

## Source-only Alarmo inspection

The [inspector](INTEGRATION_INSPECTION.md) adds one separately gated read route.
Core metadata applicability and the code-owned Alarmo profile are independent.
The new transport constructs only closed read commands and rechecks request
authority before connection, dispatch and publication. It refuses redirects,
retries, unknown versions, ambiguous targets and stale authority without fallback.
Positive-field selection precedes hashing/caching/audit; user/code/MQTT/action
data and extended registry options never enter retained results. Rejected input
keys/values and exception bodies are not reflected. Cursor authority is bound to
the authenticated caller, never a connector session. No new permission, mount,
secret or listener is introduced. R3 activation and P0b remain later gates.

## 2.1A Beta 2 operational authority

Beta 2 does not reclassify or generically expose `ha_reload_core`,
`ha_manage_addon`, or `ha_restart`. Exact Engineering wrappers construct only
four reviewed reload targets, `action=restart` for the approved installed slug,
or `confirm=true`. All arbitrary service data, provider arguments, other
add-on actions, config-entry reload, and generic service execution are
unreachable.

Each operation requires immutable plan-hash binding, a distinct external
administrator principal, fresh provider and target evidence, transactional
dispatch intent before the action, one attempt, and independent readback.
Ambiguous disruption cannot reopen approval or authorize redispatch. Unknown
release, catalog drift, malformed result, unavailable verification, and
incomplete restart evidence fail closed. No direct Home Assistant or alternate
provider fallback is attempted.

## Dev15 contract-level upstream compatibility

> Until 2.4.2-beta.25. Since 2.21.0 this path is retired: see
> [No tool is delegated to ha-mcp](#no-tool-is-delegated-to-ha-mcp-hamcp-897).

[ADR-006](architecture/ADR-006-CONTRACT-LEVEL-UPSTREAM-COMPATIBILITY.md)
supersedes the exact-version and shared all-or-nothing admission portions of
the historical RC3A, RC2dev9, and RC2dev13 designs below. Their fixed identity,
protocol, tool-name, argument, response, no-write, and no-fallback boundaries
remain applicable.

The generic `upstream_read_gateway` evaluates each reviewed
`automatic_read` contract independently. The exact input-schema fingerprint,
exact domain-separated fingerprint of the complete bounded runtime
description, exact runtime safety-annotation presence/value fingerprint,
output-schema
presence/fingerprint, and other dispatch-relevant projections are required.
The 26 description and annotation fingerprints are captured from the pinned
image's real `tools/list` only after its exact stock-catalog fingerprint
matches. Runtime
descriptions are limited to 8,192 strict UTF-8 bytes, remain untrusted, and are
never published as instructions; the Engineering-owned bounded summary is the
only model-facing description. Any byte or code-point drift anywhere in the
full runtime description quarantines that tool. A changed contract is
quarantined and a missing contract is removed; neither condition disables
other exact matches. New tools and every reviewed mixed, write, action,
prohibited, or unsupported entry remain unavailable.

The annotation fingerprint records presence as well as Boolean value for each
MCP safety hint. An omitted optional hint is not normalized to `false` or
`true`; adding, removing, or changing a hint is contract drift. Runtime
annotations must still identify the tool as read-only and not destructive.
This upstream evidence is separate from the complete Engineering-owned safety
annotations published to clients.

Every reviewed read must also retain the pinned generic object output schema,
matched by an exact per-tool fingerprint. Missing, invalid, or changed output
schemas quarantine only the affected read. The generic schema cannot expand
the fixed sanitizer, response bound, fallback prohibition, or behavior adapter.

Live `ha-mcp` version data is evidence, not self-authorizing authority. The
generic gateway first requires an explicit reviewed release entry. RC1-dev2
contains separate exact entries for 7.14.1 and 7.14.2; a patch, minor, major,
prerelease, or downgrade without reviewed authority remains unavailable even
when its self-advertised contracts match. Health reports the observed MCP
identity, version, protocol, tool count, and catalog separately from reviewed
source/image evidence. MCP discovery does not observe the running container's
source commit, index digest, platform digest, or OCI revision, so those fields
are explicitly reported as unobserved. Deployment and exact-image CI must
verify artifact provenance independently. Neither reviewed evidence nor live
observation alone can admit a tool: the exact release entry and per-tool live
contract must both match. Unreviewed additions remain unavailable without
reducing otherwise exact per-tool matches.

Immediately before `tools/call`, Engineering re-lists the catalog in the same
MCP session and revalidates exact release/profile authority plus the selected
target against the current-generation contract. Missing, duplicate, changed
selected-target, or unreviewed-version evidence stops before dispatch. A
different server, malformed version, or unsupported protocol likewise remains
global fail-closed. Unrelated malformed or duplicate unreviewed descriptors
remain unavailable and are bounded anomalies rather than authority for, or a
block on, an exact authorized target call.

Calls acquire immutable route snapshots under short leases and do not hold a
global registry lock across network I/O. A route retired before pre-dispatch
validation cannot call upstream. A call already committed after successful
validation may finish, but cannot republish or revive a retired generation.

Dashboard admission is independent from generic-read admission.
`ha_config_get_dashboard` remains mixed and cannot enter the generic route.
The dashboard provider still permits only its two fixed non-screenshot shapes
and exact response/hash contract. It first requires an exact-version built-in
or verified signed attestation. Missing exact authority, mismatch, or
revocation blocks that release with no older-release or self-advertised
compatible-variant fallback. Expired exact entries remain deny-only and
registry unavailability cannot revive older evidence.

Fast bounded startup recovery is reserved for transport readiness. A stable
missing or quarantined contract uses a separately reported slow compatibility
reprobe cadence while the safely admitted subset remains available. Neither
lane retries a delegated operation semantically. Bounded health may report tool
names and stable incompatibility reasons, but never raw schemas, remote prose,
registry material, endpoint data, credentials, or exceptions.

For a reviewed upstream version transition, call-time validation fails closed
until the periodic compatibility reprobe publishes the newly selected exact
release. That can take up to approximately 15 minutes; restarting Engineering
forces immediate rediscovery. Dashboard and delegated-read providers may
temporarily observe different versions, and delegated reads may be unavailable.
No fallback or write authority is introduced during this interval.

When upstream is configured, the initial catalog is a readiness boundary:
authenticated MCP traffic returns HTTP 503 until the first stable or terminal
`reconcile_until_initialized` result, for at most 20 seconds after the MCP
listener starts (HAMCP-350). `/ready` exposes only bounded booleans and
`status=ready|initial_reconciliation_pending`; `/health` remains liveness. This
prevents a schema-caching client from treating the transient static-only catalog
as the initialized capability set during a normal start.

If the 20-second limit passes first, Engineering accepts authenticated MCP
traffic for `initialize`, `tools/list` and Engineering-native tools while the
first reconcile keeps retrying. This adds no write, fallback or upstream
dispatch path. Delegated tools stay unregistered until the existing admission
checks pass, so a delegated call is refused before any upstream request.
`/ready` stays 503 `initial_reconciliation_pending` until the first reconcile
returns. `server_info` and `get_server_health` report
`delegated_tools.admitted=false` with fixed notice text that carries no URL,
host, path or upstream detail. The authentication, secret-path 404, rate limit
and F3 request-readiness 503 checks run before this gate and are unchanged.

## RC2dev13 reviewed read-gateway recovery

> Until 2.4.2-beta.25. Since 2.21.0 this path is retired: see
> [No tool is delegated to ha-mcp](#no-tool-is-delegated-to-ha-mcp-hamcp-897).

This section records the RC2dev13 recovery design; ADR-006 supersedes its exact
version and single-cadence rules. The generic `upstream_read_gateway` is
separate from the unavailable legacy
`standard_ha_mcp` route. One supervised, single-flight reconciliation loop
retries only the configured fixed upstream endpoint. Every attempt revalidates
exact server identity, version, protocol, reviewed policy, and input schemas;
no failed or partial attempt can activate an unreviewed tool, write, arbitrary
forward, or direct-HA fallback. The 40 statically registered Engineering tools
remain available while exact 26-read admission is incomplete.

`ha_search` completeness is taken only from its sanitized top-level exact
boolean. Missing or malformed completeness fails closed as partial. Upstream
diagnostic prose never becomes Engineering-authored guidance. The retry state
is bounded and secret-free. Stateless clients must re-list or reconnect after
recovery; no tool-list change notification is claimed.

## RC2dev9 signed upstream admission

> Until 2.4.2-beta.25. Since 2.21.0 this path is retired: see
> [No tool is delegated to ha-mcp](#no-tool-is-delegated-to-ha-mcp-hamcp-897).

RC2dev9 supersedes the single-version wording below with a signed exact-release
contract-family gate. The optional compatibility registry is a signed data
channel, not delegated authority. Ed25519 signatures authenticate release
evidence; the Engineering binary still owns the sole compiled family, one-tool
allowlist, fixed dashboard-read argument builders, response/hash validators and
no-fallback policy. Even valid registry data cannot activate an unknown family,
`ha_set_entity`, `ha_set_device`, service/batch execution, screenshots,
preferences, or a dashboard-write path.

The registry uses fixed repository-owned HTTPS locations, strict JSON and field
bounds, signature/key-ID verification, sequence rollback/replay rejection,
expiry/revocation, bounded refresh, and an atomic last-known-good cache. The
public key is a non-secret operator option; the private seed exists only in a
protected GitHub environment and is scoped to the signing step. Health, logs,
audit, errors and MCP responses expose no endpoint, registry body, signature,
public-key value, cache path or raw exception. See
[`UPSTREAM_TRUST_REGISTRY.md`](UPSTREAM_TRUST_REGISTRY.md).

## RC2dev10 upstream dashboard boundary

> Until 2.4.2-beta.25. Since 2.21.0 this path is retired: see
> [No tool is delegated to ha-mcp](#no-tool-is-delegated-to-ha-mcp-hamcp-897).

`upstream_dashboard` is separate from the unavailable generic
`standard_ha_mcp` gateway. It accepts one password-style, operator-configured
secret endpoint and exposes exactly one allowlisted upstream tool:
`ha_config_get_dashboard`.

The historical RC3A `contract_read_only` mode required `readOnlyHint=true`; its
deprecated single-release profile ID was `ha_mcp_7_13_dashboard_read_v1`.
RC2dev9 replaced that active profile with compiled family
`ha_mcp_dashboard_read_v2`. RC2dev10 continues to require server name `ha-mcp`,
protocol `2025-03-26`, exact tool name, exact reviewed annotations and one exact
reviewed release attestation. Built-in entries cover 7.13.0, 7.14.0, 7.14.1,
and 7.14.2;
a verified signed registry may supply another exact release for the already
compiled family. No version range is admitted.

Raw schema and complete runtime descriptors are retained as observability
evidence, not dispatch gates. Their expected values come from the selected
release attestation. Normalized input/security/output/runtime fingerprints
remain the admission gate and are never substituted into legacy fields. The
published 7.13.0 runtime adds
`_meta.ha_mcp.llm_api_exposed` and `_meta.ha_mcp.pinned`; those values only
control upstream conversation-agent exposure and pinning. Along with display
title/description, annotation display title, and FastMCP grouping tags, they
are the complete closed exclusion list for the security projection. Every
input-schema field, safety-hint presence/value, output-schema change, unknown
annotation, unknown metadata field, and unknown top-level field remains
blocking. A descriptive-only raw descriptor mismatch is reported in health;
semantic or security drift makes the provider unavailable.

The 7.13.0 tool is mixed-operation: screenshots can persist rendering
preferences. Engineering therefore constructs only the reviewed non-screenshot
forms. Inventory sends `list_only=true` and `include_screenshot=false`. Exact
configuration reads send a validated canonical path, `list_only=false`, a
Boolean `force_reload`, and `include_screenshot=false`. Any other key or value
fails before network dispatch. The transport repeats the shape check directly
before `tools/call`.

Set/delete dashboard, backup, service, reload, automation write,
physical-action, screenshots, view selection, rendering preferences, and
arbitrary tool names remain unreachable. The provider does not describe the
whole upstream tool as read-only.

Raw contract fixtures, schemas, and endpoint material never appear in health.
Full URL, host, port, secret path, query, credentials, and reconstructed
fragments are excluded from logs, audit, responses, errors, tracebacks, and
startup output. Upstream dashboard titles, card text, configuration, and
warnings are untrusted data and cannot authorize or construct another tool
call.

HTTP 401/403 failures report `authentication_failed`; HTTP 404 reports the
neutral `endpoint_rejected` category because the client cannot distinguish an
incorrect secret path from an absent endpoint. Connection refusal and DNS or
route failures report `connection_failed`; genuine deadline expiry reports
`timeout`. These categories never include raw endpoint or exception text.

The provider adds no Supervisor permission and performs no discovery. Existing
direct-HA policies, governance, and external approval remain unchanged.
Historical v1.1.2 source is operationally retired and outside this provider
contract. See
[`ADR-003`](architecture/ADR-003-REVIEWED-ARGUMENT-CONSTRAINED-DASHBOARD-READS.md)
and [`RC3A_RELEASE_NOTES.md`](RC3A_RELEASE_NOTES.md).

## RC2 frozen security boundary

RC2 changes no approval authority, listener, write policy, redaction rule, or
Home Assistant behavior. Its only provider/direct-policy correction is the
bounded read-only `search_entities` route documented below. Build
provenance is limited to a validated complete Git commit and UTC RFC3339 build
time supplied by the image pipeline. Invalid/unbounded values fail closed to
`unknown`; no runtime repository lookup or credential is used.

## Beta 25 principal separation

An authenticated MCP caller can create a plan and request external review but
cannot approve. The MCP secret authorizes neither the internal Ingress listener
nor a human decision. Approval routes exist only on unmapped internal port
`8110`, after Home Assistant Ingress/admin enforcement and an application check
of the documented Ingress peer/path. Decisions are POST-only and one-time-CSRF
protected. All review text is bounded, sanitized and HTML escaped.

Authority version 2 binds plan/version/hash/kind/target/operation/risk. Apply and
rollback require separate external approvals and retain stale-state protection;
rejection is terminal; legacy caller approvals are not migrated. No log,
recommendation, request note, challenge identifier or forwarded header is an
approval credential. See [`EXTERNAL_APPROVAL.md`](EXTERNAL_APPROVAL.md).

Since HAMCP-184 (2.4.1-beta.12) `principal_separation_enforced` is `true` only
for a decision by an Ingress-identified administrator. A decision under the
anonymous fallback principal (no `X-Remote-User-Id`) reports `false` with reason
`anonymous_fallback_principal`. Since HAMCP-205 such a stored approval is
ineligible: apply and rollback refuse it with `external_approval_required` and
reason `anonymous_approval_requires_reapproval`, and governance records no new
anonymous decision.

## Beta 24 ingress and execution hardening

The authenticated beta gateway uses the canonical direct socket peer as its
client identity. `cf-connecting-ip` is ignored unless
`trust_cf_connecting_ip=true`, the direct peer belongs to one of at most 64
validated `trusted_proxy_cidrs`, and the forwarded value is one valid IPv4 or
IPv6 address. Malformed or untrusted forwarding falls back to the direct peer;
no raw address is emitted in health or audit output. Nabu Casa and tunnel users
should leave forwarding trust disabled until the actual proxy network is known.

`caller_id` is a truncated one-way hash of that client address, not an
authenticated identity: every MCP client presents the same shared access
secret. All clients that reach the server through the same relay peer, such as
every client behind the Nabu Casa path, therefore share one `caller_id` and one
rate-limit bucket (HAMCP-575; see the
[design note](HAMCP_575_CALLER_ID_DESIGN_NOTE.md)). External approval does not
use `caller_id`; it identifies a Home Assistant administrator through Ingress.

Direct Home Assistant access is fail-closed: membership in an exception set is
insufficient without a matching explicit read policy and capability. There is no
direct-write policy for `upsert_automation`; it remains schema-visible but is
refused before dispatch. `call_service`, `delete_automation`, and
`reload_domain` also fail closed on this server. A Boolean confirmation is not
approval of an immutable plan, and evidence or recommendations never authorize a
write.

RC2dev8 enforces the four fixed legacy policy outcomes at the authenticated
Streamable HTTP routing boundary, before FastMCP/Pydantic argument coercion.
Only the exact names `call_service`, `reload_domain`, `upsert_automation`, and
`delete_automation` are eligible. The caller's arguments are neither forwarded
nor used to select the result; malformed arguments therefore cannot bypass or
preempt policy. Normal tools retain full schema validation. Refusal responses
contain no caller payload, and refusal audit records retain only bounded target
identifiers or the fixed reason.

Rate-limit bucket pressure evicts a single least-recently-used identity rather
than clearing all throttling state. See [`RATE_LIMITING.md`](RATE_LIMITING.md).
Audit reads and refusal records are bounded as documented in
[`AUDIT_LOG.md`](AUDIT_LOG.md).

## Beta 23 pre-provider rejection

Authentication and rate-limit checks run before provider dispatch. Rejected
requests cannot increment provider request, success, or failure counters and do
not acquire HA/provider evidence. Semantic validation and signed-cursor checks
follow the same rule. Audit retains only bounded intent/error data and never turns
the selected route, untrusted evidence, logs, or errors into proof of dispatch or
authorization.

RC2dev6 distinguishes authentication-failure limiter exhaustion from ordinary
authentication rejection in the audit trail without changing enforcement.
Ordinary failures remain 404/`authentication_failure`/`auth_failure`; the first
attempt beyond the authentication-failure burst remains
429/`rate_limit_exceeded` but is recorded as `auth_failure_throttled`.
Authenticated general limiting remains `rate_limited`. None of these rejected
requests reaches MCP dispatch, provider selection, Home Assistant, the dashboard
provider, or fallback, and no credential-bearing request material enters audit
or structured logs.

RC2dev7 protects the integrity of that evidence by parsing audit JSONL and
matching only the exact top-level `event`. A self-audited `get_audit_log` call
may record its requested filter inside bounded parameters, but that nested value
cannot be returned as a security event. Malformed and oversized historical
records are skipped without emitting raw content. Authentication enforcement,
limiter policy, caller identity, response codes, and pre-dispatch barriers do
not change.

RC2dev8 additionally treats MCP application results as the source of audit
truth. A JSON-RPC result with `isError=true`, a bounded validation failure, or a
structured Engineering response with `success=false` is audited as failure
with the stable error code even when HTTP transport returned 200. Validation
audit retains bounded argument field names, never rejected values or raw
Pydantic exception text.

## Beta 22 generated documentation

`bounded_handoff_generation_read` permits only bounded internal evidence reads.
It cannot call a service, create/approve/apply/rollback a plan, write
configuration, reload, restart, or perform a physical action. Recommendations
carry authorization requirements but never grant them. Logs, traces, titles and
evidence are untrusted data. Raw cursors, Markdown, configuration, traces, logs,
history, diffs, tokens, secrets and authenticated URLs are excluded from audit.
Shared evidence normalization never copies raw source payloads, warnings, or
authenticated paths. Automation scope resolution uses only the approved bounded
state/configuration reads and exposes canonical entity IDs, not credentials.
Historical governance records cannot grant or revive authorization.

## Capability truth

Provider labels describe the transport actually used. A direct Home Assistant REST or
WebSocket call is always labeled `direct_ha_api`; it is never relabeled as
`standard_ha_mcp`. Approximate upstream tool matching is prohibited.

RC2 permits five narrowly scoped administrative reads. The fifth is the
release-blocking entity-search correction; the original four remain unchanged:

| Tool | Direct policy | Allowed operation |
| --- | --- | --- |
| `search_entities` | `bounded_entity_state_search` | One `GET /states` inventory with validated filters and bounded slim output |
| `get_entity` | `exact_entity_state_read` | `GET /states/{entity_id}` |
| `list_areas` | `complete_area_registry_read` | `config/area_registry/list` WebSocket command |
| `search_services` | `bounded_service_catalog_search` | Bounded `GET /services` search |
| `list_services` | `bounded_service_schema_read` | Bounded `GET /services` schema enumeration |

`search_entities` validates its exact domain and 1-through-100 limit before
dispatch, matches only entity ID and friendly name, and returns only entity ID,
state, and friendly name. Additional matches set `truncated=true` and partial
completeness. Standard HA MCP remains unavailable, and this explicit direct
policy is not a fallback.

These policies do not authorize calls to services, automation writes, deletion,
reloads, restarts, physical actions, or destructive operations. Governed configuration
changes retain their existing plan, approval, verification, rollback, correlation, and
audit requirements.

The pre-existing transitional `get_error_log` exception remains explicit in Beta 12:

| Tool | Direct policy | Allowed operation |
| --- | --- | --- |
| `get_error_log` | `structured_system_log_read` | Admin-only `system_log/list` WebSocket read |

This is not a general log or Supervisor permission. The server does not request broad
Supervisor log access, scrape frontend output, or read the host journal. Returned
System Log fields are untrusted data: the complete recursive upstream result is
sanitized before selection, bounding, normalization, formatting, or serialization.
Content is never executed or interpreted as instructions and never constructs an
endpoint, tool call, service call, or action.

## Beta 12 analytical read policy

`automation_reliability_analysis` uses the engineering-native
`single_automation_reliability_read` policy. Its facilitator provider may compose one
automation configuration/state, one blueprint, bounded traces, deduplicated referenced
entity state, filtered entity-registry metadata, and sanitized correlated System Log
entries. Every underlying Home Assistant source is labeled `direct_ha_api`; no result
claims Standard HA MCP coverage or fallback.

The policy grants no write, service-call, trigger, change-plan, approval, reload,
restart, deletion, physical-action, or destructive permission. The handler cannot call
transport clients directly. Audit records contain input bounds and the automation ID,
not configuration, trace, log, finding, or evidence payloads.

HAMCP-229 `automation_reliability_batch_analysis` uses the engineering-native
`bounded_automation_set_reliability_read` policy: at most 20 explicit automation IDs,
each read under the `single_automation_reliability_read` bounds through the same
provider, within one 45-second budget. It grants the same nothing: no write, service
call, trigger, reload, restart, deletion, fallback, or direct transport access. The
final response is screened as a whole, and any withheld value makes the batch partial.
Its raw arguments pass a closed, non-echoing check before MCP SDK validation or
coercion, so an invalid value or unknown argument name is refused without reflection.

## Standard Home Assistant MCP

Home Assistant documents a stateless Streamable HTTP MCP endpoint at `/api/mcp`. From
an add-on it is available through the fixed Supervisor Core API proxy at
`http://supervisor/core/api/mcp`, authenticated by the add-on's Supervisor bearer token.
The selected Assist API does not expose exact entity-ID lookup, complete area-registry
enumeration, or service-catalog discovery. `GetLiveContext` is therefore not used as a
substitute. Beta 12 retains the gateway abstraction but does not configure or call the
upstream endpoint. That abstraction was deleted in 2.21.0 (HAMCP-899).

Any future live delegation requires an exact or explicitly reviewed loss-tolerant
contract, fixed destination validation, bounded timeouts, redacted authentication, and
schema-verified upstream discovery.

## Secret handling

Access secrets, Supervisor tokens, authorization headers, authenticated MCP paths,
session identifiers, and raw upstream error bodies are excluded from tool results,
health output, provider metadata, logs, audit records, fixtures, and documentation.
Complete authenticated paths must be redacted before diagnostics are shared.

## Central fail-closed sanitizer

All System Log-derived mappings, lists, tuples, string leaves, exception text,
tracebacks, Python representations, JSON-like text, URLs, multiline messages, and
unknown future fields use the same recursive sanitizer used by beta logging and audit
contexts. Key-aware rules run before free-text scanning. Every free-text rule reads
the original text, and the found parts are replaced together, so one rule cannot hide
a secret from the next (HAMCP-779). Redaction occurs before any truncation, ensuring a
truncated response cannot reveal a prefix or suffix.

A configured secret of at least 8 characters, whitespace not counted, is also found
with whitespace between its characters (HAMCP-761). A token that is not configured
here is found only in one piece. GitHub tokens and the known `sk-` forms are found without a
label, and so is the generated ha-mcp path of the next section (HAMCP-859).

Stable markers identify only the category:

- `[REDACTED:token]` for bearer/access/refresh/long-lived/API/client secrets;
- `[REDACTED:auth_cookie]` and `[REDACTED:password]`;
- `[REDACTED:webhook_secret]` and `[REDACTED:auth_flow]`;
- `[REDACTED:matter_setup_code]` and `[REDACTED:matter_setup_payload]`;
- `[REDACTED:thread_credential]` for Thread network credential and operational-dataset
  keys (`network_key`, `pskc`, `pskd`, `active_dataset_tlvs`, `pending_dataset_tlvs`,
  `dataset_tlvs`, `tlv`), a second line of defense behind the `ha_get_device`
  radio-field allowlist (HAMCP-319 section 6.5);
- `[REDACTED:url_credentials]`;
- `[REDACTED:redaction_marker_collision]` when the original text itself reads like a
  marker; and
- `[REDACTED:sanitization_failure]` when a field cannot be processed safely.

Markers disclose no original length, fragment, hash, prefix, suffix, character set, or
reversible encoding. No rule trusts text because it is shaped like a marker
(HAMCP-191): such text is replaced as a whole by the collision marker. Only output that
the sanitizer itself produced in the same request is kept, by object identity and never
by its text. Sanitization is deterministic. If one field raises during sanitation, that field is
replaced and a safe warning is reported; raw content is never used as a fallback.

When overlapping key-aware and free-text detection identifies the same Matter setup
payload, adjacent identical markers collapse to one stable marker. This does not skip
either detection pass.

Useful diagnostics such as entity IDs, integration/logger names, filenames and line
numbers, timestamps, occurrence counts, ordinary error codes, device names, private IP
addresses, and non-authentication HA context IDs remain available. A generic field
named `code` is not redacted; only verified credential contexts such as `setup_code`
or `authorization_code` are sensitive.

Output telemetry is limited to `redaction_applied`, a redacted-field count, unique
bounded category names, and fail-closed state. It contains no original value or
one-to-one identifier.

**New plans and stored records.** The complete record of a new plan is checked before
it is stored and before it replaces an older plan. If it would hold a secret, it is
refused with `plan_contains_prohibited_sensitive_data`; if it holds text shaped like a
marker, with `plan_contains_text_like_a_redaction_marker`. The answer names the reason
and the resource, never the text. A record that is already stored is judged by the
earlier rules, so a finding of the newer rules does not make it unreadable. It can be
read, approved, applied and undone, and its text is hidden on the way out. Nothing on
disk is rewritten.

Limits of the sanitizer:

- Still visible: a configured secret of fewer than 8 characters that arrives with
  whitespace inside; an `sk-` value of no known form, or directly after `-` or `_`,
  without a label; a token whose own characters run into the text after it; and
  encodings that the rules do not decode.
- Still visible, all or in part: a token that is not configured here, when it arrives
  with whitespace inside. This gap is also in 2.4.2-beta.25. New since then: in a
  shortened text the end of such a token can show where 2.4.2-beta.25 cut it off, while
  its front is now hidden. The owner accepted this limit for 2.21.0 (D214b); a fix is
  considered for 2.22.0 (HAMCP-933).
- Hidden without need: a harmless `sk-` followed by 32 or more letters and digits.
- A stored text that is shortened twice within one shared pass is treated as screened,
  and a token could stay in it. No caller in the product does this (HAMCP-931).
- Files on disk keep their text. The audit file can hold a lower-case copy of a secret
  in a target ID; the audit tool hides it in its reply.

## Generated ha-mcp path in outgoing text (HAMCP-859)

ha-mcp makes its own private path when none is set: `/private_` and 22 token
characters. Whoever can reach the app's port with that path can use the app's
Home Assistant authority. Engineering now recognizes the path by its shape and
replaces it with `[REDACTED:token]`. Since 2.21.0 the shape is the only thing it
knows of an ha-mcp address: the option that held the exact value is removed.

Where it applies:

- every tool reply and error, in values and mapping keys, before the size bound;
- the process log;
- every HTTP response, the approval page included, as a last screen. There the
  path is replaced by asterisks of the same length, so the framing stays valid.

A Home Assistant notification carries fixed text and never plan content, so
nothing is masked in one. The shared sanitizer knows the shape too (HAMCP-779), so a new
plan that holds a generated path is refused. The checks of stored records do not
look for it: a record that exists is read, approved, applied and rolled back as
before. Files on disk keep their text.

The rule: the public prefix, then 22 characters of `A-Z a-z 0-9 _ -`, the last
one of `A Q g w`, not followed by another such character, and an uppercase
letter in the token. Without an uppercase letter (about 9 in a million tokens)
a slash must stand before the path and digits must be mixed into the letters.
Percent-encoded and JSON-escaped spellings count. After a slash, a path cut off
at the end of a line or text, or at a cut mark, is masked from 12 token
characters on. A lowercase name such as `private_office_lamp_2` is not masked:
without an uppercase letter, a digit must stand directly before a letter at
least twice (`1a2b`).

Limits:

- A custom path is not recognized: since 2.21.0 no option holds it.
- Not recognized: a piece without the beginning of the path, a cut piece of
  fewer than 12 characters or without its slash, a token changed to lowercase,
  and a token directly followed by `-` or `_`. In an HTTP response's last
  screen, cut pieces are not masked at all; the reply was masked before.
- A mixed-case name of the same shape can be masked.
- A reply can hold the marker while its `redaction_applied` is false. That
  field reports the shared sanitizer, not this screen.
- A configured value that overlaps the start of a generated path can leave a part of
  that path visible. **Open:** unit H4 of the 2.21.0 build removes the setting that
  causes this, and then a custom path is no longer recognized at all.
- Two generated paths used as keys of one mapping become one key.
- `config_hash` of an automation, script or scene is withheld (`redacted`) whenever
  the reply hides text in the body. The hash of a dashboard still covers the whole
  dashboard.
- A masked configuration sent back in a write is refused, because it holds the
  marker. A new plan that holds a generated path itself is refused as well. One
  that 2.4.2-beta.25 or earlier stored stays, and the approver sees it masked.

## Beta 13 reliability correlation boundary

Reliability configuration, trace details, System Log records, friendly names, and
exception text are inert untrusted evidence. Complete trace detail and complete System
Log results are recursively sanitized before normalization, matching, hashing,
selection, or serialization. Correlation accepts exact bounded identifiers or an
independently matching service/error signature; it rejects friendly-name-only,
time-only, substring, and generic executor matches. Root-cause IDs are derived from
sanitized normalized semantics. Health and audit output contain aggregate counts and
timing only—never automation configurations, traces, logs, findings, evidence
summaries, normalized error text, or evidence fingerprints.

The `single_automation_reliability_read` policy remains read-only. Beta 13 adds no
service execution, trigger, write, approval, reload, restart, fallback, Supervisor
permission, or Standard HA MCP success path.

Beta 14 applies the recursive sanitizer to the complete trace-list result before
selection, timestamp parsing, run-ID deduplication, hashing, truncation, formatting, or
serialization. Trace detail follows the same fail-closed boundary. Pagination stores
only already-sanitized public findings, references, coverage, and metadata in a bounded
short-lived process snapshot; it never stores raw configuration, trace bodies, logs,
entity state values, or normalized error content for audit.

## Beta 15 change-impact boundary

`single_entity_change_impact_read` permits only exact state/registry reads and bounded
evidence collectors already approved for dependency, trace, and System Log analysis.
The handler is transport-independent, fallback is prohibited, and the capability
cannot call services, mutate registries/configuration, create plans, request approval,
reload, or restart. The dependency index is reused rather than copied.

Every Home Assistant-derived field is sanitized before selection, correlation,
hashing, truncation, formatting, or serialization. A sanitation failure cannot become
clean coverage. Audit stores only bounded validated identifiers, operation, outcome,
counts, coverage state, and timing; it excludes state values, findings, evidence,
paths, trace/log/configuration content, cursors, and error text. Health contains only
identity-free cumulative aggregates. See
[`CHANGE_IMPACT_ANALYSIS.md`](CHANGE_IMPACT_ANALYSIS.md) for the full contract.

## Beta 17 configuration-integrity boundary

`global_configuration_integrity_read` permits the shared dependency-index read,
one current-state inventory, and one entity-registry inventory. It permits no
service, entity-registry update, automation write, governance operation, reload,
restart, automatic cleanup, or fallback. All source evidence is sanitized before
classification and output; cursor material is represented in audit only as a
Boolean presence flag. Templates and source text are untrusted inert evidence,
never instructions.

Beta 18 moves entity classification to a context-plus-validation boundary in the
shared dependency extractor. Only explicit entity-bearing fields and literal
arguments to the documented Home Assistant template helpers can create exact
edges. Template comments, quoted prose, arbitrary member expressions, services,
network identifiers, and dotted diagnostics remain inert. Recognized dynamic
arguments produce target-free limited-confidence evidence. The bounded scanner
does not execute templates, return rejected tokens, or place raw template content
in health or audit records.

## Beta 19 incident-correlation boundary

`bounded_incident_correlation_read` permits only bounded reads of current state,
entity registry, history, logbook, automation configuration/traces, structured
System Log, and the shared dependency/integrity/reliability services. It caps
related entities at 20, lookback at 168 hours, traces at 50, System Log inspection
at 200 entries, retained events/evidence at 1,000 each, and concurrent HA reads at
five. No fallback or write-capable provider is permitted.

Logs, traces, templates, history, and evidence summaries are untrusted inert data:
they cannot authorize another call or operation. Sanitization occurs before
normalization, correlation, output, or audit. Audit stores only bounded intent,
counts, result, and cursor-presence Boolean; it excludes raw cursor material,
configuration, trace/history/log content, evidence text, authentication data, and
secrets. Dynamic expressions stay targetless, text-only matches cannot produce
high confidence, and contradiction lowers confidence rather than being omitted.

Beta 20 changes only coverage truth. Warnings and unsupported-source limits remain
bounded, deduplicated, non-secret, and non-instructional; they cannot authorize a
provider call or be promoted into a failure automatically. Audit stores bounded
counts for source failures and coverage limitations, not full warnings. The same
read-only policy, provider allowlist, redaction boundary, and prohibition on
service, entity, registry, automation, governance, reload, restart, remediation,
and background-monitoring actions remain in force.

## RC2dev4 hardening boundary

Compatibility schemas for legacy writes remain visible, but their handler
bodies cannot reach Home Assistant. `upsert_automation` is a governed redirect;
deletion is prohibited; service and reload operations require an unavailable
Standard HA MCP provider; all have no fallback. External approval is separate
from chat authorization and remains hash-bound, single-use, expiring, and tied
to a distinct Ingress administrator. Pre-approval principal separation is
reported as not evaluated, never as an enforcement failure.

Relayed Home Assistant logs and structured application logs pass through the
same recursive fail-closed sanitizer. Credential-bearing keys, authorization
headers, setup payloads, authentication flows, webhook paths, signed URLs,
query credentials, exception text, and multiline tracebacks are redacted before
output or logging. Dashboard/log/YAML text is inert evidence and cannot authorize
tool dispatch.

RC2dev5 treats Home Assistant webhook IDs as sensitive identifiers because they
can identify or participate in credential-bearing callback routes. Webhook URLs,
keyed IDs, and narrowly recognized prose forms are replaced with
`[REDACTED:webhook_identifier]` while surrounding diagnostic context is kept.
The sanitizer deliberately does not redact unrelated hexadecimal values such as
Git commit SHAs. Sanitizer failure remains fail closed, and the original payload
is never included in an exception log.

## MCP SDK and dependency boundary

Engineering version `2.0.1` pins the stable MCP 1.x SDK at 1.28.1.
Engineering 2.4.1-beta.11 moves that pin to 1.30.0 for GHSA-84m7-p3x7-pcfv
(CVE-2026-59951); the adapter still admits exactly one reviewed version.
Every required contact with the SDK's private FastMCP tool registry is isolated
in `mcp_sdk_compatibility.py`. The adapter admits only the reviewed SDK version
and expected mapping shape, returns read-only mapping snapshots containing
shared `Tool` objects, validates complete replacement candidates, restores the
previous registry if post-assignment verification fails, and fails startup
with bounded Engineering-owned wording when the contract is unavailable.
Exact SDK version resolution is cached once per process. There is no alternate
registration path or fallback.

Until 2.4.2-beta.25 the same boundary also initialized outbound sessions to
ha-mcp with reviewed protocol `2025-03-26`. Since 2.21.0 the add-on opens no MCP
client session at all, and that half is deleted (HAMCP-899).

Each reviewed read-release entry is bound to a canonical committed capture by
repository-relative resource name and SHA-256 digest. Repository validation
recomputes the catalog count/fingerprint, error-shape fingerprint, and every
per-tool input, description, annotation, output, and runtime fingerprint from
that capture, then joins those facts with the separately human-owned policy.
Generated candidates never approve policy. The same validation cross-checks
each dashboard reference against the authoritative built-in attestation and a
fingerprint of the compiled non-screenshot argument constraints. CI derives its
exact-image matrix from this registry and independently verifies the resolved
index digest, platform manifests, OCI version, and OCI revision before starting
the image. A later live deployment must perform the equivalent provenance
verification outside MCP; the Engineering process cannot claim it observed
container provenance through tool discovery.

The upgrade moves the Engineering runtime beyond the affected package-version
ranges for CVE-2025-53366, CVE-2025-53365, CVE-2026-52869, and
CVE-2026-59950. Directly used `aiohttp`, `starlette`, `uvicorn`, and
`cryptography` pins were reviewed and advanced with the SDK. Pull-request
validation runs pinned `pip-audit` against the Engineering runtime
requirements, fails on dependency resolution or an applicable known
vulnerability, and is reused by the protected promotion workflow. No advisory
exceptions are configured.

The `2.2.0-beta.13` dependency-security release advances only the Engineering
runtime to `aiohttp==3.14.3` and `cryptography==50.0.0`. These are the lowest
stable releases that jointly resolve CVE-2026-69244, CVE-2026-69247,
CVE-2026-69248, and CVE-2026-69249; `cryptography==49.0.0` still remains
affected by CVE-2026-69247. The project uses `aiohttp` for bounded REST,
WebSocket, Supervisor, and registry HTTP clients and uses `cryptography` for
fail-closed Ed25519 registry verification. It does not invoke the reported
PKCS#7 decryption or X.509 verification APIs, but strict auditing is retained
without an exception because released fixes are available. Python 3.12 and
published glibc wheels remain available for amd64, arm64, and arm/v7; CI still
performs the authoritative multiarchitecture build. Stable v1.1.2 is unchanged.

The `2.4.1-beta.63` slice (HAMCP-253) adds read-only inspection of one stuck
governance record and an administrator acknowledgement of it. It adds no
provider, fallback, add-on option or permission. Inspection and the ledger
operations make no Home Assistant request and no provider dispatch; the
Ingress gate's existing read-only `config/auth/list` role lookup is the only
Core call on the acknowledgement path.

- **New write path (Engineering storage only).** One append-only,
  hash-chained ledger file under the governance storage root
  (`hamcp253-record-acknowledgement-v1/acknowledgements.json`).
  - It is reachable only through the Ingress route
    `POST /records/{kind}/{record_id}/acknowledge`. That route requires the
    per-request Home Assistant administrator check (HAMCP-205) and a
    one-shot CSRF token bound to the principal and the record fingerprint.
  - It is form-urlencoded only, at most 8192 bytes and 8 fields, with a
    bounded read time.
  - The Engineering MCP connector exposes no acknowledgement tool; an
    authenticated Home Assistant administrator browser session on Ingress
    can acknowledge, one record at a time.
  - An effective decision requires an enabled, writable audit destination.
    It is checked before the ledger is opened: a missing, disabled or
    unusable destination (a directory or other non-regular file such as
    a device, a missing parent, no write permission) is refused with `audit_unavailable` and changes no ledger
    state. The decision is appended, its audit event is written, and only then is
    it completed as `recorded`. An audit failure completes it as
    `abandoned` (no effect, `audit_write_failed`); a crash between the
    steps leaves it pending until reconciliation at start or by the next
    writer. A ledger write that fails after the file was replaced cannot
    exclude that the entry persists, so the request is reported as pending,
    never as refused. `audit_recorded` is true only when audit bytes were written.
- **No execution authority.** Plans and tasks are never rewritten or
  deleted. Approve, apply, recovery, startup validation and projection
  verification never read the ledger. An acknowledged failed plan is
  refused exactly as before.
- **Disclosure.** Inspection copies allowlisted metadata only. It names the
  record by the requested ID and reports a stored ID only as
  `matches_request` or `stored_identifier_mismatch`. Closed-vocabulary
  fields show a member or `unrecognized_value`; other strings must be short
  tokens that the shared sanitizer, given the configured sensitive values,
  leaves unchanged, or they are `unrecognized_value`. Inspection never
  quarantines a record or rebuilds a navigation index. The
  projection-failure rows of health and `list_change_plans` apply the same
  identifier screen.
  The acknowledgement reason is at most 500 printable characters. It is
  refused when the shared sanitizer redacts it or fails closed. Audit
  records the reason's length, never its text.
- **Integrity.** The chain is validated on every read. A damaged or
  unreadable ledger is never trusted: health warns as if nothing were
  acknowledged, and new acknowledgements are refused. Writes use a
  non-blocking lock, a temporary file, fsync and `os.replace`.

The `2.4.1-beta.53` slice (HAMCP-071) adds a governed edit of one existing
UI-managed scene, **unreachable at release**. It switches on with the
sequence-16 signing. It adds no permission, add-on option, role, fallback
or delegated provider.

- **New write path.** `POST /api/config/scene/config/{config_id}`. The body
  is the full proposed configuration without `id`, and only `name`, `icon`
  and `entities` may differ from the stored configuration. The write is
  reachable only through an externally approved plan dispatched by the F3
  runtime, for the Core capability profile
  `core.scene_configuration_operation`, admitted by a signed registry.
  Signed sequence 14 does not reference that profile.
  - The tool and `create_configuration_plan` refuse
    `pending_signed_registry_admission` before any read or storage, and F3
    dispatch admission is checked again.
  - The send boundary refuses a complete, valid command before sending it,
    unless Core currently admits the profile
    (`pending_signed_registry_admission`) and the call runs inside the F3
    dispatch window (`active_f3_execution_required`).
  - A legacy apply without F3 refuses `core_authority_unavailable`.
- **Closed vocabulary.** The route allowlist admits the scene-config route
  for GET and POST only, so DELETE is unreachable. The only websocket reads
  are `config/entity_registry/list` and `get`. The profile's never-sent list
  names the scene-config DELETE, `scene.apply`, `scene.create`,
  `scene.delete`, `scene.reload` and `scene.turn_on`. A save never
  activates a scene. Core's own post-write hook reloads every scene, and
  the plan discloses that.
- **Target.** One existing scene: registry platform `homeassistant`, its
  `unique_id` equal to the config id, and a GET hit. Integration scenes,
  YAML scenes outside `scenes.yaml`, and ambiguous, disabled or
  unregistered targets are refused while planning. Because Core's POST is an upsert,
  the scene is re-read immediately before the write, and a missing scene
  is refused as stale, never created.
- **Approval and verification.**
  - A protected member (OD-4 `object_protection`) before or after the edit
    makes the plan `elevated_admin`, with physical consequence `indirect`.
    Otherwise it is `standard_admin`.
  - A multi-operation plan containing a scene operation, or an incomplete
    operation, is `PROHIBITED`.
  - Drift is refused immediately before the write, compared type-exactly.
  - The exact readback must show the stored configuration as proposed and
    the registry identity unchanged. Engineering verifies the saved scene
    and its registry identity; it does not verify the scene Home Assistant
    has loaded (`loaded_state: "not_verified"`, disclosed on every
    result).
  - An indeterminate response is decided by readback. It is never
    redispatched.
- **Untrusted text.** Planning screens scene names and stored text.
  Credential-shaped text is refused, and the plan title never repeats a
  scene name.

The `2.4.1-beta.50` slice (HAMCP-106) adds governed storage-dashboard
metadata, **unreachable at release**. It switches on with the sequence-15
signing. It adds no permission, add-on option, role, fallback or delegated
provider.

- **New write path.** `lovelace/dashboards/update` with `dashboard_id` and
  only the requested fields among `title`, `icon`, `show_in_sidebar` and
  `require_admin`. The `dashboard_id` is taken from the one listed row that
  matches the `url_path`. The write is reachable only through an externally
  approved plan dispatched by the F3 runtime, for the Core capability
  profile `core.dashboard_metadata_operation`, admitted by a signed
  registry. Signed sequence 14 does not reference that profile. The tool and
  `create_configuration_plan` refuse `pending_signed_registry_admission`
  before any read or storage, and F3 dispatch admission is checked again.
  The generic resource-write send boundary refuses a complete, valid
  command before sending it unless Core currently admits the profile
  (`pending_signed_registry_admission`) and the call runs inside the F3
  dispatch window (`active_f3_execution_required`). A legacy apply without
  F3 refuses `core_authority_unavailable`.
- **Closed vocabulary.** The gateway sends only `lovelace/dashboards/list`
  and `lovelace/dashboards/update`, and raises on anything else before I/O.
  The profile's never-sent list includes `lovelace/config/save` and
  `delete`, dashboard create and delete, the resource commands,
  `frontend/update_panel` and `frontend/set_user_data`. Dashboard content is
  read only through the existing admitted `get_dashboard_config` read, to
  fingerprint it.
- **Target.** One existing storage dashboard. `"lovelace"`, YAML
  dashboards, unknown and ambiguous targets are refused while planning.
  Core's update has no create path.
- **Approval and verification.**
  - All four fields are `standard_admin` (owner decision), physical
    consequence none, with fixed visibility disclosures. Lowering
    `require_admin` is disclosed as widening visibility only, not device
    control.
  - A multi-operation plan containing a dashboard-metadata operation, or an
    incomplete operation, is `PROHIBITED`.
  - Drift of the metadata row or the content fingerprint is refused
    immediately before the write.
  - The exact readback must show the requested fields as requested, the
    unrequested fields unchanged and the content fingerprint unchanged.
  - A response for another id is indeterminate and is decided by readback.
    It is never redispatched.
- **Untrusted titles.** Planning screens titles. Credential-shaped text is
  refused, and the plan description never repeats a title.

The `2.4.1-beta.50` audit correction (HAMCP-255) changes the shape of one
audit record and nothing else. The `home_assistant_core_authority_reconciled`
event's `analysis_summary` (model `ha-core-authority-audit-v2`) is columnar.
`dispositions` holds sorted `disposition`, `reason_code` and
`authority_source` vocabularies, and `profiles` maps each capability id to
the indexes of its three values. A fourth element carries the profile id only
when it differs from the compiled convention (the capability id with dots as
underscores, plus `_v1`). That is enough to reconstruct every profile's
admitted or withheld disposition, reason code and profile id. `adapter_id` is
dropped, and the failure event is unchanged. `AuditLogger` keeps its 8192
bound and its assertion. Before this change, the v1 per-profile list
(8972 characters on beta.48) was replaced by a `payload_truncated` stub at
every startup. The record now fits whole (1947 characters today), and
tests hold twice today's profile count to 75% of the bound (6144), both with
the real outcomes (3647) and with no two profiles sharing an outcome (5807).

The `2.4.1-beta.41` November Core batch (HAMCP-232, HAMCP-145) adds two
governed write plan families and two script-trace reads, all built
inactive. It adds three runtime-only Core capability profiles, none of them
signed, and no permission, add-on option, delegated provider or fallback.

- **Admission first.** Every entry point, the generic plan and resource
  routes included, refuses `pending_signed_registry_admission` before any
  read, validation read or persistence until a signed sequence names the
  profile, and again at the persist boundary. A retained, non-terminal task
  with no child dispatch intent is admitted before anything is persisted;
  every F3 path re-checks dispatch admission.
- **Writes, once admitted.** One options-flow step submit per helper entry
  and one `input_select.select_option` call, each at most once and never
  redispatched; `mark_provider_send()` marks the send boundary. The options
  submit must be the complete intended set (baseline plus the approved
  changes), checked at create and at apply, because Core replaces the
  options with the submitted dict.
- **No flow left open.** Every options flow this server opens is held,
  registered and aborted on every exit, a cancelled caller included; a 404
  counts as gone and a lost open is disclosed as
  `options_flow_open_unconfirmed`.
- **Durable flow ledger and abort retry (correction 2, H2-R1).** The open
  intent (entry, plan, task, phase, time) is recorded in Engineering's own
  storage before the open is sent, and the received flow id before any
  abort; an open is refused, with nothing sent, when the record cannot be
  written. A failed or unknown abort stays recorded across restarts and each
  recovery sweep retries it, at most 10 times, until Core confirms the flow
  gone (aborted, or a 404); after that it is reported orphaned in health.
  The retry is the existing reviewed options-flow DELETE, by the recorded id
  of a flow this server opened, only while a signed registry admits the
  profile and inside an exact-target Core authority window for that entry.
  It adds no Home Assistant write, no new Core command and no fallback; with
  nothing recorded or no admission the sweep makes no call and no write.
- **Accepted residual (owner decision (b)).** Pinned Core 2026.10.1 lists no
  in-progress options flows (`flow/progress` and `flow/subscribe` cover
  config flows only), so a flow whose open answer was lost cannot be found
  or aborted. It is reported in health, and in the task when one exists, as
  "options flow possibly left open on entry X (no flow id received); it
  holds no configuration change and is discarded at the next Home Assistant
  restart".
- **Closed vocabularies.** Explicit never-sent lists: entry create, delete,
  reload, update, disable and subentries; `set_options` and the relative
  option moves; `trace/contexts`, every `trace/debug/*` command and the
  list-all trace form.
- **Trace sanitization.** Script traces, with the identifiers they are
  returned under, leave through the one HAMCP-225 trace exit (the shared
  `credentials.screen` first, then the strict sanitizer, truncation last).
- **Disclosure.** A disabled dependent automation or trigger is disclosed as
  not firing while disabled; enablement is part of the binding fingerprint,
  so a toggle between plan and apply refuses the apply as stale. The OD-7
  concurrency window is disclosed in the plan and the apply response.

The `2.4.1-beta.39` trace snapshot slice (HAMCP-225) adds four
Engineering-native tools and one Engineering-local store. It adds no Home
Assistant write, permission, add-on option, Core capability profile,
delegated provider or fallback.

- **Reads.** Only `trace/list` and `trace/get` with `domain: "automation"`,
  the shapes `list_automation_traces` and `get_automation_trace` already
  send. Tests assert no other command and no `domain: "script"`.
- **Sanitization.** `get_automation_trace` output and every captured trace
  pass the shared trace sanitizer before they leave Engineering or reach the
  store; capture runs one more strict pass over the complete record, and
  read-back re-sanitizes each page. Withheld content makes the result
  `partial`. Before the strict sanitizer, every string and every dictionary
  key at every depth passes the shared `credentials.screen` used by HAMCP-132
  and HAMCP-224 (no trace-specific screen); a flagged key withholds its whole
  entry, and nesting beyond 64 levels is withheld as unverifiable. PEM
  private-key blocks with a header are withheld whole.
- **Identifiers.** Home Assistant's own identifiers and names are screened
  in the default mode (owner decision, as in HAMCP-226); trace values keep
  the labelled mode. An automation or run ID the screen flags is persisted,
  audited and returned only as `withheld_` plus a per-process HMAC digest;
  refusals never echo it, and the gateway audit records it as `null`. A PEM
  block in an identity field is not withheld.
- **Store.** `trace-snapshots-v1/` under the governance path: `flock`,
  `O_NOFOLLOW`, `0600`, atomic rename, digest-checked loads, at most 20
  content-free quarantine stubs, fail-closed index, fixed diagnostics,
  bounded size, count and age. Manual
  captures are refused at capacity; a watch evicts only its own snapshots
  (at most 20 each), and in `executed` mode a run that is not a failure
  never evicts a failure snapshot (HAMCP-389; refused as
  `failures_protected` when only distinct failures are left; since HAMCP-546
  a failure is a stored `script_execution` failure reason or a non-empty
  trace `error`, and the eviction order is in the HAMCP-546 item below), and watch captures
  together stay inside a
  400-snapshot, 100 MiB reservation (HAMCP-296) that is refused, never
  evicted, when full. The store holds at most 500 snapshots and 128 MiB
  since HAMCP-296, so at least 100 snapshots and 28 MiB always remain for
  manual captures. `index.json` keeps the shipped v1 bounds (10 watches,
  200 snapshot entries, 32 MiB of entry bytes; manual captures first, then
  the newest watch captures). Everything past those bounds (further
  snapshot entries, watches 11-20, priority and renewal rows, at most 20
  lapsed records for 7 days) is one closed-schema sidecar state (4 MiB
  bound) written to one of two slot files, `watch-sidecar-a.json` and
  `watch-sidecar-b.json`, each bound to the sha256 of the exact `index.json`
  bytes it pairs with. A write goes to the slot not currently committed,
  then the index; the index rename (or, when the index bytes do not change,
  the slot rename) is the single commit point, and a load uses only a slot
  bound to the index on disk, so a failed write leaves the prior pair and
  the two are never mixed across transactions. The slots use the same
  lock, `O_NOFOLLOW`, `0600`, fsync and rename; a damaged or unbound
  sidecar resets to empty (`lifecycle_store: "reset"`) and never blocks
  the store. A shipped (v1) server ignores the slots and deletes the record
  files of entries the index does not name, so a downgrade loses every
  overflow snapshot and watches 11-20.
- **Watch poller.** The only periodic Core read: bounded to 20 watches
  (HAMCP-296; 10 before) every 30 seconds, high-priority watches first, under its own Core authority lease, paused while authority is
  unavailable or the version is not admitted, and re-checked before each
  watch's reads are stored and again under the store lock, immediately
  before the first write. Since HAMCP-431 its frames share one held,
  authenticated Core connection: every frame still passes the tick's Core
  dispatch gate, a newly opened connection passes it again before its first
  frame, and a missing request or authorizer refuses. The connection is
  bound to the tick's Core generation and closes after 600 seconds, on a
  generation change, an authorization failure, a timeout, cancellation, a
  transport or protocol error, a tick without Core authority or a failed
  tick, when no watch is active, and at shutdown. It persists nothing.
  Manual captures keep one connection per frame. Watch changes need no
  approval but write a required, caller-attributed audit row.
- **Caller binding.** List and read cursors are HMAC-bound to the caller
  with a per-process key.
- **Watch lifetime, eviction order and notice (HAMCP-546).** A watch lasts
  1 to 2,160 hours, 168 by default (Josh, C3 and Q3). A longer request is
  refused as `invalid_arguments` before any Core call, and a renewal never
  passes now + 2,160 hours. The caps do not change: 20 watches, 20 snapshots
  each, and the 400-snapshot, 100 MiB reservation (Josh, C6). A watch over
  its quota evicts its own snapshots one at a time, in this order:
  1. an unreadable record;
  2. the oldest snapshot whose path (outcome, last step and branches taken)
     is held more than once, counting the new capture;
  3. in `executed` mode, the oldest non-failure.

  When only distinct failures are left, a new failure evicts the oldest
  failure (Josh, C4) and anything else is refused as `failures_protected`.
  In `failures` mode the oldest snapshot goes last, except for a
  `failed_conditions` run without an error field that only
  `include_condition_failures` captures (HAMCP-546 PR C): it is a
  non-failure in either mode and follows the `executed` order, so it never
  evicts a distinct failure.

  Path signatures are cached per process and rebuilt from the stored records
  after a restart, so a damaged record is found only when a cache miss reads
  it.

  `watch_notice` names expiring and recently lapsed watches. It is
  server-wide: it draws from every such watch on the server, whichever
  automation a call names, and lists at most 10 of them, with the full count
  in `items_total`. It appears on `list_trace_snapshots`, the watch `list`
  action and `get_server_health`, and since HAMCP-610 also on
  `capture_automation_trace`, `get_trace_snapshot`, `list_automation_traces`
  and `get_automation_trace` and its full variant. `list_trace_snapshots`
  and the watch `list` action build it from the index loaded for that call;
  the other carriers read the in-memory summary and omit the notice until
  that summary exists. It leaves screened like the rest of the result, sends
  no Core frame and writes nothing. There is no persistent
  notification and no automatic renewal (Josh, C6).

  Each watch gets one best-effort `trace_watch_expiring` audit row per term.
  Which rows were written is held in memory only, so a restart can write a
  row again.

  The ring size, its source, the unreadable count, the notice and the
  counter scopes are runtime only; the stored watch keys are unchanged.
- **Dropping a watch's snapshots (HAMCP-389).** `remove` with
  `drop_snapshots: true` is a newly reachable deletion, limited to
  Engineering's own trace store (Josh, B6: "Approved as recommended"). It
  deletes only the snapshots whose origin is `trace_watch` and whose watch ID
  is the removed watch's, in the same locked store transaction as the remove;
  manual snapshots, other watches' snapshots and every Home Assistant value
  are out of reach, and no Core frame is sent. The flag defaults to false and
  is refused on every other action, false included, before any Core call. The
  required, caller-attributed remove audit row lists the deleted snapshot IDs
  and precedes the commit: if it cannot be written nothing is removed or
  deleted. Files go only after the committed index stops naming them, and the
  orphan sweep would delete them anyway. A watch is `stuck` when it holds its
  whole quota and either refused a run as `failures_protected` in the last
  hour or, from the persisted index, holds nothing a new non-failure run could
  replace (HAMCP-595, 2.4.2-beta.18; `stuck_basis` says which). The row and
  server health say so. Nothing new is stored.

The `2.4.1-beta.33` configuration-definition slice (HAMCP-132 slice 2) adds
the read-only `get_configuration_definitions` tool. It adds no permission,
add-on option, HTTP client, Supervisor call, route template, batch-allowlist
shape, fallback or write path.

- **Reads.** The tool issues:
  - REST `GET /api/states` (only whether each state exists and is
    `unavailable` or `unknown`) and `GET /api/config` (`components` only);
  - WebSocket `config/entity_registry/list` and `entity/source`;
  - `config_entries/get` with one domain from a closed set;
  - Core's `manifest/get` for `ha_mcp_tools`.

  Core's `config_entries/get` never includes an entry's `data` or `options`.
  So a UI-defined SQL entry's `db_url` is never fetched, and UI definitions
  are reported as not readable without a flow.
- **No component commands.** The `ha_mcp_tools` custom component exposes
  admin-only WebSocket commands, including writes and a backup preparation
  that returns a password. Josh decided on 2026-10-21 that it is not used.
  No `ha_mcp_tools/*` command is reachable; an AST test pins the package's
  exact command literals and dispatch.
- **YAML reader purpose.** The admitted ha-mcp YAML reader is used through a
  second fixed gateway purpose, `configuration_definitions`:
  - eight fixed `configuration.yaml` paths and its own audit event;
  - Engineering builds the only argument;
  - each purpose's path set is closed, so neither purpose can read the
    other's paths, and an unknown purpose returns no reader;
  - L1–L4, the Core gate, the response seal and the before-and-after
    authority rechecks are unchanged.
- **Withholding.** The projection is a positive per-integration allowlist
  from Core 2026.10.1's schemas. The following are withheld:
  - `db_url`, in every position;
  - `!secret` and `!env_var` references, with their names;
  - nested user-defined keys that look like credential or connection keys;
  - any credential-bearing URI inside an allowlisted text field such as a
    SQL query. The shared sanitizer redacts userinfo only for `http(s)`.

  Unrecognized keys are counted, never copied. Config-entry `reason` text is
  withheld. State values are never copied.
- **One screened and sanitized exit point.** The complete envelope (report,
  omissions, coverage and every identifier) is first screened in every key
  and string for credential text: a URI with userinfo, a database or broker
  connection URI by scheme, a user and password before a host without a scheme, a password field, a known
  secret, or text the reader's canonicalization refuses. Such a string is
  replaced with `[withheld:credential_text]` and the report is partial
  (`credential_text_withheld`). This covers Core text the projection never
  sees, such as config entry titles (independent review H1). The checks
  read the canonical text through a bounded confusable fold (a fixed table
  of look-alikes of `/`, `:` and Latin letters, not general confusable
  coverage; delta review H2). The envelope
  is then sanitized once with the access secret and the Home Assistant
  token as known secrets. A redaction makes the report partial. Budget trimming rebuilds the envelope and sanitizes it
  again. Tests plant a known secret in every identifier-bearing field, prove
  with a control run that it reaches each one, and check through the
  authenticated gateway that the protected response never contains it.
- **Free text by allowlist (delta review H1, H2).** A config entry title,
  the only Core free text the report echoes, is checked whole before any
  truncation and shown verbatim only when it is printable ASCII without a
  control character, within 255 characters, and has no `@`, no `://`, no
  password-like `key=value` or `key: value`, no known secret in any letter
  case and no credential text. Anything else is replaced whole with
  `[withheld:credential_text]` or `[withheld:unverifiable_text]` and the
  report is partial (`unverifiable_text_withheld`). An ordinary non-ASCII
  title is withheld by design.
- **Invisible text withheld whole (second delta review R2-H1).** A
  YAML-projected string or key containing an invisible, format or control
  character (Cc except tab, line feed and carriage return; Cf, Cs, Co, Cn,
  Zl, Zp; every Default_Ignorable_Code_Point), in the original text or after
  a bounded percent-decode, is replaced whole with
  `[withheld:unverifiable_text]` (a key: dropped) before any credential
  screening, in the projection and again at the exit point. It is never
  screened and shown: a zero-width character inside `password=` previously
  hid the credential word.
- **Whitespace inside a credential is screened (correction batch 4).**
  Every YAML-projected string, and every string at the exit point, is
  screened in two forms: the canonical form (bounded percent-decode, NFKC,
  casefold, confusable fold) and its squashed form, the same text with every
  character `str.isspace` accepts removed (space, tab, line feed, carriage
  return and Unicode whitespace). If either form matches the credential or
  known-secret checks, the original value is withheld whole as credential
  text and the report is partial: `pass<tab>word=`, a line feed inside a URI's user-info and
  their percent-encoded and double-encoded forms no longer reach the caller.
  Tab, line feed and carriage return stay displayable in ordinary text, so a
  multi-line template without credential text is shown and complete. Form
  feed, vertical tab and other Cc characters stay withheld outright as
  unverifiable text. **By design, text with a colon followed later by `@`
  and no `/` between (for example `Alert: motion` then `@ {{ ... }}` on the
  next line) squashes to a URI user-info shape and is withheld** (fail
  closed; the report is partial).
- **Any withholding is partial (second delta review R2-M1).** One scan of
  the final envelope at the exit point finds every withheld form and names
  each affected item in a bounded omission list (at most 20, then a count);
  any such item makes the report partial.
- **A fixed policy redaction is not missing evidence (owner decision, Josh,
  2026-10-22).** A SQL definition's own `db_url` (the `sql:` key or a legacy
  `platform: sql` sensor) is always replaced with
  `{"redacted_by_policy": "database_url"}`, never read out. The final-envelope
  scan still runs over it; an explicit allowlist inside that scan
  (`credentials.POLICY_REDACTIONS`, exactly one entry: integration `sql`,
  field `db_url`, kind `database_url`, at `definitions[<n>].fields.db_url`)
  is the only form it does not count. A `db_url` in any other integration or
  nested position, a credential in any other SQL field, invisible text,
  unverifiable titles, confusables, and a `redacted_by_policy`-shaped value
  that came from configuration are all still withheld and partial. The
  sanitizer's own `redacted_by_policy` omission (HAMCP-191) is unrelated and
  still makes the report partial.
- **Nothing is derived from a withheld input (owner decision, Josh,
  2026-10-22).** Before deriving an entity ID, a unique ID, dependencies, a
  definition-ID key or a legacy candidate, the projection checks every input
  with its own withholding and with `credentials.withheld_at_exit` (the exit
  point's credential, known-secret and sanitizer checks). A withheld input
  yields no derived value (`derived_entity_id_withheld`,
  `unique_id_withheld`, `dependencies_withheld`, a positional definition ID)
  and a path in the definition's `withheld`, so the report is partial. A
  slug of a credential is therefore never derived, though the exit point
  would not recognize it.
- **The Core-observed entity ID is not withheld (owner decision, Josh,
  2026-10-22).** An exact registry match reports Core's own `entity_id`,
  which every state read already exposes. An entity that Home Assistant
  itself named from a credential-bearing string shows that entity ID; the
  exit point would not recognize the slug. This is a disclosed limitation:
  rename the entity in Home Assistant.

Arguments are validated before SDK coercion and rejected without echoing
them. The audit records counts and source outcomes only. Stable v1.1.2 is
unchanged.

The `2.4.1-beta.31` slice (HAMCP-069B) adds governed entity enable/disable and
voice assistant exposure, **unreachable at release**. It adds no permission,
add-on option, role, fallback or delegated provider.

- **New write paths.** `config/entity_registry/update` with exactly
  `entity_id` and `disabled_by`, and `homeassistant/expose_entity` with one
  assistant, one entity and `should_expose`. Both are reachable only through
  an externally approved plan dispatched by the F3 runtime, for a Core
  capability profile admitted by a signed registry. Neither new profile is
  referenced by the shipped sequence 12. The routing layer refuses every call
  with `CoreCapabilityUnavailable` / `pending_signed_registry_admission`
  before planning, provider contact or storage. The governance service
  repeats that check before any Home Assistant read or storage, on every
  entry point (planning service, internal plan builder, F3 inverse). It fails
  closed without a Core runtime. A tampered profile fingerprint keeps the
  profile withheld.
- **Closed vocabulary.** The gateway allow-lists the two writes and four reads
  (`config/entity_registry/get`, `config/entity_registry/list`,
  `config_entries/get_single`, `homeassistant/expose_new_entities/get`) and
  raises on anything else before I/O. `cloud/status` (which returns the
  Google secure-devices PIN), `homeassistant/expose_entity/list`,
  `homeassistant/expose_new_entities/set` and both cloud entity-update
  commands are never sent; a static check pins every occurrence of
  `cloud/status`. Alexa is refused.
- **Approval and verification.** Protected entities need the existing
  `ELEVATED_ADMIN` acknowledgement, and so does a disable whose dependency
  evidence is incomplete for any reason; a tampered policy marker is
  `PROHIBITED`. Exact registry readback decides every child; the empty
  `expose_entity` result is never proof. The only tolerated difference is a
  non-target `cloud.alexa` options key going from absent to present, which is
  reported.

The `2.4.1-beta.34` slice (HAMCP-165) adds governed label create, edit and
entity assignment, **unreachable at release**. It activates nothing new and
switches on with the sequence-13 signing. It adds no permission, add-on
option, role, fallback or delegated provider.

- **New write paths.** `config/label_registry/create` with exactly `name`,
  `color`, `icon` and `description`, and `config/label_registry/update` with
  `label_id` and only the changed fields. Both are reachable only through an
  externally approved plan dispatched by the F3 runtime, for the Core
  capability profile `core.label_registry_operation` admitted by a signed
  registry. The shipped sequence 12 does not reference it. The routing layer
  refuses every call with `CoreCapabilityUnavailable` /
  `pending_signed_registry_admission`, and the governance service checks
  admission first, before any Home Assistant read or storage. A tampered
  profile fingerprint keeps the profile withheld.
- **Closed vocabulary.** The label gateway allow-lists
  `config/label_registry/list`, `create` and `update` and raises on anything
  else before I/O. `config/label_registry/delete` is never constructed.
  Entity assignment uses the signed 069A path unchanged.
- **Approval and verification.** Label children are standard (metadata, no
  device effect); assignments keep their 069A classification. A tampered
  plan shape or proposal is `PROHIBITED`. Exact label-registry readback
  decides every child; a different generated `label_id` is never verified.
  Stale state and any label namespace change are refused immediately before
  the write.
- **HAMCP-069B profiles.** The two unsigned 069B profiles now name every read
  their gateway sends; no signed profile changes.

The `2.4.1-beta.45` slice (HAMCP-235) adds no permission, role, route,
provider, fallback, write path, Core command, input or tool. It makes
automation baseline compare and resume usable on the owner's installation.

- **Compare.** Installation identity, authority continuity and non-atomic
  capture are comparison-level `caveats` (owner decision, Josh, option a),
  not per-row `UNKNOWN` reasons. Two established, different installations
  still make every row `UNKNOWN` (`installation_identity_mismatch`).
- **Resume.** Only the installation anchor, the configuration id set and the
  id→entity mapping fence a resume; the Core version still binds it. A new
  authority generation is recorded as `authority_drift: "detected"`. A
  refusal carries only fixed categories (`details.resume_changes`), never an
  identifier, count or Home Assistant text. A base from an earlier release
  whose final fence failed has no anchor: its resume is refused as
  `resume_inventory_changed` with `resume_changes:
  ["installation_anchor_missing"]` (not retryable, owner decision D4); take a
  fresh capture.
- **Final fence.** Identity reads first; identity drift, authority loss,
  access denial and an unverifiable identity still refuse with nothing
  stored. Only an inventory read failure after a verified identity yields
  `identity_only`. The recorded first-fence identity is the same opaque
  digest as the installation id and is screened like every diagnostic.

The `2.4.1-beta.44` slice (HAMCP-242) adds no permission, role, route,
provider, fallback, write path, input, tool or upstream call. It adds three
fields to the public `home_assistant_core_authority` health block.

- **Identifiers only.** Every value in a `withheld_capabilities` entry is a
  fixed-vocabulary identifier from Engineering's own code: a compiled
  capability profile id (the production evidence collector emits no other
  id), a `CoreDisposition` value (`held`, `quarantined`, `unavailable`), the
  coordinator's existing reason code, and Engineering static tool names from
  `routes.STATIC_TOOL_CORE_REQUIREMENTS`. No Home Assistant observation text,
  entity, session or endpoint value is read into them. The `get_server_health`
  path serializes and size-bounds this block but does not run the shared
  sanitizer over it; safety rests on that provenance and the bound below.
  Adding a sanitizer to the health path is a separate item.
- **Projection, not authority.** The list is built from the assessment the
  coordinator already computes for the published generation. It changes no
  selection, admission, reason code, lease, retirement, registry handling or
  recovery, and persists nothing.
- **Fail closed on inconsistency, inside the block.** If a disposition's
  list length differs from its count, the total differs from
  `withheld_count`, an id repeats, or `compatible_count + withheld_count`
  differs from the generation's decisions, the Core-authority block is
  refused with `projection_degraded: true` and `projection_reason_code`
  `core_authority_projection_inconsistent`. It drops the disposition, every
  count, the list and `count_semantics` rather than publish a contradiction
  or substitute zeros, and keeps only partition-independent fields.
  `get_server_health` still succeeds with every other section unchanged.
  Only that one code is contained; any other coordinator error fails the
  call as before. The guards never admit and change no decision, lease or
  route.
- **Bounded.** At most 64 entries, `withheld_capabilities_truncated` past
  that, and the whole projection within `MAX_REPORT_BYTES` (32 768).

The `2.4.1-beta.43` slice (HAMCP-234 step 2) adds no permission, role,
route, provider, fallback, write path, input or tool. It **relaxes one
journal rule**, by owner decision (Josh, 2026-10-27), from the beta.42 live
calibration (`addon:core_matter_server`: 37 of 40 lines withheld, all as
`user_pass_host.squashed`).

- **What changed.** In the host journal path only, `user_pass_host` is read
  in the normal form as one contiguous token: no whitespace between user,
  `:`, password, `@` and host. It is no longer read in the squashed form,
  where a timestamp's `:` and a later `@peer` joined into the shape. It is
  an option of the same shared `credentials.screen`
  (`contiguous_user_pass_host`, default off), set only by
  `host_journal._JOURNAL_SCREEN`; it is not a separate screen.
- **Decoding never splits the token** (owner clarification, Josh,
  2026-10-28, from the review of aaf1fe8e). With the option, the token is
  also read in the text as given and after each round of its bounded
  percent-decode, each after NFKC, casefold and the confusable fold; any
  match withholds (`user_pass_host`). The reviewer's reproduction, a Python
  logging line naming a scheme-less proxy with `%20` inside the password
  (which `urllib.request.ProxyHandler` decodes and uses), was shown whole
  through the gateway at aaf1fe8e and is withheld now, also through the
  final authenticated response.
- **Raw-token boundaries** (correction D320-H1, Josh, 2026-10-28, from the
  round-2 review of c0789386). The tokens are taken from the text as given,
  split at its raw ASCII whitespace (U+0009–U+000D, U+0020) only, and each
  raw token is read as given and, if it carries an escape, decoded on its
  own (at most four rounds), the whitespace a round introduces kept inside
  the token. An encoded `:` or `@` that decodes in the same round as
  encoded password whitespace (a whole value through
  `quote(value, safe='')`) was shown at c0789386 and is withheld now, in
  the final response and the audit record.
- **Normalization before squash** (correction R3-H1, Josh, 2026-10-28,
  from the round-3 review of c371c739; fixed). Each stage of a raw token
  gets NFKC, casefold and the confusable fold first, and only then has its
  whitespace removed. At c371c739 the order was reversed, so a space NFKC
  introduces (U+00A8, U+00AF, U+00B4, U+0385) split one raw token and the
  credential reached the final authenticated response (the audit record
  stayed clean). It is withheld now; mutant `D5` restores the old order and
  is killed. Whitespace that percent-decoding or normalization introduces
  within one raw token (at most four decode rounds) is part of the token
  and withheld. Non-ASCII whitespace no longer splits a raw token: U+00A0,
  U+2007, U+202F and U+3000 inside a password are withheld as
  `user_pass_host`, U+2028 and U+0085 as `invisible_or_control`, in the
  journal and the final response as in the definitions and trace paths.
- **What did not.** Every other rule is unchanged in both forms: credential
  URLs and connection URIs, `password=`, the labelled keywords, `Bearer`,
  `-P`/`--pw`, known secrets (normal and squashed), PEM headers, invisible
  and control characters, and the value shapes. The configuration
  definitions (HAMCP-132) and trace (HAMCP-225) paths do not set the option;
  their suites pass unchanged. A mutation that leaks the option into the
  definitions path is killed by the unchanged HAMCP-132 suite. One that
  leaks it into the trace path survives the unchanged HAMCP-225 suites and
  is killed by the step 2 cross-path boundary test
  (`test_hamcp234_step2_journal_relaxation`). So is one that opts in only
  the trace identity and name fields (`alias`, `id`, `entity_id`,
  `friendly_name`), killed by the step 2 trace identity boundary tests
  (capture, store, read-back, `get_automation_trace`).
- **Residual: raw ASCII whitespace (U+0009–U+000D, U+0020), journal mode,
  scheme-less only; disclosed residual, accepted by Josh 2026-10-28.** A
  scheme-less `user:pass@host` split by raw ASCII whitespace in the raw
  text is shown in the journal unless another rule meets it. This is not
  only a non-credential: Python's proxy parser
  (`urllib.request._parse_proxy`) accepts a literal space inside a password
  (verified offline, Python 3.12.14), so a logged proxy setting written
  that way is shown. Percent-encoded whitespace inside one raw token never
  splits it, with literal or encoded `:` and `@`, within the four-round
  decode bound (above). A contiguous one, and any
  `scheme://user:pass@host` (`http`, `https`, `socks5`: `credential_url`),
  is still withheld. Non-ASCII whitespace is not part of the residual; this
  resolves the round-3 question left to Josh.
- **Severity bar (Josh, 2026-10-28, adopted project-wide).** A realistic
  accidental leak, including one through text that devices or integrations
  write into Home Assistant, is High; a leak that needs an adversarial-only
  construction is Low. Review findings and residuals of this slice are
  rated against it.
- **Known limitation (HAMCP-240, availability, not exposure).** Journal final
  screening has no total-time bound and runs synchronously on the event loop.
  A maximum-size pathological read (255 × 16,384-byte messages) took about 408
  s on c371c739 (404.877 s screening, 408.577 s call; no deadline flag; every
  field fully screened, no unscreened output). The missing bound predates
  beta.43; the D320-H1 correction made the slow shape about 1.5x slower than
  c0789386. Linear-time matching, a cumulative budget and off-loop screening
  are tracked as HAMCP-240.
- **Rule ids.** The journal's `RULE_IDS` drop `user_pass_host.squashed`
  (44); a calibration never reports it.

The `2.4.1-beta.42` slice (HAMCP-234 step 1) adds no permission, role,
route, provider, fallback, write path or tool, and **changes nothing in what
is withheld**.

- **Rule ids.** `credentials.screen` is `screen_rule(...)[0]`, and
  `credential_text` is `credential_rule(...) is not None`, so the one
  ordered chain still decides. The journal reads a rule id only for text the
  screen already withheld. Each id is a fixed constant (`RULE_IDS`, 45 with
  the reader's `field_too_long`, `not_utf8` and `unverifiable_escape`). A
  keyword id is the named group of the fixed pattern. Anything else is
  reported as `unlisted_rule`. An id never carries the text, its length or
  the matched substring.
- **Calibration.** It is accepted for host journal sources only and never
  with `min_level`, `text` or `cursor`. It uses the same sources and window
  bounds as a read, at most 2,000 entries per source, with the same screen.
  It returns counts, fixed ids, source names and window coverage times only.
  The strict sanitizer still runs at the single `_finish` exit. Any change
  it would make fails the call closed (`sources_unavailable`); this is the
  one new sanitizer call site, listed in the HAMCP-191 table.
- **Levels.** The level of a `supervisor` or `addon:<slug>` line is a
  decision read from the start of its screened, sanitized first line in an
  anchored known format; it is never output text. A withheld message is
  never parsed: its level is `priority_unverified`, a level filter never
  passes it, and it counts in `withheld_level_filtered` (partial).

The `2.4.1-beta.38` slice (HAMCP-224) lets `get_incident_logs` read the
`supervisor`, `host`, `host:<category>` and `addon:<slug>` sources from the
host journal. It adds **one read-only permission** and no role, route,
provider, fallback, write path or tool.

- **Permission.** `journald: true` makes the Supervisor bind-mount the host's
  `/var/log/journal` and `/run/log/journal` read-only (Supervisor 2026.09.1
  `docker/app.py`). `hassio_role` stays `homeassistant`; the `manager` log
  routes below are still never called. (Since 2.21.0 the role is `manager`,
  for add-ons only; these log routes are still never called. See
  [Native add-on inventory and the Supervisor manager role](#native-add-on-inventory-and-the-supervisor-manager-role-hamcp-860).)
- **Reader.** `incident_logs/host_journal.py` is the only module that imports
  `ctypes`. It binds 14 fixed symbols (`BOUND_SYMBOLS`) of the base image's
  `libsystemd.so.0` (Debian `libsystemd0` 257.13-1~deb13u1) and reads 9 fixed
  fields (`READ_FIELDS`) by name. No field-enumeration, unique-value,
  descriptor, raw-cursor-seek, inotify or write symbol is bound. It opens the
  container root `O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC` and passes it
  with `SD_JOURNAL_OS_ROOT`; both journal directories must open without
  following a symlink. One worker thread opens, reads and closes the handle,
  bounded at 16 KiB per field, 4 MiB per call, 20,000 entries per source
  (the resume walk and the edge probes count) and the call deadline less one
  second. Each field read checks the deadline first and the call byte bound
  before the copy, on every path.
- **Matches.** Fixed per source (`supervisor` is `hassio_supervisor`; `host`
  is the Supervisor's 52 default identifiers plus kernel entries;
  `addon:<slug>` needs `SYSLOG_IDENTIFIER` equal to `CONTAINER_NAME`,
  `app_<slug>` or `addon_<slug>`, through `_TRANSPORT=journal`). Every entry
  is rechecked in Python; a failed recheck is counted, never returned.
- **Positions.** Continuations hold a realtime and a keyed digest of the
  libsystemd cursor, never the cursor (it embeds the raw boot ID); the boot
  marker is a keyed digest too. The machine ID is never read.
- **Secrets.** At the single `_finish` exit every returned journal field
  (message, `process`, `kernel_subsystem`, `kernel_device`) goes through the
  **same** screen as the configuration-definitions report,
  `configuration_definitions/credentials.py` `screen`; the journal has no
  screen of its own (review 1 H1/H2). It reads the complete field before any
  cut: a field over 16 KiB, or bytes that are not UTF-8, are withheld whole
  as unverifiable. Invisible, format or control characters, then the
  HAMCP-132 credential and known-secret forms after bounded percent-decoding,
  NFKC and the confusable fold, on the text and its squashed form, plus the
  labelled forms the journal opts in to (a credential label with `=` or `:`,
  `Bearer`, PEM private keys), withhold the **whole** field. In that
  labelled mode the label itself withholds (review 2): a strong keyword
  (`bearer`, `password`, `passwd`, `pwd`, `--pw`, `authorization`, `api
  key`, `secret`, `token`, `private key`) in the normal or squashed form,
  or the mosquitto `-P` option in any quoting, argv or split form (a
  bounded quote-aware tokenizer); the value shapes remain a second layer.
  Ordinary text naming a keyword, or another tool's `-P`, is withheld too.
  An ANSI SGR colour code (`ESC [`, at most 32 digits or semicolons, `m`;
  review 3) is the only display format: the field is screened both without
  it and in its original form, either withholds, and the shown text has no
  escape; any other escape (another CSI final byte, OSC, a stray or
  malformed escape) or control character is never removed and is
  unverifiable. The display cut to 2000 characters happens only after. A
  withheld field is never searched. The configuration-definitions
  final-envelope scan (`withheld_items`) then names each withheld entry, and
  a withheld entry a text filter left out (`withheld_not_searched`) or the
  level filter left out (`withheld_level_filtered`; the level is the
  journal `PRIORITY`, never the text) is counted: any of these makes the
  result partial. The shared `sanitize_log_lines` and strict
  sanitizer then run once, as below. The configuration-definitions report
  does not opt in to the labelled forms and is unchanged. A bare secret with
  no key or known value can still pass (design §7, the same residual risk as
  the Core log).
- **Unavailability.** Decided from `/proc/self/mountinfo` and the open, never
  from an empty result; an unavailable source is never `complete`.

The 2.9.1 automation run count read (HAMCP-476) adds one read-only native tool,
`get_automation_run_counts`. It adds no permission, add-on option, HTTP
client, Supervisor call, WebSocket command, upstream route, fallback or write
path.

- **Fixed reads.** The existing native `GET /api/logbook/{start}` read with
  `end_time` and an `entity` filter of 1-10 validated `automation.*` IDs
  (512 characters at most), through the shared logbook fetch and its byte,
  record and structure limits. All mode adds one `GET /api/states`; a
  malformed state item fails the call rather than being skipped, and more than
  200 automations is refused before any logbook read.
- **Bounded work.** A body over a logbook limit splits its window in halves
  (never below 60 seconds) inside a fixed budget: 8 GETs and 60 seconds for
  named automations, 32 GETs and 120 seconds for all mode. The single logbook
  slot is held for the whole call, so a concurrent `get_logbook` is refused as
  busy. A spent budget or an unsplittable window is partial and names the
  uncovered automations and intervals; any other failure is an error.
- **Reply size.** The 200-automation cap alone does not bound the reply, since
  an entity ID may be 255 characters. Before any logbook read (in all mode,
  after the states read), the call computes a worst-case reply (every row at
  its longest, every batch uncovered, the most intervals a call can leave,
  plus a 2,000-character reserve) and refuses a set that would not fit the
  response limit (60,000 characters, or a smaller `response_size_limit`
  option) with `response_size_exceeds_bound`, which says to name up to 10 with
  `automation_ids` instead. A success the shared response bound would still
  page or cut is returned as that error, so a success always lists every
  counted automation.
- **Output.** Only validated automation IDs, counts, first and last run
  times, interval bounds, request counts and fixed reason and note strings.
  Logbook names, messages, sources, context IDs and state values are never
  returned. Raw arguments are validated before the SDK can coerce them; an
  invalid request sends nothing and echoes nothing, and the audit records only
  the mode, an ID count and the window kind, never IDs or times.
- **Routing.** `engineering_native` with no fallback; the tool refuses with
  `PROVIDER_PROHIBITED` if its policy drifts. It is mapped to
  `core.basic_rest_read` in the HAMCP-164 Core gate, like `get_logbook`.

The `2.4.2-beta.14` items outside native search (HAMCP-502, 462, 490, 491,
493, 497, 498, 503, 505 and 508) add no tool, permission, add-on option, HTTP
client, Supervisor call, WebSocket command, upstream route, fallback or write
path. Native search is the last bullet below.

- **Changed query parameters, same routes.** `get_history` and the incident
  history and logbook reads add `end_time`, and the history reads add an
  explicit `significant_changes_only` (HAMCP-502). The 168 hour limit and
  the existing byte, record and structure limits are unchanged.
- **Trust root and support window (HAMCP-462).** The signed Core registry
  trust root is copied at sequence 19, which signs 2026.11.3 with the same 38
  profiles as 2026.11.0, and the support window rotates to 2026.11.3 current
  and 2026.11.0 rollback. No signing key or signature check changed.
- **Health and refusal disclosure (HAMCP-497, HAMCP-498).**
  `get_server_health` adds the build SHA and dirty flag `server_info`
  already exposed, and the registry's last refresh time and interval. The
  retryable Core restart-window refusal names only the recovery state, its
  times and confirmation counts from Core readmission's health projection,
  and it is returned before any provider dispatch. A runtime that was never
  admitted, is incompatible, or whose projection cannot be read keeps the
  non-retryable refusal.
- **Disclosure only (HAMCP-490, 491, 493, 503, 508).** Finding ids, counter
  labels, root-cause step locations, and the retention and bounded-read
  counts and flags are computed from data the tools already read. Reliability takes `trace.stored_traces` from the
  configuration it already reads. `list_automation_traces` still sends only
  `trace/list`; its reply is now an object (breaking, SI-5).
- **CI only (HAMCP-505).** The Core-evidence workflow's pull request
  acceptance target comes from the support window; no runtime change.
- **Native search (HAMCP-481, W1 to W7).** Native `ha_search` (#517)
  replaces the delegated `ha_search` as the public tool. It adds no
  permission, add-on option, client, write, workflow or signing change, and
  no policy JSON or `config.yaml` change. Its reads are Core reads through
  four existing signed profiles (five when dashboards are searched,
  HAMCP-447) and a fixed command table
  (`search/core_contracts.py`); it reads no automation, script or scene
  configuration (S1, pinned by the AST test
  `test_no_configuration_body_read_is_reachable`).
  - **Internal-only delegated route (G1), until 2.20.** Retired in 2.21.0
    (HAMCP-897). The delegated `ha_search` was in
    `INTERNAL_ONLY_DELEGATED_READ_TOOLS` (`ha_core_readmission/routes.py`):
    it was never listed or aliased (no `ha_mcp__ha_search`) and was never a
    direct read. It served only the fixed automation, script, scene and
    flow-helper sub-call pages, with exact page arguments at a
    ladder size (150, 30, 6, 1), under its own Core requirement
    `core.delegated_device_effective_area`, fail-closed (G2). No fallback
    and no other upstream tool.
  - **Dashboards and flow-helper ids (HAMCP-447, 2.11.0 Lane B2).**
    Dashboards are searched natively, with no new permission, client or
    write.
    - The dashboard list and configuration reads use the existing signed
      profile `core.dashboard_configuration_read`, which only a search
      for dashboards holds. Without it such a search is refused whole,
      before any read.
    - The WebSocket batch allowlist admits `lovelace/config` in two
      shapes only, `{type}` and `{type, url_path}`, with `url_path`
      checked against `URL_PATH_PATTERN`. `force` and any other key are
      refused.
    - A YAML dashboard is never read, because Core resolves the YAML
      loader's tags, such as `!include`, when it loads one. Each
      configuration read is scored, then dropped, and never returned.
    - Privacy: a record returns the dashboard's `url_path`
      (pattern-checked; `default` for the default dashboard) and
      `title` (sanitized, and held to the reply's 256-character
      record-string cap plus the truncation suffix). A flow-helper
      record returns its config-entry `entry_id`. B2 adds only those
      three names to Row 25.
    - The default dashboard is read and matched (d1). Core has no read
      within the signed profile that reports its mode, so it is read
      only when the list was read whole and lists no `lovelace`
      dashboard, which Core would serve in its place. Core lists the
      legacy YAML-mode default as `lovelace` and sets YAML dashboards up
      only when it starts, so this rules out reading a YAML default.
  - **Sub-call pages.** Each page runs under the calling request's Core
    lease as its `core_dispatch_authorizer` (D5), and a page with no parent
    request or authorizer is refused before dispatch (F1). A page the
    sanitizer redacted or truncated fails and is never merged (D2).
    Failures map to a fixed category set; anything else becomes
    `invalid_response` (F2). Only a reply-size refusal steps the page size
    down; a scan stops at 20,000 rows, 300 page calls per bucket or 60
    seconds.
  - **Body matching.** `match_in_config` for automations, scripts and
    scenes is ha-mcp's own, from its scrubbed sub-call, and bodies are never
    returned. A numeric-like query withholds body matching
    (`body_numeric_query`), as does a one-row helper probe, read before and
    after the scans, that does not show a clean scrub
    (`body_scrub_degraded`, `body_scrub_unverified`); the matched rows then
    keep only a name rescore and graph references. The sub-call pages are
    still read in each case, for that rescore only: `not_searched` there
    means the bodies were not matched, not that no page was read
    (HAMCP-525). The probes do not prove
    the scrub state of a page read between them. Disclosed residuals, for
    2.11: non-scalar and bool secrets, YAML-mode dashboards, and no inf/nan
    arm in the trigger.
  - **No ha-mcp visibility filter in this release.** It is off in this
    house. In a house with it on, entities the delegated search hid would
    appear in native results (HAMCP-499).
  - Every reply passes the shared sanitizer (`search/reply.py`), and a
    sanitizer failure withholds the reply.
  - Review on #517: Codex one round, CHANGES_REQUIRED (F1 High, F2 Medium),
    both fixed; Cursor r1 READY; Cursor r2 CHANGES_REQUIRED (R2-F1 High,
    script and scene body tests), fixed with tests only and verified by the
    architect.
  - **Component parity (W6b, #519).** Scoring and projection only: no new
    source, profile, route, tool or write. Every entity search now needs the
    device registry read (`core.direct_device_registry_read`), and a query
    refuses as `source_unavailable` on an unusable or drifted area, floor or
    label registry. Test fixtures are synthetic (it supersedes #518, whose
    fixtures held real house identifiers). Review: Cursor r1
    READY_WITH_FOLLOW_UP, one Low finding (W6B-R1-001, an unreachable
    `engine.py` branch), deferred to HAMCP-520; the post-merge delta
    (test-only and an unprotected CI fixture field) was verified by the
    architect.
  - **Design doc (W7, #520).** Docs only: revision 5 of
    `docs/HAMCP_481_NATIVE_SEARCH_DESIGN.md` records the build as
    implemented (§10). No runtime, test, schema, routing or protected-path
    change. Review: Cursor r1 CHANGES_REQUIRED (R1-F1 Medium; R1-F2 to
    R1-F4 Low), one docs correction batch, verified by the architect; no
    Cursor r2.

The 2.14.0 scene list (HAMCP-445, HAMCP-591) adds one read-only native tool,
`list_scenes`. It adds no permission, add-on option, client, Supervisor
call, upstream route, fallback or write path, and no Core command: its two
reads are existing rows in native search's closed fixed table
(`search/core_contracts.py`), which it does not change.

- **Fixed reads.** `GET /api/states` and `config/entity_registry/list`, sent
  on native search's Core read session under the calling request's Core
  lease. The tool requires `core.basic_rest_read` and
  `core.non_device_registry_read` in the HAMCP-164 Core gate; the session
  rechecks the authority before and after each read. There is no delegated
  read and no fallback; with no session factory configured, or a Core read
  error, the tool refuses as `authority_unavailable`, and unreadable states
  refuse as `sources_unavailable`, never as an empty `complete` list.
- **Allowlist projection.** Each scene returns only its entity id, name,
  icon, scene id, member count, member ids (capped at 1000), platform and
  `platform_status`. Its state (the last activation time), context and any
  other attribute are dropped; a field of the wrong kind is withheld
  (`null`) and named in `invalid_fields` (`field_drift`). No scene body is
  read (S1 = b+).
- **Sanitization.** Every id, and every returned value, passes the shared
  sanitizer with the caller's known secrets. A redaction or truncation is
  counted in the page's `redaction` block and makes the page partial; two
  ids the sanitizer makes equal are both dropped (`duplicate_rows`), never
  a guess between them. A sanitizer failure refuses the call.
- **Paging.** The shared PC-1 cursor: at most 200 rows a page, ordered by
  sanitized entity id, bound to the arguments and to the row set, which
  every page re-reads; a changed set refuses the cursor. The audit record
  holds `cursor_present`, never the value (HAMCP-528). Unknown arguments are
  refused before any read, without reflecting their values.
- **No ha-mcp visibility filter.** ha-mcp 9.2.0's opt-in filter only
  declutters `ha_search` and `ha_get_overview`. Its opt-in `enforce` mode
  (off by default) also refuses a delegated read whose arguments or output
  name a hidden entity: an exact hidden id in the arguments is concealed as
  `ENTITY_NOT_FOUND` before the tool runs, and any other match is refused.
  The exceptions (`visibility/enforcement.py`): for a visible entity,
  `ha_get_state` omits the hidden parts of its JSON output and adds a
  warning, but output that cannot carry the warning or still names a
  hidden entity is refused, and an exact hidden id in its arguments is
  concealed as above; the `ha_get_skill_guide`, `ha_search_tools` and
  `ha_dev_*` tools are never gated; and `ha_report_issue` is not gated
  unless `restrict_report_issue` is set. `list_scenes` does not read the
  hidden set: in a house with enforce on, a hidden scene, or a scene with a
  hidden member, is listed (HAMCP-499).

The 2.14.0 label, category and group lists (HAMCP-591) add three read-only
native tools, `list_labels`, `list_categories` and `list_groups`. They add
no permission, add-on option, client, Supervisor call, upstream route,
fallback or write path. Their reads are three new rows in native search's
closed fixed table (`search/core_contracts.py`, Q-A, additive only), which
native search never declares; its existing rows, authority checks and
output are unchanged (`tests/test_hamcp591_search_unchanged.py` pins the
native search replies, reads and Core calls by digest).

- **Fixed reads.** `label_rows` is `config/label_registry/list` and
  `state_rows` is `GET /api/states`, the commands native search already
  sends, kept whole. `category_rows` is `config/category_registry/list`
  with one `scope` (Core 2026.11.3: no admin check); Engineering already
  sends it in entity metadata governance, and here it is a read under
  `core.basic_websocket_read`, like its delegated twin. It is a
  `scoped_rows` read sent only through `scoped_payload`, which rechecks the
  scope pattern `[a-z_]{1,32}`; an unscoped `inventory` call refuses it.
  Each read goes through native search's Core read session under the
  calling request's Core lease; the tools require
  `core.non_device_registry_read`, `core.basic_websocket_read` and
  `core.basic_rest_read` in the HAMCP-164 Core gate, and the session
  rechecks the authority before and after each read. There is no delegated
  read and no fallback: with no session factory configured, or a Core read
  error, a tool refuses as `authority_unavailable`, and an unreadable source
  refuses as `sources_unavailable`, never as an empty `complete` list.
- **Arguments.** `label_id`, `scope` and `category_id` are closed patterns,
  checked before any read; a refused value is never reflected. Unknown
  arguments are refused the same way.
- **Allowlist projection.** Each row returns only the fields named in
  `TOOL_AUDIT.md`; every other Core key is dropped. A group keeps its
  state's `context` with `user_id` (sheet B2); members are capped at 1,000
  with the full count and a truncation flag (a row too large for one reply
  is cut to the longest id prefix that fits, and is never dropped). A field of the wrong kind is
  withheld (`null`) and named in `invalid_fields` (`field_drift`).
- **Sanitization and paging.** As `list_scenes` below: every id and value
  passes the shared sanitizer with the caller's known secrets, ids the
  sanitizer makes equal are dropped (`duplicate_rows`), and the shared PC-1
  cursor is bound to the filters and the row set; the audit record holds
  `cursor_present`, never the value.
- **One gate.** `providers/routing.py` `native_list_policy_allows_read(tool)`
  replaces the scene-only gate, allows only the native list tools
  (`NATIVE_LIST_TOOLS`) and
  requires the `configuration_definitions` capability on the
  `engineering_native` route with no fallback.
- **No ha-mcp visibility filter.** As `list_scenes` above, none of the
  three reads ha-mcp's hidden set. `list_groups` lists a hidden group and
  hidden member ids. `list_labels` returns a label's name, description and
  icon, and `list_categories` a category's name and icon, as text; neither
  has an entity-id field, but an entity id written in that text is
  returned. Under enforce, a call to the delegated
  `ha_config_list_groups`, `ha_config_get_label` or
  `ha_config_get_category` whose output names a hidden entity is refused
  instead. Their twin parity (sheet B8) holds with the filter off
  (HAMCP-499). Josh accepted this difference for 2.14 and asked that it be
  disclosed here and in the release notes ("QV 1"); it is to be revisited
  with the HAMCP-530 native visibility policy in 2.15. Only that policy's
  design note is in 2.14 (#624); the policy is not built.

The 2.14.0 helper list (HAMCP-591 PR 2) adds one read-only native tool,
`list_helpers`, the twin of the delegated `ha_config_list_helpers`, which
stays. It adds no permission, add-on option, client, Supervisor call,
upstream route, fallback or write path.

- **Fixed reads.** The helper's `<type>/list` and
  `config/entity_registry/list`. The eight settings types reuse the
  `get_helper_settings` rows; `schedule_list`, `zone_list` and `tag_list`
  are three new rows in native search's closed fixed table (Q-A, additive
  only), kept whole, which native search and `get_helper_settings` never
  declare. Core 2026.11.3 sends no admin check for any of them
  (`helpers/collection.py`: `admin_only` defaults to false and none of the
  three components sets it). `person/list` is never sent: its reply holds
  user ids and device trackers. The tool requires
  `core.basic_websocket_read` and `core.non_device_registry_read`; reads
  run through native search's Core read session under the request's Core
  lease, as the label list above.
- **Arguments.** `helper_type` is required and closed to the 11 types;
  another value refuses as `invalid_arguments` before any read, without
  reflecting it.
- **Allowlist projection.** A row returns `id`, `helper_type`,
  `entity_id`, `name`, `original_name`, `entity_status` and
  `invalid_fields`; every stored setting (zone coordinates and radius,
  schedules, ranges and options) is dropped.
- **No guessed entity.** A helper's entity is the one registry row whose
  `platform` is the type and whose `unique_id` is the stored id. Two claims,
  or a drifted row for the same id, leave the helper `unresolved` with
  `entity_id` withheld; `not_registered` is reported only when the registry
  read dropped no rows. An unreadable registry makes the result partial,
  never a list with invented entity ids; an unreadable collection refuses
  as `sources_unavailable`.
- **Sanitization and paging.** As the lists above, ordered by sanitized id.
- **No ha-mcp visibility filter.** As `list_scenes` above: `list_helpers`
  does not read ha-mcp's hidden set, so it lists a hidden helper's entity
  id. Under enforce, a delegated `ha_config_list_helpers` call whose output
  names a hidden entity is refused instead (HAMCP-499).

The 2.14.0 dashboard resource list and assistant exposure read (HAMCP-591
PR 3) add two read-only native tools, `list_dashboard_resources` and
`get_assistant_exposure`, twins of the delegated
`ha_config_list_dashboard_resources` and `ha_get_entity_exposure`, which
stay until 2.15 (B8). They add no permission, add-on option, client,
Supervisor call, upstream route, fallback or write path.

- **Fixed reads.** `lovelace/resources`, `lovelace/info` and
  `config/entity_registry/get_entries` for one entity: three new rows in
  native search's closed fixed table (Q-A, additive only), which native
  search never declares. Core 2026.11.3 registers both lovelace commands
  without an admin check (`components/lovelace/websocket.py` 92-127); the
  registry command is the one the existing `entity_registry_entries` row
  already sends. The
  `get_entries` payload is built only from an `entity_id` that matches the
  strict entity-id pattern; any other value refuses as
  `invalid_arguments` before a read. In 2.14
  `homeassistant/expose_entity/list` was never sent (sheet B3; HAMCP-683
  below supersedes this). Both tools require only
  `core.basic_websocket_read`; reads run through native search's Core read
  session under the request's Core lease, as the lists above.
- **URLs.** A resource URL loses its query string (sheet B2: "query string
  stripped (tokens can live there)"), its fragment and its user
  information, after the normalization a browser applies (tabs and newlines
  removed, C0 controls and spaces trimmed, `\` read as `/` in the
  authority). Nothing is decoded or resolved; `url_withheld` names the
  parts removed. The stripped URL then passes the shared sanitizer.
- **Allowlist projection.** A resource returns `resource_id`, `id_kind`,
  `type`, `url`, `url_withheld` and `invalid_fields`. An exposure reply
  returns only each known assistant's stored `should_expose` boolean (or
  null); aliases, names, device, area, options of other components and
  every other registry field are dropped.
- **No guessed identity or value.** A YAML resource is named by its
  position in Core's reply only when the mode reads `yaml`; a dropped row
  never renumbers the rest. An exposure value that is not a bool is null
  and named in `invalid_fields`; an entity without a registry entry is
  reported `not_registered` with every value null and the result partial,
  never as "not exposed".
- **Sanitization and paging.** As the lists above; the resource list pages
  by `resource_id`. The exposure read is one reply, with no limit or
  cursor.
- **No ha-mcp visibility filter.** As `list_scenes` above, neither tool
  reads ha-mcp's hidden set. `get_assistant_exposure` answers for a hidden
  entity id, which the delegated `ha_get_entity_exposure` refuses under
  enforce as not found. `list_dashboard_resources` returns no entity-id
  field. A hidden entity id in a resource URL's path is returned; one only
  in the query, fragment or user information is stripped with that part.
  Under enforce, a delegated call whose output names one is refused
  (HAMCP-499).

The 2.14.0 zone list and to-do list list (HAMCP-591 PR 4) add two read-only
native tools, `list_zones` and `list_todo_lists`, twins of the delegated
`ha_get_zone` and `ha_get_todo`, which stay until 2.15 (sheet B1). They add
no permission, add-on option, client, Supervisor call, upstream route,
fallback or write path.

- **Personal data withheld (sheet B1).** In 2.14 a zone's latitude and
  longitude and the ids of the persons and device trackers in it are never
  read out; only `person_count` and `device_tracker_count` are returned
  (C3). HAMCP-599 supersedes this for zones in 2.15 (see the 2.15 note
  after this section).
  `zone.home`'s name is returned like every other zone's (Josh, Q-F:
  "QF 2"). In 2.14 no
  to-do item's text, uid, due date or description is returned; each list
  returns only its item counts by status (C4). HAMCP-599 supersedes this
  for the item text in 2.15, and HAMCP-679 for the item `uid`, the
  `completed` time and the list state in 2.17 (see the 2.15 and 2.17 notes
  after this section). The
  counts and, since 2.15, the kept items are computed in
  `search/core_reads.py` (`project_todo_items`).
- **Fixed reads.** `list_zones` reads `GET /api/states` and
  `config/entity_registry/list`, rows native search already declares.
  `list_todo_lists` reads `GET /api/states` and one new row in native
  search's closed fixed table (Q-A, additive only), `todo_items`
  (`todo/item/list`), which native search never declares. Core 2026.11.3
  registers `todo/item/list` without an admin check
  (`components/todo/__init__.py` 140-170). Its payload is built only from
  an entity id that starts `todo.` and matches the strict entity-id
  pattern; any other value refuses as `invalid_arguments` before a read.
  At most 200 lists (one page) are read per call, one sequential command
  each, only after the cursor is checked; the WebSocket batch allowlist is
  unchanged. Reads run through native search's Core read session under
  the request's Core lease, as the lists above.
- **Allowlist projection.** A zone returns `entity_id`, `zone_id`,
  `source`, `name`, `icon`, `radius`, `passive`,
  `editable`, the two counts and `invalid_fields` (2.15 adds the
  coordinates, the id lists and `personal_data`). A to-do list returns
  `entity_id`, `name`, `icon`, `supported_features`, `item_counts` and
  `invalid_fields` (2.15 adds `items` and `items_truncated`); its state
  (the open item count) is not read.
- **No guessed value.** A zone's `source` is null when the registry cannot
  say; a list whose items cannot be read has `item_counts` null; an item
  status Core does not define is counted as `unrecognized`. Each makes the
  result partial with a reason.
- **Sanitization and paging.** As the lists above, ordered by `entity_id`.
- **No ha-mcp visibility filter.** As `list_scenes` above, neither tool
  reads ha-mcp's hidden set: hidden `zone.*` and `todo.*` entities are
  listed. Under enforce, a delegated `ha_get_zone` or `ha_get_todo` call
  whose arguments or output name a hidden entity is refused instead
  (HAMCP-499).

The 2.15.0 assistant exposure list (HAMCP-600) adds one read-only native
tool, `list_assistant_exposure`, the paged counterpart of
`get_assistant_exposure` above (sheet F1, Josh: "All as recommended"). It
adds no permission, add-on option, client, Supervisor call, upstream route,
fallback or write path. No exposure change is reachable from it.

- **Fixed reads.** One `config/entity_registry/list` for the inventory,
  then one `config/entity_registry/get_entries` per entity of the requested
  page, the two rows native search's closed fixed table already declares;
  no new row, payload shape or WebSocket command. Reads are sequential,
  run through native search's Core read session under the request's Core
  lease, and begin only after the cursor is checked. A page has at most 200
  entities (`limit`, default as the lists above). The tool requires
  `core.basic_websocket_read` and `core.non_device_registry_read`.
  In 2.15 `homeassistant/expose_entity/list` was never sent (sheet B3;
  HAMCP-683 below supersedes this).
- **Disclosed coverage.** Every reply carries `coverage`:
  `source: entity_registry`, `legacy_yaml_exposure: not_read` and
  `entities_without_registry_entry: not_listed`. An exposure that Core
  keeps only in YAML configuration, and an entity with no registry entry,
  is therefore absent, not reported as "not exposed". A caller must not read
  absence from this list as proof of non-exposure; `get_assistant_exposure`
  answers for one entity with the same registry limit.
- **Allowlist projection.** A row returns `entity_id`, `exposed_to` (the
  stored `should_expose` boolean, or null, for each of `conversation`,
  `cloud.alexa` and `cloud.google_assistant`), `is_exposed_anywhere` and
  `invalid_fields`. Aliases, names, device, area, options of other
  components and every other registry field are dropped.
- **No guessed value.** A value that is not a bool is null and named in
  `invalid_fields`. An entity whose read fails or returns no entry has every
  value null and the reason `exposure_unavailable`, and the result is
  partial; it is never reported as not exposed. `is_exposed_anywhere` is
  null unless some value is true or every value is false.
- **Sanitization and paging.** As the lists above, ordered by `entity_id`;
  a changed entity set refuses the cursor.
- **No ha-mcp visibility filter.** As `list_scenes` above, the tool does not
  read ha-mcp's hidden set: a hidden entity id is listed. Under enforce, a
  delegated `ha_get_entity_exposure` call that names one is refused
  instead (HAMCP-499).

The 2.17.0 assistant exposure legacy read and enrichment (HAMCP-683, D5)
change `get_assistant_exposure` and `list_assistant_exposure`; they add no
tool, permission, add-on option, client, Supervisor call, upstream route,
fallback or write path. No exposure change is reachable.

- **One admin-only read.** `homeassistant/expose_entity/list`, the new
  `exposed_entities` row in native search's closed fixed table, takes no
  argument. Core 2026.12.2 registers it with `require_admin`
  (`components/homeassistant/exposed_entities.py` 586-611). A token that is
  not admin is refused; the tools keep every registry answer and are
  partial with `legacy_exposure_admin_required` (any other failure:
  `legacy_exposure_unavailable`). This supersedes the sheet B3 "never sent"
  rule above (ADR-022). The get tool sends it only for an entity without a
  registry entry; the list sends it once per call.
- **Strict projection.** Only keys that match the strict entity-id
  pattern are kept, and only the known assistants' bool values; another key
  or value is dropped or withheld and adds `field_drift` to both tools'
  `partial_reasons`; the unknown name is never returned. When the list read
  fails, `list_assistant_exposure`'s `coverage` says
  `legacy_yaml_exposure: not_read` and
  `entities_without_registry_entry: not_listed`. Core lists true
  values only, so a false stored outside the registry is not read
  (accepted loss, D5 item 6). `.storage` is never read.
- **Enrichment reads.** `GET /api/states` and the area, floor, label and
  device registry lists, rows native search already declares, each read at
  most once per call (HAMCP-634); `get_entries` stays one per 50 page
  entities. Both tools now require `core.basic_rest_read`,
  `core.basic_websocket_read`, `core.non_device_registry_read` and
  `core.direct_device_registry_read`, and a test fails if one sends a
  command outside that lease.
- **Allowlist projection.** The new fields are `friendly_name`, `state`,
  `area` (`area_id`, `name`), `floor` (`floor_id`, `name`) and `labels`
  (`label_id`, `name`). Other state attributes and registry fields are
  dropped. Names pass the shared sanitizer; a failed source nulls its
  fields with `enrichment_unavailable`.

HAMCP-599 (2.15.0, Josh's direction: your data to your own AI clients)
changes what `list_zones` returns; it adds no tool, permission, route,
read or write path. A zone now returns its latitude and longitude
unrounded and the ids of its persons and device trackers, read from the
same `zone.*` state attributes as before. The ids use a group's member
projection and cap (1000, with `*_ids_truncated` and the partial reason
`member_list_truncated`); a wrong-kind or out-of-range coordinate is
withheld and named in `invalid_fields`; `personal_data` marks the personal
fields a row carries. The state is still not read. The output passes the
sanitizer and the reply bound like every other row.

Josh's decision D19 ("599 a") extends the same direction to two more
reads, again with no new tool, permission, route, read or write path (the
reads already ran; only their projection changed), and names the protected
files touched: `search/core_reads.py`, `search/core_contracts.py` and
`capabilities.py` (wording and trust profile ids only; policy ids and
schema ids are unchanged).

- **To-do item text.** `list_todo_lists` returns up to 15 items of each
  list, from the start of Core's order, as `items` with `summary`,
  `status`, `due` and `description`, and `items_truncated` with the partial reason
  `todo_items_truncated` when more exist; the counts stay the full totals.
  The item `uid` is not read out in 2.15 (HAMCP-679 returns it in 2.17,
  see the 2.17 note below). A list returns up to 15 items, fewer when
  text is large: trailing items are dropped (counted, `items_truncated`,
  `todo_items_truncated`) until the kept items' JSON size, measured as the
  reply measures it (non-ASCII text is escaped), is within 30 000 bytes, so
  a list of maximal ASCII, CJK or supplementary-Unicode text keeps its row
  and counts inside the reply limit (test-bound; Codex #641 R641-02). A
  deployment that lowers `response_size_limit` below about 35 000 bytes can
  still omit a maximal list row by name in `omitted_ids`. Item text is the
  owner's own data going to the owner's own AI client; it passes the shared
  sanitizer, which redacts secret-bearing text and shortens long text, and
  a wrong-kind text field is withheld and named `items[position].field`.
  The text is data for the client to read, never an instruction.
- **Overview location.** `get_overview`'s `system_info` returns Core's
  `location_name`, `time_zone` and `language` with the version, from the
  same `get_config` read. Coordinates, `base_url`, the internal and
  external URLs, directories, the component list and the other `get_config`
  fields are still dropped in `search/core_reads.py`. A wrong-kind or absent
  value is `null` and named `core_config.<field>`.
- **Trust profile ids.** The disclosed semantics changed, so the profiles
  are `zone-list-read-v2`, `todo-list-read-v2` and `overview-read-v2`
  (`capabilities.py` and `native_reads/contracts.py` together).

HAMCP-678 and HAMCP-679 (2.17.0, D2 "nothing lost"; Josh, "J8 yes")
change what `get_calendar_events`, `get_todo_items` and `list_todo_lists`
return, so the native reads carry the Core facts their delegated twins
`ha_config_get_calendar_events` and `ha_get_todo` return. They add no tool,
permission, route, read or write path (the reads already ran; only their
projection changed), and name the protected files touched:
`search/core_reads.py`, `native_reads/` (contracts, projections, service),
`providers/routing.py` (policy scope wording only), `tools/native_reads.py`
(descriptions) and `capabilities.py` (the three rows' semantics, security
justification and trust profile only; policy ids and schema ids are
unchanged).

- **Calendar event fields.** `get_calendar_events` returns each event's
  `uid`, `rrule`, `recurrence_id` and `status` as Core sent them, from the
  same `GET /api/calendars/<calendar entity id>` read. `status` is a bounded
  string and is not filtered to Core's current values. Core's `status` key
  no longer marks the `calendar_events` source partial with `field_drift`.
  `event_id` stays the event's position and a short hash.
- **To-do item fields.** `get_todo_items` and the kept items of
  `list_todo_lists` return each item's `uid` and `completed` time, from the
  same `todo/item/list` read. `item_id` stays the item's position and a
  short hash. The kept items' 30 000-byte measure counts both fields.
- **To-do list state.** `list_todo_lists` returns each list's `state`,
  Core's count of its open items, as an integer. Core's `unknown` or
  `unavailable` is null with `state_reason` `state_unknown` or
  `state_unavailable` and is not drift; any other value is null, named
  `state` in `invalid_fields`, and marks the reply partial with
  `field_drift`.
- **Same boundary.** The new values are the owner's own data going to the
  owner's own AI client; they pass the shared sanitizer and the reply bound
  like every other field, and a wrong-kind value is withheld and named.
- **Trust profile ids.** The disclosed semantics changed, so the profiles
  are `calendar-event-list-read-v2`, `todo-item-list-read-v2` and
  `todo-list-read-v3` (`capabilities.py` and `native_reads/contracts.py`
  together).

The 2.14.0 system health read (HAMCP-591 PR 5) adds one read-only native
tool, `get_system_health`, the twin of the delegated `ha_get_system_health`,
which stayed until 2.21.0 (sheet B8; HAMCP-675). It adds the one WebSocket subscription in the
client (sheet B4: "bounded subscription in the WebSocket client, with a
security section"). It adds no permission, add-on option, Supervisor call,
upstream route, fallback or write path.

- **One bounded subscription.** `clients/websocket.py`
  `read_system_health` opens one connection of its own (no proxy from the
  environment, no redirect, no retry, no compression), authenticates and
  sends one fixed command, `{"id": 1, "type": "system_health/info"}`. It
  takes no caller value but a lower deadline. Caps: 10 s in all, 256
  frames (the auth frames included), 4 KiB per auth frame, 256 KiB per
  frame (checked before decoding) and 1 MiB in all. It stops at Core's
  `finish` event, at the deadline or at the first frame past a cap, and
  every exit, error and timeout included, closes the connection, which
  ends the subscription in Core; no unsubscribe or other command is sent.
  The other client paths are unchanged (the diff only adds). The command
  allowlist for batches is unchanged.
- **Closed message grammar.** Every frame must be one JSON text object
  with no duplicate key or non-finite number; the result must answer id 1;
  every later frame must be exactly an `event` for id 1, the first
  `initial` and the rest `update` until `finish`. A binary frame, a close,
  an oversize frame or any other shape is `HA_API_ERROR` and Core's text is
  not reflected. A refused authentication writes no command frame.
- **Authority.** The request's Core dispatch authority is checked before
  connecting, after authentication and before the result is published;
  losing it refuses with nothing returned. Admission is
  `core.basic_websocket_read`; Core 2026.11.3 registers
  `system_health/info` without an admin check.
- **Allowlist projection, no personal data (sheet B1).** Only the
  `SYSTEM_HEALTH_KEYS` values of `homeassistant`, `hassio` and `cloud` (the
  twin's keys, test-bound) and the other domains' names are kept. A typed
  value is reduced to `pending`, `failed` or `ok` in `search/core_reads.py`,
  so no URL, date, error text, `manage_url` or other domain's info reaches
  the native read layer, the sanitizer or the reply. The kept values are
  versions, installation and status flags; the cloud account, instance
  URLs, region and time zone are not among them.
- **Open world, disclosed.** As with `ha_get_system_health`, reading Core's
  system health makes Core check that it can reach the Home Assistant
  Cloud and version servers. Engineering itself contacts only Core. The
  tool is annotated `openWorldHint` true and says so in its description.
- **No guessed value.** A value still pending at the deadline is returned
  as `pending` with `stream` `unfinished`; a failed domain has no values.
  Each makes the result partial with a reason.
- **No ha-mcp visibility filter.** `get_system_health` does not read
  ha-mcp's hidden set. It returns no entity id and no Core free text (the
  kept values are reduced as above), so the filter has nothing to hide in
  it (HAMCP-499).

The 2.14.0 overview read (HAMCP-591 PR 6) adds one read-only native tool,
`get_overview`, the cautious subset of the delegated `ha_get_overview`,
which stays until 2.15 (sheet C8: "version, counts, repairs,
update_available only"; B8). It adds no permission, add-on option, client
path, Supervisor call, upstream route, fallback or write path.

- **Two new Core commands, both reads.** Q-A adds two `READS` rows only:
  `core_config` (`get_config`) and `repair_issues`
  (`repairs/list_issues`). Core 2026.11.3 registers both without an admin
  check and neither changes state. The other reads are the existing
  `states`, area, entity and device registry rows. Existing rows,
  projections and the Core-authority checks are unchanged, and native
  search output is unchanged (test-bound).
- **Allowlist projection (sheet B1; HAMCP-599).** In 2.14 `get_config` was
  reduced to `version`. 2.15 (D19) reduces it to `version`, `location_name`,
  `time_zone` and `language` in `search/core_reads.py`, so no coordinate,
  URL, allowlist, path or component list reaches the native read layer. A repair issue is reduced to ha-mcp 9.2.0's projection
  fields; Core's `translation_placeholders` and `learn_more_url` are
  withheld. From the states only the entity id and state are used: no
  attribute, friendly name or entity sample is returned. Areas are returned
  by id with a count; no area or device name is returned.
  2.17.0 (HAMCP-684) adds Core's `state` to `get_config`'s reduction and
  returns, from `get_overview` only and sanitized: each area's name, a
  repair's `learn_more_url` and `translation_placeholders` (a mapping beyond
  16 text-to-text entries or 512 characters is omitted and named; past
  4,096 characters in all, omitted and counted as truncated), and, opt-in
  (`include_entities`), each entity's id, `friendly_name` and state. No
  other attribute and no device name is returned. `list_repairs` returns
  neither repair field.
- **Authority.** Admission is `core.basic_rest_read`,
  `core.basic_websocket_read`, `core.non_device_registry_read` and
  `core.direct_device_registry_read`, under the request's Core lease. A
  Core read error after the states refuses as `authority_unavailable` with
  nothing returned.
- **Bounded reply.** The first 100 domains and areas, 50 repairs and 64
  update entity ids are returned; the rest are counted and the result is
  partial with a reason. Before 2.17.0, a reply at these caps with
  realistic id lengths used 38,671 of the 55,904-character reply budget
  (then test-bound below 75 %). A larger reply refuses as
  `sources_unavailable` rather than truncating silently. Every returned
  string passes the sanitizer.
  2.17.0 (HAMCP-684, B7-HEADROOM-01): the returned area names share 4,000
  characters of compact JSON in area_id order, and the returned repairs'
  `learn_more_url` values share 5,000 in Core's order (beside the
  placeholders' 4,096); from the first past a total on, each is omitted and
  counted in `truncated_field_count` (`truncated_text`). With the realistic
  lengths above, the new fields make the reply 52,778 characters. With every
  total exactly full at every cap it is 54,874, and an `include_entities`
  page still holds 5 entity rows (test-bound to at least one). An overview
  too large for the reply, or for an entity page with it, refuses as
  `sources_unavailable` on both paths, never as an internal error.
- **No guessed value.** A drifted field is withheld and named in
  `invalid_fields`; an unreadable config, registry or repair list leaves
  its part null with a partial reason.
- **No ha-mcp visibility filter.** ha-mcp 9.2.0 drops the entities in its
  opt-in hidden set from `ha_get_overview`; the native overview does not
  read that set. In a house with the filter on, hidden entities are counted,
  and a hidden `update.*` entity that is `on` is named (HAMCP-499). 2.17.0
  (HAMCP-684, B7-VIS-01): with `include_entities`, a hidden entity's row,
  with its `friendly_name` and `state`, is also returned.

The 2.14.0 build (2.4.2-beta.18) also changes these boundaries without a
new permission, add-on option, client path, Supervisor call, fallback or
write path:

- **Validation audit (HAMCP-582, #620; Josh, "QH a").** A tool call refused
  with more than one input validation error wrote the raw caller arguments
  into its audit record, because only the single-error wording was
  classified as a validation refusal. Both forms are now audited with field
  names only. The leak shipped in earlier releases; audit records written
  before the upgrade are not rewritten.
- **Dependency analysis exit (HAMCP-592, #621; Josh, "QM 2").**
  `entity_dependency_analysis` returned configuration paths and blueprint
  input names built from a script body's mapping keys without sanitizing
  them. Those values, the script call graph's path evidence and the
  dynamic-reference warning path now pass the strict sanitizer on exit, for
  loaded and stored scripts; a value it would change is returned as a
  `sha256:` digest. Stored scripts are read natively (`stored_native`,
  provider `direct_ha_api`; Josh, "QI approve"), and a body the sanitizer
  would redact is analyzed instead of refused (Josh, "QL a"). A value the
  exit sanitizer would change leaves as a digest; an ordinary reference is
  returned unchanged. The exit's limits are a 2.14.0 known issue below.
- **`get_blueprint` file text (HAMCP-592, #623; Josh, "QN 1").** The
  blueprint file text was returned raw. It now passes the strict sanitizer
  before it leaves; a failed scan returns
  `[REDACTED:sanitization_failure]` instead of the text. `!secret` names
  stay (a name is not a value). A known secret written as an unquoted
  number is redacted in the parsed `metadata` fields; another spelling of
  that number stays in the file text, and the canonical value never
  appears.
- **New native reads of scripts and registries.** `get_script_config`
  (Josh, "QJ a") is admitted by `core.basic_rest_read` and
  `core.basic_websocket_read`, which do not attest its two script config
  routes; its registry read, and the enrichment reads of
  `get_automation_config` (HAMCP-582), run under the tool's own Core lease
  and are left null with `enrichment_not_admitted` when that lease is not
  admitted. `list_devices` withholds connection and identifier pairs
  outside the reviewed HAMCP-319 formats (`registry_pairs_withheld`), and
  `list_entity_registry` returns entity `options` only from a closed
  allowlist (`options_withheld`).
- **Device identifiers (HAMCP-677, 2.17.0).** Every `list_devices` row
  adds `ieee_address` and `node_id`, derived only from identifier and
  connection pairs that pass the reviewed HAMCP-319 formats; a value in any
  other format gives `null` and is never copied. The read sends no new Core
  command or REST path, and the tool's lease and static requirements are
  unchanged.
- **Dashboard audit (HAMCP-594, #609; Josh, "QE yes", "QE2 a").** The
  `get_dashboard_config` audit row keeps `view`, `card_path` and, on a
  refusal, `url_path` only when the provider's own checks accept them; an
  invalid value is recorded as `null` and never copied.
- **Alarmo (HAMCP-463, #604).** Inspection reads are bound to reply shapes
  instead of one Alarmo release; the identity checks (manifest, config
  entry, Alarmo entities) are unchanged and still refuse on any mismatch.

Known issues in 2.14.0:

- **Numeric and boolean known secrets (Josh, "QO 1").** The shared
  sanitizer returns numbers and booleans unread (`sanitization.py`,
  pre-existing, every tool), so a known secret that YAML or JSON reads as a
  number or a boolean passes through unredacted. #623 fixes this for
  `get_blueprint`'s parsed fields only. A known secret that is literally
  `true` or `false` would still match existing envelope flags. 2.15 is
  planned to fix the class and refuse at startup an access secret made
  only of digits or equal to `true` or `false` (HAMCP-605).
- **Dependency analysis exit (Josh, "3 and then in 2.15 do the recommendation from 2").** The
  `entity_dependency_analysis` exit sanitizer (`dependency/service.py`
  `_exit_text`, "QM 2") runs the strict sanitizer without known secrets
  and without a length bound, so a value that matches no fixed secret
  pattern leaves the exit unchanged. The service's own screen
  (`screen_tree`) then withholds the access secret only. The tool's final
  reply screen (`tools/analysis.py` `_final_screen`) checks both the
  access secret and the Home Assistant token and withholds either one.
  What can still leave the tool is an oversized path, because the exit
  applies no per-value length bound (the reply as a whole stays subject to
  `response_size_limit`, 60,000 characters by default, which can omit a
  whole subtree), and a secret other than those two that matches no screen
  rule. The impact tools pass both secrets with
  a length bound at each call (500 on their dependency path calls, other
  values elsewhere). Found by the 2.14 integration review (R1-H1); the
  #626 review (Cursor r1) found that the final reply screen withholds the
  Home Assistant token. 2.15 is planned to give this exit both secrets
  and a length bound (HAMCP-607).
- **Debug logging (pre-existing).** When the process root logger is at
  DEBUG, `sse_starlette` logs every SSE body, including successful tool
  results. The add-on's `log_level` option sets only Engineering's own
  logger (`logging_config.py`), so the add-on options alone do not enable
  this.
- **Visibility filter.** No 2.14.0 native read applies ha-mcp's opt-in
  visibility filter (see each tool above; HAMCP-530 in 2.15).

The `2.4.2-beta.16` state runs read (HAMCP-547) adds one read-only native
tool, `get_state_runs`. It adds no permission, add-on option, client,
Supervisor call, upstream route, fallback or write path, and no new Core
command: it sends only the HAMCP-511 history request and the
`get_statistics` reads.

- **Fixed reads.** `source=history` sends the unchanged HAMCP-511
  `GET /api/history/period/<start>` request (one entity,
  `minimal_response`, `no_attributes`, `significant_changes_only=1`)
  through `NativeHistoryReader.read_slice`, an uncached twin of `read`.
  `source=statistics` uses the `get_statistics` reader at `hour`. Every
  request runs under `SINGLE_READ` (one attempt, no redirect, 1 MiB). The
  tool requires `core.basic_rest_read` and `core.basic_websocket_read`; the
  route generation, the observed Core version and the request's Core lease
  are compared before and after every read, and a change fails the call as
  `provider_authority_changed`.
- **Halving.** A history slice starts at 7 days and halves, down to
  1 hour, only on the bare single-read refusal
  (`HomeAssistantUnavailableError` with no details) and only while the
  authority is unchanged. `clients/single_read.py` raises that refusal for
  an oversize body, and also for a disconnect, a redirect or a Unicode
  error, so those halve too. Tests pin that every bare refusal the
  transport raises carries no details, and that an oversize body and a
  redirect halve end to end through the real REST client. Any other error fails the call; a 1-hour slice still refused
  fails as `core_read_unavailable`. `read()` keeps mapping the bare refusal
  to `core_read_unavailable` (pinned), and `HistorySliceService` is never
  entered (pinned), so `get_history_slices` keeps its 7-day and 12-read
  refusals.
- **Bounds.** At most 24 Core reads per call (every history request,
  refused or not; every statistics command), 92 days of history and
  416 days of statistics. A scan that runs out of reads returns a partial
  answer marked `read_budget`, a lower bound up to `coverage.to`; there is
  no continuation token (D4).
- **No state values out.** States are compared on the server; the reply
  carries only times, durations, counts and the sanitized unit. The unit
  passes the shared sanitizer, and the whole reply once more at its one
  exit; a redaction or truncation there fails the read.
- **Read slots.** The `get_statistics` `ReadSlots` instance, shared (see
  below).
- **Evidence.** The history shapes rest on the synthetic recorder of
  `tests/history_slices_sim.py` (Core 2026.11.3 source semantics), as for
  HAMCP-511; no Core capture of the history request exists. The oversize
  path is tested through the real REST client against a loopback peer.

The `2.4.2-beta.16` recorder statistics read (HAMCP-547) adds one read-only
native tool, `get_statistics`. It adds no permission, add-on option,
client, Supervisor call, upstream route, fallback or write path. It adds
three Core WebSocket read commands, held as literals in
`statistics_read/contracts.py` only.

- **Fixed reads.** `recorder/get_statistics_metadata` (always with a
  non-empty `statistic_ids` list, since an empty list reads every id),
  `recorder/statistics_during_period` (one statistic id per command, never
  `units`) and `recorder/list_statistic_ids` (no `statistic_type`). Each is
  one `command()` on the shared Core WebSocket client under `SINGLE_READ`:
  one attempt, no redirect and a 1 MiB reply bound. The tool requires
  `core.basic_websocket_read` in the HAMCP-164 Core gate. The route
  generation, the observed Core version and the request's Core lease are
  taken once and compared before and after every command; a change fails
  the call as `provider_authority_changed`. There is no delegated read and
  no fallback: the delegated `ha_get_history` is a separate tool and is
  unchanged.
- **No write reachable.** No statistics import, clear, adjust, change-unit,
  update-metadata or validate command exists in the runtime tree; a test
  pins that, and that the reader refuses any command outside the three.
- **Bounds.** 1 to 8 ids, at most 10,000 planned rows per call (a longer
  window is refused as `window_too_large`, stating only the ceiling and its
  own planned rows), at most 2,500 planned rows per command and 9 commands
  per page. An id that returns more rows than its plan fails the call.
- **Strict projection.** A metadata entry must carry exactly the pinned
  Core 2026.11.3 keys with their types; a row must carry exactly `start`,
  `end` and the requested types the id has, with finite or null values.
  A `5minute` or `hour` row must sit on the UTC grid, last one step and lie
  inside its command's window. A day, week, month or year row must last at
  least the shortest local period and is kept only when it overlaps
  `[start, end)`, so a first row may start before `start`. Anything else fails the call as
  `representation_invalid`. An oversize reply frame maps to
  `core_read_failed` with detail `response_too_large`; aiohttp raises the
  same error for a close or another non-text frame, so they share the
  label.
- **Sanitizer.** Names, units, the source, the unit class and inventory
  ids pass the shared sanitizer before they are returned, and the whole
  reply once more at its one exit; a redaction there fails the read. An
  inventory id outside the tool's id grammar, or one the sanitizer
  changed, is counted (`inventory_ids_withheld`), never shown.
- **Paging.** The shared PC-1 cursor: at most 1,000 rows a page, bound to
  the arguments and to the row set, which every page re-reads; a changed
  set refuses the cursor.
- **Read slots.** One `ReadSlots` instance (the history slices'
  constants) is shared by `get_statistics` and the later `get_state_runs`
  and is separate from the history slices' own. In this pool one read runs
  per caller (three more may wait, for at most 10 s) and two run globally;
  with the history slices' two, at most four long-window reads run at once.

The `2.4.2-beta.15` helper settings read (HAMCP-519) adds one read-only
native tool, `get_helper_settings`. It adds no permission, add-on option,
client, Supervisor call, upstream route, fallback or write path. Its reads
are rows in native search's closed fixed table (`search/core_contracts.py`).
In `2.4.2-beta.15` it added no Core command; HAMCP-551 (release 2.12.0) adds
two, `timer/list` and `counter/list` (below).

- **Fixed reads.** `config/entity_registry/list` and the selected
  `input_boolean/list`, `input_number/list`, `input_select/list`,
  `input_text/list`, `input_datetime/list`, `input_button/list`,
  `timer/list` and `counter/list`, sent on native search's Core read session
  under the calling request's Core lease.
  The tool requires `core.basic_websocket_read` and
  `core.non_device_registry_read` in the HAMCP-164 Core gate. There is no
  delegated read and no fallback; with no session factory configured the
  tool refuses as `authority_unavailable`.
- **Allowlist projection.** Each helper returns only its id, entity id,
  name, icon, initial and a closed per-domain settings list; any other
  stored key is ignored. A field of the wrong kind is withheld (`null`) and
  named in `invalid_fields`, and the result is partial (`field_drift`).
  input_select options are capped at 100, with the full count.
- **input_text initial.** Reported as presence and length only; the stored
  text is never returned (release 2.11.0 Lane C GO, 2026-11-27, Josh's
  decision as relayed by the architect). Other domains' initials are
  returned in full.
- **Sanitizer.** Stored ids, names, icons, settings and initials pass the
  shared sanitizer before they are returned. A helper's `helper_key` is
  built from its sanitized id, so ordering, the cursor's set digest and
  omitted ids never carry withheld text. Two ids the sanitizer makes equal
  are both dropped (`duplicate_rows`), never guessed between. Redaction
  counts, and the `redacted_by_policy` and `truncated_text` reasons, cover
  only what the page shows: each returned helper, id included, and the id
  of an oversized helper named in `omitted_ids`. A sanitizer failure fails
  the call.
- **Paging.** The shared PC-1 cursor: at most 200 helpers a page, in
  `helper_key` order, bound to the domains and to the helper set, which
  every page re-reads; a changed set refuses the cursor.
- **Completeness.** A collection that cannot be read is listed in
  `unavailable_domains` and the result is partial; when every selected
  collection is unavailable the call fails. An unreadable entity registry
  leaves every `entity_id_status` `unresolved`. YAML-defined helpers are not
  in the storage collections and are not listed.
- **Timer and counter (HAMCP-551, release 2.12.0).** Josh approved the
  extension in the 2.12.0 decision sheet (item B3, option A: in the default
  selection, 2026-11-28), as relayed by the architect. `timer/list` and `counter/list`
  join the closed table as two more non-attested rows under
  `core.basic_websocket_read`, transport authority only, like the
  `input_*/list` rows; Core 2026.11.3 registers both without `admin_only`.
  The tool's Core requirements are unchanged, and no Core profile, signing,
  registry, catalog or fingerprint changes. Native search never sends them:
  it still reads the six input lists only. A timer returns `duration` (its
  configured length, not the time remaining) and `restore`; a counter
  returns `initial` (its stored reset value, not its current count),
  `minimum`, `maximum`, `step` and `restore`. These fields pass the same
  kind checks and shared sanitizer as the others; a bool is
  never accepted as a counter bound. `schedule` is not read and is refused
  as a domain.

The `2.4.2-beta.17` items add no tool, permission, add-on option, HTTP
client, Supervisor call, upstream route, fallback or Home Assistant write.
One newly reachable deletion is limited to Engineering's own trace store
(HAMCP-389, in the trace watch block above). The history-slices start read
(HAMCP-565) is described in the `get_history_slices` block below.

- **Configuration file bodies (HAMCP-537).** `ha_search` reads automation
  and script bodies from the add-on's read-only configuration mount, under
  the closed provider name `mounted_configuration`. It reads once per
  search, only when automations or scripts are requested, through
  `asyncio.to_thread`, after the Core reads. Every path's realpath must
  stay inside the root; the deny floor applies to the written and the
  resolved path; secrets files are refused by name; opens use `O_NOFOLLOW`
  and are checked against `/proc/self/fd`. `secrets.yaml` is never opened,
  `!secret` and `!env_var` stay name-only, and the environment is never
  read. Bounds cover each file (4 MiB), total bytes (8 MiB), files, nodes
  and items, with a 10 s deadline; each merged mapping is charged to the
  node budget as it is added. Any unexpected exception becomes the closed
  source cause `internal`, and the rows stay name-only. The configuration
  read's rule K screen decides what a body's corpus may show, and
  `known_secrets` widens to the gateway's redaction set. A blueprint item
  whose visibility condition, in a declaration rule K shows as written,
  reads a withheld input value is refused as `blueprint_refused`. A blueprint
  item whose blueprint carries a visibility declaration that rule K does not
  show as written (at a withheld path, or with a secret operand) is refused
  as `blueprint_refused` only when the substituted configuration, or what
  is shown of it, differs between assignments of those declarations
  (HAMCP-584); otherwise it is read. Such a declaration is never evaluated
  as written: each is taken as one fixed truth and every assignment is
  resolved, whatever the declarations are, so neither whether the item is
  read or refused nor the work done (a search-node or deadline failure
  included) depends on whether a declaration holds or on the value of an
  input it reads, and a condition that reads a withheld value is not an
  equality test on it. An input the item substitutes is still shown, or
  redacted by rule K, whatever its value. A withheld declaration that reads
  an input the combined visibility can hide (a visibility declaration of its
  own other than `true`, or a section condition that can hide it) is
  refused, from the blueprint alone; an input with `visible: true` is not
  hideable. At most four withheld declarations are tried; more are refused.
  The audit holds a closed summary with no path, name
  or content. The ha-mcp automation, script and scene sub-calls are no
  longer reachable from `ha_search`, and there is no fallback to them; the
  flow-helper sub-call is unchanged.
- **Closed failure names (HAMCP-570).** Client-facing failures no longer
  carry builtin or third-party exception class names or `exception_type`;
  they carry a closed Engineering class name, `InvalidRequest` or
  `InternalError`, a snake_case category and a closed `reason`. Audit and
  log copies keep the class name. It removes a disclosure; it adds no
  read.
- **Native entity and automation reads (HAMCP-541).** `get_entity` makes one
  extra read-only `GET /config` request for the time zone, and its Core
  requirement adds `core.basic_rest_read`. `get_automation_config` by
  entity_id uses the read-only `automation/config` WebSocket command, then
  the stored automation read it already used. No write path.
- **Automation registry entry and validation issues (HAMCP-680, 2.17).**
  `get_automation_config` returns the automation's whole entity registry
  entry from the `config/entity_registry/get_entries` read it already
  made; entity `options` stay filtered to the `list_entity_registry`
  namespaces and the `unique_id` and `platform` guards stay. It sends one
  new read-only WebSocket command, `repairs/list_issues` (Core: not
  admin-only), once per call, inside the enrichment lease it already holds
  (`core.basic_websocket_read`, the existing `repair_issues` read); a
  refused lease sends nothing and serves nothing leased. Only this
  automation's validation issues are kept. The issue text, including
  Core's validation error in `translation_placeholders`, is the owner's
  own data; it passes the shared sanitizer and the 12,000-character
  enrichment budget like the other enrichment. No write path.
- **Registry and logbook (HAMCP-578, HAMCP-577).** `entity_category` comes
  from the registry rows `list_entity_registry` already reads. Logbook name
  mode reads the same window as before and filters it in Engineering; the
  size caps apply to the whole window before the filter.
- **Audit log rotation (HAMCP-555).** `get_audit_log` reads the one rotated
  file the writer keeps, `audit.jsonl.1`, under the same caller rules as
  the current file. A rotated file that is the same file as the current
  one is read once; rotations that keep racing the read refuse as
  `read_busy`.
- **Inventory projection (HAMCP-307).** Inventory reads keep only the
  needed fields of each row, under caps of 16 MiB per read and 36 MiB per
  dashboard analysis. Audit `bounded()` checks the kept values; duplicate
  keys, nonfinite numbers, lexical depth and element counts are still
  checked on every byte. The 32 MiB capture total is unchanged.
- **Integrity analysis (HAMCP-482).** Scripts and YAML template entities
  come from the shared dependency index the analysis already used, with its
  script and reference-store diagnostics, under new bounds (10,000 script
  references and 1,000 script dynamic references). No options flow is
  opened, and no route changes.
- **Cancellation and capture audit (HAMCP-568, HAMCP-566).** A caller's
  cancellation is reported as a cancellation, and a snapshot stored and
  evicted in one poll is listed once in the capture audit. No new read or
  write.
- **Tests and CI only (HAMCP-567, HAMCP-571, HAMCP-572).** Read-coverage
  citations, committed Core evidence and the publication skip script change
  no runtime. The publication skip carries no publication authority, and
  release transitions on a moved base still refuse.

The other `2.4.2-beta.16` items add no tool, permission, add-on option, HTTP
client, Supervisor call, upstream route, fallback or reachable write path.
The new reads (`get_statistics`, `get_state_runs`), the helper settings
timers and counters (HAMCP-551), trace watches (HAMCP-546) and cursor audit
(HAMCP-528) are described in their own blocks.

- **Dormant helper write path (HAMCP-346 increment 1).** Plans for
  `counter`, `input_button`, `input_datetime`, `input_select`, `input_text`
  and `timer` bind to the runtime-only profile
  `core.storage_collection_helper_configuration_operation`. No signed Core
  registry sequence names that profile, so every such plan is refused with
  `pending_signed_registry_admission` at plan time, before any plan,
  approval or dispatch, with no fallback. The path becomes reachable only
  after the owner signs the profile, which is Josh's own action and not
  part of this release. The signing-readiness lane (HAMCP-552) adds lane
  scripts, CI mappings and tests only: no runtime change, no signing, and
  no registry or journal change. Once admitted, edits use the
  existing governed plan, exact-hash approval, ordered apply and read-back
  verification. Stored start values are disclosed in the plan and
  hash-bound; an unrecognized stored field is named, never its value.
- **Undo binding (HAMCP-563).** The undo plan builder compares its own read
  with the verified `resulting_fingerprint` and refuses
  `CONFIGURATION_CONFLICT` before storing a plan, with nothing dispatched,
  on the general path and the HAMCP-298 restores-only route. It adds a
  refusal only; the new argument is private and not in any public schema.
  The legacy single-automation undo branch passes none.
- **Dashboard ceiling (HAMCP-548).** Raw and resulting configurations up to
  55,000 bytes (was 40,000) reach the existing governed plan, approve and
  apply path; the artifact bound (262,144 bytes) and the read-back bound
  (HAMCP-273) are unchanged. The new measurement refuses only where the plan
  store would have refused, before any artifact or plan exists. Refusal
  details carry counts, sizes and fixed strings only, never configuration
  content.
- **Trace summary (HAMCP-446).** The summary view shows structural fields
  only (step paths and kinds, branch choices, timings, a bounded error text,
  the trigger description, at most 10 bounded variable names per step), read
  after the existing trace sanitizer; never variable values, service data or
  configuration. Its identifiers are the sanitized trace's, never the raw
  argument. List-row trigger text passes the labelled credential screen and
  the strict sanitizer. Summary cursors are signed, per process and bound to
  the run, tool, caller and view; audit records hold `cursor_present`, the
  view name and `include_path` as a boolean. `view="full"` is the 2.11.0
  body byte for byte.
- **History oversize redaction (HAMCP-539).** The oversize `get_history`
  branch now redacts a secret path as the other branches do,
  including in the cursor and the continuation. Until 2.4.2-beta.25 that was
  the configured path; since 2.21.0 it is the generated one. It removes a disclosure; it
  adds no read.
- **Structured audit-log refusals (HAMCP-535).** `get_audit_log` refusals
  return a structured failure instead of raising; the audit record carries
  the closed code and, for the two `validation_failure` refusals, the
  gateway's generic rejected shape, with no argument value and no cursor.
- **Disclosure only (HAMCP-543, HAMCP-444).** Helper settings page reasons
  and the dashboard analysis header (`frontend_commit`,
  `default_rules_applicable`) are computed from data the tools already read.
  A Core outside the reviewed frontend map keeps the default rules off. The
  frontend and Core sources behind the profile were read, never built or
  run.
- **Test-only (HAMCP-562).** The HAMCP-209 check masks change tests only.

The other `2.4.2-beta.15` items add no tool, permission, add-on option, HTTP
client, Supervisor call, upstream route, fallback or write path. Two of them
read Core natively: `get_history_slices` reads each slice with one fixed Core
REST request form (HAMCP-511, below), and native search reads dashboards with the Core
WebSocket commands `lovelace/dashboards/list` and `lovelace/config`
(HAMCP-447, in the native search block above). `get_history_slices` no
longer dispatches the delegated `ha_get_history` tool, which stays a
delegated read, and no limit is raised.

- **Native history read (HAMCP-511).** `get_history_slices` reads each slice
  with one fixed native Core request form (see the HAMCP-131 bullet below). The
  reader sanitizes each state before it is truncated or digested, with the
  same known secrets the gateway used. It no longer dispatches the
  delegated `ha_get_history` tool, which stays a delegated read; the gateway
  `history_reader` and the `history_slice_read` audit event are removed, and
  there is no delegated or direct fallback.
- **Read slots (HAMCP-527, HAMCP-513).** Each history read first holds a
  slot: per caller 1 running and 3 waiting, 2 running globally, a 10 s
  wait, then the shared `READ_BUSY` 409. The slots bound concurrent Core
  load; they grant no authority.
- **Dashboard-write guard (HAMCP-477).** Dashboard plan creation applies one
  dashboard sensitivity rule (`f3_dashboard/sensitivity.py`) to every value
  an operation adds, replaces or removes, including list items an insert or
  remove shifts. A string or number under a key containing token, password,
  passwd, passphrase, secret, authorization, apikey, accesskey, privatekey
  or credential, a key named pin, passcode, otp, totp or x-api-key, an
  alarm-panel `code`, a bearer or basic credential, a query or fragment
  parameter (after `?`, `&`, `#` or `;`, raw or percent-decoded, in any
  case) that names a credential, a URL userinfo password, or a string still
  percent-encoded after three decodings, refuses the plan with
  `dashboard_contains_prohibited_sensitive_data` before any plan, artifact
  or write. The refusal lists at most 16 JSON pointers and never a value.
  The semantic-diff preview redacts exactly these values. The shared
  sanitizer is unchanged and keeps its pre-read and post-read refusals.
  Out of reach: free text with no URL shape, an opaque token with no name,
  a known secret in a different letter case (HAMCP-529, held for 2.13.0)
  and a lock-service `data.code` in a card action. Nothing new is
  persisted.
- **Plan effect data (HAMCP-542).** `code`, `pin`, `passcode`, `password`
  and `access_code` at any depth, and free-form service fields (an alarm or
  lock `code`, a notify `message`), are withheld from plan effect data and
  never shown or stored. Every effect digest and fingerprint is an HMAC:
  withheld values under a per-process random key, made at add-on start and
  never stored or shown; the others under the installation-secret-derived
  key, so digests are not comparable across installations. Residual: an
  `event_data` leaf under a non-credential key, or an unknown field on a
  known service, is digested with the installation key, so a connector
  caller could brute-force a short value (HAMCP-544, held for 2.13.0). At
  the first start, stored helper plans from earlier versions whose effect
  list has entries are removed (mid-apply and mid-recovery plans are
  deferred), recorded in one counts-only `governance_effect_record_upgrade`
  audit record. A quarantine copy that cannot be parsed, or is over the
  16 MiB restoration bound, is never restored.
- **Dashboard size refusals (HAMCP-273, HAMCP-291).** A pre-read over the
  response limit, and a plan whose read-back would not fit, refuse with
  `UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE` before any plan or write. A
  pre-read without a usable size fails closed. The refusal reports sizes
  only. No limit is raised; `config.yaml` is unchanged.
- **Audit log summary (HAMCP-518).** `get_audit_log` `summary=true` is
  read-only and returns counts, bounded event and tool names and timestamps
  only: no record content, parameters or cursor material. Nothing new is
  persisted.
- **Audit log export (HAMCP-615).** `get_audit_log` `export=true` reads the
  whole retained audit log as one export: one export id, pages chained by the
  signed cursor, each page's trailer carrying the sha256 of that page's rows,
  and the last page the record count (`records_total`), the sha256 over every
  page's rows in order (`export_sha256`) and, when nonzero,
  `omitted_oversized_total` and `skipped_undecodable_total`. It is read-only
  and writes no file; the rows are the ordinary rows that still fit with the
  larger export trailer (a row that fits only the smaller ordinary trailer is
  omitted and counted in `omitted_oversized_total`), so redaction and the
  response limit are unchanged. The only state is an
  in-memory running digest and counters (no record content), at most 8 live
  exports, each dropped after 15 minutes idle or on completion; a restart
  changes the cursor key, so an old export cursor is `INVALID_CURSOR`. A
  page is taken once and in order: a repeated, skipped or lost page, an
  expired export or a cursor of the other mode is a `STALE_CURSOR`, never a
  silent restart. `export` with `summary` is refused. A call without `export`
  is unchanged, including its cursor bytes.
- **Disclosure only (HAMCP-514, HAMCP-515, HAMCP-512, HAMCP-495,
  HAMCP-321).** Provider and capability names in a Core-unavailable
  refusal, consistent collision flags, template completeness, lifecycle
  reason names and the condition-stop step are computed from data the tools
  already read.
- **Refusals before dispatch (HAMCP-510, HAMCP-471).** A fixed gateway
  reader without an authorized parent request refuses before any child
  request, dispatch or audit. Strict JSON decoders refuse an overflowing
  exponent such as `1e999` as non-finite.
- **List cursors (HAMCP-425).** Cursors are HMAC-signed with a per-process
  key, live one hour, are bound to the query, and are never echoed in a
  refusal. They are not kept out of audit: `get_helper_settings` and the
  five list tools with a `cursor` argument (`search_entities`,
  `list_automations`, `list_devices`, `list_entity_registry`,
  `list_execution_tasks`) have no audit shape of their own, so the default
  record keeps the raw cursor. It carries no entity identifier and no
  credential, only a list position and keyed digests, and is void after a
  restart; within its hour, an authenticated caller who reads the audit log
  could reuse it. From 2.12.0 (HAMCP-528), every tool with a continuation
  cursor, including `get_statistics`, records `<name>_present` and never the
  value; records written earlier are not migrated. The general class is
  HAMCP-540, held for 2.13.0.

The `2.4.1-beta.30` incident-window slice (HAMCP-131) adds two read-only tools.
Neither adds a permission, add-on option, role, fallback or write path.

- **`get_incident_logs`** issues Supervisor `GET /core/logs` and
  `GET /addons/self/logs` only. Both are registered HAMCP-200 route templates;
  `/core/logs` is newly registered. Role `homeassistant` admits `/core/.+`,
  and the Supervisor `api_bypass` admits `/addons/self/<one segment>`
  (Supervisor 2026.09.1, `api/middleware/security.py`).
  `/supervisor/logs`, `/host/logs` and `/addons/<slug>/logs` need role
  `manager`. They are reported unavailable with zero requests and are never
  attempted. The `/.+/info` pattern quirk that would expose host journal
  entries tagged `info` is deliberately not used. Caller slugs pass the
  shared `path_segment` guard and a slug pattern before any request, session
  or credential exists. Requests carry the Supervisor token only to the fixed
  Supervisor host. Per-call request, byte and deadline ceilings bound the
  download.
- **`get_history_slices`** reads each slice with one fixed native Home
  Assistant Core request form, `GET /api/history/period/<start>` with one validated
  `filter_entity_id`, an absolute UTC `end_time`, `minimal_response`,
  `no_attributes` and `significant_changes_only=1` (HAMCP-511, Core
  2026.11.3). Engineering builds every argument through `rest_path`; the
  request is one attempt (`SINGLE_READ`: no retry, no redirect, 1 MiB body
  bound) under the tool's own `core.basic_rest_read` lease, which is checked
  before and after each request. The reader sanitizes every state before it
  is truncated or digested, with the same known-secret set the gateway used.
  Each call first holds a read slot (per caller 1 running and 3 waiting, 2
  running globally, 10 s wait, then the shared `READ_BUSY` 409; HAMCP-527,
  HAMCP-513). Until slice 0 has been checked, each page also reads
  `[start, start + 1 µs)` in the same form for the state at the window start and, when the two
  disagree, reads slice 0 once more; a second disagreement fails closed with
  no start state (HAMCP-565). It no longer dispatches the delegated `ha_get_history` tool,
  which stays a delegated read; the gateway `history_reader` and the
  `history_slice_read` audit event are removed, and there is no delegated or
  direct fallback.

Journal text and recorder states are untrusted. Each service merges, filters
and limits raw values, then assembles its complete envelope: entries or
states, coverage, omissions, limitations and cursor. Its single `_finish`
exit then runs the shared sanitizers once. For logs this is
`sanitize_log_lines`, then the strict `sanitize_untrusted_data` with the
access secret and Home Assistant token as known secrets and a shared reference
registry. A redaction makes the result partial. `SANITIZER_SITES` and AST
tests pin these as the only call sites. Since HAMCP-511 the history reader
also sanitizes each state before it is truncated or digested
(`NativeHistoryReader._sanitize`, with the same known secrets
`settings.ha_token` and `settings.access_secret`), and `_finish` still
sanitizes the envelope; both history sites are pinned in `SANITIZER_SITES`
as analysis (`tests/test_hamcp191_shared_sanitizer.py`). A planted-secret sweep checks every
output field. Cursors are HMAC-signed with a per-process key and a 1-hour
TTL. The query fingerprint is keyed, so a text filter is not revealed. See
[HAMCP_131_INCIDENT_LOGS.md](HAMCP_131_INCIDENT_LOGS.md). Stable v1.1.2 is
unchanged.

The `2.4.1-beta.27` definition visibility slice (HAMCP-132) adds two read-only
tools. Neither adds a permission, add-on option, HTTP client, Supervisor call,
route template, fallback or write path.

- **`get_recorder_settings`** issues Core WebSocket `recorder/info`. For up to
  50 entities it issues `recorder/entity_options/get`, which is admin-only but
  read-only. Each runs in its own pipelined batch. It also uses the admitted
  ha-mcp YAML reader through a new gateway `yaml_config_reader` route:
  - Engineering builds the only argument, one of three fixed
    `configuration.yaml` paths;
  - the reader's L1–L4 projection, Core gate and response seal apply
    unchanged;
  - the route's authority is rechecked before and after every read, through
    the same `_bounded_route_current` check as the HAMCP-212 script reader.

  The shared sanitizer redacts URL userinfo only for `http(s)` and has no
  `db_url` rule. So the recorder projection is a positive allowlist of the
  keys recognized from Core's recorder schema:
  - `db_url` is reduced to `value_withheld` and a default-location flag;
  - a `!secret` or `!env_var` reference is withheld with its name;
  - unrecognized keys are counted, never copied.

  Tests plant database URLs under several schemes and credential needles, and
  check that none appears in the serialized output.
- **`get_unregistered_entities`** issues:
  - REST `GET /api/states`;
  - WebSocket `config/entity_registry/list` and `entity/source`;
  - batched `search/related` with `item_type: entity`.

  None of these is admin-only.

The pipelined batch allowlist gains exactly two shapes, each with an exact
key set and a strict entity-ID pattern. AST tests pin the new modules to these
reads. Arguments are validated before SDK coercion. The audit carries counts
and source outcomes, never entity IDs. Both tools are mapped in the HAMCP-164
Core gate.

Each tool assembles its complete response before sanitizing. This covers the
report, omissions, warnings, limitations and every entity ID, platform, config
entry and filter item. The tool then runs the strict shared sanitizer once on
that final envelope. The access secret and the Home Assistant token are
passed as known secrets. Nothing is appended afterwards, and any redaction
makes the report partial. An earlier head appended entity-bearing omissions
after sanitization (review finding H1 on `de1433f`). Tests now plant a known
secret in every identifier-bearing field, through the authenticated gateway,
and check that the serialized response never contains it. See the
[implementation notes](HAMCP_132_SLICE1_IMPLEMENTATION_NOTES.md). Stable
v1.1.2 is unchanged.

The `2.4.1-beta.24` backup inventory (HAMCP-130) adds the read-only
`get_backup_inventory` tool. It makes exactly two fixed Core WebSocket reads,
`backup/config/info` and `backup/info`, through Engineering's existing
Supervisor-proxy admin authority. It adds no permission, add-on option, HTTP
client, Supervisor call, delegated ha-mcp call, fallback or write path; static
and runtime tests pin the two commands. `backup/config/info` returns the backup
encryption key in plaintext. The key is never projected: the report carries
only an `encryption_configured` flag, and the key seeds that one response's
shared strict sanitizer (HAMCP-191) as a known secret, so user text that
contains it, in any letter case, is withheld. When the key cannot be
positively read (a failed config read, or a missing or malformed key field),
the tool fails closed: every name and error text is withheld, free-form
identifiers are replaced by per-response aliases, only structured facts are
shown and the report is partial with `encryption_key_unknown`. Backup names,
error text and identifiers pass through the same sanitizer, and any redaction
makes the report partial. The tool is
mapped to `core.basic_websocket_read` in the HAMCP-164 Core gate. See the
[design](HAMCP_130_BACKUP_INVENTORY_DESIGN.md). Stable v1.1.2 is unchanged.

Accepted residual (HAMCP-130 H2, Josh's decision): when the key is known, the
sanitizer matches it literally (and in any letter case). A copy of the key
that has been transformed, for example URL-encoded, base64-encoded or split
across several backup or add-on names, is not recognized and can appear in
output. Exploiting this requires a Home Assistant administrator to embed such
an encoded copy in backup names deliberately, and administrators can already
view the key in Home Assistant. The tool never outputs the key field itself,
withholds every literal occurrence of the key, and fails closed by withholding
all free text when the key is not positively known.

The `2.4.1-beta.22` dependency-security release (HAMCP-211) advances
`aiohttp` to 3.14.4 for GHSA-2g87-pp6c-29x5, CVE-2026-111063 and
CVE-2026-111064, and `yarl` to 1.25.1, the floor 3.14.4 requires. Engineering
uses only the aiohttp client; its MCP and Ingress servers run on uvicorn and
Starlette, so the server-timeout advisory does not apply. Its client
transports refuse redirects, disable automatic decompression and bound bytes,
frames and time. Inherited behaviour changes are listed in the
release notes (`V2_4_1_BETA22_RELEASE_NOTES.md`, deleted by HAMCP-437) and pinned by
`tests/test_hamcp211_aiohttp_3144_contract.py`. Stable v1.1.2 still pins
`aiohttp==3.9.5` and is unchanged.

The `2.4.1-beta.26` dependency-security release (HAMCP-217) advances
`certifi` to 2026.10.19 for GHSA-6q48-6c7w-9gw2. The new bundle drops the
`emSign ECC Root CA - G3` root, whose intermediates have compromised keys.
Engineering's httpx-based MCP clients verify against `certifi.where()`: the
SDK default client and the dashboard-analysis delegate. Its aiohttp clients use
the interpreter default store. The signed registries are additionally
signature-verified. `tests/test_hamcp217_certifi_20261019_contract.py` pins
exact bundle trust and refusal of roots outside it. The base image's CA store
is unchanged.

Published 2.2.2 retains the Host/Origin configuration risk tracked in issue #62.
Engineering 2.2.3 adds an Engineering-owned policy before all MCP gateway paths.
Its strict loopback-authority defaults and exact configured
aliases/origins supplement secret-path authentication; they do not replace it.
The all-interface bind and independently authenticated approval ingress remain
separate. The MCP listener disables implicit Uvicorn proxy-header rewriting.
See [INBOUND_SECURITY.md](INBOUND_SECURITY.md) for parsing, bounds, migration,
safe diagnostics and required exact-image/deployed-path validation. The inner
SDK policy remains intentionally unused because it cannot cover earlier gateway
work. Source tests do not establish a new release, installed enforcement or
end-to-end rejection of headers discarded upstream. Do not mark the advisory or
issue fully resolved from these tests alone.

The scanner is point-in-time public-advisory evidence, not a proof that
dependencies are defect-free. The repository retains exact top-level pins but
does not yet commit a transitive lock with hashes; CI and image builds resolve
the transitive graph from those pins. This assurance applies only to the HA MCP
Engineering dependency set. Stable v1.1.2 is operationally retired historical
source, is not covered by the Engineering audit, and is not a supported
rollback target.

## Native dashboard save (HAMCP-641)

- **New write path.** Core's `lovelace/config/save` carrying exactly `type`,
  `url_path` and a `config` dict, for one existing storage dashboard, under the
  runtime capability profile `core.dashboard_configuration_operation`. It
  replaces the delegated `ha_config_set_dashboard` setter; there is no
  fallback to any other write route and no retry of a failed or unknown send.
- **Reachability.** The only sender is `CoreDashboardSaver`, constructed by the
  application and called from one place, the governed dashboard gateway write,
  which only the F3 dashboard adapter calls for an externally approved plan.
  The gateway sends only when Core currently admits both dashboard profiles
  and the Core dispatch authority is installed and current, checked before and
  again after its own re-read of the dashboard. The metadata profile still
  lists `lovelace/config/save` as never-sent, and no other profile can send it.
- **Admission.** By verified capability checks (ADR-025), with no Core
  version pin. The profile is never excluded from them and is never
  auto-applied outside a plan.
- **Target and guards.** The default dashboard, YAML dashboards and
  `lovelace/config/delete` are not reachable. Both secret guards (key/shape and
  known-value) run on the raw pre-read configuration; the 55,000-byte limit and
  the 65,536-byte reconciliation fingerprint input bound fail closed.
- **Verification.** Core takes no expected hash and replies `None`, so a save
  is unverified until the exact read-back of the raw configuration matches.
  Rollback is unavailable.
- **Pre-change plans.** A dashboard plan made through the ha-mcp setter is
  refused by name (`dashboard_plan_predates_native_save`) at approval and
  apply, before any read or send.

## Core authority retirement audit (HAMCP-798)

The 2.19.0 slice adds no permission, role, route, provider, fallback, write
path, input, tool, Core command or subscription. It makes a Core authority
retirement diagnosable.

- **Additive audit event.** Every retirement (the connection, publication and
  material paths) writes one `core_authority_retired` audit record (model
  `ha-core-authority-retirement-audit-v1`, `result_status` `withheld`). Its
  `analysis_summary` holds exactly `model`, the existing closed `reason`,
  `close_cause`, `generation`, `admitted`, `recovery_state` and an ISO `at`.
  There is no `detail` and no free text. The record is written after the
  runtime lock is released; a sink failure is counted in
  `audit_write_failures` and never raised. Reconciles that retire nothing
  write no record. Readers that match the two existing event names ignore it.
- **Closed close cause.** `close_cause` is one of `server_closed`,
  `transport_error`, `heartbeat_timeout`, `auth_failed` and `other`. The
  lifecycle watcher maps how its one `receive()` ended; the runtime
  re-validates every value and maps anything else to `other`. No exception
  text reaches the log, the audit record or health.
- **Reachability, disclosed.** The watcher sets no client heartbeat, so
  `heartbeat_timeout` does not occur today; a peer heartbeat close ("No PONG")
  arrives as `transport_error` (close code 1006) or `server_closed`. Adding a
  heartbeat would be a new retirement trigger and is out of scope.
  `auth_failed` comes from an observation `authentication_failed`, a probe
  that failed with `core_probe_authentication_failed`, or a watcher handshake
  `auth_invalid` reply.
- **Probe failures.** When an observation is unavailable because the probe
  raised, the cause comes from the closed probe detail:
  `core_probe_authentication_failed` gives `auth_failed`;
  `core_probe_connection_failed`, `core_probe_timeout` and
  `core_probe_websocket_reconnect_exhausted` give `transport_error`; every
  other detail (a client error, an HTTP failure, an auth protocol error, a
  malformed response or an unclassified failure) gives `other`.
- **A watcher that never attaches.** It retires a generation only when one is
  published and no version move retired it first. With the release registry
  disabled, a version move retires only admitted authority, so a published
  but unadmitted generation is retired at the attach attempt, with reason
  `core_lifecycle_monitor_unavailable`, `admitted` false and the watcher's own
  cause (`auth_failed`, `server_closed`, `transport_error` or `other`). An
  attach timeout names no cause and gives `other`. With admitted authority,
  the version move has already retired it, with `other`.
- **Health.** `home_assistant_core_authority.recovery` gains
  `last_retirement_close_cause` and `last_retirement_at`, in full and compact
  health. Both are carried across `configure()` like `retired_at`.

## Native add-on inventory and the Supervisor manager role (HAMCP-860)

Since 2.21.0 Engineering lists add-ons and reads their CPU and memory use from
Supervisor itself, through the tool `ha_get_app`. The delegated ha-mcp read
behind that name is retired and there is no fallback to it.

- **Permission change, owner-approved (D50, D173b).** `hassio_role` in
  `hass_mcp_engineering_beta/config.yaml` goes from `homeassistant` to
  `manager`. Supervisor offers no smaller role for the add-on list, add-on
  statistics or add-on actions, and a role cannot be limited by path
  (Supervisor 2026.12.0, `supervisor/api/middleware/security.py`).
- **What the role permits, disclosed.** It is much wider than what Engineering
  uses. Supervisor would let this token install and remove add-ons, delete
  backups, and call host, operating system, network and Supervisor routes. If
  the Engineering process were taken over, Supervisor would not stop those
  calls. The limits below are in Engineering's own code only.
- **Limits in the code.** The add-on client sends only the 12 entries of a
  closed route table (`providers/supervisor_addons.py`, `ROUTES`). No function
  takes a path, a method or a host from a caller; a slug is checked before it
  enters a template; one send boundary compares each request with the table.
  Tests hold the table to a literal list, and a source scan fails when another
  module uses the Supervisor address or token.
- **What `ha_get_app` reaches.** Two of the 12 routes: `GET /addons` once per
  call, and `GET /addons/<slug>/stats` on request for at most 32 started add-ons
  of the returned page, at most 4 at once.
- **What an add-on restart reaches.** Planning only reads: `GET /addons/self/info`
  and `GET /addons/<slug>/info`. An approved plan that is applied sends one
  `POST /addons/<slug>/restart`, or `POST /addons/self/restart` for Engineering
  itself, once and never again. There is no fallback to ha-mcp.
- **What stays unreachable.** No new plan can start, stop or update an add-on or
  change its options: `ADDON_ACTIONS_BEYOND_RESTART_OFFERED` is `False`, and
  `create_addon_restart_plan` refuses `action` and every other argument it does
  not offer before it makes a plan. That switch does not decide the restarts.
  No released version could make such a plan, so none is stored.
- **Add-on options are not served.** `include_options` is not in the schema. It
  is refused as `invalid_request` before any request, like any other unknown
  argument. The options reader stays in source without a caller, and refuses
  Engineering itself and the withheld add-ons on its own. An ha-mcp add-on whose
  name does not contain ha_mcp is no longer recognized. Its log and its settings
  can then be read, and a change of its settings can be planned, like for any
  other add-on. A custom ha-mcp path in them is not hidden.
- **Untrusted text.** Every field Supervisor returns is dropped unless it is on
  the allowlist, and what is left passes the sanitizer with Engineering's known
  secrets and the request's registry names. A redaction makes the read partial.
- **Failures.** A refusal by Supervisor (HTTP 403) is `permission_failure`,
  never an empty list. Failure replies carry closed codes and no Supervisor
  text. The audit record holds the validated arguments, or only the names of
  known argument fields when the call was refused.
- **Two holders for a time.** ha-mcp keeps its own `manager` role until it is
  uninstalled, so until then two add-ons hold it.
