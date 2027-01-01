# ADR-007: Governed operational administration

Status: accepted for 2.1A Beta 2

## Context

Administrative operations differ from configuration writes: they can outlive
a client connection, return ambiguous transport outcomes, and may have no safe
inverse. A generic administrator or direct service-call bridge would broaden
authority beyond the reviewed Engineering contract.

## Decision

Use versioned, operation-specific governance plans with distinct proposal,
external approval, preflight, exact provider dispatch, status, independent
verification, persistent evidence, and recovery layers.

Beta 1 admitted only full-backup creation through an Engineering-owned wrapper
around exact reviewed `ha_manage_backup` contracts for 7.14.1 and 7.14.2. The
wrapper constructs `snapshot/create/name`; the upstream mixed tool is never
registered. Verification uses independent `backup/info` evidence. Dispatch
intent and approval consumption are durable before invocation. Ambiguous
outcomes can resume verification but cannot redispatch. Rollback is
unavailable.

Beta 2 extends the same contract-v3 family with exact wrappers for controlled
reload, one installed add-on restart, and Home Assistant restart. The wrappers
construct only reviewed arguments for `ha_reload_core`, `ha_manage_addon`, and
`ha_restart`; none of those mixed or high-risk tools is registered generically.
Full validation gates reload and Home Assistant restart. Independent readback,
persisted process identity, exact upstream readmission, runtime catalog,
storage, audit, and dependency evidence provide operation-specific recovery.

Engineering self identity is established by one bounded, read-only call to
Supervisor's caller-relative `/addons/self/info` endpoint with the existing
injected add-on token. This supplies the exact installed slug even when
Supervisor has applied a repository prefix; no source slug, MCP ID, display
name, entity-ID transform, or repository-prefix heuristic is trusted.
Planning cross-checks that identity against the exact reviewed installed
add-on read and fails closed on unavailable or conflicting evidence. The
caller-relative endpoint needs no generic Supervisor action proxy and this
decision adds no broad `hassio_api` permission.

The upstream add-on is bound separately. The configured reviewed MCP endpoint
host must equal the documented Supervisor DNS form of exactly one complete
slug in the installed-add-on inventory, and catalog discovery over that same
endpoint must produce an exact reviewed admission. This supports
repository-prefixed installations without parsing a prefix or trusting a bare
source slug, display name, version, suffix, or lookalike. Missing, external,
or colliding endpoint identity fails closed; a historical `other_addon` plan
is not upgraded to upstream authority and must be replanned.

That binding is not only a planning constraint. Add-on verification resolves
it again after dispatch, including during startup and periodic reconciliation,
and compares the complete fresh binding with the hashed plan baseline before
the existing eight-field provider readmission contract can pass. Transient
missing evidence is retryable readback work; deterministic endpoint, slug,
ambiguity, or contract drift is a terminal verification mismatch. Neither path
can call the action provider again.

All operations reuse the existing upstream MCP configuration and external
Ingress approval authority. It adds no endpoint, option, credential, generic
write, fallback, restore, delete, arbitrary service, or provider argument.

## Consequences

Four proposal tools make the fully admitted catalog 45 Engineering tools plus
26 delegated reads, or 71 total. Existing contract-v1 and contract-v2
plans preserve their serialization and hashes; operational plans use contract
version 3 and a separate `operational-administration-v3` persistence namespace.
Exact 2.0.1 enumerates only the legacy namespace, so a retained-data downgrade
preserves but cannot display or operate on contract-v3 records. Re-upgrading
restores access and readback-only recovery without migration or redispatch.

The selected upstream operation excludes the recorder database and does not
independently validate archive contents. A global backup lock reduces
availability but prevents unsafe concurrent creation. Unknown or drifting
provider contracts block the operation before dispatch. The provider owns the
single precise health failure count, governance owns one lifecycle/audit event
and public mapping, and the shared transport preserves the typed validator
boundary without adding a second generic failure.

The recovery-verification model now holds distinct backup, reload, add-on, and
Home Assistant evidence. One background reconciler and startup recovery resume
only bounded readback after approved persisted dispatch. It excludes
undispatched and terminal plans, isolates each plan, shares operation-target
locks with caller reconciliation, and cannot invoke an action. Engineering
self-restart is supported because dispatch is durable before termination and
startup verifies a new process-instance ID, exact add-on identity, runtime
identity, governance health, and audit continuity without another apply call.
Successful add-on verification grades evidence as `process_identity` or the
weaker `provider_acknowledgement`; historical records without that additive field
remain readable. (Until 2.20.0 there was a third grade, `upstream_readmission`, for the
ha-mcp add-on. Since 2.2.0-beta.20 the grade is internal: the task keeps only a hash of
it, and the result is the `state` in `get_execution_task`.) Home Assistant restart
success requires reviewed dispatch or expected disruption evidence plus the
complete recovery contract; current connectivity alone is insufficient.

A missing requested installed slug is a non-retryable `addon_not_found` domain
outcome. It produces no plan or dispatch and does not degrade the last exact
provider-contract state. New plans add bounded target-classification evidence;
historical records and hashes remain unchanged, and a stale historical class
cannot be silently changed during apply-time revalidation.
