# HAMCP-663: Core 2026.12.1 CI binding and window rotation (release 2.16.0)

This rotates the CI support window to Core 2026.12.1 and adds its reviewed binding,
lane fixture and per-lane source records. It follows the HAMCP-636/653 pattern
without per-Core owner signing (HAMCP-656, Josh D17 Q-H). It is not a signed
admission, a registry candidate, a CI attestation, or approval to upgrade a live
system. Nothing under `hass_mcp_engineering_beta/`, `.release/`, `upstream-trust/`,
`.github/workflows/`, `config.yaml` or `Dockerfile` changes; there is no runtime
change and no protected file is touched.

Window after this change: Core `current` 2026.12.1, `rollback` 2026.12.0, no
candidate. Before: `current` 2026.12.0, `rollback` 2026.11.3.

## Exact source and image

The [provenance fixture](../../../tests/fixtures/core_2026_12_1_lane_provenance.json)
binds stable tag `2026.12.1` to commit `75c9cebdc3bfc891520c653592443fd8d13ca88c`,
tree `72cb59983b3ee38562486ace946d8c12a6bb309a`, and source archive SHA-256
`e65741f826ba1cf8bcf3db6e51b39cfd9f4023f773c504f3f55d2b7d7792afca`. The
[source record](../hamcp315/core-sources/2026.12.1.json) holds the hash of every
manifest path in that archive (534 present of 535).

- OCI index: `sha256:fabc5f84d03dec802ed41cf744f6b66440d5b02a93ab5760d30e6b18d0abd630`.
- linux/amd64 manifest: `sha256:0a3a7badf29b52b8dc757e75f655252735d1b90a6858182befbb70a73161662b`.
- linux/arm64 manifest: `sha256:3cef7daf01d1231f8a1f55ef4f15ea96ada98fabeef664056cacc38e1dd0cf88` (provenance only; not executed).

Provenance: every value above was read from the public GitHub tag, the GitHub
source archive and the `ghcr.io/home-assistant/home-assistant` index at 2026-12-08,
not derived. The record hashes come from the repository's own
`archive_hashes` and `render` (HAMCP-290 generator), which reproduce the committed
2026.12.0 records byte for byte. **The production digest was not compared (no live
access).**

## O3 comparison against 2026.12.0

[`source-comparison.json`](source-comparison.json) is the
`core-o3-comparison-v1` result of `compare_sources` over all 535 paths in
`ci/core-contract-read-files.json` (2026.12.0, commit
`7574142344f54a1d052918c7ecb7c5172f2a7dcb`, against 2026.12.1). GitHub reports the
tag range as 59 commits and 138 files; **4 of them are contract-read files**, the
other 531 manifest paths (counting `helpers/condition.py`, absent in both) are
byte-identical:

| File | Change |
|---|---|
| `components/light/services.yaml` | the `light.turn_on` number selector under the brightness-support filter changes its `min` from -225 to -255 (a typo correction in a UI selector) |
| `components/template/cover.py` | the stored extra data and the restore path gain four tilt fields (`open_tilt_position`, `closed_tilt_positions`, `tilt_start_angle`, `tilt_end_angle`) |
| `const.py` | `PATCH_VERSION` 0 becomes 1 |
| `helpers/json.py` | `find_paths_unserializable_data` (the diagnostic that locates unserializable data) tracks ancestors, reports a cycle, and catches any exception from `dump` or `as_dict`; `dump` itself is unchanged |

Against the signed baseline 2026.11.3 the differing set is 162 files (the 160 of
HAMCP-636 plus `light/services.yaml` and `helpers/json.py`); that count is pinned in
`tests/test_core_release_evidence.py`.

## Binding review

None of the four is a device or entity registry, the HTTP config store, or the
storage module, so the `CoreBinding` fields carry over from 2026.12.0:
child-device name parts unchanged, typed operations on, child consumer ha-mcp
9.2.0, HTTP store major version 3. `components/matter/helpers.py` (the Thread/Matter
A2 node-device identifier, lines 308-317) is unchanged. `ci.yml` already loads
`kitchen_sink:` for Core 2026.9 or later, so no workflow change is needed.
These are source-reading judgments, not executed proof; the CI lanes are the
executed proof.

## Per-lane source records

| Lane | Record | sha256 | Files | Differ from 2026.12.0 |
|---|---|---|---|---|
| security_metadata | `hamcp134/lane/core-security-metadata-source-hashes-2026.12.1.json` | `7728a8f7…03c3` | 33 | 1 (`helpers/json.py`) |
| thread_matter_topology | `hamcp231/lane/core-thread-matter-source-hashes-2026.12.1.json` | `1a7e3b32…976f` | 38 | 2 (`const.py`, `helpers/json.py`) |
| marketplace_read | `hamcp290/lane/core-marketplace-source-hashes-2026.12.1.json` | `a2faf992…0f28` | 75 | 2 (`const.py`, `helpers/json.py`) |
| device_configuration_entity | `hamcp297/lane/core-device-configuration-source-hashes-2026.12.1.json` | `d618606a…7afe88` | 42 | 2 (`const.py`, `helpers/json.py`) |

created_object reads the O3 record `hamcp315/core-sources/2026.12.1.json`; none of
its 37 profile files differ. helper_value reads no record; it needs only its
`REVIEWED_ANCHORS` entry (148 profile files; only `const.py` differs). Per lane:
`const.py` is the patch number; `helpers/json.py` changes only the
diagnostic finder named above, not the JSON encoder or `dump`, which the lanes'
reads depend on. `light/services.yaml` and `template/cover.py` sit in the typed
power and config-entry helper-options profiles; neither is a record of a lane
that this change adds, and neither changes a registry, store, or service
contract Engineering sends (judgment from the patches, not executed).

## Version-gate allowlist

Rotating the window leaves six `2026.11.3` literals in runtime Python outside the
window, so `tests/test_version_gate_lint.py` required each to be classified in
`ci/version-gate-allowlist.json`. The runtime files are unchanged; only the
classification entries were added or updated (a judgment, listed for review).

## Live check (architect's report, not evidence of this change)

The architect reports that HA Admin's Core 2026.12.1 check passed at 22:02 CST on
production beta.19: `admitted_compatible`, observed 2026.12.1, 39 compatible, 0
withheld, fallback 0, every read passed including the delegated `ha_get_state`, and
authority was down 79 s during the update. This is the architect's summary of a
check Josh pasted, not something this pull request ran, and it does not stand in
for the CI lanes. It also reports that the dashboard frontend profile is still
2026.11.3 on Core 2026.12.1; this change adds no 2026.12.x frontend profile.

## Notes for the release docs

- Core 2026.12.1 (59 commits since 2026.12.0) is now the CI current Core.
  2026.12.0 is the rollback and was never owner-signed; the signed baseline
  stays 2026.11.3.
- `template` cover: the restored state now includes the four tilt options, and a
  restore drops a saved tilt value whose option was removed from the template
  (`check_tilt_capabilities`). Observable only on a template cover with tilt
  options across a restart.
- `light.turn_on`: the UI number selector's `min` is -255 instead of -225; no
  Engineering schema reads `services.yaml`.
- Per-Core signing is not part of this rotation (D17).

## What was not checked

- Production digest not compared (no live access); whether the running house
  image equals this digest is unverified.
- The Core evidence groups run only from `main` (`core-release-evidence.yml`
  and `core_evidence_workflow.py`); none has run on 2026.12.1. They need this
  binding on `main`. **Until release 2.16.0 reaches `main`, the scheduled
  `core-release-evidence` run on `main` refuses 2026.12.1 with
  `core-release-refused-2026.12.1` ("binding PR required"). That is expected**
  (scheduled run 47942155092 of 2026-12-07 did exactly this on `main` at
  `d2f636bc`).
- The 2026.12.1 image was not booted here; the Real HA, Alarmo and baseline lanes
  in the pull-request tier are the first runtime evidence.
- The other 134 files of the upstream range are outside the contract-read manifest
  and were not reviewed.
- The frontend profile and any live Home Assistant behavior.
