"""HAMCP-777: the search for known secrets at the start reuses equal texts.

The survey looks for known secrets in every unfinished plan. Plans of one
house repeat most of their text, so one memo per survey keeps the scan of a
text that was read before. It must never change an answer: not for text around
a secret, not for the same secret text in a second plan, and not at a later
start with other secrets.

Synthetic plans only; offline.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.governance import set_aside  # noqa: E402
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    OPERATIONAL_NAMESPACE,
    is_terminal_plan,
)
from ha_mcp_engineering.governance.models import ChangePlan  # noqa: E402
from ha_mcp_engineering.sanitization import (  # noqa: E402
    SEGMENT_MEMO_TEXT_LIMIT,
    SegmentMemo,
)
from tests import load_fixture  # noqa: E402
from tests.test_hamcp777_set_aside_records import plan_bytes  # noqa: E402


SECRET = "synthetic-secret-value-0123456789"
OTHER = "synthetic-other-value-9876543210"
MARK = "[REDACTED:token]"
REAL_MEMO = SegmentMemo


class Memos:
    """Every memo that a survey made, or none for the scan without one."""

    def __init__(self, *, used: bool = True) -> None:
        self.made: list[SegmentMemo] = []
        self.used = used

    def __call__(self, known):
        if not self.used:
            return None
        self.made.append(REAL_MEMO(known))
        return self.made[-1]


def survey(root: Path, *secrets: str, used: bool = True):
    """The plans that count as damaged, and the memos the survey made."""

    memos = Memos(used=used)
    with mock.patch.object(set_aside, "SegmentMemo", memos):
        answer = set_aside.survey_records(root, sensitive_values=secrets)
    return set(answer.changes), memos.made


class SecretMemoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def plan(self, number: int, title: str, *, status: str = "applying") -> str:
        """The survey reads the plans in the order of their numbers."""

        plan_id = f"{number:032x}"
        value = {**json.loads(plan_bytes(plan_id)), "title": title, "status": status}
        (self.root / f"{plan_id}.json").write_text(json.dumps(value), encoding="utf-8")
        return plan_id

    def test_a_secret_inside_text_that_was_read_before(self):
        long = "Turn on the light. " * (SEGMENT_MEMO_TEXT_LIMIT // 10)
        for before, after in (
            ("Note ", " for the hall"),
            (f"Note {MARK} ", f" for {MARK} the hall"),
            (long, long),
        ):
            with self.subTest(before=before[:24]):
                self.plan(1, before + after)
                self.plan(2, before)
                self.plan(3, after)
                found = self.plan(4, before + SECRET + after)
                self.plan(5, before + after)
                damaged, memos = survey(self.root, OTHER, SECRET)
                self.assertEqual({found}, damaged)
                self.assertGreater(memos[0].hits, 0)

    def test_the_same_secret_text_in_two_plans(self):
        text = f"Note {SECRET} for the hall"
        first, second = self.plan(1, text), self.plan(3, text)
        self.plan(2, "Note for the hall")
        marked = f"{MARK} {text} {MARK}"
        third, fourth = self.plan(4, marked), self.plan(5, marked)
        damaged, memos = survey(self.root, SECRET)
        self.assertEqual({first, second, third, fourth}, damaged)
        self.assertGreater(memos[0].hits, 0)

    def test_a_finished_plan_stays_out_also_beside_an_equal_unfinished_one(self):
        text = f"Note {SECRET}"
        self.plan(1, text, status="applied")
        found = self.plan(2, text)
        self.plan(3, text, status="applied")
        for used in (False, True):
            with self.subTest(memo=used):
                self.assertEqual({found}, survey(self.root, SECRET, used=used)[0])

    def test_the_next_start_looks_with_its_own_secrets(self):
        first = self.plan(1, f"Note {SECRET}")
        second = self.plan(2, f"Note {OTHER}")
        self.plan(3, "Note for the hall")
        # The real class, so that a memo kept from the last start is seen.
        for known, damaged in (
            ((OTHER,), {second}),
            ((SECRET,), {first}),
            ((SECRET, OTHER), {first, second}),
            ((), set()),
            ((SECRET,), {first}),
        ):
            with self.subTest(known=len(known)):
                answer = set_aside.survey_records(self.root, sensitive_values=known)
                self.assertEqual(damaged, set(answer.changes))

    def test_every_survey_makes_one_memo_for_exactly_its_secrets(self):
        for number in range(1, 6):
            self.plan(number, "Note for the hall")
        made = []
        for _ in range(2):
            _, memos = survey(self.root, "", SECRET, OTHER)
            self.assertEqual([(SECRET, OTHER)], [memo.known_secrets for memo in memos])
            made += memos
        self.assertIsNot(*made)
        # The second one starts empty: it reads as much as the first.
        self.assertEqual(made[0].misses, made[1].misses)
        self.assertGreater(made[1].hits, made[1].misses)


class HouseTests(unittest.TestCase):
    """A small house written by the product's own code, every kind of plan."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        kinds = replace(
            load_fixture.HOUSE,
            **{name: 1 for name in load_fixture.HOUSE.__dataclass_fields__},
        )
        template = load_fixture.house_template(kinds)
        cls.addClassCleanup(template.cleanup)
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name) / "plans"
        shutil.copytree(template.root / "plans", cls.root)

    def unfinished(self) -> list[Path]:
        paths = [
            *sorted(self.root.glob("*.json")),
            *sorted((self.root / OPERATIONAL_NAMESPACE).glob("*.json")),
        ]
        values = [(path, json.loads(path.read_bytes())) for path in paths]
        return [
            path
            for path, value in values
            if not is_terminal_plan(ChangePlan.from_dict(value))
        ]

    def test_the_memo_changes_no_answer(self):
        open_plans = self.unfinished()
        self.assertGreaterEqual(len(open_plans), 4)
        self.assertEqual(set(), survey(self.root, OTHER, SECRET, used=False)[0])
        damaged, memos = survey(self.root, OTHER, SECRET)
        self.assertEqual(set(), damaged)
        self.assertGreater(memos[0].hits, 0)
        # Now every second unfinished plan holds one of the two secrets.
        chosen = open_plans[::2]
        for number, path in enumerate(chosen):
            before = path.read_bytes()
            self.addCleanup(path.write_bytes, before)
            value = json.loads(before)
            value["title"] = f"{value['title']} {(SECRET, OTHER)[number % 2]}"
            path.write_text(json.dumps(value), encoding="utf-8")
        expected = {path.stem for path in chosen}
        self.assertEqual(expected, survey(self.root, OTHER, SECRET, used=False)[0])
        self.assertEqual(expected, survey(self.root, OTHER, SECRET)[0])


if __name__ == "__main__":
    unittest.main()
