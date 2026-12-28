# ADR-025: Core compatibility by capability, not by exact version

> **Note, 2.21.0** (2026-12-27, HAMCP-652). What this record says about the exact ha-mcp
> registry ended with ha-mcp itself. The rule for Home Assistant Core is unchanged.

Status: accepted for Engineering 2.4.2-beta.19 (release 2.15.0, HAMCP-156,
register row HAMCP-603)

Supersedes
[ADR-007: Evidence-bound compatibility-family admission](ADR-007-COMPATIBILITY-FAMILY-ADMISSION.md)
and the exact-version rule in
[the Core release registry](../CORE_RELEASE_REGISTRY.md).

## Which ADR-007

Two accepted ADRs carry the number 007:

- `ADR-007-COMPATIBILITY-FAMILY-ADMISSION` (exact-version rule for release
  admission, family compiler). **This ADR supersedes it.**
- `ADR-007-GOVERNED-OPERATIONAL-ADMINISTRATION` (constrained backup, reload and
  restart providers). **Untouched.** [ADR-011](ADR-011-GOVERNED-UPDATE-RECOVERY-PREFLIGHT.md),
  [ADR-013](ADR-013-F3-OPERATION-ADAPTER-AND-LOCK-CONTRACT.md) and
  `F3_CURRENT_STATE_INVENTORY.md` cite this one by the bare number.

Cite either by its full name.

## Decision record

Josh, 2026-12-04, answering the architect's Q1 to Q7 (D2 and D3 in the 2.15.0
named-oks record), verbatim: "Q2 a / Q3 156 replaces it, close it / Q4 yes /
Q5 yes / Q6 2.16 / Q7 send now".

- **D3 (Q3), "156 replaces it, close it".** ADR-007's exact-version rule and the
  registry's "a patch number never creates authority" rule are superseded by
  HAMCP-156 and closed. Under ADR-022 this is the owner's explicit word. The
  2.14 design had held the supersession until the 2.15 build
  (`HAMCP_156_CAPABILITY_COMPATIBILITY_DESIGN.md` section 0 item 1).
- **D2 (Q2 a).** HAMCP-156 admits reversible, readback-verified writes by the
  same capability checks as reads after an upstream update. This revises
  the 2.14 decision "Q-C: B+C" (reads only, writes exact-version), which is why
  `HAMCP_156_CAPABILITY_COMPATIBILITY_DESIGN.md` section 6 is amended.
- **D31 ("Pins c").** For 2.15 the landed behaviour for notify, backup creation,
  reload and the restarts is accepted and disclosed, replacing the pins O5 had
  named. See "Backup creation, reload, restarts and notify (D31)" below.
- **D11.** 2.15 keeps ha-mcp on 9.2.0. 2.16 removes ha-mcp.

## Context

ADR-007 was written for ha-mcp: every exact release needed a complete review
even when only packaging changed, and a version range was unsafe because a semver
family, a catalog hash or an upstream declaration is not release authority. The
Core registry carried the same rule: a signed entry per exact Core release.

Josh's objection to that cost: Engineering should not stop working, and he
should not have to sign an entry, each time Home Assistant ships a patch.

## Decision

Core admission is three independent inputs, all required:

1. **Compiled probe profile and capability profile** define the only executable
   contracts. Registry data cannot add a URL, tool, provider, argument or code.
2. **Authority** for the observed Core. In this order:
   - a signed denial or a revocation of the exact version always wins, and
     selects nothing;
   - compiled exact authority (a release with reviewed source and image
     provenance), unchanged;
   - an exact signed reference that matches the compiled profile on all four
     identity fields (profile id, profile version, adapter id, contract
     fingerprint), unchanged;
   - otherwise, when the signed registry is **fresh** (positive authority
     current, which also carries every denial and revocation), the capability
     is selected on its own capability checks. Reason code
     `verified_capability_checks`. A signed reference that no longer matches
     the compiled profile gives `signed_reference_stale` and is treated the same
     way. Health and audit state the basis.
3. **Two fresh authenticated observations** of that Core meet the selected
   contract. A capability whose observations fail is isolated individually with
   a closed reason; unrelated capabilities stay admitted.

`CAPABILITY_CHECK_EXCLUSIONS` in `ha_core_readmission/registry.py` names
capability ids that must carry an exactly matching signed reference. It is empty
today. A profile with `auto_eligible: false` is never selected on its checks
alone; no compiled profile sets it today. New admission by capability needs a
signed registry whose positive authority is current: a failed fetch while the
cached registry is still fresh keeps admitting, and once the cache expires no
Core is selected on its checks. Surface denial (`surface_denied`) also withholds
compiled exact authority for the denied surface. A Core with compiled exact
authority for a supported release is otherwise unaffected by registry freshness.
Only plain `YYYY.M.P` versions get the default probe profile.

Writes follow the same rule (decision D31 below). Of the 39 compiled runtime
capability profiles, 19 are mutation-capable, and on an unlisted, not-held Core
with a fresh signed registry every one of them is admitted on its capability
checks; external approval, exact target binding, F3 pre-dispatch refresh and
readback are unchanged. They are:

core.typed_helper_operation, core.f3_mutation_verification,
core.governed_configuration_operation, core.typed_fan_operation,
core.typed_power_operation, core.typed_helper_value_operation,
core.entity_registry_metadata_operation,
core.entity_registry_availability_operation,
core.entity_assistant_exposure_operation, core.label_registry_operation,
core.configuration_delete_operation, core.config_entry_helper_options_operation,
core.typed_input_select_option_operation, core.dashboard_metadata_operation,
core.dashboard_configuration_operation, core.scene_configuration_operation,
core.device_configuration_entity_operation,
core.scene_create_delete_operation, core.created_helper_delete_operation,
core.storage_collection_helper_configuration_operation.

HAMCP-603 PR4 adds the missing `input_text` state readback.

### Backup creation, reload, restarts and notify (D31)

Josh, 2026-12-06, verbatim: "Pins c" (named-oks D31). Decided: accept the landed
behaviour for 2.15. It replaces O5 ("Writes still pinned under D2: notify (no
readback), backup creation (cannot be undone), integration reload, add-on/HA
restart") for 2.15. The code does not pin these four on the Core version, and
this ADR no longer says it does. Stated plainly, on an unlisted, not-held Core
with a fresh signed registry:

- **Integration reload, add-on restart and HA restart** are admitted on capability
  checks. They share the F3 lease (`core.f3_mutation_verification` plus
  `core.governed_configuration_operation`) with the automation, script and helper
  writes, and `CAPABILITY_CHECK_EXCLUSIONS` is empty. Each still needs an approved
  plan, exact external approval and the operational provider's own gate.
- **Backup creation** gets the same Core lease. It stops only because ha-mcp
  9.2.0 holds the backup provider (`provider_disposition("backup")`), a gate keyed
  on the ha-mcp version.
- **Notify** has no Core version pin and never had one. There is no notify
  capability or provider surface; the approval notification posts
  `/services/notify/{service}` with no Core check.
- A held or revoked Core, a signed denial, a denied surface, or a registry that
  is no longer current grants none of these.

`tests/test_core_capability_admission.py` (`FourOperationalWritesTests`) records
this. Whether these four need a Core version pin at all, and how (a signed-entry
requirement per Core release against capability checks), was HAMCP-630. It was
settled in 2.16 by Josh's answer S3 "A" on the 2.16 build sheet (2.16 decision
D20). The sheet's S3 question was "pins for native reload/restart/backup/controls
(630)", and its option (a) was "no new pin; capability checks as in 2.15". The
2.16 decision record states the result as "S3 no new pin, capability checks".
`tests/test_hamcp630_no_core_pin.py` (commit `cb9f6779`, released in
2.4.2-beta.20) guards the current behaviour; it is a guard, not the decision.

## What the checks prove

A capability check proves shape, not meaning. A value-level change, such as a
unit or an offset inside a field the probe only type-checks, can pass every
check. `CORE_RELEASE_REGISTRY.md` (Update notes) lists the changes known from
Core 2026.12.0 that a probe cannot see.

## What does not change

- A version string, a successful probe or a patch number alone grants nothing.
  The change is that the capability checks, against a fresh signed registry,
  are the authority, not an exact entry per release.
- A hold, a signed denial or a revocation still wins and is read before any
  admission.
- New upstream tools are never admitted by presence.
- The Nabu Casa webhook stays continuous transport; connectivity checks stay
  separate from backend compatibility checks.
- ha-mcp: the exact registry (`upstream_release_registry.json`), its per-tool
  policy and the 9.2.0 baseline are unchanged in 2.15. This ADR closes the
  family-compiler policy of ADR-007 but removes no ha-mcp code and admits no
  ha-mcp version by capability. 2.16 removes ha-mcp.

## Enforcement in CI

`tests/test_version_gate_lint.py` and `ci/version-gate-allowlist.json`
(HAMCP-456) list every exact-version literal outside the support window, each
classified `label`, `history`, `pin` or `gate`. A `gate` or `pin` carries a
`capability:` or `pin:` basis; a new unlisted literal, an unknown
classification or a `gate` or `pin` without a basis fails. The lint cannot tell
a selector from a description: classifying a literal as `label` or `history` is
a reviewed claim that needs no basis. The test file therefore names the live
selectors (they must be `gate` or `pin`) and holds the closed set of `history`
rows, so adding one is a visible test edit for review.

## Consequences

- Core updates keep working without an Engineering release, a signing round or
  reconnecting the connector, when the capability checks pass.
- The cost is coarser admission: a patch that changes behaviour inside a field a
  probe accepts is admitted. The option of digesting actual responses
  (HAMCP-604) is Superseded by this decision and not built.
- A family-admitted patch has no recorded source commit or image digest. Compiled
  exact authority and signed references keep theirs.
- Rollback: restore the previous Engineering image and the registry as signed;
  a denial in the signed registry removes a Core from every capability at once.
