# HAMCP-867: Core 2026.12.3 CI binding and candidate slot (release 2.20.0)

This adds the reviewed binding, lane fixture and per-lane source records for
Core 2026.12.3 and puts it in the CI support window as the candidate. It follows
the HAMCP-698 pattern without per-Core owner signing (Josh D17). It is not a
signed admission, a registry candidate, a CI attestation, or approval to upgrade
a live system. Nothing under `hass_mcp_engineering_beta/`, `.release/`,
`upstream-trust/`, `.github/workflows/`, `config.yaml` or `Dockerfile` changes;
there is no runtime change and no protected file is touched.

Window after this change: Core `current` 2026.12.2, `rollback` 2026.12.1,
`candidate` 2026.12.3. It is the candidate because the house runs 2026.12.2.
ha-mcp stays 9.2.0.

## Exact source and image

The [provenance fixture](../../../tests/fixtures/core_2026_12_3_lane_provenance.json)
binds stable tag `2026.12.3` to commit `88cf139e2cae5a6b00e7c4ee747b0cf28178b572`,
tree `f8acf2f6ed4339d4d5f0892394c280404efd0252`, and source archive SHA-256
`99cfd236fc44c6b2c03d49839141a4e047b550f9009d847f4b23ee4642def23a`. The
[source record](../hamcp315/core-sources/2026.12.3.json) holds the hash of every
manifest path in that archive (602 present of 603).

- OCI index: `sha256:fa89e5dd48140095bf5294949a4c8fdf5fd1bcf25bd2ef5b94638a68a140bbae`.
- linux/amd64 manifest: `sha256:c4db5b6ae253e6484e896265cce937feb9abfa4e89eb5b27e744f5fa04d24aeb`.
- linux/arm64 manifest: `sha256:59973221d31e6d6f1b59212011a7eb3b35b566806b194378e9900c025b35b010` (provenance only; not executed).

Provenance: these values were read with the repository's own
`core_evidence_sources.source()` and `image_provenance()` from the public GitHub
tag, the GitHub source archive and the `ghcr.io/home-assistant/home-assistant`
index on 2026-12-22 at 12:18 CST, not derived. The source record generator
reproduces the committed 2026.12.2 record byte for byte. The production digest
was not compared (see "What was not checked").

## O3 comparison against 2026.12.2

[`source-comparison.json`](source-comparison.json) is the
`core-o3-comparison-v1` result of `compare_sources` over all 603 paths in
`ci/core-contract-read-files.json` (2026.12.2, commit
`9bb855bb1b7c3ac0427c71e3f6a77af9b6a27dcd`, against 2026.12.3). GitHub reports
the tag range as 137 commits and 298 files; **8 of them are contract-read
files**. The other 595 manifest paths (counting `helpers/condition.py`, absent
in both) are byte-identical.

| File | Change | Evidence group that reads it |
|---|---|---|
| `components/conversation/chat_log.py` | the Arabic question mark counts as ending a question | `availability_exposure` |
| `components/marketplace/repositories/base.py` | releases are sorted newest first; an empty response reads as an empty list | `marketplace_read` |
| `components/matter/lock.py` | a lock command that fails with the door open raises a validation error and resets the optimistic state | `general` |
| `components/template/config.py` | blueprint errors are raised as `probatio.Invalid` | `helper_options` |
| `components/zha/__init__.py` | no path migration without a unique serial number | `general` |
| `components/zwave_js/helpers.py` | hardware identifiers are skipped; area lookup skips unresolved devices | `general` |
| `const.py` | `PATCH_VERSION` 2 becomes 3 | several |
| `core.py` | the synchronous service call renders translated errors in the event loop | several |

Against the signed baseline 2026.11.3 the differing set is 195 files.

## Binding review

No changed file is a device or entity registry, the HTTP config store, or the
storage module, so the `CoreBinding` fields carry over from 2026.12.2:
child-device name parts unchanged, typed operations on, child consumer ha-mcp
9.2.0, HTTP store major version 3. `components/matter/helpers.py` (the
Thread/Matter A2 node-device identifier) is unchanged.

Engineering reads the marketplace releases command only as one name in a list of
command names and does not rely on the order of releases, so the new order needs
no runtime change. These are source-reading judgments, not executed proof.

## Per-lane source records

| Lane | Record | sha256 | Files | Differ from 2026.12.2 |
|---|---|---|---|---|
| security_metadata | `hamcp134/lane/core-security-metadata-source-hashes-2026.12.3.json` | `ca187e21…9ce6` | 33 | 0 |
| thread_matter_topology | `hamcp231/lane/core-thread-matter-source-hashes-2026.12.3.json` | `3b2f1883…fbd9` | 38 | 2 (`const.py`, `core.py`) |
| marketplace_read | `hamcp290/lane/core-marketplace-source-hashes-2026.12.3.json` | `ffb198fe…8985` | 75 | 3 (`marketplace/repositories/base.py`, `const.py`, `core.py`) |
| device_configuration_entity | `hamcp297/lane/core-device-configuration-source-hashes-2026.12.3.json` | `57cd7f93…1348` | 42 | 2 (`const.py`, `core.py`) |

created_object reads the O3 record `hamcp315/core-sources/2026.12.3.json`.
helper_value reads no record; it needs only its `REVIEWED_ANCHORS` entry.

## How it is proven on 2026.12.3

The pull-request run of the Core evidence workflow does not run every group for a
candidate. So before this change merges, a draft proof pull request (never
merged, never reviewed) carries this change plus one commit that makes
2026.12.3 the current Core, 2026.12.2 the rollback and no candidate, in
`ci/support-window.yaml` only. Its "Automated Core
release evidence" run must show the coverage case and "Core evidence coverage
2026.12.3" green; a skipped job is not a pass.

Proof run: [51143964573](https://github.com/jeter-1/hass-mcp-admin/actions/runs/51143964573),
attempt 2, a full rerun, concluded success on proof head
`da845ba75d45c656b5ee2e0904ea4b18e82727d1` (draft proof PR #801, closed without
merging). That head is this change at
`7d2005d59e613f0fc7e5291c546a007701bb3367` plus the window commit.

19 jobs succeeded: `prepare`, the 8 fixture groups, the 8 coverage groups,
"Core evidence coverage 2026.12.3" and "Core evidence fixture 2026.11.3". Three
were skipped, and none of them can run on a pull request: the attempt and refused
record jobs require a non-pull-request event, and `handoff` also requires `main`.

Attempt 1 failed: three fixture jobs got HTTP 429 from `codeload.github.com`
until the retry bound was reached. All 8 coverage groups passed in that attempt.

The run tested the proof head merged into `release/2.20.0` at
`b33a4a9872de8e416cf12d359832bdea394d6967`, before the beta.25 version change
(HAMCP-866) landed. That change and this one share no files.

If the binding, fixture, lane records or harness files change after that run, the
proof is repeated.

## The green run that tested nothing

Scheduled run 50879806885 on `main` passed with only the prepare job run. An
earlier scheduled run (50643574158) had refused 2026.12.3 because `main` had no
reviewed binding for it. A refusal is final for the scheduled selection, so later
runs select no release, every evidence job is skipped, and the run is green. The
retry added by HAMCP-755 starts again only once a binding reaches `main`.

`prepare` in `scripts/core_evidence_workflow.py` now raises a warning annotation
and a summary line naming a release that was refused and still has no reviewed
binding. It stays silent for a revoked release and for one with a run pending or
succeeded. The run stays green; the warning says why nothing ran. No workflow
file changes.

## Notes for the release docs

- Core 2026.12.3 is bound in CI as the candidate. Current stays 2026.12.2 and
  rollback 2026.12.1. It is not owner-signed; the signed baseline stays 2026.11.3.
- A scheduled Core evidence run that skips everything because of an unbound
  release now says so in a warning.
- After release 2.20.0, the first scheduled run on `main` that actually tests
  2026.12.3 is checked job by job; it also compares the image index.

## What was not checked

- The 2026.12.3 image was not booted here; CI is the first runtime evidence.
- Production digest not compared: Home Assistant OS most likely runs a
  machine-specific image, not this index. The acceptance path on a pull request
  re-checks the source (version, commit, tree, archive), not the image index.
- The other 290 files of the upstream range are outside the contract-read
  manifest and were not reviewed.
- The dashboard-disposable lane's pinned Core, the frontend profile and any live
  Home Assistant behavior.
