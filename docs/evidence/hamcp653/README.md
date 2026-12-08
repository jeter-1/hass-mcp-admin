# HAMCP-653: Core 2026.12.0 evidence-group anchors, per-lane source review (release 2.16.0)

Preparer evidence for a draft PR into `main`, on top of HAMCP-636 (PR #654, the candidate
binding). It follows the HAMCP-489 pattern: each Core evidence lane gets a reviewed
2026.12.0 source-hash record and admits 2026.12.0 as a `main` anchor over the signed
2026.11.3. It is not a signed admission and not a Core evidence run. The evidence groups
run only from `main` by owner dispatch (`core_version=2026.12.0`), after both PRs merge.
Nothing under `hass_mcp_engineering_beta/`, `.github/workflows/`, `.release/`,
`upstream-trust/`, `config.yaml` or `Dockerfile` changes. No runtime change.

## Source and generation

Exact archive: tag `2026.12.0`, commit `7574142344f54a1d052918c7ecb7c5172f2a7dcb`, tree
`d002f0641bf23bcaa57955aab5235f16deeee591`, archive sha256
`5ccd8ee34d110b045247633206d63f6b12f782f4bb70cda1163ab2c48f50f707` (the
[HAMCP-636 provenance fixture](../../../tests/fixtures/core_2026_12_0_lane_provenance.json)).
The four records are generated from that archive by the HAMCP-290 generator's
`archive_hashes` and `render`, over each lane's own contract-read profile. The same
generator reproduces the four committed 2026.11.3 records byte for byte, so the profile
and rendering are the reviewed ones.

| Lane | Record | sha256 | Files | Differ from 2026.11.3 |
|---|---|---|---|---|
| security_metadata | `hamcp134/lane/core-security-metadata-source-hashes-2026.12.0.json` | `737d6224…59d7` | 33 | 14 |
| thread_matter_topology | `hamcp231/lane/core-thread-matter-source-hashes-2026.12.0.json` | `8995567a…6b16` | 38 | 18 |
| marketplace_read | `hamcp290/lane/core-marketplace-source-hashes-2026.12.0.json` | `91671a17…cbf5` | 75 | 24 |
| device_configuration_entity | `hamcp297/lane/core-device-configuration-source-hashes-2026.12.0.json` | `ccd52fdd…501b` | 42 | 19 |

created_object reads the HAMCP-636 O3 record `hamcp315/core-sources/2026.12.0.json`
(7 of 37 profile files differ). helper_value reads no record; it needs only its
`REVIEWED_ANCHORS` entry (24 of 148 differ).

## Per-lane source review

Every pinned file that changed between 2026.11.3 and 2026.12.0 gets a judgment. I read the
unified diff of each file against the contract each lane exercises. "C2" is the Cursor
2026.12 diff review (`cursor-2150-c2-core-2026-12-diff.md`); where I name no disagreement,
C2 and this review agree or C2 did not read the file. **No file is contract-affecting.**

### Shared files (in several lanes)

| File | Judgment |
|---|---|
| `const.py` | No contract effect: version string, deprecated `ATTR_*` constants, new `TargetKey` and `CommonServiceArgument`. |
| `core.py` | No contract effect: `Undefined` sentinel, `EntityStateAttribute`; a missing service now returns `None` where it raised `KeyError`, and no lane relies on the exception. |
| `bootstrap.py` | No contract effect: bootstrap progress tracking. |
| `config_entries.py` | No contract effect: `Undefined` rename, stale reauth cleanup, ignored entries not set up, secure flow ids, `report_usage` severity. |
| `data_entry_flow.py` | No contract effect: the flow result type must be a `FlowResultType` enum, which the lane's custom flow fixture already is; secure flow ids. |
| `loader.py` | No contract effect: `Undefined` rename. |
| `util/ulid.py` | No contract effect: adds `secure_ulid_now`. |
| `helpers/device_registry.py` | No contract effect: dict-style `DeviceInfo` deprecation, non-string `TypeError`, `_validate_area_and_labels` raises `ValueError`. C2 agrees the surface maps to `invalid_info`. |
| `helpers/storage.py` | No contract effect: resets `_next_write_time`; write timing only (C2 agrees). |
| `helpers/entity_registry.py` | No contract effect: `Undefined` rename, `_validate_area_and_labels`, preview args; the lanes do not update area or labels. |
| `helpers/entity_platform.py`, `helpers/entity.py` | No contract effect: `Undefined` rename, cancel-safe `parallel_updates`, `finally` in remove, `hass is None` check. |
| `helpers/service.py`, `helpers/target.py` | No contract effect: `TargetKey`, translated service-data template errors; `target.py` drops the deprecated `TargetSelectorData`, which no lane uses. |
| `helpers/config_validation.py` | No contract effect: `cv.icon` strips and rejects whitespace (lane icons are `mdi:*`), `x10_address` `\Z`, condition/trigger helpers. |
| `api/__init__.py` | No contract effect: the service-call error log names the target. |
| `websocket_api/commands.py` | No contract effect: `subscribe_bootstrap_progress`, error-path prepends, `validate_config` gains an `errors` list; `get_config` unchanged (C2 agrees). |
| `websocket_api/{auth,automation,http}.py` | No contract effect: long-lived-token usage logging, entity-filter `capabilities`, close timeout. |
| `config/entity_registry.py`, `config/device_registry.py` | No contract effect: `invalid_info` mapping; additive `list_for_display` filters. |

### security_metadata (14 of 33)

| File | Judgment |
|---|---|
| `auth/__init__.py` | No contract effect: new `async_log_access_token_usage` callback. |
| `assist_pipeline/__init__.py`, `pipeline.py` | No contract effect: exports and `Undefined` rename (C2 agrees). |
| `config/auth.py` | No contract effect: `async_update_user` `ValueError` maps to `invalid_format`; `_user_info` unchanged (C2 agrees). |
| `conversation/agent_manager.py` | No contract effect: chat-session wrapper. |
| `homeassistant/exposed_entities.py` | No contract effect: orphaned-entity map and purge sweep; the expose read is unchanged. |
| `http/__init__.py` | No contract effect: peer-certificate verification before bind. |
| `http/config.py` | No contract effect: store minor 1 to 2 adds `ssl_peer_certificate_remote` (default False); `project_http_slot` ignores unknown keys (C2 agrees). The flag, when set, also requires a peer certificate for remote access (nuance noted in the release docs). |
| `http/websocket_api.py` | No contract effect: `configure` validation and `invalid_ssl_peer_certificate`; the read is unchanged. |
| `websocket_api/{auth,automation,commands,http}.py`, `core_config.py` | No contract effect: as in the shared table; `core_config.py` drops `hidden` from `_CUSTOMIZE_DICT_SCHEMA`. |

### thread_matter_topology (18 of 38)

| File | Judgment |
|---|---|
| `matter/helpers.py` | No contract effect: `get_node_device_identifier` is logic-identical, moved from lines 137-146 to 308-317 (regex `deviceid_[0-9A-F]{16}-([0-9A-F]{16})-MatterNodeDevice`); adds child-device naming. |
| `matter/adapter.py`, `matter/const.py` | No contract effect for the node mapping: `CHILD_DEVICE_TYPES={OnOffPlugInUnit}`, `NODE_DEVICE_CLUSTER_IDS={EveCluster.id}`. |
| `matter/__init__.py` | No contract effect: `config_entry_id` on repairs, orphaned child removal. |
| `matter/manifest.json` | No contract effect: matter-python-client 1.5.5 to 1.6.1; both use client schema 11, and the stub reports schema 14 / min 11. |
| shared files | No contract effect (shared table). |

### marketplace_read (24 of 75; the lane reads only `marketplace/info` and config-entry get/disable)

| File | Judgment |
|---|---|
| `marketplace/base.py`, `config_flow.py`, `const.py`, `quality_scale.yaml` | No contract effect: `unmark_unlisted_defaults`, PEP 695 generics, typing, scale rule. |
| `marketplace/migration.py`, `profiles.py`, `strings.json` | No contract effect: mirror to relay wording (`CHINA_RELAYS`), `entry_id` on a suggestion, messages. |
| `marketplace/repairs.py` | No contract effect: entry-scoped fix flows with an `entry_removed` abort. |
| `marketplace/repositories/base.py`, `plugin.py` | No contract effect: `value = validator(value)`; a resource zip-archive install path (+220 lines) the lane never calls. |
| `marketplace/utils/{data,storage,validate}.py` | No contract effect: stored-data additions, corrupt-copy log, lenient manifest validators. |
| shared files | No contract effect (shared table). |

### device_configuration_entity (19 of 42)

| File | Judgment |
|---|---|
| `matter/entity.py` | No contract effect: child-device `device_info` and name postfix; the Eve cluster entity keeps its `_top` suffix, so `switch.eve_energy_20ecn4101_child_lock_top` is unchanged. |
| `matter/number.py`, `matter/select.py` | No contract effect: optional TemperatureControl Step attribute; new camera night-vision select. |
| `matter/switch.py` | No contract effect: removes the Eve vendor filter from `EveTrvChildLock`, adds Heiman; the lane does not read these. |
| `matter/adapter.py`, `matter/__init__.py` | As in thread_matter_topology. |
| shared files | No contract effect (shared table). |

### created_object (7 of 37)

`api/__init__.py` (log only), `config/entity_registry.py` (above), `config/view.py`
(`structured_errors` defaults to False; the 400 `errors` array appears only on structured
paths, and scene stays message-only, as C2 notes), `homeassistant/scene.py` (dead-check
cleanup), `entity_platform.py`, `entity_registry.py`, `storage.py`: no contract effect.

### helper_value (24 of 148)

| File | Judgment |
|---|---|
| `input_text/entity.py` | No contract effect on the lane: an invalid stored or initial value is now cleared; the lane's negative control is still refused (C2 agrees). Runtime note below. |
| `timer/entity.py` | No contract effect: `timer.change` no longer raises `change_beyond_duration`; the lane uses start, pause, cancel and finish only. |
| `number|select|text` device actions and `reproduce_state` | No contract effect: `TargetKey` renames. |
| `button/*` | No contract effect: new trigger, `HOLD_TIMEOUT`, strings, icons (additive). |
| shared files | No contract effect (shared table). |

## Disagreements with C2

C2 found no contract-affecting hunk and this review agrees. Two differences in coverage:

- C2 did not read the Matter child-device hunks (it reports no outlet-to-child move "in the hunks
  that were read"). This review read them: 2026.12.0 splits `OnOffPlugInUnit` endpoints into child
  devices. The Eve stub node `eve_energy_20ecn4101` will now show top and bottom child devices, but
  the node identifier regex ignores child identifiers and Eve-cluster entities stay on the node
  device. This is a reading of source; only the evidence run confirms it.
- C2's runtime items outside these lanes (recorder statistics `change`, `search/related`, the
  Lovelace `mode: yaml` resource mode) are not exercised by any lane here and are left to C2.

## Observations (not findings)

- Matter child-device split of the Eve stub node (above).
- `input_text` clears an invalid stored value after upgrade (release-docs note from HAMCP-636).
- `matter/semantic_tags.py` and `helpers/validation_errors.py` are newly imported modules absent
  from the contract-read manifests; a manifest widening is a protected-data change for another row.
- The Real HA 2026.12.0 candidate lane failed on PR #654 (`child_device_registry`, run
  47905147217). Diagnosed (HAMCP-654, S0-F2) as workflow only: `.github/workflows/ci.yml:521`
  loaded `kitchen_sink:` only for Core 2026.9 to 2026.11, so on 2026.12.0 no child device existed.
  Fixed in #654 (D15, HAMCP-654): the step now loads it for Core 2026.9 or later (`ci.yml`
  version test `>= 2026.9`), which includes 2026.12.0 (HAMCP653-R1-01, corrected in HAMCP-656).
  A local disposable 2026.12.0 with `kitchen_sink:` has four child devices, each owning a
  `switch.*` entity; the child-device registry code and the `config/device_registry/list`
  handler are unchanged from 2026.11.3. Not a Core contract effect; outside this review.
- `prepare()` refuses a reviewed binding any lane omits (HAMCP-636 R1). The anchors here are
  what lifts that refusal for 2026.12.0; a test pins that no lane lacks it.

## Deliberately not changed

- created_object `PREDECESSORS` and `created_object_contract_acceptance.LANE_CORES` gain no
  2026.12.0 row. The signed journal (sha256 `3571e7c5…8172`, sequence 20) has no 2026.12.0
  entry, so a row would refuse `predecessor_entry_missing` and its capability count would be
  invented. CI mode derives its baseline from the newest signed predecessor, and the HAMCP-489
  precedent added none. Add the rows when 2026.12.0 is signed.
- Rotation to current waits on signing (HAMCP-636, F1).

## Change summary

- Four new records (table above).
- `ANCHOR_SOURCE_HASHES` gains a 2026.12.0 key in the five record-reading lane scripts;
  `core_helper_value_local.REVIEWED_ANCHORS` gains 2026.12.0.
- `thread_matter_topology_a2_acceptance.NODE_DEVICE_IDENTIFIER` gains 2026.12.0 (same regex,
  new source line cited).
- Tests: pins extended to admit 2026.12.0; a new `Candidate_2026_12_0` class covers verify,
  provenance substitution, per-lane admission and refusal, record binding, record swap refusal,
  the a2 identifier, and the signed baseline.
