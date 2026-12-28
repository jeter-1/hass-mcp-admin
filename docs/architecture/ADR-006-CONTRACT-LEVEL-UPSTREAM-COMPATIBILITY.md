# ADR-006: Contract-level upstream compatibility admission

> **Ended with 2.21.0** (2026-12-27, HAMCP-652). No ha-mcp release is admitted any more; the policy
> and the exact release pins are deleted.
> See [No tool is delegated to ha-mcp](../SECURITY.md#no-tool-is-delegated-to-ha-mcp-hamcp-897). The text below is the record of its time.

Status: accepted for Dev15; amended for 2.0.1-rc1-dev2, 2.2.0-beta.21,
and 2.2.0-beta.23

## Supersession

This decision supersedes only the shared all-or-nothing admission rules in:

- [ADR-003](ADR-003-REVIEWED-ARGUMENT-CONSTRAINED-DASHBOARD-READS.md);
- [ADR-004](ADR-004-SIGNED-UPSTREAM-CONTRACT-ADMISSION.md); and
- [ADR-005](ADR-005-READONLY-UPSTREAM-GATEWAY.md).

Those records remain the history of the releases that implemented them. Their
fixed tool names, argument constraints, classification boundaries, response
validation, explicit reviewed release authority, no-fallback rule, and
prohibition on generic writes remain in force.

## Context

The first read gateway used `ha-mcp` 7.14.1 as one global decision for both
release authority and all 26 reviewed reads. The dashboard provider separately
required a version-specific release attestation. The application then reused
dashboard admission as a prerequisite for the generic read gateway.

That design failed closed, but it made unrelated tool compatibility decisions
all-or-nothing and dependent on one dashboard tool. One changed or missing read
could remove all 26 reads, one dashboard mismatch could remove every generic
read, and stable catalog differences used the same rapid retry loop intended
to recover from upstream boot order.

The committed 7.14.1 review remains valuable. It defines the stock inventory,
the 26 approved automatic-read contracts, the blocked classifications, and the
baseline evidence against which later observations are explained. Dev2 adds a
separate exact 7.14.2 entry after a complete pinned-image comparison. The
correction is to evaluate each reviewed tool independently after exact
version-scoped authority succeeds, not to let a live server authorize an
unreviewed release by self-advertising an identical contract.

## Decision

Engineering first establishes explicit reviewed release-entry authority,
then admits upstream capability at the smallest independently reviewed tool
contract boundary.

### Identity and protocol

Server identity, supported MCP protocol, and exact reviewed release-entry
authority remain global prerequisites. The compiled generic-read registry
currently authorizes exact `ha-mcp` 7.14.1, 7.14.2, 8.0.0, and reviewed
immutable-OCI 8.1.0 and 8.1.1 entries. A different server name,
malformed discovery response, unsupported protocol, unreviewed patch/minor/
major/prerelease/downgrade, or transport failure cannot be repaired by a
matching self-advertised tool name or schema.

The observed upstream version is bounded evidence. `version_status` reports it
relative to the compiled registry as:

- `reviewed_exact` when it selects an exact reviewed entry;
- `rejected_unreviewed` when a bounded but unauthorized version is observed;
- `rejected_identity` or `rejected_protocol` for those respective global
  prerequisite failures; or
- `not_observed` before a valid catalog identity is available.

A changed version is not by itself proof of incompatibility, but neither is it
authority. Engineering fails closed until that exact release is represented by
a human-reviewed, source-controlled entry. Candidate capture and comparison
data cannot authorize itself. The same Engineering image can switch between
compiled entries after fresh reconciliation; this is not automatic tracking of
upstream latest and is separate from dashboard-only signed attestations.

[`ADR-007`](ADR-007-COMPATIBILITY-FAMILY-ADMISSION.md) adds a review-time fast
path for generating an exact entry when an exact patch release has only
reviewed nonsemantic drift. It does not change this exact-entry runtime
prerequisite or the per-tool admission boundary below.

> Annotation (2.15.0): ADR-007's family admission is superseded by
> [ADR-025](ADR-025-CAPABILITY-BASED-CORE-COMPATIBILITY.md) for Core; ha-mcp
> stays exact in 2.15 and is removed in 2.16. The paragraph above is unchanged
> history.

Health retains the bounded observation separately in
`observed_upstream_server_name`, `observed_upstream_server_version`,
`observed_protocol_version`, and `observed_identity_status`. The status is
`accepted` only when the name, exact reviewed release entry, and protocol pass
their global checks; rejected or unparseable observations are sanitized and
cannot become compatibility authority.

### Generic automatic reads

Each release's reviewed `automatic_read` entries are evaluated independently
(26 for 7.14.x, 24 for 8.0.0/8.1.0, and 25 for 8.1.1 after the separately
approved `ha_search` live-canary promotion).
Admission requires the exact upstream tool name and the complete
dispatch-relevant contract owned by Engineering, including:

- the complete canonical input-schema fingerprint;
- the exact domain-separated fingerprint of the complete bounded runtime
  description;
- the exact domain-separated fingerprint of the runtime safety-annotation
  presence/value projection;
- output-schema presence and, when present, its complete canonical
  fingerprint; and
- any other bounded top-level semantic metadata included by the reviewed
  contract projection.

Descriptions remain untrusted and are never published as remote model-facing
instructions. For each automatic read, the binary policy stores a
domain-separated SHA-256 fingerprint captured from the pinned image's real
`tools/list` only after the exact 78-tool stock-catalog fingerprint matched.
Generic admission accepts only a nonempty runtime description of at most 8,192
strict UTF-8 bytes whose complete decoded string produces that exact
fingerprint. It performs no case folding, Unicode normalization, whitespace or
line-ending normalization, trimming, paragraph extraction, or token
projection. A change anywhere in the full runtime description therefore
quarantines only that tool. Titles, display grouping, and other explicitly
excluded presentation data cannot authorize a tool. Engineering continues to
publish its own bounded reviewed descriptions and annotations after admission;
the remote description remains admission evidence only.

The annotation projection likewise preserves whether every optional MCP safety
hint is absent or explicitly Boolean. It rejects unknown fields, non-Boolean
hints, malformed titles, a missing or false `readOnlyHint`, and a true
`destructiveHint`. Presence or value drift quarantines only that tool.
Engineering's published annotations remain a separate, stricter binary-owned
policy and are not used as a substitute for the reviewed upstream wire shape.

The pinned releases declare the reviewed generic object output schema for
their automatic reads. Its canonical fingerprint is stored for every read and must match at
discovery and immediately before dispatch. This generic schema is evidence of
wire compatibility only; the binary-owned behavior adapter defines what
Engineering consumes and how partial, bounded, sanitized output is reported.

The result for each reviewed read is one of:

- **admitted**: the exact contract is dynamically registered;
- **quarantined**: the name is present but its schema, safety annotations, or
  semantic contract differs;
- **missing**: the reviewed tool is not advertised.

A quarantined or missing read has no route. If a previously admitted read
becomes missing or incompatible after a successful catalog evaluation, its
dynamic registration and capability entry are removed atomically. Other exact
matches remain available.

Before each dispatch, the transport obtains `tools/list` in the same MCP
session that would issue `tools/call`. Engineering rechecks global identity,
exact release-entry authority, and protocol, requires the selected target
exactly once, and compares that target with the complete contract bound to the
current registration generation. Missing, duplicate, changed-target, or
unreviewed-version evidence stops before `tools/call`; matching
self-advertised contracts cannot authorize the observed release.

Each call acquires an immutable current-generation route snapshot under a
short lease. It does not hold a global registry lock while performing network
I/O. A route retired before its pre-dispatch check fails without `tools/call`;
unrelated reads and reconciliation can proceed concurrently. A call already
committed after successful pre-dispatch validation may finish, but its result
cannot republish or revive a retired generation.

### New, mixed, action, and write tools

An unlisted tool is unavailable regardless of its advertised name,
annotations, or apparent read-only behavior. A reviewed entry classified as
mixed, persistent write, physical or high-risk action, prohibited, or
unsupported remains unavailable through the generic provider.

New or newly visible tools do not reduce the availability of exact reviewed
matches. They are reported as bounded observed differences, not inferred into
the policy. A signed record, catalog count, version match, or annotation cannot
promote them.

Malformed or duplicate descriptors for names outside the reviewed policy are
also isolated. They are never exposed and are represented only as bounded,
redacted unreviewed anomalies during reconciliation. Because call-time
validation is target-local, such unrelated entries do not block dispatch to a
selected reviewed target whose exact contract is present once. A malformed or
duplicate descriptor for the selected reviewed target does block that target.

The whole-catalog fingerprint is best-effort diagnostic evidence. If
unreviewed data cannot be canonically fingerprinted, the field becomes
unknown; independently verified reviewed-tool decisions remain authoritative.

There is no arbitrary name forwarding, direct Home Assistant fallback,
alternate provider fallback, service execution, or generic write dispatch.

### Held-read canary boundary

> **Superseded (HAMCP-690, D77, 2.17).** The `run_held_read_canary` tool and
> its held dispatch path are retired. A `held_for_canary` policy entry is now
> absent from the dynamic catalog and has no Engineering dispatch path; it
> neither admits nor runs. The text below records the earlier design.

`held_for_canary` is neither automatic admission nor permanent prohibition. A
held read remains absent from the dynamic delegated catalog, but the static
Engineering-native `run_held_read_canary` tool can produce the live evidence
needed for a later architecture decision. The request names one held upstream
tool and the expected compatibility-entry ID. Engineering requires that ID to
equal the currently selected exact entry, validates arguments against the
reviewed observed schema, and rechecks exact identity plus the full target
descriptor in the same session before dispatch.

The canary is an unapproved read-only operator diagnostic. Running it conveys
no approval, creates no approval state, and authorizes neither admission nor
promotion.

This exception is classification-specific, not generic forwarding. Automatic
reads, every non-held classification, unreviewed names, missing or duplicate
targets, contract drift, non-exact admission, and entry movement fail before
dispatch. There is no fallback. Results are treated as untrusted, sanitized,
bounded, checked against a declared output schema where present, and reported
with completeness and truncation evidence. Audit retains bounded route,
identity, dispatch, outcome, and failure fields rather than arguments or result
content.

Static review, held classification, live execution, a human promotion decision,
and a later source-policy promotion are separate stages. The canary writes none
of them. It never registers the held tool, changes its classification, edits the
compatibility registry, or creates governance or execution state, and every
result declares `promotion_performed: false`.

### Dashboard independence

The dashboard provider and generic read gateway evaluate the same upstream
catalog independently:

- a generic-read mismatch cannot disable dashboard inventory or exact
  dashboard configuration evidence when the compiled dashboard contract
  matches;
- a missing or incompatible dashboard tool cannot disable an exact generic
  read; and
- `ha_config_get_dashboard` remains excluded from generic admission because it
  is a mixed-operation upstream tool.

The dashboard provider still constructs only the two fixed non-screenshot
argument shapes and enforces its response and dual-hash contracts. It first
requires an exact-version built-in or verified signed attestation, then
evaluates the compiled family. A missing exact attestation, revoked entry, or
contract mismatch blocks that exact release; the provider must not fall back
to an older release contract or to an unattested compatible variant. An
expired cached remote entry is retained as deny-only exact-release evidence
until a valid higher-sequence registry supersedes it; it can never authorize
compatibility.

The two Engineering dashboard wrappers remain part of the static catalog.
Their registration is not a claim that the independently evaluated provider is
currently available.

### Compatibility state

The generic gateway reports one bounded aggregate compatibility state:

- `exact`: all reviewed automatic-read contracts are admitted at the reviewed
  evidence version;
- `partial`: at least one reviewed read is admitted and at least one is missing
  or quarantined;
- `incompatible`: a stable catalog was evaluated but no reviewed automatic
  read can be admitted;
- `reconciling`: a bounded catalog reconciliation is in progress; or
- `unavailable`: the provider is unconfigured, global identity/protocol
  or release-entry validation failed, or a catalog cannot currently be
  obtained.

Unreviewed additions and known blocked tools are counted separately. They do
not change `exact` to `partial` when all automatic reads reviewed for the exact
selected release still match.

Health and capability output distinguish at least:

- reviewed and observed versions plus `version_status`;
- `observed_upstream_server_name`, `observed_upstream_server_version`,
  `observed_protocol_version`, and `observed_identity_status`;
- reviewed, exact-matched, exposed, missing, quarantined, and unreviewed
  counts;
- `schema_mismatch_count`, `description_semantics_mismatch_count`,
  `annotation_mismatch_count`, `output_contract_mismatch_count`, and
  `runtime_contract_mismatch_count`;
- bounded quarantine entries containing only tool identity, a stable reason,
  and expected/observed contract fingerprints;
- generic compatibility from dashboard compatibility;
- fast transport `retry_count`, `next_retry_delay_seconds`, and
  `reconciliation_status` separately from
  `compatibility_reprobe_interval_seconds`,
  `last_compatibility_reprobe_at`, `next_compatibility_reprobe_at`, and
  `compatibility_reprobe_status`; and
- zero write and fallback authority.

Each generic delegated-call audit record includes only the bounded,
same-session upstream version evidence and accepted/rejected identity status,
in addition to the reviewed route and argument field names. It never includes
the raw catalog, remote description, schema, endpoint, or credentials.

The accounting for the reviewed automatic-read set is:

```text
exact matched + missing + quarantined = reviewed automatic reads
```

Health never includes raw schemas, remote descriptions, registry bodies,
signatures, endpoint material, credentials, or raw exceptions.

### Recovery and reprobe cadence

Liveness and initial catalog readiness are separate. The bounded `/ready`
response contains only `ready`, `initial_reconciliation_required`,
`initial_reconciliation_complete`, `initial_reconciliation_deadline_elapsed`,
`accepting_mcp_requests`, and `status=ready|initial_reconciliation_pending`.
When upstream is configured, authenticated MCP traffic returns HTTP 503 until
`reconcile_until_initialized` returns the first stable or terminal
reconciliation result, or until 20 seconds after the MCP listener starts,
whichever is first. This prevents a schema-caching client from accepting the
transient static catalog during normal upstream startup. An unconfigured
gateway does not require initial reconciliation and is ready for its truthful
static catalog.

HAMCP-350 bounds that startup wait. The 20-second limit
(`INITIAL_RECONCILIATION_READINESS_DEADLINE_SECONDS`) is measured from the
MCP listener's startup completion, so the fast-lane retries at 1, 2, 4 and 8
seconds (about 15 seconds in total) finish inside it. When the limit passes
first:

- authenticated MCP traffic is accepted: `initialize`, `tools/list` and the
  Engineering-native tools work, and `accepting_mcp_requests` becomes true;
- `/ready` stays HTTP 503 with `status=initial_reconciliation_pending` until
  the first reconcile returns, so a readiness probe still sees the catalog as
  incomplete;
- the first reconcile keeps retrying unchanged; delegated tools stay
  unregistered until admitted, so a delegated call is refused as an unknown
  tool and sends no upstream request;
- `server_info` and `get_server_health` report `delegated_tools` with
  `admitted=false` and a fixed notice that a new MCP client session is needed
  to load the delegated tools after ha-mcp is admitted.

A client that lists tools during that interval caches the static catalog. The
notice is the remedy; Engineering does not claim `tools/list_changed`
delivery. The secret-path 404, rate limit and F3 request-readiness 503 are
unchanged and still apply before the limit passes, after it passes, and after
reconciliation. Each startup phase (store load, Core boot, F3 recovery,
listener start, first reconcile) logs one `startup_phase_timing` event.

Two supervised cadences serve different failure classes:

1. **Fast transport startup recovery** handles upstream boot order and transient
   connection availability using bounded exponential delays. A transient
   endpoint/session-not-ready classification receives at most the 600-second
   full-host-reboot grace before falling to the slow cadence. It re-establishes
   discovery after the fixed endpoint becomes reachable.
2. **Slow compatibility reprobe** handles a successfully observed but stable
   missing or incompatible contract. It avoids a continuous 1-to-30-second
   probe loop for a condition that normally requires an upstream or policy
   change.

Dev15 adds bounded paginated `tools/list` work before every `tools/call`.
Delegated calls use immutable route snapshots and short lease acquisition;
they do not hold a global dispatch or reconciliation lock across network I/O.
Candidate acceptance must re-characterize `ha_search` latency and concurrent
delegated-read throughput.

Background discovery and delegated calls may overlap. Engineering fingerprints
only the admission-relevant identity, protocol, version evidence, and sorted
reviewed-read outcomes from the newer same-session observation. An equal token
may prove that the discovery is safe to publish; a different or unknown token
keeps the discovery stale. This concurrency token is never admission authority
and excludes unreviewed descriptor content and whole-catalog diagnostics.
The first stale mismatch may request one immediate retry. Further mismatch is
coalesced into the normal slow cadence until a stable discovery publishes and
resets the bound.

The fast lane retains bounded retry count, next delay, and reconciliation
status. The slow lane reports its fixed interval, last and next timestamps, and
status separately. A safely admitted partial subset remains registered while
waiting for or performing a compatibility reprobe. A successfully evaluated
catalog replaces the prior dynamic subset atomically.

Neither lane retries an upstream tool call semantically. A delegated operation
performs one bounded dispatch and returns its classified result.

## Capability accounting

Dev14 established 41 static Engineering tools: 25 canonical and 16
Engineering-native. The reviewed generic set contains 26 reads.

- All exact reviewed reads: 41 static + 26 delegated = 67 registered tools.
- One missing or quarantined read: 41 static + 25 delegated = 66.
- New or newly visible blocked tools: the registered count does not increase.

After initial reconciliation, clients that cache `tools/list` must re-list or
reconnect after a later dynamic subset change. The same applies to a client
that listed tools after the 20-second startup limit and before the first
reconcile admitted the delegated reads. This decision does not claim
`tools/list_changed` notification delivery.

## Acceptance examples

Deterministic validation covers:

1. exact 7.14.1 and 7.14.2 release-entry admission, each retaining all 26
   generic reads;
2. one schema, annotation, or semantic change quarantining only its tool;
3. new reads and writes remaining unavailable without harming exact matches;
4. a missing reviewed read being removed while the other reads remain;
5. generic and dashboard admission succeeding or failing independently;
6. an unreviewed patch, unknown major, or downgrade with self-advertised exact
   contracts failing closed;
7. truthful bounded incompatibility and version state;
8. same-session selected-target revalidation before `tools/call`, with
   missing, duplicate, and changed targets retired independently;
9. call-time unreviewed version movement stopping before dispatch and
   entering the blocked state without a fast-reprobe trigger, then being
   reconsidered on the slow periodic cadence;
10. unrelated malformed or duplicate unreviewed descriptors remaining blocked
    without preventing an exact reviewed target call; and
11. separate fast transport recovery and slow compatibility reprobe cadence;
    and
12. a slow delegated read blocks neither another read nor reconciliation, and
    a completed in-flight call cannot revive a retired route; and
13. atomic 7.14.1-to-7.14.2 switching and rollback, with unknown versions,
    new tools, removed tools, and changed reads remaining fail closed.

The pinned 7.14.1 exact-image gate remains an immutable regression for its
reviewed source/image and full stock catalog. The digest-pinned 7.14.2 matrix
entry proves its separate compiled authority. A later release still requires
complete capture, comparison, and human-reviewed source authority.

## Deferred work

The compiled generic registry is intentionally source-controlled. It does not
add generic signed-registry authority, runtime policy downloads, or automatic
tracking of upstream latest.

- A later release may define a signed, data-only evidence and revocation format for
  generic reviewed-read contract families, including cache/expiry behavior,
  rollback and replay protection, revocation, and runtime refresh. The binary
  must continue to own all executable classifications, normalization, routes,
  and bounds.
- Dev2 supplies deterministic local capture, normalization, fingerprint, diff,
  validation, report, and unapproved-candidate generation. Immutable
  source/image resolution and draft policy PR creation remain human-controlled.

Neither follow-on may activate a new tool, write, action, argument, provider,
or fallback from signed data alone. Those require separately reviewed runtime
and governance changes.
