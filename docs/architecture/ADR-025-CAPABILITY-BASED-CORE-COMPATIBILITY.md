# ADR-025: Core compatibility by capability, not by exact version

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
  same capability checks as reads after an upstream update. An exact-version pin
  stays only for writes Engineering cannot read back and confirm. This revises
  the 2.14 decision "Q-C: B+C" (reads only, writes exact-version), which is why
  `HAMCP_156_CAPABILITY_COMPATIBILITY_DESIGN.md` section 6 is amended.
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

Writes follow the same rule. Of the 17 write families the design inventoried,
13 are read back and confirmed by Engineering and are admitted on their
capability checks; external approval, exact target binding, F3 pre-dispatch
refresh and readback are unchanged. HAMCP-603 PR4 adds the missing `input_text`
state readback. Four keep an exact-version pin because they cannot be read back
or undone: notify, backup creation, reload and the restarts. They are
operational providers with their own pins, not Core capability profiles, and
this change does not touch them.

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
