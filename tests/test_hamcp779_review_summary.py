"""HAMCP-779 (S1): the summary that the approval page is made from.

What the page checks against a hash, or compares with a projection, keeps the
stored text and is masked where it is shown; everything else is masked in the
summary. The plans were written by release beta.25 and are changed in memory
only. Every value is made up; no live Home Assistant.
"""

from __future__ import annotations

import ast
from copy import deepcopy
import enum
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

import unittest  # noqa: E402
from unittest.mock import patch  # noqa: E402

from hamcp779_stored_support import FINDS, STORES, StoredCase, holds  # noqa: E402

from ha_mcp_engineering import secret_set  # noqa: E402
from ha_mcp_engineering.approval_web import (  # noqa: E402
    _bounded_dashboard_review, _bounded_operation_summaries, _render_operation_summaries,
    _render_complete_dashboard_projection, _render_review, _shown_path,
)
from ha_mcp_engineering.f3_dashboard.constants import MAX_DESCRIPTION_CHARS  # noqa: E402
from ha_mcp_engineering.governance.semantic_projection import projection_hash  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
# Field of a step -> where its projection holds the same text.
COMPARED = {
    "order": ("operation_index",),
    "operation_id": ("operation_id",),
    "action": ("operation_type",),
    "resource_type": ("resource", "resource_type"),
    "helper_type": ("resource", "resource_subtype"),
    "target_id": ("resource", "target_id"),
    "risk_level": ("risk", "risk_classification"),
}
CHANGE = {"field": "description", "before": "one", "after": "two"}


class SummaryCase(StoredCase):
    async def plan(self, name: str = "open_github", store: dict | None = None):
        """A stored plan with an open question, as the page reads it."""

        await self.open(store or STORES["configuration"], self.root / name)
        created = self.plans[name]
        self.service.approve(created["plan_id"], created["plan_hash"])
        return self.repository.get(created["plan_id"])

    def summary(self, plan) -> dict:
        """The summary; a made-up risk level is no level the policy knows."""

        if any(type(step.risk.level).__name__ == "MadeUp" for step in plan.operations):
            with patch.object(self.service, "_public", return_value={"apply_allowed": False}):
                return self.service._review_summary(plan)
        return self.service._review_summary(plan)

    def shown(self, summary: dict) -> str:
        return _render_review("/panel", summary, "made-up-csrf")

    def hidden(self, output: str, find: str) -> None:
        self.assertFalse(holds(output, find), find)


def plant(plan, field: str, text: str) -> None:
    """The text in one compared field, in the step and in its projection."""

    [step] = plan.operations
    if field == "risk_level":
        step.risk.level = enum.Enum("MadeUp", {"MADE_UP": text}, type=str).MADE_UP
    else:
        setattr(step, field, text)
    projection = step.semantic_projection
    *parents, last = COMPARED[field]
    place = projection
    for name in parents:
        place = place[name]
    place[last] = text
    projection["binding"]["projection_hash"] = ""
    step.semantic_projection_hash = projection_hash(projection)
    projection["binding"]["projection_hash"] = step.semantic_projection_hash


class ComparedFieldTests(SummaryCase):
    async def test_a_compared_field_is_stored_text_in_the_summary_and_masked_on_the_page(self):
        plan = await self.plan()
        for field in COMPARED:
            for find, text in FINDS.items():
                with self.subTest(field=field, find=find):
                    changed = deepcopy(plan)
                    plant(changed, field, text)
                    projection = deepcopy(changed.operations[0].semantic_projection)
                    summary = self.summary(changed)
                    [row] = summary["operation_summaries"]
                    self.assertEqual(row[field], text)
                    self.assertEqual(row["semantic_projection"], projection)
                    _rows, error = _bounded_operation_summaries(summary)
                    # A step number is no text: the page refuses the plan.
                    self.assertEqual(error is None, field != "order", error)
                    page = self.shown(summary)
                    self.hidden(page, find)
                    if field != "order":
                        self.assertIn("Approve exact plan", page)
                        self.assertIn("REDACTED", page)

    async def test_the_page_masks_each_field_of_a_step_before_it_cuts(self):
        plan = await self.plan()
        [row] = self.summary(plan)["operation_summaries"]
        row = {**row, "resource_type": "helper", "semantic_projection": None}
        limits = {
            "order": 16, "operation_id": 64, "action": 80, "resource_type": 64,
            "helper_type": 32, "target_id": 160, "risk_level": 32,
            "depends_on": 64, "risk_reasons": 300, "warnings": 500,
        }
        for field, limit in limits.items():
            for find, text in FINDS.items():
                # In whole, and with the limit behind its first characters.
                for lead in (0, limit - 9, limit - 6):
                    with self.subTest(field=field, find=find, lead=lead):
                        value = "." * (lead - 1) + " " * bool(lead) + text
                        page = _render_operation_summaries([{
                            **row, field: [value] if isinstance(row[field], list) else value,
                        }])
                        self.hidden(page, find)
                        if lead:
                            self.assertNotIn(". " + text[:4], page)
                        elif limit > 16:  # No marker is split: here none fits.
                            self.assertIn("REDACTED", page)

    async def test_a_row_and_its_projection_that_differ_are_still_refused(self):
        plan = await self.plan()
        for field in COMPARED:
            with self.subTest(field=field):
                changed = deepcopy(plan)
                plant(changed, field, FINDS["github"])
                if field == "risk_level":
                    changed.operations[0].risk.level = plan.operations[0].risk.level
                else:
                    setattr(changed.operations[0], field, FINDS["sk"])
                summary = self.summary(changed)
                self.assertIsNotNone(_bounded_operation_summaries(summary)[1])
                page = self.shown(summary)
                self.assertNotIn("Approve exact plan", page)
                self.hidden(page, "github")
                self.hidden(page, "sk")

    async def test_the_challenge_id_stays_whole(self):
        plan = await self.plan()
        for find in ("sk", "github", "wrapped_spaces"):
            with self.subTest(find=find):
                changed = deepcopy(plan)
                changed.approval.challenge_id = FINDS[find]
                self.assertEqual(
                    self.summary(changed)["challenge_id"], FINDS[find]
                )


class ProjectionTests(SummaryCase):
    async def test_a_projection_is_as_stored_whatever_stands_beside_it(self):
        plan = await self.plan("open_wrapped")
        stored = deepcopy(plan.operations[0].semantic_projection)
        for find, text in {"": "", **FINDS}.items():
            with self.subTest(beside=find):
                changed = deepcopy(plan)
                changed.title = "Title " + text
                changed.operations[0].warnings = [text]
                summary = self.summary(changed)
                self.assertEqual(
                    summary["operation_summaries"][0]["semantic_projection"], stored
                )
                self.assertIsNone(_bounded_operation_summaries(summary)[1])

    async def test_a_changed_projection_is_still_refused(self):
        plan = await self.plan("open_wrapped")
        plan.operations[0].semantic_projection["changes"][0]["after"]["value"] = "calls " + FINDS["sk"]
        summary = self.summary(plan)
        self.assertIsNotNone(_bounded_operation_summaries(summary)[1])
        page = self.shown(summary)
        self.assertNotIn("Approve exact plan", page)
        self.hidden(page, "sk")

    async def test_a_dashboard_projection_is_as_stored(self):
        for find, text in FINDS.items():
            with self.subTest(find=find):
                await self.open(STORES["dashboard"][find], self.root / ("board-" + find))
                created = self.plans["open"]
                plan = self.repository.get(created["plan_id"])
                stored = deepcopy(plan.proposed_config["dashboard_update"]["approval_projection"])
                plan.title = "Title " + text
                summary = self.summary(plan)
                self.assertEqual(summary["dashboard_review"]["approval_projection"], stored)
                self.assertIsNone(_bounded_dashboard_review(summary)[1])
                page = self.shown(summary)
                self.hidden(page, find)
                self.assertIn("Approve exact plan", page)
                # The rest of the proposal is masked in the summary itself.
                changed = deepcopy(plan)
                changed.proposed_config["dashboard_update"]["description"] = text
                review = self.summary(changed)["dashboard_review"]
                self.assertEqual(review["approval_projection"], stored)
                self.hidden(review["description"], find)


class PathTests(unittest.TestCase):
    """The path of a change, where a ``/`` in a key is ``~1`` and a ``~`` is ``~0``."""

    def shown(self, path: str, *secrets: str) -> tuple[str, bool]:
        self.addCleanup(secret_set.reset)
        secret_set.configure(secrets)
        page = _render_complete_dashboard_projection([{
            "operation_id": "made-up", "operation": "replace", "path": path,
            "previous": {"state": "absent"}, "proposed": {"state": "absent"},
        }])
        text, hidden = _shown_path(path)
        self.assertIn(f"<th>Exact path</th><td><code>{text}</code>", page)
        self.assertEqual("displayed completely" in page, not hidden)
        for secret in secrets:
            for form in (secret, secret.replace("~", "~0").replace("/", "~1")):
                self.assertNotIn(form, page)
        return text, hidden

    def test_a_secret_with_a_slash_or_a_tilde_is_hidden_in_its_key(self):
        for part, *secrets in (
            ("secret~1part", "secret/part", "secret~part"),
            ("secret~0part", "secret/part", "secret~part"),
            # ``~01`` is a ``~`` and a 1: the slash has to be read first.
            ("secret~01part", "secret~1part"),
        ):
            with self.subTest(part=part):
                self.assertEqual(
                    self.shown("/views/0/cards/0/" + part, *secrets),
                    ("/views/0/cards/0/[REDACTED:token]", True),
                )

    def test_two_readings_that_hide_different_text_hide_the_whole_path(self):
        self.assertEqual(
            self.shown("/views/0/cards/0/secret~1part", "views/0/cards", "secret/part"),
            ("[REDACTED:token]", True),
        )

    def test_a_path_without_a_secret_is_shown_as_it_is(self):
        path = "/views/0/cards/0/other~1part~0x"
        self.assertEqual(self.shown(path, "secret/part"), (path, False))


class MaskedFieldTests(SummaryCase):
    async def test_every_other_text_is_masked_in_the_summary(self):
        plan = await self.plan("open_wrapped")

        def note(changed, text): changed.approval.request_note = text
        def change(name):
            def put(changed, text):
                changed.dry_run_results["changed_fields"] = [{**CHANGE, name: text}]
            return put
        def step(name):
            def put(changed, text): setattr(changed.operations[0], name, [text])
            return put
        def reasons(changed, text): changed.operations[0].risk.reasons = [text]
        def codes(changed, text):
            # The class takes known codes only; a text here is masked all the same.
            object.__setattr__(changed.policy_decision, "reason_codes", (text,))

        # name -> (put it, read it from the summary)
        places = {
            "title": (lambda c, t: setattr(c, "title", t), lambda s: s["title"]),
            "description": (lambda c, t: setattr(c, "description", t), lambda s: s["description"]),
            "target_type": (lambda c, t: setattr(c.target, "target_type", t), lambda s: s["target_type"]),
            "plan target_id": (lambda c, t: setattr(c.target, "target_id", t), lambda s: s["target_id"]),
            "warnings": (lambda c, t: setattr(c, "warnings", [t]), lambda s: s["warnings"][0]),
            "request_note": (note, lambda s: s["request_note"]),
            "policy_reason_codes": (codes, lambda s: s["policy_reason_codes"][0]),
            "depends_on": (step("depends_on"), lambda s: s["operation_summaries"][0]["depends_on"][0]),
            "step warnings": (step("warnings"), lambda s: s["operation_summaries"][0]["warnings"][0]),
            "risk_reasons": (reasons, lambda s: s["operation_summaries"][0]["risk_reasons"][0]),
            **{
                "changed " + name: (change(name), lambda s, name=name: s["changed_fields"][0][name])
                for name in CHANGE
            },
        }
        for place, (put, read) in places.items():
            for find, text in FINDS.items():
                with self.subTest(place=place, find=find):
                    changed = deepcopy(plan)
                    put(changed, "It read " + text)
                    summary = self.summary(changed)
                    self.hidden(read(summary), find)
                    self.assertRegex(read(summary), r"^It read .*\[REDACTED")
                    self.hidden(self.shown(summary), find)

    async def test_a_cut_never_shows_a_part_of_a_secret_or_of_a_marker(self):
        plan = await self.plan("open_wrapped")

        def put_change(name):
            return lambda c, t: c.dry_run_results.update(changed_fields=[{**CHANGE, name: t}])

        places = {
            "title": (160, lambda c, t: setattr(c, "title", t), lambda s: s["title"]),
            "description": (
                MAX_DESCRIPTION_CHARS, lambda c, t: setattr(c, "description", t),
                lambda s: s["description"],
            ),
            "warnings": (500, lambda c, t: setattr(c, "warnings", [t]), lambda s: s["warnings"][0]),
            "request_note": (
                500, lambda c, t: setattr(c.approval, "request_note", t), lambda s: s["request_note"],
            ),
            "field": (160, put_change("field"), lambda s: s["changed_fields"][0]["field"]),
            "before": (500, put_change("before"), lambda s: s["changed_fields"][0]["before"]),
            "after": (500, put_change("after"), lambda s: s["changed_fields"][0]["after"]),
        }
        rest = re.compile(r"(/(private_)?)?(\[REDACTED[^\]\[]*\]( z*)?)?")
        for place, (limit, put, read) in places.items():
            for find in ("wrapped", "phrase_wrapped", "github", "generated_path"):
                text = FINDS[find]
                for into in range(1, len(text), 3):
                    with self.subTest(place=place, find=find, into=into):
                        # The limit falls ``into`` characters into the secret.
                        before = ("." * (limit - into - 1)) + " "
                        changed = deepcopy(plan)
                        put(changed, before + text + " " + "z" * 80)
                        value = read(self.summary(changed))
                        self.assertLessEqual(len(value), limit)
                        self.assertTrue(value.startswith(before))
                        after = value[len(before):]
                        self.assertTrue(
                            rest.fullmatch(after) or "/private_".startswith(after), after
                        )


class ReaderTests(unittest.TestCase):
    def test_who_reads_the_summary(self):
        """A new reader gets stored text in eight fields and must mask it."""

        names = {
            "_review_summary", "pending_external_reviews", "pending_external_review",
            "issue_external_csrf",
        }
        found = set()
        for path in sorted(PACKAGE.rglob("*.py")):
            tree = ast.parse(path.read_text("utf-8"))
            for function in ast.walk(tree):
                if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(function):
                    name = node.attr if isinstance(node, ast.Attribute) else (
                        node.value if isinstance(node, ast.Constant) else None
                    )
                    if isinstance(name, str) and name in names:
                        found.add((path.relative_to(PACKAGE).as_posix(), function.name, name))
        service, web = "governance/service.py", "approval_web.py"
        self.assertEqual(found - {(service, "pending_external_reviews", "pending_external_reviews")}, {
            (service, "pending_external_reviews", "_review_summary"),
            (service, "pending_external_review", "_review_summary"),
            (service, "issue_external_csrf", "_review_summary"),
            # Sends the ids of the plan and of the challenge, no text of either.
            ("application.py", "_serve", "pending_external_reviews"),
            (web, "inbox", "pending_external_reviews"),
            (web, "review", "pending_external_review"),
            (web, "review", "issue_external_csrf"),
            # Counts them.
            (web, "_decide", "pending_external_reviews"),
        })


if __name__ == "__main__":
    unittest.main()
