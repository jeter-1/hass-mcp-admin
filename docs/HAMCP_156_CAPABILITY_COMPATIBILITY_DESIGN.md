# HAMCP-156: Core compatibility by capability, not by exact version — design

Status: design only (release 2.14.0, tracker HAMCP-590). No runtime, test,
schema, version or protected-path change. The build is planned for 2.15
(register row HAMCP-156, Josh Q6: "design in 2.14, build in 2.15").
Base: `origin/release/2.14.0` = `a1d317cb2bb6ad7e1b99af1f25282496345cc0c0`.
Citations are at that base, relative to `hass_mcp_engineering_beta/ha_mcp_engineering/`
unless a full path is given.

## 0. Decisions this design needs [JOSH]

1. **Proposed: supersede two recorded rules.** This design lets one signed
   entry admit more than one exact Core version. That conflicts with two
   current rules. This design only proposes superseding them; nothing is
   superseded yet. Josh gives his explicit word at the 2.15 build (ADR-022),
   and until then both rules stand and are not worked around:
   - [ADR-007](architecture/ADR-007-COMPATIBILITY-FAMILY-ADMISSION.md):
     "A compatibility family is ... not a runtime version matcher" and the
     family fields "never authorize 8.1.x, latest, an unlisted patch".
     ADR-007 governs ha-mcp; its rule is the precedent the Core registry
     follows.
   - [Core registry](CORE_RELEASE_REGISTRY.md), "What changes for a later
     Core release": "Version prefixes, successful probes and a patch number
     never create authority."
   This design keeps the intent of both rules: a version string or a probe
   alone still grants nothing. It changes who signs: Josh signs once per
   monthly Core release family, not once per patch.
2. **Write-capable capabilities (section 6):** FF or C.
3. **Recorded provenance (section 5):** accept that a family-admitted patch
   has no recorded source commit or image digest, or keep exact entries.

The recommendation is FF on item 2 only if Josh accepts item 3. Otherwise C.

## 1. Register outcome

HAMCP-156 Outcome (register, quoted): "Josh decides on a design in which
routine compatible Core and ha-mcp releases keep working without an
Engineering release, an exact-version approval, a signed registry entry, or
recreating the connector. Compatibility is judged by the capabilities
Engineering actually uses; new upstream tools stay unexposed until
deliberately supported; incompatible capabilities are isolated individually;
targeted holds and revocation are kept; the Nabu Casa webhook remains
continuous transport, with connectivity checks separate from backend
compatibility checks."

Josh's reason for 2.14 (relayed in the 2.14.0 brief): "Are we binding to
another app for versioning again I hate this idea".

This design covers Core. Section 9 says what it does and does not settle for
ha-mcp.

## 2. Today

Three inputs must all hold before a Core capability is admitted
([Core registry](CORE_RELEASE_REGISTRY.md)):

1. compiled capability and probe profiles (`ha_core_readmission/profiles.py`,
   `probe_profiles.py`);
2. authority for the **exact** observed version: compiled
   (`CoreAuthoritySource.COMPILED_EXACT`) or a verified signed registry entry
   (`VERIFIED_COMPATIBILITY`);
3. two fresh authenticated observations that meet the selected contracts.

The exact-version bind is in one place. `CoreAuthoritySelection.matches`
(`models.py:531`) requires `subject_version == observation.version`.
`CoreReleaseEntry` (`registry_models.py:60`) carries one `version` that must be
a full `X.Y.Z` (`_VERSION`, `registry_models.py:20`), plus the source commit,
tree, archive digest, OCI index and per-architecture manifests, the evidence
digest, a probe profile and its digest, and one `CoreProfileReference`
(capability, profile, version, adapter, `contract_fingerprint`) per capability.

The per-capability check does not depend on the version. For each profile,
`CoreCapabilityEvidence.contract_fingerprint_for` (`models.py:352`) returns
the compiled fingerprint only when:

- the observation was stable across both snapshots;
- the passed checks equal the profile's `required_checks` exactly; and
- for a semantic capability class (`CoreCapabilityClass.semantic`,
  `models.py:110`), the observed semantic fingerprint equals the profile's
  compiled `contract_fingerprint`.

A failure quarantines only that capability (`coordinator.py:1011-1024`:
`capability_observation_unstable`, `semantic_contract_unverified` or
`capability_contract_changed`). Only then is positive authority looked up
(`_positive`, `coordinator.py:1086`). Without it the capability is
`positive_authority_missing`.

So for each Core patch Josh signs a new entry whose capability list and
fingerprints are usually identical to the previous patch's. The entry adds the
patch's version string, provenance and evidence digest.

### Already true, kept unchanged

- **Isolated failures.** One missing or changed capability withholds only its
  consumers (`HA_CORE_CAPABILITY_AUTO_READMISSION.md`, "Independent
  capability profiles").
- **No self-authorization.** Registry data cannot add a URL, tool, provider,
  argument or code; unknown profiles, adapters or capability IDs fail closed.
- **New upstream tools stay unexposed.** Core has no tool catalog here; an
  unknown capability cannot be selected. For ha-mcp, per-tool admission
  already leaves new upstream tools unexposed (register note, 2026-10-11).
- **Transport is separate.** Core, ha-mcp and transport generations are
  independent (ADR-020, "Independently governed surfaces"). A connector
  reconnect cannot restore provider authority, and a Core change does not
  retire the transport. The connector does not need recreating after a
  Core update today; nothing here changes that.
- **Denial wins.** Signed revocation and denial take precedence
  (`_denial`, `coordinator.py:1109`).

## 3. Proposal: a signed family entry

### 3.1 Shape

A new signed record, `CoreReleaseFamilyEntry`, in the same Core registry
journal (same identity `ha-core-reviewed-releases`, same key, same envelope,
expiry and revocation lifecycle):

| Field | Meaning |
| --- | --- |
| `family_id` | Closed identifier. |
| `server_name` | `CORE_IDENTITY`, as today. |
| `family` | `YYYY.M` only: one monthly Core release line. No wildcard, range or major-only form. |
| `minimum_patch` | Lowest admitted patch, for example 1 when `.0` had a defect. |
| `excluded_patches` | Bounded list of patches never admitted by this entry. |
| `reference_versions` | The exact versions whose evidence was reviewed to sign it (at least one). |
| `evidence_sha256` | Digest of that evidence, as today. |
| `probe_profile_id`, `probe_profile_sha256` | As today; must resolve through `known_probe_profile`. |
| `capabilities` | `CoreProfileReference` list, as today (capability, profile, version, adapter, `contract_fingerprint`). |
| `write_scope` | `reads_only` or `reads_and_writes` (section 6). |

The entry deliberately has no source commit, archive digest or image digests
for patches that do not exist yet. Section 5 covers what that costs.

### 3.2 Admission rule

For an observed version `YYYY.M.P`, a family entry supplies positive authority
for a capability only when all of these hold:

1. No exact or family revocation, hold or denial matches (section 7).
2. `family` equals `YYYY.M` exactly; `P >= minimum_patch`;
   `P` is not in `excluded_patches`.
3. The capability is in the entry, and the entry's profile, profile version
   and adapter select it (`_selects`, unchanged).
4. The existing evidence check passes unchanged: both observations stable,
   the required checks exactly met, and, for a semantic class, the observed
   semantic fingerprint equal to the signed `contract_fingerprint`.
5. For a write-capable class, `write_scope` allows it (section 6).
6. The existing cross-surface checks still hold. For example, the child-device
   probe profile still needs the exact ha-mcp device adapter at catalog
   publication and at final acquisition.

An exact entry still wins over a family entry for the same version. Compiled
exact authority still wins over both (`_positive` ordering).

Step 4 is today's code. It is the test that "Engineering actually uses" a
capability as it was reviewed. A patch that changes a capability's semantics
changes its fingerprint or fails a required check, and only that capability is
quarantined.

### 3.3 What does not change

- Leases, generations, retirement on version change, two-snapshot evidence,
  F3 pre-dispatch refresh, durable intent and readback.
- Registry transport bounds, polling cadence, cache, rollback and replay
  refusal.
- No URL, tool, provider, argument or code can come from registry data.
- Unknown capability, profile or adapter IDs fail closed.
- Fallback stays zero.

## 4. Why a family and not "any version that passes"

A probe that passes is observation, and observation cannot authorize itself
(ADR-020). The family entry is the authority. It is signed after review of at
least one reference version and states exactly which capabilities, with which
fingerprints, Josh accepts for that monthly line.

Home Assistant ships one minor release a month (`YYYY.M.0`) with patch
releases after it. New features and breaking changes land in the minor release.
So the family boundary falls where semantic change is expected. Each monthly
release still needs its own signing round. Each patch no longer does.

## 5. What stays signed, and what is lost

Stays signed:

- **The family entry, its fingerprints and its expiry.** They are the
  authority.
- **Holds and revocations.** They must reach the device without an
  Engineering release (section 7).
- **Each monthly release.** A new `YYYY.M` needs a new family entry, because
  a minor release can change semantics that no compiled fingerprint covers.
- **Write-capable capabilities under option C** (section 6).

Lost for a family-admitted patch: recorded source and image provenance. An
exact entry records the source commit, tree, archive digest, OCI index and
per-architecture manifests of the reviewed release. A family entry cannot
record them for a patch that did not exist when it was signed. Today's
observation interface does not expose the running Core image digest either
([Core registry](CORE_RELEASE_REGISTRY.md): "Do not describe version
agreement as a cryptographic running-image proof"). So a family-admitted
patch is admitted on Josh's signed family decision plus the live
per-capability evidence, with no recorded provenance for that patch.
Health and audit must say so (section 8).

## 6. Write-capable capabilities [JOSH]

`CoreCapabilityClass.mutation_capable` (`models.py:88`) names the classes that
can change Home Assistant: typed helper and ordinary operations, F3 mutation
verification, governed configuration, registry, exposure, label, deletion,
helper options and scene operations.

- **FF:** `write_scope: reads_and_writes`. Writes are admitted under the
  family like reads, gated by the same fingerprints. External approval, exact
  target binding, F3 pre-dispatch refresh and readback are unchanged.
- **C:** family entries are `reads_only`. A write-capable capability on a
  family-admitted patch stays `positive_authority_missing` until an exact
  entry is signed for that patch. Reads keep working after a patch update.
  Writes wait for one signing round, as today.

Recommendation: **C** for the first release of this feature. It removes the
common pain (reads lost after a routine patch) and leaves write admission as it
is. FF can follow once the family path has run through a few patches.

## 7. Holds and revocation

- Today's `ReleaseRevocation` names one exact version
  (`signed_registry/models.py:793`). It stays.
- Add a family revocation: a signed tombstone for one `family_id`. It revokes
  every admission that came from that entry. It does not touch exact entries.
- Add a patch hold, expressed as `excluded_patches` in a re-signed family
  entry. A sequence-newer envelope replaces the old entry, and the
  existing replay and rollback refusal stops an older envelope coming back.
- Denial still wins over every positive source, and a malformed cache or
  incomplete persistence still denies the whole Core surface, as today.

## 8. Health and audit

Additive, bounded, closed values only:

- `authority_basis` per capability: `compiled_exact`, `signed_exact` or
  `signed_family`.
- `provenance`: `recorded` for compiled and exact authority, `not_recorded`
  for family authority.
- The family id and the reference versions (bounded) when the basis is
  `signed_family`.
- Closed refusal reasons: `family_patch_excluded`, `family_patch_below_minimum`,
  `family_write_scope`, `family_revoked`.

These are public output schema changes and need review in the PR that adds
them.

## 9. ha-mcp

ha-mcp has its own registry and its own admission model (ADR-007, ADR-023):
exact per-release entries, a review-time family compiler and per-tool
admission. This design does not change it.

If Josh accepts section 0 item 1 for Core, the same supersession question
applies to ADR-007's runtime rule for ha-mcp. That is a separate design,
because ha-mcp's evidence is a tool catalog and response envelopes, not Core
probes. Not checked here: whether ha-mcp's per-tool fingerprints are complete
enough to act as the family gate.

## 10. Negative tests the build must carry

- An observed version outside the family (another month, another year, a
  four-part or suffixed version) is refused.
- An excluded patch and a patch below `minimum_patch` are refused with their
  closed reasons.
- A capability with a changed semantic fingerprint is quarantined while its
  siblings stay admitted.
- A family-revoked entry withdraws every admission it made at the next
  verified refresh and at acquisition; exact entries are unaffected.
- An older envelope that still has the entry is refused (rollback).
- Under C, a write-capable capability on a family-admitted patch is
  `positive_authority_missing`, and its read siblings are admitted.
- A family entry naming an unknown profile, adapter or capability grants
  nothing.
- An exact entry and a family entry for the same version select the exact
  entry.
- Health shows `signed_family` and `provenance: not_recorded`, and no raw
  version list beyond the bound.

Every guard gets a mutant, and each mutant must make at least one test fail.

## 11. 2.15 build plan

| PR | Scope | Protected files | Review |
| --- | --- | --- | --- |
| 1 | Family entry model, family revocation, journal schema version, parser negative tests | `ha_core_readmission/registry_models.py`, `signed_registry/models.py` (if the revocation type is shared) | Codex security review, one round (register: "build in 2.15 with Codex") |
| 2 | Runtime admission: family selection in `matches` and `_positive`, write scope, ordering, closed reasons | `ha_core_readmission/models.py`, `coordinator.py`, `registry.py` | Cursor, security section |
| 3 | Health and audit fields (section 8) | health projection, audit, output schema | Cursor |
| 4 | Signing utility, runbook, this document's acceptance section | signing scripts, `docs/CORE_RELEASE_REGISTRY.md`, `docs/CORE_REGISTRY_ONE_TAP_RUNBOOK.md` | Cursor |

All four need Josh's named OK for their protected files. Live acceptance
(sign a family entry for the installed monthly release, then observe a patch
update) is a separate owner-authorized stage.

## 12. Not checked

- ha-mcp per-tool fingerprint completeness (section 9).
- Whether every compiled semantic fingerprint is stable across real Core
  patch releases. That needs CI lanes for at least two patches of one month.
  The 2026.9.0/.1/.2 lanes are the nearest existing evidence; this design
  did not re-run them.
- The exact health and audit schema files the PR 3 fields touch.
