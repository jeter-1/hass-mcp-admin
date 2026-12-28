"""HAMCP-882: a change that runs while the add-on is updated goes on.

The stores under ``tests/fixtures/hamcp882_beta25_running_change`` were written
only by v2.4.2-beta.25 (see the provenance file). A change of three steps was
stopped before one of them, beta.25 started again, sent that step, and could
not read its result yet. Then the add-on is updated.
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

from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
# The module, not the class, so its own tests are not collected here.
from tests import test_hamcp911_interrupted_step as interrupted  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/hamcp882_beta25_running_change"
PROVENANCE = ROOT / "tests/fixtures/hamcp882_beta25_running_change_provenance.json"
GENERATOR = ROOT / "scripts/generate_hamcp882_beta25_running_change_fixture.py"
SENT = {"before_step_1": 1, "before_step_2": 2}
MINUTE = timedelta(minutes=1)


def _provenance() -> dict:
    return json.loads(PROVENANCE.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FixtureProvenanceTests(unittest.TestCase):
    def test_fixture_bytes_match_the_shipped_writer(self):
        data = _provenance()
        self.assertEqual("v2.4.2-beta.25", data["source"]["tag"])
        self.assertEqual(
            "5cbc80f9f23b69f0ef5c030bad16e6878cf4088c", data["source"]["commit"]
        )
        self.assertEqual(data["generator_sha256"], _sha256(GENERATOR))
        self.assertEqual(sorted(SENT), sorted(data["records"]))
        for kind, record in data["records"].items():
            with self.subTest(kind=kind):
                on_disk = {
                    str(path.relative_to(FIXTURES / kind)): _sha256(path)
                    for path in sorted((FIXTURES / kind).rglob("*"))
                    if path.is_file()
                }
                self.assertEqual(record["files"], on_disk)
                self.assertEqual(SENT[kind], record["sent_steps"])
                self.assertEqual("verification_required", record["plan_status"])
                self.assertEqual("observing", record["plan_outcome"])
                self.assertEqual("observing", record["sent_step_outcome"])
                self.assertEqual([False] * 3, record["step_has_text"])


class RunningChangeTests(interrupted._Interrupted):
    async def updated(self, kind):
        """The files of beta.25, in a house where its steps were sent."""

        await self.fresh()
        facts = _provenance()["records"][kind]
        # The same steps go out here, so that the made-up house has them.
        same = self.created = await self.create_hvac_plan()
        await self.killed(same, after="send", step=SENT[kind] - 1)
        for path in list(self.root.iterdir()):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        shutil.copytree(FIXTURES / kind / "plans", self.root / "plans")
        shutil.copyfile(FIXTURES / kind / "audit.jsonl", self.audit_path)
        self.created = {"plan_id": facts["plan_id"], "plan_hash": facts["plan_hash"]}
        self.clock[0] = datetime.fromisoformat(facts["last_write_at"]) + MINUTE
        self.start_again()
        plan = self.plan(self.created)
        self.assertEqual(facts["plan_failure_information"], plan.failure_information)
        self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, plan.status)
        self.assertEqual(SENT[kind], len(self.sent()))
        return self.created

    async def test_the_remaining_steps_go_out_once(self):
        for kind in SENT:
            for order in interrupted.ORDERS:
                with self.subTest(kind=kind, order=order):
                    created = await self.updated(kind)
                    await self.passes(order, MINUTE, MINUTE)
                    self.assertEqual(3, len(self.sent()))
                    self.assertEqual(3, len(set(self.sent())))
                    self.assert_never_sent_as_failed()
                    self.assertEqual(PlanStatus.APPLIED, self.plan(created).status)
                    self.assertEqual(
                        "succeeded_verified", self.task(created).state.value
                    )
                    self.assert_nothing_left()

    async def test_nothing_goes_out_after_the_approval(self):
        for kind in SENT:
            for order in interrupted.ORDERS:
                with self.subTest(kind=kind, order=order):
                    created = await self.updated(kind)
                    self.clock[0] = datetime.fromisoformat(
                        _provenance()["records"][kind]["approval_expires_at"]
                    )
                    await self.passes(order, MINUTE)
                    self.assertEqual(SENT[kind], len(self.sent()))
                    self.assertEqual(
                        PlanStatus.VERIFICATION_FAILED, self.plan(created).status
                    )
                    self.assertEqual(
                        "manual_review_required", self.task(created).state.value
                    )
                    self.assert_nothing_left()


if __name__ == "__main__":
    unittest.main()
