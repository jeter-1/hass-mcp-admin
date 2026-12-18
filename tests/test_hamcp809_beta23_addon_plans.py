"""HAMCP-809 (2.19.0 A2): shipped v2.4.2-beta.23 add-on plans load and refuse.

A2 adds five values to the persisted plan ``operation`` vocabulary. The
fixtures under ``tests/fixtures/hamcp809_beta23_addon_plans`` are legacy
``restart_addon`` plans written by the exact v2.4.2-beta.23 code (created,
approved and applied); see the provenance file. Current code must:

- load each one without rewriting it, with its hash and status unchanged;
- apply the approved one once through the legacy ``RESTART_ADDON`` path on
  its stored provider, and verify it;
- never redispatch the applied one;
- refuse a record carrying an operation value it does not know, with no
  dispatch.

The provenance also records that the shipped beta.23 reader refuses each of
the five new values, which is the downgrade behavior. All data is synthetic.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.governance.models import ChangeOperation  # noqa: E402
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanStorageError,
    OPERATIONAL_OPERATIONS,
)
# The module, not the class, so its own tests are not collected here.
from tests import test_2_1a_beta2_operational_lifecycle as lifecycle  # noqa: E402


FIXTURES = ROOT / "tests" / "fixtures" / "hamcp809_beta23_addon_plans"
PROVENANCE = ROOT / "tests" / "fixtures" / "hamcp809_beta23_addon_plans_provenance.json"
GENERATOR = ROOT / "scripts" / "generate_hamcp809_beta23_addon_plan_fixture.py"
PLAN_STORE = "plans/operational-administration-v3"
KINDS = ("created_restart_addon", "approved_restart_addon", "applied_restart_addon")
NEW_OPERATIONS = {
    ChangeOperation.RESTART_SELF_ADDON.value,
    ChangeOperation.START_ADDON.value,
    ChangeOperation.STOP_ADDON.value,
    ChangeOperation.UPDATE_ADDON.value,
    ChangeOperation.SET_ADDON_OPTIONS.value,
}
UNKNOWN_OPERATION = "uninstall_addon"
LEGACY_PROVIDER = "upstream_operational_lifecycle"


def provenance() -> dict:
    return json.loads(PROVENANCE.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FixtureProvenanceTests(unittest.TestCase):
    def test_fixture_bytes_match_the_shipped_writer(self):
        data = provenance()
        self.assertEqual(data["source"]["tag"], "v2.4.2-beta.23")
        self.assertEqual(
            data["source"]["commit"], "45958a3908d351b4dbba192bfdca3002a3c02483"
        )
        self.assertEqual(data["generator_sha256"], _sha256(GENERATOR))
        self.assertEqual(sorted(data["records"]), sorted(KINDS))
        for kind, record in data["records"].items():
            with self.subTest(kind=kind):
                on_disk = {
                    str(path.relative_to(FIXTURES / kind)): _sha256(path)
                    for path in sorted((FIXTURES / kind).rglob("*"))
                    if path.is_file()
                }
                self.assertEqual(on_disk, record["files"])
                self.assertEqual(record["operation"], "restart_addon")

    def test_the_new_values_are_the_only_vocabulary_change(self):
        # The five values the shipped reader was asked about are exactly the
        # operational values current code adds beside restart_addon.
        refused = provenance()["records"]["created_restart_addon"][
            "shipped_reader_new_operations"
        ]
        self.assertEqual(set(refused), NEW_OPERATIONS)
        self.assertTrue(NEW_OPERATIONS <= set(OPERATIONAL_OPERATIONS))
        self.assertNotIn(UNKNOWN_OPERATION, {item.value for item in ChangeOperation})

    def test_the_shipped_reader_refuses_every_new_value(self):
        refused = provenance()["records"]["created_restart_addon"][
            "shipped_reader_new_operations"
        ]
        for operation, outcome in refused.items():
            with self.subTest(operation=operation):
                self.assertEqual(
                    outcome,
                    "refused: ChangePlanStorageError: Governance record is corrupt",
                )


class Beta23AddonPlanTests(unittest.IsolatedAsyncioTestCase):
    """The current harness over verbatim copies of the shipped records."""

    async def asyncSetUp(self):
        harness = lifecycle.GovernedOperationalLifecycleTests()
        await harness.asyncSetUp()
        self.addAsyncCleanup(harness.asyncTearDown)
        self.temp = harness.temp
        self.lifecycle = harness.lifecycle
        self.repository = harness.repository
        self.service = harness.service

    def load(self, kind: str) -> dict:
        record = provenance()["records"][kind]
        shutil.copytree(FIXTURES / kind, Path(self.temp.name), dirs_exist_ok=True)
        return record

    def record_path(self, record: dict) -> Path:
        return Path(self.temp.name) / PLAN_STORE / f"{record['plan_id']}.json"

    async def test_each_shipped_record_loads_unchanged(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                record = self.load(kind)
                path = self.record_path(record)
                before = path.read_bytes()
                plan = self.repository.get(record["plan_id"])
                view = self.service.get_plan(record["plan_id"])
                expected = record["shipped_view"]
                self.assertEqual(plan.operation, ChangeOperation.RESTART_ADDON)
                self.assertEqual(plan.operational.provider, LEGACY_PROVIDER)
                self.assertEqual(view["plan_hash"], record["plan_hash"])
                self.assertEqual(view["status"], expected["status"])
                self.assertEqual(view["operation"], expected["operation"])
                self.assertEqual(
                    view["approval_lifecycle"], expected["approval_lifecycle"]
                )
                self.assertEqual(
                    (plan.operational.dispatch or {}).get("attempt_count", 0),
                    expected["dispatch_attempt_count"],
                )
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(self.lifecycle.dispatch_count, 0)

    async def test_approved_shipped_plan_applies_once_on_the_legacy_path(self):
        record = self.load("approved_restart_addon")
        result = await self.service.apply(record["plan_id"], record["plan_hash"])
        self.assertEqual(result["status"], "applied")
        self.assertEqual(self.lifecycle.dispatch_count, 1)
        self.assertEqual(self.lifecycle.provider_hints, [LEGACY_PROVIDER] * 2)
        persisted = self.repository.get(record["plan_id"])
        self.assertEqual(persisted.operation, ChangeOperation.RESTART_ADDON)
        self.assertEqual(persisted.operational.provider, LEGACY_PROVIDER)
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 1)
        self.assertEqual(persisted.operational.verification.status, "verified")
        await self.service.apply(record["plan_id"], record["plan_hash"])
        self.assertEqual(self.lifecycle.dispatch_count, 1)

    async def test_applied_shipped_plan_never_redispatches(self):
        record = self.load("applied_restart_addon")
        path = self.record_path(record)
        await self.service.apply(record["plan_id"], record["plan_hash"])
        self.assertEqual(self.lifecycle.dispatch_count, 0)
        persisted = self.repository.get(record["plan_id"])
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 1)
        self.assertEqual(persisted.operational.verification.status, "verified")
        self.assertTrue(path.exists())

    async def test_unknown_operation_is_refused_without_dispatch(self):
        record = self.load("created_restart_addon")
        path = self.record_path(record)
        # A disposable copy in this test's own store; the committed bytes are
        # never changed.
        stored = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(
            json.dumps({**stored, "operation": UNKNOWN_OPERATION}), encoding="utf-8"
        )
        with self.assertRaisesRegex(ChangePlanStorageError, "corrupt"):
            self.repository.read_for_inspection(record["plan_id"])
        self.assertTrue(path.exists())
        with self.assertRaisesRegex(ChangePlanStorageError, "corrupt"):
            self.repository.get(record["plan_id"])
        self.assertFalse(path.exists())
        self.assertEqual(self.lifecycle.dispatch_count, 0)

    async def test_the_unchanged_copy_is_the_control(self):
        record = self.load("created_restart_addon")
        self.assertIsNotNone(self.repository.read_for_inspection(record["plan_id"]))
        self.assertTrue(self.record_path(record).exists())

