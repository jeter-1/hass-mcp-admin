"""HAMCP-603 PR1: every lane that builds its own Core runtime is pinned or default-path.

Capability-check admission is the default, so a lane that asserts a signing
batch's exact references (a withheld predecessor, dormant capabilities) must run
inside ``signed_reference_regime``; a lane that proves the default path uses
``configure_with_test_authority``. A lane that does neither would see capability
checks admit what it expects withheld and fail only in the Core evidence jobs.
Offline; no Home Assistant, synthetic stand-ins only.
"""
from __future__ import annotations

import importlib
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "scripts", ROOT / "hass_mcp_engineering_beta", ROOT / "tests"):
    if str(path) not in sys.path:
        sys.path.append(str(path))
import core_registry_contract_lane as lane  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import registry as registry_module  # noqa: E402

PINNED_RUNS = (
    "helper_value_contract_acceptance",
    "marketplace_read_contract_acceptance",
    "security_metadata_contract_acceptance",
    "thread_matter_topology_contract_acceptance",
    "thread_matter_topology_a2_acceptance",
    "device_configuration_contract_acceptance",
)
PINNING_TOKENS = ("signed_reference_regime", "signed_reference_lane", "configure_with_test_authority")


class SignedReferenceLaneTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_lane_runs_inside_the_regime_and_leaves_it_after(self):
        seen = {}

        @lane.signed_reference_lane
        async def body(value):
            seen["inside"] = registry_module.CAPABILITY_CHECK_EXCLUSIONS
            return value

        self.assertEqual(await body(7), 7)
        self.assertTrue(seen["inside"], "capability checks are excluded inside the lane")
        self.assertEqual(registry_module.CAPABILITY_CHECK_EXCLUSIONS, frozenset())

    async def test_a_failing_lane_still_leaves_the_regime(self):
        @lane.signed_reference_lane
        async def body():
            raise ValueError("synthetic")

        with self.assertRaises(ValueError):
            await body()
        self.assertEqual(registry_module.CAPABILITY_CHECK_EXCLUSIONS, frozenset())


class PinnedRunTests(unittest.TestCase):
    def test_each_unpinned_group_lane_run_is_pinned(self):
        for name in PINNED_RUNS:
            with self.subTest(module=name):
                run = importlib.import_module(name).run
                self.assertTrue(getattr(run, "signed_reference_lane", False), name)

    def test_every_script_that_builds_a_core_runtime_pins_or_proves_the_default_path(self):
        builders = []
        for path in sorted((ROOT / "scripts").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            if re.search(r"\bCoreRuntime\(\)", text):
                builders.append(path.name)
                with self.subTest(script=path.name):
                    self.assertTrue(any(token in text for token in PINNING_TOKENS), path.name)
        self.assertGreaterEqual(len(builders), 15, builders)


if __name__ == "__main__":
    unittest.main()
