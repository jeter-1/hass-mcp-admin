"""HAMCP-749 (release 2.18.0, B2): labeled keys, packages and includes read as Core reads them.

Architect ruling E2a F (labeled keys for every reader purpose) and E2c F
(``package_merge_shape_inferred`` is a limitation, not a partial cause, when
the merge follows Core's rule for the domain). Core 2026.12.2 (9bb855bb):

- ``homeassistant/config.py`` ``merge_packages_config``: a list merge when the
  domain's ``PACKAGE_MERGE_HINT`` is ``list``, the integration has a
  ``PLATFORM_SCHEMA``, or its ``CONFIG_SCHEMA`` keys the domain to a list;
  otherwise a dict merge, and a non-dict package value is logged and skipped.
- ``config_per_platform`` reads ``<domain> <label>`` keys for a
  ``PLATFORM_SCHEMA`` domain (sensor, binary_sensor, automation) and for
  script's own validator, where the first object_id wins.
- ``template/config.py`` ``async_validate_config`` chains every key that
  starts with ``template`` and splits into more than one word.
- A ``CONFIG_SCHEMA`` domain (sql, group, recorder, the helpers) validates its
  exact key only, so ``group <label>:`` is ignored by Core and by the reader.
- Scene reads labeled keys in Core, and since HAMCP-765 the reader does too.
  A domain the reader has no rule for still names its labeled keys with
  ``labeled_keys_not_read``.

The dependency index (``dependency/yaml_sources.py``) reads ``template`` and
``script`` only, as merged by the reader: no second parse of packages.

Every tree is a disposable synthetic directory; every secret is a placeholder.
No network, no live Home Assistant.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.dependency import yaml_sources as ys  # noqa: E402
from ha_mcp_engineering.native_reads import projections  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402
from ha_mcp_engineering.search import yaml_redaction  # noqa: E402

SECRET_VALUE = "SYNTHETIC-NOT-A-REAL-SECRET-0749"
OUTSIDE_VALUE = "SYNTHETIC-OUTSIDE-MOUNT-0749"


class Mount:
    """A disposable mount: ``configuration.yaml`` and friends, plus a sibling outside it."""

    def __init__(self, files: dict[str, str], outside: dict[str, str] | None = None) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hamcp749-")
        self.root = Path(self._tmp.name)
        self.mount = self.root / "config"
        self.mount.mkdir()
        for rel, text in (outside or {}).items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        for rel, text in files.items():
            path = self.mount / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.opened: list[str] = []

    @property
    def bases(self) -> tuple[tuple[str, str], ...]:
        return ((os.fspath(self.mount), "mount_config"),)

    def close(self) -> None:
        self._tmp.cleanup()

    def read(self, yaml_path: str, known_secrets: tuple[str, ...] = ()):
        real_open, real_builtin_open = os.open, builtins.open
        mount = self.mount

        def note(path) -> None:
            if isinstance(path, (str, bytes, os.PathLike)):
                rel = os.path.relpath(os.fsdecode(path), mount)
                if not rel.startswith(".."):
                    self.opened.append(rel)

        def tracking_open(path, *args, **kwargs):
            note(path)
            return real_open(path, *args, **kwargs)

        def tracking_builtin_open(path, *args, **kwargs):
            note(path)
            return real_builtin_open(path, *args, **kwargs)

        with mock.patch.object(os, "open", tracking_open), mock.patch.object(
            builtins, "open", tracking_builtin_open
        ), mock.patch.object(io, "open", tracking_builtin_open):
            return config_files.read_yaml_path(
                yaml_path=yaml_path, known_secrets=known_secrets, bases=self.bases,
            )

    def outcome(self, yaml_path: str) -> dict:
        outcome, _status, _files = asyncio.run(config_files.read_native_yaml_path(
            yaml_path, (), self.bases, time.monotonic,
        ))
        return outcome


class MountCase(unittest.TestCase):
    def mount(self, files: dict[str, str], outside: dict[str, str] | None = None) -> Mount:
        mount = Mount(files, outside)
        self.addCleanup(mount.close)
        return mount

    def read(self, files: dict[str, str], yaml_path: str, **kwargs):
        return self.mount(files).read(yaml_path, **kwargs)

    def assert_complete(self, result) -> None:
        self.assertEqual(result.outcome, "read")
        self.assertFalse(result.partial, result.limitations)

    def assert_partial(self, result, limitation: str) -> None:
        self.assertEqual(result.outcome, "read")
        self.assertTrue(result.partial)
        self.assertIn(limitation, result.limitations)


# ---------------------------------------------------------------------------
# Core's rule per domain.


class TemplateKeysChainAsCore(MountCase):
    def test_labeled_template_keys_chain_in_config_order(self) -> None:
        result = self.read({"configuration.yaml": (
            "template:\n  - sensor:\n      - name: a\n"
            "template extra:\n  sensor:\n    - name: b\n"
            "templatex quirk:\n  - sensor:\n      - name: c\n"
            "'template\tfoo':\n  - sensor:\n      - name: d\n"
            "templates:\n  - sensor:\n      - name: not_read\n"
        )}, "template")
        self.assertTrue(result.found)
        self.assertEqual(
            [section["sensor"][0]["name"] for section in result.value], ["a", "b", "c", "d"],
        )
        self.assert_complete(result)

    def test_package_template_and_labeled_template_merge_once(self) -> None:
        result = self.read({
            "configuration.yaml": (
                "homeassistant:\n  packages: !include_dir_named packages\n"
                "template:\n  sensor:\n    - name: root\n"
            ),
            "packages/pkg.yaml": (
                "template:\n  - sensor:\n      - name: pkg\n"
                "template more:\n  - sensor:\n      - name: pkg_more\n"
            ),
        }, "template")
        names = [section["sensor"][0]["name"] for section in result.value]
        self.assertEqual(names, ["root", "pkg", "pkg_more"])
        self.assertEqual(result.packages_merged, ("pkg",))
        self.assertIn("package_merge_shape_inferred", result.limitations)
        self.assert_complete(result)

    def test_a_bare_template_key_keeps_its_written_shape(self) -> None:
        result = self.read({"configuration.yaml": "template:\n  sensor:\n    - name: a\n"}, "template")
        self.assertEqual(result.value, {"sensor": [{"name": "a"}]})
        self.assert_complete(result)

    def test_a_package_key_core_merges_but_template_ignores_is_not_read(self) -> None:
        # domain_key gives "template" for "template <tab>", so Core merges the
        # package part under that key; the template validator then skips it,
        # because the key splits into one word.
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n"
            "      template:\n        - sensor:\n            - name: pkg\n"
            "      \"template \\t\":\n        - sensor:\n            - name: ignored_by_core\n"
            "template:\n  - sensor:\n      - name: root\n"
        )}, "template")
        self.assertEqual([section["sensor"][0]["name"] for section in result.value], ["root", "pkg"])
        self.assert_complete(result)


class ScriptKeysAsCore(MountCase):
    def test_labeled_script_keys_merge_and_the_first_object_id_wins(self) -> None:
        result = self.read({"configuration.yaml": (
            "script:\n  a:\n    sequence: []\n  b:\n    alias: first\n    sequence: []\n"
            "script more:\n  b:\n    alias: second\n    sequence: []\n  c:\n    sequence: []\n"
        )}, "script")
        self.assertEqual(list(result.value), ["a", "b", "c"])
        self.assertEqual(result.value["b"]["alias"], "first")
        self.assertIn("script_duplicate_object_id_skipped", result.limitations)
        self.assert_complete(result)

    def test_informational_tokens_never_make_the_reply_envelope_partial(self) -> None:
        """Architect condition 3: the sealed envelope lists them and stays complete."""
        cases = {
            "script": ("script:\n  b:\n    sequence: []\nscript more:\n  b:\n    sequence: []\n",
                       "script_duplicate_object_id_skipped"),
            "recorder": ("recorder:\n  purge_keep_days: 3\n"
                         "homeassistant:\n  packages:\n    db:\n      recorder:\n        commit_interval: 5\n",
                         "package_merge_shape_inferred"),
        }
        for path, (text, token) in cases.items():
            with self.subTest(path=path):
                data = self.mount({"configuration.yaml": text}).outcome(path)["data"]
                self.assertIn(token, data["limitations"])
                self.assertEqual(data["completeness"], "complete")
                self.assertEqual(data["redaction"]["redacted_field_count"], 0)

    def test_scripts_yaml_under_a_labeled_key_is_followed(self) -> None:
        mount = self.mount({
            "configuration.yaml": "script: !include scripts.yaml\nscript manual: !include manual.yaml\n",
            "scripts.yaml": "ui_one:\n  sequence: []\n",
            "manual.yaml": "by_hand:\n  sequence: []\n",
        })
        result = mount.read("script")
        self.assertEqual(sorted(result.value), ["by_hand", "ui_one"])
        self.assertIn("scripts.yaml", result.files_read)
        self.assertIn("manual.yaml", result.files_read)
        self.assertTrue(result.includes_followed)
        self.assert_complete(result)

    def test_a_package_script_merges_as_a_dict(self) -> None:
        result = self.read({
            "configuration.yaml": (
                "homeassistant:\n  packages:\n    pkg:\n      script:\n        p:\n          sequence: []\n"
                "script:\n  a:\n    sequence: []\n"
            ),
        }, "script")
        self.assertEqual(sorted(result.value), ["a", "p"])
        self.assert_complete(result)

    def test_a_package_script_that_is_not_a_mapping_is_skipped_and_named(self) -> None:
        result = self.read({
            "configuration.yaml": (
                "homeassistant:\n  packages:\n    pkg:\n      script:\n        - not_a_mapping\n"
                "script:\n  a:\n    sequence: []\n"
            ),
        }, "script")
        self.assertEqual(list(result.value), ["a"])
        self.assert_partial(result, "package_merge_not_mergeable:pkg")

    def test_a_labeled_script_section_that_is_not_a_mapping_is_partial(self) -> None:
        result = self.read({"configuration.yaml": (
            "script:\n  a:\n    sequence: []\n"
            "script more:\n  - not_a_mapping\n"
        )}, "script")
        self.assertEqual(list(result.value), ["a"])
        self.assert_partial(result, "script_section_not_mergeable")

    def test_a_lone_script_list_is_merged_by_object_id(self) -> None:
        # Cursor r1 HAMCP749-SCRIPT-LIST: Core's script validator reads every
        # key through config_per_platform, so a lone list section is merged too.
        result = self.read({"configuration.yaml": (
            "script:\n  - hello:\n      sequence: []\n  - bye:\n      sequence: []\n"
        )}, "script")
        self.assertEqual(result.value, {"hello": {"sequence": []}, "bye": {"sequence": []}})
        self.assert_complete(result)

    def test_a_lone_script_list_with_a_non_mapping_item_is_partial(self) -> None:
        result = self.read({"configuration.yaml": (
            "script:\n  - hello:\n      sequence: []\n  - not_a_mapping\n"
        )}, "script")
        self.assertEqual(result.value, {"hello": {"sequence": []}})
        self.assert_partial(result, "script_section_not_mergeable")

    def test_a_lone_script_mapping_is_unchanged(self) -> None:
        result = self.read({"configuration.yaml": "script:\n  a:\n    sequence: []\n"}, "script")
        self.assertEqual(result.value, {"a": {"sequence": []}})
        self.assert_complete(result)

    def test_a_path_below_script_reaches_a_labeled_key(self) -> None:
        result = self.read({"configuration.yaml": (
            "script:\n  a:\n    sequence: []\n"
            "script more:\n  c:\n    alias: from_label\n    sequence: []\n"
        )}, "script.c.alias")
        self.assertTrue(result.found)
        self.assertEqual(result.value, "from_label")


class PlatformDomainsChain(MountCase):
    def test_sensor_labeled_keys_chain_and_skip_empty_ones(self) -> None:
        result = self.read({"configuration.yaml": (
            "sensor:\n  - platform: a\n"
            "sensor extra:\n  platform: b\n"
            "sensor empty:\n"
            "sensorx:\n  - platform: not_read\n"
        )}, "sensor")
        self.assertEqual([item["platform"] for item in result.value], ["a", "b"])
        self.assert_complete(result)

    def test_binary_sensor_package_merges_as_a_list(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      binary_sensor:\n        platform: p\n"
            "binary_sensor:\n  platform: a\n"
        )}, "binary_sensor")
        self.assertEqual([item["platform"] for item in result.value], ["a", "p"])
        self.assert_complete(result)

    def test_automation_labeled_keys_are_read(self) -> None:
        result = self.read({"configuration.yaml": (
            "automation: []\nautomation manual:\n  - id: x\n    alias: by_hand\n"
        )}, "automation")
        self.assertEqual([item["id"] for item in result.value], ["x"])
        self.assert_complete(result)


class ExactKeyDomains(MountCase):
    def test_sql_reads_its_exact_key_and_a_package_list_merges(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      sql:\n        name: p\n"
            "sql:\n  - name: a\n"
            "sql extra:\n  - name: ignored_by_core\n"
        )}, "sql")
        self.assertEqual([item["name"] for item in result.value], ["a", "p"])
        self.assertNotIn("labeled_keys_not_read", result.limitations)
        self.assert_complete(result)

    def test_a_list_merge_drops_empty_items_as_core_remove_falsy_does(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      sql:\n        - name: p\n        -\n"
            "sql:\n  - name: a\n  -\n"
        )}, "sql")
        self.assertEqual(result.value, [{"name": "a"}, {"name": "p"}])
        self.assert_complete(result)

    def test_group_reads_its_exact_key_and_a_package_dict_merges(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      group:\n        p:\n          entities: []\n"
            "group:\n  a:\n    entities: []\n"
            "group extra:\n  ignored_by_core:\n    entities: []\n"
        )}, "group")
        self.assertEqual(sorted(result.value), ["a", "p"])
        self.assertNotIn("labeled_keys_not_read", result.limitations)
        self.assert_complete(result)

    def test_a_labeled_package_key_of_an_exact_domain_is_not_merged(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      group extra:\n"
            "        ignored_by_core:\n          entities: []\n"
            "group:\n  a:\n    entities: []\n"
        )}, "group")
        self.assertEqual(sorted(result.value), ["a"])
        self.assertEqual(result.packages_merged, ())
        self.assertNotIn("package_merge_shape_inferred", result.limitations)
        self.assert_complete(result)

    def test_a_dict_domain_skips_a_package_list_as_core_does(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      group:\n        - not_a_mapping\n"
            "group:\n  a:\n    entities: []\n"
        )}, "group")
        self.assertEqual(sorted(result.value), ["a"])
        self.assert_partial(result, "package_merge_not_mergeable:pkg")

    def test_recorder_with_a_package_is_complete(self) -> None:
        result = self.read({
            "configuration.yaml": (
                "homeassistant:\n  packages: !include_dir_named packages\n"
                "recorder:\n  purge_keep_days: 5\n"
            ),
            "packages/db.yaml": "recorder:\n  commit_interval: 30\n",
        }, "recorder")
        self.assertEqual(result.value, {"purge_keep_days": 5, "commit_interval": 30})
        self.assertIn("package_merge_shape_inferred", result.limitations)
        self.assert_complete(result)

    def test_a_duplicate_package_scalar_stays_partial(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    db:\n      recorder:\n        purge_keep_days: 9\n"
            "recorder:\n  purge_keep_days: 5\n"
        )}, "recorder")
        self.assertEqual(result.value["purge_keep_days"], 5)
        self.assert_partial(result, "package_merge_duplicate_key:db")

    def test_homeassistant_is_never_package_merged(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  name: synthetic\n  packages:\n    pkg:\n      homeassistant:\n        unit_system: metric\n"
        )}, "homeassistant")
        self.assertNotIn("unit_system", result.value)
        self.assertEqual(result.packages_merged, ())

    def test_a_labeled_homeassistant_key_is_ignored_as_core_ignores_it(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  name: synthetic\n"
            "homeassistant extra:\n  name: ignored_by_core\n"
        )}, "homeassistant")
        self.assertEqual(result.value, {"name": "synthetic"})
        self.assertNotIn("labeled_keys_not_read", result.limitations)
        self.assert_complete(result)


class OtherDomains(MountCase):
    # HAMCP-765: scene is in the table now, so its labeled keys are read; a
    # domain with no rule keeps the named-not-read guard.
    def test_a_labeled_key_of_a_domain_with_no_rule_is_named_not_read(self) -> None:
        result = self.read({"configuration.yaml": (
            "synthetic_integration:\n  - name: a\n    entities: {}\n"
            "synthetic_integration manual:\n  - name: b\n    entities: {}\n"
        )}, "synthetic_integration")
        self.assertEqual([item["name"] for item in result.value], ["a"])
        self.assert_partial(result, "labeled_keys_not_read")

    def test_a_labeled_scene_key_is_read(self) -> None:
        result = self.read({"configuration.yaml": (
            "scene:\n  - name: a\n    entities: {}\nscene manual:\n  - name: b\n    entities: {}\n"
        )}, "scene")
        self.assertEqual([item["name"] for item in result.value], ["a", "b"])
        self.assertEqual(result.limitations, ())
        self.assert_complete(result)

    def test_a_labeled_key_inside_a_package_is_named_not_read(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      synthetic_integration more:\n        - name: b\n"
            "synthetic_integration:\n  - name: a\n"
        )}, "synthetic_integration")
        self.assert_partial(result, "labeled_keys_not_read")

    def test_a_labeled_scene_key_inside_a_package_is_read(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      scene more:\n        - name: b\n"
            "scene:\n  - name: a\n"
        )}, "scene")
        self.assertEqual([item["name"] for item in result.value], ["a", "b"])
        self.assertNotIn("labeled_keys_not_read", result.limitations)
        self.assert_complete(result)

    def test_a_scene_package_merge_is_core_s_list_merge(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      scene:\n        - name: p\n"
            "scene:\n  - name: a\n"
        )}, "scene")
        self.assertEqual([item["name"] for item in result.value], ["a", "p"])
        self.assertEqual(result.limitations, ("package_merge_shape_inferred",))
        self.assertFalse(result.partial, "scene's merge is Core's list merge")

    def test_an_unknown_domain_merge_is_still_inferred(self) -> None:
        result = self.read({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      synthetic_integration:\n        - name: p\n"
            "synthetic_integration:\n  - name: a\n"
        )}, "synthetic_integration")
        self.assertEqual([item["name"] for item in result.value], ["a", "p"])
        self.assertEqual(result.limitations, ("package_merge_shape_inferred",))
        self.assertTrue(result.partial, "an unknown domain's merge is still inferred")


# ---------------------------------------------------------------------------
# Includes under a labeled key: confined, bounded, never resolving a secret.


class IncludesStayConfined(MountCase):
    def test_an_include_outside_the_mount_is_named_not_read(self) -> None:
        mount = self.mount(
            {"configuration.yaml": "script: {}\nscript more: !include ../outside.yaml\n"},
            outside={"outside.yaml": f"leak:\n  alias: {OUTSIDE_VALUE}\n  sequence: []\n"},
        )
        result = mount.read("script")
        self.assertNotIn(OUTSIDE_VALUE, repr(result))
        self.assertIn("outside_mount", result.not_read)
        self.assertTrue(result.partial)

    def test_a_symlink_that_escapes_the_mount_is_named_not_read(self) -> None:
        mount = self.mount(
            {"configuration.yaml": "script: {}\nscript more: !include linked.yaml\n"},
            outside={"outside.yaml": f"leak:\n  alias: {OUTSIDE_VALUE}\n  sequence: []\n"},
        )
        os.symlink(mount.root / "outside.yaml", mount.mount / "linked.yaml")
        result = mount.read("script")
        self.assertNotIn(OUTSIDE_VALUE, repr(result))
        self.assertIn("outside_mount", result.not_read)
        self.assertTrue(result.partial)

    def _chain(self, depth: int) -> dict[str, str]:
        files = {"configuration.yaml": "script: {}\nscript deep: !include d1.yaml\n"}
        for level in range(1, depth):
            files[f"d{level}.yaml"] = f"!include d{level + 1}.yaml\n"
        files[f"d{depth}.yaml"] = "bottom:\n  sequence: []\n"
        return files

    def test_an_include_chain_of_eight_is_read(self) -> None:
        result = self.read(self._chain(config_files.MAX_INCLUDE_DEPTH), "script")
        self.assertEqual(list(result.value), ["bottom"])
        self.assert_complete(result)

    def test_an_include_chain_of_nine_is_named_not_read(self) -> None:
        result = self.read(self._chain(config_files.MAX_INCLUDE_DEPTH + 1), "script")
        self.assertNotIn("bottom", result.value or {})
        self.assertIn("unreadable", result.not_read)
        self.assertTrue(result.partial)

    def test_the_file_bound_fails_the_read_closed(self) -> None:
        files = {"configuration.yaml": "script: {}\nscript many: !include_dir_merge_named many\n"}
        for number in range(config_files.MAX_FILES + 1):
            files[f"many/s{number:04d}.yaml"] = f"s{number:04d}:\n  sequence: []\n"
        result = self.read(files, "script")
        self.assertEqual((result.outcome, result.cause), ("source_failed", "search_files"))
        self.assertFalse(result.found)
        self.assertIsNone(result.value)

    def test_a_secret_under_a_labeled_key_is_named_never_resolved(self) -> None:
        mount = self.mount({
            "configuration.yaml": "script: {}\nscript more: !include more.yaml\n",
            "more.yaml": "s:\n  sequence:\n    - action: notify.x\n      data:\n        token: !secret synthetic_token\n",
            "secrets.yaml": f"synthetic_token: {SECRET_VALUE}\n",
        })
        result = mount.read("script", known_secrets=(SECRET_VALUE,))
        self.assertNotIn(SECRET_VALUE, repr(result))
        self.assertNotIn("secrets.yaml", mount.opened)
        self.assertIn("secrets_yaml_not_opened", result.not_read)


# ---------------------------------------------------------------------------
# The helper and scene projections (native_reads/projections.py, unchanged).


class ProjectionsUnchanged(MountCase):
    def reasons(self, files: dict[str, str], path: str) -> set[str]:
        _value, reasons = projections._yaml_outcome_value(self.mount(files).outcome(path))
        return reasons

    def test_a_helper_read_with_a_package_stays_whole(self) -> None:
        self.assertEqual(self.reasons({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      input_boolean:\n        p: {}\n"
            "input_boolean:\n  a: {}\n"
            "input_boolean extra:\n  ignored_by_core: {}\n"
        )}, "input_boolean"), set())

    def test_a_scene_read_with_a_package_stays_whole(self) -> None:
        self.assertEqual(self.reasons({"configuration.yaml": (
            "homeassistant:\n  packages:\n    pkg:\n      scene:\n        - name: p\n"
            "scene:\n  - name: a\n"
        )}, "scene"), set())

    def test_a_scene_read_with_a_labeled_key_stays_whole(self) -> None:
        self.assertEqual(self.reasons({"configuration.yaml": (
            "scene:\n  - name: a\nscene manual:\n  - name: b\n"
        )}, "scene"), set())

    def test_a_read_with_a_labeled_key_of_a_domain_with_no_rule_is_partial(self) -> None:
        self.assertEqual(self.reasons({"configuration.yaml": (
            "synthetic_integration:\n  - name: a\nsynthetic_integration manual:\n  - name: b\n"
        )}, "synthetic_integration"), {"configuration_files_partial"})


# ---------------------------------------------------------------------------
# The dependency index over the real native reader.


TEMPLATE = "  - sensor:\n      - name: {name}\n        state: \"{{{{ states('sensor.{name}_src') }}}}\"\n"
SCRIPT = "  {name}:\n    sequence:\n      - action: light.turn_on\n        target:\n          entity_id: light.{name}\n"


class DependencyIndex(MountCase):
    def collect(
        self, files: dict[str, str], registry: list | None = None, outside: dict[str, str] | None = None,
    ):
        mount = self.mount(files, outside)
        native = config_files.native_yaml_config_reader(purpose="dependency_index", bases=mount.bases)
        paths: list[str] = []

        async def read(path: str):
            paths.append(path)
            return await native.read(path)

        reader = config_files.NativeYamlReader(
            read=read, current=native.current, provenance=native.provenance, purpose=native.purpose,
        )
        sources = asyncio.run(ys.collect_yaml_sources(
            reader, registry or [], registry_complete=True, secret="",
        ))
        return sources, paths

    def test_two_reads_and_no_second_parse_of_packages(self) -> None:
        sources, paths = self.collect({
            "configuration.yaml": (
                "homeassistant:\n  packages: !include_dir_named packages\n"
                "template:\n" + TEMPLATE.format(name="root")
                + "script:\n" + SCRIPT.format(name="root_script")
            ),
            "packages/pkg.yaml": (
                "template:\n" + TEMPLATE.format(name="pkg")
                + "template more:\n" + TEMPLATE.format(name="pkg_more")
                + "script:\n" + SCRIPT.format(name="pkg_script")
                + "script more:\n" + SCRIPT.format(name="pkg_more_script")
            ),
        })
        self.assertEqual(paths, ["template", "script"])
        self.assertEqual(sources.profile["template_sources"], 3)
        self.assertEqual(sorted(sources.script_ids), ["pkg_more_script", "pkg_script", "root_script"])
        sensors = sorted(
            item.target_entity_id for item in sources.findings
            if item.source_type == "template" and item.target_entity_id.startswith("sensor.")
        )
        self.assertEqual(sensors, ["sensor.pkg_more_src", "sensor.pkg_src", "sensor.root_src"])

    def test_rows_are_complete_when_nothing_was_missed(self) -> None:
        sources, _paths = self.collect({
            "configuration.yaml": "template: !include templates.yaml\nscript: !include scripts.yaml\n",
            "templates.yaml": TEMPLATE.format(name="t"),
            "scripts.yaml": SCRIPT.format(name="s").replace("\n  ", "\n")[2:],
        })
        self.assertEqual(sources.template_coverage.completeness, "complete", sources.template_coverage.warnings)
        self.assertEqual(sources.script_coverage.completeness, "complete", sources.script_coverage.warnings)
        self.assertEqual(sources.script_ids, ("s",))
        self.assertFalse(any("Labeled top-level keys" in item for item in sources.script_coverage.warnings))

    def test_a_lone_script_list_is_indexed_and_complete(self) -> None:
        sources, _paths = self.collect({"configuration.yaml": (
            "script:\n  - hello:\n      sequence:\n        - action: light.turn_on\n"
            "          target:\n            entity_id: light.hello_src\n"
        )})
        self.assertEqual(sources.script_ids, ("hello",))
        self.assertEqual(sources.script_coverage.completeness, "complete", sources.script_coverage.warnings)
        self.assertIn("light.hello_src", {item.target_entity_id for item in sources.findings})

    def test_a_lone_script_list_with_a_non_mapping_item_is_partial_and_not_indexed(self) -> None:
        sources, _paths = self.collect({"configuration.yaml": (
            "script:\n  - hello:\n      sequence: []\n  - not_a_mapping\n"
        )})
        self.assertEqual(sources.script_ids, ("hello",))
        self.assertEqual(sources.script_coverage.completeness, "partial")

    def test_a_ui_template_helper_keeps_the_template_row_partial(self) -> None:
        sources, _paths = self.collect(
            {"configuration.yaml": "template:\n" + TEMPLATE.format(name="t")},
            registry=[{"entity_id": "sensor.ui", "unique_id": "u1", "platform": "template",
                       "config_entry_id": "entry1"}],
        )
        self.assertEqual(sources.template_coverage.completeness, "partial")
        self.assertEqual(sources.script_coverage.completeness, "complete")

    def test_an_include_outside_the_mount_keeps_the_row_partial(self) -> None:
        sources, _paths = self.collect({
            "configuration.yaml": "script:\n" + SCRIPT.format(name="s") + "script more: !include ../x.yaml\n",
        }, outside={"x.yaml": f"leak:\n  alias: {OUTSIDE_VALUE}\n  sequence: []\n"})
        self.assertEqual(sources.script_coverage.completeness, "partial")
        self.assertEqual(sources.script_ids, ("s",))
        self.assertNotIn(OUTSIDE_VALUE, repr(sources))

    def test_a_withheld_reference_keeps_only_its_own_row_partial(self) -> None:
        """A withheld !secret may hide a target, so that row cannot be complete."""
        sources, _paths = self.collect({
            "configuration.yaml": (
                "template:\n" + TEMPLATE.format(name="t")
                + "script:\n  s:\n    sequence:\n      - action: light.turn_on\n"
                "        target:\n          entity_id: !secret synthetic_target\n"
            ),
        })
        script = sources.script_coverage
        self.assertEqual(script.completeness, "partial")
        self.assertIn("secret_or_env_references_withheld: 1", script.warnings)
        template = sources.template_coverage
        self.assertEqual(template.completeness, "complete", template.warnings)
        self.assertFalse([item for item in template.warnings if item.startswith("secret_or_env")])
        self.assertEqual(sources.profile["references_withheld"], 1)


# ---------------------------------------------------------------------------
# Package volume (architect ruling 2 on #738). The HAMCP-358 bound of 200
# inline packages went with the second package parse. What bounds a read now:
# the reader's file, byte, node, depth and deadline limits (each fails the
# read closed), its 4,000-node value cap (partial) and the collector's
# per-source caps (partial). The reads, the seal and the extraction all run
# off the event loop.


def packages(count: int) -> dict[str, str]:
    files = {"configuration.yaml": "homeassistant:\n  packages: !include_dir_named packages\n"}
    for index in range(count):
        files[f"packages/p{index}.yaml"] = (
            "template:\n" + TEMPLATE.format(name=f"p{index}")
            + "script:\n" + SCRIPT.format(name=f"p{index}_script")
        )
    return files


def failed_closed(case: unittest.TestCase, sources) -> None:
    case.assertEqual(sources.findings, ())
    case.assertEqual(sources.script_ids, ())
    for row in (sources.template_coverage, sources.script_coverage):
        case.assertEqual(row.completeness, "unavailable", row.warnings)
        case.assertEqual(row.evidence_count, 0)


class PackageVolume(MountCase):
    collect = DependencyIndex.collect

    # HAMCP-783: the steps whose cost grows with the package count (every file
    # open, the read and parse, the seal and both extractors) are proven to run
    # off the event-loop thread, a check that holds on any runner. A wall-clock
    # loop gap measured here failed on a slow CI runner (a worker's garbage
    # collection, holding the GIL, set the gap), so this suite does not time
    # the loop.
    HEAVY_STEPS = (
        (config_files, "read_yaml_path"),
        (config_files, "native_yaml_envelope"),
        (ys, "extract_document_with_obligations"),
        (ys, "extract_service_references"),
    )

    def collect_with_thread_probes(self, files: dict[str, str]):
        """Collect on an event loop; return the sources, the loop thread, each step's threads and the opens."""
        mount = self.mount(files)
        native = config_files.native_yaml_config_reader(purpose="dependency_index", bases=mount.bases)
        threads: dict[str, set[int]] = {name: set() for _module, name in self.HEAVY_STEPS}
        threads["os.open"] = set()
        opened = [0]
        real_open = os.open

        def probe(name, step):
            def run(*args, **kwargs):
                threads[name].add(threading.get_ident())
                return step(*args, **kwargs)
            return run

        def probed_open(path, *args, **kwargs):
            if isinstance(path, (str, bytes, os.PathLike)) and not os.path.relpath(
                    os.fsdecode(path), mount.mount).startswith(".."):
                threads["os.open"].add(threading.get_ident())
                opened[0] += 1
            return real_open(path, *args, **kwargs)

        async def run():
            return threading.get_ident(), await ys.collect_yaml_sources(
                native, [], registry_complete=True, secret="")

        with contextlib.ExitStack() as stack:
            for module, name in self.HEAVY_STEPS:
                stack.enter_context(mock.patch.object(module, name, probe(name, getattr(module, name))))
            stack.enter_context(mock.patch.object(os, "open", probed_open))
            loop_thread, sources = asyncio.run(run())
        return sources, loop_thread, threads, opened[0]

    def assert_off_the_loop(self, loop_thread: int, threads: dict[str, set[int]]) -> None:
        for name, seen in threads.items():
            self.assertTrue(seen, f"{name} never ran")
            self.assertNotIn(loop_thread, seen, f"{name} ran on the event-loop thread")

    def test_250_packages_are_all_indexed_and_both_rows_are_complete(self) -> None:
        sources, paths = self.collect(packages(250))
        self.assertEqual(paths, ["template", "script"])
        self.assertEqual(sources.profile["template_sources"], 250)
        self.assertEqual(len(sources.script_ids), 250)
        self.assertEqual(len(sources.findings), 500)
        self.assertEqual(sources.template_coverage.completeness, "complete", sources.template_coverage.warnings)
        self.assertEqual(sources.script_coverage.completeness, "complete", sources.script_coverage.warnings)

    def test_250_packages_do_not_block_the_event_loop(self) -> None:
        sources, loop_thread, threads, opened = self.collect_with_thread_probes(packages(250))
        self.assertEqual(len(sources.findings), 500)
        self.assertGreaterEqual(opened, 251)
        self.assert_off_the_loop(loop_thread, threads)

    def test_the_largest_readable_package_set_does_not_block_the_event_loop(self) -> None:
        """999 package files plus configuration.yaml: the file bound's last readable size."""
        sources, loop_thread, threads, opened = self.collect_with_thread_probes(packages(999))
        self.assertEqual(sources.profile["template_sources"], 999)
        self.assertGreaterEqual(opened, 1000)
        self.assert_off_the_loop(loop_thread, threads)

    def test_the_seal_and_the_extraction_run_off_the_loop_thread(self) -> None:
        threads: dict[str, set[int]] = {"seal": set(), "extract": set()}
        seal, extract = config_files.native_yaml_envelope, ys.extract_document_with_obligations

        def sealing(*args, **kwargs):
            threads["seal"].add(threading.get_ident())
            return seal(*args, **kwargs)

        def extracting(*args, **kwargs):
            threads["extract"].add(threading.get_ident())
            return extract(*args, **kwargs)

        loop_thread = threading.get_ident()
        with mock.patch.object(config_files, "native_yaml_envelope", sealing), \
                mock.patch.object(ys, "extract_document_with_obligations", extracting):
            sources, _paths = self.collect(packages(3))
        self.assertEqual(len(sources.findings), 6)
        self.assertTrue(threads["seal"] and threads["extract"], threads)
        self.assertNotIn(loop_thread, threads["seal"] | threads["extract"])

    def test_more_than_1000_files_fails_both_rows_closed(self) -> None:
        sources, paths = self.collect(packages(1000))
        self.assertEqual(paths, ["template", "script"])
        failed_closed(self, sources)

    def test_the_byte_bound_fails_both_rows_closed(self) -> None:
        with mock.patch.object(config_files, "MAX_SEARCH_BYTES", 2_000):
            sources, _paths = self.collect(packages(20))
        failed_closed(self, sources)

    def test_the_parse_node_bound_fails_both_rows_closed(self) -> None:
        with mock.patch.object(config_files, "MAX_SEARCH_NODES", 200):
            sources, _paths = self.collect(packages(20))
        failed_closed(self, sources)

    def test_the_reader_deadline_fails_both_rows_closed(self) -> None:
        mount = self.mount(packages(20))
        ticks = iter(range(10_000))

        def clock() -> float:
            return float(next(ticks)) * (config_files.DEADLINE_SECONDS / 5)

        native = config_files.native_yaml_config_reader(purpose="dependency_index", bases=mount.bases, clock=clock)
        sources = asyncio.run(ys.collect_yaml_sources(native, [], registry_complete=True, secret=""))
        failed_closed(self, sources)

    def test_the_value_node_cap_is_partial_never_complete(self) -> None:
        """More inline templates than the reader returns: truncated, so partial."""
        count = yaml_redaction.MAX_NODES // 4
        sources, _paths = self.collect({
            "configuration.yaml": "template:\n" + "".join(TEMPLATE.format(name=f"t{i}") for i in range(count)),
        })
        template = sources.template_coverage
        self.assertEqual(template.completeness, "partial")
        self.assertIn("template_value_truncated: 1", template.warnings)
        self.assertLess(len(sources.findings), count)


if __name__ == "__main__":
    unittest.main()
