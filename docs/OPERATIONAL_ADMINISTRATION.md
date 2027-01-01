# Governed operational administration

Version: `2.2.0-beta.15`

HAMCP-089 extends the current source with a fifth proposal path for one exact
governed `input_boolean` state. Its direct-provider, approval, dispatch,
readback, no-redispatch, and reverse-change boundaries are specified in
[`HAMCP_089_EXACT_HELPER_STATE.md`](HAMCP_089_EXACT_HELPER_STATE.md). This does
not alter the four upstream operational-provider contracts documented below.

Beta 15 binds exact 8.0.0 add-on detail to its reviewed structured lifecycle
response envelope and projects only the identity needed for restart planning.
Beta 14's model-aware catalog validator remains authoritative. Supported
operations, arguments, approval, plan hashing, dispatch, verification,
reconciliation, and fallback do not change. A valid probe may reach the
existing proposal-only persistence boundary; invalid catalog, response, or
identity evidence stops before persistence, and planning dispatches nothing.
Beta 13's secure dependency pins and strict audit remain unchanged.

## Native reload, restart and backup (HAMCP-644, release 2.16.0)

Reload of one reviewed domain, Home Assistant restart and full-backup create
no longer use ha-mcp. The sections below that name `ha_reload_core`,
`ha_restart` and `ha_manage_backup` describe the earlier providers; they still
document the persisted plan shapes the upgrade must recognise, but nothing in
this build dispatches them. Their provider identity is the code-owned
`direct_home_assistant_operational` provider (contract
`direct-ha-operational-v1`, slug `home-assistant-core`), constructed like the
direct helper-state provider: there is no release registry, catalog, add-on
inventory or `ha_get_app` read behind it.

Core's own WebSocket API receives one closed payload per operation:

| Operation | Payload |
| --- | --- |
| reload | `call_service` `<domain>.reload` for `automation`, `script`, `input_boolean` or `input_number`; no service data, no target, no `entry_id` |
| Home Assistant restart | `call_service` `homeassistant.restart`; no service data |
| full backup | `backup/generate` to one local agent (`hassio.local` when present, else `backup.local`), Home Assistant only, no database; the password is Core's own default backup password (HAMCP-644 does not accept or invent one) |

Dispatch order is the same at every send: all reads and payload decisions
first; `before_dispatch`, whose failure propagates and proves nothing was sent;
`mark_provider_send()` at the send boundary; then one send, never retried. A
failure after that boundary that is not a Core response is
`indeterminate_dispatch`; a Core response that refuses is
`operation_rejected`. A client that proves the frame was never written is a
`permission_failure` with nothing dispatched.

### Home Assistant restart verification (HAMCP-644, D24)

Core 2026.12.0 never answers the restart call (its stop handler runs inside
the call), so a Core response is neither expected nor required. A native
restart is `verified` only when all of these hold:

1. the send is confirmed: a send time was recorded when the one dispatch was
   handed to the Core connection, or a Core response arrived. The durable
   intent alone proves authorization, not the send, so a crash after the
   intent, or a connection that failed before the call, is never a confirmed
   send;
2. an outage was observed after the dispatch and inside the plan's restart
   deadline, then Core reconnected;
3. Core's own logbook holds one `homeassistant` entry with message `started`
   and no `entity_id`, dated after the send and no later than the deadline;
4. the Core identity read is unchanged and the configuration validates.

The start entry comes from one bounded, read-only, unfiltered GET of the
registered `/logbook` route per verification poll. It is never retried and
never falls back. The window opens at the recorded send time (kept in memory
and persisted with the task), not at the earlier intent, so an entry written
between the intent and the send cannot count. The recorded time is taken from
the frame-written signal: the Core WebSocket client marks it directly after the
command frame is written, so a connection that fails before the frame leaves
records no send time and the restart stays unverified. The signal does not
prove that Core received the frame. A native restart does not compare the
upstream version, the upstream catalog or the registered and delegated tool
counts (both derive from the catalog) at any point, so removing, quarantining
or losing every delegated tool neither blocks its preflight nor holds its
verification pending; it still compares Engineering's own version, build and
Engineering tool count, Core identity, configuration validity and storage
health.

Two to five start entries in the window count as found using the
earliest. More than five start entries, more than 2000 logbook entries, a
non-list reply, a non-object entry, a matching entry whose `when` does not
parse as an aware timestamp, a missing window, or a transport failure is
`unverified`: the plan stays `pending` with `restart_evidence` mismatched,
never a false pass. A busy logbook window therefore delays verification
rather than weakening it. This was proven on one restart of a default
install (Core 2026.12.0, `scripts/core_operational_local.py`).

Since 2.21.0 the add-on restart is native too (HAMCP-860). A new plan for
`restart_addon`, or for `restart_self_addon` when the target is Engineering
itself, goes through Supervisor (`direct_supervisor_addon_lifecycle`), whatever
ha-mcp address is configured. Verification reads the add-on from Supervisor:
another add-on must be started again with unchanged identity and version after
Supervisor acknowledged the restart (`provider_acknowledgement`); Engineering
must show a new process (`process_identity`). These two names are internal. No
reply shows them for a restart that this version made; see
[Where the result is read](#where-the-result-is-read). Neither proof needs an ha-mcp
catalog.
The health of the plan store is not part of another add-on's proof: with a damaged
store the restart counts as proven, its result does not name the damage, and
`get_server_health` shows it in `governance.storage_status` (`degraded`) after a
health collection that succeeded. While the check of the stored records after a
start still runs, `governance.status` can be `pending` and that field is `null`. Only a
store that is in error, or that gives no usable status, keeps the restart
pending with `governance_storage` mismatched, and it is never sent again
(HAMCP-959). A listing of a plan folder that failed puts the store in error until
a listing works again (HAMCP-920). The audit log is no condition for another add-on;
Engineering's own restart needs a healthy plan store, healthy audit storage and no
failed audit write.

Since 2.21.0 the ha-mcp provider is deleted (HAMCP-898). A plan that an older
version made with it still loads, but approve and apply refuse it before anything
is sent. One that was already sent ends in manual review and is not read back.
The paragraphs below about the reviewed upstream add-on, its endpoint binding and
the ha-mcp tool contracts describe earlier versions; they explain what the stored
records hold.

Upgrade note: a plan written before this build that was never dispatched for
reload, restart or backup carries ha-mcp provider evidence. It fails closed at
preflight (it cannot match native evidence) and must be re-planned. Until 2.20
plans that already dispatched kept their recorded evidence and recovered
normally; since 2.21.0 they end in manual review as described above.

### Where the result is read

Since 2.2.0-beta.20 the F3 engine carries out every new backup, reload and restart as a
durable task. Its result is in `get_execution_task`:

| `state` | Meaning |
| --- | --- |
| `succeeded_verified` | Sent once and confirmed. `verification_summary.status` is `verified`, and `get_change_plan` then has `status: applied`. |
| `observing` | Sent, no result yet. Engineering only reads, until `f3_children[0].evidence_deadline`: 15 minutes after the send for a reload, 30 minutes for a restart, 24 hours for a backup. |
| `manual_review_required` | Not confirmed in time; `manual_review_reason` is `f3_sequence_incomplete`. It is not sent again. |
| `failed_post_dispatch` | The send was recorded, and then it was refused or the check afterwards failed. It is not sent again. If `terminal_outcome` is `failed_after_intent_not_dispatched`, the call provably never went out. |
| `failed_pre_dispatch` | Nothing was sent. The reason is in `verification_summary.pre_dispatch_refusal.error_code`. |

`f3_children[0].dispatch_count` is 0 or 1. It counts the recorded intent to send, which
is saved just before the send.

The task keeps the evidence of its check only as a hash. So no reply shows how a restart
was proven, the old and the new process, or the observed outage, and a restart or reload
that was not confirmed does not say which check was missing. In `get_change_plan`,
`operational.verification.status` stays `not_run`, and `restart_dispatch_confirmed` and
`expected_disruption_observed` in `operational.dispatch` stay false, also after a
confirmed restart. `authoritative_verification_field` in the same reply names the right
place, `execution_task.verification_summary`.

Records of an operation that an earlier version sent can still hold their old result in
`operational.verification`. Where a section below names `operational.verification.evidence`,
`verification_pending` or `verification_failed`, it describes those records.

## Beta 11 bounded restart reconciliation

Restart recovery uses the durable task's persisted
`maximum_post_dispatch_deadline`; a historical plan without a task derives the
deadline from its persisted dispatch time plus the existing maximum interval.
Neither deadline is reset or extended at startup. Missing trustworthy dispatch
time and expired deadlines terminalize locally with bounded manual-review
evidence and no Core, Supervisor, or provider probe.

Unchanged eligible readback attempts persist an increasing capped schedule of
one, two, five, then fifteen minutes, never beyond the deadline. Attempt count,
last attempt, next attempt, backoff and deadline survive rehydration. Cheap
persisted eligibility checks, bounded batches and timeouts, and task-level
single flight prevent overlapping work and retry storms. This recovery path is
readback-only and cannot dispatch or redispatch a restart.

The accepted 2.1A lifecycle retains four public proposal tools:
`create_backup_plan`, `create_reload_plan`, `create_addon_restart_plan`, and
`create_home_assistant_restart_plan`. HAMCP-644 adds a fifth,
`create_config_entry_reload_plan` (see below). All five reuse
`get_change_plan`, `list_change_plans`, `approve_change_plan`, and
`apply_change_plan`. Planning, approval, dispatch, and verification remain
separate lifecycle steps.

## F2 policy and approval boundary

Version `2.2.0-beta.6` binds one deterministic `f2-v1` policy decision to every
new operational plan. Full backup and controlled approved-domain reload are
`standard_admin`. Exact add-on restart and Home Assistant restart are
`elevated_admin`; they require plan approval followed by a separate
elevated-risk acknowledgement from the same Home Assistant administrator.
This is not two-person control.

The policy snapshot independently records risk delta and physical consequence.
It is recomputed before approval and immediately before dispatch. Missing,
mismatched, authority-v2, prohibited, expired, rejected, or incomplete approval
evidence cannot create a task or reach a provider. F2 does not add another
operational action, provider, fallback, or verification contract.

Beta 9 restores read-only compatibility for the real contract-v2 Beta 6
prohibited record whose legacy lifecycle was changed by same-target
supersession. Source-generated historical fixtures prove that prepared
contract-v2 operations are not dispatch evidence. The record remains terminal
and absent from operational approval queues, rehydration scans, and handoff
authorization work. No stored plan, approval, event, task, or timestamp is
migrated, and contradictory records fail closed.

Plan inventory contains a per-record governance projection failure without
hiding other valid records. Each bounded failure item carries only its opaque
plan ID and error code. Health assigns those records to the fail-closed
`projection_failed` policy bucket, warns explicitly, and keeps policy-class
accounting equal to the loaded plan total. Systemic storage failures remain
top-level failures and are not converted to partial success.

Beta 10 adds a separate exact compatibility profile for Beta 6 contract-v1
legacy `update_automation` plans that expired without authority or execution.
Only the two complete source-generated event sequences are recognized. The
profile creates no approval, task, provider, retry, or recovery work and does
not globally treat expiry as non-execution evidence. Detail, listing, health,
startup, Ingress, and handoff reads preserve the stored bytes.

## Durable execution tasks

Version `2.2.0-beta.6` keeps every change plan immutable and hash-stable while
recording mutable apply and recovery facts in one separate execution task.
External approval remains a separate exact-hash authority. The task retains a
bounded non-principal reference to the consumed authority-v3 bundle for audit
and recovery, but task state never replaces or grants approval.

For a newly executed plan, `apply_change_plan` creates or reuses one task before
preflight and returns its `task_id`, state, and reuse status additively. The
task repository enforces one owner for the exact plan and execution intent.
Duplicate or reconnecting apply calls therefore return the same task or
`already_applied`; they cannot create another provider dispatch opportunity.
Historical plans without tasks remain readable as legacy records and receive
no fabricated execution evidence.

Operators can use:

- `get_execution_task` for the bounded event history, verification summary,
  plan reference, current state, and terminal outcome;
- `list_execution_tasks` for bounded exact state, outcome, or plan filters; and
- `cancel_execution_task` only while a task is still durably pre-dispatch.

Cancellation is not rollback or compensation. After `dispatch_attempted`,
cancellation returns `cancellation_not_permitted_after_dispatch` and existing
operation-specific readback continues. An unresolved dispatched task retains
its original immutable first-dispatch deadline. It becomes
`manual_review_required` after 24 hours and is never redispatched.

Tasks use `execution-tasks-v1`, outside the legacy plan namespaces. Each atomic
JSON envelope contains the materialized task and its ordered append-only logical
events. Startup validates that event history against the materialized record.
Unreadable or contradictory authority fails closed; it is never silently
repaired into another dispatch opportunity. Completed tasks follow the existing
90-day governance retention.

A provider response and a later verified outcome are separate evidence. If the
original provider invocation is interrupted by Engineering self-restart,
startup readback may verify the operation while the task retains
`response_received=false` and no `provider_response_recorded` event. Readback,
process-identity change, and reconciliation never manufacture response timing.

The Beta 7 correction applies that same contract to configuration providers.
An HTTP response or WebSocket frame is affirmative receipt evidence whether it
is a success, an empty success, or a bounded provider error; the durable attempt
records `response_received=true` and a timestamp before readback. A timeout,
connection failure, or interruption with no known response remains false.
Provider success and semantic desired-state verification remain independent,
and no response body is stored.

Operation-specific `apply_attempts` includes eligible initial applies and
durable duplicate applies. `no_blind_redispatch_preventions` includes the
durable duplicate-prevention evidence. Both counters reconcile distinct
persisted invocations across legacy plan events and durable task events:
matching request IDs count once, different request IDs count separately, and
anonymous legacy evidence counts separately only before task creation.
Rehydrating health does not increment either counter.

The dispatch counters of each operation (`dispatch_attempts`,
`dispatch_successes`, `pre_dispatch_failures`, `post_dispatch_failures`) and
`backup_applies_attempted` count plans applied before F3 from their plan
records and F3 plans from their F3 task (HAMCP-873). For an F3 plan an attempt
is a change that was sent or may have been sent, a success is a recorded
provider response that was not a refusal, and a failure counts as post-dispatch
when something was or may have been sent. A lost response is therefore an
attempt without a success, also when readback later verified the result.
`counter_sources.dispatch` says what the counters cover:
`legacy_plans_and_f3_tasks`, `legacy_plans_only` without an F3 runtime, or
`legacy_plans_only_f3_unavailable` when the F3 tasks could not be read; the
counters are then too low, not zero by evidence. A provider's refusal is never
a dispatch success, also when readback then found the wanted state.
`verification_failures` still counts plan records with the status
`verification_failed`. An F3 plan gets that status when its task needs a manual
review, not when readback found a mismatch: that plan is `failed`.
`last_failure_category` and `last_operational_failure_category` stay empty for
F3 plans.

Startup first rehydrates task authority without provider actions, then invokes
the existing bounded operational reconciler for eligible dispatched plans.
That reconciler remains readback-only. Pre-dispatch tasks are not automatically
dispatched; a later exact apply must revalidate plan and approval authority.
Provider acknowledgement alone is not verified success: backup, reload,
Engineering self-restart, reviewed upstream restart, other add-on restart, and
Home Assistant restart retain their existing verification contracts.

The E1 update/recovery preflight package is not part of this operational
lifecycle. Its `ready_for_governed_planning` result is advisory only and cannot
create a plan, consume approval, create an execution task, select a provider,
dispatch an operation, or alter reconciliation.

## Backup contract

The only reachable operation is an internally constructed call to the exact
reviewed `ha_manage_backup` contract:

```json
{"scope":"snapshot","action":"create","name":"<bounded Engineering value>"}
```

Both compiled `ha-mcp` 7.14.1 and 7.14.2 releases carry the same exact tool
contract. The provider requires the reviewed server identity, release,
protocol, the complete reviewed tool name set, and all five
`ha_manage_backup` fingerprints. Unknown releases, a missing, duplicate,
additional or unreviewed tool, or `ha_manage_backup` drift fail closed.
Descriptor drift on a reviewed tool the provider does not dispatch is
recorded in provider health (`catalog_admission`) and is not a rejection
(HAMCP-436). The mixed upstream tool is not
reclassified or generically registered. Restore, delete, list, download,
retention, credentials, arbitrary selections, provider arguments, service
calls, and direct-Home-Assistant fallback are unreachable.

The direct Supervisor alternative was rejected because it would create a
second administrative authority and permission boundary. Reusing the existing
secret-bearing upstream endpoint keeps one exact reviewed provider contract.
Independent verification does not trust the provider response: Engineering
reads Home Assistant `backup/info` through its existing authenticated
WebSocket client.

The reviewed upstream snapshot-create implementation creates one local
configuration and add-on archive when supervised. It sets
`include_homeassistant=true`, `include_all_addons=true` for the local
Supervisor agent, and `include_database=false`. Dev1 therefore must not
describe this as a recorder-database backup or claim archive-content integrity.
The upstream implementation requires the existing Home Assistant default
backup password but Engineering neither accepts nor handles encryption
material.

## Shared lifecycle and exact-once boundary

`create_backup_plan` checks the exact provider, reads a bounded baseline
inventory, normalizes a safe name, records medium infrastructure risk,
persists a contract-v3 immutable plan, and performs no write.

An external Home Assistant administrator must approve the exact plan and policy
hashes through the existing Ingress authority. Full backup is
`standard_admin`; one plan approval is required. Immediately before dispatch,
`apply_change_plan` checks the hashes, complete one-time bundle, expiration,
provider contract, Home Assistant inventory, durable task ownership, and
global one-backup lock. A changed baseline is stale and requires a new plan.

The durable task is created or reused before approval consumption. Dispatch
evidence, approval consumption, request identity, and attempt number are then
persisted in the plan lifecycle before the provider call and projected to that
same task. An interruption can leave an incomplete projection but cannot leave
consumed approval without a reserved task owner. Exactly one dispatch is
permitted. A definitive permission, rejection,
or operation-failure response is terminal.
When transport loss or timeout means dispatch may have occurred, the plan
becomes `verification_required`; later calls resume readback only and never
send another create request. Restart recovery applies the same rule.

Call-time catalog validation is a pre-dispatch boundary. If the required tool
is removed, its reviewed input, annotation, output, or runtime contract
changes, the wider catalog drifts, or the upstream version becomes unreviewed,
the shared transport preserves the typed validator result. Public apply returns
bounded `backup_provider_unavailable` evidence with the precise failure
category, `failure_stage=pre_dispatch`,
`provider_dispatch_occurred=false`, `backup_creation_attempted=false`, and
zero fallback. Approval is not consumed. Restore exact provider evidence and
replan rather than treating the result as failed backup creation.

Provider health owns one failure count for the precise validation category.
Governance owns the plan lifecycle record, one audit event, and public error
mapping. The transport only preserves the typed boundary and does not count a
second generic provider failure.

Verification requires exactly one newly observed backup outside the approved
baseline, the exact requested name, a date in the bounded apply window,
`state=idle`, a completed last-action event, a matching identifier where
available, readable inventory, and a positive size when reported. The evidence
separates operation completion, inventory readback, and
`archive_integrity_validated=false`.

Backup deletion is destructive and out of scope, so
`rollback_available=false`. A global lock is intentional because Home
Assistant backup creation is not safely concurrent.

## Beta 2 reload and restart contracts

The exact reviewed upstream tools remain classified as mixed or high-risk and
are never registered generically. Engineering-owned wrappers construct only:

- `ha_reload_core(target=<one reviewed plural target>)`, with no `entry_id`;
- `ha_manage_addon(slug=<exact planned slug>, action="restart")`;
- `ha_restart(confirm=true)`.

Every wrapper requires exact server identity, reviewed 7.14.1 or 7.14.2
release, protocol, the complete reviewed tool name set (and its reviewed order
where the release pins one), and per-tool input, description, annotation,
output, and runtime fingerprints for the tools the operation dispatches and
the reviewed versioned add-on tools. Descriptor drift on any other reviewed
tool, such as the `ha_config_set_helper` rewrite by the `ha_mcp_tools`
component on 9.2.0, is recorded in provider health (`catalog_admission`) and
is not a rejection (HAMCP-436). Start, stop, install, uninstall, update,
configuration mutation, proxy calls, arbitrary provider arguments,
`reload_all`, and generic service calls remain unreachable. Config-entry
reload is reachable only through `create_config_entry_reload_plan`. There is no fallback.

`create_reload_plan` accepts only `automation`, `script`, `input_boolean`, or
`input_number`. Planning checks the exact service, reads the selected domain,
and runs the same strict full configuration validation used by `check_config`.
Apply repeats validation and service discovery immediately before dispatch.
Verification requires Home Assistant connectivity, valid configuration, the
exact service, and a readable domain state inventory. An empty domain is valid
when the inventory itself is readable.

`create_config_entry_reload_plan` (HAMCP-644, D22) takes one exact config entry
id (alphanumeric, 20 to 40 characters; Core mints upper-case ULIDs, older entries lowercase uuid hex: `^[A-Za-z0-9]{20,40}$`) and, after
approval, sends exactly one `homeassistant.reload_config_entry` call with that
`entry_id` and no other service data. Planning reads the entry
(`config_entries/get_single`) and refuses an unknown entry, a disabled entry,
and an ignored entry. The plan binds the entry id, its integration domain, its
source and the exact service; the entry's state and title are shown as
informational baseline only and are not part of the bound identity. Verification
reads the entry back: `loaded` is verified, `setup_in_progress` and
`setup_retry` stay pending, every other state fails, and a removed entry fails.
The call is never repeated after dispatch. Without the native operational
provider the tool refuses with `provider_unavailable`. Core behavior facts come
from the 2026.11.3 source; 2026.12.0 source was not available when this was
written.

`create_addon_restart_plan` binds approval to one installed add-on slug, name,
version, state, and exact provider contract. Apply rejects changed identity.
Verification requires the exact slug, name, unchanged version, running state,
and restart evidence beyond merely observing a running add-on.

The Engineering add-on resolves its own authoritative installed identity from
Supervisor's caller-relative `/addons/self/info` endpoint with the existing
injected add-on token. Supervisor may prefix an installed slug with its
repository identifier, so the MCP server ID, source add-on slug, display name,
entity ID, and prefix/suffix guesses are not self-identity evidence. Planning
strictly decodes bounded self metadata, then requires the requested slug and
the exact reviewed installed-add-on read to agree with that identity.
Unavailable, malformed, incomplete, or conflicting self evidence fails closed;
the possible self target cannot silently become an ordinary add-on.

New plans persist the requested and resolved slug, name, version, repository
identifier when present, identity source, authoritative-self decision, and
target class. Apply-time revalidation must reproduce that evidence. A proven
self-restart is verified after startup by a changed persisted
process-instance identity, exact add-on readback, restored runtime identity,
healthy governance storage, and available audit continuity. The reviewed
upstream add-on is not recognized from the source slug `ha_mcp`, a repository
prefix, display name, or version. The configured MCP endpoint host is compared
with the documented Supervisor DNS form of every complete slug returned by the
exact installed-add-on inventory. Exactly one full-slug match, plus MCP
discovery and exact reviewed admission over that endpoint, binds the installed
target to the admitted provider. An IP address, external alias, absent match,
or colliding match cannot establish that identity and fails closed. The bound
target must regain exact identity, version, protocol, catalog, compatibility
admission, and zero fallback before success. Other add-ons require exact
provider completion evidence.

Repository-prefixed installations are supported without parsing or guessing
the repository prefix. A historical plan is never reclassified; if its stored
target class conflicts with the current authoritative binding, apply fails
before dispatch and a fresh plan is required.

The check of an add-on restart uses one of two kinds of proof. A restart that is sent
now runs as an execution task, and its replies do not show the kind: the result is in
`get_execution_task`, and `operational.verification.status` in `get_change_plan` stays
`not_run`. An older restart plan that holds its verification itself, and not in an
execution task, shows it as `operational.verification.evidence.restart_proof`:

- `process_identity` requires a changed Engineering process instance plus the
  complete self-restart readback contract; and
- `provider_acknowledgement` means the exact other add-on is running with
  unchanged identity after the provider acknowledged the restart. The health of
  the plan store is not part of it. This is weaker evidence and does not
  claim an independently observed process cycle.

A third kind, `upstream_readmission`, was for the ha-mcp add-on. Since 2.21.0 nothing
produces it (HAMCP-898); an old record can still hold it.

Historical records without `restart_proof` remain readable. Verification
evidence is mutable lifecycle evidence and is excluded from the immutable plan
hash.

For an upstream add-on restart, planning, apply-time revalidation, startup
reconciliation, and periodic reconciliation all resolve the same authoritative
binding. Post-dispatch verification compares the fresh complete installed
Supervisor slug, configured endpoint host, identity source, inventory
arguments, reviewed admission, and provider contract with the immutable plan
baseline before evaluating readmission. Temporary inventory or provider
unavailability remains verification-pending. A changed endpoint, bound slug,
ambiguous identity, or conclusive contract mismatch fails verification and
requires a fresh plan. Neither outcome permits redispatch.

`create_home_assistant_restart_plan` captures Home Assistant identity,
Engineering build and tool counts, upstream identity and admission, governance
and audit storage, dependency-index state, and full validation. Apply repeats
validation before the one permitted `ha_restart(confirm=true)` dispatch.
Verification requires the durable dispatch record and observed expected
connection-loss evidence,
Home Assistant recovery and identity, the same Engineering version, build and
Engineering tool count, healthy governance and audit storage, no failed audit
write, post-restart valid configuration, and zero fallback. The native restart
needs Core's own start entry too (HAMCP-644) and no upstream readmission or
catalog. The number of stored plans and the state of the dependency index are
recorded, but they do not decide the result (HAMCP-960, HAMCP-961). Current
connectivity alone never proves a restart.

The paragraph on the upstream add-on, and `ha_restart` and the upstream identity and
admission in the last one, belong to the contract with the ha-mcp provider. For a native
restart, [the four conditions of D24](#home-assistant-restart-verification-hamcp-644-d24)
hold too, and no ha-mcp version, catalog or admission is read. The outage must be seen
between the send and the task's `evidence_deadline`, 30 minutes after the send. If a
condition is still open at the deadline, the task ends as `manual_review_required`. A
later outage does not change that.

### Restart evidence in records from before 2.2.0-beta.20 (Beta 3)

This section describes restarts that a version before 2.2.0-beta.20 sent. For a newer
restart no reply has these fields, the 180-second window or the code
`restart_evidence_window_expired`.

Beta 3 accumulates Home Assistant restart evidence across every bounded
verification attempt. Only a direct Core timeout, connection failure, or
Supervisor proxy 502/503/504 observed after consumed approval and persisted
dispatch and no later than the immutable outage-observation deadline can set
authoritative `outage_observed`. The immediate active-probe budget remains 15
attempts at one-second intervals, approximately 15 seconds. Independently, the
eligibility deadline is calculated exactly once as 180 seconds after the
original persisted dispatch timestamp; startup, periodic, caller-requested,
and process-restart reconciliation cannot recalculate or extend it. Core may
remain reachable during the initial loop and still produce qualified evidence
during later reconciliation, including at `T+60s`. The plan preserves the
earliest and latest unavailable timestamps, observation count, and bounded
evidence sources. Later successful Core identity readback adds
`home_assistant_reconnected=true` and its explicit `reconnected_at` timestamp,
plus identity, validation, runtime, storage, upstream, dependency, and
fallback evidence without replacing the outage.
Dispatch confirmation plus outage plus reconnection are all required; a
provider response or current availability alone remains pending. Since
HAMCP-644 a native restart additionally requires Core's own `started` logbook
entry (see Home Assistant restart verification, D24). No optional
entity such as `sensor.uptime` is part of this contract.

Recovery may complete after the observation deadline or normal plan expiry
when a qualified outage was already persisted before the deadline. Without
that evidence, the window closes as `restart_evidence_window_expired`; a
future unrelated outage cannot verify the old plan. Historical or malformed
records are validated as a complete unit. A bare `outage_observed=true`
without the required consumed approval, dispatch, immutable deadline,
timestamps, count, direct-Core source, and qualified failure category is not
authoritative and cannot satisfy or skip restart verification.
The deadline itself is part of that contract and must exactly equal the
original dispatch time plus 180 seconds. Missing, malformed, shortened, or
widened values are rejected. Once outage evidence qualifies inside the window,
recovery may occur indefinitely later, including after Engineering process
recreation, without another outage or dispatch. `reconnected_at` is authority
only when produced by a successful identity read after the qualified outage;
it is never inferred from acknowledgement, current availability, or the
reconnection boolean alone.

## ha-mcp 9.2.0 lifecycle (HAMCP-401 Phase 1; deleted in 2.21.0)

On ha-mcp 9.2.0 the lifecycle provider is admitted for the same three
governed operations; backup stays held. Each admitted release has its own
reviewed contract row, and that row names the upstream tools the wrappers
dispatch. On 9.2.0 they are:

- `ha_reload_core(target=<one reviewed plural target>)`, with no `entry_id`;
- `ha_manage_app(slug=<exact planned slug>, action="restart")`, with the
  installed-app reads through `ha_get_app`;
- `ha_restart(confirm=true)`. `safe_mode` is never sent.

Every earlier admitted release keeps its `ha_manage_addon` and
`ha_get_addon` names. Engineering never relies on upstream's renamed-tool
redirect. The names come from the last validated release, and the in-session
catalog validator refuses a call whose selected name does not match the
release it reaches. So a 9.2.0 call without a prior governed provider probe is
refused as `catalog_mismatch` before dispatch. A 9.2.0 catalog that carries
only the `ha_*_addon` names is refused as `required_tool_missing`. The
persisted F3 operation label for add-on restart stays `ha_manage_addon`; it
is a logical label, not the dispatched name.

The 9.2.0 response envelope for `ha_reload_core` and `ha_restart` is
evidenced by a real-Core 9.2.0 capture of the shared envelope, from another
tool; not a direct call of `ha_reload_core` or `ha_restart`
(`docs/evidence/hamcp371/s6/run-b-9.2.0-2/out/9.2.0/calls/t-large-services.json`,
one text item whose JSON equals the structured content). All four tools share
the output schema `{"additionalProperties": true, "type": "object"}`. The
`ha_get_app` and `ha_manage_app` envelopes are `source_derived` from ha-mcp
51e3aac7. Live acceptance confirms both.

Home Assistant restart on 9.2.0 is admitted without the app-endpoint binding
that add-on restart uses. The restart dispatch does not prove which ha-mcp
endpoint dispatched it. Verification rests on Engineering's own outage
observation: the direct Core probe described above must observe the outage
after the durable dispatch, and Core must then be read back. A "restart
scheduled" reply that is never followed by an observed outage stays
unverified and is never redispatched.

## Durable reconciliation

Before any action call, one durable task owner exists and immutable dispatch
intent, request ID, attempt count, and approval consumption are committed.
When the provider's answer is lost after that boundary, the task is `observing`
(in a record from before 2.2.0-beta.20: `verification_pending`). That does not
reopen write authority. Startup recovery immediately attempts bounded
readback-only verification, and the background supervisor retries plans that remain pending
every 30 seconds. Each pass is bounded by eligible-plan count and execution
time, isolates per-plan failures, and excludes unapproved, undispatched, and
terminal plans. Concurrent apply and reconciliation share per-plan and exact
operation-target locks.

Automatic startup verification is the normal Engineering self-restart path:
`get_change_plan` is sufficient to retrieve the automatically completed
result. A later `apply_change_plan` may request or resume readback when evidence
is still pending, but it is not required after a successful automatic
reconciliation. Neither startup, periodic, nor caller-requested reconciliation
can invoke an operational provider action or redispatch.

The same rule applies to Home Assistant restart recovery. Repeated apply and a
recreated Engineering process load the cumulative evidence and perform only
new reads. Older records without authoritative persisted Core-outage evidence
are not upgraded from elapsed time or present connectivity.

Success returns the persisted verified result. Pending evidence remains
pending until the deadline of the task, and the task then ends as
`manual_review_required`. A deterministic post-dispatch mismatch ends as
`failed_post_dispatch`. Rollback is unavailable for all four operational
actions.

## Persistence and downgrade behavior

Existing contract-v1 and contract-v2 configuration plans remain in the legacy
governance namespace. Contract-v3 operational plans are written
transactionally under `operational-administration-v3`, including a separate
owned quarantine location for actual corruption. Listing and lookup span both
namespaces deterministically and reject duplicate plan IDs.

Downgrading to exact 2.0.1 with retained `/data` leaves the operational
namespace byte-preserved. Version 2.0.1 neither displays nor processes those
records, but it does not quarantine, modify, or delete them; legacy
configuration plans remain available. Reinstalling 2.1 restores the original
operational records and resumes `verification_required` plans through
readback only.

Operational plans cannot be approved, applied, or recovered while 2.0.1 is
running. Do not manually move operational records into the legacy namespace or
recreate a pending operation during the downgrade. Re-upgrade to 2.1 to resume
recovery.

## Configuration validation foundation

The existing `check_config` tool remains read-only and retains its public
response. Internal configuration governance now uses a reusable strict,
bounded interpreter for the same structured `{result, errors}` evidence.
Malformed, incomplete, invalid, error-bearing, or unavailable responses fail
closed and untrusted text is sanitized.

Backup creation does not require configuration validation. Controlled reload
and Home Assistant restart require a fresh successful check during planning
and again immediately before apply. Evidence distinguishes `valid`, `invalid`,
`unavailable`, and `failed`; no immutable whole-config fingerprint is claimed.
Add-on restart intentionally does not require Home Assistant configuration
validation because it may be needed while Home Assistant configuration is
invalid or unrelated to the add-on problem. It still requires exact installed
add-on identity, reviewed provider availability, hash-bound external approval,
fresh target revalidation, and operation-specific restart verification.

## Audit and health

Operational audit records contain bounded plan, risk, approval, provider,
dispatch, operation-ID, verification, outcome, fallback, and rollback fields.
They exclude tokens, passwords, endpoints, raw provider content, and unbounded
metadata.

Proposal tools use audit `access=proposal` and
`operation_class=proposal`; they are not pure reads even though planning
performs no provider action. Approval and apply remain writes. This compatible
string classification does not change the audit record shape.

`get_server_health.operational_administration` labels its sources:

- plan and outcome counts are persistent governance state;
- active applies are current process state;
- provider request, dispatch, success, failure, and indeterminate counts are
  cumulative process state.

It reports plan type, created and attempted counts, successful, failed,
indeterminate, and verification-failed outcomes, the current global lock, last
success and failure, provider state, zero fallback, and unavailable rollback.

A full health answer over the response size limit can leave this section out.
`response_completeness.retrieval` then names the read that returns it alone:
`get_server_health` with `detail="operational_administration"` (HAMCP-893). The
section keeps its place in the answer, `governance.operational_administration`.
If the section alone is over the limit, `response_completeness.retrieval_note`
says so, and no other read returns the rest.

## Troubleshooting

- `backup_provider_unavailable` before dispatch is potentially retryable after
  the provider recovers; the approval remains unconsumed.
- `stale_target_state` means provider evidence or inventory changed; create a
  new plan rather than forcing the old approval.
- A backup, reload or restart that was sent does not answer with an error code for its
  result. Read the task's `state`, as described in
  [Where the result is read](#where-the-result-is-read):
  - `observing`: sent, and only reading may continue. Do not create or approve a
    replacement merely to retry. An add-on restart also stays here while the add-on's
    name or version cannot be read completely; it is never confirmed or sent again from
    such an answer, and it ends in manual review.
  - `manual_review_required`: not confirmed before the deadline. Reading does not
    continue, and for a restart a later outage does not count.
  - `failed_post_dispatch`: refused after the recorded send, or the check afterwards
    failed. That approval cannot be used to send again.
- `operational_validation_failed` means validation or exact service
  availability blocked dispatch; approval is not consumed.
- `operational_contract_mismatch` means reviewed provider evidence drifted
  before dispatch; refresh evidence and create a new plan. An add-on restart
  also ends here when Supervisor's answer does not identify the add-on
  completely: it has no usable version (at most 64 characters), or its name is
  missing or has 200 characters or more. Names are cut at 200 characters, so
  one of that length cannot be told from a longer one. A new plan does not help
  until the add-on reports a complete name and version. For Engineering's own
  restart the same case is `self_addon_identity_unavailable`.
- `addon_not_found` is a non-retryable expected domain outcome: the exact
  requested slug is not installed. No plan, approval, dispatch, or fallback
  occurred, and the last exact provider-health state remains available. Use the
  exact installed Supervisor slug; do not transform an MCP ID or entity ID.
- `self_addon_identity_unavailable` means Supervisor self metadata was
  unavailable, malformed, or conflicted with installed-add-on evidence.
  Planning failed closed before a plan or action; restore authoritative
  Supervisor access and retry with a fresh proposal.
  The shared self-identity resolver accepts a complete response only below its
  fixed 512 KiB ceiling, reads every transport fragment to EOF, retains only
  validated identity fields, and exposes no raw Supervisor content.
  Approval-notification health may refine an identity
  failure to the safe category `configuration_unavailable`,
  `response_too_large`, `http_status`, `malformed_response`, `timeout`, or
  `transport_failure`; self-restart planning retains the established top-level
  operational error.
- `backup_dispatch_indeterminate`, `backup_verification_timeout`,
  `backup_verification_failed`, `operational_dispatch_indeterminate`,
  `operational_verification_pending`, `operational_verification_failed` and
  `restart_evidence_window_expired` belong to operations that a version before
  2.2.0-beta.20 sent. None of them allows a second send.
- No result authorizes restore, deletion, generic execution, or fallback.
- Do not reuse an unapproved plan that was created under a previous
  `other_addon` classification for the Engineering add-on. Install the
  correction and create a fresh plan.
