# HAMCP-549: the sequence-19 Core registry journal

`previous-seq19-journal.json` is the owner-signed Core registry journal at
sequence 19, byte-for-byte. It was the committed trust root on `main` before
this change (`upstream-trust/ha-core-release-registry.json` at `cf3da52c`) and
is the journal file at `registry@a6c1606e`. The trust root now holds sequence
20 (`registry@6c6c74aa`), which extends the signed Core 2026.11.3 entry from 38
to 39 profiles with `core.storage_collection_helper_configuration_operation`
(HAMCP-346) and carries every other entry unchanged.

The journal carries one signature over the whole journal, so the sequence-19
bytes cannot be rebuilt from the sequence-20 file by dropping its last
envelope. Tests that need the state before sequence 20 read this file:

- `tests/test_core_evidence_workflow_anchor.py`: the 2026.11.3 anchor assembly
  cases, written against the sequence-19 tip; and a pin that this file's
  envelopes are the first 19 of the committed tip.
- `tests/test_core_created_object_local.py`: the storage lane's 2026.11.3
  predecessor, the journal the HAMCP-346 2026.11.3 lane receipt (PR #574) was
  produced against.

No key, PEM path or signing step is included here. The bytes were copied with
`git show cf3da52c:upstream-trust/ha-core-release-registry.json`.

| Material | SHA256 |
|---|---|
| `previous-seq19-journal.json` (sequence 19) | `d30648e42eec2ea8e2306ebc17971f3ec766ff1f5de82db5e90653fb97b06fb1` |
| `upstream-trust/ha-core-release-registry.json` (sequence 20) | `3571e7c5cec4c013791ecd66bcda5ccde7088d38456a8ee8564e3680eb628172` |
