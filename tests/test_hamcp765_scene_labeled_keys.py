"""HAMCP-765: labeled scene keys are read the way Core reads them.

Core 2026.12.2 (9bb855bb) sets the scene component up through
``EntityComponent.async_setup``, which reads every ``scene`` and
``scene <label>`` key through ``config_per_platform``; the scene
``PLATFORM_SCHEMA`` makes ``merge_packages_config`` merge a package part as a
list. These tests prove:

* ``scene``, ``scene <label>`` and package parts (labeled or not) are read in
  Core's order, a single mapping counts as one item and an empty key is
  skipped, with no ``labeled_keys_not_read`` and no partial cause;
* a key whose domain is not ``scene`` (``scenes``, ``scene_extra``) is not
  read, and an include under it is not followed;
* the native projection of such a read has no partial reason;
* ``get_scene_config`` finds a scene defined under a labeled key, at the
  root or in a package, through the real native reader over a mount;
* a domain the table does not know still names its labeled keys (HAMCP-749).

Every value is synthetic. No live dependency is used.
"""

from __future__ import annotations

from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.clients.rest import ExpectedHttpStatus  # noqa: E402
from ha_mcp_engineering.native_reads import projections  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from tests.test_hamcp681_native_scene_config_sources import ROUTE, SCENE_ID, SceneBase  # noqa: E402
from tests.test_hamcp749_yaml_includes_labeled_keys import Mount, MountCase  # noqa: E402


ALL_KEYS = (
    "homeassistant:\n  packages:\n    pkg:\n"
    "      scene more:\n        - name: c\n"
    "      scene:\n        - name: p\n"
    "scene:\n  - name: a\n"
    "scene manual:\n  - name: b\n"
)


def names(result):
    return [item["name"] for item in result.value]


class SceneKeysAsCore(MountCase):
    def test_scene_labeled_and_package_keys_are_read_in_core_order(self) -> None:
        # Core merges a package part under its key as written (a new key goes
        # last), then config_per_platform reads the keys in config order.
        result = self.read({"configuration.yaml": ALL_KEYS}, "scene")
        self.assertEqual(names(result), ["a", "p", "b", "c"])
        self.assertNotIn(config_files.LABELED_KEYS_NOT_READ, result.limitations)
        self.assertEqual(result.limitations, (config_files.SHAPE_INFERRED,))
        self.assertEqual(result.packages_merged, ("pkg",))
        self.assert_complete(result)

    def test_a_labeled_key_alone_is_read(self) -> None:
        result = self.read({"configuration.yaml": "scene manual:\n  - name: b\n"}, "scene")
        self.assertEqual(names(result), ["b"])
        self.assertEqual(result.limitations, ())
        self.assert_complete(result)

    def test_a_single_mapping_is_one_item_and_an_empty_key_is_skipped(self) -> None:
        result = self.read({"configuration.yaml": (
            "scene:\n  - name: a\nscene one:\n  name: d\nscene empty:\n"
        )}, "scene")
        self.assertEqual(names(result), ["a", "d"])
        self.assert_complete(result)

    def test_a_key_of_another_domain_is_not_read(self) -> None:
        result = self.read({"configuration.yaml": (
            "scene:\n  - name: a\nscenes:\n  - name: x\nscene_extra:\n  - name: y\n"
            "scenex quirk:\n  - name: z\n"
        )}, "scene")
        self.assertEqual(names(result), ["a"])
        self.assertNotIn(config_files.LABELED_KEYS_NOT_READ, result.limitations)
        self.assert_complete(result)

    def test_an_include_under_a_key_of_another_domain_is_not_followed(self) -> None:
        # The key filter alone must keep these files closed, not only the value filter.
        result = self.read({
            "configuration.yaml": (
                "scene:\n  - name: a\nscenes: !include other.yaml\n"
                "scene_extra: !include ../outside.yaml\n"
                "scenex quirk: !include other.yaml\n"
            ),
            "other.yaml": "- name: x\n",
        }, "scene")
        self.assertEqual(names(result), ["a"])
        self.assertEqual(result.files_read, ("configuration.yaml",))
        self.assertEqual(result.not_read, ())
        self.assert_complete(result)

    def test_the_projection_of_a_labeled_read_has_no_partial_reason(self) -> None:
        outcome = self.mount({"configuration.yaml": ALL_KEYS}).outcome("scene")
        value, reasons = projections._yaml_outcome_value(outcome)
        self.assertEqual(reasons, set())
        self.assertEqual([item["name"] for item in value], ["a", "p", "b", "c"])

    def test_a_domain_outside_the_table_still_names_labeled_keys(self) -> None:
        result = self.read({"configuration.yaml": (
            "synthetic_integration:\n  - name: a\nsynthetic_integration manual:\n  - name: b\n"
        )}, "synthetic_integration")
        self.assertEqual(names(result), ["a"])
        self.assert_partial(result, config_files.LABELED_KEYS_NOT_READ)


def scene_yaml(scene_id, name):
    return (f"  - id: \"{scene_id}\"\n    name: {name}\n"
            "    entities:\n      light.synthetic_a: \"off\"\n")


class LabeledSceneLookupTests(SceneBase):
    """get_scene_config's YAML fallback over the real native reader."""

    def setUp(self):
        super().setUp()
        self.values[ROUTE] = ExpectedHttpStatus(404)
        self.files: dict[str, str] = {}

    async def yaml_reader(self, yaml_path, known_secrets):
        mount = Mount(self.files)
        self.addCleanup(mount.close)
        self.yaml_reads.append((yaml_path, known_secrets))
        return await config_files.read_native_yaml_path(yaml_path, known_secrets, mount.bases, time.monotonic)

    async def assert_found(self, name):
        reply = await self.run_read()
        self.assertEqual((reply["source"], reply["completeness"], reply["name"]),
                         ("configuration_files", "complete", name))
        self.assertEqual(reply["entities"], {"light.synthetic_a": "off"})
        files = self.source(reply, "configuration_files")
        self.assertEqual((files["status"], files["partial"], files["observed"]), (core.COMPLETE, [], 1))
        self.assertEqual([path for path, _ in self.yaml_reads], ["scene"])

    async def test_a_scene_under_a_labeled_key_is_found(self):
        self.files = {"configuration.yaml": (
            "scene:\n" + scene_yaml("1700000000009", "Plain")
            + "scene manual:\n" + scene_yaml(SCENE_ID, "Labeled")
        )}
        await self.assert_found("Labeled")

    async def test_a_scene_under_a_labeled_package_key_is_found(self):
        self.files = {"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      scene more:\n"
            + "".join("    " + line + "\n" for line in scene_yaml(SCENE_ID, "Packaged").splitlines())
            + "scene:\n" + scene_yaml("1700000000009", "Plain")
        )}
        await self.assert_found("Packaged")

    async def test_the_same_id_under_two_keys_is_refused_never_guessed(self):
        self.files = {"configuration.yaml": (
            "scene:\n" + scene_yaml(SCENE_ID, "First") + "scene manual:\n" + scene_yaml(SCENE_ID, "Second")
        )}
        await self.refused("sources_unavailable")


if __name__ == "__main__":
    unittest.main()
