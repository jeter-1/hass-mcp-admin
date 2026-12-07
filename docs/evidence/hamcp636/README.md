# HAMCP-636: Core 2026.12.0 binding review (release 2.16.0, Step 0 S0-1)

This is preparer evidence for a draft binding PR into `main` (evidence groups run only from main; the orchestrator merges main into `release/2.16.0` afterwards). It adds
Core 2026.12.0 to the reviewed lane bindings and to the **candidate** slot of the
support window, so CI boots it with ha-mcp 9.2.0. It is not a signed admission, a
registry candidate, CI attestation, or approval to upgrade a live system. Signing
and the house update are separate owner steps. Nothing under
`hass_mcp_engineering_beta/`, `.release/`, `upstream-trust/`, `config.yaml` or
`Dockerfile` changes; there is no runtime change. The one workflow edit is
`.github/workflows/ci.yml` (owner decision D15, "Q-F a"): `kitchen_sink:` is now
loaded for Core 2026.9 or later, so the
Core 2026.12.0 candidate lane gets the child devices the contract phase expects.

## F1: candidate, not the ordered rotation

The block asked for 2026.12.0 as `current` and 2026.11.3 as `rollback`. That
cannot land without breaking an existing contract. The `pull_request` run of
`core-release-evidence.yml` passes `--acceptance`, and
`scripts/core_evidence_workflow.py:263-280` (`acceptance_target`) follows the
window's current Core and refuses unless it is a signed entry of
`upstream-trust/ha-core-release-registry.json` ("acceptance requires a signed
current Core"). 2026.12.0 is not signed (newest signed: 2026.11.3). With the
rotation applied, four tests in `tests.test_core_release_evidence` fail on exactly
that message; re-pinning them would weaken the contract, so they were left alone.
The architect ruled option A (HAMCP-489 precedent) and Josh confirmed it on 2026-12-07 ("1. A"): 2026.12.0 is the candidate,
`current` stays 2026.11.3, `rollback` stays 2026.11.0. **Rotation to current waits
on an owner signing of 2026.12.0.** The PR tier (current + candidate) still runs the
Real HA, Alarmo and baseline lanes on Core 2026.12.0 with ha-mcp 9.2.0.

## Exact source and image

The [provenance fixture](../../../tests/fixtures/core_2026_12_0_lane_provenance.json)
binds stable tag `2026.12.0` to commit `7574142344f54a1d052918c7ecb7c5172f2a7dcb`,
tree `d002f0641bf23bcaa57955aab5235f16deeee591`, and source archive SHA-256
`5ccd8ee34d110b045247633206d63f6b12f782f4bb70cda1163ab2c48f50f707`. The
[source record](../hamcp315/core-sources/2026.12.0.json) holds the hash of every
manifest path in that archive (534 present).

- OCI index: `sha256:c9919da0a62f34530d1c640e15c4ec145e86360e22c30d6c55fb59304824f6b6`.
- linux/amd64 manifest: `sha256:6bdeff76dcd53d628418b33bc58864c21cf908bedafdec045de0e9802fd431d1`.
- linux/arm64 manifest: `sha256:1e012167d650898aed39e087eeeee982cb1a40122286400e5e11b54ece702a12` (provenance only; not executed).

Provenance of the digest: computed with the repository's own `source()` and
`image_provenance()` (`scripts/core_evidence_sources.py`) from the public
`ghcr.io/home-assistant/home-assistant` index and the GitHub tag. Chain: index ->
per-architecture manifests -> config label `io.hass.version` = `2026.12.0` -> SLSA
attestation VCS revision == tag commit. The same release commit appears in the Core
evidence refusal artifact below. **Production digest not compared (no live access).**

## O3 comparison against 2026.11.3

The predecessor is Core 2026.11.3, commit `92da9f154079459b9e547126f9bd9fce726de16a`.
Strict full-file O3 comparison of all 535 paths in
`ci/core-contract-read-files.json` found:

- **160 modified files** (listed in full below);
- 374 byte-identical files;
- `homeassistant/helpers/condition.py` absent in both releases (counted equal, as in HAMCP-489).

[Source comparison](source-comparison.json) records every hash. It is the
`comparison.json` of the Core evidence refusal run (outcome `binding PR required`,
`inherited: false`); I verified locally that its 160 differing paths and every hash
equal the difference between the committed 2026.11.3 and the new 2026.12.0 source
records. `ci/core-contract-read-files.json` is unchanged; no narrowing is proposed.

## Binding review (targeted judgments)

I did **not** classify all 160 files. These are the files that decide the four
`CoreBinding` fields (child-device name parts, typed operations, child consumer
ha-mcp 9.2.0, HTTP store major version). They are source-reading judgments, not
executed proof; the CI lanes are the executed proof.

| File | Change | Effect on the binding |
|---|---|---|
| `components/http/config.py` | store major stays 3; minor 1 -> 2; adds `ssl_peer_certificate_remote` | `http_storage_version=3` holds |
| `helpers/storage.py` | delayed-write timing reset | none |
| `helpers/device_registry.py` | typing/`Undefined` rename, validation, `via_device` leniency; storage version unchanged | child-device name parts unchanged |
| `components/config/device_registry.py` | `ValueError` now maps to WebSocket `invalid_info` | `config/device_registry/update` is never sent by Engineering |
| `helpers/entity_registry.py` | typing/`Undefined`; no storage-version change | none |
| `components/config/entity_registry.py` | `list_for_display` gains optional filters; an update-preview command gains `overrides` | additive; neither command is sent |
| `components/input_text/entity.py` | clears an initial or later value that fails the length range or `pattern` | none in code; see release-docs notes |

### Citation of Cursor C2

`~/handoffs/architect/reviews/cursor-2150-c2-core-2026-12-diff.md` (Cursor C2,
2026.11.3 -> 2026.12.0, what Engineering 2.4.2-beta.18 sends) was cited, not
redone. **I found no binding-relevant file where my reading and C2 disagree.** C2
section 2 (`http/config`, `input_text`, `config/entity_registry/list_for_display`,
`config/device_registry/update`) and section 3 (HTTP store minor 1 -> 2 with major 3;
no `STORAGE_VERSION` change in the entity, device or area registry diffs) match the
table above. C2 additionally covers recorder statistics `change` (offset-unit
values), `search/related` membership, Lovelace `mode: yaml` removal, structured
automation/script 400 bodies and the issue registry minor 1.3 -> 1.4; I did not
review those and take them from C2.

## Notes for the release docs

- `input_text` (`components/input_text/entity.py`): a stored or initial value that
  fails the helper's length range or `pattern` is now cleared to empty after the
  upgrade. A `GET /api/states` of such a helper shows the cleared state. Consider a
  note in `docs/TYPED_HELPER_CONTROL.md` (the HAMCP-489 note covered the 2026.11.3
  `re.match` change; Engineering still refuses on `fullmatch`).
- `http/config`: the store gains `ssl_peer_certificate_remote` (default false).
  Engineering's projector ignores the key, so `client_cert_required` does not
  reflect it.
- `recorder/statistics_during_period`: `change` for an offset unit (for example
  degrees Celsius to Fahrenheit) now differs from 2026.11.3 (C2 section 2).
- `lovelace.mode: yaml` without `resource_mode` now reports `resource_mode: storage`.

## What was not checked

- Production digest not compared (no live access); the match between this digest
  and the running production image is unverified.
- 153 of the 160 differing files have no per-file judgment here; they are covered
  only by the cited Cursor C2 diff, which covers the commands Engineering sends, not
  every file. The per-file lane judgments are HAMCP-653.
- No lane or Core evidence group has run on 2026.12.0 as of this commit. The Real
  HA, Alarmo and baseline lanes run in the PR tier; the **Core evidence groups do not
  run on a pull request or on a `release/*` branch** (`core-release-evidence.yml:97`
  and `:118`; `core_evidence_workflow.py:282-283`). They need this binding on `main`
  and an owner dispatch with `core_version=2026.12.0`.
- Per-lane 2026.11.3-style anchor source-hash records (HAMCP-489) are not in this pull
  request; they are HAMCP-653. Without them every evidence lane refuses the 2026.12.0
  anchor (`lane_anchor_unreviewed`), so `prepare()` refuses a reviewed binding that any
  lane omits (`reviewed_binding_lane_anchor_missing`, `core_evidence_workflow.py`
  `lanes_missing_anchor`; Cursor r1 HAMCP636-R1, architect ruling). Until HAMCP-653 merges, an
  evidence run for 2026.12.0 refuses by design.
- The frontend profile and any live Home Assistant behavior.

## The 160 differing files

<details><summary>homeassistant/ paths (160)</summary>

- `homeassistant/auth/__init__.py`
- `homeassistant/auth/auth_store.py`
- `homeassistant/auth/jwt_wrapper.py`
- `homeassistant/auth/mfa_modules/notify.py`
- `homeassistant/auth/providers/trusted_networks.py`
- `homeassistant/bootstrap.py`
- `homeassistant/components/api/__init__.py`
- `homeassistant/components/assist_pipeline/__init__.py`
- `homeassistant/components/assist_pipeline/pipeline.py`
- `homeassistant/components/auth/login_flow.py`
- `homeassistant/components/automation/__init__.py`
- `homeassistant/components/automation/config.py`
- `homeassistant/components/automation/const.py`
- `homeassistant/components/button/const.py`
- `homeassistant/components/button/device_action.py`
- `homeassistant/components/button/icons.json`
- `homeassistant/components/button/strings.json`
- `homeassistant/components/button/trigger.py`
- `homeassistant/components/button/triggers.yaml`
- `homeassistant/components/config/auth.py`
- `homeassistant/components/config/automation.py`
- `homeassistant/components/config/config_entries.py`
- `homeassistant/components/config/const.py`
- `homeassistant/components/config/core.py`
- `homeassistant/components/config/device_registry.py`
- `homeassistant/components/config/entity_registry.py`
- `homeassistant/components/config/label_registry.py`
- `homeassistant/components/config/script.py`
- `homeassistant/components/config/view.py`
- `homeassistant/components/conversation/__init__.py`
- `homeassistant/components/conversation/agent_manager.py`
- `homeassistant/components/conversation/chat_log.py`
- `homeassistant/components/conversation/default_agent.py`
- `homeassistant/components/conversation/gazetteer.py`
- `homeassistant/components/conversation/manifest.json`
- `homeassistant/components/conversation/trigger.py`
- `homeassistant/components/fan/intent.py`
- `homeassistant/components/fan/reproduce_state.py`
- `homeassistant/components/filter/__init__.py`
- `homeassistant/components/filter/config_flow.py`
- `homeassistant/components/filter/sensor.py`
- `homeassistant/components/homeassistant/exposed_entities.py`
- `homeassistant/components/homeassistant/scene.py`
- `homeassistant/components/http/__init__.py`
- `homeassistant/components/http/auth.py`
- `homeassistant/components/http/config.py`
- `homeassistant/components/http/const.py`
- `homeassistant/components/http/server.py`
- `homeassistant/components/http/websocket_api.py`
- `homeassistant/components/input_text/entity.py`
- `homeassistant/components/light/const.py`
- `homeassistant/components/light/device_action.py`
- `homeassistant/components/light/helper.py`
- `homeassistant/components/light/reproduce_state.py`
- `homeassistant/components/lovelace/__init__.py`
- `homeassistant/components/lovelace/cast.py`
- `homeassistant/components/lovelace/const.py`
- `homeassistant/components/lovelace/strings.json`
- `homeassistant/components/marketplace/base.py`
- `homeassistant/components/marketplace/config_flow.py`
- `homeassistant/components/marketplace/const.py`
- `homeassistant/components/marketplace/migration.py`
- `homeassistant/components/marketplace/profiles.py`
- `homeassistant/components/marketplace/quality_scale.yaml`
- `homeassistant/components/marketplace/repairs.py`
- `homeassistant/components/marketplace/repositories/base.py`
- `homeassistant/components/marketplace/repositories/plugin.py`
- `homeassistant/components/marketplace/strings.json`
- `homeassistant/components/marketplace/utils/data.py`
- `homeassistant/components/marketplace/utils/storage.py`
- `homeassistant/components/marketplace/utils/validate.py`
- `homeassistant/components/matter/__init__.py`
- `homeassistant/components/matter/adapter.py`
- `homeassistant/components/matter/const.py`
- `homeassistant/components/matter/entity.py`
- `homeassistant/components/matter/helpers.py`
- `homeassistant/components/matter/manifest.json`
- `homeassistant/components/matter/number.py`
- `homeassistant/components/matter/select.py`
- `homeassistant/components/matter/switch.py`
- `homeassistant/components/number/device_action.py`
- `homeassistant/components/number/reproduce_state.py`
- `homeassistant/components/script/config.py`
- `homeassistant/components/script/llm.py`
- `homeassistant/components/search/__init__.py`
- `homeassistant/components/select/device_action.py`
- `homeassistant/components/select/reproduce_state.py`
- `homeassistant/components/statistics/config_flow.py`
- `homeassistant/components/switch/light.py`
- `homeassistant/components/switch/reproduce_state.py`
- `homeassistant/components/template/__init__.py`
- `homeassistant/components/template/alarm_control_panel.py`
- `homeassistant/components/template/binary_sensor.py`
- `homeassistant/components/template/button.py`
- `homeassistant/components/template/climate.py`
- `homeassistant/components/template/config.py`
- `homeassistant/components/template/config_flow.py`
- `homeassistant/components/template/const.py`
- `homeassistant/components/template/coordinator.py`
- `homeassistant/components/template/cover.py`
- `homeassistant/components/template/device_tracker.py`
- `homeassistant/components/template/entity.py`
- `homeassistant/components/template/event.py`
- `homeassistant/components/template/fan.py`
- `homeassistant/components/template/image.py`
- `homeassistant/components/template/light.py`
- `homeassistant/components/template/lock.py`
- `homeassistant/components/template/number.py`
- `homeassistant/components/template/repairs.py`
- `homeassistant/components/template/select.py`
- `homeassistant/components/template/sensor.py`
- `homeassistant/components/template/strings.json`
- `homeassistant/components/template/switch.py`
- `homeassistant/components/template/template_entity.py`
- `homeassistant/components/template/trigger_entity.py`
- `homeassistant/components/template/update.py`
- `homeassistant/components/template/vacuum.py`
- `homeassistant/components/template/validators.py`
- `homeassistant/components/template/weather.py`
- `homeassistant/components/text/device_action.py`
- `homeassistant/components/text/reproduce_state.py`
- `homeassistant/components/timer/entity.py`
- `homeassistant/components/timer/strings.json`
- `homeassistant/components/trace/const.py`
- `homeassistant/components/trace/websocket_api.py`
- `homeassistant/components/websocket_api/auth.py`
- `homeassistant/components/websocket_api/automation.py`
- `homeassistant/components/websocket_api/commands.py`
- `homeassistant/components/websocket_api/http.py`
- `homeassistant/config_entries.py`
- `homeassistant/const.py`
- `homeassistant/core.py`
- `homeassistant/core_config.py`
- `homeassistant/data_entry_flow.py`
- `homeassistant/helpers/area_registry.py`
- `homeassistant/helpers/config_validation.py`
- `homeassistant/helpers/device_registry.py`
- `homeassistant/helpers/entity.py`
- `homeassistant/helpers/entity_platform.py`
- `homeassistant/helpers/entity_registry.py`
- `homeassistant/helpers/floor_registry.py`
- `homeassistant/helpers/label_registry.py`
- `homeassistant/helpers/schema_config_entry_flow.py`
- `homeassistant/helpers/script.py`
- `homeassistant/helpers/selector.py`
- `homeassistant/helpers/service.py`
- `homeassistant/helpers/storage.py`
- `homeassistant/helpers/target.py`
- `homeassistant/helpers/template/__init__.py`
- `homeassistant/helpers/template/extensions/datetime.py`
- `homeassistant/helpers/template/extensions/devices.py`
- `homeassistant/helpers/template/extensions/functional.py`
- `homeassistant/helpers/template/extensions/math.py`
- `homeassistant/helpers/template/extensions/serialization.py`
- `homeassistant/helpers/template/extensions/state.py`
- `homeassistant/helpers/template/extensions/type_cast.py`
- `homeassistant/helpers/template/helpers.py`
- `homeassistant/helpers/template/states.py`
- `homeassistant/loader.py`
- `homeassistant/util/ulid.py`

</details>
