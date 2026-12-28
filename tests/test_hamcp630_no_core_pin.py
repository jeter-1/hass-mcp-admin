"""HAMCP-630 guard (option A, no new Core pin): operational and control paths
carry no exact Core version and are not excluded from capability-check admission.

Source-level and offline.  Green today; it stays a guard so the native
reload/restart/backup and control providers cannot grow a version pin or an
admission exclusion without a visible, reviewed test change.  The behavioural
admission tests (admits on 2026.12.0 and later via capability checks; refuses
held, revoked, DENY_ONLY and stale registry) depend on the native capability
ids, which are protected-file work, and are added with them.
"""
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta")]

CORE_VERSION_LITERAL = re.compile(r"(?<![\w.])20[0-9]{2}\.[0-9]{1,2}\.[0-9]+(?![\w.])")
OPERATIONAL_SURFACE = (
    "providers/supervisor_addons.py",
    "providers/supervisor_self.py",
    "providers/operational_backup.py",
    "governance/operational_lifecycle.py",
    "governance/operational.py",
)
NATIVE_GLOBS = ("providers/native_*.py", "providers/core_*.py")


def _surface():
    paths = [ENGINE / relative for relative in OPERATIONAL_SURFACE]
    for pattern in NATIVE_GLOBS:
        paths.extend(sorted(ENGINE.glob(pattern)))
    return paths


class NoCorePinOnOperationalSurface(unittest.TestCase):
    def test_surface_files_exist(self):
        for relative in OPERATIONAL_SURFACE:
            self.assertTrue((ENGINE / relative).is_file(), relative)

    def test_no_exact_core_version_literal(self):
        offenders = {
            path.relative_to(ENGINE).as_posix(): CORE_VERSION_LITERAL.findall(
                path.read_text(encoding="utf-8"))
            for path in _surface()
        }
        self.assertEqual({k: v for k, v in offenders.items() if v}, {})

    def test_no_capability_check_admission_exclusions(self):
        from ha_mcp_engineering.ha_core_readmission.registry import (
            CAPABILITY_CHECK_EXCLUSIONS)
        self.assertEqual(CAPABILITY_CHECK_EXCLUSIONS, frozenset())


if __name__ == "__main__":
    unittest.main()
