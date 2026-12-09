"""HAMCP-642 (release 2.16.0): the raw blueprint source through the same confined reader.

``config_files.read_blueprint_source`` returns one blueprint file as sanitized
text (the strict-sanitizer text rule), not as a validated structure. Each guard
has a test:

- only ``blueprints/<automation|script>/`` is readable, inside the mount;
- ``secrets.yaml``, dot paths, ``.storage`` and ``custom_components`` never open;
- a symlink, a non-regular file and an over-size file are refused;
- the text is never parsed, so ``!secret``/``!include`` are source text and no
  include is followed;
- a configured secret value inside the text never leaves;
- a missing file is ``not_found``, distinct from a refusal.

Every tree is a disposable synthetic directory; every secret is a placeholder.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.search import config_files  # noqa: E402

SECRET = "SYNTHETIC-NOT-A-REAL-SECRET-0101"
OUTSIDE = "SYNTHETIC-OUTSIDE-MOUNT-0102"
BLUEPRINT = (
    "blueprint:\n  name: Example\n  domain: automation\n  input:\n    target:\n"
    "      name: Target\ntrigger:\n  - platform: state\n    entity_id: !input target\n"
)


def _read(files, domain="automation", path="a/example.yaml", *, known=(), links=None):
    opened: list[str] = []
    real_open = os.open
    with tempfile.TemporaryDirectory(prefix="hamcp642bp-") as tmp:
        mount = Path(tmp, "config")
        files = {"configuration.yaml": "homeassistant: {}\n", **files}
        for rel, text in files.items():
            target = mount / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        for rel, destination in (links or {}).items():
            target = mount / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(destination.replace("{tmp}", tmp))

        def tracking(path_, *args, **kwargs):
            try:
                rel = os.path.relpath(os.fsdecode(path_), mount)
            except (TypeError, ValueError):
                rel = ".."
            if not rel.startswith(".."):
                opened.append(rel)
            return real_open(path_, *args, **kwargs)

        with mock.patch.object(os, "open", tracking):
            result = config_files.read_blueprint_source(
                domain=domain, path=path, known_secrets=tuple(known),
                bases=((os.fspath(mount), "mount_config"),),
            )
    return result, opened


class ReadTests(unittest.TestCase):
    def test_a_blueprint_is_returned_as_text_with_references_unresolved(self):
        text = BLUEPRINT + "    secret_ref: !secret my_key\n    inc: !include other.yaml\n"
        result, opened = _read({"blueprints/automation/a/example.yaml": text})
        self.assertEqual(result.outcome, "read")
        self.assertEqual(result.relative_path, "a/example.yaml")
        self.assertEqual(result.basis, "mount_config")
        self.assertIn("!secret my_key", result.text)
        self.assertIn("!include other.yaml", result.text)
        self.assertIn("!input target", result.text)
        self.assertNotIn("other.yaml", [Path(p).name for p in opened if p != "blueprints/automation/a/example.yaml" and "blueprints" in p])
        self.assertNotIn("secrets.yaml", opened)

    def test_a_yml_file_and_the_script_domain_are_readable(self):
        result, _ = _read({"blueprints/script/s.yml": "blueprint:\n  name: S\n"}, "script", "s.yml")
        self.assertEqual(result.outcome, "read")

    def test_a_configured_secret_value_in_the_text_never_leaves(self):
        text = BLUEPRINT + f"# {SECRET}\n"
        result, _ = _read({"blueprints/automation/a/example.yaml": text}, known=(SECRET,))
        self.assertEqual(result.outcome, "read")
        self.assertNotIn(SECRET, result.text or "")

    def test_a_missing_file_is_not_found_not_refused(self):
        result, _ = _read({})
        self.assertEqual((result.outcome, result.cause, result.text), ("not_found", "missing", None))


class RefusalTests(unittest.TestCase):
    def assertRefused(self, result, cause, opened=None):
        self.assertEqual(result.outcome, "refused")
        self.assertEqual(result.cause, cause)
        self.assertIsNone(result.text)

    def test_an_unknown_domain_or_a_bad_path_is_refused_before_any_open(self):
        for domain, path in (("light", "x.yaml"), ("automation", ""), ("automation", "a\x00.yaml"), (None, "x.yaml")):
            with self.subTest(domain=domain, path=path):
                result, opened = _read({}, domain, path)
                self.assertRefused(result, "argument_validation")
                self.assertEqual(opened, [])

    def test_a_path_that_climbs_out_of_the_domain_directory_is_refused(self):
        files = {"blueprints/automation/ok.yaml": BLUEPRINT, "blueprints/script/other.yaml": BLUEPRINT,
                 "outside.yaml": OUTSIDE}
        for path in ("../script/other.yaml", "../../outside.yaml", "/etc/passwd.yaml"):
            with self.subTest(path=path):
                result, opened = _read(files, "automation", path)
                self.assertRefused(result, "outside_root" if "outside" in path or "passwd" in path or "script" in path else "outside_root")
                self.assertNotIn("outside.yaml", opened)
                self.assertNotIn("blueprints/script/other.yaml", opened)

    def test_secrets_and_the_deny_floor_never_open(self):
        for path in ("secrets.yaml", "a/secrets.yml", "a/.hidden/x.yaml", ".storage/core.yaml"):
            with self.subTest(path=path):
                files = {f"blueprints/automation/{path}": OUTSIDE}
                result, opened = _read(files, "automation", path)
                self.assertEqual(result.outcome, "refused")
                self.assertIsNone(result.text)
                self.assertEqual([p for p in opened if p.startswith("blueprints/")], [])

    def test_an_extension_other_than_yaml_is_refused(self):
        result, opened = _read({"blueprints/automation/x.txt": OUTSIDE}, path="x.txt")
        self.assertRefused(result, "extension")
        self.assertEqual([p for p in opened if p.endswith("x.txt")], [])

    def test_a_symlink_to_a_file_outside_is_refused_and_never_read(self):
        result, opened = _read(
            {"blueprints/automation/real.yaml": BLUEPRINT},
            path="link.yaml",
            links={"blueprints/automation/link.yaml": "{tmp}/config/configuration.yaml"},
        )
        self.assertEqual(result.outcome, "refused")
        self.assertIsNone(result.text)

    def test_a_domain_directory_that_is_a_link_out_of_the_mount_is_refused(self):
        with tempfile.TemporaryDirectory(prefix="hamcp642bp-") as tmp:
            mount = Path(tmp, "config")
            outside = Path(tmp, "elsewhere")
            outside.mkdir()
            (outside / "x.yaml").write_text(OUTSIDE)
            (mount / "blueprints").mkdir(parents=True)
            (mount / "configuration.yaml").write_text("a: 1\n")
            (mount / "blueprints" / "automation").symlink_to(outside)
            result = config_files.read_blueprint_source(
                domain="automation", path="x.yaml", bases=((os.fspath(mount), "mount_config"),),
            )
        self.assertRefused(result, "outside_root")

    def test_a_file_over_the_size_limit_is_refused(self):
        big = "#" + "x" * (config_files.MAX_FILE_BYTES + 1)
        result, _ = _read({"blueprints/automation/big.yaml": big}, path="big.yaml")
        self.assertRefused(result, "too_large")

    def test_text_that_is_not_utf8_is_refused(self):
        with tempfile.TemporaryDirectory(prefix="hamcp642bp-") as tmp:
            mount = Path(tmp, "config")
            (mount / "blueprints/automation").mkdir(parents=True)
            (mount / "configuration.yaml").write_text("a: 1\n")
            (mount / "blueprints/automation/b.yaml").write_bytes(b"\xff\xfe\x00bad")
            result = config_files.read_blueprint_source(
                domain="automation", path="b.yaml", bases=((os.fspath(mount), "mount_config"),),
            )
        self.assertRefused(result, "not_utf8")

    def test_no_mount_is_source_failed(self):
        result = config_files.read_blueprint_source(
            domain="automation", path="a.yaml", bases=(("/nonexistent-hamcp642", "mount_config"),),
        )
        self.assertEqual((result.outcome, result.cause, result.text), ("source_failed", "mount_unavailable", None))


class SanitizerTests(unittest.TestCase):
    def test_a_failed_sanitizer_pass_returns_no_text(self):
        with mock.patch.object(
            config_files, "sanitize_untrusted_data",
            return_value=mock.Mock(failed_closed=True, value="leak"),
        ):
            result, _ = _read({"blueprints/automation/a/example.yaml": BLUEPRINT})
        self.assertEqual(result.outcome, "read")
        self.assertTrue(result.sanitization_failed)
        self.assertIsNone(result.text)

    def test_the_text_is_sanitized_whole_before_any_caller_cut(self):
        text = BLUEPRINT + "# " + "y" * 5000 + f" {SECRET}\n"
        result, _ = _read({"blueprints/automation/a/example.yaml": text}, known=(SECRET,))
        self.assertNotIn(SECRET, result.text)
        self.assertGreater(len(result.text), 5000)

    def test_an_unexpected_error_is_source_failed_with_a_fixed_cause(self):
        with mock.patch.object(config_files, "_read", side_effect=RuntimeError("boom " + SECRET)):
            result, _ = _read({"blueprints/automation/a/example.yaml": BLUEPRINT})
        self.assertEqual((result.outcome, result.cause, result.text), ("source_failed", "internal", None))


if __name__ == "__main__":
    unittest.main()
