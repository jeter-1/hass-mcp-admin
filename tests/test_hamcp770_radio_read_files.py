"""HAMCP-770: the radio-health reads' Core files are in the drift inventory.

get_system_health include_radios (HAMCP-747 A1/A2, HAMCP-675 A3) reads Core's
system_health, otbr, zeroconf, zwave_js, zha and matter websocket commands.
Each path below is the same-component import closure of those handlers at exact
Core 2026.12.2, so a Core change to any of them flags the reads for review. The
Matter handler's closure (matter/api.py, matter/network_topology) was partly in
the inventory already; MATTER_PATHS are the rest (Cursor #757 r1 R1-01).
Offline: committed manifest and source records only.
"""
import importlib.util
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import core_release_evidence as evidence

PROFILE = "core.basic_websocket_read"
RECORDS = ROOT / "docs/evidence/hamcp315/core-sources"
VERSIONS = ("2026.10.3", "2026.11.0", "2026.11.3", "2026.12.0", "2026.12.1", "2026.12.2")
C = "homeassistant/components/"
RADIO_PATHS = tuple(C + p for p in (
    "otbr/__init__.py", "otbr/const.py", "otbr/homeassistant_hardware.py", "otbr/manifest.json",
    "otbr/types.py", "otbr/util.py", "otbr/websocket_api.py",
    "system_health/__init__.py", "system_health/manifest.json",
    "zeroconf/__init__.py", "zeroconf/const.py", "zeroconf/discovery.py", "zeroconf/manifest.json",
    "zeroconf/models.py", "zeroconf/usage.py", "zeroconf/websocket_api.py",
    "zha/__init__.py", "zha/api.py", "zha/const.py", "zha/entity.py", "zha/helpers.py",
    "zha/homeassistant_hardware.py", "zha/manifest.json", "zha/radio_manager.py",
    "zha/repairs/__init__.py", "zha/repairs/network_settings_inconsistent.py",
    "zha/repairs/wrong_silabs_firmware.py", "zha/services.py", "zha/update.py", "zha/websocket_api.py",
    "zwave_js/__init__.py", "zwave_js/addon.py", "zwave_js/api.py", "zwave_js/binary_sensor.py",
    "zwave_js/config_validation.py", "zwave_js/const.py", "zwave_js/discovery.py",
    "zwave_js/discovery_data_template.py", "zwave_js/entity.py", "zwave_js/event.py",
    "zwave_js/helpers.py", "zwave_js/lock_helpers.py", "zwave_js/manifest.json", "zwave_js/migrate.py",
    "zwave_js/models.py", "zwave_js/sensor.py", "zwave_js/services.py"))
MATTER_PATHS = tuple(C + "matter/" + p for p in (
    "addon.py", "binary_sensor.py", "ble_proxy.py", "button.py", "camera.py", "climate.py", "cover.py",
    "event.py", "fan.py", "light.py", "lock.py", "lock_helpers.py", "semantic_tags.py", "sensor.py",
    "services.py", "siren.py", "update.py", "util.py", "vacuum.py", "valve.py", "water_heater.py"))
# The Matter closure files the inventory already held (HAMCP-231, HAMCP-297).
MATTER_LISTED = tuple(C + "matter/" + p for p in (
    "__init__.py", "adapter.py", "api.py", "const.py", "discovery.py", "entity.py", "helpers.py",
    "manifest.json", "models.py", "number.py", "select.py", "switch.py"))
# Absent by omission, never by an invented digest: camera.py is new in 2026.11.0
# and semantic_tags.py in 2026.12.0.
MATTER_ABSENT = {"2026.10.3": [C + "matter/camera.py", C + "matter/semantic_tags.py"],
                 "2026.11.0": [C + "matter/semantic_tags.py"], "2026.11.3": [C + "matter/semantic_tags.py"]}


def record(version):
    return json.loads((RECORDS / (version + ".json")).read_text())


class RadioReadFiles(unittest.TestCase):
    def test_radio_closure_is_in_the_manifest_and_the_basic_websocket_profile(self):
        value = evidence.manifest()  # sorted, unique, bound witness for every path
        self.assertEqual(len(RADIO_PATHS), 47)
        self.assertEqual(len(set(RADIO_PATHS)), 47)
        self.assertTrue(set(RADIO_PATHS) <= set(value["paths"]))
        self.assertTrue(set(RADIO_PATHS) <= set(value["profiles"][PROFILE]))
        self.assertEqual(len(value["paths"]), 603)  # HAMCP-770: 535 + 47 radio + 21 Matter
        self.assertEqual(len(value["profiles"][PROFILE]), 126)  # HAMCP-770: 58 + 47 + 21

    def test_matter_closure_is_in_the_manifest_and_the_new_files_in_the_basic_websocket_profile(self):
        value = evidence.manifest()
        self.assertEqual((len(MATTER_PATHS), len(set(MATTER_PATHS))), (21, 21))
        self.assertEqual(set(MATTER_PATHS) & set(MATTER_LISTED), set())
        self.assertTrue(set(MATTER_PATHS) <= set(value["paths"]))
        self.assertTrue(set(MATTER_PATHS) <= set(value["profiles"][PROFILE]))
        self.assertTrue(set(MATTER_LISTED) <= set(value["paths"]))
        self.assertEqual({p for p in value["paths"] if p.startswith(C + "matter/")},
                         set(MATTER_PATHS) | set(MATTER_LISTED))

    def test_union_of_profiles_is_exactly_the_paths(self):
        value = evidence.manifest()
        union = set().union(*(set(v) for k, v in value["profiles"].items() if k != "binding_judgments"))
        self.assertEqual(union, set(value["paths"]))

    def test_every_radio_path_is_hashed_in_every_bound_source_record(self):
        for version in VERSIONS:
            hashes = record(version)["hashes"]
            with self.subTest(version=version):
                self.assertEqual([p for p in RADIO_PATHS if p not in hashes], [])
                self.assertTrue(all(len(hashes[p]) == 64 for p in RADIO_PATHS))

    def test_every_matter_path_is_hashed_where_the_release_has_it(self):
        for version in VERSIONS:
            hashes = record(version)["hashes"]
            with self.subTest(version=version):
                self.assertEqual([p for p in MATTER_PATHS if p not in hashes], MATTER_ABSENT.get(version, []))
                self.assertTrue(all(len(hashes[p]) == 64 for p in MATTER_PATHS if p in hashes))
        compatibility = json.loads((ROOT / "docs/evidence/hamcp315/manifest-compatibility.json").read_text())
        for item in compatibility["sources"]:
            with self.subTest(compatibility=item["version"]):
                missing = [p for p in item["missing_paths"] if p in MATTER_PATHS]
                self.assertEqual(missing, MATTER_ABSENT.get(item["version"], []))

    def test_definition_records_the_expansion(self):
        definition = evidence.manifest()["definition"]
        self.assertIn("HAMCP-770 expands (never narrows)", definition)

    def test_dropping_a_radio_path_from_the_bound_records_refuses(self):
        # Every new path must keep a bound witness; without one manifest() names
        # the path instead of silently accepting it. semantic_tags.py has its
        # witness only in the 2026.12 records.
        original = evidence.read_json
        for path in (C + "zha/repairs/wrong_silabs_firmware.py", C + "matter/semantic_tags.py"):
            def read(target, *args, **kwargs):
                value = original(target, *args, **kwargs)
                if Path(target).parent.name == "core-sources":
                    value["hashes"].pop(path, None)
                return value
            with self.subTest(path=path), patch.object(evidence, "read_json", side_effect=read):
                with self.assertRaisesRegex(ValueError, path.replace(".", r"\.")):
                    evidence.manifest()


def load_closure():
    spec = importlib.util.spec_from_file_location("hamcp770_closure", ROOT / "docs/evidence/hamcp770/closure.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ClosureScript(unittest.TestCase):
    """The committed reproduction script, on synthetic sources only (no Core archive)."""

    def setUp(self):
        self.closure = load_closure()

    def test_seeds_and_the_committed_list_agree(self):
        self.assertTrue(set(self.closure.SEEDS) <= set(RADIO_PATHS) | set(MATTER_LISTED))
        self.assertTrue({C + "matter/api.py", C + "matter/manifest.json"} <= set(self.closure.SEEDS))

    def test_follows_package_init_subpackages_and_same_component_absolute_imports(self):
        files = {
            C + "a/websocket_api.py": b"from .helpers import x  # from .ignored import y\nfrom .sub.mod import z\n",
            C + "a/__init__.py": b"from .const import DOMAIN\n",
            C + "a/const.py": b"DOMAIN = 'a'\n",
            C + "a/helpers.py": b"from homeassistant.components.a.models import (\n    M,\n    N as O,\n)\n",
            C + "a/models.py": b"",
            C + "a/sub/__init__.py": b"",
            C + "a/sub/mod.py": b"from ..const import DOMAIN\nfrom . import peer\n",
            C + "a/sub/peer.py": b"",
            C + "a/ignored.py": b"",
            C + "a/unrelated.py": b"",
        }
        paths, cross = self.closure.closure(files, [C + "a/websocket_api.py"])
        self.assertEqual(paths, sorted(C + "a/" + p for p in (
            "websocket_api.py", "__init__.py", "const.py", "helpers.py", "models.py",
            "sub/__init__.py", "sub/mod.py", "sub/peer.py")))
        self.assertEqual(cross, [])

    def test_other_components_are_reported_not_followed(self):
        files = {C + "a/api.py": b"from homeassistant.components.b.util import f\nimport homeassistant.components.c\n",
                 C + "b/util.py": b"", C + "c/__init__.py": b""}
        paths, cross = self.closure.closure(files, [C + "a/api.py"])
        self.assertEqual(paths, [C + "a/api.py"])
        self.assertEqual(cross, ["homeassistant.components.b.util", "homeassistant.components.c"])

    def test_missing_seed_and_escaping_relative_import_refuse(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            self.closure.closure({}, [C + "a/api.py"])
        with self.assertRaisesRegex(ValueError, "leaves the component"):
            self.closure.closure({C + "a/api.py": b"from ..b import x\n"}, [C + "a/api.py"])

    def test_archive_not_matching_committed_provenance_refuses(self):
        with tempfile.TemporaryDirectory(dir=ROOT / ".artifacts") as directory:
            archive = Path(directory) / "core.tar.gz"
            with tarfile.open(archive, "w:gz"):
                pass
            with self.assertRaisesRegex(ValueError, "does not match committed provenance"):
                self.closure.members("2026.12.2", archive)


if __name__ == "__main__":
    unittest.main()
