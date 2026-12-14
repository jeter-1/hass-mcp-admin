"""HAMCP-738 D0: the maximum event-loop block per path (Evidence tier only).

A 10 ms sampler runs beside each path on the house-scale fixture
(``tests.load_fixture``) and records the longest gap between its wakeups. That
gap, less the sampling interval, is the longest time the path held the event
loop. The result for every path is printed and written to
``.artifacts/hamcp738-loop-block.json``, with the call's store-counter deltas on
the full house (the CI count pins use the smaller ``CI_HOUSE``). The wall-clock
budgets are left in force here, so these counts are what this host read, not
pins.

Wall clock depends on the host, so this never runs in CI or in the unit suite:
it is skipped unless ``HAMCP738_LOOP_BLOCK_PROBE=1``, which only the Evidence
tier of ``scripts/check.ps1`` sets, in its own step after the unit suite (also
under ``-ReuseCiRun``). The report records that step's
``HAMCP738_LOOP_BLOCK_PROBE_NONCE`` and the checked-out head, and Evidence
fails unless both match, so a skipped probe cannot pass the gate. Evidence runs
on the final release head, so this is a release gate. A path bounded in
``tests.test_hamcp738_load_counts.BOUNDS`` fails it on the full house when it:

- blocks the loop for more than the 1,000 ms hard bound (the target is 250 ms;
  over-target paths are reported); or
- reads more than its ``PAGE_LIMIT + k`` records, or scans a whole history.

The block and counts of paths still pinned there are reported only; a D PR
takes on both bounds for a path when it moves the path into ``BOUNDS``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.load_fixture import (  # noqa: E402
    HOUSE,
    release_shared_house_template,
    shared_house_template,
)
from tests.test_hamcp738_load_counts import (  # noqa: E402
    BOUNDS,
    MEASURED,
    PAGE_BUDGET,
    READ_SEQUENCE,
    _client,
    _first_task_plan,
    _list_tasks,
    bound_violations,
    startup_deltas,
)


ENABLED = os.environ.get("HAMCP738_LOOP_BLOCK_PROBE") == "1"
SAMPLE_SECONDS = 0.010
HARD_BOUND_MS = 1_000
TARGET_MS = 250
REPORT = ROOT / ".artifacts" / "hamcp738-loop-block.json"


async def max_block_ms(work) -> float:
    """Run ``work()`` beside a sampler; return the longest block in ms."""

    longest = 0.0
    done = asyncio.Event()

    async def sampler() -> None:
        nonlocal longest
        last = time.perf_counter()
        while not done.is_set():
            await asyncio.sleep(SAMPLE_SECONDS)
            now = time.perf_counter()
            longest = max(longest, now - last - SAMPLE_SECONDS)
            last = now

    task = asyncio.create_task(sampler())
    await asyncio.sleep(0)
    try:
        await work()
    finally:
        # One more wakeup measures a block that ends the work.
        await asyncio.sleep(SAMPLE_SECONDS)
        done.set()
        await task
    return round(longest * 1000, 1)


@unittest.skipUnless(ENABLED, "Evidence tier only (HAMCP738_LOOP_BLOCK_PROBE=1)")
class LoopBlockProbe(unittest.IsolatedAsyncioTestCase):
    template = None

    @classmethod
    def setUpClass(cls) -> None:
        logging.disable(logging.CRITICAL)
        cls.template = shared_house_template()

    @classmethod
    def tearDownClass(cls) -> None:
        release_shared_house_template(HOUSE)
        logging.disable(logging.NOTSET)

    async def test_max_loop_block_per_path(self) -> None:
        """Every path ``MEASURED`` in the count module, on the full house.

        The startup block is one measurement; its two count steps share it.
        """

        blocks: dict[str, float] = {}
        counts: dict[str, dict[str, int]] = {}
        with tempfile.TemporaryDirectory(prefix="hamcp738-probe-") as scratch:
            destination = Path(scratch) / "house"
            house = None

            async def startup() -> None:
                nonlocal house
                house = await self.template.open_copy(destination)

            startup_block = await max_block_ms(startup)
            for name, delta in startup_deltas(house).items():
                blocks[name] = startup_block
                counts[name] = delta
            client = _client(house.service)

            async def measure(name: str, work) -> None:
                before = house.counters()
                blocks[name] = await max_block_ms(work)
                after = house.counters()
                counts[name] = {
                    key: after[key] - before[key]
                    for key in before
                    if after[key] != before[key]
                }

            try:
                self.assertEqual(len(house.service.repository.list()), HOUSE.plans)
                self.assertEqual(len(house.service.task_repository.list()), HOUSE.applies)
                for name, step in READ_SEQUENCE:
                    await measure(name, lambda step=step: step(house, client))
                plan_id = await _first_task_plan(house)
                await measure(
                    "list_execution_tasks plan_id",
                    lambda: _list_tasks(plan_id=plan_id)(house, client),
                )
                house.add("synthetic_auto_new")
                await measure(
                    "create plan", lambda: house.update_plan("synthetic_auto_new")
                )
                approved = house.service.list_plans(
                    "approved", 1, page_budget_chars=PAGE_BUDGET
                )["plans"][0]
                house.tick()
                await measure(
                    "apply (new task save)",
                    lambda: house.apply(
                        {"plan_id": approved["plan_id"], "plan_hash": approved["plan_hash"]}
                    ),
                )
                for index in range(2):
                    house.tick(30)
                    await measure(
                        f"30 s pass {index + 1}",
                        lambda: house.recovery_pass("periodic"),
                    )
            finally:
                await house.service.aclose_projection_rebuild()
                await client.aclose()
                house.close()

        self.assertEqual(set(blocks), set(MEASURED))
        rows = {
            name: {
                "max_block_ms": blocks[name],
                "over_target": blocks[name] > TARGET_MS,
                "over_hard_bound": blocks[name] > HARD_BOUND_MS,
                "count_bounded": name in BOUNDS,
                "counts": counts[name],
            }
            for name in MEASURED
        }
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(
            json.dumps(
                {
                    "run_nonce": os.environ.get("HAMCP738_LOOP_BLOCK_PROBE_NONCE"),
                    "head_sha": subprocess.run(
                        ["git", "rev-parse", "HEAD"],
                        cwd=ROOT,
                        check=True,
                        capture_output=True,
                        text=True,
                    ).stdout.strip(),
                    "hard_bound_ms": HARD_BOUND_MS,
                    "target_ms": TARGET_MS,
                    "sample_ms": SAMPLE_SECONDS * 1000,
                    "plans": HOUSE.plans,
                    "tasks": HOUSE.applies,
                    "paths": rows,
                },
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )
        for name, row in rows.items():
            print(
                f"HAMCP-738 loop block {row['max_block_ms']:9.1f} ms "
                f"{'bounded' if row['count_bounded'] else 'pinned '} {name} "
                f"{row['counts']}"
            )
        over = {
            name: row["max_block_ms"]
            for name, row in rows.items()
            if row["count_bounded"] and row["over_hard_bound"]
        }
        problems = [
            problem
            for name in BOUNDS
            for problem in bound_violations(name, counts[name])
        ]
        self.assertFalse(over, f"over the {HARD_BOUND_MS} ms hard bound: {over}")
        self.assertFalse(problems, problems)


class ProbeSamplerTests(unittest.IsolatedAsyncioTestCase):
    """The sampler itself, without the house: runs in the unit suite.

    Only a lower bound is asserted (a 200 ms block always reads at least
    150 ms), so a slow host cannot fail it.
    """

    async def test_measures_a_synchronous_block(self) -> None:
        async def block() -> None:
            time.sleep(0.2)

        self.assertGreaterEqual(await max_block_ms(block), 150)

    def test_probe_is_skipped_outside_evidence(self) -> None:
        if not ENABLED:
            self.assertTrue(
                getattr(LoopBlockProbe, "__unittest_skip__", False),
                "the probe must not run without HAMCP738_LOOP_BLOCK_PROBE=1",
            )


if __name__ == "__main__":
    unittest.main()
