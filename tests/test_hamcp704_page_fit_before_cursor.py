"""HAMCP-704: handoff and reliability fit a page to the reply ceiling before its cursor.

``handoff_generation`` and ``automation_reliability_analysis`` used to issue
the cursor for the page the detail level allowed and then let the general
reply trimmer cut that page, so rows the trimmer dropped were skipped by the
cursor. Each page (first and continuation) is now fitted to
``response_limit - ENVELOPE_RESERVE_CHARS`` before its cursor exists, the
pattern of ``change_impact_analysis`` (HAMCP-666):

- a page shortened by the ceiling states ``clamped`` and
  ``clamp_reason: "response_size_limit"``;
- a page that cannot hold even one row is refused with
  ``analysis_unavailable`` and ``complete_page_exceeds_response_budget``;
- a walk delivers every row exactly once from one provider call;
- reliability's summary ``root_cause_groups`` is whole, or states
  ``total_groups`` and why it is shorter, never a silent cut.

The services are built with ``response_limit`` set to the ceiling under
test; the tool's own trimmer gets the same ceiling. All values are
synthetic. ``tests/test_hamcp704_large_house_reply_bound.py`` covers
configuration_integrity_analysis on the same large-house terms.
"""
import dataclasses
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering.handoff import service as handoff_module  # noqa: E402
from ha_mcp_engineering.handoff.service import HandoffGenerationService  # noqa: E402
from ha_mcp_engineering.observability import METRICS  # noqa: E402
from ha_mcp_engineering.reliability import service as reliability_module  # noqa: E402
from ha_mcp_engineering.reliability.service import AutomationReliabilityAnalysisService  # noqa: E402
from ha_mcp_engineering.tools import analysis  # noqa: E402
import test_automation_reliability_analysis as reliability_fixtures  # noqa: E402
import test_handoff_generation as handoff_fixtures  # noqa: E402

LIMIT = 60_000
SMALL_LIMIT = 20_000
# Too small for the reply envelope and one row together.
TINY_LIMIT = 1_500
HANDOFF_ITEMS = 120
RELIABILITY_REFERENCES = 100
RETENTION_WARNING = "The bounded handoff item retention limit was reached."


class ReplyBound(unittest.IsolatedAsyncioTestCase):
    def assert_within(self, raw, budget):
        self.assertLessEqual(len(raw), budget)
        self.assertLessEqual(len(raw.encode("utf-8")), budget)

    def assert_page_states_its_size(self, reply, rows_key, label):
        """A page is whole, or says why it holds fewer rows than were asked for."""
        self.assertTrue(reply["success"], (label, reply.get("error_code"), reply.get("details")))
        # A reply the general trimmer cut is not a page the cursor can trust.
        self.assertNotIn("response_completeness", reply, label)
        data = reply["data"]
        pagination = data["pagination"]
        self.assertEqual(pagination["returned"], len(data[rows_key]), label)
        self.assertEqual(bool(pagination["next_cursor"]), pagination["has_more"], label)
        if pagination["has_more"]:
            self.assertGreater(len(data[rows_key]), 0, label)
            if len(data[rows_key]) < pagination["requested_limit"]:
                self.assertTrue(pagination["clamped"], label)
                self.assertTrue(pagination["clamp_reason"], label)

    def assert_refused_for_budget(self, raw, reply, budget):
        self.assert_within(raw, budget)
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "analysis_unavailable")
        self.assertEqual(reply["details"].get("reason"), "complete_page_exceeds_response_budget")


# -- handoff -----------------------------------------------------------------

class LargeHandoffProvider(handoff_fixtures.FakeProvider):
    """The handoff fixture with every bounded text field at its bound."""

    def __init__(self, *, item_truncated=False, **kwargs):
        super().__init__(**kwargs)
        self.item_truncated = item_truncated

    async def fetch(self, request):
        result = await super().fetch(request)
        bundle = result.data
        bundle.items[:] = [dataclasses.replace(item, title="T" * 200, summary="S" * 800)
                           for item in bundle.items]
        for ref, evidence in list(bundle.evidence.items()):
            bundle.evidence[ref] = dataclasses.replace(evidence, summary="E" * 500)
        if self.item_truncated:
            result = dataclasses.replace(result, data=dataclasses.replace(bundle, item_truncated=True))
        return result


def handoff_service(budget, count=HANDOFF_ITEMS, short=False, **kwargs):
    # short: the plain fixture's small items, which fill a page close enough
    # to the ceiling that the envelope reserve decides whether it fits.
    provider = (handoff_fixtures.FakeProvider if short else LargeHandoffProvider)(item_count=count, **kwargs)
    service = HandoffGenerationService(
        provider, cursor_key=b"synthetic-hamcp704-handoff-key-0", response_limit=budget,
    )
    return service, provider


async def handoff_reply(service, *, budget, **arguments):
    arguments = {"handoff_type": "system_status", "detail_level": "standard",
                 "output_format": "structured", "limit": 100, "cursor": "", **arguments}
    with patch.object(analysis, "HANDOFF_GENERATION", SimpleNamespace(require=lambda: service)), \
            patch.object(analysis, "SETTINGS", SimpleNamespace(response_size_limit=budget)):
        raw = await analysis.handoff_generation(**arguments)
    return raw, json.loads(raw)


class HandoffPageFitTests(ReplyBound):
    async def walk(self, *, budget, detail_level="standard", output_format="structured",
                   count=HANDOFF_ITEMS, **kwargs):
        service, provider = handoff_service(budget, count=count, **kwargs)
        cursor, ids, replies = "", [], []
        for _ in range(count + 1):
            raw, reply = await handoff_reply(
                service, budget=budget, detail_level=detail_level,
                output_format=output_format, cursor=cursor)
            label = (detail_level, output_format, budget, len(ids))
            self.assert_within(raw, budget)
            self.assert_page_states_its_size(reply, "handoff_items", label)
            replies.append(reply)
            ids.extend(row["item_id"] for row in reply["data"]["handoff_items"])
            cursor = reply["data"]["pagination"]["next_cursor"]
            if not cursor:
                break
        else:
            self.fail("the walk did not end")
        self.assertEqual(len(ids), count, (detail_level, output_format, budget))
        self.assertEqual(len(set(ids)), count, "an item was delivered twice")
        self.assertEqual(provider.calls, 1)
        return replies

    async def test_every_detail_level_walks_whole_under_the_default_ceiling(self):
        for detail_level in ("summary", "standard", "evidence"):
            with self.subTest(detail_level=detail_level):
                self.assertGreater(len(await self.walk(budget=LIMIT, detail_level=detail_level)), 1)

    async def test_structured_and_markdown_walk_whole_under_the_default_ceiling(self):
        for output_format in ("markdown", "both"):
            with self.subTest(output_format=output_format):
                replies = await self.walk(budget=LIMIT, output_format=output_format)
                for reply in replies:
                    self.assertTrue(reply["data"]["rendered_markdown"])

    async def test_standard_detail_walks_whole_under_a_small_ceiling(self):
        await self.walk(budget=SMALL_LIMIT, detail_level="standard")

    async def test_short_items_leave_room_for_the_envelope(self):
        # Cursor r1 H704-RESERVE: large items never fill a page close enough to
        # the ceiling to need the envelope reserve; many short items do, and
        # without it the reply trimmer cuts items the cursor has passed.
        replies = await self.walk(budget=SMALL_LIMIT, count=80, short=True)
        self.assertGreater(len(replies), 1)
        # The pages are full: a first page within one envelope of the ceiling.
        first = json.dumps(replies[0], separators=(",", ":"))
        self.assertGreater(len(first), SMALL_LIMIT - handoff_module.ENVELOPE_RESERVE_CHARS - 2_000)

    async def test_a_small_handoff_is_one_whole_page(self):
        service, _provider = handoff_service(LIMIT, count=3)
        raw, reply = await handoff_reply(service, budget=LIMIT)
        self.assert_within(raw, LIMIT)
        self.assert_page_states_its_size(reply, "handoff_items", "small")
        pagination = reply["data"]["pagination"]
        self.assertEqual(pagination["returned"], 3)
        self.assertIsNone(pagination["next_cursor"])
        self.assertFalse(pagination["clamped"])
        self.assertIsNone(pagination["clamp_reason"])

    async def test_a_budget_shortened_page_states_the_ceiling(self):
        for cursor_page in (False, True):
            with self.subTest(continuation=cursor_page):
                service, _provider = handoff_service(SMALL_LIMIT)
                raw, reply = await handoff_reply(service, budget=SMALL_LIMIT, limit=50)
                if cursor_page:
                    raw, reply = await handoff_reply(
                        service, budget=SMALL_LIMIT, limit=50,
                        cursor=reply["data"]["pagination"]["next_cursor"])
                self.assert_within(raw, SMALL_LIMIT)
                pagination = reply["data"]["pagination"]
                self.assertLess(pagination["returned"], 50)
                self.assertTrue(pagination["clamped"])
                self.assertEqual(pagination["clamp_reason"], "response_size_limit")

    async def test_a_row_that_cannot_fit_is_refused_with_a_typed_reason(self):
        service, _provider = handoff_service(TINY_LIMIT)
        raw, reply = await handoff_reply(service, budget=TINY_LIMIT, limit=1)
        self.assert_refused_for_budget(raw, reply, TINY_LIMIT)

    async def test_a_continuation_page_that_cannot_fit_is_refused(self):
        service, _provider = handoff_service(SMALL_LIMIT)
        _raw, reply = await handoff_reply(service, budget=SMALL_LIMIT)
        returned = reply["data"]["pagination"]["returned"]
        (snapshot,) = service.snapshots.values.values()
        snapshot.page_ends[returned] = returned
        invalid, failures = METRICS.handoff_invalid_cursor_events, METRICS.handoff_failures
        raw, reply = await handoff_reply(
            service, budget=SMALL_LIMIT, cursor=reply["data"]["pagination"]["next_cursor"])
        self.assert_refused_for_budget(raw, reply, SMALL_LIMIT)
        # A budget refusal is not a bad cursor.
        self.assertEqual(METRICS.handoff_invalid_cursor_events, invalid)
        self.assertEqual(METRICS.handoff_failures, failures + 1)

    async def test_a_paged_handoff_keeps_each_warning_once(self):
        # Fixed in passing: the snapshot used to drop the last warning (the
        # retention warning) and keep the paginated one, which each
        # continuation then added again.
        replies = await self.walk(budget=SMALL_LIMIT, item_truncated=True)
        for number, reply in enumerate(replies):
            warnings = reply["warnings"]
            with self.subTest(page=number):
                self.assertEqual(warnings.count(RETENTION_WARNING), 1, warnings)
                more = reply["data"]["pagination"]["has_more"]
                self.assertEqual(warnings.count(handoff_module.PAGINATED_WARNING), int(more), warnings)


# -- automation reliability -------------------------------------------------

def reliability_bundle(count=RELIABILITY_REFERENCES):
    """One automation that cites many missing, registry-disabled entities."""
    references = [
        {"entity_id": f"sensor.synthetic_large_{i}_" + "e" * 40, "status": "missing", "registry_disabled": True,
         "config_path": "$.action" + ".synthetic_nested" * 4 + f"[{i}].entity_id", "relation": "action"}
        for i in range(count)
    ]
    return reliability_fixtures.bundle(references=references)


def reliability_service(budget, count=RELIABILITY_REFERENCES):
    provider = reliability_fixtures.FakeProvider(reliability_bundle(count))
    service = AutomationReliabilityAnalysisService(
        provider, clock=lambda: reliability_fixtures.ANALYSIS_INSTANT, response_limit=budget,
    )
    return service, provider


async def reliability_reply(service, *, budget, **arguments):
    arguments = {"automation_id": reliability_fixtures.AUTOMATION_ID, "detail_level": "standard",
                 "limit": 100, "cursor": "", **arguments}
    with patch.object(analysis, "RELIABILITY_ANALYSIS", SimpleNamespace(require=lambda: service)), \
            patch.object(analysis, "SETTINGS", SimpleNamespace(response_size_limit=budget)):
        raw = await analysis.automation_reliability_analysis(**arguments)
    return raw, json.loads(raw)


class ReliabilityPageFitTests(ReplyBound):
    async def walk(self, *, budget, detail_level, count=RELIABILITY_REFERENCES):
        service, provider = reliability_service(budget, count)
        cursor, ids, total, pages = "", [], None, 0
        for _ in range(4 * count + 1):
            raw, reply = await reliability_reply(service, budget=budget, detail_level=detail_level, cursor=cursor)
            label = (detail_level, budget, len(ids))
            self.assert_within(raw, budget)
            self.assert_page_states_its_size(reply, "findings", label)
            pagination = reply["data"]["pagination"]
            total = pagination["total"] if total is None else total
            self.assertEqual(pagination["total"], total, label)
            ids.extend(row["finding_id"] for row in reply["data"]["findings"])
            pages += 1
            cursor = pagination["next_cursor"]
            if not cursor:
                break
        else:
            self.fail("the walk did not end")
        self.assertEqual(len(ids), total, (detail_level, budget))
        self.assertEqual(len(set(ids)), total, "a finding was delivered twice")
        self.assertEqual(len(provider.calls), 1)
        return pages

    async def test_standard_and_evidence_walk_whole_under_the_default_ceiling(self):
        for detail_level in ("standard", "evidence"):
            with self.subTest(detail_level=detail_level):
                self.assertGreater(await self.walk(budget=LIMIT, detail_level=detail_level), 1)

    async def test_standard_and_evidence_walk_whole_under_a_small_ceiling(self):
        for detail_level in ("standard", "evidence"):
            with self.subTest(detail_level=detail_level):
                await self.walk(budget=SMALL_LIMIT, detail_level=detail_level)

    async def test_a_page_that_fits_is_unchanged(self):
        service, _provider = reliability_service(LIMIT, count=5)
        raw, reply = await reliability_reply(service, budget=LIMIT)
        self.assert_within(raw, LIMIT)
        self.assert_page_states_its_size(reply, "findings", "small")
        pagination = reply["data"]["pagination"]
        self.assertEqual(pagination["returned"], pagination["total"])
        self.assertFalse(pagination["clamped"])
        self.assertIsNone(pagination["clamp_reason"])

    async def test_a_budget_shortened_page_states_the_ceiling(self):
        for cursor_page in (False, True):
            with self.subTest(continuation=cursor_page):
                service, _provider = reliability_service(SMALL_LIMIT)
                raw, reply = await reliability_reply(service, budget=SMALL_LIMIT)
                if cursor_page:
                    raw, reply = await reliability_reply(
                        service, budget=SMALL_LIMIT, cursor=reply["data"]["pagination"]["next_cursor"])
                self.assert_within(raw, SMALL_LIMIT)
                pagination = reply["data"]["pagination"]
                self.assertLess(pagination["returned"], 100)
                self.assertTrue(pagination["clamped"])
                self.assertEqual(pagination["clamp_reason"], "response_size_limit")

    async def test_a_row_that_cannot_fit_is_refused_with_a_typed_reason(self):
        service, _provider = reliability_service(TINY_LIMIT)
        raw, reply = await reliability_reply(service, budget=TINY_LIMIT, limit=1)
        self.assert_refused_for_budget(raw, reply, TINY_LIMIT)

    async def test_a_continuation_page_that_cannot_fit_is_refused(self):
        service, _provider = reliability_service(SMALL_LIMIT)
        _raw, reply = await reliability_reply(service, budget=SMALL_LIMIT)
        service.response_limit = TINY_LIMIT
        raw, reply = await reliability_reply(
            service, budget=SMALL_LIMIT, cursor=reply["data"]["pagination"]["next_cursor"])
        self.assert_refused_for_budget(raw, reply, SMALL_LIMIT)

    async def test_whole_summary_groups_state_their_total(self):
        service, _provider = reliability_service(LIMIT, count=5)
        raw, reply = await reliability_reply(service, budget=LIMIT, detail_level="summary")
        self.assert_within(raw, LIMIT)
        data = reply["data"]
        self.assertEqual(len(data["root_cause_groups"]), data["unique_root_cause_count"])
        self.assertEqual(data["total_groups"], data["unique_root_cause_count"])
        self.assertIs(data["root_cause_groups_truncated"], False)
        self.assertIsNone(data["root_cause_groups_truncation_reason"])
        self.assertNotIn(reliability_module.GROUPS_CUT_WARNING, reply["warnings"])

    async def test_summary_root_cause_groups_are_never_silently_cut(self):
        # The summary list is bounded with total_groups and a stated reason;
        # detail_level standard pages every group (flagged for the architect).
        service, _provider = reliability_service(SMALL_LIMIT)
        raw, reply = await reliability_reply(service, budget=SMALL_LIMIT, detail_level="summary", limit=20)
        self.assert_within(raw, SMALL_LIMIT)
        self.assertTrue(reply["success"], (reply.get("error_code"), reply.get("details")))
        self.assertNotIn("response_completeness", reply)
        data = reply["data"]
        self.assertGreater(len(data["root_cause_groups"]), 0)
        self.assertLess(len(data["root_cause_groups"]), data["unique_root_cause_count"])
        self.assertEqual(data["total_groups"], data["unique_root_cause_count"])
        self.assertIs(data["root_cause_groups_truncated"], True)
        self.assertEqual(data["root_cause_groups_truncation_reason"], "response_size_limit")
        self.assertIn(reliability_module.GROUPS_CUT_WARNING, reply["warnings"])
        self.assertEqual(data["analysis_limitations"], reply["warnings"])

    async def test_the_summary_group_cap_is_stated(self):
        # 150 references make 300 groups, past the 100-group summary cap; the
        # ceiling is wide enough that the cap, not the ceiling, cuts the list.
        budget = 200_000
        service, _provider = reliability_service(budget, count=150)
        raw, reply = await reliability_reply(service, budget=budget, detail_level="summary", limit=1)
        self.assert_within(raw, budget)
        data = reply["data"]
        self.assertGreater(data["unique_root_cause_count"], reliability_module.MAX_SUMMARY_GROUPS)
        self.assertEqual(data["total_groups"], data["unique_root_cause_count"])
        self.assertEqual(len(data["root_cause_groups"]), reliability_module.MAX_SUMMARY_GROUPS)
        self.assertIs(data["root_cause_groups_truncated"], True)
        self.assertEqual(data["root_cause_groups_truncation_reason"], "maximum_groups")
        self.assertIn(reliability_module.GROUPS_CAPPED_WARNING, reply["warnings"])
        self.assertNotIn(reliability_module.GROUPS_CUT_WARNING, reply["warnings"])

    async def test_standard_detail_pages_every_group_the_summary_cut(self):
        service, _provider = reliability_service(SMALL_LIMIT)
        _raw, summary = await reliability_reply(service, budget=SMALL_LIMIT, detail_level="summary")
        service, _provider = reliability_service(SMALL_LIMIT)
        cursor, groups = "", set()
        while True:
            _raw, reply = await reliability_reply(service, budget=SMALL_LIMIT, cursor=cursor)
            groups.update(group["root_cause_group_id"] for group in reply["data"]["root_cause_groups"])
            cursor = reply["data"]["pagination"]["next_cursor"]
            if not cursor:
                break
        self.assertEqual(len(groups), summary["data"]["total_groups"])


if __name__ == "__main__":
    unittest.main()
