"""HAMCP-809 (D123b): the add-on read side is served, the writes are not.

While ``NATIVE_ADDON_WRITES_OFFERED`` is False:

- start, stop, update and set_addon_options are refused at planning, before
  any Supervisor or ha-mcp request, with no plan stored, on the direct and
  the F3 service paths, with or without a native client;
- no add-on outcome record is written, since nothing reaches a write;
- the runtime wires no native Supervisor client, so every add-on restart,
  ``self`` included, plans on the beta.23 ha-mcp provider and no native
  restart, self-restart or write route is reachable.

Every add-on, slug and value is synthetic.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import secret_paths, secret_set  # noqa: E402
from ha_mcp_engineering.application import create_application  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime  # noqa: E402
from ha_mcp_engineering.governance import GOVERNANCE  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.runtime import CORE_READMISSION  # noqa: E402

from tests.support.process_isolation import restore_after_class  # noqa: E402
from tests.test_beta_observability import preserve_create_application_state  # noqa: E402
from tests.test_ha_core_capability_auto_readmission import (  # noqa: E402
    _evidence as core_capability_evidence,
    _snapshot as core_snapshot,
)
from tests.test_hamcp809_793_r1_fixes import app_settings  # noqa: E402
from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    LEGACY_PROVIDER,
    SELF,
    gateway,
    info,
    self_record,
)
from tests.test_hamcp809_addon_restart_service import (  # noqa: E402
    _ServiceHarness,
    _with_f3,
)

ACK = {
    "installed_version": "1.0.0",
    "latest_version": "1.1.0",
    "version_relation": "newer",
}
# Each write with the inputs it would need if it were offered.
WRITES = {
    "start": {},
    "stop": {},
    "update": {"acknowledge_version_relation": ACK},
    "set_addon_options": {"changes": [{"path": ["log_level"], "value": "debug"}]},
}


class OffSwitchTests(unittest.TestCase):
    def test_native_addon_writes_are_not_offered(self):
        self.assertIs(service_module.NATIVE_ADDON_WRITES_OFFERED, False)


class WriteRefusalTests(_ServiceHarness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.supervisor.addons["core_vlc"] = info("core_vlc", state="stopped")
        self.supervisor.addons["core_vlc"]["version_latest"] = "1.1.0"
        self.supervisor.addons["core_vlc"]["update_available"] = True
        self.supervisor.self_record = self_record()
        self.recorded = mock.patch.object(
            f3_runtime.AddonOutcomeStore, "record", autospec=True
        )
        self.record = self.recorded.start()

    async def asyncTearDown(self):
        self.recorded.stop()
        await super().asyncTearDown()

    async def assertEveryWriteRefused(self, service):
        for action, inputs in WRITES.items():
            for slug in ("core_vlc", "self", SELF.slug):
                with self.subTest(action=action, slug=slug):
                    with self.assertRaises(GovernanceError) as raised:
                        await service.create_addon_restart_plan(
                            addon_slug=slug, action=action, **inputs
                        )
                    self.assertEqual(
                        raised.exception.code, ErrorCode.OPERATIONAL_VALIDATION_FAILED
                    )
                    self.assertEqual(
                        raised.exception.details.get("failure_stage"), "planning"
                    )
        self.assertEqual(self.supervisor.requests, [])
        self.assertEqual(self.legacy.calls, [])
        self.assertEqual(self.repository.list(), [])
        self.record.assert_not_called()
        self.assertEqual(
            list(Path(self.temp.name).rglob("addon_outcome")), [],
            "no add-on outcome store is created",
        )

    async def test_writes_are_refused_with_a_native_client(self):
        await self.assertEveryWriteRefused(
            await self.started(gateway(self.supervisor, legacy=self.legacy))
        )

    async def test_writes_are_refused_without_a_native_client(self):
        await self.assertEveryWriteRefused(
            await self.started(gateway(None, legacy=self.legacy))
        )

    async def test_writes_are_refused_on_the_f3_path(self):
        for client in (self.supervisor, None):
            with self.subTest(native=client is not None):
                lifecycle = gateway(client, legacy=self.legacy)
                service = _with_f3(self, self.service(lifecycle), lifecycle)
                await service.f3_runtime.recover_once("startup")
                await self.assertEveryWriteRefused(service)


class RestartStaysLegacyTests(_ServiceHarness):
    """Without the native client, every restart plans on ha-mcp."""

    async def test_an_addon_restart_plans_on_the_legacy_provider(self):
        service = await self.started(gateway(None, legacy=self.legacy))
        created = await service.create_addon_restart_plan(addon_slug="core_vlc")
        persisted = self.repository.get(created["plan"]["plan_id"])
        self.assertEqual(persisted.operation.value, "restart_addon")
        self.assertEqual(persisted.operational.provider, LEGACY_PROVIDER)
        self.assertEqual(self.supervisor.requests, [])

    async def test_self_is_never_the_native_self_restart(self):
        self.supervisor.self_record = self_record()
        service = await self.started(gateway(None, legacy=self.legacy))
        # ``self`` is an ordinary legacy restart_addon target, as in beta.23.
        created = await service.create_addon_restart_plan(addon_slug="self")
        persisted = self.repository.get(created["plan"]["plan_id"])
        self.assertEqual(persisted.operation.value, "restart_addon")
        self.assertEqual(persisted.operational.provider, LEGACY_PROVIDER)
        self.assertEqual(persisted.target_id, "self")
        # The bound own slug keeps the legacy path's own-identity refusal.
        with self.assertRaises(GovernanceError) as raised:
            await service.create_addon_restart_plan(addon_slug=SELF.slug)
        self.assertEqual(raised.exception.code, ErrorCode.SELF_ADDON_IDENTITY_UNAVAILABLE)
        self.assertEqual(self.supervisor.requests, [])
        self.assertEqual(
            [plan.operation.value for plan in self.repository.list()], ["restart_addon"]
        )


class RuntimeWiringTests(unittest.TestCase):
    """The application wires no native Supervisor add-on client."""

    @classmethod
    def setUpClass(cls):
        restore_after_class(cls)
        preserve_create_application_state(cls)

        class SyntheticCoreSource:
            async def capture_core_snapshot(self):
                return core_snapshot("2026.8.1", evidence=core_capability_evidence())

        cls.tempdir = tempfile.TemporaryDirectory()
        create_application(
            app_settings(str(Path(cls.tempdir.name) / "audit.jsonl")),
            core_snapshot_source=SyntheticCoreSource(),
        )
        asyncio.run(CORE_READMISSION.reconcile_once("startup"))

    @classmethod
    def tearDownClass(cls):
        cls.tempdir.cleanup()

    def test_the_lifecycle_gateway_has_no_native_addon_client(self):
        lifecycle = GOVERNANCE.require().lifecycle_gateway
        self.assertIsNotNone(lifecycle)
        self.assertIsNone(lifecycle.addons)

    def test_no_native_self_restart_target_is_resolved(self):
        lifecycle = GOVERNANCE.require().lifecycle_gateway
        for target in ("self", "SELF", SELF.slug, "core_vlc"):
            with self.subTest(target=target):
                self.assertIsNone(
                    asyncio.run(lifecycle.self_addon_restart_target(target))
                )


def tearDownModule():
    # HAMCP-288 and HAMCP-726: create_application installs the process-wide
    # secret-path redaction and known-secret set; reset both.
    secret_paths.reset()
    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
