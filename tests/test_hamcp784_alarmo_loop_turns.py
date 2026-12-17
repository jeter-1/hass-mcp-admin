"""HAMCP-784: Alarmo inspection yields by loop turns, not by wall clock.

The maximum-inventory responsiveness body used to bound a heartbeat's wall
gap and the loop thread's CPU between yields. Both measure the host as much
as the code. ``support.loop_turns`` counts, per asyncio callback and frame,
how many times each line of the three cooperative modules runs; the counts
are exact on any host, so every bound here is the production batch itself.

``SITES`` is the committed census of every cooperative yield in those
modules, with lines relative to the enclosing ``def``. The census test fails
when a yield is added, removed or rebatched; the behaviour tests resolve the
committed entries against the current source, so a yield removed without a
census update still fails on its own count. A loop-turn count cannot see a
blocking wait, so ``SleepGuard`` fails a body that calls ``time.sleep`` on
the loop thread, and the static census below keeps every other blocking
primitive out of the integration_inspection package.
"""

import ast
import asyncio
import copy
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from support import loop_turns
from test_integration_inspection_contract import TARGET, fixture, setup_service
from ha_mcp_engineering.integration_inspection import contracts as c
from ha_mcp_engineering.integration_inspection import projection, provider, service
from ha_mcp_engineering.request_context import end_request


MODULES = {"projection": projection, "provider": provider, "service": service}

# (kind, function, bound, yield line, measured line, line before) relative to the def.
SITES = {
    "projection": [
        ("step", "Projector.project_async", 1, 10, 10, None),
        ("batch", "Projector._project_steps.identifier_list", 16, 14, 15, None),
        ("batch", "Projector._project_steps", 8, 112, 113, 109),
        ("batch", "Projector._project_steps", 8, 147, 148, 143),
    ],
    "provider": [
        ("batch", "AlarmoProvider.collect", 16, 151, 152, None),
        ("step", "build_records_async", 1, 7, 7, None),
        ("step", "_build_records_steps", 1, 14, 14, None),
        ("batch", "_build_records_steps", 8, 26, 27, 23),
        ("batch", "_build_records_steps", 16, 38, 39, 35),
        ("batch", "_build_records_steps", 4, 53, 54, 50),
    ],
    "service": [
        ("batch", "IntegrationInspectionService._encode", 256, 8, 10, 5),
        ("step", "IntegrationInspectionService._validate", 1, 11, 11, None),
        ("batch", "IntegrationInspectionService._retain", 16, 12, 14, 9),
        ("batch", "IntegrationInspectionService._retain", 4, 21, 23, 18),
        ("batch", "IntegrationInspectionService._retain", 4, 35, 37, 32),
        ("split", "IntegrationInspectionService._retain", None, 64, 65, 63),
        ("split", "IntegrationInspectionService._fresh", None, 11, 12, 10),
        ("step", "IntegrationInspectionService._page_async", 1, 8, 8, None),
        ("split", "IntegrationInspectionService._page_steps", None, 2, 3, 1),
        ("step", "IntegrationInspectionService._page_steps", 1, 21, 21, None),
        ("split", "IntegrationInspectionService._page_steps", None, 35, 36, 34),
        ("split", "IntegrationInspectionService._page_steps", None, 38, 39, 36),
    ],
}

PACKAGE = Path(service.__file__).resolve().parent
BLOCKING_MODULES = frozenset({"socket", "select", "selectors", "subprocess", "threading", "multiprocessing"})
BLOCKING_ATTRIBUTES = frozenset({("time", "sleep"), ("os", "read"), ("os", "write")})


class SleepGuard:
    """Record ``time.sleep`` calls made on the loop thread; always restored."""

    def __init__(self):
        self.calls = []
        self._thread = None
        self._original = None

    def __enter__(self):
        self._thread = threading.get_ident()
        self._original = original = time.sleep
        guard = self

        def sleep(seconds):
            if threading.get_ident() == guard._thread:
                guard.calls.append(seconds)
            return original(seconds)

        time.sleep = sleep
        return self

    def __exit__(self, *exc):
        time.sleep = self._original
        return False


def maximum_inventory():
    data = fixture()
    prototype = data["sensors"]["binary_sensor.synthetic_door"]
    identifiers = ["binary_sensor.synthetic_" + "a" * 96 + str(i).zfill(4) for i in range(c.MAX_SENSORS)]
    data["sensors"], data["sensor_groups"] = {}, {}
    data["entity_registry"] = {TARGET: {"entity_id": TARGET, "id": "synthetic_master_registry", "disabled_by": None}}
    for index, entity in enumerate(identifiers):
        group = "synthetic_group_" + str(index // 4)
        data["sensors"][entity] = {**copy.deepcopy(prototype), "entity_id": entity, "area": "0", "group": group}
        data["entity_registry"][entity] = {"entity_id": entity, "id": "synthetic_registry_" + str(index), "disabled_by": None}
    for index in range(c.MAX_GROUPS):
        group = "synthetic_group_" + str(index)
        data["sensor_groups"][group] = {"group_id": group, "entities": identifiers[4 * index:4 * index + 4],
                                        "timeout": 0, "event_count": 2}
    return data


def wide_inventory():
    # Wide rows: 26 groups, two of 18 members, and 23 alarm entities, so every
    # batch reaches its full size in one loop entry and a doubled batch shows.
    data = fixture()
    prototype = data["sensors"]["binary_sensor.synthetic_door"]
    identifiers = ["binary_sensor.synthetic_wide_" + str(i).zfill(3) for i in range(36)]
    data["sensors"], data["sensor_groups"] = {}, {}
    data["entity_registry"] = {TARGET: {"entity_id": TARGET, "id": "synthetic_master_registry", "disabled_by": None}}
    for index, entity in enumerate(identifiers):
        data["sensors"][entity] = {**copy.deepcopy(prototype), "entity_id": entity, "area": "0", "group": None}
        data["entity_registry"][entity] = {"entity_id": entity, "id": "synthetic_registry_" + str(index), "disabled_by": None}
    for index in range(24):
        group = "synthetic_a_unrelated_" + str(index).zfill(2)
        data["sensor_groups"][group] = {"group_id": group, "entities": ["binary_sensor.synthetic_absent_" + str(index)],
                                        "timeout": 0, "event_count": 2}
    for index in range(2):
        group = "synthetic_b_wide_" + str(index)
        data["sensor_groups"][group] = {"group_id": group, "entities": identifiers[18 * index:18 * index + 18],
                                        "timeout": 0, "event_count": 2}
    data["alarm_entities"] += [{"area_id": "synthetic_wide_area_" + str(index).zfill(2),
                                "entity_id": "alarm_control_panel.synthetic_wide_" + str(index).zfill(2)}
                               for index in range(20)]
    return data


def site_lines():
    """The measured and preceding lines of every committed site, per module."""
    out = {}
    for name, module in MODULES.items():
        out[module] = {line for site in loop_turns.absolute(module.__file__, SITES[name])
                       for line in (site.measured, site.before) if line is not None}
    return out


async def measure(data):
    """Run one inspection under loop-turn accounting and the sleep guard."""
    inspection, client, _, _, token = setup_service(data)
    try:
        with SleepGuard() as guard, loop_turns.LoopTurns(*MODULES.values(), lines=site_lines()) as turns:
            report = await inspection.inspect(alarm_entity_id=TARGET, limit=50)
    finally:
        end_request(token)
    return SimpleNamespace(report=report, service=inspection, client=client, turns=turns, sleeps=guard.calls)


def site_results(turns):
    """``[(module name, site, largest count, violation or None)]`` for every committed site."""
    out = []
    for name, module in MODULES.items():
        for site in loop_turns.absolute(module.__file__, SITES[name]):
            value, violation = loop_turns.check(turns, module, site)
            out.append((name, site, value, violation))
    return out


def assert_cooperative(case, run):
    case.assertEqual(run.sleeps, [], "time.sleep ran on the event-loop thread during the inspection")
    violations = [violation for _, _, _, violation in site_results(run.turns) if violation]
    case.assertEqual(violations, [], "\n".join(violations))


def yield_nodes(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    return [node for node in ast.walk(tree)
            if (isinstance(node, ast.Yield) and node.value is None)
            or (isinstance(node, ast.Await) and ast.unparse(node.value) == "asyncio.sleep(0)")]


def blocking_references(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names if alias.name.split(".")[0] in BLOCKING_MODULES]
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if node.level == 0 and root in BLOCKING_MODULES:
                found.append(node.module)
            if node.level == 0 and any((root, alias.name) in BLOCKING_ATTRIBUTES for alias in node.names):
                found.append(f"from {node.module} import ...")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if (node.value.id, node.attr) in BLOCKING_ATTRIBUTES:
                found.append(f"{node.value.id}.{node.attr}")
        elif isinstance(node, ast.Name) and node.id == "open":
            found.append("open")
    return found


class CensusTests(unittest.TestCase):
    def test_every_yield_site_is_in_the_committed_census(self):
        for name, module in MODULES.items():
            with self.subTest(module=name):
                found = loop_turns.relative(module.__file__, loop_turns.yield_sites(module.__file__))
                self.assertEqual(found, SITES[name])

    def test_every_yield_expression_is_a_classified_site(self):
        # A yield the classifier cannot place (an expression, not a statement)
        # would escape the census; the raw count must match.
        for name, module in MODULES.items():
            with self.subTest(module=name):
                self.assertEqual(len(yield_nodes(module.__file__)), len(SITES[name]))
        self.assertEqual(sum(len(entries) for entries in SITES.values()), 22)

    def test_no_other_package_module_yields(self):
        for path in sorted(PACKAGE.glob("*.py")):
            if path.stem not in MODULES:
                with self.subTest(module=path.name):
                    self.assertEqual(yield_nodes(path), [])

    def test_package_references_no_blocking_primitive(self):
        paths = sorted(PACKAGE.glob("*.py"))
        self.assertGreaterEqual(len(paths), 7)
        for path in paths:
            with self.subTest(module=path.name):
                self.assertEqual(blocking_references(path), [])

    def test_blocking_census_detects_each_primitive(self):
        samples = ("import socket\n", "import select\n", "from subprocess import run\n", "import threading\n",
                   "time.sleep(1)\n", "os.read(0, 1)\n", "os.write(1, b'')\n", "open('x')\n",
                   "from time import sleep\n", "import multiprocessing.pool\n")
        scratch = Path(self.id().replace(".", "_") + ".py")
        for sample in samples:
            with self.subTest(sample=sample.strip()):
                with patch.object(Path, "read_text", return_value=sample):
                    self.assertNotEqual(blocking_references(scratch), [])
        with patch.object(Path, "read_text", return_value="time.monotonic()\nimport asyncio\n"):
            self.assertEqual(blocking_references(scratch), [])


class LoopTurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_wide_inventory_yields_within_every_batch(self):
        run = await measure(wide_inventory())
        assert_cooperative(self, run)
        self.assertEqual(run.report["membership"]["configured_members_retained"], 36)
        self.assertEqual(run.service.active, 0)
        self.assertEqual(len(run.client.calls), 9)

    async def test_every_site_runs_and_every_batch_reaches_its_full_size(self):
        # A doubled batch is only visible when a fixture runs more than one
        # batch in a single loop entry; across the two fixtures every batch does.
        largest = {}
        for build in (maximum_inventory, wide_inventory):
            run = await measure(build())
            for name, site, value, _ in site_results(run.turns):
                key = (name, site.function, site.line)
                largest[key] = max(largest.get(key, 0), value)
                if site.kind != "split":
                    self.assertGreater(len(run.turns.counts(MODULES[name], site.function, site.measured)), 0,
                                       f"{name} {site.function}:{site.line} never ran")
        for name, module in MODULES.items():
            for site in loop_turns.absolute(module.__file__, SITES[name]):
                if site.kind in ("batch", "step"):
                    with self.subTest(module=name, line=site.line):
                        self.assertEqual(largest[(name, site.function, site.line)], site.bound)

    async def test_a_disabled_projection_yield_is_reported(self):
        # Projection's sleep(0) no longer gives up the turn: every projection
        # batch then runs whole inside one callback and its sites fail. (The
        # service module cannot be disabled this way: its collection waits
        # for the provider task and would spin to the collection deadline.)
        async def no_turn(delay, *args):
            return None

        proxy = SimpleNamespace(**{name: getattr(asyncio, name) for name in dir(asyncio) if not name.startswith("__")})
        proxy.sleep = no_turn
        with patch.object(projection, "asyncio", proxy):
            run = await measure(wide_inventory())
        failed = {(name, site.line) for name, site, _, violation in site_results(run.turns) if violation}
        self.assertTrue(failed)
        self.assertEqual({name for name, _ in failed}, {"projection"})

    async def test_a_loop_thread_sleep_is_reported(self):
        original = service.IntegrationInspectionService.inspect

        async def stalled(self, *args, **kwargs):
            time.sleep(0)
            return await original(self, *args, **kwargs)

        with patch.object(service.IntegrationInspectionService, "inspect", stalled):
            run = await measure(wide_inventory())
        self.assertEqual(run.sleeps, [0])
        with self.assertRaises(AssertionError):
            assert_cooperative(self, run)

    def test_sleep_guard_ignores_worker_threads_and_restores(self):
        original = time.sleep
        with SleepGuard() as guard:
            worker = threading.Thread(target=time.sleep, args=(0,))
            worker.start()
            worker.join()
            self.assertEqual(guard.calls, [])
            time.sleep(0)
            self.assertEqual(guard.calls, [0])
        self.assertIs(time.sleep, original)
        with self.assertRaises(RuntimeError):
            with SleepGuard():
                raise RuntimeError("synthetic")
        self.assertIs(time.sleep, original)


if __name__ == "__main__":
    unittest.main()
