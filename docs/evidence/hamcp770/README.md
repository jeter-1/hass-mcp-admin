# HAMCP-770: radio-health read files in the Core drift inventory

`get_system_health` with `include_radios` (HAMCP-747 A1/A2, HAMCP-675 A3) reads
Core's `system_health`, `otbr`, `zeroconf`, `zwave_js`, `zha` and `matter`
(`matter/network_topology`, in `matter/api.py`) websocket commands. Before this
change none of the first five components' files, and only 12 of Matter's, were
in `ci/core-contract-read-files.json`, so a Core release that changed the rest
did not flag the reads for review. This item adds them. It is offline CI data only: no
runtime code, schema, tool, provider route or workflow changes.

## Scope (architect ruling, 2026-12-15)

- **Paths:** the exact same-component import closure of the radio handlers,
  **47 paths**. The plan's hand count was 42; the script below found 5 more
  files the code reaches (`otbr/__init__.py` and `otbr/homeassistant_hardware.py`,
  which run whenever `otbr.websocket_api` is imported, and the 3 files of the
  `zha/repairs/` subpackage). The ruling is that the principle governs, not the
  count.
- **Matter (Cursor #757 r1 R1-01; architect ruling, 2026-12-15):** the same rule
  applied to `matter/api.py` gives 33 files at 2026.12.2 (with
  `matter/manifest.json`). 12 were already in the manifest; the other **21** are
  added. `api.py` imports `adapter.py` and `helpers.py`, `adapter.py` imports
  `discovery.py`, `discovery.py` imports the platform modules, and `helpers.py`
  imports `semantic_tags.py` (new in Core 2026.12.0).
- **Profile:** the 47 and the 21 go into `core.basic_websocket_read`, the profile
  the radio reads admit under (58 -> 126 paths). The 12 Matter files already in
  the manifest keep their existing profiles. No lane record is regenerated.
- **Manifest:** 535 -> **603** paths (+47 radio, +21 Matter). No removals; every
  prior profile mapping is kept. The `definition` gains a "HAMCP-770 expands
  (never narrows)" clause.

| Component | Files |
|---|---|
| `system_health` | `__init__.py`, `manifest.json` (2) |
| `otbr` | `__init__.py`, `const.py`, `homeassistant_hardware.py`, `manifest.json`, `types.py`, `util.py`, `websocket_api.py` (7) |
| `zeroconf` | `__init__.py`, `const.py`, `discovery.py`, `manifest.json`, `models.py`, `usage.py`, `websocket_api.py` (7) |
| `zwave_js` | `__init__.py`, `addon.py`, `api.py`, `binary_sensor.py`, `config_validation.py`, `const.py`, `discovery.py`, `discovery_data_template.py`, `entity.py`, `event.py`, `helpers.py`, `lock_helpers.py`, `manifest.json`, `migrate.py`, `models.py`, `sensor.py`, `services.py` (17) |
| `zha` | `__init__.py`, `api.py`, `const.py`, `entity.py`, `helpers.py`, `homeassistant_hardware.py`, `manifest.json`, `radio_manager.py`, `repairs/__init__.py`, `repairs/network_settings_inconsistent.py`, `repairs/wrong_silabs_firmware.py`, `services.py`, `update.py`, `websocket_api.py` (14) |
| `matter` (added) | `addon.py`, `binary_sensor.py`, `ble_proxy.py`, `button.py`, `camera.py`, `climate.py`, `cover.py`, `event.py`, `fan.py`, `light.py`, `lock.py`, `lock_helpers.py`, `semantic_tags.py`, `sensor.py`, `services.py`, `siren.py`, `update.py`, `util.py`, `vacuum.py`, `valve.py`, `water_heater.py` (21) |
| `matter` (already listed) | `__init__.py`, `adapter.py`, `api.py`, `const.py`, `discovery.py`, `entity.py`, `helpers.py`, `manifest.json`, `models.py`, `number.py`, `select.py`, `switch.py` (12) |

The Thread handler's same-component closure (5 files from
`thread/websocket_api.py`) was already in the manifest, as were
`config/config_entries.py` and `websocket_api/*`.

### Files a bound release lacks

Two of the 21 Matter files are missing from older bound releases:

| Version | Absent Matter files |
|---|---|
| 2026.10.3 | `matter/camera.py`, `matter/semantic_tags.py` |
| 2026.11.0 | `matter/semantic_tags.py` |
| 2026.11.3 | `matter/semantic_tags.py` |

The records hold them by omission, as they already do for other paths: the
generator hashes only archive members that exist
(`docs/evidence/hamcp290/lane/generate_source_records.py:40-61`) and, for the
releases `manifest-compatibility.json` covers (2026.10.3 and 2026.11.0), lists
the rest in its `missing_paths` (`:82`). For 2026.11.3 the absence is the
omission from its source record, which `compare_sources` reads. The manifest
guard requires only that each path is present in at least one bound record
(`scripts/core_release_evidence.py:94-98`); `semantic_tags.py`'s witnesses are
the three 2026.12 records. Two absences compare equal, and an absence against a
present file is a difference.

## Reproducing the closure

`closure.py` in this directory derives the list. Its seeds are the handler
files the reads call plus each component's `manifest.json`:
`system_health/__init__.py`, `otbr/websocket_api.py`, `zeroconf/__init__.py`,
`zeroconf/websocket_api.py`, `zwave_js/api.py`, `zha/websocket_api.py` and
`matter/api.py`.

- It verifies the archive's SHA-256 against the committed provenance fixture
  before reading, and reads tar members without extracting them.
- Core 2026.12 uses Python 3.14 syntax, so imports are found by text match on
  `from X import ...` and `import X` statements (comments stripped), not by
  `ast`.
- Relative imports resolve against the importing file's package. Same-component
  absolute imports resolve against the component root. Importing `a.b` also
  counts the package `__init__.py` files it executes.
- Imports of other components are printed on stderr as `CROSS` and not followed.

From the repository root, with the exact archive staged outside the tracked tree:

```
python3 -I docs/evidence/hamcp770/closure.py \
  --archive 2026.12.2=.artifacts/core-archives/core-2026.12.2.tar.gz
```

The output at 2026.12.2 is 80 paths: the 47 above and the 33 Matter files,
which `tests/test_hamcp770_radio_read_files.py` pins. On the other bound
archives it is the same set less the files that release lacks (78 at 2026.10.3,
79 at 2026.11.0 and 2026.11.3, 80 at 2026.12.0 and 2026.12.1). All 47 radio
paths are present in each.

### Imports not followed (other components)

These are imported by the closure's files but belong to other components, so
they are outside this closure. `thread` and `websocket_api` are already in the
manifest; the rest are not covered by this item.

`automation`, `binary_sensor`, `bluetooth`, `button`, `camera`, `climate`,
`cover`, `event`, `fan`, `hassio`,
`homeassistant_hardware.firmware_config_flow`, `homeassistant_hardware.helpers`,
`homeassistant_hardware.silabs_multiprotocol_addon`, `homeassistant_hardware.util`,
`homeassistant_sky_connect`, `homeassistant_yellow`, `http`, `light`, `lock`,
`network`, `number`, `persistent_notification`, `repairs`, `script`, `select`,
`sensor`, `siren`, `switch`, `system_log`, `thread`, `update`, `usb`, `vacuum`,
`valve`, `water_heater`, `websocket_api`.

`closure.py` prints `CROSS` only for dotted imports. Three targets are also
imported in the short form `from homeassistant.components import X`:
`network` (only in `zeroconf/__init__.py`, Cursor #757 r1 R1-02), `usb` and
`websocket_api`. They are listed above by hand; none is followed.

Non-component Core imports (`homeassistant.core`, `homeassistant.helpers.*`,
`homeassistant.const`, and so on) are not followed either. Third-party libraries
(`zwave_js_server`, `zha`, `python_otbr_api`, `zeroconf` and so on) are outside
Core and not covered by any Core manifest.

## Source records

The six O3 records under `docs/evidence/hamcp315/core-sources/` and
`manifest-compatibility.json` were regenerated by the unchanged HAMCP-290
generator from the exact archives:

```
python -I docs/evidence/hamcp290/lane/generate_source_records.py \
  --archive 2026.10.3=.artifacts/core-archives/core-2026.10.3.tar.gz \
  --archive 2026.11.0=.artifacts/core-archives/core-2026.11.0.tar.gz \
  --archive 2026.11.3=.artifacts/core-archives/core-2026.11.3.tar.gz \
  --archive 2026.12.0=.artifacts/core-archives/core-2026.12.0.tar.gz \
  --archive 2026.12.1=.artifacts/core-archives/core-2026.12.1.tar.gz \
  --archive 2026.12.2=.artifacts/core-archives/core-2026.12.2.tar.gz [--check]
```

Each archive was fetched from `codeload.github.com/home-assistant/core/tar.gz/<commit>`
and its SHA-256 matched the committed provenance fixture before use:

| Version | Source commit | Archive SHA-256 | Present hashes |
|---|---|---|---|
| 2026.10.3 | `1f214b8461dd1fbbd66e10765c6905f49d3c1d86` | `57a15d2dcabb8703c9b9d08e8c243e8a7130db8cb8618e1c799ae46e1c75e4e9` | 462 -> 528 |
| 2026.11.0 | `74cf5a49c63ed8d4d87717844bf14f79c28c9cea` | `85f3c42c9f77aa45e01faff4471007beadf5cb50c4324f496a239139eec70ff1` | 534 -> 601 |
| 2026.11.3 | `92da9f154079459b9e547126f9bd9fce726de16a` | `907b4bcabd8eec3a51ffee8ec1352a34f9482373aa86b890eb7be0c6e627f504` | 534 -> 601 |
| 2026.12.0 | `7574142344f54a1d052918c7ecb7c5172f2a7dcb` | `5ccd8ee34d110b045247633206d63f6b12f782f4bb70cda1163ab2c48f50f707` | 534 -> 602 |
| 2026.12.1 | `75c9cebdc3bfc891520c653592443fd8d13ca88c` | `e65741f826ba1cf8bcf3db6e51b39cfd9f4023f773c504f3f55d2b7d7792afca` | 534 -> 602 |
| 2026.12.2 | `9bb855bb1b7c3ac0427c71e3f6a77af9b6a27dcd` | `a138b1745a6389fd33b6220cc0dbe6b04b5b21757ba823ca7a5defffda7fe8be` | 534 -> 602 |

- Only additions: no existing hash changed. Each record gains +47 radio hashes
  and +19, +20 or +21 Matter hashes (the absences above).
- Absent manifest paths: 2026.10.3 lacks 75 (73 before, + `matter/camera.py`
  and `matter/semantic_tags.py`); 2026.11.0 and 2026.11.3 lack
  `helpers/condition.py` and `matter/semantic_tags.py`; the 2026.12 records lack
  only `helpers/condition.py`.
- `--check` reproduces every committed byte.
- Of the new paths, 31 differ between 2026.11.3 and 2026.12.2 (21 radio and 10
  Matter, among them `semantic_tags.py`, absent then present; 163 -> 194
  differing files in that comparison), 1 differs between 2026.11.0 and 2026.11.3
  (`zha/manifest.json`; 7 -> 8), 1 differs between 2026.12.0 and 2026.12.1
  (`matter/binary_sensor.py`), and none differ between 2026.12.1 and 2026.12.2.
  The 2026.12.1 binding was reviewed before this file was inventoried, so that
  review did not consider its change; `tests/test_core_evidence_workflow_anchor.py`
  now pins it with the four reviewed files.
- `test_core_o3_union_manifest`'s cross-layout test now counts true differences
  (paths present in one release and absent in the other), because
  `matter/semantic_tags.py` is absent from both 2026.10.3 and 2026.11.0: 74
  additions (73 + `matter/camera.py`) and the one removal
  `helpers/condition.py`.

## Committed receipts

Signed lane receipts record the manifest SHA-256 of their own run. The HAMCP-231
receipts carry `073fa5ad…` and the HAMCP-346 seq20 receipt carries `6779ff51…`
(the manifest just before this change). They are historical signed artifacts,
pinned byte for byte by `tests/test_signed_review_artifacts.py`, and are not
edited. `verify_context` compares the manifest digest within one run only, so a
new manifest digest (`1a9b3bd4…` after this change) does not invalidate them,
as with HAMCP-297 and HAMCP-552.

## Load

Offline CI data only. Nothing reads the manifest or the records at request
time, so neither the house-scale fixture (about 450 plans and 350 tasks) nor a
large house is affected. Core evidence hashes up to 68 more archive members
per record in CI, which is negligible.

## Notes for the release docs

- The Core drift inventory now covers the files behind the radio health reads
  (`get_system_health` with `include_radios`): system_health, OTBR, zeroconf,
  Z-Wave JS, ZHA and Matter. A Core release that changes any of them is flagged
  for review. 535 -> 603 paths; no runtime change.

## What was not checked

- Imports into other components and non-component Core modules (listed above)
  are not in the closure.
- The closure is a text-match scan, not an import of Core; dynamic imports
  (`importlib`, platform loading by name) are not seen.
- Third-party libraries the handlers call are outside Core and not covered.
- No live Home Assistant, image or deployed endpoint was used; this item ran no
  Core evidence lane locally (CI runs the Core evidence workflow on the PR).
- `test_generator_reproduces_committed_records` in
  `tests/test_core_marketplace_read_local.py`,
  `test_core_thread_matter_topology_local.py`,
  `test_core_security_metadata_local.py` and
  `test_core_device_configuration_local.py` runs only when Core archives are staged at
  `.artifacts/inputs/`. When staged they fail before reading the manifest,
  because they pass two archives while six records are committed. That is
  pre-existing and unrelated to this item; CI skips them. The full six-archive
  `--check` above is the reproduction evidence here.
