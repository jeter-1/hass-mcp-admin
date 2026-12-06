"""HAMCP-603 PR1: the Alarmo lane re-admits the shared Core runtime after its regime.

The signed-batch lanes pin ``registry.CAPABILITY_CHECK_EXCLUSIONS`` for their
duration (``signed_reference_regime``). That moves the selection token of the
shared Core runtime, so touching the runtime inside the regime retires its
generation. The Alarmo lane takes the shared runtime, so it admits the runtime
again on the default path once its regime ends, and only after a clean run.
Offline; no Home Assistant, synthetic stand-ins only.
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "scripts", ROOT / "hass_mcp_engineering_beta", ROOT / "tests"):
    if str(path) not in sys.path:
        sys.path.append(str(path))
import alarmo_inspection_contract_acceptance as alarmo  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import registry as registry_module  # noqa: E402

ARGS = {"fixture_receipt": Path("synthetic-receipt.json"), "expected_image": "synthetic-image",
        "core_version": "2099.1.0"}


class AlarmoRegimeReadmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_shared_runtime_is_admitted_again_on_the_default_path(self):
        shared = object()
        seen = {}

        async def body(configured, existing_core, **_):
            seen["inside"] = registry_module.CAPABILITY_CHECK_EXCLUSIONS
            return {"result": "PASS"}

        async def gate(runtime):
            seen["gate_runtime"] = runtime
            seen["at_gate"] = registry_module.CAPABILITY_CHECK_EXCLUSIONS

        with patch.object(alarmo, "_run_disposable", side_effect=body), \
                patch("core_registry_contract_lane.reconcile_through_gate", side_effect=gate) as reconcile:
            result = await alarmo.run_disposable(object(), shared, **ARGS)
        self.assertEqual(result, {"result": "PASS"})
        self.assertTrue(seen["inside"], "the lane body runs inside the signed-reference regime")
        self.assertEqual(seen["at_gate"], frozenset(), "the gate runs on the default path")
        self.assertIs(seen["gate_runtime"], shared)
        reconcile.assert_called_once()

    async def test_a_failed_lane_does_not_re_admit_and_keeps_its_diagnostic(self):
        failure = alarmo.ObservationError("observation refused", {"condition": "synthetic"})
        with patch.object(alarmo, "_run_disposable", AsyncMock(side_effect=failure)), \
                patch("core_registry_contract_lane.reconcile_through_gate", new=AsyncMock()) as reconcile:
            with self.assertRaises(alarmo.ObservationError) as caught:
                await alarmo.run_disposable(object(), object(), **ARGS)
        reconcile.assert_not_called()
        self.assertEqual(caught.exception.contract_missing_key, "alarmo_inspection")
        self.assertEqual(caught.exception.contract_diagnostic,
                         {"observation_failure": {"condition": "synthetic"}})
        self.assertEqual(registry_module.CAPABILITY_CHECK_EXCLUSIONS, frozenset())


if __name__ == "__main__":
    unittest.main()
