# HAMCP-950: Core 2026.12.4 CI binding, current slot (release 2.22.0)

This adds the reviewed binding, lane fixture and per-lane source records for Core
2026.12.4 and makes it the current Core of the CI support window. It follows the
HAMCP-867 pattern without per-Core owner signing (Josh D17). It is not a signed
admission, a registry candidate, a CI attestation, or approval to upgrade a live
system. The same pull request declares version 2.4.2-beta.28; apart from that
version line there is no runtime change.

Window after this change: Core `current` 2026.12.4, `rollback` 2026.12.3, no
`candidate`; 2026.12.2 left the window.

The Home Assistant Core release list was read on 2027-01-01 at 22:40 CST:
2026.12.4 (published 2026-12-28) was the newest stable release, and 2027.1.0b0 was
a prerelease.

## Exact source and image

The [provenance fixture](../../../tests/fixtures/core_2026_12_4_lane_provenance.json)
binds stable tag `2026.12.4` to commit `cd52891c1d391d0dcb625381e3a9462a06baab25`,
tree `c0f264d03234e35c0fa0f3c9fde90ad38c567d27`, and source archive SHA-256
`0f69cebfdb0fedd120753a12e88d878ce6a16b67bbdbfb14e4ac887bb6562e3e`. The
[source record](../hamcp315/core-sources/2026.12.4.json) holds the hash of every
manifest path in that archive (602 present of 603).

- OCI index: `sha256:c3df3045f5b54ba0d889fe0f584284fb0c0feb249e2cfd93c1908e831d6cbfea`.
- linux/amd64 manifest: `sha256:5501371073e240d0577c82c5558e1020849de6b9d33547cdffd06983b68d5bdc`.
- linux/arm64 manifest: `sha256:f69e2ed497d2b2254c7646ee985d04c1761a290b6224b03d41bdd62f48490276` (provenance only; not executed).

Provenance: these values were read with the repository's own
`core_evidence_sources.source()` and `image_provenance()` from the public GitHub
tag, the GitHub source archive and the `ghcr.io/home-assistant/home-assistant`
index on 2027-01-01 at 22:41 CST, not derived. The same generator reproduces the
seven committed 2026.12.3 files byte for byte.

## O3 comparison against 2026.12.3

[`source-comparison.json`](source-comparison.json) is the `core-o3-comparison-v1`
result of `compare_sources` over all 603 paths in
`ci/core-contract-read-files.json` (2026.12.3, commit
`88cf139e2cae5a6b00e7c4ee747b0cf28178b572`, against 2026.12.4). GitHub reports the
tag range as 30 commits and 70 files; **one of them is a contract-read file**:
`homeassistant/const.py`, where `PATCH_VERSION` 3 becomes 4. The other 602
manifest paths (counting `helpers/condition.py`, absent in both) are
byte-identical.

Against the signed baseline 2026.11.3 the differing set is 195 files, as for
2026.12.3.

## Binding review

No device or entity registry, HTTP config store or storage module changed, so the
`CoreBinding` fields carry over from 2026.12.3: child-device name parts
unchanged, typed operations on, child consumer 9.2.0, HTTP store major version 3.
`components/matter/helpers.py` (the Thread/Matter A2 node-device identifier) is
unchanged. These are source-reading judgments, not executed proof.

## Per-lane source records

| Lane | Record | sha256 | Files | Differ from 2026.12.3 |
|---|---|---|---|---|
| security_metadata | `hamcp134/lane/core-security-metadata-source-hashes-2026.12.4.json` | `e8e6fff6…9359` | 33 | 0 |
| thread_matter_topology | `hamcp231/lane/core-thread-matter-source-hashes-2026.12.4.json` | `91283d76…6ce6` | 38 | 1 (`const.py`) |
| marketplace_read | `hamcp290/lane/core-marketplace-source-hashes-2026.12.4.json` | `95456da8…697e` | 75 | 1 (`const.py`) |
| device_configuration_entity | `hamcp297/lane/core-device-configuration-source-hashes-2026.12.4.json` | `2452e2d9…9719` | 42 | 1 (`const.py`) |

created_object reads the O3 record `hamcp315/core-sources/2026.12.4.json`.
helper_value reads no record; it needs only its `REVIEWED_ANCHORS` entry.

## How it is proven on 2026.12.4

The pull-request run of "Automated Core release evidence" follows the current
slot. This change makes 2026.12.4 current, so its own pull request runs the
evidence groups on it and needs no separate proof pull request. The coverage
groups and "Core evidence coverage 2026.12.4" must be green there; a skipped job
is not a pass. The pull request's description names the run and its jobs. If the
binding, fixture, lane records or harness files change after that run, the
workflow runs again on the new head.

## What was not checked

- The 2026.12.4 image was not booted on a developer machine; CI is the first
  runtime evidence.
- Production digest not compared: Home Assistant OS most likely runs a
  machine-specific image, not this index. The acceptance path on a pull request
  checks the source (version, commit, tree, archive), not the image index.
- The other 69 files of the upstream range are outside the contract-read manifest
  and were not reviewed.
- The dashboard-disposable lane's pinned Core, the frontend profile and any live
  Home Assistant behavior.
