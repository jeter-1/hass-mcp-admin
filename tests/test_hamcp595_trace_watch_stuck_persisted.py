"""HAMCP-595: a trace watch's ``stuck`` survives an Engineering restart. Offline.

Decision sheet B11: "595 stuck from the persisted index". Before this, a
watch was stuck only while the runtime-only ``recent_protections`` held a
``failures_protected`` refusal from the last hour, so after a restart (or an
hour without a matching run) a full watch that would still refuse its next
run read ``stuck: false``. Now a watch is also stuck when its held snapshots,
read from the store, leave nothing the next capture could evict
(``stuck_basis: "quota_full_unevictable"``); an observed refusal keeps
``stuck_basis: "observed_refusal"``.

The class oracle is behaviour, not a copy of the rule: for each held
composition, mode and flag, after a restart, ``stuck`` must be true exactly
when the next novel run the watch would store (a finished run, or on a
flagged watch a condition-blocked run) is then refused as
``failures_protected``. Every value is synthetic; the quota is 2 (HAMCP-389
helpers).
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp389_drop_watch_snapshots import DropCase  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402
from ha_mcp_engineering.trace_snapshots.store import StoreError  # noqa: E402

FAIL_A = dict(execution="error", error="synthetic", path=1)
FAIL_B = dict(execution="aborted", path=2)
FAIL_A_AGAIN = dict(execution="error", error="synthetic", path=1)
ERROR_ONLY = dict(execution="finished", error="synthetic", path=3)
FINE = dict(execution="finished", path=4)

# name: (mode, condition flag, held runs, corrupt the first record)
COMPOSITIONS = {
    "two_distinct_failures": ("executed", False, (FAIL_A, FAIL_B), False),
    "error_only_failure_counts": ("executed", False, (ERROR_ONLY, FAIL_B), False),
    "a_non_failure_is_evictable": ("executed", False, (FAIL_A, FINE), False),
    "a_duplicate_is_evictable": ("executed", False, (FAIL_A, FAIL_A_AGAIN), False),
    "an_unreadable_record_is_evictable": ("executed", False, (FAIL_A, FAIL_B), True),
    "below_quota": ("executed", False, (FAIL_A,), False),
    "failures_mode_replaces_failures": ("failures", False, (FAIL_A, FAIL_B), False),
    "failures_mode_flagged": ("failures", True, (FAIL_A, FAIL_B), False),
    "executed_mode_flagged": ("executed", True, (FAIL_A, FAIL_B), False),
}


class StuckCase(DropCase):
    async def build(self, mode, flag, held, corrupt):
        await self.watched(mode=mode, **({"include_condition_failures": True} if flag else {}))
        for number, run in enumerate(held):
            run = dict(run)
            await self.capture(f"h{number}", run.pop("execution"), **run)
        own = self.entries(watch_id=self.stored()["watch_id"])
        self.assertEqual(len(own), len(held))
        if corrupt:
            first = min(own, key=lambda e: e["captured_at_ms"])
            (self.root / c.MODEL / "records" / (first["snapshot_id"] + ".json")).write_bytes(b"{}")

    async def probe(self, mode, flag):
        """Offer the next novel run the watch would store; return whether it was refused."""

        before = (await self.row())["uncaptured_runs"]
        if mode == "failures" and not flag:
            # A non-failure is not a candidate here; a new failure is.
            await self.capture("probe", "error", error="synthetic", path=9)
        else:
            await self.capture("probe", "failed_conditions" if flag and mode == "failures"
                               else "finished", path=9)
        row = await self.row()
        return row["uncaptured_runs"] > before and row["recent_protected_count"] > 0


class StuckClassTests(StuckCase):
    """One test per composition (generated below), each on a fresh store."""

    async def check(self, name):
        mode, flag, held, corrupt = COMPOSITIONS[name]
        await self.build(mode, flag, held, corrupt)
        self.restart()
        row = await self.row()
        refused = await self.probe(mode, flag)
        self.assertEqual(refused, name in EXPECTED_STUCK)  # pins the oracle itself
        self.assertEqual(row["stuck"], refused)
        self.assertEqual(row["stuck_basis"], "quota_full_unevictable" if refused else None)


EXPECTED_STUCK = {"two_distinct_failures", "error_only_failure_counts", "failures_mode_flagged",
                  "executed_mode_flagged"}


def _composition_test(name):
    async def test(self):
        await self.check(name)
    test.__name__ = f"test_{name}"
    return test


for _name in COMPOSITIONS:
    setattr(StuckClassTests, f"test_{_name}", _composition_test(_name))


class StuckBasisTests(StuckCase):
    async def test_an_observed_refusal_keeps_its_basis(self):
        await self.stuck_watch()
        row = await self.row()
        self.assertEqual((row["stuck"], row["stuck_basis"]), (True, "observed_refusal"))
        await self.poll()
        self.assertEqual(self.service.watch_health()["stuck"], [
            {"automation_id": "a1", "recent_protected_count": 1, "stuck_basis": "observed_refusal"}])

    async def test_a_restart_keeps_the_watch_stuck(self):
        await self.stuck_watch()
        self.restart()
        row = await self.row()
        self.assertEqual((row["stuck"], row["stuck_basis"], row["recent_protected_count"]),
                         (True, "quota_full_unevictable", 0))
        await self.poll()
        health = self.service.watch_health()
        self.assertEqual(health["stuck"], [{"automation_id": "a1", "recent_protected_count": 0,
                                            "stuck_basis": "quota_full_unevictable"}])
        self.assertEqual(health["stuck_count"], 1)

    async def test_the_recent_window_ending_keeps_the_watch_stuck(self):
        await self.stuck_watch()
        self.clock.now += c.RECENT_SECONDS
        row = await self.row()
        self.assertEqual((row["stuck"], row["stuck_basis"]), (True, "quota_full_unevictable"))

    async def test_a_full_watch_is_stuck_before_its_first_refusal(self):
        await self.build("executed", False, (FAIL_A, FAIL_B), False)
        row = await self.row()
        self.assertEqual((row["stuck"], row["stuck_basis"], row["recent_protected_count"]),
                         (True, "quota_full_unevictable", 0))

    async def test_a_watch_that_is_not_stuck_has_no_basis(self):
        await self.build("executed", False, (FAIL_A, FINE), False)
        row = await self.row()
        self.assertEqual((row["stuck"], row["stuck_basis"]), (False, None))
        await self.poll()
        self.assertEqual((self.service.watch_health()["stuck"],
                          self.service.watch_health()["stuck_count"]), ([], 0))

    async def test_a_store_failure_claims_no_basis(self):
        # After a restart the held signatures come from the records; when
        # reading them fails, no basis is claimed that was not read.
        await self.build("executed", False, (FAIL_A, FAIL_B), False)
        self.restart()
        with mock.patch.object(self.service.store, "read_record",
                               side_effect=StoreError("synthetic_read_failure")):
            row = await self.row()
        self.assertEqual((row["stuck"], row["stuck_basis"]), (False, None))
        row = await self.row()
        self.assertEqual((row["stuck"], row["stuck_basis"]), (True, "quota_full_unevictable"))

    async def test_drop_clears_it(self):
        await self.stuck_watch()
        self.restart()
        await self.remove(drop_snapshots=True)
        await self.poll()
        self.assertEqual(self.service.watch_health()["stuck_count"], 0)

    async def test_the_basis_never_reaches_the_store(self):
        await self.stuck_watch()
        self.restart()
        await self.row()
        for path in (self.root / c.MODEL).rglob("*"):
            if path.is_file():
                self.assertNotIn(b"stuck_basis", path.read_bytes())
                self.assertNotIn(b"quota_full_unevictable", path.read_bytes())


if __name__ == "__main__":
    unittest.main()
