# HAMCP-156: Core compatibility by capability, not by exact version — design

Status: design only (release 2.14.0, tracker HAMCP-590). Built in 2.15.0 as
[ADR-025](architecture/ADR-025-CAPABILITY-BASED-CORE-COMPATIBILITY.md); see the
amendment at section 6. The design itself made no runtime, test, schema,
version or protected-path change. The build was planned for 2.15
(register row HAMCP-156, Josh Q6: "design in 2.14, build in 2.15").
Citation pin: `a1d317cb2bb6ad7e1b99af1f25282496345cc0c0` (`release/2.14.0`
at 2.4.2-beta.17). Citations are at that pin, relative to
`hass_mcp_engineering_beta/ha_mcp_engineering/` unless a full path is given.
The tip checked is `08ba21702d311673dec3cb6faf07fd06d485f281`: from the pin to
that tip, only `version.py` changes under that directory, so the cited lines
still hold.

## 0. Decisions this design needs [JOSH]

Items 2 and 3 are decided. Josh answered both on 2026-12-02 with "QC B+C"
(recorded as Q-C in the 2.14.0 release decision record): basis B for item 2
and option C for item 3. Items 1 and 4 remain open.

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
   The "QC B+C" answer to items 2 and 3 does not supersede ADR-007 or the
   exact-version rule in the Core registry. That still needs Josh's explicit
   word when the 2.15 build (HAMCP-603) is approved.
2. **Admission basis for an unreviewed patch (section 3.3).** Today's
   per-capability check does not compare Core behaviour: it compares the
   compiled contract with itself after a boolean probe passes (section 2).
   A family-admitted patch would therefore be admitted on one of:
   - **A. a new observed-behaviour digest**, computed from Core's actual
     responses and signed in the family entry. This is new probe and
     evidence architecture, and some classes have no response to digest; or
   - **B. the boolean probes, accepted as coarse admission**, with health
     and audit saying so.

   **Decided: B** (Josh, "QC B+C"). An unreviewed Core patch release is
   admitted on today's boolean capability probes, and health and audit state
   that basis (section 8). Option A, a response digest, is filed as HAMCP-604
   (Backlog, 2.15.0 or later) for later evaluation.
3. **Write-capable capabilities (section 6):** FF or C. **Decided: C** (Josh,
   "QC B+C"). Capability admission is for reads only. The write side stays
   exact-version, signed per Core release.
4. **Recorded provenance (section 5):** accept that a family-admitted patch
   has no recorded source commit or image digest, or keep exact entries.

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

`CoreReleaseEntry` (`registry_models.py:60`) carries one `version` that must be
a full `X.Y.Z` (`_VERSION`, `registry_models.py:20`), plus the source commit,
tree, archive digest, OCI index and per-architecture manifests, the evidence
digest, a probe profile and its digest, and one `CoreProfileReference`
(capability, profile, version, adapter, `contract_fingerprint`) per capability.

### 2.1 Where the exact version is bound

The exact version string is compared in each of these lookups. A family path
has to handle every one of them; changing one alone fails closed.

| Lookup | Exact comparison | Family path |
| --- | --- | --- |
| `ReleaseRegistryAuthority.entry_for` (`ha_mcp_readmission/registry.py:88-103`) | `entry.server_name == server_name and entry.version == version` | Add a separate Core family lookup. This class is shared with ha-mcp, whose behaviour must not change. |
| `ReleaseRegistryAuthority.revoked` (`ha_mcp_readmission/registry.py:105-109`) | `item.server_name == server_name and item.version == version` | Keep exact revocation. Add revocation by `family_id` (section 7); a family tombstone has no version, so this matcher cannot see it. |
| `SignedReleaseRegistry.refresh_for_missing_release` (`ha_mcp_readmission/registry.py:476-490`), called from `runtime.py:834-837` when `compiled_exact_authority` is empty | skips the refresh only when `entry_for` or `revoked` matches | Treat a family-covered patch as present, or leave it under the existing rate limit; the build states which. |
| `CoreReleaseRegistry.probe_profile_for` (`ha_core_readmission/registry.py:47-56`) | `revoked`, then `compiled_probe_profile`, then `entry_for` | Fall back to the family entry's probe profile after the exact lookups. |
| `CoreReleaseRegistry.selections` (`ha_core_readmission/registry.py:58-100`) | `revoked`, `compiled_exact_authority`, `entry_for`; stamps `subject_version=version` | Resolve the family after exact; stamp the observed version as today. |
| `CoreReleaseRegistry.selection_token` (`ha_core_readmission/registry.py:102-106`) | through the two above | Follows them. |
| `compiled_probe_profile` (`probe_profiles.py:53-60`) | `SUPPORTED_CORE_RELEASES`; also used directly by `source.py:146`, `routes.py:741` and `runtime.py:1771` | Unchanged: compiled authority stays exact. |
| `compiled_exact_authority` (`profiles.py:1439-1443`) | `SUPPORTED_CORE_RELEASES` | Unchanged. |
| `CoreAuthoritySelection.matches` (`models.py:531-536`) | `subject_version == observation.version` | Unchanged, because `selections` stamps the observed version. |

Exact revocation and exact-entry precedence stay as they are.

### 2.2 What the per-capability check compares

For each profile, `CoreCapabilityEvidence.contract_fingerprint_for`
(`models.py:352-367`) returns the compiled fingerprint only when the
observation was stable across both snapshots, the passed checks equal the
profile's `required_checks`, and, for a semantic class
(`CoreCapabilityClass.semantic`, `models.py:110`), the evidence's
`semantic_fingerprint` equals the profile's `contract_fingerprint`.

That evidence does not come from Core's responses. `contract_fingerprint`
hashes the compiled profile: its ids, check names and response contract
(`profiles.py:109-141`). When a boolean probe passes, `source.py:172-184`
stamps `passed_checks` with the profile's own `required_checks` and, for a
semantic class, `semantic_fingerprint` with the profile's own
`contract_fingerprint`. The two snapshots are stable when those stamped
records agree (`observation.py:233`). So the check confirms that the selected
authority names the compiled contract, and that the boolean probe passed. It
does not detect a change in Core's behaviour that the probe still accepts.

The probes differ in how much they constrain:

- **Transport readiness only.** `core.template_semantics` and
  `core.integration_inspection_metadata_read` on `websocket_ok`;
  `core.typed_helper_operation` on `state_shape`; governed configuration,
  entity registry, scene, F3 mutation verification and the other
  signed-later classes on `rest_ok and websocket_ok` (`source.py:256-327`).
  The comments at `source.py:256-263` and `:280-295` say the probe is not
  the semantic contract.
- **Shape-constrained.** Under a strict probe profile, the direct device
  registry read needs an exact field set (`device_registry.py:228-233`,
  `source.py:210-218`). A device record with an extra field fails it.

For an exact version this is safe enough because a person reviewed that
version's source and CI evidence before signing it. The compiled contract
and the probe are not the review.

A failure quarantines only that capability (`coordinator.py:1011-1024`:
`capability_observation_unstable`, `semantic_contract_unverified` or
`capability_contract_changed`). Only then is positive authority looked up
(`_positive`, `coordinator.py:1086`). Without it the capability is
`positive_authority_missing`.

So for each Core patch Josh signs a new entry whose capability list and
fingerprints are usually identical to the previous patch's. The entry adds the
patch's version string, provenance and evidence digest, and it is the only
record that someone reviewed that patch.

### 2.3 Already true, kept unchanged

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
   the boolean probes for the capability passed, and the selected reference
   names the compiled `contract_fingerprint` (section 2.2). That is basis B,
   the decided basis (section 3.3). Basis A, which would also require the
   observed-behaviour digest to equal the signed one, is not in the first
   build (HAMCP-604).
5. For a write-capable class, `write_scope` allows it (section 6).
6. The existing cross-surface checks still hold. For example, the child-device
   probe profile still needs the exact ha-mcp device adapter at catalog
   publication and at final acquisition.

An exact entry still wins over a family entry for the same version. Compiled
exact authority still wins over both (`_positive` ordering).

Step 4 under basis B is today's code. It shows that Engineering's compiled
contract is the one Josh signed and that the boolean probe passed on the
patch. It does not show that the patch behaves as the reviewed reference
versions did. A behaviour change that the probe still accepts is admitted.
Only a change the probe rejects, such as an extra device-record field under a
strict profile, quarantines that capability.

### 3.3 Admission basis (decided: B)

Josh, "QC B+C" (section 0, item 2): basis B. Basis A is not built in the
first release; HAMCP-604 (Backlog, 2.15.0 or later) is its later evaluation.

- **A. Observed-behaviour digest.** Each family-eligible capability gets a
  digest of a normalized Core response (for example the field set and types
  of the response its probe reads), computed in `source.py` instead of the
  stamped compiled value. The family entry signs the digests seen on the
  reference versions, and a patch whose digest differs is quarantined. Cost:
  new probe and evidence architecture, a new evidence schema, and new
  reference evidence. Some classes have no response to digest: template
  semantics, writes and F3 verification are judged on transport readiness
  today. Those would stay exact-only under A.
- **B. Coarse-probe admission, disclosed.** Admit on today's boolean probes.
  Health and audit say the capability was admitted on transport and shape
  probes for an unreviewed patch, not on a behaviour comparison (section 8).
  Josh limits exposure through the capability list he signs into each family
  entry and through the write scope (section 6).

The recommendation was **B with C** for the first release, and that is what
was decided. It removes the common pain and claims nothing the code does not
do. A can follow per capability, where a probe reads a response worth
digesting (HAMCP-604).

### 3.4 What does not change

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
least one reference version, and states which capabilities Josh accepts for
that monthly line and on which basis (section 3.3).

The family entry does not prove that a later patch behaves like the reviewed
reference. Under basis B it rests on two things: Home Assistant ships one
minor release a month (`YYYY.M.0`), and new features and breaking changes land
in that release, with patch releases after it carrying fixes. A patch fix can
still change behaviour that a coarse probe accepts. Under basis A the digest
narrows that for the capabilities it covers. Each monthly release still needs
its own signing round. Each patch no longer does.

## 5. What stays signed, and what is lost

Stays signed:

- **The family entry, its fingerprints and its expiry.** They are the
  authority.
- **Holds and revocations.** They must reach the device without an
  Engineering release (section 7).
- **Each monthly release.** A new `YYYY.M` needs a new family entry, because
  a minor release can change semantics that neither the compiled fingerprint
  nor a boolean probe detects.
- **Write-capable capabilities under option C** (section 6).

Lost for a family-admitted patch: recorded source and image provenance. An
exact entry records the source commit, tree, archive digest, OCI index and
per-architecture manifests of the reviewed release. A family entry cannot
record them for a patch that did not exist when it was signed. Today's
observation interface does not expose the running Core image digest either
([Core registry](CORE_RELEASE_REGISTRY.md): "Do not describe version
agreement as a cryptographic running-image proof"). So a family-admitted
patch is admitted on Josh's signed family decision plus the live
per-capability probes (section 3.3), with no recorded provenance for that
patch.
Health and audit must say so (section 8).

## 6. Write-capable capabilities (decided: C; amended 2026-12-04 to read-back writes)

> **Amendment (2.15.0 build, HAMCP-603).** Josh, 2026-12-04, "Q2 a" (D2), revised
> the 2.14 decision "QC B+C" below: writes whose result Engineering reads back
> and confirms are admitted by the same capability checks as reads (19 compiled
> profiles are mutation-capable; PR4 added the `input_text` state readback).
> The 2.14 text below said backup creation, reload and the restarts, and notify,
> stay exact-version. Josh, 2026-12-06, "Pins c" (D31) accepted the landed
> behaviour for 2.15 instead: on an unlisted, not-held Core with a fresh signed
> registry, reload, add-on restart and HA restart are admitted on capability
> checks (each still needs an approved plan), backup creation stops only because
> ha-mcp 9.2.0 holds it, notify has no Core version pin, and a held or revoked
> Core gets no admission. HAMCP-630 (2.16) decides whether these four need a Core
> version pin and how. Option C below is superseded for every capability. The same day, "Q3 156
> replaces it, close it" (D3) gave the supersession that section 0 item 1 had
> held for the build; see
> [ADR-025](architecture/ADR-025-CAPABILITY-BASED-CORE-COMPATIBILITY.md). The
> build admits on capability checks against a fresh signed registry and does not
> add the family entries this section describes. The text below is the 2.14
> design record, unchanged.


Josh, "QC B+C" (section 0, item 3): option C. Capability admission is for
reads only, and the write side stays exact-version, signed per Core release.

`CoreCapabilityClass.mutation_capable` (`models.py:88`) names the classes that
can change Home Assistant: typed helper and ordinary operations, F3 mutation
verification, governed configuration, registry, exposure, label, deletion,
helper options and scene operations.

- **FF:** `write_scope: reads_and_writes`. Writes are admitted under the
  family like reads, gated by the same probes. Today those are transport
  readiness for every write class (section 2.2). External approval, exact
  target binding, F3 pre-dispatch refresh and readback are unchanged.
- **C:** family entries are `reads_only`. A write-capable capability on a
  family-admitted patch stays `positive_authority_missing` until an exact
  entry is signed for that patch. Reads keep working after a patch update.
  Writes wait for one signing round, as today.

Recommendation, now decided: **C**. This is the only write recommendation in
this design, and it does not depend on section 0 items 2 or 4. Reads keep working
after a routine patch, and write admission stays as it is. Under C the family
still admits the semantic read classes whose probe is transport readiness
only, such as template semantics; section 3.3 and the health text cover that.
FF needs its own decision later, and under basis B it would admit writes on
transport readiness.

## 7. Holds and revocation

- Today's `ReleaseRevocation` names one exact version
  (`signed_registry/models.py:793`). It stays.
- Add a family revocation: a signed tombstone for one `family_id`. It revokes
  every admission that came from that entry. It does not touch exact entries.
  `revoked` matches on version only (section 2.1), so the family path needs
  its own revocation lookup by `family_id`, checked in `probe_profile_for`
  and `selections` before the family entry is used.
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
- `admission_gate` for a `signed_family` capability: `boolean_probe` (basis
  B, decided). `observed_digest` is reserved for basis A if HAMCP-604 adopts
  it later. Health text for
  `boolean_probe` says the capability was admitted on transport and shape
  probes for an unreviewed patch, not on a comparison of Core's behaviour.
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

Version and family:

- An observed version outside the family (another month, another year, a
  four-part or suffixed version) is refused.
- An excluded patch and a patch below `minimum_patch` are refused with their
  closed reasons.
- An observed patch inside a signed family is selected only after
  `selections` resolves the family, and `probe_profile_for` returns the
  family's probe profile for it.
- An exact entry and a family entry for the same version select the exact
  entry; compiled exact authority wins over both.
- An older envelope that still has the entry is refused (rollback).
- A family entry naming an unknown profile, adapter or capability grants
  nothing.

Revocation:

- A family tombstone removes that family's selections on the next verified
  refresh and at acquisition; exact entries and exact revocations are
  unaffected.
- An exact revocation of a patch inside a family still denies it.
- ha-mcp's `entry_for` and `revoked` results are unchanged by the Core family
  lookup.

Admission basis (section 3.3):

- A probe fixture whose Core payload changes in a way the boolean probe still
  accepts. Under B, the stamped `semantic_fingerprint` is unchanged and the
  capability stays admissible under a family entry, with `admission_gate:
  boolean_probe`. This pins the disclosed limit of the decided basis B. (Under
  A, HAMCP-604, the same fixture would quarantine the capability.)
- A device record with an extra field under a strict probe profile: that
  capability is withheld, and its siblings stay admitted.
- Under C, a write-capable capability on a family-admitted patch is
  `positive_authority_missing`, and its read siblings are admitted.
- Health shows `signed_family`, `provenance: not_recorded` and the
  `admission_gate`, and no raw version list beyond the bound.

Every guard gets a mutant, and each mutant must make at least one test fail.
The mutants cover the real probe code, not only a test double:

- Only if HAMCP-604 later adopts A: a mutant where `source.py` keeps copying
  the compiled `contract_fingerprint` instead of computing the observed
  digest must fail the payload-change fixture. Injecting a mismatched
  fingerprint into a test double does not count.
- Under B, a mutant that drops a probe condition (for example admits
  `core.direct_device_registry_read` without the strict field-set check)
  must fail the extra-field fixture.
- A mutant that skips the `family_id` revocation lookup, and one that lets a
  family entry win over an exact entry, must each fail.

## 11. 2.15 build plan

| PR | Scope | Protected files | Review |
| --- | --- | --- | --- |
| 1 | Family entry model, family revocation, journal schema version, parser negative tests | `ha_core_readmission/registry_models.py`, `signed_registry/models.py` (if the revocation type is shared) | Codex security review, one round (register: "build in 2.15 with Codex") |
| 2 | Runtime admission: family lookup and `family_id` revocation behind every lookup in section 2.1 (`probe_profile_for`, `selections`, `refresh_for_missing_release`), write scope (reads only, option C), ordering, closed reasons. No observed digest: basis B is decided, and basis A is HAMCP-604 | `ha_core_readmission/registry.py`, `coordinator.py`, `models.py`, `ha_mcp_readmission/registry.py` (shared authority class; ha-mcp behaviour unchanged) | Cursor, security section |
| 3 | Health and audit fields (section 8) | health projection, audit, output schema | Cursor |
| 4 | Signing utility, runbook, this document's acceptance section | signing scripts, `docs/CORE_RELEASE_REGISTRY.md`, `docs/CORE_REGISTRY_ONE_TAP_RUNBOOK.md` | Cursor |

All four need Josh's named OK for their protected files. Live acceptance
(sign a family entry for the installed monthly release, then observe a patch
update) is a separate owner-authorized stage.

## 12. Not checked

- ha-mcp per-tool fingerprint completeness (section 9).
- How often a real Core patch changes behaviour that today's boolean probes
  accept. That needs CI lanes for at least two patches of one month that
  compare responses, not only probe results. The 2026.9.0/.1/.2 lanes are the
  nearest existing evidence; this design did not re-run them.
- Which capabilities have a Core response worth digesting under basis A.
  That is now HAMCP-604's question, not this build's.
- The exact health and audit schema files the PR 3 fields touch.
