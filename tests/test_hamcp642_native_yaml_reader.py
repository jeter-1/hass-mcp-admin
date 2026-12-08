"""HAMCP-642 (release 2.16.0): the one native YAML reader, class tests written first.

STATUS: RED. These tests describe the reader the 642 build will add to
``search/config_files.py``; they fail until it exists. The planned entry point
is ``config_files.read_yaml_path`` (see ``_read`` below, the only place that
names it, so a rename touches one function). Nothing here is approved: the
design is the 642 section of ``~/handoffs/hass-mcp-admin-2.16.0-build-dashboard-yaml.md``
and the exact names wait for Josh's named OK on the protected files.

Classes covered, each one failing test per guard:

- secrets are never resolved or returned (``!secret``, ``!env_var``), and
  ``secrets.yaml`` is never opened;
- includes are followed inside the mount, and only inside it;
- packages merge as Core merges them;
- scalars follow YAML 1.1 as Core's loader does;
- an absent path is ``found: false``, not an error;
- the reply never carries raw file text.

Every tree is a disposable synthetic directory; every secret value is an
unmistakable placeholder. No network, no live Home Assistant.
"""

from __future__ import annotations

import builtins
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.search import config_files  # noqa: E402

SECRET_VALUE = "SYNTHETIC-NOT-A-REAL-SECRET-0001"
ENV_VALUE = "SYNTHETIC-ENV-VALUE-0002"
OUTSIDE_VALUE = "SYNTHETIC-OUTSIDE-MOUNT-0003"


def _read(files: dict[str, str], yaml_path: str, *, known_secrets: tuple[str, ...] = ()):
    """Write ``files`` into a fresh mount and read one path with the real reader.

    Returns ``(result, opened)`` where ``opened`` lists every file the process
    opened under the mount (relative paths), so a test can prove what was and
    was not read.
    """

    opened: list[str] = []
    real_open = os.open

    with tempfile.TemporaryDirectory(prefix="hamcp642-") as tmp:
        mount = Path(tmp, "config")
        for rel, text in files.items():
            path = mount / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

        def tracking_open(path, *args, **kwargs):
            try:
                rel = os.path.relpath(os.fsdecode(path), mount)
            except (TypeError, ValueError):
                rel = None
            if rel is not None and not rel.startswith(".."):
                opened.append(rel)
            return real_open(path, *args, **kwargs)

        real_builtin_open = builtins.open

        def tracking_builtin_open(path, *args, **kwargs):
            # A read through open() or io.open() never reaches os.open's patch;
            # record it the same way so "never opened" holds for either route.
            if isinstance(path, (str, bytes, os.PathLike)):
                try:
                    rel = os.path.relpath(os.fsdecode(path), mount)
                except (TypeError, ValueError):
                    rel = None
                if rel is not None and not rel.startswith(".."):
                    opened.append(rel)
            return real_builtin_open(path, *args, **kwargs)

        with mock.patch.object(os, "open", tracking_open), mock.patch.object(
            builtins, "open", tracking_builtin_open
        ), mock.patch.object(io, "open", tracking_builtin_open):
            result = config_files.read_yaml_path(  # planned API (642)
                yaml_path=yaml_path,
                known_secrets=tuple(known_secrets),
                bases=((os.fspath(mount), "mount_config"),),
            )
    return result, opened


class SecretsNeverResolved(unittest.TestCase):
    FILES = {
        "configuration.yaml": "recorder:\n  db_url: !secret db_url\n  token: !env_var SYNTHETIC_TOKEN\n",
        "secrets.yaml": f"db_url: {SECRET_VALUE}\n",
    }

    def test_secret_value_is_not_returned_and_reference_is_named(self) -> None:
        result, _ = _read(self.FILES, "recorder", known_secrets=(SECRET_VALUE,))
        text = repr(result)
        self.assertNotIn(SECRET_VALUE, text)
        self.assertIn("db_url", text, "the reference NAME is returned so the user can see which secret is used")

    def test_secrets_yaml_is_never_opened(self) -> None:
        _, opened = _read(self.FILES, "recorder")
        self.assertNotIn("secrets.yaml", opened)

    def test_env_var_is_not_resolved(self) -> None:
        with mock.patch.dict(os.environ, {"SYNTHETIC_TOKEN": ENV_VALUE}):
            result, _ = _read(self.FILES, "recorder")
        self.assertNotIn(ENV_VALUE, repr(result))

    def test_secret_referenced_from_an_include_is_still_a_reference(self) -> None:
        files = {
            "configuration.yaml": "recorder: !include recorder.yaml\n",
            "recorder.yaml": "db_url: !secret db_url\n",
            "secrets.yaml": f"db_url: {SECRET_VALUE}\n",
        }
        result, opened = _read(files, "recorder", known_secrets=(SECRET_VALUE,))
        self.assertNotIn(SECRET_VALUE, repr(result))
        self.assertNotIn("secrets.yaml", opened)


class IncludesFollowedInsideTheMount(unittest.TestCase):
    def test_include_is_followed_and_listed(self) -> None:
        files = {
            "configuration.yaml": "recorder: !include recorder.yaml\n",
            "recorder.yaml": "purge_keep_days: 10\n",
        }
        result, _ = _read(files, "recorder")
        self.assertIs(result.found, True)
        self.assertEqual(result.value, {"purge_keep_days": 10})
        self.assertIn("recorder.yaml", result.files_read)
        self.assertIs(result.includes_followed, True)

    def test_include_outside_the_mount_is_not_read(self) -> None:
        files = {"configuration.yaml": "recorder: !include ../outside.yaml\n"}
        with tempfile.TemporaryDirectory(prefix="hamcp642-outside-") as outside:
            Path(outside, "outside.yaml").write_text(f"purge_keep_days: {OUTSIDE_VALUE}\n")
            files["configuration.yaml"] = f"recorder: !include {outside}/outside.yaml\n"
            result, opened = _read(files, "recorder")
        self.assertNotIn(OUTSIDE_VALUE, repr(result))
        self.assertIn("outside_mount", result.not_read)
        self.assertEqual([name for name in opened if name.endswith("outside.yaml")], [])

    def test_relative_traversal_is_not_read(self) -> None:
        files = {"configuration.yaml": "recorder: !include ../../etc-synthetic.yaml\n"}
        result, _ = _read(files, "recorder")
        self.assertIn("outside_mount", result.not_read)


class PackagesMergeAsCoreMerges(unittest.TestCase):
    FILES = {
        "configuration.yaml": (
            "homeassistant:\n  packages: !include_dir_named packages\n"
            "recorder:\n  purge_keep_days: 5\n"
        ),
        "packages/db.yaml": "recorder:\n  commit_interval: 30\n",
    }

    def test_package_keys_merge_into_the_domain(self) -> None:
        result, _ = _read(self.FILES, "recorder")
        self.assertEqual(result.value, {"purge_keep_days": 5, "commit_interval": 30})
        self.assertIn("packages/db.yaml", result.files_read)
        self.assertIn("db", result.packages_merged)

    def test_conflicting_package_key_is_reported_not_overwritten_silently(self) -> None:
        files = dict(self.FILES)
        files["packages/db.yaml"] = "recorder:\n  purge_keep_days: 99\n"
        result, _ = _read(files, "recorder")
        # Core refuses a duplicate scalar key across a package and the root;
        # the reader reports that as a limitation instead of picking a winner.
        self.assertEqual(result.value.get("purge_keep_days"), 5)
        self.assertTrue(result.limitations)


class YamlOneOneScalars(unittest.TestCase):
    def test_core_loader_scalar_rules(self) -> None:
        files = {"configuration.yaml": "sample:\n  flag: yes\n  octal: 010\n  text: 'no'\n"}
        result, _ = _read(files, "sample")
        self.assertIs(result.value["flag"], True)
        self.assertEqual(result.value["octal"], 8)
        self.assertEqual(result.value["text"], "no")


class BooleanAndIntegerKeys(unittest.TestCase):
    """YAML 1.1 reads ``on:``/``off:`` as boolean keys; Python has True == 1."""

    FILES = {
        "configuration.yaml": (
            "sample:\n  on: first\n  off: second\n  name: third\n"
            "other:\n  1: one\n  2: two\n"
        )
    }

    def test_boolean_keys_are_addressed_by_the_rendered_spelling(self) -> None:
        result, _ = _read(self.FILES, "sample.True")
        self.assertIs(result.found, True)
        self.assertEqual(result.value, "first")
        result, _ = _read(self.FILES, "sample.False")
        self.assertIs(result.found, True)
        self.assertEqual(result.value, "second")

    def test_one_and_zero_do_not_reach_a_boolean_key(self) -> None:
        for segment in ("1", "0", "01", "00"):
            result, _ = _read(self.FILES, f"sample.{segment}")
            self.assertIs(result.found, False, segment)
            self.assertIsNone(result.value, segment)

    def test_a_real_integer_key_is_still_reached_by_its_number(self) -> None:
        result, _ = _read(self.FILES, "other.1")
        self.assertIs(result.found, True)
        self.assertEqual(result.value, "one")
        result, _ = _read(self.FILES, "other.01")
        self.assertIs(result.found, False)

    def test_a_boolean_key_is_not_reached_by_an_integer_keys_spelling(self) -> None:
        result, _ = _read(self.FILES, "other.True")
        self.assertIs(result.found, False)


class UnreadIncludeUnderConnectionKey(unittest.TestCase):
    def test_an_unread_include_is_not_labeled_a_connection_string(self) -> None:
        files = {
            "configuration.yaml": "recorder:\n  db_url: !include secrets.yaml\n",
            "secrets.yaml": f"db_url: {SECRET_VALUE}\n",
        }
        result, opened = _read(files, "recorder")
        self.assertNotIn("secrets.yaml", opened)
        self.assertIn("secrets_yaml_not_opened", result.not_read)
        self.assertNotIn("connection_string", repr(result.value).lower())
        self.assertNotIn(SECRET_VALUE, repr(result))
        self.assertIsNone(result.value["db_url"])

    def test_a_connection_string_value_is_still_withheld(self) -> None:
        files = {"configuration.yaml": "recorder:\n  db_url: mysql://u:p@h/db\n"}
        result, _ = _read(files, "recorder")
        self.assertNotIn("u:p@", repr(result))


class AbsentAndRaw(unittest.TestCase):
    def test_absent_path_is_not_found_not_an_error(self) -> None:
        result, _ = _read({"configuration.yaml": "recorder:\n  purge_keep_days: 5\n"}, "history")
        self.assertIs(result.found, False)
        self.assertIsNone(result.value)

    def test_reply_never_carries_raw_file_text(self) -> None:
        marker = "synthetic_marker_line_not_a_yaml_key"
        files = {"configuration.yaml": f"# {marker}\nrecorder:\n  purge_keep_days: 5\n"}
        result, _ = _read(files, "recorder")
        self.assertNotIn(marker, repr(result))


if __name__ == "__main__":
    unittest.main()
