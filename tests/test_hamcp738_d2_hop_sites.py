"""HAMCP-738 D2 (T8): the F3 health collection ends its slices with the hop.

D1a ended each cooperative slice of the plan list and projection job with a
zero-delay timer hop instead of ``asyncio.sleep(0)``: the loop then runs the
timers and I/O that came due during the slice before the next slice, however
many loop steps their wakeup takes. Architect rulings D2-4 and D2-5 carry the
hop to the five F3 health collection yields (``_async_health`` twice,
``ChildExecutionRepository.collect_health`` twice, ``HealthScanFence.
verify_files`` once) through one shared helper in the new
``ha_mcp_engineering/cooperative.py``, which ``governance/service.py`` and
``f3_runtime`` import, with no private copies.

The task-store, plan-store and other service yields stay on ``sleep(0)`` in
D2 (HAMCP-774); nothing here pins them.

Fixtures: synthetic temporary files only. Offline; no Home Assistant entry
point is reached.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3_runtime.health_scan import (  # noqa: E402
    HealthScanFence,
)
from ha_mcp_engineering.governance import service as service_module  # noqa: E402

HOP = "yield_to_due_work"

# (file, class, method) -> the number of slice ends converted to the hop.
SITES = {
    ("f3_runtime/runtime.py", "F3RuntimeIntegration", "_async_health"): 2,
    ("f3_runtime/repository.py", "ChildExecutionRepository", "collect_health"): 2,
    ("f3_runtime/health_scan.py", "HealthScanFence", "verify_files"): 1,
}


def method(relative: str, class_name: str, name: str) -> ast.AsyncFunctionDef:
    tree = ast.parse((PACKAGE / relative).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for item in node.body:
                if isinstance(item, ast.AsyncFunctionDef) and item.name == name:
                    return item
    raise AssertionError(f"{relative}: {class_name}.{name} not found")


def called_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def is_sleep_zero(call: ast.Call) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "sleep"
        and isinstance(func.value, ast.Name)
        and func.value.id == "asyncio"
        and len(call.args) == 1
        and isinstance(call.args[0], ast.Constant)
        and call.args[0].value == 0
    )


class HopSiteSourceTests(unittest.TestCase):
    def test_each_site_ends_its_slices_with_the_hop(self):
        for (relative, class_name, name), hops in SITES.items():
            with self.subTest(site=f"{class_name}.{name}"):
                calls = [
                    node for node in ast.walk(method(relative, class_name, name))
                    if isinstance(node, ast.Call)
                ]
                self.assertEqual(
                    [ast.unparse(call) for call in calls if is_sleep_zero(call)],
                    [],
                )
                # Converted, not deleted: every former slice end still yields.
                self.assertEqual(
                    sum(called_name(call).lstrip("_") == HOP for call in calls),
                    hops,
                )

    def test_the_hop_has_one_definition(self):
        # D2-5: one shared helper, no private copies in service.py or f3.
        owners = []
        for path in sorted(PACKAGE.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name.lstrip("_") in {HOP, "end_hop"}
                ):
                    owners.append(str(path.relative_to(PACKAGE)))
        self.assertEqual(sorted(set(owners)), ["cooperative.py"])

    def test_the_helper_module_imports_nothing_from_the_package(self):
        # A leaf module: service.py imports f3_runtime, so the helper must
        # not import either, or the shared import would make a cycle.
        tree = ast.parse((PACKAGE / "cooperative.py").read_text(encoding="utf-8"))
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imports.append((node.level, node.module or ""))
            elif isinstance(node, ast.Import):
                imports.extend((0, alias.name) for alias in node.names)
        self.assertEqual(
            [item for item in imports
             if item[0] > 0 or item[1].startswith("ha_mcp_engineering")],
            [],
        )

    def test_service_uses_the_shared_helper(self):
        from ha_mcp_engineering import cooperative

        self.assertIs(service_module._yield_to_due_work, cooperative.yield_to_due_work)


class HopBehaviourTests(unittest.IsolatedAsyncioTestCase):
    """A timer that comes due during one slice of the F3 file check runs
    before the next slice."""

    async def test_a_timer_woken_task_runs_before_the_next_file_slice(self):
        loop = asyncio.get_running_loop()
        order = []
        gate = loop.create_future()

        async def woken() -> None:
            await gate
            order.append("woken task")

        waiter = asyncio.create_task(woken())
        self.addCleanup(waiter.cancel)
        await asyncio.sleep(0)  # parked on the gate

        with tempfile.TemporaryDirectory() as scratch:
            fence = HealthScanFence(())
            for index in range(3):
                # Provenance: synthetic files the fence stamps and rechecks.
                path = Path(scratch) / f"file-{index}.json"
                path.write_text("{}", encoding="utf-8")
                fence.watch(path)
            slices = []

            def check() -> None:
                slices.append(len(slices) + 1)
                order.append(f"slice {slices[-1]}")
                if len(slices) == 1:
                    loop.call_later(0, gate.set_result, None)
                    time.sleep(0.002)  # due before this slice ends

            with mock.patch.object(fence, "check", side_effect=check):
                await fence.verify_files()
        self.assertEqual(order[:3], ["slice 1", "woken task", "slice 2"])

    async def test_cancelling_the_shared_hop_cancels_its_timer(self):
        from ha_mcp_engineering import cooperative

        loop = asyncio.get_running_loop()
        handles = []
        real = loop.call_later

        def call_later(*args, **kwargs):
            handles.append(real(*args, **kwargs))
            return handles[-1]

        with mock.patch.object(loop, "call_later", call_later):
            task = asyncio.create_task(cooperative.yield_to_due_work())
            await asyncio.sleep(0)  # the hop is armed and awaited
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(len(handles), 1)
        self.assertTrue(handles[0].cancelled())


if __name__ == "__main__":
    unittest.main()
