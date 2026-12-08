"""HAMCP-648: the reference Core version beside the running Core version.

``get_recorder_settings`` and ``get_configuration_definitions`` read against a
pinned reference Core (``CORE_PIN``). Neither says which Core is running, so a
reader cannot tell whether a pin-inferred default was checked against this
installation. Additive ``core_version`` block: ``reference``, ``running`` and
``reference_matches_running``. Recorder defaults taken from the pin carry
``inferred_from_reference`` true. The pin itself does not change (no re-pin).
LOCAL ONLY until the sheet: it will also touch two existing exact-dict
assertions (test_hamcp132_recorder_settings ``assert_default``). Synthetic
fixtures only.
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering.request_context import end_request  # noqa: E402
from ha_mcp_engineering.recorder_settings import contracts as recorder_c  # noqa: E402
import test_hamcp132_configuration_definitions as definitions  # noqa: E402
import test_hamcp132_recorder_settings as recorder  # noqa: E402

REFERENCE = "2026.11.3"


class RecorderCoreVersionTests(unittest.IsolatedAsyncioTestCase):
    async def report(self, running):
        service, _reader, _client, core, _telemetry, token = recorder.setup()
        self.addCleanup(end_request, token)
        core.current_observation.version = running
        return await service.report(())

    async def test_a_different_running_core_is_stated_beside_the_reference(self):
        report = await self.report("2026.12.0")
        self.assertEqual(report.get("core_version"),
                         {"reference": REFERENCE, "running": "2026.12.0",
                          "reference_matches_running": False})
        self.assertEqual(report["core_pin"], REFERENCE)  # unchanged

    async def test_an_unknown_running_core_is_null_not_a_match(self):
        # R4: a missing running version must not read as a match.
        for running in (None, ""):
            with self.subTest(running=running):
                report = await self.report(running)
                self.assertEqual(report.get("core_version"),
                                 {"reference": REFERENCE, "running": None,
                                  "reference_matches_running": None})

    async def test_the_same_running_core_matches(self):
        report = await self.report(REFERENCE)
        self.assertEqual(report.get("core_version"),
                         {"reference": REFERENCE, "running": REFERENCE,
                          "reference_matches_running": True})

    async def test_pin_inferred_defaults_are_marked_and_configured_values_are_not(self):
        report = await self.report("2026.12.0")
        inferred = [key for key, entry in report["settings"].items()
                    if isinstance(entry, dict) and entry.get("origin") == "core_default"]
        self.assertTrue(inferred, "the fixture returned no core default")
        for key in inferred:
            with self.subTest(setting=key):
                self.assertIs(report["settings"][key].get("inferred_from_reference"), True)
        for key, entry in report["settings"].items():
            if isinstance(entry, dict) and entry.get("origin") == "configured":
                with self.subTest(configured=key):
                    self.assertNotIn("inferred_from_reference", entry)

    async def test_the_scalar_defaults_are_unchanged(self):
        # Guard: no re-pin, so every default value stays as the pin gives it.
        report = await self.report("2026.12.0")
        for key, (_validator, default) in recorder_c.SCALAR_SETTINGS.items():
            entry = report["settings"][key]
            if entry.get("origin") == "core_default":
                self.assertEqual(entry["value"], default, key)


class DefinitionsCoreVersionTests(unittest.IsolatedAsyncioTestCase):
    async def report(self, running):
        env = definitions.setup()
        self.addCleanup(end_request, env.token)
        env.core.current_observation.version = running
        return await env.service.report(("sensor.database_size",), ())

    async def test_a_different_running_core_is_stated_beside_the_reference(self):
        report = await self.report("2026.12.0")
        self.assertEqual(report.get("core_version"),
                         {"reference": definitions.s.CORE_PIN.split("@")[0], "running": "2026.12.0",
                          "reference_matches_running": False})

    async def test_an_unknown_running_core_is_null_not_a_match(self):
        reference = definitions.s.CORE_PIN.split("@")[0]
        for running in (None, ""):
            with self.subTest(running=running):
                report = await self.report(running)
                self.assertEqual(report.get("core_version"),
                                 {"reference": reference, "running": None,
                                  "reference_matches_running": None})

    async def test_the_same_running_core_matches(self):
        reference = definitions.s.CORE_PIN.split("@")[0]
        report = await self.report(reference)
        self.assertEqual(report.get("core_version"),
                         {"reference": reference, "running": reference,
                          "reference_matches_running": True})

    async def test_the_pin_is_unchanged(self):
        report = await self.report("2026.12.0")
        self.assertEqual(report["core_pin"], definitions.s.CORE_PIN)


if __name__ == "__main__":
    unittest.main()
