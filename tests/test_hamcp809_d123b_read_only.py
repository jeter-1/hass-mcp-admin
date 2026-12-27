"""HAMCP-809 (D123b), after HAMCP-860 A2: only the add-on restart is offered.

While ``ADDON_ACTIONS_BEYOND_RESTART_OFFERED`` is False:

- start, stop, update and set_addon_options are refused at planning, before
  any Supervisor or ha-mcp request, with no plan stored, on the direct and
  the F3 service paths, with or without a native client;
- no add-on outcome record is written, since nothing reaches a write.

A restart is native in the running application; a service that has no native
client still plans it on ha-mcp, as beta.23 did.

Every add-on, slug and value is synthetic.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402

from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    LEGACY_PROVIDER,
    SELF,
    UPSTREAM_SLUG,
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
    def test_no_other_addon_action_is_offered(self):
        self.assertIs(service_module.ADDON_ACTIONS_BEYOND_RESTART_OFFERED, False)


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
            for slug in ("core_vlc", "self", SELF.slug, UPSTREAM_SLUG):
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


class RestartWithoutTheClientTests(_ServiceHarness):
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


if __name__ == "__main__":
    unittest.main()
