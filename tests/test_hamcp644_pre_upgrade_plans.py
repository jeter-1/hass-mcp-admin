"""HAMCP-644: a plan made before the native upgrade is refused by name.

A reload, Home Assistant restart or backup plan persisted by an earlier build
is bound to the ha-mcp provider and carries ha-mcp evidence.  After the
upgrade the fresh provider evidence is the code-owned native contract, so the
old binding cannot match.  The plan must fail closed at preflight with
``exact_contract_mismatch`` (re-plan) and must never dispatch under another
identity.  Receipts of such plans stay parseable; this file pins the refusal,
not a migration.
"""
import asyncio
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3.operational_observability import (  # noqa: E402
    OperationalMetrics,
)
from ha_mcp_engineering.f3.operational_strategies import (  # noqa: E402
    ControlledReloadOperationStrategy,
    FullBackupOperationStrategy,
    HomeAssistantRestartOperationStrategy,
)
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NATIVE_PROVIDER,
    native_provider_evidence,
)

HOME = {"location_name": "Home", "version": "2026.12.0"}
LEGACY_EVIDENCE = {
    "provider": "upstream_operational_lifecycle",
    "server_name": "ha-mcp",
    "server_version": "7.0.0",
    "protocol_version": "2025-06-18",
    "compatibility_entry_id": "legacy-entry",
    "normalized_catalog_fingerprint": "f" * 64,
    "aggregate_fingerprint_model": "legacy-aggregate",
    "runtime_contract_fingerprint_model": "legacy-runtime",
    "argument_constraints": {"legacy": True},
    "tool_contract_fingerprint": "e" * 64,
    "tool_contract_fingerprints": {"ha_reload_core": "d" * 64},
    "lifecycle_addon_response_contract_model": "legacy",
    "lifecycle_addon_response_envelope_variant": "legacy",
}


class Gateway:
    """Fresh native evidence; any dispatch attempt is recorded."""

    def __init__(self, operation):
        self.operation = operation
        self.dispatched = []

    async def planning_evidence(self, *args):
        return {
            "provider": native_provider_evidence(self.operation),
            "baseline": {
                "configuration_validation": {"status": "valid"},
                "home_assistant": dict(HOME),
                "inventory_readable": True,
                "backup_ids": [],
                "operation_state": "idle",
            },
        }

    async def create_full_backup(self, *args, **kwargs):
        self.dispatched.append("backup")

    async def dispatch_reload(self, *args, **kwargs):
        self.dispatched.append("reload")

    async def dispatch_home_assistant_restart(self, *args, **kwargs):
        self.dispatched.append("restart")


def legacy_plan(operation_target="automation"):
    return SimpleNamespace(
        provider_id="upstream_operational_lifecycle",
        provider_evidence=deepcopy(LEGACY_EVIDENCE),
        target=SimpleNamespace(target_id=operation_target),
        baseline={"home_assistant": dict(HOME), "runtime": {}, "backup_ids": []},
    )


def native_plan(operation, target="automation"):
    plan = legacy_plan(target)
    plan.provider_id = NATIVE_PROVIDER
    plan.provider_evidence = native_provider_evidence(operation)
    return plan


class PreUpgradePlansAreRefusedByNameTests(unittest.TestCase):
    CASES = (
        ("create_full_backup", FullBackupOperationStrategy),
        ("controlled_reload", ControlledReloadOperationStrategy),
        ("restart_home_assistant", HomeAssistantRestartOperationStrategy),
    )

    def preflight(self, operation, strategy_class, plan):
        gateway = Gateway(operation)
        strategy = strategy_class(gateway, metrics=OperationalMetrics())
        result = asyncio.run(strategy.preflight_evidence(plan))
        return result, gateway

    def test_pre_upgrade_plan_is_refused_as_exact_contract_mismatch(self):
        for operation, strategy_class in self.CASES:
            with self.subTest(operation=operation):
                (eligible, reason, fields, _fresh), gateway = self.preflight(
                    operation, strategy_class, legacy_plan()
                )
                self.assertFalse(eligible)
                self.assertEqual(reason, "exact_contract_mismatch")
                self.assertEqual(fields, ("provider_contract",))
                self.assertEqual(gateway.dispatched, [])

    def test_native_evidence_under_the_old_provider_name_is_refused(self):
        # HAMCP-899: the provider's name decides as well, not its evidence alone.
        for operation, strategy_class in self.CASES:
            with self.subTest(operation=operation):
                plan = native_plan(operation)
                plan.provider_id = "upstream_operational_lifecycle"
                (eligible, reason, fields, _fresh), gateway = self.preflight(
                    operation, strategy_class, plan
                )
                self.assertEqual(
                    (eligible, reason, fields),
                    (False, "exact_contract_mismatch", ("provider_contract",)),
                )
                self.assertEqual(gateway.dispatched, [])

    def test_the_same_plan_made_natively_passes_that_check(self):
        # Guards the test above against refusing every plan for another reason.
        for operation, strategy_class in self.CASES:
            with self.subTest(operation=operation):
                plan = native_plan(operation)
                (_eligible, reason, _fields, _fresh), _gateway = self.preflight(
                    operation, strategy_class, plan
                )
                self.assertNotEqual(reason, "exact_contract_mismatch")


if __name__ == "__main__":
    unittest.main()
