"""HAMCP-576: a state exactly 1 ms before ``get_state_runs``' window start is not lost. Offline.

Core 2026.11.3 lists a row exactly at the requested start in neither its
start state nor its changes (``history_slices_sim.Recorder``). The first
slice is requested from the window start - 1 ms, so a state recorded
exactly there was hidden and the older state before it was taken as the
state in force at the start (2.14.0 decision sheet B11: port the HAMCP-565
detector). The call now first reads the state Core reports at the window
start itself ([start, start + 1 us)); only when the first slice's state
before the start disagrees with it is the first slice read again from
start - 1 ms - 1 us, and a second disagreement fails the call.

The class: every run of states ending at that instant (lengths 1, 2, 3 and
5, alternating and repeated, ending 1 us before, at and after it, duplicate
timestamps, a state at the start itself, an entity whose first row is that
instant, with and without a halved first slice), against an oracle that
never slices. Then the detector request, the read count, the budget, and
the fail-closed cases. Synthetic data only; no live Home Assistant.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from history_slices_sim import core_row  # noqa: E402
from tests.test_hamcp547_state_runs import (  # noqa: E402
    DAY, HOUR, MS, S, SECOND, Base, as_runs, history_request,
)

from ha_mcp_engineering.errors import HomeAssistantTimeoutError, HomeAssistantUnavailableError  # noqa: E402
from ha_mcp_engineering.history_slices.contracts import OVERLAP_US  # noqa: E402
from ha_mcp_engineering.state_runs import contracts as c  # noqa: E402

INSTANT = S - OVERLAP_US  # the first slice's requested start
END = S + DAY
PATTERNS = {"alternating": ("a", "b", "a", "b", "a"), "repeated": ("a", "a", "b", "b", "c")}


def first_rows(length: int, pattern: str, *, gap: int = 0) -> list[tuple[int, str]]:
    """A run of ``length`` states in consecutive microseconds ending ``gap`` before start - 1 ms."""

    last = INSTANT - gap
    return [(last - length + 1 + index, PATTERNS[pattern][index]) for index in range(length)]


def history(*runs: list[tuple[int, str]], before: bool = True) -> list[tuple[int, str]]:
    rows = [(S - HOUR, "z")] if before else []
    for run in runs:
        rows.extend(run)
    rows.extend(((S + 60 * SECOND, "y"), (S + 2 * HOUR, "z"), (S + 3 * DAY, "y")))
    return rows


def oracle(rows: list[tuple[int, str]], start: int, end: int, states: set) -> tuple[list, int, int]:
    """Runs, run count and matched microseconds, never sliced; equal timestamps keep record order."""

    rows = sorted(rows, key=lambda row: row[0])  # stable, like the recorder
    cover = rows[0][0] if rows[0][0] > start else start
    current = None
    for ts, state in rows:
        if ts <= cover:
            current = state
    segments, t0 = [], cover
    for ts, state in rows:
        if cover < ts < end:
            segments.append((t0, ts, current))
            t0, current = ts, state
    segments.append((t0, end, current))
    runs, matched = [], 0
    for a, b, state in segments:
        if a >= b or state not in states:
            continue
        matched += b - a
        if runs and runs[-1][1] == a:
            runs[-1][1] = b
        else:
            runs.append([a, b])
    ordered = sorted(((a, b, a == cover, b == end) for a, b in runs), key=lambda run: (-(run[1] - run[0]), run[0]))
    return ordered, len(runs), matched


class FirstSliceCase(Base):
    def load(self, rows: list[tuple[int, str]]) -> None:
        self.history.rows, self.client.calls = [], []
        for ts, state in rows:
            self.history.add(ts, state)

    async def assert_exact(self, rows: list[tuple[int, str]], label: str, *, halve: bool = False) -> None:
        for states in sorted({(state,) for _, state in rows}):
            with self.subTest(case=label, states=states, halve=halve):
                self.load(rows)
                self.client.refuse = (lambda span: span > 2 * DAY + MS) if halve else None
                req = history_request(S, END, match={"states": list(states)}, top=20)
                reply = await self.read(req)
                runs, count, matched = oracle(rows, S, END, set(states))
                self.assertEqual(as_runs(reply), runs)
                self.assertEqual(reply["run_count"], count)
                self.assertEqual(reply["matched_seconds"], matched // SECOND)
                self.assertEqual(reply["partial"], min(ts for ts, _ in rows) > S)

    def starts(self) -> list[int]:
        return [start for start, _ in self.client.calls]


class FirstSliceClassTests(FirstSliceCase):
    async def test_every_run_ending_at_the_first_slices_requested_start_is_exact(self):
        for length in (1, 2, 3, 5):
            for pattern in PATTERNS:
                for gap in (0, 1, -1):
                    for halve in (False, True):
                        await self.assert_exact(history(first_rows(length, pattern, gap=gap)),
                                                f"len{length}-{pattern}-gap{gap}", halve=halve)

    async def test_edge_rows_around_the_instant_are_exact(self):
        cases = {
            "state-at-start": history(first_rows(2, "alternating"), [(S, "s")]),
            "dup-at": history([(INSTANT - 1, "a"), (INSTANT, "b"), (INSTANT, "c")]),
            "dup-before": history([(INSTANT - 1, "a"), (INSTANT - 1, "b"), (INSTANT, "c")]),
            "collapsed-at": history([(INSTANT - 1, "q"), (INSTANT, "q")]),
            "first-row-is-the-instant": history([(INSTANT, "b")], before=False),
            "first-rows-end-at-the-instant": history(first_rows(3, "alternating"), before=False),
            "inside-the-overlap": history(first_rows(2, "alternating"), [(S - OVERLAP_US // 2, "c")]),
        }
        for label, rows in cases.items():
            for halve in (False, True):
                await self.assert_exact(rows, label, halve=halve)

    async def test_the_reported_case_a_run_open_at_start_is_not_lost(self):
        # The hidden row: "on" exactly 1 ms before the start, after "off".
        self.load([(S - HOUR, "off"), (INSTANT, "on"), (S + HOUR, "off")])
        reply = await self.read(history_request(S, END))
        self.assertEqual(as_runs(reply), [(S, S + HOUR, True, False)])
        self.assertEqual((reply["run_count"], reply["matched_seconds"]), (1, 3600))


class DetectorTests(FirstSliceCase):
    async def test_the_detector_request_is_the_window_start_microsecond_and_comes_first(self):
        self.load(history())
        reply = await self.read(history_request(S, END))
        self.assertEqual(self.client.calls[:2], [(S, S + 1), (INSTANT, END)])
        self.assertEqual(reply["bounds"]["core_reads"], 2)
        self.assertEqual(self.client.single_read, [True, True])

    async def test_the_first_slice_is_read_again_only_when_it_disagrees(self):
        # No state at the instant, one that collapses into the state before
        # it, or a state at the start itself: the detector is the one extra read.
        for rows in (history(), history(first_rows(2, "alternating", gap=1)),
                     history([(INSTANT - 1, "q"), (INSTANT, "q")]), history([(S, "s")])):
            self.load(rows)
            reply = await self.read(history_request(S, S + 10 * DAY))
            self.assertEqual(self.starts(), [S, INSTANT, S + 7 * DAY - OVERLAP_US])
            self.assertEqual(reply["bounds"]["core_reads"], 3)
        # A changed state exactly at the instant: the first slice once more, 1 us earlier.
        self.load(history(first_rows(2, "alternating")))
        reply = await self.read(history_request(S, S + 10 * DAY))
        self.assertEqual(self.starts(), [S, INSTANT, INSTANT - 1, S + 7 * DAY - OVERLAP_US])
        self.assertEqual(reply["bounds"]["core_reads"], 4)
        self.assertFalse(reply["partial"])

    async def test_a_halved_first_slice_is_read_again_at_its_halved_size(self):
        self.load(history(first_rows(2, "alternating")))
        self.client.refuse = lambda span: span > 2 * DAY + MS
        await self.read(history_request(S, S + 7 * DAY))
        self.assertEqual(self.client.calls[:5], [
            (S, S + 1), (INSTANT, S + 7 * DAY), (INSTANT, S + 7 * DAY // 2), (INSTANT, S + 7 * DAY // 4),
            (INSTANT - 1, S + 7 * DAY // 4)])

    async def test_a_later_slice_is_not_checked_by_the_detector(self):
        # Only the window start has a detector read; later seams keep the
        # HAMCP-547 previous-slice back-off.
        seam = S + 7 * DAY
        self.load(history([(seam - OVERLAP_US, "on")]))
        await self.read(history_request(S, S + 10 * DAY))
        self.assertEqual(sum(1 for start, end in self.client.calls if end - start == 1), 1)

    async def test_the_detector_read_counts_toward_the_budget(self):
        self.load(history())
        reply = await self.read(history_request(S, S + 92 * DAY))
        self.assertEqual((reply["bounds"]["core_reads"], reply["partial"]), (15, False))
        self.assertEqual(len(self.client.calls), 15)


class FailClosedTests(FirstSliceCase):
    async def test_disagreement_after_the_re_read_fails_closed(self):
        self.load(history(first_rows(2, "alternating")))

        def move(index: int) -> None:
            if index == 2:  # the re-read: a new state inside the overlap
                self.history.add(S - OVERLAP_US // 2, "c")

        self.client.hook = move
        error = await self.refused(history_request(S, END))
        self.assertEqual((error.reason, error.cause), ("state_runs_unavailable", "core_read_unavailable"))
        self.assertEqual(len(self.client.calls), 3)
        self.assertEqual(self.telemetry.audit_context["failure"], "core_read_unavailable")

    async def test_a_failed_detector_read_fails_the_call_without_a_slice_read(self):
        cases = {
            "timeout": (HomeAssistantTimeoutError(), "core_read_timeout"),
            # The bare refusal halves a slice; the detector is never halved.
            "bare refusal": (HomeAssistantUnavailableError(), "core_read_unavailable"),
        }
        for label, (exception, cause) in cases.items():
            with self.subTest(label):
                self.load(history())
                self.client.fail = {0: exception}
                error = await self.refused(history_request(S, END))
                self.assertEqual(error.cause, cause)
                self.assertEqual(self.client.calls, [(S, S + 1)])

    async def test_a_refused_detector_read_with_changed_authority_is_that_change(self):
        self.load(history())
        self.client.refuse = lambda span: span == 1

        def bump(index: int) -> None:
            self.core.generation += 1

        self.client.hook = bump
        error = await self.refused(history_request(S, END))
        self.assertEqual(error.cause, "provider_authority_changed")
        self.assertEqual(self.client.calls, [(S, S + 1)])

    async def test_an_invalid_detector_body_is_refused(self):
        bodies = {
            "two rows": [[core_row(self.history.entity_id, S, "a", full=True),
                          core_row(self.history.entity_id, S, "b", full=False)]],
            "a row before the start": [[core_row(self.history.entity_id, S - 1, "a", full=True)]],
        }
        self.load(history())
        real = self.client.request
        for label, body in bodies.items():
            with self.subTest(label):
                self.client.calls = []

                async def forged(method, path, *args, _body=body, **kwargs):
                    await real(method, path, *args, **kwargs)
                    if len(self.client.calls) == 1:
                        return json.dumps(_body)
                    raise AssertionError("no slice read after an invalid detector body")

                self.client.request = forged
                try:
                    error = await self.refused(history_request(S, END))
                finally:
                    del self.client.request
                self.assertEqual(error.cause, "representation_invalid")
                self.assertEqual(len(self.client.calls), 1)

    async def test_lost_authority_after_the_detector_read_stops_the_call(self):
        self.load(history())

        def retire(index: int) -> None:
            if index == 0:
                self.authorized = False

        self.client.hook = retire
        error = await self.refused(history_request(S, END))
        self.assertEqual(error.cause, "provider_authority_changed")
        self.assertEqual(self.client.calls, [(S, S + 1)])

    async def test_an_empty_recorder_reads_no_history_with_agreeing_reads(self):
        reply = await self.read(history_request(S, END))
        self.assertEqual(self.client.calls, [(S, S + 1), (INSTANT, END)])
        self.assertEqual(reply["partial_reasons"], [{"reason": "no_history_in_window"}])


class DescriptionTests(unittest.TestCase):
    def test_the_routing_scope_and_the_service_name_the_detector_read(self):
        # The tool description still holds: the detector read is one of the 24.
        from ha_mcp_engineering.providers.routing import ANALYTICAL_PROVIDER_POLICIES
        from ha_mcp_engineering.state_runs import service

        scope = ANALYTICAL_PROVIDER_POLICIES["get_state_runs"]["scope"]
        self.assertIn("one read of the state at the window start itself ([start, start + 1 us))", scope)
        self.assertIn("window start itself", " ".join(service.__doc__.split()))


if __name__ == "__main__":
    unittest.main()
