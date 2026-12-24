"""HAMCP-797 (R1): what the publication step costs with many open changes.

Every recovery pass starts by looking at each unfinished F3 task. With 350 of
them, all waiting after a stored intent, the step must read each a fixed
number of times, write nothing when there is nothing to publish, and publish
each missing intent once. The counts are asserted; the times are only shown,
with ``HAMCP797_SHOW`` set.
"""

from __future__ import annotations

import os
import time
import unittest
from unittest.mock import patch

from tests import test_hamcp797_window_recovery as recovery

# The measurement for the pull request sets 350.
OPEN = int(os.environ.get("HAMCP797_OPEN", "6"))
READS_PER_TASK = 3  # a manifest, a child record and a plan


class _Count:
    """How often one method runs, with its result unchanged."""

    def __init__(self, target, name):
        self.target, self.name, self.calls = target, name, 0

    def __enter__(self):
        inner = getattr(self.target, self.name)

        def counted(*args, **kwargs):
            self.calls += 1
            return inner(*args, **kwargs)

        self.patch = patch.object(self.target, self.name, counted)
        self.patch.start()
        return self

    def __exit__(self, *_exc):
        self.patch.stop()


class PublicationCostTests(recovery._WindowFixture):
    async def step(self, label):
        children, tasks = self.runtime.children, self.service.task_repository
        plans = self.service.repository
        with (
            _Count(children, "declarations_for_task") as manifests,
            _Count(children, "get") as records,
            _Count(plans, "read_for_inspection") as inspected,
            _Count(tasks, "save") as task_writes,
            _Count(plans, "save") as plan_writes,
        ):
            started, used = time.perf_counter(), time.process_time()
            self.assertFalse(self.runtime._publish_recorded_intents())
            wall, cpu = time.perf_counter() - started, time.process_time() - used
        counts = {
            "manifests": manifests.calls,
            "records": records.calls,
            "plans": inspected.calls,
            "task_writes": task_writes.calls,
            "plan_writes": plan_writes.calls,
        }
        if os.environ.get("HAMCP797_SHOW"):
            print(
                f"STEP {label} open={OPEN} wall={wall:.3f}s cpu={cpu:.3f}s",
                f"load={os.getloadavg()[0]:.1f}", counts, flush=True,
            )
        return counts

    async def test_the_step_is_bounded_per_open_task(self):
        with patch.object(self.runtime, "_publish_after_a_stop", lambda _plan: None):
            for number in range(OPEN):
                await self.stop_after_intent(f"light.made_up_{number}")
        self.assertEqual(
            OPEN, len(self.service.task_repository.f3_nonterminal_task_ids(limit=1024))
        )
        first = await self.step("publishes all")
        self.assertEqual(OPEN, first["task_writes"])
        self.assertEqual(OPEN, first["plan_writes"])
        for _ in range(3):
            again = await self.step("nothing to do")
            self.assertEqual((0, 0), (again["task_writes"], again["plan_writes"]))
            reads = again["manifests"] + again["records"] + again["plans"]
            self.assertLessEqual(reads, READS_PER_TASK * OPEN)


for _name in dir(PublicationCostTests):
    if _name.startswith("test_") and _name not in vars(PublicationCostTests):
        setattr(PublicationCostTests, _name, None)
del _name

if __name__ == "__main__":
    unittest.main()
