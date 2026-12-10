# Feature Readiness Map

HAMCP-266. This map rates each candidate feature row against current source,
using the gaps (`RCG-NNN`) in [`READ_COVERAGE_MATRIX.md`](READ_COVERAGE_MATRIX.md)
(HAMCP-265). The guard test `tests/test_read_coverage_matrix.py` checks that
every gap id cited here exists in the matrix.

This map is decision support. Josh and the architect decide priority, scope and
order ([`ADR-022`](architecture/ADR-022-OWNER-AUTHORITATIVE-PRODUCT-DIRECTION.md)).
Scope comes from the register row of each task. Where a row's scope is unclear,
the map says so and does not fill it in. It grants no authority to sign,
admit, implement or deploy anything.

## Verdicts

| Verdict | Meaning |
|---|---|
| ready | Every read and write the row needs exists behind current admission; the work is Engineering code, tests and docs. |
| needs signing | Needs one or more new or revised compiled Core profiles. Each is implemented, reviewed and merged first; its fingerprint comes from the merged code and is signed in a later registry sequence. |
| needs admission | Needs a reviewed `ha-mcp` policy or registry change that admits an upstream tool. |
| needs decision | Needs an owner decision (scope, privacy, design options) before design or implementation can start. |
| blocked | Waits on another task, an external party or an owner deferral. |

Effort uses the register's size where one is given (S, M, L). Otherwise it is
an estimate for the Engineering work only, excluding signing and live
acceptance.

## Common limits

These apply to every row and are not repeated:

- Deployed Core and `ha-mcp` versions cannot be determined from source. Each
  "exists" below means "compiled and admitted for the reviewed versions".
- The signed Core registry is disabled by default
  (`ha_core_release_registry_enabled: false`). Runtime-only profiles,
  including scene, label, entity-registry, helper-options and script-trace
  profiles, run only where it is enabled and a signed envelope covers the
  observed Core release. Sequence 15 carries 22 profiles for Core 2026.10.0
  (including entity-registry metadata), 26 for 2026.10.1 (adding
  configuration delete, entity availability, assistant exposure and labels,
  signed for 2026.10.1 since sequence 13) and all 31 for 2026.10.3 (adding
  helper options, input_select option, script traces, dashboard metadata and
  scene configuration).
- A `pending_signed_registry_admission` refusal does not by itself prove that
  a profile is unsigned. The same reason is reported while Core authority is
  transiently retired for re-verification (HAMCP-275).
- Governed configuration and operational-helper writes share a recovery
  limit: a dispatched child under an already-terminal parent can stay
  non-terminal and keep its locks (HAMCP-271). Its correction is in a
  separate pull request (#340), not in current `main`.
- `ha-mcp` 8.6.0 is on HOLD (HAMCP-156). The YAML reader (`ha_config_get_yaml`)
  is native since HAMCP-642 and needs no upstream admission: it reads
  `configuration.yaml` and follows `!include` targets and packages inside the
  configuration mount. The lifecycle and backup providers are admitted on 7.14.1 to 8.1.1; on 9.2.0
  lifecycle is admitted and backup stays held (HAMCP-401; RCG-082, RCG-085,
  RCG-091).

## Rows

### HAMCP-071 Part 3: governed scene CREATE

- **Data it must read:** stored scene configuration by config id, scene states
  and the entity registry, for an absence check on the new id and for exact
  readback. The create path makes these reads under its own profile,
  `core.scene_create_delete_operation`.
  Consumer disclosure has membership only (RCG-006).
- **Write commands:** create a new config id with
  `POST /api/config/scene/config/<id>` (the endpoint that edits use), and
  recovery by deleting exactly that scene with
  `DELETE /api/config/scene/config/<id>`. Both are implemented (HAMCP-329,
  HAMCP-298) under a separate additive profile,
  `core.scene_create_delete_operation`; the delete is reachable only as the
  separately approved rollback of a scene Engineering created.
  `core.scene_configuration_operation` still covers edit only and
  `core.configuration_delete_operation` still covers automation and script
  only. The new profile is dormant: no signed registry admits it (RCG-004,
  RCG-005). `scene.create`, `scene.apply` and activation stay never-sent.
- **Readback:** exact stored configuration plus registry identity. Loaded
  (runtime) state cannot be verified today (RCG-007). The disclosure
  `scene_loaded_state_not_verified_disclosed` is carried over as a required
  check of the new profile, the lesson from Part 2's option C.
- **Blockers:** signing only. The profile decision is recorded in
  `docs/HAMCP_329_298_SCENE_CREATE_AND_CREATE_ROLLBACK_DESIGN.md` (section
  0.1, item 12: two additive profiles for Core 2026.11.0), and both contracts
  are implemented as runtime profiles in `CORE_CREATED_OBJECT_PROFILES`
  (`ha_core_readmission/profiles.py`), which is the authority for these
  values:
  - `core.scene_create_delete_operation`: profile
    `core_scene_create_delete_operation_v1`, version 1, fingerprint
    `sha256:93378ae0385528f16deb977a985b778ba2dd2d39be6f5cb397ef74f2060a400d`.
  - `core.created_helper_delete_operation` (rollback of a governed
    `input_boolean` or `input_number` create): profile
    `core_created_helper_delete_operation_v1`, version 1, fingerprint
    `sha256:3f2e681310a009a4fc853af6fa24f8eca1c671c7dd75bddbbc8b403fec9cdbf4`.

  Neither is admitted until its fingerprint is signed for Core 2026.11.0 in
  registry sequence 18 (the combined 2.6 signing). Until then scene create
  and the scene and created-helper rollback deletes are refused with
  `pending_signed_registry_admission`.
  Scene edit is one of the configuration families that HAMCP-271 covers.
- **Effort:** M (implemented).
- **Verdict:** implemented and dormant; **needs signing** in sequence 18.

### HAMCP-253: inspect, then acknowledge integrity-failed plans and manual-review tasks

- **Data it must read:** Engineering's own plan and execution-task stores
  (`get_change_plan`, `list_execution_tasks`; see "Tools that read no Home
  Assistant data source directly" in the matrix). There is no Home Assistant
  read.
- **Write commands:** an acknowledgement record in the Engineering store
  only, with no Home Assistant write. It needs no Core profile or upstream
  admission.
- **Readback:** exact readback from the Engineering store. Loaded-state
  questions do not apply.
- **Blockers:** priority, and its place relative to 071, are Josh's to set.
  The integrity-preserving acknowledgement design (no rewrite of hash-bearing
  records) is a persistence boundary and needs a security section.
- **Effort:** M (estimate; the register gives none).
- **Verdict:** **ready**.
  The implementation (2.4.1-beta.63) is in draft review: the read-only tool
  `inspect_governance_record` and an Ingress-only acknowledgement
  ([design](HAMCP_253_STUCK_RECORD_ACKNOWLEDGEMENT_DESIGN.md)).

### HAMCP-231: Thread/Matter topology visibility

- **Data it must read:** border routers, Thread datasets and next-hop or path
  data, "where Home Assistant/OTBR/Matter Server expose it". No matrix source
  covers this. The nearest path is the radio-network section of the
  `ha_get_system_health` adapter, which is curated and partial (see the
  `system_health` source).
- **Write commands:** none (read-only outcome).
- **Readback:** not applicable.
- **Blockers:** scope is unclear. The register calls for "Investigation, then
  read PR". Which Core WebSocket commands, OTBR endpoints or Matter Server
  APIs exist, and whether each needs a signed Core profile or a new provider,
  is not established. Any non-Core provider (Matter Server) would be a new
  provider boundary.
- **Effort:** unknown until the investigation.
- **Verdict:** **needs decision** (investigation first).

### HAMCP-261: read-only query of the observability stack

- **Data it must read:** HAMCP-260's log and metrics stores, not Home
  Assistant. No matrix source applies. The Home Assistant log limits that
  this row would complement are RCG-065 to RCG-072.
- **Write commands:** none. It uses its own read-only credential.
- **Readback:** not applicable. Completeness and truncation must be reported.
- **Blockers:** HAMCP-260 does not exist yet. A new external provider is a
  security architecture change that needs a focused review.
- **Effort:** M.
- **Verdict:** **blocked** (HAMCP-260).

### HAMCP-262: optional loaded-state verification after scene and automation saves

- **Data it must read:** a reliable post-save reload signal correlated to the
  save. Engineering has no such read today (RCG-007).
- **Write commands:** none. If a signal exists, reading it probably needs an
  event subscription or equivalent Core command, which no profile covers.
  That would need a new signed read profile.
- **Readback:** this row is the readback question. Per the register, the
  signal must never be satisfiable by an activation, an earlier reload or an
  unrelated reload. Whether pinned Core offers such a signal is unproven,
  so loaded-state verification is not yet shown to be possible.
- **Blockers:** a feasibility finding (the register cites Codex round 3's
  informational note). It is sequenced after 071.
- **Effort:** M.
- **Verdict:** **needs decision** (feasibility). If feasible, it also
  **needs signing**.

### HAMCP-264: YAML-reader purpose for templates, packages and scripts

- **Data it must read:** YAML template entities, packages, `!include`
  targets and package scripts (RCG-001, RCG-009, RCG-013, RCG-014,
  RCG-016). Two parts differ:
  - **`configuration.yaml` extraction** (RCG-013): template and script keys
    in `configuration.yaml` can reuse the existing YAML adapter
    (`ha_config_get_yaml`, native since HAMCP-642) under a new audited
    purpose. The gateway's purpose reader only
    selects fixed dotted paths inside that adapter.
  - **Package and `!include` traversal** (RCG-001, RCG-009, RCG-014,
    RCG-016): the native reader (HAMCP-642) fixes the root to
    `configuration.yaml`, follows `!include` and `!include_dir_*` and merges
    packages inside the mount, and never resolves `!secret`. A file is read
    only when an in-mount include or a package merge reaches it from
    `configuration.yaml`; a file nothing there reaches is not read. Reading
    such a file needs an explicitly reviewed extension or a new bounded
    file-reader contract, with its adapter and admission work. A purpose
    alone cannot do it, and selecting ha-mcp 8.5.0 does not satisfy it. No
    Core profile is implied.
- **Write commands:** none.
- **Readback:** not applicable. Completeness must be truthful per source.
  UI template helpers stay out of scope, as the register states; this map
  allocates no UI-template-helper work to 264.
- **Blockers:** depends on 227, which has merged. Each new purpose is a
  security-sensitive surface: it needs its own audit event, bounded paths
  and sizes, and `!secret` values never resolved. The package and include
  part also needs the reader contract above.
- **Effort:** M for `configuration.yaml` extraction; package and include
  traversal is unknown until the reader contract is designed.
- **Verdict:** **ready** for `configuration.yaml` extraction on ha-mcp 8.4.3
  or 8.5.0 (**needs admission** wherever 8.6.0 is observed, HAMCP-156).
  Package and `!include` traversal **needs a reviewed reader contract**
  first, so the full register scope is not ready.

### HAMCP-267: integrity, incident and handoff analyses use the reference store

- **Data it must read:** the HAMCP-227 diagnostic scene, group and dashboard
  reference store, which already exists. Its inputs are partial for scene
  membership (RCG-006) and for large dashboards (RCG-045). The dashboard
  input is also bounded by the 6 s dependency scan, which read 0 of 6
  dashboards at live scale on beta.55 (RCG-093). HAMCP-277 addresses, in
  source (beta.62), an overlap/contention mechanism that synthetic
  experiments reproduce; its share of the live symptom is not measured, and
  useful live dashboard coverage is not
  demonstrated until its post-deployment acceptance.
- **Write commands:** none.
- **Readback:** not applicable. Partial sources must be stated, with their
  counted reasons.
- **Blockers:** none (227 has merged). It must not promise dashboard
  coverage until HAMCP-277 demonstrates it.
- **Effort:** S.
- **Verdict:** **ready** for the store-consumer work, with truthful partial
  reporting.
- **Status:** implemented in source on `release/2.6.0` (draft PR, review
  pending). Not released or deployed. Live dashboard coverage is still not
  promised until HAMCP-277's acceptance.

### HAMCP-270: governed plans disclose scene, group and dashboard references

- **Data it must read:** the same HAMCP-227 store. The same partial inputs
  apply (RCG-006, RCG-045, RCG-093). Until HAMCP-277 lands, dashboard
  references may be absent at live scale; the disclosure must say so.
- **Write commands:** none new. It changes disclosure only: no fingerprint
  change, and never a risk downgrade.
- **Readback:** not applicable.
- **Blockers:** none (227 has merged).
- **Effort:** S.
- **Verdict:** **ready** for disclosure-only work, with the same
  qualification: no fingerprint change and no promised dashboard coverage.
  The implementation (2.4.1-beta.60) is in draft review.

### HAMCP-149: pane-approval completion signaling and client continuation

- **Data it must read:** Engineering plan state only (`get_change_plan`).
  There is no Home Assistant read.
- **Write commands:** none.
- **Readback:** bounded authoritative plan-state checks.
- **Blockers:** whether the client supports completion notifications and
  continuation is unproven (register blocker). The next step is a
  non-executing compatibility fixture.
- **Effort:** S for the fixture. Implementation is unknown until the fixture
  reports.
- **Verdict:** **ready** for the fixture. Implementation **needs decision**
  after it.

### HAMCP-109: dependency-bound multi-operation execution

- **Data it must read:** it depends on the operation set chosen. Scope is
  unclear: the register says no multi-operation task has been selected.
- **Write commands:** unknown until a task is selected. Each operation would
  reuse its own existing or new profile.
- **Readback:** per-stage verification. The limits are those of each step's
  source.
- **Blockers:** owner selection of a concrete task and a reframed proposal.
- **Effort:** L.
- **Verdict:** **needs decision**.

### HAMCP-134: bounded security and effective-permission metadata reads

- **Data it must read:** HA user roles, MFA and session policy flags, voice and
  tablet authority, and ingress, proxy or TLS boundaries. No matrix source
  covers these. Only exposure flags are readable today (the `entity_registry`
  source).
- **Write commands:** none.
- **Readback:** not applicable.
- **Blockers:** a feasibility and privacy review comes first (register).
  The data may need a new signed read profile or may be impossible through
  the HA API; this is not established.
- **Effort:** unknown (feasibility first).
- **Verdict:** **needs decision**.

### HAMCP-195: typed helper-toggle fast path

- **Data it must read:** input_boolean state and dependency analysis of the
  helper's consumers. Both exist; consumer completeness is limited by
  RCG-013 (template references) and RCG-002 (script inventory).
- **Write commands:** `input_boolean.turn_on` and `turn_off` under connector
  authority. The governed plan path exists (`create_helper_state_plan`, F3
  verification under `core.typed_helper_operation`). A connector-authority
  typed path is a new execution route, which is a security architecture
  change.
- **Readback:** exact state readback.
- **Blockers:** deferred by owner. Josh parked Part 2 on 2026-10-23; the
  register notes make OD-A to OD-J moot until the owner revisits Part 2.
  Revisiting needs an explicit reopening, after script-following and
  indirect-chain indexing exist and the owner names helpers that should be
  fast (register notes).
  The headline Next Action that still names OD-A to OD-J predates that
  decision.
- **Effort:** M.
- **Verdict:** **blocked** (owner deferral).

### HAMCP-054: governed integration administration

- **Data it must read:** the installed custom integration's config entry and
  update state. The config-entry inspection reader covers one adapter only
  (RCG-061), and update inventory is unavailable (RCG-089).
- **Write commands:** integration update, repair or replacement. No write path
  exists (RCG-090).
- **Readback:** not established.
- **Blockers:** Deferred. The concrete defect is upstream, and no corrected
  package is selected (register).
- **Effort:** L.
- **Verdict:** **blocked**.

### HAMCP-151: governed add-on restart provider contract

- **Data it must read:** the add-on inventory (`ha_get_app`, 8.4.1 and
  later) and its own add-on identity. Both exist.
- **Write commands:** add-on restart through the lifecycle provider. It is
  admitted on ha-mcp 7.14.1 to 8.1.1 and on 9.2.0, and held on 8.2.0 to
  9.1.2. Each admitted release's reviewed contract row names its add-on
  tools; 9.2.0 uses `ha_get_app` and `ha_manage_app` (HAMCP-401, RCG-082).
  This is a Supervisor matter; it needs no Core signing.
- **Readback:** add-on state after restart.
- **Blockers:** Deferred by owner; reopened only by an explicit owner
  decision.
- **Effort:** M.
- **Verdict:** **blocked** (owner deferral). Source admission and the owner
  gate are separate: the provider is admitted on the releases above
  (HAMCP-401), and the owner deferral still stands until an explicit owner
  decision reopens it.

### HAMCP-156: capability-based compatibility policy for routine updates

- **Data it must read:** none new. It changes how upstream tools are
  admitted. That affects every held path: RCG-052, RCG-082,
  RCG-085 and RCG-091.
- **Write commands:** none new.
- **Readback:** not applicable.
- **Blockers:** design discussion only. Josh has not authorized implementation
  or lifting the HOLD.
- **Effort:** L.
- **Verdict:** **needs decision**.

### HAMCP-104: precise stale-state preflight diagnostics

- **Data it must read:** none new. It uses the existing stale-state checks.
- **Write commands:** none.
- **Readback:** not applicable. It changes refusal diagnostics only, with
  zero-attempt behavior preserved.
- **Blockers:** owner selection. Current behavior must first be revalidated
  (register).
- **Effort:** S.
- **Verdict:** **ready** (if selected).

### HAMCP-278: Core registry one-tap signing and registry-branch publication

Josh split the original zero-touch row on 2026-11-02. HAMCP-278 (278a) is the
signing and publication half; automated evidence moved to HAMCP-279.

- **Data it must read:** no Home Assistant data. It reads a reviewed candidate
  and evidence file from a `registry-candidates/<version>` branch and the
  current journal on the `registry` branch.
- **Write commands:** no Home Assistant write. After Josh approves one signing
  job in the protected `core-release-registry-signing` environment, a separate
  publish job pushes one non-force commit, touching only the journal and the
  new evidence file, to the `registry` branch. Engineering's code-owned
  journal URL now names `registry` instead of `main`; nothing else in the
  runtime changes. Josh's signature stays the trust boundary.
- **Readback:** Engineering's existing signed-journal verification, plus the
  read-only `scripts/check_core_registry_branch.sh` checks
  ([`CORE_REGISTRY_ONE_TAP_RUNBOOK.md`](CORE_REGISTRY_ONE_TAP_RUNBOOK.md)).
- **Blockers:** live use needs Josh's cutover (branch, ruleset, environment,
  secret and deployment), which agents do not perform. Each new Core release
  still needs its binding PR on `main` until HAMCP-279.
- **Effort:** L.
- **Verdict:** **ready**; the implementation is in draft review.

### HAMCP-279: automated Core release evidence

- **Scope:** O3 binding inheritance, release-parameterized evidence lanes,
  lane-group withholding and the dormant sequence-13 lanes, split from HAMCP-278
  by Josh on 2026-11-02. It produces the evidence and candidate that HAMCP-278
  takes as inputs, and removes the per-release binding PR on `main`.
- **Verdict:** **blocked** (waits on HAMCP-278).

### Candidate (no register row): governed helper CREATE beyond input_boolean and input_number

This row is a candidate, not approved scope. It is listed because the
matrix's largest helper gap is here.

- **Data it must read:** absence checks and exact readback of the helper
  definition. Storage helpers are listed internally through `{type}/list`,
  which is already used for input_boolean and input_number. For config-entry
  helpers, native reads return entry metadata only; the delegated helper
  list can return `ConfigEntry.options` where the reviewed ha-mcp version
  and component path support it (evidenced for filter, unverified for the
  other types, RCG-034, RCG-039); the options-flow baseline is a planning
  read only (OD-1).
- **Write commands:**
  - storage collections: `input_select/create|update`,
    `input_text/create|update`, `input_datetime/...`, `input_button/...`,
    `counter/...`, `timer/...`, `schedule/...` (RCG-025, RCG-030);
  - config-flow create for template, filter and statistics (RCG-036), and
    for the other config-entry helpers (RCG-042).
  - Recovery of a create is a delete: `{type}/delete` for storage
    collections (RCG-023, RCG-029, RCG-033), or config-entry removal
    (RCG-038). No implemented profile covers these types: the dormant
    `core.created_helper_delete_operation` covers only `input_boolean` and
    `input_number`, and it is separate from the scene profile of 071
    Part 3. A delete profile for the types above is still an owner
    decision.
- **Readback:** exact stored-definition readback is possible for storage
  collections. For config-flow helpers, per-type evidence must first show
  what the delegated list returns; OD-1 still restricts the options-flow
  baseline to planning.
- **Blockers:** owner scope (which types). HAMCP-276 should land first, so
  that the existing options apply path is proven (RCG-035). The contracts
  must then be implemented, reviewed and merged before their profiles can
  be signed in a sequence after 16.
- **Effort:** M for the storage-collection types; L for config-flow types.
- **Verdict:** **needs decision**, then implementation, then **needs signing**
  in a later sequence.

## Related fix-lane items

These are not feature rows. They change the readiness of the rows above:

- **HAMCP-276** (Ready, Small, High): options apply is refused at
  `dispatch_authority` (RCG-035). Until it lands, the existing helper-options
  profile is admitted but cannot dispatch.
- **HAMCP-274** (materialized as 2.4.1-beta.59): input_select
  option plans were prohibited even for unreferenced helpers (RCG-026).
  Relevance is now decided per target from evidence; an unreferenced helper
  is standard, and consumers are named and elevated.
- **HAMCP-285** (Active, Medium, materialized as 2.4.1-beta.61): the same
  relevance rules for `set_input_boolean_state`, and `safety_critical` only
  with positive evidence for helper options and availability/exposure.
  Incomplete evidence is `unknown` with its gaps stated; planner floors are
  unchanged. Group-member helpers are held elevated until HAMCP-287 adds
  group-consumer attribution.
- **HAMCP-273** (Backlog, Small, depends on 263): large-dashboard readback
  (RCG-045, RCG-048). It limits the completeness of 267 and 270.
- **HAMCP-277** (Active, Small, Medium; beta.62 in review): the dependency
  index's 6 s dashboard scan read 0 of 6 dashboards at live scale on beta.55
  (RCG-093). Source analysis and synthetic experiments reproduce an
  overlap/contention mechanism: the phase clock started at build start and
  ran concurrently with the other sources; live contention was not
  measured. The fix runs the phase after them, bounds each read, starts no
  read after the deadline and names every listed dashboard's outcome. Live coverage awaits deployment and
  acceptance. It is distinct from 273, and limits 267 and 270 too.
- **HAMCP-271** (Active, High, in review as #340): stranded children under a
  terminal parent in the configuration and operational-helper families keep
  their locks. It limits every governed configuration write, including 071
  Part 3 and the helper-create candidate.
- **HAMCP-275** (Backlog, Low): transient Core-authority recovery is reported
  as `pending_signed_registry_admission`, which wrongly implies an unsigned
  profile.

## Signing

The registry signs exact Core releases. A version prefix or a patch number
never creates authority
([`CORE_RELEASE_REGISTRY.md`](CORE_RELEASE_REGISTRY.md), "What changes for a
later Core release"), so each Core release, including each patch release,
needs its own signed entry in a new sequence. The preparation utility
accepts only existing compiled contracts with exact fingerprints
(`require_known_contracts` in `scripts/prepare_core_release_registry.py`),
and each entry needs exact disposable-Core evidence against the unchanged
Engineering source, tree and image under test (same document, the evidence
list before `prepare_core_release_registry.py add`). HAMCP-278 (High,
Josh-approved) makes signing and publication of these routine renewals one
approval; HAMCP-279 automates their evidence. Sequence 16 is likely the last
fully manual one.

### Sequence 16: carry forward the 31 existing profiles to Core 2026.11

Sequence 16 carries forward the **31 existing** compiled runtime profiles
(the matrix's "Compiled Core profile index") to exact Core 2026.11, subject
to compatibility evidence for each one against exact 2026.11 source. If a
profile is omitted, every tool that depends on it becomes unavailable on
2026.11. Sequence 16 adds no new profile.

### Future sequences: new profiles, each after its feature is merged

None of the six entries below is a sequence-16 addition. Entries 1 and 2
are implemented and dormant: two separate profiles whose fingerprints are
not signed yet (registry sequence 18). Entries 3 to 6 are future
candidates. A new or revised profile first needs approved scope,
implemented and independently reviewed code, merge and build provenance,
and exact contract evidence. Its fingerprint comes from the merged code,
and it is signed in a later applicable sequence. Each entry stays
conditional on its gate.

| # | Profile (candidate) | For | Commands | Constraints | Gate before implementation |
|---|---|---|---|---|---|
| 1 | Scene create and delete: **implemented and dormant** (HAMCP-329, HAMCP-298), no longer a candidate. A separate profile, `core.scene_create_delete_operation` (`core_scene_create_delete_operation_v1`, version 1, fingerprint `sha256:93378ae0385528f16deb977a985b778ba2dd2d39be6f5cb397ef74f2060a400d`); `core.scene_configuration_operation` is unchanged | 071 Part 3 | `GET` and `POST /api/config/scene/config/<id>` for a new id; `DELETE /api/config/scene/config/<id>` for recovery; entity registry list; state get | absence check before create; delete only of exactly the created id, and only as the rollback of that create; `scene.create`, `scene.apply` and `scene.turn_on` never sent; stored and registry readback exact; loaded state not verified, and disclosed | none remains before implementation. Not admitted until the fingerprint is signed for Core 2026.11.0 in registry sequence 18 |
| 2 | Created-helper delete: **implemented and dormant** (HAMCP-298) for `input_boolean` and `input_number`, no longer a candidate for those two types. A separate profile, `core.created_helper_delete_operation` (`core_created_helper_delete_operation_v1`, version 1, fingerprint `sha256:3f2e681310a009a4fc853af6fa24f8eca1c671c7dd75bddbbc8b403fec9cdbf4`); `core.configuration_delete_operation` is unchanged and the scene profile is not shared | rollback of a governed `input_boolean` or `input_number` create | `input_boolean/delete` and `input_number/delete`; `input_boolean/list` and `input_number/list` absence readback; entity registry list; state get | only a helper Engineering created, matched to its creation-time identity; reachable only as the separately approved rollback of that create; every other type's delete never sent; absence readback of storage, registry and state | none remains before implementation for these two types. Not admitted until the fingerprint is signed for Core 2026.11.0 in registry sequence 18. Delete of any other helper type, or of a helper Engineering did not create, stays a future candidate: owner scope (types) |
| 3 | Storage-helper create and update: a new version of `core.governed_configuration_operation` | helper-create candidate | `{type}/create` and `{type}/update` for each approved type (input_select, input_text, input_datetime, input_button, counter, timer, schedule) | exact definition readback through `{type}/list`; no state writes; input_select `set_options` stays never-sent | owner scope (types) |
| 4 | Config-flow helper create | helper-create candidate (template, filter, statistics) | `config_entries/flow` start and single-step submit for the approved helper domains; config-entry removal for recovery | single exact domain per plan; no options reads beyond OD-1 | owner scope; OD-1 position; HAMCP-276 landed |
| 5 | Read-only options-flow read | helper readability, only for fields the delegated helper list does not return (RCG-034, RCG-040, RCG-044) | `config_entries/options/flow` start and abort for one exact entry; no submit reachable | separate audit event; bounded redaction; negative tests proving submit is unreachable | per-type evidence that the delegated list is insufficient; reversal of HAMCP-232 OD-1 (owner decision). Not HAMCP-264 scope. |
| 6 | Options catalog extension: a new version of `core.config_entry_helper_options_operation` | template types other than sensor and binary_sensor (RCG-037); other config-entry helpers (RCG-040) | the existing options-flow commands, with new per-type step catalogs | per-type Core flow evidence | owner scope; HAMCP-276 landed |

Not candidates yet, because scope is unclear or a feasibility step comes first:

- **262** (an event or reload signal profile): only if feasibility proves a
  correlated signal.
- **134** (security metadata reads): only after the privacy review.
- **231** (Thread and Matter topology): only after the investigation names
  the exact commands.

Rows that need no Core signing: 253, 264, 267, 270, 278, 149, 104, 109
(until scoped), 261 (external provider), 151 and 156 (ha-mcp admission),
195 (owner deferral) and 054 (deferred).

## Recommended feature-lane order

This is a recommendation for the architect and Josh, not a decision.

1. **HAMCP-265 and HAMCP-266** (this matrix and map).
2. **HAMCP-278** (L, ready, in draft review, High, Josh-approved), then **HAMCP-279**.
   278 replaces the manual signing and data PR with one approval and a
   `registry`-branch push; 279 automates the evidence. Sequence 16 should
   be the last fully manual carry-forward. Their workflow and signing
   surfaces need a security section.
3. **Sequence 16: carry the 31 existing profiles to Core 2026.11**, on
   compatibility evidence. This does not wait for any feature row below.
4. **HAMCP-270, then HAMCP-267** (S, ready with truthful partial reporting).
   They reuse the merged HAMCP-227 store, need no signing or admission, and
   make every later governed plan disclose more. 270 comes first because it
   improves pre-approval disclosure directly. Neither promises dashboard
   coverage until HAMCP-277 (fix lane) demonstrates it.
5. **HAMCP-264, `configuration.yaml` part** (M, ready on 8.4.3 and 8.5.0). It
   closes RCG-013. Package and `!include` traversal (RCG-001, RCG-009,
   RCG-014, RCG-016) waits for a reviewed reader contract. Confirm first
   that the observed ha-mcp version admits the YAML reader.
6. **HAMCP-253** (M, ready). It is Engineering-local, with no upstream
   dependency, and it removes manual triage of refused records. Its
   persistence boundary needs a security section.
7. **Owner decisions for future profiles.** Scene create and delete (071
   Part 3) and delete of a created `input_boolean` or `input_number` are
   implemented and dormant as two separate profiles (entries 1 and 2 of the
   table above), so no delete-profile decision remains for them. Josh still
   decides the helper-create scope, including a delete profile for the
   helper types those two profiles do not cover.
8. **HAMCP-071 Part 3** is implemented and dormant: its profile and the
   created-helper delete profile wait for signing in registry sequence 18.
   Then the **helper-create candidate**: implement, review and merge, then
   sign its new profiles in a later sequence. It shares neither dormant
   profile.
9. **HAMCP-149** fixture (S), whenever a slot is free. It is
   non-executing.
10. Hold for owner decisions or feasibility: 262, 109, 134, 231 and 156.
    Blocked: 195 (owner deferral), 261 (on 260), 151 and 054 (deferred).

The fix lane (276, then 274; 277; 271 in review) should land before the
helper-create candidate and before candidate profile 6. 277 should land
before 267 and 270 claim dashboard coverage.
