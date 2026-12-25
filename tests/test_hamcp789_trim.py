"""HAMCP-789 (R1): what may leave a full execution record, and what may not.

An execution record holds at most 128 events. To settle a full one, recovery
may drop its own bookkeeping, but only events the audit log already has, only
as many as needed, and never so that the history stops being a valid one.
These are pure tests of that rule. The histories start from a record written by
v2.4.2-beta.24 (``hamcp789_beta24_full_records``); only its events are replaced,
in memory, to get each shape.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3.models import (  # noqa: E402
    MAX_EXECUTION_EVENTS,
    ExecutionRecord,
)
from ha_mcp_engineering.f3.persistence import (  # noqa: E402
    CORE_WINDOW_CLAIM_RETURNED,
    consecutive_recovery_claims,
    trim_plan,
    trimmed_events,
)

FIXTURE = ROOT / "tests/fixtures/hamcp789_beta24_full_records/post_intent_full/plans"
ATTEMPT = ("locks_acquired", "preflight_completed", "dispatch_intent_committed")
RETRY = ("locks_acquired", "preflight_completed", "pre_intent_retry_required")
CLAIM = "recovery_claimed"
YIELD = "execution_claim_yielded"
RECLAIM = "execution_reclaimed"
START = "execution_started"


def shipped_record() -> ExecutionRecord:
    (path,) = FIXTURE.rglob("*.child.json")
    return ExecutionRecord.from_dict(
        json.loads(path.read_text(encoding="utf-8"))["execution"]
    )


def history(*types: str) -> ExecutionRecord:
    """A valid record with exactly these events; each one is recognisable."""

    record = shipped_record()
    committed = record.dispatch_intent["committed_at"]
    record.events = [
        {
            "sequence": number,
            "event_type": event_type,
            "occurred_at": committed,
            "diagnostic_codes": [f"made_up_{number}"],
        }
        for number, event_type in enumerate(types, start=1)
    ]
    record.validate()
    return record


def types(events) -> list[str]:
    return [event["event_type"] for event in events]


def bodies(events) -> list[dict]:
    return [
        {key: value for key, value in event.items() if key != "sequence"}
        for event in events
    ]


class TrimPlanTests(unittest.TestCase):
    def plan(self, record, need, delivered=None):
        """The trim, with what must hold for every one of them."""

        before = copy.deepcopy(record.to_dict())
        delivered = len(record.events) if delivered is None else delivered
        plan = trim_plan(record, need, delivered)
        self.assertEqual(before, record.to_dict(), "the record itself was changed")
        if plan is None:
            return None
        kept, dropped = plan
        self.assertLessEqual(len(kept) + need, MAX_EXECUTION_EVENTS)
        self.assertEqual(list(range(1, len(kept) + 1)), [e["sequence"] for e in kept])
        self.assertTrue(all(index < delivered for index in dropped))
        self.assertEqual(
            bodies(e for i, e in enumerate(record.events) if i not in dropped),
            bodies(kept),
        )
        trial = copy.deepcopy(record)
        trial.events = kept
        trial.validate()
        return kept, dropped

    def filled(self, *head, filler=(CLAIM, YIELD), tail=()):
        body = []
        while len(head) + len(body) + len(tail) < MAX_EXECUTION_EVENTS:
            body.append(filler[len(body) % len(filler)])
        return history(*head, *body, *tail)

    def test_a_record_with_room_is_not_trimmed(self):
        record = history(START, *ATTEMPT, *(CLAIM,) * (MAX_EXECUTION_EVENTS - 6))
        self.assertEqual((record.events, ()), self.plan(record, 2))
        self.assertEqual(1, len(self.plan(record, 3)[1]))

    def test_only_as_many_as_needed_and_the_oldest_first(self):
        record = self.filled(START, *ATTEMPT)
        for need in (1, 2, 5):
            with self.subTest(need=need):
                self.assertEqual(
                    tuple(range(4, 4 + need)), self.plan(record, need)[1]
                )

    def test_the_oldest_reclaim_of_an_interrupted_acquisition_stays(self):
        """Without it, one lock acquisition would directly follow another."""

        record = self.filled(
            START, "locks_acquired", RECLAIM, "locks_acquired",
            filler=(RECLAIM,), tail=ATTEMPT,
        )
        kept, dropped = self.plan(record, 2)
        self.assertEqual((4, 5), dropped)
        self.assertEqual(RECLAIM, kept[2]["event_type"])

    def test_bookkeeping_leaves_before_any_attempt_history(self):
        record = self.filled(START, filler=(RECLAIM,), tail=(*ATTEMPT, CLAIM, YIELD))
        self.assertEqual((126, 127), self.plan(record, 2)[1])
        self.assertEqual((1, 126, 127), self.plan(record, 3)[1])

    def test_a_retry_cycle_leaves_whole(self):
        head = (START, *RETRY * 41)
        record = history(*head, *ATTEMPT, "cancellation_rejected")
        self.assertEqual(MAX_EXECUTION_EVENTS, len(record.events))
        for need, cycles in ((1, 1), (3, 1), (4, 2)):
            with self.subTest(need=need):
                self.assertEqual(
                    tuple(range(1, 1 + 3 * cycles)), self.plan(record, need)[1]
                )

    def test_evidence_never_leaves(self):
        evidence = (
            START, *ATTEMPT, "dispatch_result_recorded",
            *("cancellation_rejected",) * 60,
        )
        record = self.filled(*evidence)
        most = MAX_EXECUTION_EVENTS - len(evidence)
        kept, _dropped = self.plan(record, most)
        self.assertEqual(list(evidence), types(kept))
        self.assertIsNone(self.plan(record, most + 1))

    def test_an_undelivered_event_never_leaves(self):
        record = self.filled(START, *ATTEMPT)
        for delivered in (0, 4):
            self.assertIsNone(self.plan(record, 1, delivered))
        self.assertEqual((4,), self.plan(record, 1, 5)[1])
        self.assertIsNone(self.plan(record, 2, 5))
        self.assertEqual((4, 5), self.plan(record, 2, 6)[1])

    def test_a_partly_delivered_cycle_stays(self):
        record = history(START, *RETRY * 41, *ATTEMPT, "cancellation_rejected")
        self.assertIsNone(self.plan(record, 1, 3))
        self.assertEqual((1, 2, 3), self.plan(record, 1, 4)[1])

    def given_back(self, record):
        """Every yield in this history marks its claim as given back unused."""

        for event in record.events:
            if event["event_type"] == YIELD:
                event["diagnostic_codes"] = [CORE_WINDOW_CLAIM_RETURNED]
        record.validate()
        self.assertEqual(0, consecutive_recovery_claims(record.events))
        return record

    def test_a_claim_given_back_leaves_with_its_mark(self):
        """HAMCP-797: a claim without its mark would count as an attempt."""

        record = self.given_back(self.filled(START, *ATTEMPT))
        for need, dropped in ((1, (4, 5)), (2, (4, 5)), (3, (4, 5, 6, 7))):
            with self.subTest(need=need):
                kept, removed = self.plan(record, need)
                self.assertEqual(dropped, removed)
                self.assertEqual(0, consecutive_recovery_claims(kept))

    def test_a_claim_whose_mark_is_undelivered_stays(self):
        record = self.given_back(self.filled(START, *ATTEMPT))
        self.assertIsNone(self.plan(record, 1, 5))
        self.assertEqual((4, 5), self.plan(record, 1, 6)[1])
        self.assertIsNone(self.plan(record, 3, 7))


class TrimmedHistoryTests(unittest.TestCase):
    """The store accepts growth and its own trims, never a changed evidence.

    What follows the kept events counts as new and is owed to the audit log
    again, so doubt about delivered bookkeeping costs a duplicate, not a loss.
    """

    def setUp(self):
        self.stored = history(
            START, *ATTEMPT, *(CLAIM, YIELD) * 61,
            "dispatch_result_recorded", "cancellation_rejected",
        )
        self.total = MAX_EXECUTION_EVENTS

    def test_growth_and_exact_trims_are_recognised(self):
        self.assertEqual((), trimmed_events(self.stored, self.stored.events, 0))
        for need in (1, 2, 7):
            kept, dropped = trim_plan(self.stored, need, self.total)
            added = [{**self.stored.events[-1], "sequence": len(kept) + 1}]
            self.assertEqual(
                dropped, trimmed_events(self.stored, kept + added, self.total)
            )

    def test_any_other_history_is_not(self):
        kept, _dropped = trim_plan(self.stored, 2, self.total)
        changed = copy.deepcopy(kept)
        changed[3]["diagnostic_codes"] = ["made_up_other"]
        numbered = copy.deepcopy(kept)
        numbered[-1]["sequence"] += 1
        newest = self.stored.events[:-2]
        for name, events, delivered in (
            ("evidence changed", changed, self.total),
            ("not renumbered", numbered, self.total),
            ("the newest events removed", newest, self.total),
            ("undelivered events removed", kept, 4),
            ("emptied", [], self.total),
        ):
            with self.subTest(name):
                self.assertIsNone(trimmed_events(self.stored, events, delivered))


if __name__ == "__main__":
    unittest.main()
