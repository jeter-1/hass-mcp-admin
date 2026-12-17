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
        with self.assertRaises(ZeroDivisionError):
            await bulk_executor.run_bulk(divmod, 1, 0)


# Code-derived from the E1 design note's caller table (release/2.19.0 at
# 14469502): every bulk site and how many calls it has.
BULK_SITES = {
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
    ("bulk_executor.py", "run_in_executor"): 1,
    ("clients/websocket.py", "to_thread"): 1,
    ("governance/operational_lifecycle.py", "to_thread"): 1,
    ("governance/service.py", "to_thread"): 1,
}
EXECUTOR_NAMES = {"to_thread", "run_in_executor", "ThreadPoolExecutor", "ProcessPoolExecutor",
                  "set_default_executor"}


def _called_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def sweep() -> tuple[Counter, Counter]:
    executor_calls: Counter = Counter()
    bulk_calls: Counter = Counter()
    for path in sorted(PACKAGE.rglob("*.py")):
        relative = path.relative_to(PACKAGE).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=relative)):
            if isinstance(node, ast.Call):
                name = _called_name(node)
                if name in EXECUTOR_NAMES:
                    executor_calls[(relative, name)] += 1
                elif name == "run_bulk" and relative != "bulk_executor.py":
                    bulk_calls[relative] += 1
            elif isinstance(node, ast.ImportFrom) and node.module in {"asyncio", "concurrent.futures"}:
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
        self.assertEqual(dict(executor_calls), EXECUTOR_ALLOWLIST)

    def test_every_listed_bulk_site_uses_run_bulk(self):
        _, bulk_calls = sweep()
        self.assertEqual(dict(bulk_calls), BULK_SITES)
        self.assertEqual(sum(BULK_SITES.values()) + 3, 30)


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
        with self.assertRaises(bulk_executor.BulkExecutorClosed):
            await bulk_executor.run_bulk(ran.set)
        self.assertFalse(ran.is_set())

    async def test_the_application_starts_the_pool_and_shuts_it_down_at_stop(self):
        from tests import test_hamcp097_incremental_health as h097

        events = []
        pool = bulk_executor.BULK_EXECUTOR
        with patch.object(pool, "start", side_effect=lambda: events.append("start")), \
                patch.object(pool, "shutdown", side_effect=lambda: events.append("shutdown")):
            self.configured = h097.ServeLaunchTests.configured
            await h097.ServeLaunchTests.serve(self, object())
        self.assertEqual(events, ["start", "shutdown"])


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


if __name__ == "__main__":
    unittest.main()
