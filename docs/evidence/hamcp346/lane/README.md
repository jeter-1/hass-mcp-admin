# HAMCP-346: storage_helper_configuration lane receipt for signed sequence 20

`storage_helper_configuration.json` is the review artifact for
`core.storage_collection_helper_configuration_operation` (HAMCP-346), which is
proposed for signed Core sequence 20 as an extension of the published
2026.11.3 entry. Preparation lists its SHA-256 in the extension evidence's
`review_artifacts_sha256`, as the sequence 18 precedent did (signing plan
`docs/HAMCP_332_2_6_0_SIGNING_PLAN.md` §5A.8). It is disposable evidence, not
production authority. Nothing has been signed: dispatch, environment approval
and signing are Josh's own acts.

## Run on the signing commit: PASS (2026-11-29 18:17 CST)

- Lane: `scripts/core_created_object_local.py --lane storage_helper_configuration`
  (HAMCP-552), under the host heavy-job gate as user unit `sign20-lane-1103b`
  with `MemoryMax=3G` and `RuntimeMaxSec=5400`, 2026-11-29 18:17:49 to
  18:18:19 Central (the receipt's `started_utc` and `ended_utc`).
- Source commit `7508887230e02f385ab5847f8d076e218bd96c2b` (the 2.12.0 merge
  commit, `main`), runtime tree `6bc6964ae1c03a42fdaa5e5009ac57d9e8706df0`.
- Core 2026.11.3, the pinned image
  `sha256:24e541ddae5818bf8eb27898b9ba00d0c344a655aa5097e9e9bd4b19356be847`,
  `--pull never`, Core at `2g` and the fixture writer at `128m`.
- Source archive of Core commit `92da9f154079459b9e547126f9bd9fce726de16a`,
  SHA-256 `907b4bcabd8eec3a51ffee8ec1352a34f9482373aa86b890eb7be0c6e627f504`
  (the value in `tests/fixtures/core_2026_11_3_lane_provenance.json`).
- Predecessor: the signed sequence 19 journal, SHA-256
  `d30648e42eec2ea8e2306ebc17971f3ec766ff1f5de82db5e90653fb97b06fb1`, verified
  with the committed public key. Disposable authority, signed only by an
  in-memory ephemeral test key, went from 38 to 39 references.
- Result `PASS`: 14 of 14 scenarios (an edit and an undo for each of counter,
  input_button, input_datetime, input_select, input_text and timer, a stale
  edit refused and a renamed entity refused). The predecessor authority made
  zero Home Assistant requests and was refused with
  `pending_signed_registry_admission`.
- The receipt binds the profile reference and `contract_fingerprint`
  `sha256:81c8d57987a316615f3b1dcab993df88431348cd43d4b4107ffb460d589b80f1`,
  18 profile paths, and manifest SHA-256
  `6779ff51c37d595fd8dc8b3964c10bc22fcf3c2b667602ca37c6bef9c6b0c7cf`.
- `cleanup.clean: true`: containers, network and configuration read back as
  absent.
- Receipt SHA-256
  `83f8273a5d7bba67a8142efeca241f4442d6b5288415a0835b94c3603fa54a24`
  (8,857 bytes), copied byte-for-byte from the run directory.

The command, run from a clean checkout of that commit:

```
.artifacts/venv/bin/python scripts/core_created_object_local.py \
  --lane storage_helper_configuration --mode local --pull never --core 2026.11.3 \
  --journal <seq19-journal.json> --source-archive <core-92da9f15.tar.gz> \
  --run-dir .artifacts/<new-run-dir>
```

A first launch with a run directory outside the checkout's `.artifacts/` was
refused by the lane host (`new_task_artifact_directory_required`) before any
resource was created; it wrote no receipt.

HAMCP-552's own earlier lane runs, on commit `c74009cc`, were not committed.
`c74009cc..75088872` changes no runtime or lane file, but the precedent re-runs
each lane on the signing commit and does not use a receipt that binds an older
commit, so this run replaces them.
