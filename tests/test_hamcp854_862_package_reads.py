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


class NamedPackagesDirectory(unittest.TestCase):
    """HAMCP-854: the packages node of a directory named ``packages``."""

    def test_both_packages_paths_read_it(self):
        files = {"configuration.yaml": ROOT_WITH_DIR, "packages/one.yaml": "sql: []\n"}
        for yaml_path in ("homeassistant.packages", "homeassistant"):
            with self.subTest(yaml_path):
                result, opened = _read(files, yaml_path)
                self.assertIn("packages/one.yaml", opened)
                self.assertFalse(result.partial, result.limitations)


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


class PackageGap(gap766.yaml920.Harness):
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


if __name__ == "__main__":
    unittest.main()
