"""HAMCP-797 [E6]: the compact health answer on a house-size store.

An older version may be installed only after ``get_server_health`` with
``detail="compact"`` says ``drained``. The full answer is over the response
limit on a large house and then returns no data, so the compact answer must
carry the three recovery fields, equal to the full values, inside the limit.
CI runs a store of 90 plans; the Evidence tier also runs one of 450.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests import load_fixture

from ha_mcp_engineering.application import create_application
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime
from ha_mcp_engineering.tools import compatibility

from tests.test_beta_observability import settings

FIELDS = ("downgrade_inventory", "terminal_obligations_pending", "undetermined_lock_count")
RESPONSE_LIMIT = 60_000
# The compact answer does not grow with the store, so far less is enough.
COMPACT_LIMIT = 16 * 1024
ENABLED = os.environ.get("HAMCP738_LOOP_BLOCK_PROBE") == "1"


class _House:
    composition: load_fixture.Composition

    @classmethod
    def setUpClass(cls):
        logging.disable(logging.CRITICAL)
        cls.addClassCleanup(logging.disable, logging.NOTSET)
        cls.template = load_fixture.shared_house_template(cls.composition)
        cls.addClassCleanup(
            load_fixture.release_shared_house_template, cls.composition
        )

    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        create_application(settings(str(root / "audit.jsonl")))
        # The fixture allows one startup sweep. A slow host may need more than
        # its time budget for 450 plans; this test is about the answer's size.
        with patch.object(
            f3_runtime, "RECOVERY_SWEEP_TIME_BUDGET_SECONDS", 3600.0
        ):
            self.house = await self.template.open_copy(root / "house")
        self.addCleanup(self.house.close)
        attached = patch.object(
            compatibility.HEALTH, "governance", self.house.service
        )
        attached.start()
        self.addCleanup(attached.stop)

    async def full(self):
        """The full values, before any response limit is applied."""

        return await compatibility.HEALTH.async_snapshot(
            {"checked": False, "status": "not_checked"}
        )

    async def compact(self):
        raw = await compatibility.get_server_health(check_ha=False, detail="compact")
        answer = json.loads(raw)
        self.assertTrue(answer["success"], answer)
        self.assertTrue(answer["data"]["full_detail_available"])
        return raw, answer["data"]

    async def test_the_answer_is_inside_the_limit(self):
        self.assertEqual(
            self.composition.plans, len(self.house.service.repository.list())
        )
        raw, data = await self.compact()
        self.assertEqual(
            self.composition.plans, data["governance"]["total_plans"]
        )
        self.assertLess(len(raw), RESPONSE_LIMIT)
        self.assertLess(len(raw), COMPACT_LIMIT)

    async def test_it_carries_the_three_fields_with_the_full_values(self):
        full = (await self.full())["governance"]["f3"]
        _raw, data = await self.compact()
        compact = data["governance"]["f3"]
        for name in FIELDS:
            with self.subTest(name):
                self.assertIn(name, full)
                self.assertIn(name, compact)
                expected, found = full[name], compact[name]
                if name == "downgrade_inventory":
                    # Each call checks for itself, so only the time differs.
                    expected, found = dict(expected), dict(found)
                    self.assertTrue(expected.pop("checked_at"))
                    self.assertTrue(found.pop("checked_at"))
                    self.assertIn(found["status"], {"drained", "pending"})
                self.assertEqual(expected, found)

    async def test_the_operational_section_alone_is_whole_and_inside_the_limit(self):
        # HAMCP-893: the read that a cut full answer names.
        name = "operational_administration"
        raw = await compatibility.get_server_health(check_ha=False, detail=name)
        answer = json.loads(raw)
        self.assertTrue(answer["success"], answer)
        self.assertNotIn("response_completeness", answer)
        self.assertLess(len(raw), RESPONSE_LIMIT)
        full = (await self.full())["governance"][name]
        self.assertEqual(set(full), set(answer["data"]["governance"][name]))
        self.assertEqual(
            set(full["operations"]),
            set(answer["data"]["governance"][name]["operations"]),
        )


class SmallHouseTests(_House, unittest.IsolatedAsyncioTestCase):
    composition = load_fixture.CI_HOUSE


@unittest.skipUnless(ENABLED, "Evidence tier only (HAMCP738_LOOP_BLOCK_PROBE=1)")
class FullHouseTests(_House, unittest.IsolatedAsyncioTestCase):
    composition = load_fixture.HOUSE

    async def test_the_store_has_the_size_of_the_house(self):
        self.assertGreaterEqual(self.composition.plans, 450)


def tearDownModule():
    # HAMCP-288 and HAMCP-726: create_application installs the process-wide
    # secret-path redaction and known-secret set; reset both, so this module's
    # synthetic values do not reach another module in the same test process.
    from ha_mcp_engineering import secret_paths, secret_set

    secret_paths.reset()
    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
