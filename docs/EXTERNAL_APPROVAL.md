# External human approval authority

Version `2.2.0-beta.15` preserves the Beta 25 separation between an
authenticated MCP caller and the human authority that approves governed Home
Assistant changes. A caller may create a
plan and request review, but only an authenticated Home Assistant administrator
using the add-on's Ingress panel can approve or reject the exact plan. The MCP
access secret is never accepted by the approval listener.

F2 authority version 3 derives policy from the immutable plan. A
`standard_admin` plan requires one `plan_approval`. An `elevated_admin` plan
requires plan approval followed by a distinct
`elevated_risk_acknowledgement` from the same authenticated administrator.
This is not two-person control. Since HAMCP-213 (policy `f2-v3`), an
automation or script plan whose protected physical effects change, or cannot be
determined, requires plan approval followed by a per-object
`safety_critical_acknowledgement` instead (see
**Safety-critical acknowledgement** below). A `prohibited` plan creates no
actionable challenge. See ADR-012 in the architecture decision records and the
active `V2_2_0_BETA15_ACCEPTANCE.md` (deleted by HAMCP-437).

The Beta 7 correction makes that non-actionability consistent across legacy
compatibility fields and health. A prohibited F2 record remains visible as
governance history, but is projected as `prohibited`, never as awaiting or
requiring approval. It is excluded from the Ingress queue and every pending
approval counter, creates no challenge or control, and continues to reject both
approval and apply with `prohibited_change`.

The same terminal projection applies to the contract-v2 Beta 6 persisted form
created when same-target supersession changed only the prohibited plan's legacy
lifecycle fields to `superseded` and `invalidated`. Compatibility is structural,
not ID-based: it requires an intact prohibited policy snapshot, exact prepared
operation evidence, no required acknowledgements, and no approval, task,
dispatch, response, apply, verification, or rollback evidence. Reads, startup,
Ingress inventory, and handoff generation do not migrate or rewrite that
record. A contradictory record fails closed.

The same non-actionable projection applies to the separate exact Beta 6
contract-v1 expired-automation profile introduced in Beta 10. It requires the
legacy `create_plan` writer shape, empty operations, expired/invalidated state,
and one of two complete rejected-event sequences with no granted authority,
task, provider receipt, apply, verification, or rollback evidence. It does not
make expiry generally acceptable and does not rewrite the record.

`status_is_legacy` is a property of the status projection returned in a response;
it is not a record-age or pre-F2 indicator. Plans that genuinely predate F2 and
lack a policy snapshot intentionally keep their existing status-based
actionability rules.

This boundary does not prove that an automation will behave correctly. Apply
verification proves that Home Assistant stored the intended configuration,
returned the expected automation identity, and accepted its configuration.
RC2 added no behavioral observation window, mobile notification, service-call
tool, or background monitor. Beta 30 later adds one optional notification-only
operator convenience. It is not a public service-call tool or monitoring
authority; its exact boundary is described below.

RC2 also preserves Beta 26 persisted lifecycle behavior: no startup migration,
authority upgrade, approval grant/consumption/replacement/revival, terminal
rewrite, or duplicate expiry event occurs. See the exact deployed procedure in
[`RC2_ACCEPTANCE.md`](RC2_ACCEPTANCE.md).

## Listener and authentication boundary

The MCP listener remains port `8100`. The approval application listens on
internal port `8110`, configured only as `ingress_port`; `8110` is absent from
the add-on `ports` map and is not a host-accessible endpoint. The add-on enables
`ingress: true` and `panel_admin: true`. It does not enable `auth_api`.

Home Assistant Ingress authenticates the browser session and restricts the
sidebar panel to administrators. The approval application additionally accepts
requests only from the documented Supervisor Ingress peer and requires a valid
Ingress path header. A documented, syntactically valid remote-user identifier is
recorded only after those checks. Otherwise the honest bounded principal is
`home_assistant_admin_ingress`. Arbitrary forwarding headers are not trusted.
Approval routes are never mounted on port `8100`.

The panel is server-rendered and requires no JavaScript. State changes use POST,
one-time CSRF nonces, bounded form bodies, strict form content type and a request
timeout. Responses are bounded and include `Cache-Control: no-store`,
`Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, and a
restrictive Content Security Policy compatible with Ingress. There are no
external scripts, stylesheets, fonts, or remote resources. The application does
not set framing headers that would break Ingress.

The approval document declares `color-scheme: light dark` and uses a bounded,
high-contrast light palette with a `prefers-color-scheme: dark` palette for its
page, surfaces, text, links, controls, semantic projection, warnings, focus,
hover, active, and disabled states. Home Assistant renders Ingress content in a
separate iframe document: its frontend styles the iframe element with the HA
background, but Supervisor forwards no theme metadata and the parent document's
CSS custom properties do not cross into the embedded document. The panel
therefore follows the browser or Companion App system color preference without
JavaScript or external resources. An HA-only mode or custom-theme override that
differs from the device preference cannot be observed through the current
Ingress contract and may not match exactly; light and dark live acceptance must
verify the effective Companion App behavior. This presentation fallback does
not change any route, form method, hidden authority input, decision endpoint, or
approval semantics.

Every authenticated Ingress page provides navigation to the pending approval
inbox and F3 reconciliation. Exact review pages link back to the inbox. A
decision resolves the current pending inventory on the server: an ordinary
decision returns there, while the first step of an elevated approval links to
the newly created acknowledgement for that exact plan. These links are GET-only
navigation and carry no decision authority.

All plan-, MCP-, user-, and Home Assistant-originated content is bounded,
sanitized, and HTML-escaped. The panel never renders raw HTML or displays access
secrets, Supervisor tokens, cookies, CSRF material after submission, authenticated
URLs, full configuration, unbounded diffs, raw logs, or trace payloads.

## Approval request contract

`approve_change_plan(plan_id, expected_plan_hash, approval_note)` retains its
public Beta 24 input schema. In Beta 25 the operation requests review; it does
not grant approval. For an eligible exact plan hash it creates or returns one
active challenge and reports:

```json
{
  "status": "approval_pending",
  "plan_id": "opaque-plan-id",
  "approval_kind": "apply",
  "approval_action": "plan_approval",
  "bound_plan_hash": "exact-plan-hash",
  "policy_decision_hash": "exact-policy-hash",
  "policy_class": "standard_admin",
  "external_approval_required": true,
  "approval_channel": "home_assistant_ingress",
  "challenge_id": "opaque-non-secret-id",
  "requested_at": "RFC3339 timestamp",
  "challenge_expires_at": "RFC3339 timestamp",
  "authority_version": 3
}
```

The challenge ID locates a pending record; it is not a bearer approval secret.
It cannot approve through MCP or through a direct listener request. The optional
`approval_note` is untrusted request context and is neither an approval,
credential, nor approver identity.

**Challenge IDs in read replies are kept, and flagged here (HAMCP-706,
2.17.0).** These replies return `challenge_id` in clear, including after the
challenge is consumed:

- `get_change_plan`, under `approval.challenge_id` and
  `approval.elevated_risk_acknowledgement.challenge_id`;
- a governance execution task from `get_execution_task` or
  `list_execution_tasks`, under `approval_reference.challenge_id` and
  `approval_reference.elevated_risk_acknowledgement.challenge_id`.

Other replies do not carry it. A `list_change_plans` row has only the boolean
`approval_challenge_created`. When `get_change_plan` compacts its reply to fit
the response budget, the compacted plan core has no `approval` object. A fan
task receipt from `get_execution_task` has no challenge ID.

Keeping the ID is deliberate:

- a challenge is single-use, and a consumed, expired or invalidated one grants
  nothing;
- a pending one grants nothing without the administrator-only Ingress session
  and its CSRF token, and the read projection never returns `csrf_digest`,
  `csrf_issued_at` or `approver_principal`;
- the ID is the key that ties a plan, its execution task, its audit records
  and the Ingress approval page together.

Replacing it with a derived reference would be a governance projection
change, which the 2.17.0 review did not choose. Persisted records are
unchanged.

Each challenge is cryptographically random and bound to plan ID, plan version,
exact plan and policy-decision hashes, policy class, approval action and kind,
target type and ID, operation, risk, request time, and expiry. Its lifetime is
at most 60 minutes and never outlives the plan, whose default lifetime is 120
minutes.
Repeated requests for the same eligible plan/hash/kind return the same active
challenge without extending it. A replacement after expiry invalidates the old
challenge. Plan expiry, supersession, rejection, hash change, or incompatible
state also invalidates the challenge.

Challenge and external-approval state is atomically persisted under
`/data/governance/change_plans` and survives an add-on restart. A restart never
approves, consumes, or revives an approval.

## Optional operator notification

`approval_notification_service` may be empty (disabled) or one exact Companion
App service matching `notify.mobile_app_<device>`. A dedicated adapter makes
only that allowlisted Home Assistant REST service call. It cannot call a notify
group, another service domain, ha-mcp, a provider fallback, or an arbitrary
Home Assistant service.

After persistence of a new challenge, the adapter asynchronously submits a
privacy-minimal normal-priority notification with one URI action: **Open
Approval Panel**. RC1 uses one canonical relative Home Assistant app-panel
route for every notification interaction:

```text
/app/{verified_addon_slug}
```

The iOS body `url`, Android body `clickAction`, and **Open Approval Panel**
action `uri` all contain that exact relative path. Android resolves the path
inside the Home Assistant server that delivered the notification; an external
`deep-link://` intent is not used. The route opens the approval inbox, where
the authenticated administrator selects the exact pending plan. The service
name is not used to guess a platform.

Beta 35 and Beta 36 historically emitted a plan-specific
`/hassio/ingress/...` target wrapped in platform-specific URL forms. Those
release records remain truthful history, but RC1 does not generate that retired
navigation contract.

The payload does not include platform-specific action fields that the Android
Companion contract rejects.
The adapter resolves the running add-on's exact slug from
Supervisor `/addons/self/info` instead of guessing a custom-repository prefix.
The complete Supervisor response is read only through a fixed 512 KiB ceiling;
the bounded reader continues across transport fragments until EOF instead of
treating the first available fragment as a complete JSON document. It retains
at most 512 KiB plus one byte used only to detect an oversized response.
Only the validated installed slug and strictly necessary identity fields are
retained. Options, configuration, translations, long descriptions, tokens, and
the raw response are discarded as untrusted data and are never logged or
persisted. A response above the ceiling fails closed with no notification and
no inferred or fallback identity.
The canonical route contains no plan ID, approval decision, challenge ID, hash,
CSRF nonce, credential, authenticated URL, diff, or unrestricted plan content.
The Ingress application must still authenticate an administrator, resolve the
active persisted challenge, validate the exact authority, and issue a fresh
one-time CSRF nonce.

Submission is best-effort and has authority `none`. Queueing, success, failure,
replacement, clearing, or restart reconciliation cannot modify the plan or
approval state and cannot block challenge creation. A deterministic tag keeps
one notification per challenge and is cleared on approval, rejection, expiry,
invalidation, or consumption. Startup reconciliation may replace the tagged
notification for an active persisted challenge; its in-memory notification state is
navigation/observability only, never authorization state.

Home Assistant's REST response confirms only that the service call was
submitted; it does not confirm delivery to or clearing on the handset. Audit,
challenge status, and health therefore report `submitted` and
`clear_submitted` for successful Home Assistant service responses. The legacy
`delivered` and `cleared` counters remain present but are not incremented
without an observable handset acknowledgement. Explicit
`handset_delivery_observable` and `handset_clear_observable` fields remain
false. Actual handset receipt, navigation, and notification removal are live
acceptance observations, not runtime claims.

Audit and health distinguish queued, submitted, provider-rejected, failed,
clear-submitted, and queue-full outcomes with bounded counts and normalized
failure categories. They do not log
the configured device service, unrestricted payload, challenge ID, secrets, or
authenticated URLs. There is no retry-driven approval behavior and no fallback.
Self-identity failures expose only one safe category:
`configuration_unavailable`, `response_too_large`, `http_status`,
`malformed_response`, `timeout`, or `transport_failure`. Raw Supervisor status
content and response data remain private.

## Beta 26 effective expiry lifecycle

Plan expiry is a single persisted terminal transition. Once a plan has status
`expired`, every subsequent plan read, list read, health collection, Ingress
page load, and handoff read is lifecycle-idempotent: it does not append another
`change_plan_expired` event, alter `updated_at`, rewrite the record, or emit a
duplicate lifecycle audit or structured-log entry.

Challenge expiry is resolved through the same shared lifecycle path before a
plan is projected publicly. After `challenge_expires_at`, an
`external_pending` challenge transitions once to `expired`; `get_change_plan`
and `list_change_plans` no longer show it as actionable,
`pending_challenge_count` excludes it, and the Ingress inbox omits it. Health,
Ingress, approval request, apply, rollback, and handoff governance evidence all
use that effective state instead of independent timestamp interpretations.

If the plan itself is still eligible and unexpired, a later
`approve_change_plan` request may create one fresh challenge. Its expiry is
capped by the plan expiry. The old challenge and CSRF nonce remain unusable,
and repeated requests return the same active replacement without extending it.
Enforcement still fails closed before any Home Assistant or provider write,
snapshot, approval consumption, or dependency-index invalidation.

## Human review and decision

The pending inbox and review page display a bounded, escaped plan title,
description, ID, shortened exact hash, plan version, policy class, risk delta,
physical consequence, bounded reason summaries, active approval action,
approval kind, operation, target, expiration, changed fields, before/after
summaries, warnings, validation result, current approval state and whether
apply is currently allowed. Rollback
review also displays the original apply timestamp, post-apply fingerprint,
snapshot fingerprint, rollback target, and exact rollback-bound hash.

Approve and Reject are POST-only actions. The server re-reads the persisted plan,
checks the one-time CSRF nonce, recomputes the current plan hash, and revalidates
the full challenge binding before atomically recording a decision. Approval
records authority version `3`, channel `home_assistant_ingress`, the bounded
approver principal, challenge and plan identifiers, exact bound hash, approval
kind, decision time, challenge request and expiry, and
`principal_separation_enforced`.

`principal_separation_enforced` is reported truthfully (HAMCP-184). It is
`true` only when Home Assistant Ingress identified the deciding administrator
(`X-Remote-User-Id`, recorded as `home_assistant_admin_ingress:<id>`). When
Ingress supplies no user identity the decision is recorded under the anonymous
fallback principal `home_assistant_admin_ingress`; the record then stores
`false`, and every plan read reports `principal_separation_enforced: false` with
`principal_separation_status.reason` `anonymous_fallback_principal`. Records
written before HAMCP-184 stored `true` for such decisions; they are not
rewritten, and plan reads project them from the recorded principal so old and
new records display the same truth. Plans with no Ingress decision report
`null` with reason `no_decision_recorded`, or `not_approvable` when the plan is
prohibited (HAMCP-213 OD-4). These replace the earlier
`no_external_approver_exists`, which wrongly suggested that no approver
existed. Stored records are not rewritten; only the plan-read projection
changed. Audit records carry only
`approval_principal_present` and execution tasks carry no separation claim.

Since HAMCP-205 the anonymous fallback principal is no longer an approver.
Every approval page verifies a Home Assistant administrator before any
decision, and governance refuses a missing or anonymous principal with
`external_approval_invalid` without recording a decision. A stored approval
under the anonymous principal is ineligible for every risk class: apply and
rollback refuse it with `external_approval_required` and
`details.reason: anonymous_approval_requires_reapproval`, before any dispatch,
and record only the usual refusal. To proceed, plan the change again and
approve the new plan as a verified administrator.

For an elevated bundle the panel exposes only plan approval first. After that
POST succeeds, a new challenge requires an explicit elevated-risk
acknowledgement from the same administrator. Viewing the page is not an
acknowledgement, a stale page cannot submit the next action, and another
administrator receives `approval_principal_mismatch`.

Rejection is terminal. A rejected plan cannot be approved, applied, reopened, or
reused. Reconsideration requires a new plan. Rejected plans remain readable as
historical records but are not open work, pending authorization, or blockers in
handoffs.

## Safety-critical acknowledgement

HAMCP-213 adds a second ordered action, `safety_critical_acknowledgement`, for
automation and script updates and creates that touch a protected physical
object: a lock, alarm panel or valve; a cover whose entity id contains
`garage`; or a water control matched by entity id. Policy compares the current
and proposed configuration's protected effects (model
`physical-effect-comparison-v1`) and records one verdict per operation:

| Verdict | Meaning | Required actions |
| --- | --- | --- |
| `none` | No protected effect before or after | Standard or elevated policy as before |
| `equivalent` | Every protected effect keeps its service, object, order and reachability | `plan_approval` only (the page stays elevated) |
| `changed` | An effect, its reachability, the run mode or the run structure around it changed | `plan_approval`, then `safety_critical_acknowledgement` |
| `unresolved` | A possible protected effect's service or target cannot be determined (templated, variable-driven, or an area, device, floor or label selector), or a called script cannot be resolved | `plan_approval`, then `safety_critical_acknowledgement` |

An unlock or disarm effect always needs the acknowledgement, even when it is
`equivalent` (OD-6(b), ADR-022). Where one is or may be present, the Beta 33
retained-effect proof, the garage inverse and the retry transfer do not
apply. A notification or log step that can run before a protected effect is
compared in full (nested data, target, `continue_on_error`, `enabled` and
position), so any change to it is `changed`. A call to a script counts as the
protected effects of that script (and of scripts it calls, up to 8 levels),
reached at the calling step, so the row names the protected object and the
effect service is shown as `script.<key>>cover.close_cover`. A templated,
unknown, unreadable or blueprint-backed called script, a cycle or a deeper
chain is `unresolved` and carries the unlock and disarm floor. An incomplete execution contract stays
`prohibited`. A plan whose acknowledgement would name more than 32 objects is
refused at creation.

After plan approval succeeds, the panel shows a new challenge listing every
object that needs acknowledgement: operation, object id, verdict, protection
(`effect_cannot_be_determined` for an unresolved target), and the before and
after effects. Each object has its own required checkbox, so the administrator
cannot submit the form without acknowledging every listed object. The decision
POST carries the opaque per-object tokens (`ack_object`) and the comparison
hash (`ack_projection_hash`). Governance recomputes the comparison from the
immutable plan. It records the acknowledgement only when the submitted token
set equals the expected set exactly (no missing, extra, duplicate or unknown
token) and the hash matches. Otherwise it returns
`safety_critical_acknowledgement_mismatch` and records nothing. The same
administrator rule, CSRF single use, expiry and stale-page refusals apply as
for the elevated-risk acknowledgement.

The action is recorded with action authority version `4`, and it binds the
comparison hash and the acknowledged object set. For compatibility the record
is stored in the persisted `elevated_risk_acknowledgement` slot. That is a
historical name; the record's `kind` says which action it is. No MCP tool can
grant this action; it exists only on the Ingress panel.

Dispatch checks the acknowledgement independently of the bundle state. Before
any write it recomputes the comparison and refuses with
`safety_critical_acknowledgement_required` unless an acknowledgement exactly
matches the current objects and hash. Plan approval alone never dispatches such
a plan. The F3 operational adapter refuses a bundle bound to this action.

A script that the same plan changes is compared, for each caller, against both
its current body and the body the plan proposes, so a plan that turns a called
script into an unlock while removing a caller's guard needs this action on the
caller. Before each caller write, on the service path and in F3 apply, resume
and recovery, the live script must match its exact expected state at that
point in the plan's order (pre-plan before the plan writes it, proposed
after); otherwise the caller refuses as `stale_target_state` with no write.

## Apply and rollback enforcement

Apply requires every prior governance gate plus authority version `3`, the
external Ingress channel and principal, an Ingress-identified administrator
principal (never the anonymous fallback; HAMCP-205), the exact challenge-bound plan and policy hashes, the required ordered action set,
same-administrator confirmation for elevated policy, the exact per-object
safety-critical acknowledgement when policy requires it, approval kind `apply`,
unexpired and unconsumed approval, and a non-rejected plan. Without that record,
`apply_change_plan` returns `external_approval_required` before a Home Assistant
write, provider write dispatch, apply snapshot, approval consumption, or index
invalidation.

After external approval, stale-state protection, snapshot capture, single-use
consumption, Home Assistant write/readback, configuration validation,
verification, idempotent duplicate apply, audit, and dependency-index
invalidation operate as in Beta 24. Duplicate successful apply reports
`already_applied` without another write.

Rollback has separate authority. The first `rollback_change` requests rollback
and creates a new exact rollback plan hash. `approve_change_plan` requests an
external challenge of kind `rollback`. An apply approval cannot authorize it.
Rollback before the external decision returns `external_approval_required`
without a write. After external rollback approval, the original snapshot is
restored and verified and that approval is consumed once.

## State, audit, and health

Approval states are `required`, `external_pending`, `approved`, `rejected`,
`consumed`, `expired`, and `invalidated`. Plan status also includes terminal
`rejected`. Bounded plan results expose state, authority version, channel,
principal, exact binding, kind, and timestamps when applicable; they never
expose CSRF nonces, cookies, Ingress credentials, or raw request headers.

Bundle states are `pending_plan_approval`,
`pending_elevated_risk_acknowledgement`,
`pending_safety_critical_acknowledgement`, `fully_approved`, `consumed`,
`rejected`, `expired`, and `invalidated`. The two elevated action records have
separate challenge IDs and timestamps but bind the same plan and policy hashes.

Audit events include `external_approval_requested`, optional bounded
`external_approval_viewed`, `external_approval_granted`,
`elevated_risk_acknowledgement_requested`,
`elevated_risk_acknowledgement_granted`,
`safety_critical_acknowledgement_requested`,
`safety_critical_acknowledgement_granted`,
`safety_critical_acknowledgement_failed`,
`external_approval_rejected`, `external_approval_expired`,
`external_approval_invalidated`, and `external_approval_consumed`. Records may
contain bounded IDs, channel, principal, kind, result, reason, timestamp and
server version. They exclude full configuration/diff, request notes, CSRF data,
cookies, authentication material, secrets and authenticated URLs.

Governance health additively reports whether external approval and the Ingress
UI are configured, authority version, policy-class counts, pending plan and
elevated actions, granted elevated acknowledgements, consumed standard and
elevated bundles, prohibited decisions, policy/principal/sequence failures,
legacy approval counts, and the last safe approval failure category. The
elevated-acknowledgement counters do not count safety-critical
acknowledgements. These metrics are observability only and never authorize a
change.

## Rollback from beta.29 to beta.28

beta.29 stamps every new plan with policy version `f2-v3`, which beta.28
cannot read. beta.28's plan storage is unchanged from beta.27's, so this
section applies equally to a rollback to beta.27. On load beta.28 moves each
such plan record, pending or terminal, byte for byte to
`quarantine/<plan_id>.<seconds>.corrupt` in the plan store. **beta.28 (like
beta.27) may delete those records:** when that move fails (for example, the
quarantine directory is not writable), its released code removes the record
instead. A released version cannot be changed; the backup below is the
protection.

Roll back only in this order:

1. Take a fresh Home Assistant backup that includes the Engineering add-on and
   its data (a full backup does).
2. Finish or reject every pending plan: apply it, or reject it.
3. Roll back to beta.28.

On re-upgrade, startup restores each quarantined record whose integrity it
verifies (it parses, its bytes are exactly the canonical record, its
identifier and namespace match, and it passes the stored-plan content screen)
to normal repository access. Restoration never replaces an existing record, is
idempotent and is logged. Records it cannot verify stay quarantined and are
listed, with a reason, in plan storage health under `quarantine_restoration`.
A record the older version deleted can only be recovered from the step-1
backup.
Restoration grants no authority: a restored plan's approvals, expiry and
dispatch checks are evaluated exactly as for any stored plan.

## Upgrade to authority version 3

Authority-version-1 and authority-version-2 records remain readable history.
Beta 6 never silently upgrades, rehashes, or transfers that authority. Active
pre-F2 plans fail closed with `policy_snapshot_required`,
`approval_authority_mismatch`, or `external_approval_required` and must be
recreated. Terminal applied,
rolled-back, expired, superseded, failed and other historical records remain
readable. Beta 24 automation behavioral normalization version `2` is unchanged.

## Disposable real-HA contract test

The required `real-ha-contract-tests` CI job starts a disposable official Home
Assistant Core `2026.7.2` container, bootstraps temporary local credentials,
uses the application's REST/WebSocket clients, and removes all container,
configuration, and credential state in cleanup. The blocking image is pinned to
multi-architecture digest
`sha256:1476924357b46e80735c13e94232ba5c853cac052e9df4bb28d50fa56348097b`.

The stage verifies id-less automation create/update/readback, exact returned ID,
not-found conversion, configuration validation, the application's REST
`/api/states` inventory contract, Home Assistant's core WebSocket state command,
WebSocket entity and area registries, the service catalog, the System Log
command, and actual trace list/detail shape after a harmless event in the
disposable instance. The job waits for Core to report `RUNNING` and for every
required integration to finish setup before testing integration-owned commands.
It also exercises one standard helper update, one elevated automation
configuration whose future physical action is never triggered, and
entity-target plus device-target prohibited safety-critical fixtures. The
reviewed safety-critical service name is authoritative; changing the target
shape cannot make it approvable. The job proves separate same-administrator
actions, one task and provider attempt per applied plan, exact readback,
duplicate-apply refusal, and zero provider mutation for either prohibited plan;
its startup and execution are bounded, and it never contacts the deployed Home
Assistant environment. To
update the baseline, review the new Home Assistant release, resolve its immutable
GHCR manifest digest, update both version and digest together in `ci.yml`, run
all contracts, and document the compatibility decision.

The WebSocket client preserves Home Assistant's documented app proxy at
`ws://supervisor/core/websocket`. For a direct Core base URL it uses the native
`/api/websocket` endpoint. Both URL contracts are tested so disposable direct-Core
validation cannot change the deployed add-on route.

## Historical RC2 deployed acceptance procedure

The procedure below records the earlier RC2 authority-version-2 acceptance and
does not authorize current Beta 10 deployment. Use
`V2_2_0_BETA10_ACCEPTANCE.md` (deleted by HAMCP-437) for the current
source and later operator-controlled acceptance boundary. Implementation and CI
must not access the deployed environment.

1. Call `server_info`, `list_capabilities`, and `get_server_health`. Confirm
   `2.0.0-rc.2`, the exact build SHA and UTC build time, 38 registered/25
   canonical/zero planned capabilities, HA
   connectivity, healthy governance storage, authority version 2, enabled
   external approval/Ingress UI, zero baseline pending challenges, captured
   provider counters, and no production access.
2. As a Home Assistant administrator, open the sidebar approval panel. Confirm
   it loads only through Ingress, is not host mapped, starts empty, exposes no
   MCP secret, and shows the expected security headers where observable.
3. Capture a dedicated test automation's exact configuration. Create a harmless
   description-only update that omits top-level `id` and leaves triggers,
   conditions, actions, mode, enabled state and physical behavior unchanged.
   Present the exact plan and hash to the human.
4. Call `approve_change_plan` twice with the exact hash. Confirm
   `approval_pending`, one stable challenge, external approval required, no plan
   approval, HA write or provider write dispatch. Attempt apply before the human
   decision; confirm `external_approval_required`, no write/snapshot/
   consumption/index invalidation, unchanged automation and unchanged provider
   failure counters.
5. The human reviews the exact plan, target, operation, risk, diff, expiry and
   approval kind in Ingress and presses Approve. Confirm `get_change_plan` shows
   authority version 2, Ingress channel, honest principal, exact bound hash,
   enforced separation and no secret approval material.
6. Apply the exact hash. Confirm success, consumed approval, correct returned
   automation ID, passed readback/config validation, matching desired/actual
   fingerprints, only the description changed, and one index invalidation.
   Repeat apply and confirm `already_applied` with no second write or replay.
7. Request rollback and capture its exact hash. Request approval and confirm a
   new rollback-kind challenge. Attempt rollback before human approval and
   confirm no write. The human approves the exact rollback in Ingress. Execute
   rollback; confirm exact restoration, correct ID, passed verification,
   single-use consumption, and post-rollback index invalidation.
8. Create a second harmless plan, request review, and have the human Reject it.
   Confirm terminal `rejected`, permanent apply refusal, no reopening, no write,
   historical handoff classification, no pending authorization, and bounded
   rejection audit. Leave no active test plan.
9. Only after explicit user permission, create another harmless pending
   challenge, record it, restart **only** the Beta add-on, reconnect Beta and
   confirm the same unexpired challenge remains external-pending without
   auto-approval or consumption. Reject it through Ingress. Never restart Home
   Assistant or production.
10. Generate a bounded system-status handoff. Confirm one effective dependency
    coverage row, no synthetic provider failure, external-pending as
    authorization-required, approved-unapplied as pending, rejected and
    rolled-back as historical, no challenge internals, structured/Markdown
    agreement, and no mutation.
11. Inspect bounded audit output for request, preapproval refusal, grant,
    consumption, apply, rollback, and rejection events. Confirm no full configs,
    CSRF, cookies, Ingress data, secrets, Supervisor token, or authenticated URL.
12. Reconcile final health: actual dispatched failures only; zero pending
    challenges/apply operations/rollback pending/awaiting approval; rejected
    plans historical; zero failed applies/audit write failures/prohibited
    fallbacks; healthy storage; no replay or unauthorized write.

Historical v1.1.2 source (`hass_mcp_admin`) is outside this procedure. The
retired add-on must not be re-enabled as an Engineering rollback.

## Proved retry configuration transformations

HAMCP-135 adds the bounded [retry transformation proof](HAMCP135_CONFIGURATION_ELIGIBILITY.md)
to the existing configuration-plan route. A complete server-derived proof admits
one external owner `plan_approval`, while retaining high/safety-critical
consequence disclosure. It binds the whole before/after bundle, all guarded
sites, modes, timing and dependency order through existing policy and plan hashes.
No client marker, old prohibited plan or prior approval supplies this authority.
A script inverse that restores internal retry remains outside this forward class;
an unavailable/partial inverse is not approval-ready recovery.
