# Governed existing-dashboard update contract

Status: approved bounded MVP contract (2026-08-08), with Josh's capacity and
diagnostics decision of 2026-09-25 incorporated in source.

This contract supersedes the Beta 17 execution deferral for one narrowly
defined operation: updating an existing Home Assistant storage-mode dashboard.
The deferral correctly identified that the upstream hash check and save are not
atomic. Josh has explicitly accepted that residual risk under the operator
condition below. The decision does not authorize any other dashboard write.

## Required completion boundary

Engineering may update one existing storage-mode dashboard identified by its
exact canonical `url_path`. The public proposal accepts a non-empty ordered
JSON Pointer patch of at most 16 `add`, `replace`, or `remove` operations.
Engineering compiles the patch locally against a complete exact preread and
binds the resulting full configuration to the governed plan.

The lifecycle is:

```text
exact preread and storage identity proof
  -> bounded local patch compilation and semantic diff
  -> immutable private artifact and governed plan
  -> external administrator approval
  -> task-bound F3 locks
  -> exact compatibility, identity, and stale-hash preflight
  -> durable dispatch intent
  -> exactly one Core lovelace/config/save command (HAMCP-641)
  -> exact reread and full-result verification
  -> truthful terminal or manual-review outcome
```

The proposal tool cannot write Home Assistant. Only `apply_change_plan` may
cross the write boundary after the existing approval, integrity, policy,
sequence, locking, and F3 checks pass.

## Native Core save (HAMCP-641, release 2.16.0)

HAMCP-641 replaces the delegated `ha_config_set_dashboard` setter with Core's
own `lovelace/config/save` command. Where the sections below describe the
`ha-mcp` setter, the upstream catalog admission, the best-practices receipt
(`ha_get_skill_guide`) or the upstream `config_hash`, this section supersedes
them. The lifecycle, the exact read-back, the locks, the non-atomic operator
policy and the audit rules are unchanged.

- Provider: `core_dashboard`, authority model `f3-dashboard-provider-authority-v2`,
  argument model `exact_type_url_path_config_v1`. There is no delegated
  provider behind it and no fallback to any other write route.
- Admission: the compiled capability profile `core.dashboard_configuration_operation`
  (with `core.dashboard_configuration_read`), admitted by verified capability
  checks (ADR-025). No Core release is pinned. The profile is never excluded
  and is reachable only from the governed approved-plan write.
- The one send carries exactly `type`, `url_path` and a `config` dict, for one
  existing storage dashboard. The default dashboard, YAML dashboards,
  `lovelace/config/delete` and every other lovelace command stay never-sent.
- Core takes no expected hash, and its `None` reply proves nothing. The save is
  `verified=False` until the exact `lovelace/config` read-back of the raw
  configuration matches the approved result. The pre-send checks re-read Core,
  refuse a changed dashboard (`dashboard_changed_before_save`), and re-check
  admission and dispatch authority after that re-read.
- A failed or unknown send is never retried. Pre-send refusals carry
  `provider_failure_kind: setter_not_sent`.
- Both secret guards (key/shape and known-value) run on the raw pre-read
  configuration; the 55,000-byte raw and result limits are unchanged.
- The best-practices acknowledgement step is removed. `dashboard_integrity_analysis`
  remains the content check and gates nothing.
- Locks: `dashboard:<url_path>` and `home_assistant:core`. The `addon:<slug>`
  lock of the delegated path is gone.
- Plans made before HAMCP-641 (provider `upstream_dashboard`, tool
  `ha_config_set_dashboard`, authority v1) cannot be approved or applied. They
  are refused by name, `dashboard_plan_predates_native_save`, before any read
  or send; the owner plans the change again.
- Rollback is still unavailable (`rollback_available=False`).

## Exact upstream admission

> **Note, 2.21.0** (2026-12-28, HAMCP-652). This admission ended: the
> ha-mcp release registry and its contracts are deleted. The text of this section is
> the record of its time.

The executable provider contract is admitted only for an exact reviewed
`ha-mcp` release, protocol `2025-03-26`, and the corresponding exact
compatibility entry. The current exact entries are defined in
[`f3_dashboard/provider.py`](../hass_mcp_engineering_beta/ha_mcp_engineering/f3_dashboard/provider.py)
and the reviewed upstream release registry. The historical MVP included 8.1.1,
8.2.0 and 8.4.1; the capacity correction adds no provider admission.
The 8.4.1 entry is `ha-mcp-v8.4.1-7823b365`, source tag `v8.4.1`, commit
`701a7c26ac0e2309c7883a627d31873ab1510077`, and immutable image index
`sha256:7823b36587a6e62efed271b26f3f72380b49f47364e5385580584e7ab2c60722`.
The known existing-hyphenless-target pre-plan rejection remains exact to
8.1.1. Exact 8.2.0 accepts such a target only after its upstream registry read
proves the exact `url_path` already exists; new hyphenless creation remains
rejected.

Before planning or dispatch, Engineering requires the complete observed
upstream catalog to match the exact reviewed release. It separately requires:

- `ha_config_get_dashboard` with its reviewed read contract;
- `ha_get_skill_guide` with its reviewed automatic-read contract; and
- `ha_config_set_dashboard` with its reviewed persistent-write contract.

Unknown releases, compatibility entries, protocols, tools, schemas,
annotations, security metadata, output contracts, runtime contracts, or policy
classifications fail closed. There is no fallback and no generic forwarding.
The setter is not registered as a public or dynamically delegated tool.

## Transformation representation

The target path must match `^[a-z0-9_-]{1,256}$` and must resolve to exactly
one explicit inventory row with `mode == "storage"`. Title lookup, fuzzy
matching, case normalization, internal dashboard IDs, YAML dashboards,
implicit/unlisted defaults, absent targets, and ambiguous identities are
rejected. A missing target is never treated as permission to create it.

The patch representation is `f3-dashboard-json-pointer-patch-v1`:

- only canonical RFC 6901 pointers are accepted;
- the empty root pointer, wildcard and predicate selectors, executable
  expressions, `move`, and `copy` are prohibited;
- for `add` only, a final `-` appends to an existing array and a canonical
  numeric index from zero through the current array length inserts at that
  exact position;
- negative, leading-zero, nonnumeric, intermediate-`-`, and out-of-range array
  selectors are prohibited;
- `replace` and `remove` require an existing exact path;
- `add` requires an existing unambiguous parent and cannot overwrite;
- recursive semantic leaf changes must total at most 256, including displaced
  array suffixes; complete approval projection has its own independent bound;
- the result is built from a deep copy of the complete raw configuration; and
- undeclared structure, including custom-card fields, must remain equal.

The full input and result are private artifacts. The authenticated approval
review shows the complete bounded before/after value for every declared patch
operation, rendered as inert HTML-escaped JSON. That projection is hash-bound
to the exact preread, canonical patch, result, and plan; missing, malformed,
protected, tampered, or oversized projections cannot create or consume
approval authority. The ordinary MCP plan surface never exposes the complete
dashboard or compiled setter payload. Audit, health, and errors expose only
bounded paths, change kinds, counts, hashes, typed categories, and reviewed
provider identity.

One authenticated owner plan approval authorizes a fresh exact f2-v2 dashboard
operation. High or uncertain frontend consequence remains disclosed and
elevated, but classifier severity alone does not create a second acknowledgement.
Historical approval bundles retain their original interpretation.

## Semantic capacity and safe diagnostics

Josh selected **256 leaves plus diagnostics** on 2026-09-25. The retained
synthetic Home dashboard fixture from PR #132 requires 54 leaves under current
accounting (8 + 2 + 4 + 40); the former ceiling of 16 blocked that useful
four-operation proposal. Alternatives were 64 plus diagnostics, which fits that
case with less headroom, or diagnostics alone, which leaves the change blocked.
The larger ceiling is an approved capacity choice, not proof of human review
sufficiency. Reconsider it when a concrete task or measured resource/review
behavior warrants another decision.

When compilation exceeds the leaf ceiling, the public error remains
`CONFIGURATION_VALIDATION_FAILED` with
`details.reason = "dashboard_patch_compilation_failed"`. Additive details are:

```json
{
  "dashboard_error_code": "dashboard_patch_compilation_failed",
  "constraint": "semantic_leaf_changes",
  "stage": "compilation",
  "observed": 257,
  "limit": 256
}
```

`observed` is the actual total, not a clipped count. These details contain only
fixed categories and integer counts; no configuration values, pointers or raw
exception text are exposed. A refused proposal creates no plan, task or
provider write. The existing broad-subtree rejection metric uses the typed
constraint rather than matching error-message text.

### Compiler limit diagnostics (HAMCP-143)

Every other patch compiler limit names itself in the same bounded form. The
public error stays `CONFIGURATION_VALIDATION_FAILED` and `details.reason` keeps
its existing code: `invalid_dashboard_patch` for validation-stage limits and
for the JSON node/depth bounds of the resulting configuration, and
`dashboard_patch_compilation_failed` for the other compilation-stage limits.
No new public error code is introduced. The additive keys are
`dashboard_error_code`, `constraint`, `stage`, `limit` and, where the compiler
has measured the exact total, `observed`.

| `constraint` | `stage` | `limit` | `observed` |
| --- | --- | --- | --- |
| `operation_count` | `validation` | 16 | operation count |
| `pointer_length` | `validation` | 1,024 | pointer characters |
| `pointer_depth` | `validation` | 32 | pointer tokens |
| `value_json_nodes` | `validation` | 10,000 | omitted |
| `value_json_depth` | `validation` | 48 | omitted |
| `operation_value_bytes` | `validation` | 8,192 | value bytes |
| `patch_json_nodes` | `validation` | 10,000 | omitted |
| `patch_json_depth` | `validation` | 48 | omitted |
| `patch_bytes` | `validation` | 16,384 | canonical patch bytes |
| `traversal_nodes` | `compilation` | 10,000 | omitted |
| `traversal_depth` | `compilation` | 48 | omitted |
| `result_json_nodes` | `compilation` | 10,000 | omitted |
| `result_json_depth` | `compilation` | 48 | omitted |
| `result_config_bytes` | `compilation` | 55,000 | resulting bytes |
| `config_growth_bytes` | `compilation` | 16,384 | growth bytes |

`observed` is omitted where the bounded walk stops at the limit and the true
total is not known. Omitting a count is safer than reporting one that is not
true. The canonical patch nests each value two levels deeper and sums nodes
across operations, so `patch_json_*` can refuse a patch whose values each pass
`value_json_*`. At the MCP boundary, the tool input schema already refuses more
than 16 operations or a path longer than 1,024 characters. The compiler
diagnostics are defense in depth for direct service callers. `traversal_depth`
cannot be reached through validated input.

Only this closed set of constraint and stage pairs is projected, together with
risk-analysis refusals, which name their rule and structural card path
(HAMCP-337), and the pre-read, planning and artifact bounds in **Dashboard
size ceiling and plan-store bounds (HAMCP-548)** below. All other failures
keep their prior details, `{"reason": <code>}`. That includes malformed
patches, an empty patch, missing paths, other raw-evidence refusals, and the
other planning bounds: semantic diff, approval projection and plan
persistence. HAMCP-143 did not change capacity.

Every other bound remains: 16 operations; 8,192 bytes per value; 16,384 bytes
for each of the patch, growth and semantic diff; 55,000 bytes for raw/result
configuration (40,000 before HAMCP-548); 131,072 bytes for complete approval
projection; and 262,144 bytes for the artifact. Pointer and JSON depth/node
bounds remain unchanged. An
under-limit leaf count does not bypass another limit or execution check. Clients
must not silently split or reorder a patch to evade these bounds.

The complete approval binding, stale/provider checks, one-dispatch ownership,
exact readback and truthful uncertain-result recovery remain unchanged. The
provider read/save interval is non-atomic. Restoration requires its own exact
plan and approval; automatic rollback is unavailable. Reverting the source
limit does not establish compatibility of larger new plans with an older
binary, so binary downgrade alone is not a proven recovery procedure.

Regression coverage includes the retained fixture through simulated approval,
apply, duplicate suppression and exact restoration; 256-leaf approval/apply;
257-and-larger safe refusal; and preservation of the existing bounds. Synthetic
tests do not establish deployed acceptance or actual browser rendering.

### Dashboard size ceiling and plan-store bounds (HAMCP-548)

The raw and result configuration caps are both 55,000 bytes (2.12.0 decision
sheet item A2, approved by Josh as relayed by the architect, 2026-11-28). The
262,144-byte artifact bound is unchanged.

What the cap guarantees: a dashboard the cap admits reads back under the
default 60,000-byte MCP response, with about 1,300 bytes to spare over the
largest read reply measured. Plan creation still refuses a result whose
read-back would exceed the configured response limit (HAMCP-273), so a lower
configured limit refuses by name before any write.

What it does not guarantee: the plan artifact holds the pre-read
configuration, the result and the risk evidence. On a dashboard at the cap
that carries all 256 allowed action findings, one plan that replaces a lot of
content can exceed the artifact bound. It is refused at plan time, by name,
before any write, and the same change made as two plans goes through. Each of
the two is approved on its own; a client still must not split a patch
silently (see above). At the
measured shapes (a sections view with its action cards four stacks deep, and
a card view with them six stacks deep), a one-field edit stores for every
kind of finding measured, and a pair of 6,000-byte replacements stores for
every kind that leaves room for one. A single larger plan can be refused. How
much fits depends on the kind of finding; there is no fixed worst kind. The
kind with the largest findings measured (a 43-character action name) leaves
room for less than a 6,000-byte pair under the cap, and the largest pair that
fits stores: the cap binds first. Kinds with smaller findings leave more room,
and the largest change that fits is refused, by the artifact bound or first
by the 16,384-byte patch bound.

A dashboard with more than 256 risk findings cannot be changed through
Engineering at all, even to rename a view. It refuses by name
(`risk_evidence_findings`) before any write. HAMCP-554 tracks a design so that
unchanged findings stop blocking an unrelated edit.

The artifact bounds are measured at plan time on the exact envelope the store
writes, before any artifact exists. Each refuses with the public error
`CONFIGURATION_VALIDATION_FAILED`, `details.reason =
"dashboard_artifact_storage_error"`, and the observed size:

| `constraint` | `stage` | `limit` | `observed` |
| --- | --- | --- | --- |
| `artifact_json_nodes` | `artifact` | 10,000 | artifact JSON nodes |
| `artifact_json_depth` | `artifact` | 48 | artifact JSON depth |
| `artifact_bytes` | `artifact` | 262,144 | canonical artifact bytes |

When both JSON bounds are exceeded, the node bound is reported. Before
HAMCP-548 these refused as `CHANGE_PLAN_STORAGE_ERROR`, a retryable storage
error with no size, and a payload over the node bound escaped as an uncaught
error while the plan hashed it. They are properties of the plan, so a retry
cannot succeed; the public code is now the non-retryable
`CONFIGURATION_VALIDATION_FAILED`. Any other failure while hashing still
refuses as `CHANGE_PLAN_STORAGE_ERROR`, and the store keeps its own checks.

When the planner's own JSON walk hits the node or depth bound, the refusal
keeps `details.reason = "invalid_dashboard_patch"` and names `constraint`
(`planning_json_nodes` or `planning_json_depth`), `stage` (`planning`) and
`limit`. The planner does not measure the count, so `observed` is omitted, as
everywhere in this contract, and `"observed_status":
"not_measured_at_plan_time"` says so. Measuring it needs a planner change that
is not part of HAMCP-548.

The three pre-read bounds also refuse by name (approved by Josh as relayed by
the architect, 2026-11-28). A dashboard read over one of them refuses before
any plan exists, with the public error `CONFIGURATION_VALIDATION_FAILED`,
`details.reason = "invalid_raw_dashboard_evidence"`, and the observed size:

| `constraint` | `stage` | `limit` | `observed` |
| --- | --- | --- | --- |
| `raw_config_bytes` | `preread` | 55,000 | bytes of the canonical, ASCII-escaped configuration JSON (the form `config_hash` is computed over) |
| `raw_json_nodes` | `preread` | 10,000 | configuration JSON nodes |
| `raw_json_depth` | `preread` | 48 | configuration JSON depth |

The node and depth counts are measured only after the bounded walk has
refused, on the configuration the provider already returned, so a dashboard
within the bounds is checked exactly as before. When both JSON bounds are
exceeded, the node bound is reported. Before HAMCP-548 these refused as
`{"reason": "invalid_raw_dashboard_evidence"}` with no size or limit. Every
other raw-evidence refusal, including a configuration that is not exact JSON
data (a non-finite number, a non-string key, a shared or cyclic container),
keeps that unnamed form.

As with HAMCP-143, reverting the cap does not establish that plans created
under the larger cap work with an older binary, so binary downgrade alone is
not a proven recovery procedure.

Regression coverage (`tests/test_hamcp548_dashboard_ceiling.py`) includes both
caps and the unchanged artifact bound; a dashboard at the cap planned through
the reviewed provider at the default response limit; each artifact bound at,
one over and one under its limit, with the observed value; the exact byte
bound on non-ASCII text; the store's own unnamed refusal kept as defense in
depth; the planning bounds without `observed`; every other dashboard error
kind mapped as before; each pre-read bound at its limit and over it, with the
observed value; the pre-read refusals that stay unnamed; and, at the stated
shapes with all 256 findings, the one-field edit, the 6,000-byte pair, the
change that goes through as two plans, the kind where the cap binds first,
the kind the store refuses, and the 257-finding refusal.

## Canonical operational provider identity

Inventory, configuration, planning, approval, F3 locks, dispatch, and readback
use one immutable provider identity. It binds the compiled release entry,
upstream identity and version, protocol, source and image, exact catalog,
dashboard attestation and constraints, exact getter and setter contracts,
provider generation, fresh-session validation model, target storage identity,
and baseline configuration hashes. Lifecycle health and version strings cannot
be reconstructed into dashboard write authority.

The getter may remain usable when setter authority is unavailable. In that
state its bounded read metadata carries no actionable dashboard provider
identity, and governed planning fails before approval or setter dispatch.

## Exact provider evidence boundary

Superseded for the governed write by **Native Core save (HAMCP-641)** above: the
one send is Core `lovelace/config/save` with exactly `type`, `url_path` and
`config`, with no config hash and no best-practices receipt. The text below
describes the retired `ha-mcp` setter and is kept for the pre-641 record.

The sole mutating invocation is exact `ha_config_set_dashboard` with:

- exact `url_path`;
- the locally compiled full `config`;
- the immediately reread upstream `config_hash`;
- `MandatoryBPS=false`;
- `return_screenshot=false`; and
- an ephemeral best-practices receipt only when the reviewed upstream contract
  requires it.

The receipt is acquired only through fixed
`ha_get_skill_guide(skill="home-assistant-best-practices",
file="references/dashboard-guide.md")`. It is untrusted public read evidence,
not authorization. It is never persisted, logged, audited, or returned.

Caller Python, generated Python, metadata fields, title, icon, sidebar/admin
settings, `view_path`, screenshots, resources, unknown arguments, and repeated
setter invocation are prohibited. Provider success is evidence only and never
establishes verified success by itself.

## Non-atomic operator policy

The upstream implementation reads and validates `config_hash`, then performs a
separate save. Home Assistant does not provide an authoritative compare-and-save
or a lock covering every dashboard writer. Engineering's exclusive
`dashboard:<url_path>` lock coordinates Engineering operations only.

The operation is therefore explicitly `operator_accepted_non_atomic` and is
permitted only under this operating condition:

> Do not edit the target dashboard in Home Assistant UI or through another
> client while the approved Engineering task is executing.

The approver sees this condition and the residual lost-update risk. Exact
readback detects a conflicting final state but cannot detect an external edit
that was overwritten inside the read/save window when the final state happens
to equal the approved result. The server must never claim atomicity.

## F3 authority and locking

Persisted plan, approval, task, and F3 records remain authorization authority.
The immutable private dashboard artifact is hash-bound to the plan and is
revalidated before use. Missing, malformed, substituted, or tampered artifacts
fail closed before dispatch.

The operation requests:

- exclusive `dashboard:<url_path>` resource lock;
- shared `home_assistant:core` availability lock; and
- shared canonical `addon:ha_mcp` provider lock. Governed restart of the exact
  installed add-on retains its exact-slug lock and also takes this canonical
  provider lock exclusively, so a prefixed Supervisor slug cannot bypass
  dashboard-write exclusion.

Preflight while holding those locks repeats the exact inventory/configuration
read, compatibility-entry and provider checks, storage identity proof, and both
upstream and Engineering hash comparisons. Stale state prevents durable intent
and produces zero setter calls.

Durable dispatch intent is written before the setter call. Once intent exists,
timeout, transport loss, invalid provider response, or process loss is treated
as possibly dispatched. The setter is never retried. Recovery reacquires the
locks and performs readback only.

## Verification and outcomes

Verified success requires an exact complete reread proving:

- the same single storage-mode target;
- full configuration equality with the approved compiled result;
- the expected upstream and Engineering hashes;
- every declared patch effect; and
- no undeclared change.

A lost provider response followed by matching readback may become
`succeeded_verified`. A stale preflight is `failed_pre_dispatch` with no write.
An upstream failure after intent, incomplete readback, or a mismatching result
is reported as failed-post-dispatch or manual-review-required according to the
existing F3 state machine. None of those outcomes permits redispatch.

Rollback is unavailable. The upstream best-effort backup is not governed
rollback authority. Recovery is exact readback and classification only.

## Audit and observability

Audit and telemetry distinguish dashboard preread, save dispatch (before
HAMCP-641 also the best-practices read), and verification. Bounded records may include the operation, target
hash, compatibility entry, upstream identity/version, provider, dispatch
count/status, result category, verification status, and fallback count.

They must not contain raw configurations, changed values, best-practices keys,
unrestricted provider payloads or exception strings, tokens, or credentials.
Fallback must remain `none` and direct Home Assistant mutation is prohibited.

## Explicit exclusions

This contract does not authorize:

- dashboard creation or deletion;
- resource creation, update, or deletion;
- dashboard registry metadata, title, icon, sidebar, or admin-setting writes;
- screenshots or rendering;
- YAML-mode dashboards;
- arbitrary full-replacement proposals;
- Python or any caller-supplied executable transform;
- service calls, physical actions, reloads, or restarts;
- cross-dashboard transactions; or
- rollback.

Each is a separate product and security decision.

## Acceptance invariants

Acceptance must prove the positive path and the safety boundary:

- exact 8.1.1, 8.2.0, and 8.4.1 admission, one setter call, exact reread, and
  verified result;
- stale hash, missing target, YAML target, schema drift, contract drift,
  unreviewed release, invalid patch, and artifact tamper all fail closed;
- no setter dispatch occurs before durable intent;
- no setter redispatch occurs after any possibly-dispatched outcome;
- restart/recovery uses readback only;
- the setter and guide are absent from normal dynamic delegation;
- existing dashboard reads and admitted delegated reads remain unchanged; and
- stable v1, provider routing, zero fallback, approval authority, and unrelated
  F3 semantics remain unchanged.

## Historical decision record

Beta 17's deferral remains the accurate record of why this operation was not
previously executable. The 2026-08-08 decision changes only the conclusion that
atomic external-writer exclusion is mandatory: for this bounded home-scale
operation, Josh accepts the documented residual risk and operator condition.
