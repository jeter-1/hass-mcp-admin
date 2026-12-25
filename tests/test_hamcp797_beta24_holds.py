"""HAMCP-797 (R3, D137b): locks that shipped beta.24 left behind.

The records under ``tests/fixtures/hamcp797_beta24_holds`` were written only by
v2.4.2-beta.24 (see the provenance file). A reload that ended in manual review
keeps its lock there until an administrator acts. After the update that lock
ends 24 hours after the send, once, with its reason recorded, and nothing is
sent again. An undo keeps its lock however long it waits.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import shutil
import unittest

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_release_audit as releases
from tests import test_hamcp797_unpromoted_hold as unpromoted

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/hamcp797_beta24_holds"
PROVENANCE = ROOT / "tests/fixtures/hamcp797_beta24_holds_provenance.json"
GENERATOR = ROOT / "scripts/generate_hamcp797_beta24_hold_fixture.py"
KINDS = ("reload_hold", "reload_unpromoted", "undo_hold")
HELD = [(unpromoted.KEY, True)]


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
            with self.subTest(kind):
                self.assertEqual(
                    record["files"],
                    {
                        str(path.relative_to(FIXTURES / kind)): _sha256(path)
                        for path in sorted((FIXTURES / kind).rglob("*"))
                        if path.is_file()
                    },
                )
                self.assertEqual("manual_review_required", record["normalized_outcome"])
                self.assertEqual(
                    {kind != "reload_unpromoted"},
                    {row["conflict_hold"] for row in record["locks"]},
                )


class ShippedReloadTests(releases._Releases):
    def reopen(self, kind):
        """The updated add-on opens the store that beta.24 left."""

        self.facts = _records()[kind]
        plans = Path(self.temp.name) / "plans"
        shutil.copytree(FIXTURES / kind / "plans", plans, dirs_exist_ok=True)
        self.move_to(self.facts["last_write_at"])
        self.restart()
        return {"child_id": self.facts["child_id"]}

    def move_to(self, moment, **after):
        moment = datetime.fromisoformat(moment) + timedelta(**after)
        self.clock.advance(seconds=(moment - self.clock()).total_seconds())

    def after_a_day(self, **after):
        self.move_to(self.facts["committed_at"], hours=24, **after)

    async def released_at_24_hours(self, kind):
        declaration = self.reopen(kind)
        await self.runtime.recover_once("startup")
        await self.sweeps(unpromoted.PASSES)
        self.assertEqual(HELD, self.rows())
        self.after_a_day(seconds=-1)
        await self.runtime.recover_once("periodic")
        self.assertEqual(HELD, self.rows())
        self.assertEqual([], self.reasons())
        self.after_a_day(seconds=1)
        await self.runtime.recover_once("periodic")
        self.assertEqual([], self.rows())
        await self.sweeps(2)
        self.assert_finished(declaration, releases.TIMED)
        self.assertEqual(0, self.lifecycle.dispatch_count)
        self.assertEqual("succeeded_verified", (await self.reload_again())["task_state"])

    async def test_a_stored_hold_ends_24_hours_after_the_send(self):
        await self.released_at_24_hours("reload_hold")

    async def test_a_lock_without_a_hold_ends_24_hours_after_the_send(self):
        await self.released_at_24_hours("reload_unpromoted")

    async def test_an_update_long_after_the_24_hours(self):
        """The time counts from the send, not from the update."""

        for kind in ("reload_hold", "reload_unpromoted"):
            with self.subTest(kind):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = self.reopen(kind)
                self.after_a_day(days=30)
                await self.runtime.recover_once("startup")
                await self.sweeps(3)
                self.assert_finished(declaration, releases.TIMED)
                self.assertEqual(0, self.lifecycle.dispatch_count)

    async def test_a_stop_between_the_release_and_its_record(self):
        for point in releases.POINTS[1:]:
            with self.subTest(point):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = self.reopen("reload_hold")
                await self.runtime.recover_once("startup")
                self.after_a_day(seconds=1)
                await self.stopped(point, self.timed)
                before = self.reasons()
                self.assertEqual(before, await self.restart_with_a_refusing_audit())
                await self.sweeps(3)
                self.assert_finished(declaration, releases.TIMED)

    async def test_an_admin_can_release_it_before_the_24_hours(self):
        self.reopen("reload_hold")
        await self.runtime.recover_once("startup")
        self.readback_verifies()
        await self.release(
            self.runtime, self.runtime.children.declaration(self.facts["child_id"])
        )
        self.assertEqual([], self.rows())


class ShippedUndoTests(stranded._StrandedFamilyHarness):
    async def test_an_undo_keeps_its_hold(self):
        facts = _records()["undo_hold"]
        plans = self.root / "plans"
        shutil.copytree(FIXTURES / "undo_hold" / "plans", plans, dirs_exist_ok=True)
        self.clock[0] = datetime.fromisoformat(facts["last_write_at"])
        self._compose()
        await self.runtime.recover_once("startup")
        before = self.runtime.locks.records()
        tokens = self.runtime.children.runtime(facts["child_id"])["selective_hold_tokens"]
        self.assertEqual(1, len(tokens))
        for _ in range(4):
            self.clock[0] += timedelta(hours=25)
            await self.runtime.recover_once("periodic")
        self._compose()
        await self.runtime.recover_once("startup")
        self.assertEqual(before, self.runtime.locks.records())
        stored = self.runtime.children.runtime(facts["child_id"])
        self.assertEqual(tokens, stored["selective_hold_tokens"])
        self.assertIsNone(stored["hold_release_authority"])
        self.assertFalse([call for call in self.gateway.calls if call[0] == "write"])


if __name__ == "__main__":
    unittest.main()
