# HAMCP-698: Core 2026.12.2 CI binding and window rotation (release 2.17.0)

This rotates the CI support window to Core 2026.12.2, the Core production runs,
and adds its reviewed binding, lane fixture and per-lane source records. It
follows the HAMCP-663 pattern without per-Core owner signing (Josh D17). It is
not a signed admission, a registry candidate, a CI attestation, or approval to
upgrade a live system. Nothing under `hass_mcp_engineering_beta/`, `.release/`,
`upstream-trust/`, `.github/workflows/`, `config.yaml` or `Dockerfile` changes;
there is no runtime change and no protected file is touched.

Window after this change: Core `current` 2026.12.2, `rollback` 2026.12.1, no
candidate. Before: `current` 2026.12.1, `rollback` 2026.12.0. ha-mcp stays 9.2.0.

## Exact source and image

The [provenance fixture](../../../tests/fixtures/core_2026_12_2_lane_provenance.json)
binds stable tag `2026.12.2` to commit `9bb855bb1b7c3ac0427c71e3f6a77af9b6a27dcd`,
tree `2aa300eb7f09019e534d556340a1328871e4277e`, and source archive SHA-256
`a138b1745a6389fd33b6220cc0dbe6b04b5b21757ba823ca7a5defffda7fe8be`. The
[source record](../hamcp315/core-sources/2026.12.2.json) holds the hash of every
manifest path in that archive (534 present of 535).

- OCI index: `sha256:03c0f60f78b6957be16883a996aca11ba3b8bb9cdde4110e6f926a85cdcb2c6d`.
- linux/amd64 manifest: `sha256:43ce996bc9aa97a742da4b48b864875d2c8254cf2ff5836abbcb091ed9e629ac`.
- linux/arm64 manifest: `sha256:4003b64579a9a0a585f141ae49a4213d92fa808af47813c8ea7f40bffeba824f` (provenance only; not executed).

Provenance: every value above was read with the repository's own
`core_evidence_sources.source()` and `image_provenance()` from the public GitHub
tag, the GitHub source archive and the `ghcr.io/home-assistant/home-assistant`
index at 2026-12-11 22:11 CST, not derived. No reviewed evidence held the
2026.12.2 digest before this change. On the PR, the acceptance path re-checks
the source (version, commit, tree, archive), not the image index, and refuses any
difference (`reviewed_binding_mismatch`). The index digest was read independently
by the architect from ghcr and re-read by Cursor r1; both match the fixture. The
scheduled/attempt Core evidence after the merge compares the index too (`prepare`,
`scripts/core_evidence_workflow.py:463-470`). The record hashes come from the repository's own
`archive_hashes` and `render` (HAMCP-290 generator), which reproduce the committed
2026.12.1 records byte for byte. The production digest was not compared (see
"What was not checked").

## O3 comparison against 2026.12.1

[`source-comparison.json`](source-comparison.json) is the
`core-o3-comparison-v1` result of `compare_sources` over all 535 paths in
`ci/core-contract-read-files.json` (2026.12.1, commit
`75c9cebdc3bfc891520c653592443fd8d13ca88c`, against 2026.12.2). GitHub reports the
tag range as 34 commits and 52 files; **2 of them are contract-read files**, the
other 533 manifest paths (counting `helpers/condition.py`, absent in both) are
byte-identical:

| File | Change |
|---|---|
| `components/cloud/google_config.py` | `async_report_state`: on a Google `NOT_FOUND` (gRPC code 5) report-state error it schedules a Google sync for the agent user, at most once per 2 hours; other error codes return as before |
| `const.py` | `PATCH_VERSION` 1 becomes 2 |

Against the signed baseline 2026.11.3 the differing set is 163 files (the 162 of
HAMCP-663 plus `cloud/google_config.py`); that count is pinned in
`tests/test_core_release_evidence.py`.

## Binding review

Neither file is a device or entity registry, the HTTP config store, or the
storage module, so the `CoreBinding` fields carry over from 2026.12.1:
child-device name parts unchanged, typed operations on, child consumer ha-mcp
9.2.0, HTTP store major version 3. `components/matter/helpers.py` (the Thread/Matter
A2 node-device identifier, lines 308-317) is unchanged. These are source-reading
judgments, not executed proof; the CI lanes are the executed proof.

## Per-lane source records

| Lane | Record | sha256 | Files | Differ from 2026.12.1 |
|---|---|---|---|---|
| security_metadata | `hamcp134/lane/core-security-metadata-source-hashes-2026.12.2.json` | `6f0d8235…85aa` | 33 | 0 |
| thread_matter_topology | `hamcp231/lane/core-thread-matter-source-hashes-2026.12.2.json` | `eb0cbfa2…6409` | 38 | 1 (`const.py`) |
| marketplace_read | `hamcp290/lane/core-marketplace-source-hashes-2026.12.2.json` | `0dce5610…dedd1` | 75 | 1 (`const.py`) |
| device_configuration_entity | `hamcp297/lane/core-device-configuration-source-hashes-2026.12.2.json` | `92d89b27…6771b` | 42 | 1 (`const.py`) |

created_object reads the O3 record `hamcp315/core-sources/2026.12.2.json`; none of
its profile files differ. helper_value reads no record; it needs only its
`REVIEWED_ANCHORS` entry. `cloud/google_config.py` is in the
`core.entity_assistant_exposure_operation` profile (evidence group
`availability_exposure`), not in a lane record this change adds. The change is in
the cloud's state reporting to Google, not in the assistant-exposure settings
Engineering reads and writes (judgment from the patch, not executed).

## Version-gate allowlist

`tests/test_version_gate_lint.py` passes with the rotated window; no allowlist
entry changes.

## Notes for the release docs

- Core 2026.12.2 (34 commits since 2026.12.1) is now the CI current Core, and
  2026.12.1 is the rollback. Neither was owner-signed; the signed baseline stays
  2026.11.3.
- Home Assistant Cloud with Google Assistant: when Google answers a state report
  with `NOT_FOUND`, Core now requests a Google sync (at most once every 2 hours).
  Engineering does not call this path.
- Per-Core signing is not part of this rotation (D17).

## What was not checked

- Production digest not compared, and not needed: Home Assistant OS most likely
  runs a machine-specific image, not this index, so the digests would not match.
  On the PR, the acceptance path re-checks the source (version, commit, tree,
  archive), not the image index. The index digest was read independently by the
  architect from ghcr and re-read by Cursor r1; both match the fixture. The
  scheduled/attempt Core evidence after the merge compares the index too
  (`prepare`, `scripts/core_evidence_workflow.py:463-470`).
- The Core evidence groups on `main`: until release 2.17.0 reaches `main`, the
  scheduled `core-release-evidence` run there refuses 2026.12.2 with
  `core-release-refused-2026.12.2` ("binding PR required"). That is expected.
- The 2026.12.2 image was not booted here; the pull-request CI lanes are the first
  runtime evidence.
- The other 50 files of the upstream range are outside the contract-read manifest
  and were not reviewed.
- The dashboard-disposable lane's pinned Core, the frontend profile and any live
  Home Assistant behavior.
