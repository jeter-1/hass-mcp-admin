"""HAMCP-854 and HAMCP-862: a package read is complete only when it is.

A part the fixed-path reader does not read is marked, and a packages directory
literally named ``packages`` is read in full. Everything is synthetic; no live
Home Assistant.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from test_hamcp642_native_yaml_reader import _read  # noqa: E402
import test_hamcp482_integrity_scripts_templates as t482  # noqa: E402
import test_hamcp766_package_gap as gap766  # noqa: E402

SECRET_VALUE = "SYNTHETIC-NOT-A-REAL-SECRET-0001"
ROOT_WITH_DIR = "homeassistant:\n  packages: !include_dir_named packages\n"
ROOT_INLINE = "homeassistant:\n  packages:\n    pkg_one: !include packages/pkg_one.yaml\n"


class NamedPackagesDirectory(unittest.TestCase):
    """HAMCP-854: the packages node of a directory named ``packages``."""

    def test_both_packages_paths_read_it(self):
        files = {"configuration.yaml": ROOT_WITH_DIR, "packages/one.yaml": "sql: []\n"}
        for yaml_path in ("homeassistant.packages", "homeassistant"):
            with self.subTest(yaml_path):
                result, opened = _read(files, yaml_path)
                self.assertIn("packages/one.yaml", opened)
                self.assertFalse(result.partial, result.limitations)

    def test_each_file_is_loaded_once(self):
        files = {"configuration.yaml": ROOT_WITH_DIR, "packages/one.yaml": "sql: []\n"}
        for yaml_path in ("homeassistant.packages", "homeassistant", "sql"):
            with self.subTest(yaml_path):
                result, opened = _read(files, yaml_path)
                self.assertEqual(opened.count("packages/one.yaml"), 1, opened)
                # ``opened`` cannot see a second, memoized load.
                self.assertEqual(result.files_read.count("packages/one.yaml"), 1)
                self.assertEqual(result.audit.files_read, 2)

    def test_reading_one_inline_package_does_not_load_the_others(self):
        files = {"configuration.yaml": "homeassistant:\n  packages:\n"
                                       "    pkg_one: !include packages/pkg_one.yaml\n"
                                       "    pkg_two: !include packages/my_secret.yaml\n",
                 "packages/pkg_one.yaml": "sql: []\n",
                 "packages/my_secret.yaml": f"token: {SECRET_VALUE}\n"}
        result, opened = _read(files, "homeassistant.packages.pkg_one")
        self.assertEqual(result.outcome, "read")
        self.assertNotIn("packages/my_secret.yaml", opened)
        self.assertFalse(result.partial, result.limitations)

    def test_more_than_half_the_file_limit_is_still_read(self):
        files = {"configuration.yaml": ROOT_WITH_DIR,
                 **{f"packages/p{index}.yaml": "sql: []\n" for index in range(501)}}
        result, opened = _read(files, "homeassistant.packages")
        self.assertEqual(result.outcome, "read")
        self.assertEqual(len([name for name in opened if name.startswith("packages/")]), 501)

    def test_a_sibling_key_does_not_load_the_packages(self):
        files = {"configuration.yaml": "homeassistant:\n  name: Synthetic Home\n"
                                       "  packages: !include_dir_named packages\n",
                 "packages/my_secret.yaml": f"token: {SECRET_VALUE}\n"}
        result, opened = _read(files, "homeassistant.name")
        self.assertEqual(set(opened), {"configuration.yaml"})
        self.assertFalse(result.partial, result.limitations)


class InlinePackagesFromThePackagesDirectory(unittest.TestCase):
    def test_every_packages_path_reads_the_include(self):
        files = {"configuration.yaml": ROOT_INLINE, "packages/pkg_one.yaml": "sql: []\n"}
        for yaml_path in ("homeassistant.packages", "homeassistant",
                          "homeassistant.packages.pkg_one",
                          "homeassistant.packages.pkg_one.sql", "sql"):
            with self.subTest(yaml_path):
                result, opened = _read(files, yaml_path)
                self.assertIn("packages/pkg_one.yaml", opened)
                self.assertFalse(result.partial, result.limitations)

    def test_an_include_nested_in_an_inline_package(self):
        files = {"configuration.yaml": "homeassistant:\n  packages:\n    pkg_one:\n"
                                       "      sql: [!include packages/item.yaml]\n",
                 "packages/item.yaml": "name: Synthetic\n"}
        for yaml_path in ("homeassistant.packages", "homeassistant", "sql"):
            with self.subTest(yaml_path):
                result, opened = _read(files, yaml_path)
                self.assertIn("packages/item.yaml", opened)
                self.assertFalse(result.partial, result.limitations)

    def test_an_include_in_a_package_domain_file_under_packages(self):
        files = {"configuration.yaml": "homeassistant:\n  packages:\n    pkg_one:\n"
                                       "      sql: !include packages/sql.yaml\n",
                 "packages/sql.yaml": "- name: Synthetic\n"}
        result, opened = _read(files, "sql")
        self.assertIn("packages/sql.yaml", opened)
        self.assertFalse(result.partial, result.limitations)

    def test_other_names_stay_denied(self):
        files = {"blueprints/automation/x.yaml": "first: 1\n",
                 "secrets.yaml": f"token: {SECRET_VALUE}\n",
                 "packages/one.yaml": "first: 1\n"}
        for text, yaml_path, name in (
            ("homeassistant:\n  customize:\n    sub: !include packages/one.yaml\n",
             "homeassistant", "packages/one.yaml"),
            ("homeassistant:\n  customize:\n    sub: !include packages/one.yaml\n",
             "homeassistant.customize.sub", "packages/one.yaml"),
            ("homeassistant:\n  packages:\n    pkg_one: !include blueprints/automation/x.yaml\n",
             "homeassistant.packages", "blueprints/automation/x.yaml"),
            ("homeassistant:\n  packages:\n    pkg_one: !include secrets.yaml\n",
             "homeassistant.packages.pkg_one", "secrets.yaml"),
        ):
            with self.subTest((text, yaml_path)):
                result, opened = _read({**files, "configuration.yaml": text}, yaml_path)
                self.assertNotIn(name, opened)
                self.assertNotIn(SECRET_VALUE, repr(result))


class UnreadPartsOfAPackage(unittest.TestCase):
    """HAMCP-862: a hidden package, key or domain leaves a domain read partial."""

    def test_a_domain_read_is_partial_and_shows_no_name(self):
        head = "homeassistant:\n  packages:\n"
        for label, text in (
            ("packages", "homeassistant:\n  packages: !secret synthetic_all\n"),
            ("packages env", "homeassistant:\n  packages: !env_var SYNTHETIC_ALL\n"),
            ("body", head + "    pkg_one: !secret synthetic_one\n"),
            ("name", head + "    !secret synthetic_key: {sql: []}\n"),
            ("name env", head + "    !env_var SYNTHETIC_KEY: {sql: []}\n"),
            ("domain env", head + "    pkg_one:\n      !env_var SYNTHETIC_DOM: []\n"),
            ("domain secret", head + "    pkg_one:\n      !secret synthetic_dom: []\n"),
            ("domain include", head + "    pkg_one:\n      ? !include dom.yaml\n      : []\n"),
        ):
            for domain in ("sql", "script"):
                with self.subTest((label, domain)):
                    result, _ = _read({"configuration.yaml": text, "dom.yaml": "sql\n"}, domain)
                    self.assertTrue(result.partial, result.limitations)
                    self.assertNotIn("synthetic_", repr(result).lower())

    def test_a_reference_through_a_file_as_a_package_domain(self):
        files = {"configuration.yaml": "homeassistant:\n  packages:\n    pkg_one:\n"
                                       "      sql: !include ref.yaml\n",
                 "ref.yaml": "!secret synthetic_name\n"}
        result, _ = _read(files, "sql")
        self.assertIn("include_not_read:1", result.limitations)

    def test_a_failed_read_claims_no_count(self):
        files = {"configuration.yaml": "homeassistant:\n  packages: !include_dir_merge_named parts\n",
                 "parts/secrets.yaml": "first: 1\n",
                 **{f"parts/z{index}.yaml": f"p{index}: {{}}\n" for index in range(5)}}
        with patch("ha_mcp_engineering.search.config_files.MAX_FILES", 3):
            result, _ = _read(files, "sql")
        self.assertEqual(result.outcome, "source_failed")
        self.assertEqual(tuple(result.limitations), ())


class OnlyThePackagesSegmentIsLifted(unittest.TestCase):
    def test_denied_names_inside_a_packages_directory_stay_denied(self):
        for name in ("secrets.yaml", ".storage/inner.yaml", ".hidden.yaml"):
            with self.subTest(name):
                files = {"configuration.yaml": ROOT_WITH_DIR, "packages/one.yaml": "sql: []\n",
                         f"packages/{name}": f"token: {SECRET_VALUE}\n"}
                for yaml_path in ("homeassistant.packages", "homeassistant"):
                    result, opened = _read(files, yaml_path)
                    self.assertNotIn(f"packages/{name}", opened)
                    self.assertNotIn(SECRET_VALUE, repr(result))
        files = {"configuration.yaml": "homeassistant:\n  packages:\n    one: !include secrets.yaml\n",
                 "secrets.yaml": f"token: {SECRET_VALUE}\n"}
        result, opened = _read(files, "homeassistant.packages")
        self.assertNotIn("secrets.yaml", opened)

    def test_a_packages_directory_from_another_key_stays_denied(self):
        files = {"packages/one.yaml": "first: 1\n"}
        for text, yaml_path in (
            ("sample: !include_dir_named packages\n", "sample"),
            ("homeassistant: !include_dir_named packages\n", "homeassistant"),
            ("homeassistant: !include_dir_named packages\n", "homeassistant.packages"),
            ("homeassistant: !include_dir_named packages\n", "sql"),
            ("sample:\n  packages: !include_dir_named packages\n", "sample"),
            ("sample:\n  packages: !include_dir_named packages\n", "sample.packages"),
            ("homeassistant:\n  customize: !include_dir_named packages\n", "homeassistant"),
            ("homeassistant:\n  customize: !include_dir_named packages\n", "homeassistant.customize"),
        ):
            with self.subTest((text, yaml_path)):
                result, opened = _read({**files, "configuration.yaml": text}, yaml_path)
                self.assertNotIn("packages/one.yaml", opened)
                self.assertTrue(result.partial, result.limitations)


class SkippedMergeDirectoryParts(unittest.TestCase):
    """HAMCP-862: a merge-directory file that adds nothing is named."""

    def check(self, kind, body, name="two.yaml"):
        files = {"configuration.yaml": f"sample: !{kind} parts\n",
                 "parts/one.yaml": "first: 1\n" if kind.endswith("named") else "- first\n",
                 f"parts/{name}": body,
                 "secrets.yaml": f"token: {SECRET_VALUE}\n"}
        result, opened = _read(files, "sample", known_secrets=(SECRET_VALUE,))
        self.assertTrue(result.partial, result.limitations)
        self.assertNotIn(SECRET_VALUE, repr(result))
        return result, opened

    def test_reference_at_the_top_of_a_file(self):
        for kind in ("include_dir_merge_named", "include_dir_merge_list"):
            for tag in ("secret", "env_var"):
                with self.subTest((kind, tag)):
                    self.check(kind, f"!{tag} token\n")

    def test_denied_file_name(self):
        for kind in ("include_dir_merge_named", "include_dir_merge_list"):
            with self.subTest(kind):
                _, opened = self.check(kind, f"token: {SECRET_VALUE}\n", name="secrets.yaml")
                self.assertNotIn("parts/secrets.yaml", opened)


class IncludeAsAPackageKey(unittest.TestCase):
    """HAMCP-862: an include used as a key is not read and shows no path."""

    def test_marked_partial_without_a_path(self):
        files = {"configuration.yaml": "homeassistant:\n  packages:\n    ? !include name.yaml\n    : {sql: []}\n",
                 "name.yaml": "pkg_synthetic_one\n"}
        for yaml_path in ("homeassistant.packages", "homeassistant"):
            with self.subTest(yaml_path):
                result, _ = _read(files, yaml_path)
                self.assertTrue(result.partial, result.limitations)
                self.assertNotIn("IncludeRef", repr(result.value))
                self.assertNotIn("directory=", repr(result.value))

    def test_a_domain_read_past_an_include_keyed_package_is_partial(self):
        files = {"configuration.yaml": "homeassistant:\n  packages:\n    ? !include name.yaml\n    : {sql: []}\n"
                                       "    pkg_synthetic_two: {sql: []}\n",
                 "name.yaml": "pkg_synthetic_one\n"}
        result, _ = _read(files, "sql")
        self.assertTrue(result.partial, result.limitations)


class DomainReferenceInAPackage(unittest.TestCase):
    """A domain that is only a reference, with and without a Core merge rule."""

    def test_the_domain_read_is_partial(self):
        for domain in ("sql", "synthetic_unlisted"):
            with self.subTest(domain):
                text = f"homeassistant:\n  packages:\n    pkg_synthetic_one:\n      {domain}: !secret synthetic_name\n"
                result, _ = _read({"configuration.yaml": text}, domain)
                self.assertTrue(result.partial, result.limitations)
                self.assertIn("include_not_read:1", result.limitations)


class PackageGap(unittest.IsolatedAsyncioTestCase):
    """The 766 gap over the real reader."""

    def setUp(self):
        super().setUp()
        self.parent = gap766.enter_authorized_parent(self)

    mount = gap766.NativeReaderTests.mount
    report = gap766.NativeReaderTests.report

    async def test_a_directory_named_packages_clears_the_gap(self):
        reader = self.mount(ROOT_WITH_DIR, {"packages/one.yaml": gap766.NativeReaderTests.PACKAGE_SQL})
        report = await self.report(reader, ("sql",))
        self.assertEqual(report["packages"], "present")
        self.assertEqual(report["omissions"], [])

    async def test_an_inline_package_from_the_directory_leaves_no_gap(self):
        reader = self.mount(ROOT_INLINE, {"packages/pkg_one.yaml": gap766.NativeReaderTests.PACKAGE_SQL})
        report = await self.report(reader, ("sql",))
        self.assertEqual(report["omissions"], [])

    async def test_a_hidden_domain_key_keeps_the_gap(self):
        for key in ("!env_var SYNTHETIC_DOM", "? !include dom.yaml\n      "):
            with self.subTest(key):
                reader = self.mount(
                    f"homeassistant:\n  packages:\n    pkg_one:\n      {key}: []\n",
                    {"dom.yaml": "sql\n"})
                report = await self.report(reader, ("sql",))
                self.assertIn(gap766.GAP, report["omissions"])
                self.assertFalse(report["complete"])

    async def test_a_hidden_package_past_the_node_cut_keeps_the_gap(self):
        head = "homeassistant:\n  packages:\n" + "".join(
            f"    pkg_synthetic_{index}: {{}}\n" for index in range(4_100))
        for tail in ("    pkg_last: !secret synthetic_body\n", "    pkg_last: !env_var SYNTHETIC\n",
                     "    !secret synthetic_key: {sql: []}\n", "    !env_var SYNTHETIC: {sql: []}\n"):
            with self.subTest(tail):
                report = await self.report(self.mount(head + tail), ("sql",))
                self.assertIn(gap766.GAP, report["omissions"])
                self.assertFalse(report["complete"])

    async def test_a_domain_level_reference_in_a_package_keeps_the_gap(self):
        for tag in ("secret", "env_var"):
            with self.subTest(tag):
                reader = self.mount(
                    "homeassistant:\n  packages:\n    pkg_synthetic_one:\n"
                    f"      sql: !{tag} synthetic_name\n")
                report = await self.report(reader, ("sql",))
                self.assertIn(gap766.GAP, report["omissions"])
                self.assertFalse(report["complete"])

    async def test_a_definition_past_the_node_cut_is_still_reported(self):
        # HAMCP-862: the 4000-node cut bounds the packages listing only; the
        # definition paths are merged from every package.
        text = "homeassistant:\n  packages:\n" + "".join(
            f"    pkg_synthetic_{index}: {{}}\n" for index in range(4_100)
        ) + ("    pkg_synthetic_last:\n      sql:\n        - name: Synthetic Package Query\n"
             "          query: SELECT 1;\n          column: x\n")
        report = await self.report(self.mount(text), ("sql",))
        names = [d["fields"].get("name") for d in report["definitions"]]
        self.assertIn("Synthetic Package Query", names)


class NonDictStateRow(t482.Harness):
    """HAMCP-852: a state row that is not an object does not end the scan."""

    async def test_the_scan_completes_and_keeps_the_other_rows(self):
        original = t482.RecordingRest.request

        async def with_bad_rows(rest, method, path, *args, **kwargs):
            result = await original(rest, method, path, *args, **kwargs)
            if str(path) == "/states":
                return [None, "synthetic", 7, *result]
            return result

        with patch.object(t482.RecordingRest, "request", with_bad_rows):
            await self.setup_home()
        snapshot = self.index.snapshot
        self.assertIsNotNone(snapshot)
        self.assertIn("light.synthetic_kitchen", snapshot.target_metadata)
        # HAMCP-301: the bad rows still hold group expansion.
        evidence = snapshot.expand_snapshot_evidence
        self.assertFalse(evidence.state_inventory_complete)
        self.assertEqual(evidence.state_rejections.unattributable_count, 3)


if __name__ == "__main__":
    unittest.main()
