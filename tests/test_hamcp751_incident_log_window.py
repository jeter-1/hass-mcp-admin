"""HAMCP-751 (C2b): get_incident_logs reads a window of up to 7 days.

Offline: the loopback Supervisor peer (``incident_logs_journal_sim``) with
synthetic journals only.

The architect's ruling (Q3 F) allows 7 days for every source only if a
probe-count test proves the core and addon:self Supervisor reads stay
inside 24 requests per call over 7 days. This module is that test.

Locating a window start costs requests in proportion to the number of
entries between the journal tail and the start (tail, head, up to six
backward probes, up to eight bisection steps), never to the window's
length. A 7-day window therefore locates its start at the same cost as a
6-hour window that starts 7 days back, which the 6-hour cap already
allowed. The walks below read both Supervisor sources over a full 7-day
window at several journal densities. They count every request at the peer
and check, for every call:
- at most 24 requests in total and at most 16 per source;
- each source's own count matches the peer's count for its route;
- both sources are located by the second call, and the walk returns
  exactly the entries in the window, in time order.
"""

from __future__ import annotations

from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from host_journal_support import journald_off_reader  # noqa: E402
from incident_logs_journal_sim import Journal, SupervisorSim, ms, start  # noqa: E402

from ha_mcp_engineering.incident_logs import contracts as c  # noqa: E402
from ha_mcp_engineering.incident_logs import service as service_module  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.incident_logs.service import IncidentLogService  # noqa: E402
from ha_mcp_engineering.incident_logs.transport import JournalTransport  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402


SUPERVISOR_TOKEN = "synthetic-supervisor-" + "credential-751"
NOW = ms("2026-10-19T13:30:00.000")
WEEK_MS = 7 * 24 * 3600 * 1000
START_MS = NOW - WEEK_MS
START = "2026-10-12T13:30:00Z"
END = "2026-10-19T13:30:00Z"
CORE = "/core/logs"
SELF = "/addons/self/logs"
ROUTES = {"core": CORE, "addon:self": SELF}
# The journals start an hour before the window, so every start is located
# inside the journal rather than at its retention edge.
LEAD_MS = 3600 * 1000


class SevenDayWindowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sim = SupervisorSim(SUPERVISOR_TOKEN, render="utc", zone="America/Chicago")
        self.runner, self.url = await start(self.sim)
        self.addAsyncCleanup(self.runner.cleanup)
        transport = JournalTransport(token_source=lambda: SUPERVISOR_TOKEN, timeout_seconds=5.0,
                                     base_url=self.url)
        codec = CursorCodec("incident_logs", key=b"k" * 32, clock=lambda: NOW / 1000)
        self.service = IncidentLogService(transport, codec=codec, clock=lambda: NOW,
                                          zone_source=lambda: "America/Chicago",
                                          addon_zone_source=lambda: "America/Chicago",
                                          journal_reader=journald_off_reader())

    def reset(self, densities: dict[str, int], needle_every: int | None = None,
              lead_ms: int = LEAD_MS) -> None:
        """One entry every ``step`` ms per source, from ``lead_ms`` before the window to now."""

        self.sim.journals = {CORE: Journal(), SELF: Journal()}
        self.sim.calls.clear()
        for source, step in densities.items():
            journal = self.sim.journal(ROUTES[source])
            for i, ts in enumerate(range(START_MS - lead_ms + step // 2, NOW, step)):
                needle = needle_every is not None and i % needle_every == 0
                journal.add(ts, f"{'needle' if needle else 'synthetic'} {source} event {i}")

    async def read(self, **arguments) -> dict:
        telemetry, token = begin_request()
        telemetry.caller_id = "synthetic_authenticated_caller"
        try:
            return await self.service.read(arguments)
        finally:
            end_request(token)

    def expected(self, sources: list[str], text: str | None) -> list[str]:
        rows = []
        for position, source in enumerate(sources):
            for entry in self.sim.journal(ROUTES[source]).entries:
                if START_MS <= entry.ts_ms < NOW and (text is None or text in entry.message):
                    rows.append((entry.ts_ms, position, entry.seq, source + "|" + entry.message))
        return [row[3] for row in sorted(rows)]

    async def walk(self, sources: list[str], *, max_calls: int, text: str | None = None) -> list[dict]:
        """Read page after page, checking every call's request counts."""

        arguments = {"sources": sources, "start": START, "end": END, "limit": c.MAX_LIMIT}
        if text is not None:
            arguments["text"] = text
        pages: list[dict] = []
        cursor = None
        while len(pages) < max_calls:
            before = len(self.sim.calls)
            page = await self.read(**arguments, **({"cursor": cursor} if cursor else {}))
            calls = self.sim.calls[before:]
            self.assertLessEqual(page["requests"], c.MAX_REQUESTS_PER_CALL)
            self.assertEqual(page["requests"], len(calls))
            for row in page["sources"]:
                self.assertLessEqual(row["requests"], c.MAX_REQUESTS_PER_SOURCE)
                route = ROUTES[row["source"]]
                self.assertEqual(row["requests"], sum(1 for call in calls if call[1].startswith(route)))
            pages.append(page)
            cursor = page["next_cursor"]
            if not cursor:
                break
        return pages

    def assert_located_by_the_second_call(self, pages: list[dict], sources: list[str]) -> None:
        located = {row["source"]: row["start_location"]
                   for page in pages[:2] for row in page["sources"]
                   if row["start_location"] not in ("deferred", "continued")}
        self.assertEqual(located, {source: "exact" for source in sources})
        for page in pages[1:]:
            for row in page["sources"]:
                self.assertNotEqual(row["start_location"], "deferred")
                self.assertNotEqual(row["start_location"], "not_located")
                self.assertEqual(row["gaps"], [])

    def emitted(self, pages: list[dict]) -> list[str]:
        return [entry["source"] + "|" + entry["message"] for page in pages for entry in page["entries"]]

    # -- the window bound ---------------------------------------------------

    async def test_the_window_is_seven_days_for_every_source(self):
        self.assertEqual(c.MAX_WINDOW_SECONDS, 7 * 24 * 3600)
        for sources in (["core"], ["addon:self"], ["supervisor"], ["host"], ["core", "addon:self", "host"]):
            with self.subTest(sources=sources):
                page = await self.read(sources=sources, start=START, end=END)
                self.assertEqual(page["bounds"]["max_window_seconds"], 7 * 24 * 3600)
                self.sim.calls.clear()
                with self.assertRaises(c.IncidentLogsError) as caught:
                    await self.read(sources=sources, start="2026-10-12T13:29:59.999Z", end=END)
                self.assertEqual(caught.exception.reason, "invalid_arguments")
                self.assertEqual(self.sim.calls, [])

    # -- the probe-count proof (ruling Q3 F) ---------------------------------

    async def test_both_supervisor_sources_walk_seven_days_within_the_call_budget(self):
        # Every entry is returned: one entry every 10 minutes per source
        # (about 1,000 each), read 200 at a time.
        self.reset({"core": 600_000, "addon:self": 600_000})
        sources = ["core", "addon:self"]
        pages = await self.walk(sources, max_calls=40)
        self.assertEqual(pages[-1]["next_cursor"], None)
        self.assertTrue(pages[-1]["complete"])
        self.assert_located_by_the_second_call(pages, sources)
        self.assertEqual(self.emitted(pages), self.expected(sources, None))

    async def test_a_filtered_walk_over_ten_thousand_entries_a_source_stays_in_budget(self):
        # One entry a minute per source (about 10,000 each, 20,000 in all),
        # with a text filter, so every call scans as far as the budget goes.
        self.reset({"core": 60_000, "addon:self": 60_000}, needle_every=97)
        sources = ["core", "addon:self"]
        pages = await self.walk(sources, max_calls=60, text="needle")
        self.assertEqual(pages[-1]["next_cursor"], None)
        self.assertTrue(pages[-1]["complete"])
        self.assert_located_by_the_second_call(pages, sources)
        self.assertEqual(self.emitted(pages), self.expected(sources, "needle"))
        # The filter's scan limit, not the window, sets the pace: about one
        # call per 2,000 scanned entries, plus the first call's locates.
        scanned = sum(len(self.sim.journal(ROUTES[source]).entries) for source in sources)
        self.assertLessEqual(len(pages), scanned // c.MAX_FILTER_SCAN_ENTRIES + 2)

    async def test_dense_journals_are_located_within_the_call_budget(self):
        # One entry every 10 s (about 60,000) and every 3 s (about 200,000,
        # below the farthest probe's reach of 262,144), in either order.
        for densities in ({"core": 10_000, "addon:self": 10_000},
                          {"core": 3_000, "addon:self": 60_000},
                          {"core": 60_000, "addon:self": 3_000}):
            with self.subTest(densities=densities):
                self.reset(densities)
                sources = ["core", "addon:self"]
                pages = await self.walk(sources, max_calls=4)
                self.assertEqual(len(pages), 4)
                self.assert_located_by_the_second_call(pages, sources)
                emitted = self.emitted(pages)
                self.assertTrue(emitted)
                self.assertEqual(emitted, self.expected(sources, None)[:len(emitted)])

    async def test_the_costliest_locate_leaves_the_other_source_room_to_locate(self):
        # Three days of entries every 3 s before the window put the head
        # beyond the farthest probe, so Core's locate takes the tail, the
        # head, every probe and bisection steps until one request is left
        # under the per-source cap. The add-on (one entry a minute) still
        # locates its start in the 9 requests left in the call; its coarser
        # lower bound costs forward pages on the next call, not a gap.
        self.reset({"core": 3_000, "addon:self": 60_000}, lead_ms=3 * 24 * 3600 * 1000)
        sources = ["core", "addon:self"]
        pages = await self.walk(sources, max_calls=3)
        first = {row["source"]: row for row in pages[0]["sources"]}
        self.assertEqual(first["core"]["requests"], 2 + len(c.PROBE_DISTANCES) + c.BISECTION_STEPS - 1)
        self.assertEqual(pages[0]["requests"], c.MAX_REQUESTS_PER_CALL)
        self.assertEqual(first["addon:self"]["start_location"], "exact")
        self.assertEqual(pages[0]["returned"], 0)
        self.assert_located_by_the_second_call(pages, sources)
        emitted = self.emitted(pages)
        self.assertTrue(emitted)
        self.assertEqual(emitted, self.expected(sources, None)[:len(emitted)])

    async def test_a_journal_beyond_the_farthest_probe_discloses_the_unlocated_start(self):
        # One entry every 2 s (about 300,000 in the window) is beyond the
        # farthest probe. The start is not located and the gap is disclosed,
        # never silent, and the call stays within the budget. A 6-hour
        # window starting 7 days back behaved the same before HAMCP-751.
        self.reset({"core": 2_000})
        pages = await self.walk(["core"], max_calls=2)
        row = pages[0]["sources"][0]
        self.assertEqual(row["start_location"], "not_located")
        # Locating reads one or two entries a request (tail, head, every
        # probe, no bisection); the rest are forward pages from the farthest probe.
        counts = [int(call[2]["Range"].rsplit(":", 1)[1]) for call in self.sim.calls[:row["requests"]]]
        self.assertEqual(sum(count <= 2 for count in counts), 2 + len(c.PROBE_DISTANCES))
        self.assertTrue(all(count == c.PAGE_ENTRIES + 1 for count in counts if count > 2))
        self.assertEqual([gap["reason"] for gap in row["gaps"]], ["start_not_located"])
        self.assertEqual(row["gaps"][0]["from"], "2026-10-12T13:30:00.000Z")
        self.assertFalse(pages[0]["complete"])
        self.assertIn("start_not_located:core", pages[0]["omissions"])

    async def test_the_costliest_locate_fits_one_source_and_one_call(self):
        # The liveness bound HAMCP-131 review M2 relies on, restated for the
        # 7-day window: the first deferred source always has a full call.
        locate = 2 + len(c.PROBE_DISTANCES) + c.BISECTION_STEPS
        self.assertEqual(locate, c.MAX_REQUESTS_PER_SOURCE)
        self.assertLessEqual(locate, c.MAX_REQUESTS_PER_CALL)

    # -- the reply is built off the event loop (ruling Q3 F) ----------------

    async def test_the_reply_is_built_in_a_worker_thread(self):
        self.reset({"core": 600_000})
        loop_thread = threading.get_ident()
        threads: list[int] = []
        finish = IncidentLogService._finish

        def recording(service, *args, **kwargs):
            threads.append(threading.get_ident())
            return finish(service, *args, **kwargs)

        with patch.object(IncidentLogService, "_finish", recording):
            page = await self.read(sources=["core"], start=START, end=END)
        self.assertTrue(page["entries"])
        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], loop_thread)

    async def test_the_zone_comparison_runs_in_a_worker_thread(self):
        # The add-on's TZ differs by name from Home Assistant's, so its
        # offsets are compared across the whole 7-day window (about 10,000
        # samples) before any source is read.
        self.reset({"core": 600_000})
        self.service.addon_zone_source = lambda: "America/Winnipeg"
        loop_thread = threading.get_ident()
        threads: list[int] = []
        compare = service_module.first_offset_difference

        def recording(*args, **kwargs):
            threads.append(threading.get_ident())
            return compare(*args, **kwargs)

        with patch.object(service_module, "first_offset_difference", recording):
            page = await self.read(sources=["core"], start=START, end=END)
        self.assertEqual(page["time_basis"]["addon_time_zone_status"], "same_offsets_in_window")
        self.assertTrue(page["entries"])
        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], loop_thread)

    async def test_a_refusal_from_the_worker_still_reaches_the_caller(self):
        # The calibration envelope's fail-closed check raises inside the
        # worker; the caller sees the same refusal as before.
        self.reset({"core": 600_000})

        def refusing(service, *args, **kwargs):
            raise c.IncidentLogsError("sources_unavailable")

        with patch.object(IncidentLogService, "_finish", refusing):
            with self.assertRaises(c.IncidentLogsError) as caught:
                await self.read(sources=["core"], start=START, end=END)
        self.assertEqual(caught.exception.reason, "sources_unavailable")
        self.assertFalse(self.service._reading)


if __name__ == "__main__":
    unittest.main()
