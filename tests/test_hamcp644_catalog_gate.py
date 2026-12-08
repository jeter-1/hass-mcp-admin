"""HAMCP-644 / E022: an unrelated ha-mcp catalog change cannot block native work.

On beta.10 one unrelated upstream tool changed the catalog fingerprint, the
ha-mcp lifecycle provider's whole-catalog gate refused, and Home Assistant
restart, reload and add-on restart all failed with
``operational_contract_mismatch``.  Reload and Home Assistant restart are now
native and never consult that provider.  The add-on restart stays on ha-mcp
until the 2.17 add-on build and keeps the exact gate; that is disclosed, and
this file pins both halves so neither changes silently.
"""
import asyncio
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    LifecycleGatewayError,
    OperationalLifecycleGateway,
)
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NativeOperationalProvider,
)
from ha_mcp_engineering.providers.operational_lifecycle import (  # noqa: E402
    OperationalLifecycleProviderError,
)

SERVICES = {
    "homeassistant": {"restart": {}, "reload_config_entry": {}},
    "automation": {"reload": {}},
}


class CatalogDriftedProvider:
    """The ha-mcp provider after an unrelated tool changed: every use refuses."""

    def __init__(self):
        self.calls = []

    async def probe(self, operation):
        self.calls.append(operation)
        raise OperationalLifecycleProviderError(
            "operational_contract_mismatch", dispatched=False
        )

    def health_snapshot(self):
        return {"provider": "upstream_operational_lifecycle"}


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def command(self, payload):
        self.sent.append(dict(payload))
        if payload["type"] == "get_services":
            return SERVICES
        if payload["type"] == "get_states":
            return [{"entity_id": "automation.one", "state": "on"}]
        return {}


class FakeRest:
    async def request(self, method, path):
        return {"location_name": "Home", "version": "2026.12.0"}


async def valid_configuration():
    return {"result": "valid", "errors": None}


def gateway(provider):
    ws = FakeWebSocket()
    return (
        OperationalLifecycleGateway(
            provider,
            FakeRest(),
            ws,
            configuration_validator=valid_configuration,
            runtime_snapshot=lambda: {},
            process_instance_id="process-one",
            native=NativeOperationalProvider(ws),
        ),
        ws,
    )


def run(coro):
    return asyncio.run(coro)


class NativeWorkIgnoresTheUpstreamCatalogTests(unittest.TestCase):
    def test_reload_and_restart_plan_while_the_upstream_catalog_has_drifted(self):
        provider = CatalogDriftedProvider()
        lifecycle, _ = gateway(provider)
        for operation, target in (
            ("controlled_reload", "automation"),
            ("restart_home_assistant", "core"),
        ):
            with self.subTest(operation=operation):
                evidence = run(lifecycle.planning_evidence(operation, target))
                self.assertEqual(
                    evidence["provider"]["provider"],
                    "direct_home_assistant_operational",
                )
        self.assertEqual(provider.calls, [])

    def test_native_evidence_carries_no_upstream_catalog_fingerprint(self):
        lifecycle, _ = gateway(CatalogDriftedProvider())
        evidence = run(lifecycle.planning_evidence("controlled_reload", "automation"))
        provider = evidence["provider"]
        self.assertIsNone(provider.get("catalog_fingerprint"))
        self.assertFalse(provider.get("tool_contract_fingerprints"))

    def test_add_on_restart_keeps_the_exact_catalog_gate(self):
        # Disclosed for the release docs: until the 2.17 add-on build, an
        # unrelated ha-mcp tool change blocks restart_addon, as on beta.10.
        provider = CatalogDriftedProvider()
        lifecycle, ws = gateway(provider)
        with self.assertRaises(LifecycleGatewayError) as ctx:
            run(lifecycle.planning_evidence("restart_addon", "local_test_addon"))
        self.assertEqual(ctx.exception.category, "operational_contract_mismatch")
        self.assertFalse(ctx.exception.dispatched)
        self.assertEqual(provider.calls, ["restart_addon"])
        self.assertEqual([p for p in ws.sent if p["type"] == "call_service"], [])


if __name__ == "__main__":
    unittest.main()
