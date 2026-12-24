"""HAMCP-789 (A03): full records written by shipped beta.24 code settle.

The records under ``tests/fixtures/hamcp789_beta24_full_records`` hold 128
events and were written only by v2.4.2-beta.24 (see the provenance file). Each
test copies one, reopens it as a restarted add-on would, and runs the recovery
pass.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import shutil
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.f3.models import MAX_EXECUTION_EVENTS  # noqa: E402
# The module, not the class, so its own tests are not collected here.
from tests import test_f3_orphan_child_recovery as orphan  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/hamcp789_beta24_full_records"
PROVENANCE = ROOT / "tests/fixtures/hamcp789_beta24_full_records_provenance.json"
GENERATOR = ROOT / "scripts/generate_hamcp789_beta24_full_record_fixture.py"
KINDS = ("post_intent_full", "pre_intent_full")
SWEEPS = 4


def _records() -> dict:
    return json.loads(PROVENANCE.read_text(encoding="utf-8"))["records"]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FixtureProvenanceTests(unittest.TestCase):
    def test_fixture_bytes_match_the_shipped_writer(self):
        data = json.loads(PROVENANCE.read_text(encoding="utf-8"))
        self.assertEqual("v2.4.2-beta.24", data["source"]["tag"])
        self.assertEqual(
            "713e6c03259868ab58eb477728c16462e6c64984", data["source"]["commit"]
        )
        self.assertEqual(data["generator_sha256"], _sha256(GENERATOR))
        self.assertEqual(KINDS, tuple(sorted(data["records"])))
        for kind, record in data["records"].items():
            with self.subTest(kind=kind):
                on_disk = {
                    str(path.relative_to(FIXTURES / kind)): _sha256(path)
                    for path in sorted((FIXTURES / kind).rglob("*"))
                    if path.is_file()
                }
                self.assertEqual(record["files"], on_disk)
                self.assertEqual(MAX_EXECUTION_EVENTS, record["events"])
                self.assertFalse(record["terminal"])
                # The shipped store could not add one more event.
                self.assertEqual("ValueError", record["shipped_next_claim"])


def sent(record):
    """What was sent; a takeover of expired locks renews only owner and generation."""

    intent = dict(record.dispatch_intent)
    intent["lock_tokens"] = [
        (token["key"], token["mode"]) for token in intent["lock_tokens"]
    ]
    return intent


class ShippedFullRecordTests(unittest.IsolatedAsyncioTestCase):
    async def reopen(self, kind: str):
        harness = orphan.OrphanChildRecoveryTests()
        await harness.asyncSetUp()
        self.addCleanup(harness.doCleanups)
        self.addAsyncCleanup(harness.asyncTearDown)
        self.facts = _records()[kind]
        shutil.copytree(
            FIXTURES / kind / "plans", harness.root / "plans", dirs_exist_ok=True
        )
        self.now = datetime.fromisoformat(self.facts["last_write_at"])
        harness.service.now = lambda: self.now
        harness._restart_runtime()
        return harness

    async def sweep(self, harness) -> None:
        for number in range(SWEEPS):
            self.now += timedelta(seconds=125)
            await harness.runtime.recover_once("startup" if not number else "sweep")

    def child(self, harness):
        return harness.runtime.children.get(self.facts["child_id"])

    async def test_current_code_reads_the_records_unchanged(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                harness = await self.reopen(kind)
                record = self.child(harness)
                self.assertEqual(MAX_EXECUTION_EVENTS, len(record.events))
                self.assertEqual(
                    self.facts["dispatch_count"], record.dispatch_count
                )

    async def test_pre_intent_record_settles_without_a_send(self):
        harness = await self.reopen("pre_intent_full")
        await self.sweep(harness)
        record = self.child(harness)
        self.assertTrue(record.terminal)
        self.assertEqual("failed_pre_dispatch", record.normalized_outcome)
        self.assertIsNone(record.dispatch_intent)
        self.assertEqual(0, record.dispatch_count)
        self.assertLessEqual(len(record.events), MAX_EXECUTION_EVENTS)
        self.assertEqual(
            [], [call for call in harness.gateway.calls if call[0] == "write"]
        )

    async def test_post_intent_record_settles_and_keeps_its_intent(self):
        harness = await self.reopen("post_intent_full")
        before = self.child(harness)
        kept = [
            {key: value for key, value in event.items() if key != "sequence"}
            for event in before.events
            if event["event_type"]
            not in ("recovery_claimed", "execution_claim_yielded")
        ]
        await self.sweep(harness)
        record = self.child(harness)
        self.assertTrue(record.terminal)
        self.assertEqual(sent(before), sent(record))
        self.assertEqual(1, record.dispatch_count)
        self.assertLessEqual(len(record.events), MAX_EXECUTION_EVENTS)
        after = [
            {key: value for key, value in event.items() if key != "sequence"}
            for event in record.events
        ]
        for event in kept:
            self.assertIn(event, after)
        self.assertEqual(
            [], [call for call in harness.gateway.calls if call[0] == "write"]
        )

    async def test_post_intent_record_settles_unread(self):
        harness = await self.reopen("post_intent_full")
        before = self.child(harness)
        self.now = datetime.fromisoformat(before.claim_expires_at) + timedelta(
            seconds=1
        )
        record = harness.runtime.children.settle_unread_child(
            self.facts["child_id"],
            expected_claim_generation=before.claim_generation,
            reason_code="terminal_parent_unverified",
            now=self.now,
        )
        self.assertEqual(record.to_dict(), self.child(harness).to_dict())
        self.assertEqual("manual_review_required", record.normalized_outcome)
        self.assertEqual("verification_recorded", record.events[-1]["event_type"])
        self.assertLessEqual(len(record.events), MAX_EXECUTION_EVENTS)
        self.assertEqual(sent(before), sent(record))


if __name__ == "__main__":
    unittest.main()
