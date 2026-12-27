"""HAMCP-642 (release 2.16.0): the native reader seen by its internal consumers.

The recorder settings, the configuration definitions and the dependency index
read one fixed path at a time through a reader object. These tests pin that
object's contract: the closed per-purpose path sets, the gateway-shaped
envelope the consumers already validate, the closed failure codes, the audit
row, and that no secret value is ever resolved on the way.

Synthetic trees only; no network, no live Home Assistant.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.dependency import yaml_sources  # noqa: E402
from ha_mcp_engineering.recorder_settings.contracts import YAML_FAILURE_CODES  # noqa: E402
from ha_mcp_engineering.recorder_settings.projection import gateway_envelope  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402

SECRET_VALUE = "SYNTHETIC-NOT-A-REAL-SECRET-0101"


class _Audit:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def write(self, row: dict) -> None:
        self.rows.append(row)


def _reader(files: dict[str, str], *, purpose: str = "recorder_settings",
            known_secrets: tuple[str, ...] = (), audit=None):
    tmp = tempfile.TemporaryDirectory(prefix="hamcp642-adapter-")
    mount = Path(tmp.name, "config")
    mount.mkdir()
    for rel, text in files.items():
        path = mount / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    reader = config_files.native_yaml_config_reader(
        audit=audit, purpose=purpose, known_secrets=known_secrets,
        bases=((os.fspath(mount), "mount_config"),),
    )
    return reader, tmp


def _read(files: dict[str, str], path: str, **kwargs):
    reader, tmp = _reader(files, **kwargs)
    with tmp:
        return asyncio.run(reader.read(path))


class PurposeContract(unittest.TestCase):
    def test_path_sets_and_events_equal_the_reviewed_ones(self) -> None:
        # The sets the deleted read gateway fixed (HAMCP-652), written out.
        packages = {"homeassistant.packages", "homeassistant"}
        self.assertEqual(config_files.NATIVE_YAML_READER_PURPOSES, {
            "recorder_settings": (packages | {"recorder"}, "recorder_settings_yaml_read"),
            "configuration_definitions": (
                packages | {"template", "sql", "group", "utility_meter", "sensor", "binary_sensor"},
                "configuration_definitions_yaml_read",
            ),
            "dependency_index": (packages | {"template", "script"}, "dependency_index_yaml_read"),
        })

    def test_unknown_or_non_string_purpose_gets_no_reader(self) -> None:
        for purpose in ("search", "", None, 1, ("recorder_settings",)):
            self.assertIsNone(config_files.native_yaml_config_reader(purpose=purpose))

    def test_reader_carries_its_purpose_and_a_provenance(self) -> None:
        reader, tmp = _reader({"configuration.yaml": "recorder: {}\n"}, purpose="dependency_index")
        with tmp:
            self.assertEqual(reader.purpose, "dependency_index")
            self.assertIn("no fallback", reader.provenance)
            self.assertIs(reader.current(), True)

    def test_path_outside_the_purpose_is_refused_before_any_read(self) -> None:
        for purpose, refused in (
            ("recorder_settings", "template"),
            ("dependency_index", "recorder"),
            ("configuration_definitions", "script"),
        ):
            result = _read({"configuration.yaml": f"{refused}: {{}}\n"}, refused, purpose=purpose)
            self.assertIs(result["success"], False)
            self.assertEqual(result["details"]["failure_category"], "argument_validation")

    def test_a_dotted_or_odd_path_never_reaches_the_loader(self) -> None:
        for odd in ("recorder.purge_keep_days", "../recorder", "", "recorder\n"):
            result = _read({"configuration.yaml": "recorder: {}\n"}, odd)
            self.assertIs(result["success"], False, odd)


class EnvelopeShape(unittest.TestCase):
    FILES = {"configuration.yaml": "recorder:\n  purge_keep_days: 7\n"}

    def test_consumer_accepts_the_envelope(self) -> None:
        result = _read(self.FILES, "recorder")
        envelope, failure = gateway_envelope(result, "recorder")
        self.assertIsNone(failure)
        self.assertIs(envelope["found"], True)
        self.assertEqual(envelope["value"], {"purge_keep_days": 7})
        self.assertEqual(envelope["completeness"], "complete")
        self.assertEqual(envelope["limitations"], [])
        self.assertIs(result["metadata"]["fallback_occurred"], False)

    def test_absent_path_is_found_false_and_complete(self) -> None:
        result = _read(self.FILES, "homeassistant")
        envelope, failure = gateway_envelope(result, "homeassistant")
        self.assertIsNone(failure)
        self.assertIs(envelope["found"], False)
        self.assertIsNone(envelope["value"])
        self.assertEqual(envelope["completeness"], "complete")

    def test_envelope_names_the_root_file_and_carries_no_raw_text(self) -> None:
        marker = "synthetic_marker_line_not_a_yaml_key"
        result = _read({"configuration.yaml": f"# {marker}\nrecorder:\n  purge_keep_days: 7\n"}, "recorder")
        self.assertEqual(result["data"]["file"], "configuration.yaml")
        self.assertNotIn(marker, repr(result))

    def test_include_is_followed_not_reported_as_not_followed(self) -> None:
        files = {
            "configuration.yaml": "recorder: !include recorder.yaml\n",
            "recorder.yaml": "purge_keep_days: 3\n",
        }
        envelope, failure = gateway_envelope(_read(files, "recorder"), "recorder")
        self.assertIsNone(failure)
        self.assertEqual(envelope["value"], {"purge_keep_days": 3})
        self.assertFalse([item for item in envelope["limitations"] if item.startswith("include_not")])

    def test_a_package_merge_by_core_rule_is_disclosed_and_whole(self) -> None:
        # HAMCP-749 (E2c): recorder merges by Core's own dict rule, so the
        # note stays but the read is whole. A domain outside the rule table
        # staying partial is tested in tests.test_hamcp642_yaml_config_tool
        # (this purpose admits recorder paths only).
        files = {
            "configuration.yaml": "homeassistant:\n  packages: !include_dir_named packages\nrecorder:\n  purge_keep_days: 5\n",
            "packages/db.yaml": "recorder:\n  commit_interval: 30\n",
        }
        envelope, _ = gateway_envelope(_read(files, "recorder"), "recorder")
        self.assertEqual(envelope["value"], {"purge_keep_days": 5, "commit_interval": 30})
        self.assertIn("package_merge_shape_inferred", envelope["limitations"])
        self.assertEqual(envelope["completeness"], "complete")

    def test_unread_include_is_a_gap_the_dependency_index_counts(self) -> None:
        files = {"configuration.yaml": "template: !include missing.yaml\n"}
        envelope, failure = gateway_envelope(_read(files, "template", purpose="dependency_index"), "template")
        self.assertIsNone(failure)
        self.assertEqual(envelope["completeness"], "partial")
        from collections import Counter
        counter: Counter = Counter()
        yaml_sources._envelope_gaps(envelope, "template", counter)
        self.assertTrue(any(key.endswith("include_not_followed") for key in counter), (envelope, counter))


class SecretsOnTheWay(unittest.TestCase):
    FILES = {
        "configuration.yaml": "recorder:\n  db_url: !secret db_url\n",
        "secrets.yaml": f"db_url: {SECRET_VALUE}\n",
    }

    def test_secret_value_never_in_the_reply_and_secrets_yaml_unopened(self) -> None:
        opened: list[str] = []
        real = os.open

        def tracking(path, *a, **k):
            opened.append(os.fsdecode(path))
            return real(path, *a, **k)

        from unittest import mock
        with mock.patch.object(os, "open", tracking):
            result = _read(self.FILES, "recorder", known_secrets=(SECRET_VALUE,))
        self.assertNotIn(SECRET_VALUE, repr(result))
        self.assertFalse([name for name in opened if name.endswith("secrets.yaml")])
        self.assertIn("db_url", repr(result))


class FailureCodes(unittest.TestCase):
    def _code(self, files: dict[str, str], path: str = "recorder") -> str:
        result = _read(files, path)
        self.assertIs(result["success"], False)
        self.assertIn(result["error_code"], YAML_FAILURE_CODES)
        return result["error_code"]

    def test_missing_root_file(self) -> None:
        self.assertEqual(self._code({}), "yaml_file_not_found")

    def test_unparseable_root_file(self) -> None:
        self.assertEqual(self._code({"configuration.yaml": "recorder: [unclosed\n"}), "yaml_parse_error")

    def test_root_that_is_not_a_mapping(self) -> None:
        self.assertEqual(self._code({"configuration.yaml": "- a\n- b\n"}), "yaml_read_failed")

    def test_failure_carries_no_text_from_the_file(self) -> None:
        marker = "synthetic_marker_in_a_broken_file"
        result = _read({"configuration.yaml": f"{marker}: [unclosed\n"}, "recorder")
        self.assertNotIn(marker, repr(result))

    def test_budget_failure_is_a_failure_not_an_absent_path(self) -> None:
        from unittest import mock
        with mock.patch.object(config_files, "MAX_FILE_BYTES", 8):
            result = _read({"configuration.yaml": "recorder:\n  purge_keep_days: 5\n"}, "recorder")
        self.assertIs(result["success"], False)

    def test_failed_sanitization_is_a_failure(self) -> None:
        from unittest import mock
        real = config_files.read_yaml_path

        def failing(**kwargs):
            out = real(**kwargs)
            import dataclasses
            return dataclasses.replace(out, sanitization_failed=True)

        with mock.patch.object(config_files, "read_yaml_path", failing):
            result = _read({"configuration.yaml": "recorder: {}\n"}, "recorder")
        self.assertIs(result["success"], False)
        self.assertEqual(result["error_code"], "yaml_read_failed")


class AuditRow(unittest.TestCase):
    def test_row_names_the_event_path_and_no_value(self) -> None:
        audit = _Audit()
        _read({"configuration.yaml": f"recorder:\n  db_url: !secret db_url\n  marker: {SECRET_VALUE}\n"},
              "recorder", audit=audit, known_secrets=(SECRET_VALUE,))
        self.assertEqual(len(audit.rows), 1)
        row = audit.rows[0]
        self.assertEqual(row["event"], "recorder_settings_yaml_read")
        self.assertEqual(row["yaml_path"], "recorder")
        self.assertEqual(row["result_status"], "success")
        self.assertIs(row["fallback_occurred"], False)
        self.assertNotIn(SECRET_VALUE, repr(row))

    def test_refused_path_writes_no_read_row_value(self) -> None:
        audit = _Audit()
        _read({"configuration.yaml": "template: {}\n"}, "template", audit=audit)
        for row in audit.rows:
            self.assertEqual(row["result_status"], "failed_or_cancelled")


if __name__ == "__main__":
    unittest.main()
