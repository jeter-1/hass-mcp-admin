"""HAMCP-277: the dashboard scan reads the household's dashboards within its budget.

Live (beta.55) the dependency index read 0 of 6 dashboards: the
``DASHBOARD_SCAN_SECONDS`` clock started with the build and the reads ran
concurrently with, and waited behind, the build's other sources. These tests
prove:

* the dashboard phase starts after the other sources, so a slow earlier phase
  that holds a shared resource does not spend its budget;
* six dashboards at realistic latencies are all read inside the budget, and
  their dashboard-only references reach entity_dependency_analysis,
  change_impact_analysis and the HAMCP-270 plan disclosure;
* an oversized dashboard is reported exactly as ``too_large`` and the other
  five are still read; dashboards that hang are timed out per read and cannot
  starve the rest;
* when the budget truly runs out, the dashboards that fit are read and the
  rest are named ``not_attempted_budget``; the source is partial, never
  complete, and the first warning carries "Dashboards read: N of M listed;
  F not read" (HAMCP-430: F counts every listed dashboard not read and not
  limited; the line is unchanged when F is 0);
* named paths are screened and bounded, the read order is fixed, and the
  diagnostic store never changes a plan's bindings, risk or policy;
* (round 1) no read enters the reader at or after the phase deadline, even
  when it was scheduled before the deadline and waited behind other work, and
  a read's own allowance is the remainder when it runs, not when it queued;
* (round 1) a listed dashboard beyond the 50-read limit is named
  ``not_attempted_limit``, never dropped, so the first line counts every
  listed dashboard, and a truncated inventory is reported as "at least".

Every value is synthetic. No live dependency is used.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.dependency import global_sources as g  # noqa: E402
from ha_mcp_engineering.dependency.service import EntityDependencyAnalysisService  # noqa: E402
from ha_mcp_engineering.governance import global_reference_disclosure as grd  # noqa: E402
from ha_mcp_engineering.impact.provider import DirectHaImpactProvider  # noqa: E402
from ha_mcp_engineering.impact.service import ChangeImpactAnalysisService  # noqa: E402

from tests import test_hamcp227_global_sources as t227  # noqa: E402
from tests import test_hamcp270_global_reference_disclosure as t270  # noqa: E402
from tests.support.work_count import run_virtual  # noqa: E402


SECRET = t227.SECRET
# Six storage-mode dashboards, the live count; "synthetic-admin" is the large one.
PATHS = ("synthetic-acceptance", "synthetic-admin", "synthetic-health",
         "synthetic-main", "synthetic-map", "synthetic-tablet")
OVERSIZED = "synthetic-admin"


def only(path: str) -> str:
    return "light.synthetic_only_" + path.removeprefix("synthetic-")


DOCUMENTS = {path: {"views": [{"cards": [{"type": "tile", "entity": only(path)}]}]} for path in PATHS}
# Measured live: one list through the upstream gateway took about 0.4 s. A read
# is a fresh analysis session plus get_dashboard; 0.8 s is the fixture value,
# 1.5 s before the oversized body is refused at the streaming bound.
LIST_SECONDS = 0.4
READ_SECONDS = 0.8
OVERSIZED_SECONDS = 1.5


class LatencyReader(t227.FakeReader):
    """List and read latencies; a hanging read never returns.

    Latencies are loop sleeps, so under ``run_virtual`` they cost no real time
    and are exact. With ``clock`` (a ``t227.FakeClock``) each latency instead
    advances that clock and yields once: the latencies then add up in order,
    whatever the concurrency.
    """

    def __init__(self, documents=DOCUMENTS, *, read_seconds=None, hang=(), core=None,
                 core_seconds=0.0, clock=None, **kwargs):
        kwargs.setdefault("listed", sorted(documents))
        super().__init__(documents, **kwargs)
        self.read_seconds = dict(read_seconds or {})
        self.hang = set(hang)
        self.core, self.core_seconds = core, core_seconds
        self.clock = clock
        self.opened_at: float | None = None
        self.started: list[str] = []
        self.cancelled: list[str] = []

    def now(self):
        return self.clock() if self.clock is not None else asyncio.get_running_loop().time()

    async def pause(self, seconds):
        if self.clock is None:
            await asyncio.sleep(seconds)
        else:
            self.clock.now += seconds
            await asyncio.sleep(0)

    @asynccontextmanager
    async def session(self):
        self.opened_at = self.now()
        yield self

    async def list(self, limit):
        await self.pause(LIST_SECONDS)
        return await super().list(limit)

    async def read(self, path):
        self.started.append(path)
        try:
            if path in self.hang:
                await asyncio.Event().wait()
            await self.pause(self.read_seconds.get(path, READ_SECONDS))
            if self.core is not None:
                # The Home Assistant side of the read waits for the shared core.
                async with self.core:
                    await self.pause(self.core_seconds)
        except asyncio.CancelledError:
            self.cancelled.append(path)
            raise
        return await super().read(path)


def collect_until(reader):
    """``(result, loop time at return)``: the collection on a virtual-time loop.

    HAMCP-784c: the collector reads the loop's clock, so every duration it
    reports, and the time it returns, are exact sums of the fixture latencies
    and timers, on any host.
    """
    async def main():
        loop = asyncio.get_running_loop()
        result = await g.collect_dashboard_sources(reader, secret=SECRET, clock=loop.time)
        return result, loop.time()
    return run_virtual(main)


def collect(reader):
    return collect_until(reader)[0]


def outcomes(result, outcome):
    return sorted(path for path, value in result["outcomes"].items() if value == outcome)


class CollectorOutcomeTests(unittest.TestCase):
    """The collector alone: exact per-dashboard outcomes inside the budget."""

    def assert_named(self, result, outcome, paths):
        self.assertEqual(outcomes(result, outcome), sorted(paths))
        if paths and outcome != "read":
            self.assertIn(f"Dashboards {outcome}: " + ", ".join(sorted(paths)),
                          result["coverage"].warnings)

    def test_six_dashboards_at_realistic_latencies_are_all_read(self):
        reader = LatencyReader()
        result = collect(reader)
        self.assertEqual(result["outcomes"], {path: "read" for path in PATHS})
        self.assertEqual(result["coverage"].warnings[0], "Dashboards read: 6 of 6 listed")
        # Without lovelace in the list the source stays partial, and says why.
        self.assertEqual(t227.errors(result), {"dashboard_default_not_listed": 1})
        self.assertEqual(result["coverage"].completeness, "partial")
        self.assertEqual({item.target_entity_id for item in result["findings"]},
                         {only(path) for path in PATHS})
        self.assertEqual(result["profile"]["outcome_counts"], {"read": 6})
        # The list, then four reads at once and the last two: 2.0 s of the 6 s budget.
        self.assertEqual(g.DASHBOARD_READ_CONCURRENCY, 4)
        self.assertAlmostEqual(result["coverage"].duration_ms,
                               (LIST_SECONDS + 2 * READ_SECONDS) * 1000, places=6)
        self.assertEqual(reader.cancelled, [])

    def test_every_dashboard_read_with_lovelace_listed_is_complete(self):
        documents = {**DOCUMENTS, "lovelace": t227.DEFAULT_DASHBOARD}
        result = collect(LatencyReader(documents))
        self.assertEqual(result["coverage"].completeness, "complete")
        self.assertEqual(t227.errors(result), {})
        self.assertEqual(result["coverage"].warnings, ["Dashboards read: 7 of 7 listed"])
        self.assertEqual(set(result["outcomes"].values()), {"read"})

    def test_an_oversized_dashboard_is_too_large_and_the_other_five_are_read(self):
        reader = LatencyReader(read_seconds={OVERSIZED: OVERSIZED_SECONDS},
                               failures={OVERSIZED: "response_limit"})
        result = collect(reader)
        self.assertEqual(result["coverage"].completeness, "partial")
        self.assertEqual(result["coverage"].warnings[0], "Dashboards read: 5 of 6 listed; 1 not read")
        self.assert_named(result, "read", [path for path in PATHS if path != OVERSIZED])
        self.assert_named(result, "too_large", [OVERSIZED])
        self.assertEqual(t227.errors(result), {"dashboard_default_not_listed": 1,
                                               "dashboard_read_response_limit": 1})
        self.assertEqual([(t.source_id, t.reason_code) for t in result["terminals"]],
                         [(OVERSIZED, "dashboard_document_limit_exceeded")])
        self.assertNotIn(only(OVERSIZED), {item.target_entity_id for item in result["findings"]})
        self.assertEqual(len(result["findings"]), 5)

    def test_hanging_dashboards_time_out_per_read_and_cannot_starve_the_rest(self):
        # The first four in read order fill every worker and never answer.
        hanging = sorted(PATHS)[:g.DASHBOARD_READ_CONCURRENCY]
        reader = LatencyReader(hang=hanging)
        result = collect(reader)
        self.assert_named(result, "timed_out", hanging)
        self.assert_named(result, "read", sorted(PATHS)[g.DASHBOARD_READ_CONCURRENCY:])
        self.assertEqual(sorted(reader.cancelled), hanging)
        self.assertEqual(result["coverage"].warnings[0], "Dashboards read: 2 of 6 listed; 4 not read")
        # The per-read bound, not the phase budget, stopped them.
        self.assertEqual(t227.errors(result), {"dashboard_default_not_listed": 1,
                                               "dashboard_read_timeout": len(hanging)})
        self.assertEqual(result["terminals"], [])
        # Exactly: the list, the four hanging reads cut at their own
        # DASHBOARD_READ_SECONDS, then the last two reads (4.2 s of 6 s).
        self.assertAlmostEqual(result["coverage"].duration_ms,
                               (LIST_SECONDS + g.DASHBOARD_READ_SECONDS + READ_SECONDS) * 1000,
                               places=6)

    def test_a_transport_timeout_and_a_failure_are_named_exactly(self):
        reader = LatencyReader(failures={"synthetic-map": "timeout", "synthetic-main": "upstream_unavailable",
                                         "synthetic-tablet": RuntimeError("synthetic parse failure")})
        result = collect(reader)
        self.assert_named(result, "timed_out", ["synthetic-map"])
        self.assert_named(result, "failed", ["synthetic-main", "synthetic-tablet"])
        self.assertEqual(result["coverage"].warnings[0], "Dashboards read: 3 of 6 listed; 3 not read")
        self.assertEqual(result["profile"]["outcome_counts"],
                         {"read": 3, "timed_out": 1, "failed": 2})

    def test_when_the_budget_runs_out_the_rest_are_not_attempted_budget(self):
        # A serialized upstream: one read at a time, each 2 s of the 6 s budget.
        clock, sleep = t227.FakeClock(), t227.ControlledSleep()
        reader = t227.BudgetReader(DOCUMENTS, clock, read_cost=2.0, listed=sorted(PATHS))
        with patch.object(g, "DASHBOARD_READ_CONCURRENCY", 1):
            result = t227.collect_budget(reader, clock, sleep)
        fit = sorted(PATHS)[:3]
        self.assertEqual(reader.reads, fit)
        self.assert_named(result, "read", fit)
        self.assert_named(result, "not_attempted_budget", sorted(PATHS)[3:])
        self.assertEqual(result["coverage"].completeness, "partial")
        self.assertEqual(result["coverage"].warnings[0], "Dashboards read: 3 of 6 listed; 3 not read")
        self.assertEqual(t227.errors(result), {"dashboard_default_not_listed": 1,
                                               "dashboard_not_read": 3,
                                               "dashboard_scan_budget_exhausted": 1})
        self.assertIn(("dependency_provider", "dashboard_scan_budget_exhausted"),
                      [(t.source_id, t.reason_code) for t in result["terminals"]])

    def test_a_read_cut_by_the_phase_deadline_is_timed_out_and_exhausts_the_budget(self):
        # Two hanging reads start with under DASHBOARD_READ_SECONDS left.
        reader = LatencyReader(hang=["synthetic-acceptance", "synthetic-admin"])
        budget = LIST_SECONDS + 1.0
        with patch.object(g, "DASHBOARD_SCAN_SECONDS", budget), \
                patch.object(g, "DASHBOARD_READ_CONCURRENCY", 2):
            result, returned_at = collect_until(reader)
        # The reads were cut at the phase deadline (1.0 s allowance, not
        # DASHBOARD_READ_SECONDS), and the collection returned right there.
        self.assertAlmostEqual(returned_at, budget, places=9)
        self.assertAlmostEqual(result["coverage"].duration_ms, budget * 1000, places=6)
        self.assert_named(result, "timed_out", ["synthetic-acceptance", "synthetic-admin"])
        self.assert_named(result, "not_attempted_budget", sorted(PATHS)[2:])
        self.assertEqual(result["coverage"].warnings[0], "Dashboards read: 0 of 6 listed; 6 not read")
        self.assertEqual(t227.errors(result), {"dashboard_default_not_listed": 1,
                                               "dashboard_not_read": 4,
                                               "dashboard_read_timeout": 2,
                                               "dashboard_scan_budget_exhausted": 1})
        self.assertEqual(result["coverage"].completeness, "partial")

    def test_last_reads_capped_by_the_phase_deadline_exhaust_the_budget_without_the_watchdog(self):
        # Under DASHBOARD_READ_SECONDS is left when the last two reads start,
        # so their own timers are the phase remainder. Those timers fire, the
        # watchdog never does, and the budget is still reported exhausted.
        clock = t227.FakeClock()
        timers: list[tuple[float, asyncio.Event]] = []

        async def sleep(seconds):
            # Per-read timers fire once the clock reaches the deadline; the
            # watchdog (the full phase budget) never does.
            event = asyncio.Event()
            timers.append((seconds, event))
            if seconds < g.DASHBOARD_SCAN_SECONDS and clock.now >= g.DASHBOARD_SCAN_SECONDS:
                event.set()
            await event.wait()

        remaining = g.DASHBOARD_READ_SECONDS - 1.0
        documents = {"lovelace": t227.DEFAULT_DASHBOARD, "synthetic-main": DOCUMENTS["synthetic-main"]}

        def on_hang(_):
            if len(reader.reads) == len(documents):
                clock.now = g.DASHBOARD_SCAN_SECONDS
                for seconds, event in timers:
                    if seconds < g.DASHBOARD_SCAN_SECONDS:
                        event.set()

        reader = t227.BudgetReader(documents, clock, list_cost=g.DASHBOARD_SCAN_SECONDS - remaining,
                                   hang_reads=True, on_hang=on_hang)
        result = t227.collect_budget(reader, clock, sleep)
        self.assertEqual(sorted(seconds for seconds, _ in timers),
                         [remaining, remaining, g.DASHBOARD_SCAN_SECONDS])
        self.assertEqual(result["outcomes"], {path: "timed_out" for path in documents})
        self.assertEqual(t227.errors(result), {"dashboard_read_timeout": 2,
                                               "dashboard_scan_budget_exhausted": 1})
        self.assertIn(("dependency_provider", "dashboard_scan_budget_exhausted"),
                      [(t.source_id, t.reason_code) for t in result["terminals"]])
        self.assertEqual(result["coverage"].completeness, "partial")

    def test_a_retired_authority_names_the_rest_not_attempted_authority(self):
        reader = t227.FakeReader(DOCUMENTS, current=False)
        result = collect(reader)
        self.assertEqual(reader.reads, [])
        self.assert_named(result, "not_attempted_authority", PATHS)
        self.assertEqual(t227.errors(result), {"dashboard_default_not_listed": 1,
                                               "dashboard_not_read": 6})
        self.assertEqual(result["coverage"].completeness, "partial")

    def test_reads_follow_a_fixed_sorted_order(self):
        reader = t227.FakeReader(DOCUMENTS, listed=list(reversed(PATHS)))
        with patch.object(g, "DASHBOARD_READ_CONCURRENCY", 1):
            result = collect(reader)
        self.assertEqual(reader.reads, sorted(PATHS))
        self.assertEqual(list(result["outcomes"]), sorted(PATHS))

    def test_named_paths_are_screened_and_bounded_but_the_count_stays_exact(self):
        paths = [f"synthetic-{index:02d}" for index in range(13)] + [f"synthetic-{SECRET}"]
        reader = t227.FakeReader({path: DOCUMENTS[PATHS[0]] for path in paths},
                                 failures={path: "upstream_unavailable" for path in paths})
        result = collect(reader)
        self.assertEqual(result["coverage"].warnings[0], f"Dashboards read: 0 of {len(paths)} listed; {len(paths)} not read")
        line = next(item for item in result["coverage"].warnings if item.startswith("Dashboards failed: "))
        self.assertEqual(line, "Dashboards failed: " + ", ".join(paths[:g.MAX_DASHBOARD_OUTCOME_PATHS])
                         + ", and 4 others")
        self.assertFalse(any(SECRET in item for item in result["coverage"].warnings))
        self.assertEqual(result["profile"]["outcome_counts"], {"failed": len(paths)})

    def test_one_other_and_withheld_only_paths_read_exactly(self):
        self.assertEqual(g._outcome_warning("failed", [f"x-{i}" for i in range(11)], ""),
                         "Dashboards failed: " + ", ".join(f"x-{i}" for i in range(10)) + ", and 1 other")
        self.assertEqual(g._outcome_warning("failed", [f"a-{SECRET}"], SECRET),
                         "Dashboards failed: none shown, and 1 other")

    def test_every_listed_dashboard_has_exactly_one_known_outcome(self):
        reader = LatencyReader(read_seconds={OVERSIZED: OVERSIZED_SECONDS},
                               failures={OVERSIZED: "response_limit"}, hang=["synthetic-map"])
        result = collect(reader)
        self.assertEqual(sorted(result["outcomes"]), sorted(PATHS))
        self.assertTrue(set(result["outcomes"].values()) <= set(g.DASHBOARD_OUTCOMES))
        self.assertEqual(sum(result["profile"]["outcome_counts"].values()), len(PATHS))


class EnteringReader(t227.BudgetReader):
    """Records the simulated time at which each read actually enters the reader."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.entered: list[tuple[str, float]] = []

    async def read(self, path):
        self.entered.append((path, self.clock.now))
        return await super().read(path)


def reconcile(test, result, *, read, denominator, omitted=0, bounded=False, unread=0):
    """The first line, the outcomes, the counts and the errors tell one story."""

    counts = result["profile"]["outcome_counts"]
    first = result["coverage"].warnings[0]
    expected = (f"Dashboards read: {read} of at least {denominator} (inventory truncated)"
                if bounded else f"Dashboards read: {read} of {denominator} listed")
    if omitted:
        expected += f"; {omitted} not attempted ({g.MAX_DEPENDENCY_DASHBOARDS}-read limit)"
    if unread:
        # HAMCP-430: each listed dashboard neither read nor limited is counted.
        expected += f"; {unread} not read"
    test.assertEqual(first, expected)
    test.assertLessEqual(len(first), grd.MAX_REASON)
    test.assertEqual(len(result["outcomes"]), denominator)
    test.assertEqual(sum(counts.values()), denominator)
    test.assertEqual(counts.get("read", 0), read)
    test.assertEqual(result["profile"]["successful_documents"], read)
    test.assertEqual(counts.get("not_attempted_limit", 0), omitted)
    test.assertEqual(t227.errors(result).get("dashboard_not_read_inventory_limit", 0), omitted)
    test.assertLessEqual(result["profile"]["read_attempts"], g.MAX_DEPENDENCY_DASHBOARDS)
    # HAMCP-270 shows exactly this first line as the plan's dashboard reason.
    diagnostics = asyncio.run(g.collect_global_sources(
        [], [], registry_complete=True, secret=SECRET, dashboards=result))
    block = grd.disclose(lambda: SimpleNamespace(global_sources=diagnostics, generation=1), [])
    if result["coverage"].completeness == "complete":
        test.assertNotIn("dashboard", block.get("reasons", {}))
    else:
        test.assertEqual(block["reasons"]["dashboard"], expected)


class ReadStartDeadlineTests(unittest.TestCase):
    """R1-M1: the deadline is checked when a read runs, not when it was queued."""

    DOCUMENTS = t227.DashboardBudgetTests.DOCUMENTS

    def collect_entering(self, read_cost):
        clock, sleep = t227.FakeClock(), t227.ControlledSleep()
        reader = EnteringReader(self.DOCUMENTS, clock, read_cost=read_cost)
        return reader, sleep, t227.collect_budget(reader, clock, sleep)

    def test_a_read_queued_before_the_deadline_never_enters_the_reader_after_it(self):
        # Every worker queues a read at t=0; each read moves the clock 2.1 s.
        # Round 0 entered the reader at 0, 2.1, 4.2 and 6.3 s (6.3 is past
        # the 6.0 s deadline); now the fourth read is never started.
        reader, sleep, result = self.collect_entering(2.1)
        times = [at for _, at in reader.entered]
        self.assertEqual(len(times), 3)
        for expected, at in zip((0.0, 2.1, 4.2), times):
            self.assertAlmostEqual(at, expected)
        self.assertTrue(all(at < g.DASHBOARD_SCAN_SECONDS for at in times), times)
        late = sorted(self.DOCUMENTS)[3]
        self.assertNotIn(late, reader.reads)
        self.assertEqual(result["outcomes"][late], "not_attempted_budget")
        self.assertEqual(result["profile"]["read_attempts"], 3)
        self.assertEqual(outcomes(result, "read"), sorted(self.DOCUMENTS)[:3])
        self.assertEqual(outcomes(result, "not_attempted_budget"), sorted(self.DOCUMENTS)[3:])
        self.assertEqual(t227.errors(result), {"dashboard_not_read": len(self.DOCUMENTS) - 3,
                                               "dashboard_scan_budget_exhausted": 1})
        self.assertEqual(result["coverage"].warnings[0], f"Dashboards read: 3 of {len(self.DOCUMENTS)} listed; 5 not read")
        # The allowance is the remainder when the read ran: 6.0 - 4.2 s for
        # the third, not the 3.0 s that was left when it was queued at t=0.
        timers = sorted(sleep.durations)
        self.assertEqual(len(timers), 4)
        self.assertAlmostEqual(timers[0], g.DASHBOARD_SCAN_SECONDS - 4.2)
        self.assertEqual(timers[1:], [g.DASHBOARD_READ_SECONDS, g.DASHBOARD_READ_SECONDS,
                                      g.DASHBOARD_SCAN_SECONDS])

    def test_a_read_that_would_start_exactly_at_the_deadline_is_not_started(self):
        # Entries at 0, 2 and 4 s; the fourth would enter at exactly 6.0 s.
        reader, _, result = self.collect_entering(2.0)
        self.assertEqual([at for _, at in reader.entered], [0.0, 2.0, 4.0])
        self.assertEqual(result["outcomes"][sorted(self.DOCUMENTS)[3]], "not_attempted_budget")
        self.assertEqual(result["profile"]["read_attempts"], 3)

    def test_the_last_queued_read_left_unstarted_still_reports_the_budget(self):
        # Four dashboards, four workers: the fourth read is the last queued
        # item, so no later worker check sees the expired deadline. The read
        # itself must record that the budget, not a failure, stopped it.
        documents = dict(sorted(self.DOCUMENTS.items())[:g.DASHBOARD_READ_CONCURRENCY])
        clock, sleep = t227.FakeClock(), t227.ControlledSleep()
        reader = EnteringReader(documents, clock, read_cost=2.1)
        result = t227.collect_budget(reader, clock, sleep)
        last = sorted(documents)[-1]
        self.assertEqual(len(reader.entered), 3)
        self.assertEqual(result["outcomes"][last], "not_attempted_budget")
        self.assertEqual(t227.errors(result), {"dashboard_not_read": 1,
                                               "dashboard_scan_budget_exhausted": 1})
        self.assertIn(("dependency_provider", "dashboard_scan_budget_exhausted"),
                      [(t.source_id, t.reason_code) for t in result["terminals"]])

    def test_a_deadline_reached_together_with_retired_authority_is_reported_as_the_budget(self):
        # One worker reads at 0, 2.1 and 4.2 s; the third read ends at 6.3 s,
        # past the deadline, and the dashboard authority retires at that same
        # moment. The worker's next check sees both: the deadline is checked
        # first, so the rest are not_attempted_budget and the overrun counted.
        class Retiring(EnteringReader):
            async def read(self, path):
                document = await super().read(path)
                if self.clock.now >= g.DASHBOARD_SCAN_SECONDS:
                    self.is_current = False
                return document

        clock, sleep = t227.FakeClock(), t227.ControlledSleep()
        reader = Retiring(self.DOCUMENTS, clock, read_cost=2.1)
        with patch.object(g, "DASHBOARD_READ_CONCURRENCY", 1):
            result = t227.collect_budget(reader, clock, sleep)
        self.assertFalse(reader.is_current)
        self.assertEqual([at for _, at in reader.entered], [0.0, 2.1, 4.2])
        self.assertEqual(outcomes(result, "not_attempted_budget"), sorted(self.DOCUMENTS)[3:])
        self.assertEqual(outcomes(result, "not_attempted_authority"), [])
        self.assertEqual(t227.errors(result), {"dashboard_not_read": len(self.DOCUMENTS) - 3,
                                               "dashboard_scan_budget_exhausted": 1})

    def test_a_finished_read_cancels_its_timer(self):
        # The per-read timer must not outlive a read that finished first:
        # left running, it would hold the read slot for the full allowance.
        async def scenario():
            cancelled = []

            async def sleep(seconds):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.append(seconds)
                    raise

            async def start():
                return {"items": []}

            try:
                result = await asyncio.wait_for(g._within(start, lambda: 2.5, sleep), 5)
            except asyncio.TimeoutError:
                result = None
            return result, cancelled

        result, cancelled = asyncio.run(scenario())
        self.assertEqual(result, ("done", 2.5, {"items": []}))
        self.assertEqual(cancelled, [2.5])

    def test_queued_reads_overtaken_by_other_work_are_left_unattempted(self):
        # The clock passes the deadline between the moment the reads are
        # queued and the moment they would run (another task's work), so no
        # read starts at all, and none is counted as attempted or timed out.
        clock, sleep = t227.FakeClock(), t227.ControlledSleep()
        reader = EnteringReader(self.DOCUMENTS, clock)
        original = g._within

        async def overtaken(start, allowance, sleep_):
            clock.now = g.DASHBOARD_SCAN_SECONDS + 0.5
            return await original(start, allowance, sleep_)

        with patch.object(g, "_within", overtaken):
            result = t227.collect_budget(reader, clock, sleep)
        self.assertEqual(reader.entered, [])
        self.assertEqual(result["profile"]["read_attempts"], 0)
        self.assertEqual(set(result["outcomes"].values()), {"not_attempted_budget"})
        self.assertEqual(t227.errors(result), {"dashboard_not_read": len(self.DOCUMENTS),
                                               "dashboard_scan_budget_exhausted": 1})
        self.assertEqual(sleep.durations, [g.DASHBOARD_SCAN_SECONDS])

    def test_cancellation_while_queued_or_running_leaves_no_task(self):
        # Two reads hang in the reader, two more are queued; the parent is
        # cancelled. Every task is cancelled and awaited, nothing leaks.
        async def scenario():
            clock, sleep = t227.FakeClock(), t227.ControlledSleep()
            reader = t227.BudgetReader(self.DOCUMENTS, clock, hang_reads=True)
            before = asyncio.all_tasks()
            task = asyncio.ensure_future(
                g.collect_dashboard_sources(reader, secret=SECRET, clock=clock, sleep=sleep))
            for _ in range(20):
                await asyncio.sleep(0)
            task.cancel()
            # Bounded in real time: a timer left running would hold the
            # cancelled collection open, which the assertions below report.
            await asyncio.wait((task,), timeout=5)
            for _ in range(5):
                await asyncio.sleep(0)
            return reader, task, asyncio.all_tasks() - before - {asyncio.current_task()}

        reader, task, leftover = asyncio.run(scenario())
        self.assertTrue(task.cancelled())
        self.assertEqual(sorted(reader.cancelled), sorted(reader.reads))
        self.assertEqual(len(reader.reads), g.DASHBOARD_READ_CONCURRENCY)
        self.assertEqual(leftover, set())

    def test_a_read_given_the_full_allowance_at_the_boundary_is_a_read_timeout(self):
        # R1-L3 (N11): the last read starts with exactly DASHBOARD_READ_SECONDS
        # left, so its own cap and the phase remainder coincide. It received
        # the full per-read allowance, so it is a read timeout; nothing else
        # is queued, so no dashboard went unattempted for budget, and the
        # budget is not reported exhausted. (The watchdog is held back here:
        # in production it can win the tie, and then it does report the
        # budget, which is also truthful.)
        clock = t227.FakeClock()
        timers: list[tuple[float, asyncio.Event]] = []

        async def sleep(seconds):
            # The read's own timer fires once the clock reaches the deadline;
            # the watchdog (the full phase budget) never does.
            event = asyncio.Event()
            timers.append((seconds, event))
            if seconds == g.DASHBOARD_READ_SECONDS and clock.now >= g.DASHBOARD_SCAN_SECONDS:
                event.set()
            await event.wait()

        def on_hang(_):
            clock.now = g.DASHBOARD_SCAN_SECONDS
            for seconds, event in timers:
                if seconds == g.DASHBOARD_READ_SECONDS:
                    event.set()

        reader = t227.BudgetReader({"lovelace": t227.DEFAULT_DASHBOARD}, clock,
                                   list_cost=g.DASHBOARD_SCAN_SECONDS - g.DASHBOARD_READ_SECONDS,
                                   hang_reads=True, on_hang=on_hang)
        result = t227.collect_budget(reader, clock, sleep)
        self.assertEqual(sorted(seconds for seconds, _ in timers),
                         [g.DASHBOARD_READ_SECONDS, g.DASHBOARD_SCAN_SECONDS])
        self.assertEqual(result["outcomes"], {"lovelace": "timed_out"})
        self.assertEqual(t227.errors(result), {"dashboard_read_timeout": 1})
        self.assertEqual(result["terminals"], [])
        self.assertNotIn("dashboard_scan_budget_exhausted: 1", result["coverage"].warnings)
        self.assertEqual(result["coverage"].completeness, "partial")


class InventoryAccountingTests(unittest.TestCase):
    """R1-M2: the read cap bounds reads, never the outcome accounting."""

    @staticmethod
    def documents(count):
        paths = ["lovelace"] + [f"synthetic-{index:02d}" for index in range(count - 1)]
        return {path: t227.DEFAULT_DASHBOARD for path in paths}

    def test_fifty_listed_are_all_read_and_complete(self):
        documents = self.documents(g.MAX_DEPENDENCY_DASHBOARDS)
        reader = t227.FakeReader(documents)
        result = collect(reader)
        self.assertEqual(result["coverage"].completeness, "complete")
        self.assertEqual(t227.errors(result), {})
        self.assertEqual(len(reader.reads), 50)
        reconcile(self, result, read=50, denominator=50)

    def test_the_fifty_first_listed_is_named_not_attempted_limit(self):
        documents = self.documents(g.MAX_DEPENDENCY_DASHBOARDS + 1)
        reader = t227.FakeReader(documents)
        result = collect(reader)
        last = sorted(documents)[-1]
        self.assertEqual(sorted(reader.reads), sorted(documents)[:50])
        self.assertNotIn(last, reader.reads)
        self.assertEqual(result["outcomes"][last], "not_attempted_limit")
        self.assertIn(f"Dashboards not_attempted_limit: {last}", result["coverage"].warnings)
        self.assertEqual(t227.errors(result), {"dashboard_inventory_limit_exceeded": 1,
                                               "dashboard_not_read_inventory_limit": 1})
        self.assertEqual(result["coverage"].completeness, "partial")
        self.assertEqual([t.reason_code for t in result["terminals"]], ["dashboard_inventory_limit_exceeded"])
        reconcile(self, result, read=50, denominator=51, omitted=1)

    def test_an_upstream_truncated_inventory_is_at_least_never_complete(self):
        # Upstream returned the requested 51 and said there are more.
        documents = self.documents(g.MAX_DEPENDENCY_DASHBOARDS + 1)
        result = collect(t227.FakeReader(documents, truncated=True))
        self.assertEqual(result["coverage"].completeness, "partial")
        self.assertEqual(result["outcomes"][sorted(documents)[-1]], "not_attempted_limit")
        reconcile(self, result, read=50, denominator=51, omitted=1, bounded=True)
        # A response-size truncation can return fewer than the read limit;
        # every returned dashboard is read, and the total is still a bound.
        small = collect(t227.FakeReader(self.documents(6), truncated=True))
        self.assertEqual(small["coverage"].completeness, "partial")
        self.assertEqual(t227.errors(small), {"dashboard_inventory_limit_exceeded": 1})
        reconcile(self, small, read=6, denominator=6, bounded=True)

    def test_a_reader_returning_more_than_requested_is_bounded_at_least(self):
        # Outside the reader contract (it asks for 51): accounting stays
        # bounded at the request size and the total is only a lower bound.
        documents = self.documents(60)
        result = collect(t227.FakeReader(documents))
        self.assertEqual(len(result["outcomes"]), g.MAX_DEPENDENCY_DASHBOARDS + 1)
        reconcile(self, result, read=50, denominator=51, omitted=1, bounded=True)

    def test_omitted_dashboards_stay_limit_outcomes_when_the_budget_runs_out(self):
        documents = self.documents(g.MAX_DEPENDENCY_DASHBOARDS + 1)
        clock, sleep = t227.FakeClock(), t227.ControlledSleep()
        reader = t227.BudgetReader(documents, clock, read_cost=2.0)
        result = t227.collect_budget(reader, clock, sleep)
        counts = result["profile"]["outcome_counts"]
        self.assertEqual(counts, {"read": 3, "not_attempted_budget": 47, "not_attempted_limit": 1})
        self.assertEqual(t227.errors(result), {"dashboard_inventory_limit_exceeded": 1,
                                               "dashboard_not_read": 47,
                                               "dashboard_not_read_inventory_limit": 1,
                                               "dashboard_scan_budget_exhausted": 1})
        reconcile(self, result, read=3, denominator=51, omitted=1, unread=47)


class Contention:
    """A shared core: the build's automation batch holds it; dashboard reads need it."""

    def __init__(self, busy_seconds, clock):
        self.core = asyncio.Lock()
        self.busy_seconds = busy_seconds
        self.released_at: float | None = None
        original = t227.CountingWebSocket.command_batch
        contention = self

        async def command_batch(self, payloads):
            async with contention.core:
                # Yield before the clock moves: a dashboard phase already
                # running (the beta.55 shape) reads the earlier time.
                await asyncio.sleep(0)
                clock.now += contention.busy_seconds
                contention.released_at = clock()
            return await original(self, payloads)

        self.patch = patch.object(t227.CountingWebSocket, "command_batch", command_batch)


class DashboardPhaseClockTests(unittest.IsolatedAsyncioTestCase):
    """The budget clock starts at the dashboard phase, not at build start."""

    async def test_a_slow_earlier_phase_does_not_spend_the_dashboard_budget(self):
        # The earlier phase holds the core for longer than the whole dashboard
        # budget. Started at build start (beta.55) the reads queued behind it
        # and 0 of 6 were read; started at the phase, all six are read.
        #
        # HAMCP-784c: the build runs on a real loop (it waits on a worker
        # thread under the build timeout, which a virtual-time loop would
        # fire early), so the fixture latencies advance a simulated clock
        # that the dashboard phase reads instead. Every time below is exact.
        budget = 2.0
        clock = t227.FakeClock()
        contention = Contention(busy_seconds=budget + 0.5, clock=clock)
        reader = LatencyReader(read_seconds={path: 0.1 for path in PATHS},
                               core=contention.core, core_seconds=0.05, clock=clock)
        home = t227.Home()
        home.automations.update({item["entity_id"]: item for item in t227.representative_automations()})
        original = g.collect_dashboard_sources

        async def collect_on_the_clock(dashboard_reader, **kwargs):
            return await original(dashboard_reader, clock=clock, **kwargs)

        with patch.object(g, "DASHBOARD_SCAN_SECONDS", budget), contention.patch, \
                patch.object(g, "collect_dashboard_sources", collect_on_the_clock):
            _, snapshot, _, _ = await t227.build(home, reader)
        self.assertIsNotNone(contention.released_at, "the automation batch did not run")
        # The earlier phase held the core for longer than the whole budget.
        self.assertEqual(contention.released_at, budget + 0.5)
        # The phase opened its session only after the earlier phase finished.
        self.assertGreaterEqual(reader.opened_at, contention.released_at)
        row = snapshot.global_sources.coverage_for("dashboard")
        self.assertEqual(row.warnings[0], "Dashboards read: 6 of 6 listed")
        self.assertNotIn("dashboard_scan_budget_exhausted: 1", row.warnings)
        # The phase's own time only: the list and six reads (1.3 s of 2 s).
        self.assertAlmostEqual(row.duration_ms, (LIST_SECONDS + len(PATHS) * (0.1 + 0.05)) * 1000,
                               places=6)
        dashboard_findings = {item.target_entity_id for item in snapshot.global_sources.findings
                              if item.source_type == "dashboard"}
        self.assertEqual(dashboard_findings, {only(path) for path in PATHS})


class LiveScaleAnalysisTests(unittest.IsolatedAsyncioTestCase):
    """Six dashboards, one oversized, at realistic latencies through the build."""

    async def asyncSetUp(self):
        self.home = t227.Home(extra_states=[t227.state(only(path)) for path in PATHS])
        self.reader = LatencyReader(read_seconds={OVERSIZED: OVERSIZED_SECONDS},
                                    failures={OVERSIZED: "response_limit"})
        self.index, self.snapshot, self.rest, self.websocket = await t227.build(self.home, self.reader)
        self.patch = patch(t227.BLUEPRINT_READER, side_effect=t227.read_blueprint)
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()

    async def test_references_reach_dependency_analysis(self):
        for path in PATHS:
            with self.subTest(path=path):
                output = await EntityDependencyAnalysisService(self.index).analyze(
                    entity_id=only(path), detail_level="evidence")
                data = output.data
                row = t227.coverage_row(data["source_coverage"], "dashboard")
                self.assertEqual(row["completeness"], "partial")
                self.assertEqual(row["warnings"][0], "Dashboards read: 5 of 6 listed; 1 not read")
                self.assertIn(f"Dashboards too_large: {OVERSIZED}", row["warnings"])
                found = [(item["source_type"], item["source_id"]) for item in data["findings"]]
                if path == OVERSIZED:
                    # Not read, so no reference is claimed, and none is denied.
                    self.assertEqual(found, [])
                    self.assertNotEqual(data["overview"]["dependency_status"], "referenced")
                    self.assertFalse(data["overview"]["coverage_complete"])
                else:
                    self.assertEqual(found, [("dashboard", path)])
                    self.assertEqual(data["overview"]["dependency_status"], "referenced")

    async def test_references_reach_change_impact_analysis(self):
        provider = DirectHaImpactProvider(self.index, self.rest, self.websocket,
                                          secret=SECRET, ha_token=SECRET)
        output = await ChangeImpactAnalysisService(provider).analyze(
            entity_id=only("synthetic-main"), operation="remove_entity",
            detail_level="evidence", source_types=t227.ALL_SOURCES)
        affected = {(item["affected_object_type"], item["affected_object_id"])
                    for item in output.data["findings"] if item["rule_id"] == "remove_orphaned_consumer"}
        self.assertIn(("dashboard", "dashboard:synthetic-main"), affected)
        row = next(item for item in output.data["source_coverage_matrix"]
                   if item["source_type"] == "dashboard")
        self.assertEqual(row["completeness"], "partial")

    async def test_references_and_the_read_count_reach_the_plan_disclosure(self):
        block = grd.disclose(lambda: self.snapshot, [only("synthetic-main")])
        (child,) = block["children"]
        self.assertEqual(block["status"], "read")
        self.assertEqual(block["completeness"]["dashboard"], "partial")
        # The one-line reason is the exact read count.
        self.assertEqual(block["reasons"]["dashboard"], "Dashboards read: 5 of 6 listed; 1 not read")
        self.assertEqual(child["by_source"], {"dashboard": 1})
        self.assertEqual([(item["type"], item["id"]) for item in child["items"]],
                         [("dashboard", "synthetic-main")])


class DisclosureNonInteractionTests(t270.PlanDisclosureTestCase):
    """HAMCP-270: a fuller dashboard read never changes a plan's bindings."""

    async def collected(self, reader):
        dashboards = await g.collect_dashboard_sources(reader, secret=SECRET)
        return await g.collect_global_sources([], [], registry_complete=True, secret=SECRET,
                                              dashboards=dashboards)

    async def test_read_too_large_and_budget_outcomes_leave_bindings_risk_and_policy_identical(self):
        documents = {path: {"views": [{"cards": [
            {"type": "tile", "entity": t270.LIGHT}, {"type": "tile", "entity": t270.FILTERED},
        ]}]} for path in PATHS}
        clock, sleep = t227.FakeClock(), t227.ControlledSleep()
        with patch.object(g, "DASHBOARD_READ_CONCURRENCY", 1):
            try:
                # Bounded in real time: the simulated sleep never fires, so a
                # timer left running would otherwise hang the test.
                dashboards = await asyncio.wait_for(g.collect_dashboard_sources(
                    t227.BudgetReader(documents, clock, read_cost=2.0, listed=sorted(PATHS)),
                    secret=SECRET, clock=clock, sleep=sleep), 10)
            except asyncio.TimeoutError:
                self.fail("dashboard collection did not finish")
            budget = await g.collect_global_sources(
                [], [], registry_complete=True, secret=SECRET, dashboards=dashboards)
        variants = {
            "absent": None,
            "all_read": await self.collected(t227.FakeReader(
                {**documents, "lovelace": t227.DEFAULT_DASHBOARD})),
            "too_large": await self.collected(t227.FakeReader(
                documents, failures={OVERSIZED: "response_limit"})),
            "budget": budget,
        }
        self.assertEqual(variants["all_read"].coverage_for("dashboard").completeness, "complete")
        for planner in self.PLANNERS:
            with self.subTest(planner=planner):
                _, target = await getattr(self, planner)()
                observed = {}
                for name, sources in variants.items():
                    self.snapshot.global_sources = sources
                    created, _ = await getattr(self, planner)()
                    decision = created["policy_decision"]
                    observed[name] = (
                        self.bindings(created), self.bound_disclosure(created),
                        (decision["policy_class"], decision["physical_consequence"],
                         decision["required_acknowledgements"]),
                        created["risk"], self.block(created),
                    )
                baseline = observed["absent"][:4]
                for name, value in observed.items():
                    for index, part in enumerate(("bindings", "bound_disclosure", "policy", "risk")):
                        self.assertEqual(value[index], baseline[index], f"{name}: {part}")
                # ...while the disclosure itself truthfully differs.
                self.assertEqual(observed["absent"][4]["status"], "unavailable")
                self.assertEqual(observed["all_read"][4]["completeness"]["dashboard"], "complete")
                self.assertEqual(observed["too_large"][4]["reasons"]["dashboard"],
                                 "Dashboards read: 5 of 6 listed; 1 not read")
                self.assertEqual(observed["budget"][4]["reasons"]["dashboard"],
                                 "Dashboards read: 3 of 6 listed; 3 not read")
                self.snapshot.global_sources = None


if __name__ == "__main__":
    unittest.main()
