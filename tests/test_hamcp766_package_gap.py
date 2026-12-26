"""HAMCP-766: ``definitions_in_packages_not_read`` only for a real cause.

The fixed-path YAML reader merges inline and included packages into each
definition path Core merges them into (``search/config_files.py``
``_CORE_DOMAIN_RULES``). A package read in full therefore leaves the requested
definition envelopes complete, and the gap is emitted only when one of them is
missing or partial. Undetermined packages keep ``packages_not_determined``.
Everything is synthetic; no live Home Assistant.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

import test_hamcp132_configuration_definitions as t132  # noqa: E402
from ha_mcp_engineering.configuration_definitions import contracts as c  # noqa: E402
from ha_mcp_engineering.configuration_definitions.projection import DEFINITION_PATHS  # noqa: E402
from ha_mcp_engineering.configuration_definitions.service import ConfigurationDefinitionsService  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantTimeoutError  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402
from support import ha_mcp_920_yaml as yaml920  # noqa: E402
from support.parent_request import enter_authorized_parent  # noqa: E402

GAP = "definitions_in_packages_not_read"
UNDETERMINED = "packages_not_determined"
PACKAGE = "pkg_synthetic_one"
MERGED = {"limitations": ["package_merge_shape_inferred"]}
CONFLICT = {"completeness": "partial",
            "limitations": [f"package_merge_duplicate_key:{PACKAGE}", "package_merge_shape_inferred"]}
# One integration whose request reads each definition path.
SELECTS = {"template": "template", "sql": "sql", "group": "group", "utility_meter": "utility_meter",
           "sensor": "filter", "binary_sensor": "threshold"}
PACKAGE_VALUE = {PACKAGE: {"sql": [{"name": "Synthetic Package Query", "query": "SELECT 1;", "column": "x"}]}}
ENV_NAME = "SYNTHETIC_PACKAGE_NAME"


class SyntheticEnvelopeTests(t132.Base):
    async def report_for(self, domain, envelope, *, packages=PACKAGE_VALUE):
        values = t132.owner_yaml(packages=packages, kwargs={domain: envelope})
        return await self.run_report(values, integrations=(SELECTS[domain],))

    async def test_each_domain_merged_in_full_has_no_gap(self):
        for domain in DEFINITION_PATHS:
            with self.subTest(domain):
                report = await self.report_for(domain, MERGED)
                self.assertIn(domain, self.env.reader.paths)
                self.assertEqual(report["packages"], "present")
                self.assertNotIn(GAP, report["omissions"])
                self.assertNotIn(UNDETERMINED, report["omissions"])
                self.assert_complete(report)

    async def test_each_domain_with_a_package_conflict_keeps_the_gap(self):
        for domain in DEFINITION_PATHS:
            with self.subTest(domain):
                report = await self.report_for(domain, CONFLICT)
                self.assert_partial(report, GAP, f"source_partial:configuration_yaml:{domain}")
                self.assertNotIn(PACKAGE, json.dumps(report))

    async def test_a_failed_definition_read_keeps_the_gap(self):
        values = t132.owner_yaml(packages=PACKAGE_VALUE)
        values["sql"] = HomeAssistantTimeoutError()
        report = await self.run_report(values, integrations=("sql",))
        self.assert_partial(report, GAP, "source_unavailable:configuration_yaml:sql")

    async def test_all_paths_merged_in_full_by_entity_has_no_gap(self):
        values = t132.owner_yaml(packages=PACKAGE_VALUE, kwargs=dict.fromkeys(DEFINITION_PATHS, MERGED))
        report = await self.run_report(values, entity_ids=t132.OWNER_ENTITIES[:1])
        self.assertEqual(sorted(set(self.env.reader.paths) & set(DEFINITION_PATHS)), sorted(DEFINITION_PATHS))
        self.assert_complete(report)

    async def test_one_partial_path_among_all_keeps_the_gap(self):
        for domain in DEFINITION_PATHS:
            with self.subTest(domain):
                kwargs = {**dict.fromkeys(DEFINITION_PATHS, MERGED), domain: CONFLICT}
                report = await self.run_report(t132.owner_yaml(packages=PACKAGE_VALUE, kwargs=kwargs),
                                               entity_ids=t132.OWNER_ENTITIES[:1])
                self.assert_partial(report, GAP)

    async def test_a_partial_path_the_request_does_not_read_is_not_a_cause(self):
        # A filter request reads only ``sensor``; a conflict under ``sql`` is
        # never read and is not this request's gap.
        values = t132.owner_yaml(packages=PACKAGE_VALUE, kwargs={"sensor": MERGED, "sql": CONFLICT})
        report = await self.run_report(values, integrations=("filter",))
        self.assertNotIn("sql", self.env.reader.paths)
        self.assert_complete(report)

    async def test_a_partial_empty_packages_read_keeps_the_gap(self):
        # agy r2 PR787-R1-01 (2): a partial ``{}`` is present, not absent, and
        # shows no package that was read.
        kwargs = {**dict.fromkeys(DEFINITION_PATHS, MERGED), "homeassistant.packages": {"completeness": "partial"}}
        report = await self.run_report(t132.owner_yaml(packages={}, kwargs=kwargs), entity_ids=("sensor.ghost",))
        self.assertEqual(report["packages"], "present")
        self.assert_partial(report, GAP)
        diagnosis_ = self.entities(report)["sensor.ghost"]["diagnosis"]
        self.assertEqual(diagnosis_["classification"], "undetermined")
        self.assertIn(GAP, diagnosis_["reasons"])

    async def test_a_package_key_that_is_not_a_name_keeps_the_gap(self):
        # agy r2 PR787-R1-01: only a string key names a package the reader
        # merged under it.
        kwargs = dict.fromkeys(DEFINITION_PATHS, MERGED)
        packages = {7: PACKAGE_VALUE[PACKAGE]}
        report = await self.run_report(t132.owner_yaml(packages=packages, kwargs=kwargs), entity_ids=("sensor.ghost",))
        self.assertEqual(report["packages"], "present")
        self.assert_partial(report, GAP)
        self.assertEqual(self.entities(report)["sensor.ghost"]["diagnosis"]["classification"], "undetermined")

    async def test_undetermined_packages_are_unchanged(self):
        for packages in ("!include_dir_named packages", "!include packages.yaml"):
            with self.subTest(packages):
                values = t132.owner_yaml(packages=packages, kwargs=dict.fromkeys(DEFINITION_PATHS, MERGED))
                report = await self.run_report(values, entity_ids=t132.OWNER_ENTITIES[:1])
                self.assertEqual(report["packages"], "unreadable")
                self.assert_partial(report, UNDETERMINED)
                self.assertNotIn(GAP, report["omissions"])

    async def test_an_unreadable_packages_node_is_unchanged(self):
        values = t132.owner_yaml(kwargs=dict.fromkeys(DEFINITION_PATHS, MERGED))
        values["homeassistant.packages"] = HomeAssistantTimeoutError()
        report = await self.run_report(values, entity_ids=t132.OWNER_ENTITIES[:1])
        self.assert_partial(report, UNDETERMINED)

    async def test_a_ghost_entity_is_not_found_only_when_packages_were_read(self):
        merged = t132.owner_yaml(packages=PACKAGE_VALUE, kwargs=dict.fromkeys(DEFINITION_PATHS, MERGED))
        report = await self.run_report(merged, entity_ids=("sensor.ghost",))
        self.assertEqual(self.entities(report)["sensor.ghost"]["diagnosis"]["classification"], "not_found")
        conflict = t132.owner_yaml(packages=PACKAGE_VALUE, kwargs={"sensor": CONFLICT})
        report = await self.run_report(conflict, entity_ids=("sensor.ghost",))
        diagnosis_ = self.entities(report)["sensor.ghost"]["diagnosis"]
        self.assertEqual(diagnosis_["classification"], "undetermined")
        self.assertIn(GAP, diagnosis_["reasons"])


class ReaderMergeContractTests(unittest.TestCase):
    def test_every_definition_path_is_a_merged_core_domain(self):
        # The gap rule trusts each definition envelope to carry its package
        # parts; a path the reader does not merge would hide them.
        self.assertLessEqual(set(DEFINITION_PATHS), set(config_files._CORE_DOMAIN_RULES))


class NativeReaderTests(yaml920.Harness):
    """The real fixed-path reader over a synthetic configuration mount."""

    def setUp(self):
        super().setUp()
        self.parent = enter_authorized_parent(self)

    def mount(self, text, files=None):
        directory = tempfile.TemporaryDirectory(prefix="hamcp766-mount-")
        self.addCleanup(directory.cleanup)
        mount = Path(directory.name, "config")
        mount.mkdir()
        (mount / "configuration.yaml").write_text(text)
        for name, body in (files or {}).items():
            (mount / name).parent.mkdir(parents=True, exist_ok=True)
            (mount / name).write_text(body)
        return config_files.native_yaml_config_reader(purpose=c.READER_PURPOSE, bases=((str(mount), "mount_config"),))

    async def report(self, reader, integrations):
        core, calls, values = t132.SyntheticCore(), [], t132.owner_core()
        service = ConfigurationDefinitionsService(
            t132.SyntheticRest(values, calls), t132.SyntheticWebSocket(values, calls), core,
            yaml_reader_factory=lambda: reader, clock=lambda: t132.NOW)
        telemetry, token = begin_request()
        telemetry.caller_id = "synthetic_authenticated_caller"
        telemetry.core_dispatch_authorizer = lambda: core.available
        try:
            return await service.report((), integrations)
        finally:
            end_request(token)

    PACKAGE_SQL = "sql:\n  - name: Synthetic Package Query\n    query: SELECT 1;\n    column: x\n"

    async def test_inline_and_included_packages_read_in_full_have_no_gap(self):
        cases = {
            "inline": ("homeassistant:\n  packages:\n    pkg_synthetic_one:\n      sql:\n"
                       "        - name: Synthetic Package Query\n          query: SELECT 1;\n"
                       "          column: x\n", {}),
            "include": ("homeassistant:\n  packages:\n    pkg_synthetic_one: !include pkg_one.yaml\n",
                        {"pkg_one.yaml": self.PACKAGE_SQL}),
            "dir_named": ("homeassistant:\n  packages: !include_dir_named package_dir\n",
                          {"package_dir/pkg_synthetic_one.yaml": self.PACKAGE_SQL}),
        }
        for name, (text, files) in cases.items():
            with self.subTest(name):
                report = await self.report(self.mount(text, files), ("sql",))
                self.assertEqual(report["packages"], "present")
                self.assertNotIn(GAP, report["omissions"])
                self.assertEqual(report["omissions"], [])
                names = [d["fields"].get("name") for d in report["definitions"]]
                self.assertIn("Synthetic Package Query", names)

    async def test_a_package_the_reader_could_not_read_keeps_the_gap(self):
        cases = {
            "missing_include": ("homeassistant:\n  packages:\n    pkg_synthetic_one: !include missing.yaml\n", {}),
            "outside_mount": ("homeassistant:\n  packages:\n    pkg_synthetic_one: !include ../outside.yaml\n", {}),
            "missing_domain_include": ("homeassistant:\n  packages:\n    pkg_synthetic_one:\n"
                                       "      sql: !include missing.yaml\n", {}),
            # A scalar set twice is Core's duplicate key; lists would merge.
            "duplicate_key": ("utility_meter:\n  u1:\n    source: sensor.a\nhomeassistant:\n  packages:\n"
                              "    pkg_synthetic_one:\n      utility_meter:\n        u1:\n"
                              "          source: sensor.b\n", {}),
        }
        for name, (text, files) in cases.items():
            with self.subTest(name):
                report = await self.report(self.mount(text, files), ("sql", "utility_meter"))
                self.assertEqual(report["packages"], "present")
                self.assertIn(GAP, report["omissions"])
                self.assertFalse(report["complete"])
                self.assertNotIn(PACKAGE, json.dumps(report))

    # agy PR787-R1-01: Core resolves !secret and !env_var before it merges
    # packages; the reader does not, and leaves every definition path complete.
    # The !env_var key forms (r2) use a name with no credential word, so the
    # reader keeps the key text.
    REFERENCE_NAMES = ("synthetic_pkgs_ref", "SYNTHETIC_PKGS_REF", "synthetic_pkg_ref", "synthetic_pkg_key_ref",
                       ENV_NAME, "synthetic_fallback_pkg")
    ENV_KEY_SQL = (f"!env_var {ENV_NAME}:\n  sql:\n    - name: Synthetic Package Query\n"
                   "      query: SELECT 1;\n      column: x\n")
    REFERENCE_CASES = {
        "secret_container": "homeassistant:\n  packages: !secret synthetic_pkgs_ref\n",
        "env_container": "homeassistant:\n  packages: !env_var SYNTHETIC_PKGS_REF\n",
        "secret_package": "homeassistant:\n  packages:\n    pkg_synthetic_one: !secret synthetic_pkg_ref\n",
        "env_package": "homeassistant:\n  packages:\n    pkg_synthetic_one: !env_var SYNTHETIC_PKGS_REF\n",
        "secret_package_key": ("homeassistant:\n  packages:\n    !secret synthetic_pkg_key_ref:\n"
                               "      sql:\n        - name: Synthetic Package Query\n"
                               "          query: SELECT 1;\n          column: x\n"),
        "included_secret_package": ("homeassistant:\n  packages:\n    pkg_synthetic_one: !include pkg_one.yaml\n",
                                    {"pkg_one.yaml": "!secret synthetic_pkg_ref\n"}),
        "empty_package": "homeassistant:\n  packages:\n    pkg_synthetic_one:\n",
        "env_package_key": (f"homeassistant:\n  packages:\n    !env_var {ENV_NAME}:\n      sql:\n"
                            "        - name: Synthetic Package Query\n          query: SELECT 1;\n"
                            "          column: x\n"),
        "env_package_key_default": (f"homeassistant:\n  packages:\n    !env_var {ENV_NAME} synthetic_fallback_pkg:\n"
                                    "      sql:\n        - name: Synthetic Package Query\n"
                                    "          query: SELECT 1;\n          column: x\n"),
        "included_env_package_key": ("homeassistant:\n  packages: !include pkgs.yaml\n",
                                     {"pkgs.yaml": ENV_KEY_SQL}),
        "merged_dir_env_package_key": ("homeassistant:\n  packages: !include_dir_merge_named package_dir\n",
                                       {"package_dir/synthetic_one.yaml": ENV_KEY_SQL}),
    }

    async def test_a_package_behind_a_reference_keeps_the_gap(self):
        for name, case in self.REFERENCE_CASES.items():
            text, files = case if type(case) is tuple else (case, {})
            with self.subTest(name):
                report = await self.report(self.mount(text, files), ("sql", "utility_meter"))
                self.assertEqual(report["packages"], "present")
                self.assertIn(GAP, report["omissions"])
                self.assertFalse(report["complete"])
                text_ = json.dumps(report)
                for secret_name in (PACKAGE, *self.REFERENCE_NAMES):
                    self.assertNotIn(secret_name, text_)

    async def test_a_reference_in_place_of_the_homeassistant_node_hides_its_packages(self):
        """agy PR826-R2-03: Core resolves the tags there too, so no ``packages`` key
        in the shown node is no proof that there are none."""

        body = "      sql:\n        - name: Synthetic Package Query\n          query: SELECT 1;\n"
        cases = {
            "secret_node": "homeassistant: !secret synthetic_pkgs_ref\n",
            "env_node": f"homeassistant: !env_var {ENV_NAME}\n",
            "secret_key": "homeassistant:\n  name: Home\n  !secret synthetic_pkg_key_ref:\n    pkg_synthetic_one:\n" + body,
            "env_key": f"homeassistant:\n  !env_var {ENV_NAME}:\n    pkg_synthetic_one:\n" + body,
        }
        for name, text in cases.items():
            with self.subTest(name):
                report = await self.report(self.mount(text), ("sql", "utility_meter"))
                self.assertEqual(report["packages"], "unreadable")
                self.assertIn("packages_not_determined", report["omissions"])
                self.assertFalse(report["complete"])
                for hidden in (PACKAGE, *self.REFERENCE_NAMES):
                    self.assertNotIn(hidden, json.dumps(report))

    async def test_a_reference_as_a_homeassistant_value_leaves_packages_absent(self):
        """An ordinary house: only the node or one of its own keys can hold the packages."""

        for text in ("sql: []\n", "homeassistant:\n",
                     "homeassistant:\n  name: !secret synthetic_pkgs_ref\n",
                     f"homeassistant:\n  name: Home\n  latitude: !env_var {ENV_NAME}\n",
                     f"homeassistant:\n  elevation: !env_var {ENV_NAME} 10\n",
                     "homeassistant:\n  allowlist_external_dirs:\n    - !secret synthetic_pkgs_ref\n",
                     "homeassistant:\n  customize:\n    !secret synthetic_pkg_key_ref:\n      icon: mdi:home\n",
                     f"homeassistant:\n  customize:\n    !env_var {ENV_NAME}:\n      icon: mdi:home\n"):
            with self.subTest(text):
                report = await self.report(self.mount(text), ("sql", "utility_meter"))
                self.assertEqual(report["packages"], "absent")
                self.assertNotIn("packages_not_determined", report["omissions"])
                self.assertTrue(report["complete"])
                for hidden in self.REFERENCE_NAMES:
                    self.assertNotIn(hidden, json.dumps(report))

    async def test_a_ghost_entity_behind_a_reference_is_undetermined(self):
        for name in ("secret_container", "env_container", "secret_package", "secret_package_key",
                     "env_package_key", "env_package_key_default", "included_env_package_key",
                     "merged_dir_env_package_key"):
            with self.subTest(name):
                case = self.REFERENCE_CASES[name]
                reader = self.mount(*(case if type(case) is tuple else (case,)))
                core, calls, values = t132.SyntheticCore(), [], t132.owner_core()
                service = ConfigurationDefinitionsService(
                    t132.SyntheticRest(values, calls), t132.SyntheticWebSocket(values, calls), core,
                    yaml_reader_factory=lambda: reader, clock=lambda: t132.NOW)
                telemetry, token = begin_request()
                telemetry.caller_id = "synthetic_authenticated_caller"
                telemetry.core_dispatch_authorizer = lambda: core.available
                try:
                    report = await service.report(("sensor.ghost",), ())
                finally:
                    end_request(token)
                self.assertFalse(report["complete"])
                entity = next(item for item in report["entities"] if item["entity_id"] == "sensor.ghost")
                self.assertEqual(entity["diagnosis"]["classification"], "undetermined")
                self.assertIn(GAP, entity["diagnosis"]["reasons"])
                self.assertNotIn(ENV_NAME, json.dumps(report))

    async def test_a_packages_directory_named_packages_is_read_in_full(self):
        # HAMCP-854: the packages node of this layout is read, as each
        # definition path already merged it.
        text = "homeassistant:\n  packages: !include_dir_named packages\n"
        report = await self.report(self.mount(text, {"packages/pkg_synthetic_one.yaml": self.PACKAGE_SQL}),
                                   ("sql",))
        self.assertEqual(report["packages"], "present")
        self.assertEqual(report["omissions"], [])

    async def test_an_unrelated_secret_inside_a_read_package_is_not_a_cause(self):
        text = ("homeassistant:\n  packages:\n    pkg_synthetic_one:\n      sql:\n"
                "        - name: Synthetic Package Query\n          query: !secret synthetic_query_ref\n"
                "          column: x\n")
        report = await self.report(self.mount(text), ("sql",))
        self.assertEqual(report["packages"], "present")
        self.assertNotIn(GAP, report["omissions"])
        self.assertNotIn("synthetic_query_ref", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
