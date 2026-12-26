"""HAMCP-801/804 (E1, S2): bulk thread work runs on one bounded pool.

Bulk ``to_thread`` work (YAML parses, dashboard decodes, trace pages, logbook
projections) used to share the default executor with aiohttp's
ThreadedResolver. A large refresh filled it, DNS for ``supervisor`` starved,
dashboard reads timed out (801) and the approval gate's role check failed
closed with 503 (804). E1 moves every bulk site to ``bulk_executor.run_bulk``,
a fixed pool with no fallback, so the default executor stays free for DNS.

Everything here is offline and synthetic. Blocking uses ``threading.Event``s,
not sleeps; a timeout only bounds how long a failing case takes, and no
assertion reads the wall clock.
"""

from __future__ import annotations

import ast
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import contextvars
from pathlib import Path
import socket
import sys
import threading
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering import bulk_executor  # noqa: E402
from ha_mcp_engineering.approval_identity import (  # noqa: E402
    AdministratorVerdict,
    AdministratorVerifier,
)
from ha_mcp_engineering.request_context import (  # noqa: E402
    begin_request,
    current_telemetry,
    end_request,
)

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
# Bounds a failing await only; a passing case returns at once.
FAILURE_BOUND_SECONDS = 5.0
# Small, so that bulk work on the default executor would fill it.
DEFAULT_WORKERS = 2
DEFAULT_PREFIX = "hamcp801-synthetic-default"
SYNTHETIC_ADDRESS = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", 80))]
SYNTHETIC_USER = "synthetic_admin_0001"


def synthetic_getaddrinfo(*args, **kwargs):
    """Answers like the resolver without the network (TEST-NET-1 address)."""
    return list(SYNTHETIC_ADDRESS)


def bulk_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith(bulk_executor.BULK_THREAD_PREFIX)]


class _Saturation:
    """Fills the bulk pool with blocked jobs and queues more behind them."""

    def __init__(self, queued: int = 10):
        self.release = threading.Event()
        self.running = 0
        self.peak = 0
        self.threads: set[str] = set()
        self._lock = threading.Lock()
        self.queued = queued
        self.tasks: list[asyncio.Task] = []

    def job(self) -> str:
        with self._lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
            self.threads.add(threading.current_thread().name)
        try:
            self.release.wait(FAILURE_BOUND_SECONDS * 4)
            return threading.current_thread().name
        finally:
            with self._lock:
                self.running -= 1

    async def fill(self) -> None:
        for _ in range(bulk_executor.BULK_WORKERS + self.queued):
            self.tasks.append(asyncio.ensure_future(bulk_executor.run_bulk(self.job)))
        # Every task reaches its submit; wait (bounded) until the pool is full.
        async with asyncio.timeout(FAILURE_BOUND_SECONDS):
            while self.running < min(bulk_executor.BULK_WORKERS, len(self.tasks)):
                await asyncio.sleep(0.005)

    async def drain(self) -> list:
        self.release.set()
        return await asyncio.gather(*self.tasks, return_exceptions=True)


class BulkExecutorCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        bulk_executor.BULK_EXECUTOR.start()
        self.default = ThreadPoolExecutor(max_workers=DEFAULT_WORKERS, thread_name_prefix=DEFAULT_PREFIX)
        asyncio.get_running_loop().set_default_executor(self.default)
        self.saturation = _Saturation()

    async def asyncTearDown(self):
        self.saturation.release.set()
        await asyncio.gather(*self.saturation.tasks, return_exceptions=True)
        bulk_executor.BULK_EXECUTOR.shutdown()
        # shutdown does not wait; let this test's threads exit before the next
        # test counts threads.
        for thread in bulk_threads():
            thread.join(FAILURE_BOUND_SECONDS)
        self.default.shutdown(wait=True)
        bulk_executor.BULK_EXECUTOR.start()


class DefaultExecutorStaysFreeTests(BulkExecutorCase):
    """G1. Mutant: ``run_bulk`` -> ``asyncio.to_thread``; both cases fail."""

    async def test_default_executor_work_completes_while_the_bulk_pool_is_full(self):
        await self.saturation.fill()
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(FAILURE_BOUND_SECONDS):
            value = await loop.run_in_executor(None, lambda: threading.current_thread().name)
        self.assertTrue(value.startswith(DEFAULT_PREFIX))
        with patch.object(socket, "getaddrinfo", synthetic_getaddrinfo):
            async with asyncio.timeout(FAILURE_BOUND_SECONDS):
                address = await loop.getaddrinfo("supervisor", 80)
        self.assertEqual(address, SYNTHETIC_ADDRESS)
        results = await self.saturation.drain()
        self.assertEqual(len(results), bulk_executor.BULK_WORKERS + self.saturation.queued)

    async def test_queued_bulk_work_waits_and_never_spills_to_the_default_executor(self):
        await self.saturation.fill()
        results = await self.saturation.drain()
        self.assertTrue(all(isinstance(name, str) for name in results), results)
        self.assertTrue(all(name.startswith(bulk_executor.BULK_THREAD_PREFIX) for name in results), results)
        self.assertLessEqual(self.saturation.peak, bulk_executor.BULK_WORKERS)


class ApprovalGateUnderBulkLoadTests(BulkExecutorCase):
    """G2 (804). The gate's code and 5 s timeout are unchanged; only the
    executor its resolver needs is protected. Mutant: as G1."""

    class SyntheticWebsocket:
        """Resolves through the default executor before answering, like a
        new aiohttp session with the ThreadedResolver."""

        def __init__(self, rows):
            self.rows = rows
            self.commands = []

        async def command(self, payload):
            self.commands.append(dict(payload))
            await asyncio.get_running_loop().getaddrinfo("supervisor", 80)
            return [dict(row) for row in self.rows]

    @staticmethod
    def row(**overrides):
        row = {"id": SYNTHETIC_USER, "is_owner": False, "is_active": True,
               "system_generated": False, "group_ids": ["system-admin"]}
        row.update(overrides)
        return row

    async def verify(self, rows, *, resolver=synthetic_getaddrinfo):
        socket_client = self.SyntheticWebsocket(rows)
        verifier = AdministratorVerifier(socket_client, timeout_seconds=FAILURE_BOUND_SECONDS / 2)
        with patch.object(socket, "getaddrinfo", resolver):
            verdict = await verifier.verify(SYNTHETIC_USER)
        return verdict, socket_client

    async def test_an_administrator_is_verified_while_the_bulk_pool_is_full(self):
        await self.saturation.fill()
        verdict, socket_client = await self.verify([self.row()])
        self.assertIs(verdict, AdministratorVerdict.ADMINISTRATOR)
        self.assertEqual(socket_client.commands, [{"type": "config/auth/list"}])

    async def test_a_non_administrator_is_still_refused_under_bulk_load(self):
        await self.saturation.fill()
        verdict, _ = await self.verify([self.row(group_ids=["system-users"])])
        self.assertIs(verdict, AdministratorVerdict.NOT_ADMINISTRATOR)

    async def test_a_failed_lookup_still_fails_closed_under_bulk_load(self):
        await self.saturation.fill()

        def refused(*args, **kwargs):
            raise socket.gaierror(socket.EAI_NONAME, "synthetic resolver failure")

        verdict, _ = await self.verify([self.row()], resolver=refused)
        self.assertIs(verdict, AdministratorVerdict.LOOKUP_FAILED)


class PoolBoundTests(BulkExecutorCase):
    """G3. Mutant: ``max_workers=None`` (or any larger bound); fails."""

    async def test_the_bound_is_four_workers(self):
        self.assertEqual(bulk_executor.BULK_WORKERS, 4)
        self.assertEqual(bulk_executor.BULK_EXECUTOR.stats()["max_workers"], bulk_executor.BULK_WORKERS)

    async def test_a_burst_of_fifty_jobs_never_creates_more_threads_than_the_bound(self):
        self.saturation.queued = 50 - bulk_executor.BULK_WORKERS
        await self.saturation.fill()
        # ThreadPoolExecutor starts threads at submit, so every thread a
        # larger bound would make exists now.
        self.assertLessEqual(len(bulk_threads()), bulk_executor.BULK_WORKERS)
        self.assertEqual(self.saturation.running, bulk_executor.BULK_WORKERS)
        stats = bulk_executor.BULK_EXECUTOR.stats()
        self.assertEqual(stats["in_flight"], 50)
        await self.saturation.drain()
        self.assertLessEqual(len(self.saturation.threads), bulk_executor.BULK_WORKERS)
        self.assertLessEqual(self.saturation.peak, bulk_executor.BULK_WORKERS)
        self.assertEqual(bulk_executor.BULK_EXECUTOR.stats()["in_flight"], 0)

    async def test_stats_are_counts_only(self):
        await bulk_executor.run_bulk(lambda: None)
        stats = bulk_executor.BULK_EXECUTOR.stats()
        self.assertEqual(set(stats), {"max_workers", "in_flight", "submitted_total"})
        self.assertTrue(all(type(value) is int for value in stats.values()), stats)
        self.assertGreaterEqual(stats["submitted_total"], 1)


SYNTHETIC_VAR: contextvars.ContextVar[str] = contextvars.ContextVar("hamcp801_synthetic", default="unset")


class ContextCopyTests(BulkExecutorCase):
    """G4. Mutant: drop ``copy_context``; fails."""

    async def test_a_caller_context_variable_is_visible_inside_bulk_work(self):
        token = SYNTHETIC_VAR.set("caller-value")
        try:
            self.assertEqual(await bulk_executor.run_bulk(SYNTHETIC_VAR.get), "caller-value")
        finally:
            SYNTHETIC_VAR.reset(token)

    async def test_request_attribution_is_the_caller_request(self):
        telemetry, token = begin_request()
        try:
            seen = await bulk_executor.run_bulk(current_telemetry)
        finally:
            end_request(token)
        self.assertIs(seen, telemetry)

    async def test_bulk_work_cannot_change_the_caller_context(self):
        await bulk_executor.run_bulk(SYNTHETIC_VAR.set, "from-thread")
        self.assertEqual(SYNTHETIC_VAR.get(), "unset")

    async def test_arguments_and_exceptions_pass_through(self):
        self.assertEqual(await bulk_executor.run_bulk(divmod, 17, 5), (3, 2))
        self.assertEqual(await bulk_executor.run_bulk(int, "ff", base=16), 255)
        with self.assertRaises(ZeroDivisionError):
            await bulk_executor.run_bulk(divmod, 1, 0)


# Code-derived from the E1 design note's caller table (release/2.19.0 at
# 14469502): every bulk site and how many calls it has.
BULK_SITES = {
    # HAMCP-879: the scan for damaged records.
    "application.py": 1,
    "audit_baseline/capture_contracts.py": 1,
    "automation_runs/service.py": 1,
    "clients/logbook.py": 2,
    "dashboard_analysis/contracts.py": 1,
    "dependency/provider.py": 1,
    "dependency/yaml_sources.py": 2,
    "incident_logs/service.py": 3,
    "native_reads/service.py": 4,
    "providers/core_dashboard.py": 1,
    "search/config_files.py": 2,
    "search/engine.py": 2,
    "trace_snapshots/service.py": 7,
}
# Thread work allowed outside the bulk pool: the large Core frame parse
# (E1-C3) and the two governance-owned jobs (E1-C2), plus the pool itself.
EXECUTOR_ALLOWLIST = {
    ("bulk_executor.py", "ThreadPoolExecutor"): 1,
    # HAMCP-837: the one process pool.
    ("bulk_executor.py", "BulkExecutor"): 1,
    ("clients/websocket.py", "to_thread"): 1,
    ("governance/operational_lifecycle.py", "to_thread"): 1,
    ("governance/service.py", "to_thread"): 1,
}
EXECUTOR_NAMES = {"to_thread", "run_in_executor", "ThreadPoolExecutor", "ProcessPoolExecutor",
                  "set_default_executor", "Thread", "Timer", "start_new_thread"}
# Submodules too: ``from asyncio.threads import to_thread`` is the same call.
EXECUTOR_MODULES = {"asyncio", "asyncio.threads", "concurrent.futures", "concurrent.futures.thread",
                    "concurrent.futures.process", "threading", "_thread"}
# Only the server's start and stop drive the pool; everything else awaits
# ``run_bulk`` (which calls ``run``; the index reads counts for health).
POOL_CALLS = {
    ("application.py", "BULK_EXECUTOR.start"): 1,
    ("application.py", "BULK_EXECUTOR.shutdown"): 1,
    ("bulk_executor.py", "BULK_EXECUTOR.run"): 1,
    ("dependency/index.py", "BULK_EXECUTOR.stats"): 1,
}


def _called_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def package_sources() -> list[tuple[str, str]]:
    return [
        (path.relative_to(PACKAGE).as_posix(), path.read_text(encoding="utf-8"))
        for path in sorted(PACKAGE.rglob("*.py"))
    ]


def _last_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


def sweep(sources: list[tuple[str, str]] | None = None) -> tuple[Counter, Counter]:
    executor_calls: Counter = Counter()
    bulk_calls: Counter = Counter()
    for relative, text in package_sources() if sources is None else sources:
        tree = ast.parse(text, filename=relative)
        called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        # ``x`` in ``x.method(...)``: the only use of the pool the counts below see.
        receivers = {
            id(node.func.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        for node in ast.walk(tree):
            # HAMCP-837: a thread class or pool class handed on uncalled starts
            # threads too, and a pool (or its method) handed on is used unseen.
            if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
                reference = _last_name(node)
                if (reference in {"Thread", "BulkExecutor"} and id(node) not in called) or (
                    reference == "BULK_EXECUTOR" and id(node) not in receivers
                ):
                    executor_calls[(relative, f"reference:{reference}")] += 1
            if isinstance(node, ast.Call):
                name = _called_name(node)
                if name in EXECUTOR_NAMES or name == "BulkExecutor":
                    executor_calls[(relative, name)] += 1
                elif (
                    isinstance(node.func, ast.Attribute)
                    # Bare or qualified (``bulk_executor.BULK_EXECUTOR.run``).
                    and _last_name(node.func.value) == "BULK_EXECUTOR"
                ):
                    executor_calls[(relative, f"BULK_EXECUTOR.{node.func.attr}")] += 1
                elif name == "run_bulk" and relative != "bulk_executor.py":
                    bulk_calls[relative] += 1
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in {"BULK_EXECUTOR", "BulkExecutor"} and alias.asname:
                        # The pool under another name is not seen by the calls above.
                        executor_calls[(relative, f"alias:{alias.name}")] += 1
                if node.module not in EXECUTOR_MODULES:
                    continue
                for alias in node.names:
                    if alias.name in EXECUTOR_NAMES and relative != "bulk_executor.py":
                        # An aliased import would hide a call from the sweep.
                        executor_calls[(relative, f"import:{alias.name}")] += 1
    return executor_calls, bulk_calls


class StaticSweepTests(unittest.TestCase):
    """G5. Mutant: put ``asyncio.to_thread`` back at dependency/provider.py's
    membership build; both cases fail."""

    def test_thread_work_outside_the_bulk_pool_is_only_the_allowlist(self):
        executor_calls, _ = sweep()
        self.assertEqual(dict(executor_calls), {**EXECUTOR_ALLOWLIST, **POOL_CALLS})

    def found(self, source: str) -> dict:
        executor_calls, _ = sweep([("synthetic.py", source)])
        return dict(executor_calls)

    def test_an_aliased_pool_import_is_found(self):
        self.assertEqual(
            self.found("from .bulk_executor import BULK_EXECUTOR as pool\npool.run(f)\n"),
            {("synthetic.py", "alias:BULK_EXECUTOR"): 1},
        )

    def test_an_aliased_pool_class_import_is_found(self):
        self.assertEqual(
            self.found("from .bulk_executor import BulkExecutor as Pool\nPool()\n"),
            {("synthetic.py", "alias:BulkExecutor"): 1},
        )

    def test_a_pool_handed_on_is_found(self):
        for source in (
            "pool = BULK_EXECUTOR\n",
            "pool = bulk_executor.BULK_EXECUTOR\n",
            "fn = BULK_EXECUTOR.run\n",
            "fn = bulk_executor.BULK_EXECUTOR.run\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(
                    self.found(source), {("synthetic.py", "reference:BULK_EXECUTOR"): 1}
                )

    def test_an_uncalled_pool_class_reference_is_found(self):
        for source in ("cls = BulkExecutor\n", "cls = bulk_executor.BulkExecutor\n"):
            with self.subTest(source=source):
                self.assertEqual(
                    self.found(source), {("synthetic.py", "reference:BulkExecutor"): 1}
                )

    def test_a_qualified_pool_call_is_found(self):
        self.assertEqual(
            self.found("from . import bulk_executor\nbulk_executor.BULK_EXECUTOR.run(f)\n"),
            {("synthetic.py", "BULK_EXECUTOR.run"): 1},
        )

    def test_a_second_pool_is_found(self):
        for source in ("BulkExecutor()\n", "bulk_executor.BulkExecutor()\n"):
            with self.subTest(source=source):
                self.assertEqual(self.found(source), {("synthetic.py", "BulkExecutor"): 1})

    def test_an_uncalled_thread_reference_is_found(self):
        for source in ("factory = threading.Thread\n", "start(cls=Thread)\n"):
            with self.subTest(source=source):
                self.assertEqual(
                    self.found(source), {("synthetic.py", "reference:Thread"): 1}
                )
        # A call is counted once, as a call.
        self.assertEqual(
            self.found("threading.Thread(target=f)\n"), {("synthetic.py", "Thread"): 1}
        )

    def test_every_listed_bulk_site_uses_run_bulk(self):
        _, bulk_calls = sweep()
        self.assertEqual(dict(bulk_calls), BULK_SITES)
        self.assertEqual(sum(BULK_SITES.values()) + 3, 31)


class ShutdownTests(BulkExecutorCase):
    """G6. Mutants: remove the stop-time shutdown; drop ``cancel_futures``;
    let ``run_bulk`` reopen a closed pool. Each fails a case."""

    async def test_queued_work_is_cancelled_and_later_calls_refuse(self):
        self.saturation.queued = 2
        await self.saturation.fill()
        bulk_executor.BULK_EXECUTOR.shutdown()
        results = await self.saturation.drain()
        started = [r for r in results if isinstance(r, str)]
        cancelled = [r for r in results if isinstance(r, asyncio.CancelledError)]
        self.assertEqual(len(started), bulk_executor.BULK_WORKERS)
        self.assertEqual(len(cancelled), 2)
        with self.assertRaises(bulk_executor.BulkExecutorClosed):
            await bulk_executor.run_bulk(lambda: None)
        # In-flight work finished in its thread; the threads then exit.
        for thread in bulk_threads():
            thread.join(FAILURE_BOUND_SECONDS)
        self.assertEqual(bulk_threads(), [])

    async def test_a_closed_pool_never_falls_back_to_the_default_executor(self):
        bulk_executor.BULK_EXECUTOR.shutdown()
        ran = threading.Event()
        submitted = bulk_executor.BULK_EXECUTOR.stats()["submitted_total"]
        with self.assertRaises(bulk_executor.BulkExecutorClosed):
            await bulk_executor.run_bulk(ran.set)
        self.assertFalse(ran.is_set())
        stats = bulk_executor.BULK_EXECUTOR.stats()
        self.assertEqual((stats["submitted_total"], stats["in_flight"]), (submitted, 0))

    async def test_the_application_starts_the_pool_and_shuts_it_down_at_stop(self):
        from tests import test_hamcp097_incremental_health as h097

        events = []
        pool = bulk_executor.BULK_EXECUTOR
        with patch.object(pool, "start", side_effect=lambda: events.append("start")), \
                patch.object(pool, "shutdown", side_effect=lambda: events.append("shutdown")):
            self.configured = h097.ServeLaunchTests.configured
            await h097.ServeLaunchTests.serve(self, object())
        self.assertEqual(events, ["start", "shutdown"])

    async def _serve_failing(self, failure: Exception, **patches) -> list[str]:
        from ha_mcp_engineering import application
        from tests import test_hamcp097_incremental_health as h097

        events = []
        pool = bulk_executor.BULK_EXECUTOR
        with patch.object(pool, "start", side_effect=lambda: events.append("start")), \
                patch.object(pool, "shutdown", side_effect=lambda: events.append("shutdown")):
            with self.assertRaises(type(failure)) as raised:
                if "create_application" in patches:
                    with patch.object(application, "create_application", side_effect=failure):
                        await asyncio.wait_for(
                            application._serve(h097.ServeLaunchTests.configured()), FAILURE_BOUND_SECONDS
                        )
                else:
                    self.configured = h097.ServeLaunchTests.configured
                    with patch.object(application.DEPENDENCY_ANALYSIS, "shutdown", side_effect=failure):
                        await h097.ServeLaunchTests.serve(self, object())
            self.assertIs(raised.exception, failure)
        return events

    async def test_a_failed_start_still_closes_the_pool(self):
        # R1-05. Mutant: shut the pool down only after a clean listener stop.
        events = await self._serve_failing(RuntimeError("synthetic store load failure"), create_application=True)
        self.assertEqual(events, ["start", "shutdown"])

    async def test_a_failed_teardown_step_still_closes_the_pool(self):
        # R1-05. Mutant: put the shutdown back after the dependency teardown.
        events = await self._serve_failing(RuntimeError("synthetic teardown failure"))
        self.assertEqual(events, ["start", "shutdown"])


class InFlightAccountingTests(BulkExecutorCase):
    """R1-04. ``in_flight`` counts work the pool holds, not awaiting callers:
    a cancelled caller whose job already runs keeps its slot counted until the
    thread returns. Mutant: decrement when the caller's await ends; fails."""

    async def _until(self, predicate) -> None:
        async with asyncio.timeout(FAILURE_BOUND_SECONDS):
            while not predicate():
                await asyncio.sleep(0.005)

    async def test_a_cancelled_caller_keeps_a_running_job_counted_until_its_thread_returns(self):
        started = threading.Event()
        release = threading.Event()

        def job():
            started.set()
            release.wait(FAILURE_BOUND_SECONDS)

        task = asyncio.ensure_future(bulk_executor.run_bulk(job))
        await self._until(started.is_set)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(bulk_executor.BULK_EXECUTOR.stats()["in_flight"], 1)
        release.set()
        await self._until(lambda: bulk_executor.BULK_EXECUTOR.stats()["in_flight"] == 0)

    async def test_a_cancelled_queued_job_never_runs_and_frees_its_count(self):
        self.saturation.queued = 0
        await self.saturation.fill()
        ran = threading.Event()
        task = asyncio.ensure_future(bulk_executor.run_bulk(ran.set))
        await self._until(lambda: bulk_executor.BULK_EXECUTOR.stats()["in_flight"] == bulk_executor.BULK_WORKERS + 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await self._until(lambda: bulk_executor.BULK_EXECUTOR.stats()["in_flight"] == bulk_executor.BULK_WORKERS)
        await self.saturation.drain()
        self.assertFalse(ran.is_set())
        self.assertEqual(bulk_executor.BULK_EXECUTOR.stats()["in_flight"], 0)

    async def test_a_stop_racing_a_submit_never_surfaces_a_bare_runtime_error(self):
        # A stop from another thread lands while ``run`` submits. Submitting
        # under the pool lock makes the stop wait; the caller then sees its
        # result or the stop's cancellation, never the pool's own
        # "cannot schedule new futures" error. Mutant: submit outside the lock.
        pool = bulk_executor.BULK_EXECUTOR
        held: list[bool] = []
        racers: list[threading.Thread] = []

        class RacingPool(ThreadPoolExecutor):
            def submit(self, *args, **kwargs):
                held.append(pool._lock.locked())
                racer = threading.Thread(target=pool.shutdown, name="hamcp801-synthetic-stop")
                racer.start()
                racers.append(racer)
                if not held[-1]:
                    racer.join(FAILURE_BOUND_SECONDS)
                return super().submit(*args, **kwargs)

        pool.shutdown()
        pool.start()
        with patch.object(bulk_executor, "ThreadPoolExecutor", RacingPool):
            try:
                outcome = await bulk_executor.run_bulk(divmod, 17, 5)
            except asyncio.CancelledError as cancelled:
                outcome = cancelled
            except RuntimeError as failure:
                outcome = failure
        for racer in racers:
            racer.join(FAILURE_BOUND_SECONDS)
        self.assertEqual(held, [True])
        self.assertTrue(
            outcome == (3, 2) or isinstance(outcome, asyncio.CancelledError),
            repr(outcome),
        )
        await self._until(lambda: pool.stats()["in_flight"] == 0)
        with self.assertRaises(bulk_executor.BulkExecutorClosed):
            await bulk_executor.run_bulk(lambda: None)


class AbandonedOptionsReadTests(BulkExecutorCase):
    """The YAML options read cannot be stopped once it starts: a timeout leaves
    its thread holding a bulk slot. Each such read is counted for the profile;
    a read still queued when it times out is cancelled and not counted.
    Mutants: never count; count every timeout (queued too). Each fails a case."""

    # The read is meant to time out; no assertion reads the clock. The started
    # case allows the idle pool ample time to start its thread first.
    TIMEOUT = 0.05
    STARTED_TIMEOUT = 1.0

    async def test_a_started_read_that_times_out_is_counted(self):
        from ha_mcp_engineering.dependency.yaml_sources import _read_options

        began = threading.Event()
        release = threading.Event()

        def blocked():
            began.set()
            release.wait(FAILURE_BOUND_SECONDS)

        abandoned = Counter()
        try:
            result = await _read_options(blocked, self.STARTED_TIMEOUT, abandoned)
        finally:
            release.set()
        self.assertEqual((result.status, result.cause), ("failed", "timeout"))
        self.assertTrue(began.is_set())
        self.assertEqual(abandoned["options_reads_abandoned"], 1)

    async def test_a_queued_read_that_times_out_is_cancelled_not_counted(self):
        from ha_mcp_engineering.dependency.yaml_sources import _read_options

        self.saturation.queued = 0
        await self.saturation.fill()
        ran = threading.Event()
        abandoned = Counter()
        result = await _read_options(ran.set, self.TIMEOUT, abandoned)
        self.assertEqual((result.status, result.cause), ("failed", "timeout"))
        self.saturation.release.set()
        await asyncio.gather(*self.saturation.tasks, return_exceptions=True)
        self.assertFalse(ran.is_set())
        self.assertEqual(abandoned["options_reads_abandoned"], 0)

    async def test_a_started_read_whose_caller_is_cancelled_is_counted(self):
        # HAMCP-837: an external cancellation abandons the thread as a timeout does.
        from ha_mcp_engineering.dependency.yaml_sources import _read_options

        began = threading.Event()
        release = threading.Event()

        def blocked():
            began.set()
            release.wait(FAILURE_BOUND_SECONDS)

        abandoned = Counter()
        task = asyncio.create_task(
            _read_options(blocked, FAILURE_BOUND_SECONDS * 2, abandoned))
        try:
            async with asyncio.timeout(FAILURE_BOUND_SECONDS):
                while not began.is_set():
                    await asyncio.sleep(0.005)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            release.set()
        self.assertEqual(abandoned["options_reads_abandoned"], 1)

    async def test_a_cancelled_read_its_worker_reaches_later_never_starts(self):
        # HAMCP-837. Mutant: re-raise without marking the job timed out.
        from ha_mcp_engineering.dependency import yaml_sources

        claimed = []

        async def held(call):
            claimed.append(call)
            await asyncio.Event().wait()

        ran = threading.Event()
        abandoned = Counter()
        with patch.object(yaml_sources, "run_bulk", held):
            task = asyncio.create_task(yaml_sources._read_options(
                ran.set, FAILURE_BOUND_SECONDS * 2, abandoned))
            async with asyncio.timeout(FAILURE_BOUND_SECONDS):
                while not claimed:
                    await asyncio.sleep(0.005)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIsNone(claimed[0]())
        self.assertFalse(ran.is_set())
        self.assertEqual(abandoned["options_reads_abandoned"], 0)

    async def test_a_read_its_worker_reaches_after_the_timeout_never_starts(self):
        # R1-07: a worker can claim the job just as the timeout cancels it. If
        # the read then started, it would hold a slot uncounted; it must not
        # start. Mutant: start the read without checking the timeout; fails.
        from ha_mcp_engineering.dependency import yaml_sources

        claimed = []

        async def held(call):
            claimed.append(call)
            await asyncio.Event().wait()

        ran = threading.Event()
        abandoned = Counter()
        with patch.object(yaml_sources, "run_bulk", held):
            result = await yaml_sources._read_options(ran.set, self.TIMEOUT, abandoned)
        self.assertEqual((result.status, result.cause), ("failed", "timeout"))
        self.assertEqual(len(claimed), 1)
        self.assertIsNone(claimed[0]())
        self.assertFalse(ran.is_set())
        self.assertEqual(abandoned["options_reads_abandoned"], 0)


def tearDownModule():
    # HAMCP-288 / HAMCP-726: the _serve tests build the application, which
    # installs the process-wide secret-path redaction and known-secret set;
    # reset both so they do not leak into another module in the same process.
    from ha_mcp_engineering import secret_paths as _hamcp288_secret_paths
    from ha_mcp_engineering import secret_set as _hamcp726_secret_set

    _hamcp288_secret_paths.reset()
    _hamcp726_secret_set.reset()


if __name__ == "__main__":
    unittest.main()
