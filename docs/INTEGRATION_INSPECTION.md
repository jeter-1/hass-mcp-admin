# Bounded Alarmo configuration inspection

The beta.11 release candidate implements `get_integration_inspection` behind the
existing Engineering endpoint on the beta.10 baseline. Source preparation and
disposable integration do not establish publication, deployment, installed
Alarmo identity or production authority activation. See the
beta.11 acceptance contract (`V2_4_0_BETA11_ACCEPTANCE.md`, deleted by HAMCP-437).

The tool takes an exact `alarm_control_panel` entity, `integration="alarmo"`,
`limit=25` (strict integer, 1–50), and an optional opaque cursor. Extra arguments
are rejected before SDK validation. The new source catalog has 56 static tools
and 25 delegated reads (81 total under healthy upstream admission). All 55
previous static descriptors and the 25 delegated contracts remain unchanged.

## Identity and authority

The code-owned adapter's reply shapes were reviewed against official Alarmo
1.10.19 at `169e134f4b70d87aae36ba54a72a398ecc960afd`, which the tool reports as
`reviewed_alarmo_source_commit` (the shape reference).

Since Engineering 2.4.2-beta.18 (the 2.14.0 build, HAMCP-463), no Alarmo
release is enforced. Any version whose replies match the closed shapes is read,
and `source_binding` is `reply_shape_checks`:

- `observed_manifest_version` reports the observed manifest version. A value
  outside a bounded version grammar, or one withheld by sanitization, is
  reported as `unrecognized`.
- A read whose reply has the wrong top-level type is refused alone. Its source
  is `unavailable` with reason `malformed_response`, and the other reads are
  kept.
- A field that does not match in a data read (areas, sensors, general
  configuration, sensor groups, entity registry) stays a gap, and the read is
  `partial`. Examples are an unknown sensor type and an added mode.
- The identity reads are the exception. They refuse the inspection with
  `integration_identity_unverified` before any later read, and no snapshot is
  stored, when:
  - the manifest, config-entry or Alarmo-entity reply has the wrong top-level
    type;
  - the manifest domain is not `alarmo`; or
  - any selected field or row of the config-entry or Alarmo-entity read has a
    gap. Examples are a config entry whose domain is not `alarmo`, an entry id
    outside the id grammar, and an Alarmo entity whose `area_id` is a boolean.
- The manifest version is not an identity field: it is reported, or
  `unrecognized`, and the inspection continues.
- Keys the adapter does not select are ignored.
- The adapter contract hash no longer carries an Alarmo version or commit.
- `integration_version_unsupported` is no longer raised. It stays in the closed
  reason set for older records.

A reported version is not proof of installed file integrity or absence of local
modifications. P0b remains a later installed-acceptance requirement. No installed
compatibility is inferred from synthetic fixtures.

Core authority requires both `core.basic_websocket_read` and the additive
`core.integration_inspection_metadata_read`. The new profile is semantic and
read-only. Production observation opts in to its structural evidence using the
existing reviewed probe/transport; it sends no additional startup probes. The
original 19 declarations/fingerprints and compiled exact authority are unchanged.
Existing signed Core 2026.9.3 and 2026.9.4 data can admit 19 of the 20 known references and
correctly withholds this tool. A structural observation alone cannot admit it.

The three Core metadata implementations and their three reviewed test files are
byte-identical between Core 2026.9.3 and 2026.9.4 at
`9212531f40a0b7b23229a90d688dd79d9dfccff4`. This establishes source continuity for
those reads, not assembled Core/Alarmo execution or installed admission. The
source comparison and hashes are retained in the source-review record.

The [unsigned applicability record](evidence/alarmo-inspection-core-applicability.json)
does not authorize dispatch. The preparer now has an explicit
`extend-capabilities` operation, separate from immutable `add` renewal. It binds
one strict capability superset to the exact current predecessor and fresh review
evidence, preserving source/image/probe identity, siblings and denial history.
Preparation and signing both enforce the transition. See
[Core registry procedure](CORE_RELEASE_REGISTRY.md). This implementation resolves
the R3 tooling restriction; production review, signing and activation remain
separate and have not occurred.

A required disposable Core/ha-mcp/Alarmo 1.10.19 CI case on each support-window
Core slot (originally Core 2026.9.4/ha-mcp 8.5.0; HAMCP-159) proves
19-to-20 admission, public-tool reads and continuation against the actual
components. Its independent test-only Core observer records commands, flows,
services and Store activity. Source checks are not a substitute for its executed
receipt. This is an exact test pairing, not a new runtime Core version pin.

## Collection and interpretation

Nine sequential application reads maximum: manifest, domain-filtered config
entries, Alarmo entities, areas, sensors, selected general configuration, sensor
groups, exact-ID registry enrichment, and final manifest. The five Alarmo
callbacks collect integration-wide collections; Engineering projects the
selected area or master. Registry IDs are derived internally (513 maximum).
No generic command, options flow, diagnostic dump, filesystem, user, action,
readiness or subscription interface is exposed. The inspector makes no ha-mcp
feature call and has no fallback. Since 2.4.1-beta.7, `ha_get_integration` is
separately exposed as a closed list-only wrapper with no options flow (see
[HAMCP-129](HAMCP_129_PLATFORM_READS_DESIGN.md)); HAMCP-730 retires it in 2.17,
and `list_config_entries` lists the config entries natively). The inspector
does not use either.

The response distinguishes complete selected fields, partial evidence,
unavailable sources, empty membership, omitted records and stale identity.
It reports per-area/per-mode configured times. Explicit null, zero, false,
empty collections and missing fields remain distinct. Sensor-specific timings
are excluded; no aggregate or effective delay is inferred.

Missing or malformed final identity evidence preserves useful facts as partial
with an unavailable manifest bracket; only a validated conflicting identity
establishes drift. A master entity contradicting an observed disabled master
flag remains visible with a scope gap. A group member whose area cannot be joined
does not prove an outside-area member: scope is unknown unless another known
member proves it, and the unresolved join still makes coverage partial. A report
with only identity or unavailable placeholders returns a fixed unavailable
failure; observed false/zero/null facts and exact empty membership remain useful.

Static mode eligibility uses three-valued logic:
`enabled AND area_mode.enabled AND (mode IN configured_modes OR always_on)`.
This is configured eligibility, not proof of arming, current protection,
readiness, bypass behavior or the actual runtime watcher set. A false conjunct
can prove exclusion despite another unknown; other unknowns remain indeterminate.

Every fact reference resolves to an included safe excerpt with original field
names and JSON Pointer hierarchy. Source fingerprints hash only positively
selected sanitized projections. Names, codes/hashes, code lengths, users, MQTT,
action payloads, templates and registry options are excluded before hashing,
caching or audit, even when global redaction is disabled. Known-secret filtering
also removes matching identifiers without reconstructing them from another source.

## Bounds and continuation

The fresh request is limited to 30 seconds including parsing/cleanup, normalization,
snapshot fitting and first-page packing, five seconds per
command, one second socket close, and two concurrent collections without a queue.
Transport accepts only the expected three-frame exchange (stricter than the
16-frame ceiling), 64 KiB auth frames, 2 MiB results and 8 MiB aggregate budget.
It rejects duplicate JSON keys, nonfinite numbers, unsolicited frames and
redirects, with no automatic retry. Auth frames are reserved before selecting
the remaining result budget. Oversized messages are refused before JSON decoding;
these are application-message bounds, not a claim to control a peer's wire traffic.

Projection shares 50,000 examined structural items and depth 16 across sources;
only recognized fields are visited, including malformed/rejected items. Opaque
excluded subtrees are never walked. Caps are 32 areas, five modes each, 512 sensors,
128 groups, 2,048 member edges, 513 registry IDs, 128-character identifiers and
512-character pointers. Sixteen fixed-code gaps are retained with omissions.

Snapshots contain sanitized data only, maximum 2 MiB each, eight snapshots/16 MiB
total, five-minute TTL and LRU eviction. Opaque tokens bind authenticated caller,
target, integration, limit, offset, fingerprint and Core generation. Continuation
rechecks current authority and performs zero provider reads. Expiration, eviction,
revocation or a mismatched cursor never causes implicit recollection.
Observed read-authority/authentication loss purges this inspector's cached
snapshots and tokens and advances a private invalidation generation. Pending
captures bind that generation before collection and recheck it at cooperative
fitting boundaries, before insertion and before publication. A capture predating
the loss cannot repopulate the cache; its refusal also cannot purge a later
authorized capture. An observed Core authority generation or version replacement
also advances the private generation once, before issuing a new binding. The
last observed authority is tracked independently of cached snapshots, so even
a pending-only old capture cannot invalidate a newer valid continuation. This
is request-time invalidation, not a background
revocation observer or a new provider read.

Whole rows and their evidence are packed within a 49,152-byte working page and
60,000-byte complete response ceiling, further restricted by the configured
response limit. Rows and evidence are sized once, with cooperative fitting
batches and bounded metadata-width refinement; fitting does not repeatedly
serialize the remaining report. Output omissions are determined before freezing
the snapshot. Every page and replay retains the same assessment, omissions and
positive membership counts, including unknown omission totals. Smaller rows
following an oversized row remain eligible. Mandatory
metadata that cannot fit produces a fixed failure. All captures are non-atomic;
stable manifest/fingerprint does not establish unchanged configuration.

## Responsiveness regression environment

The maximum-inventory responsiveness fixture runs once in a fresh isolated Python
process, invoked by ordinary unittest discovery. It still uses the current
inspection implementation, 512 sensors and 128 groups, default enabled garbage
collection, the 100 ms loop-thread CPU and 300 ms wall heartbeat limits, and all
existing count, evidence, snapshot-size, provider-call and settlement assertions.
Raw timing and GC diagnostics remain visible in the parent test log. A failed
child fails discovery; a 30-second child timeout fails without retry.

Isolation prevents full-suite discovery and unrelated tests from determining the
heap traversed by this focused fixture's major GC. It does not disable, force or
subtract GC, relax timing limits, or establish a production-wide 100 ms latency
ceiling. Large shared application heaps and host scheduling remain runtime
performance considerations. This is a test-environment correction; inspector
runtime, tool descriptors and provider/approval authority are unchanged.

## Validation and stage

See [acceptance](ALARMO_INSPECTION_ACCEPTANCE.md),
[source references](evidence/alarmo-inspection-source-review.json) (the Core
2026.9.4 review, kept as a historical record; per-slot CI image receipts are now the
CI basis), and
[ADR-024](architecture/ADR-024-SANITIZED-INTEGRATION-INSPECTION.md).
Release preparation and draft delivery are authorized; publication, activation,
deployment and installed tests retain their separate decisions. Completed beta.10 acceptance and existing operational holds remain
separate. Removing this unactivated increment requires a source revert; no
production record format or installed configuration has changed.
