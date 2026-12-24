"""HAMCP-738 D1a (architect self-save ruling, 2.18): the walk's own
lifecycle saves do not drop its own rows; another writer's save still does.

``async_list_plans`` loads each candidate through ``_resolved_plan_ids``,
which runs ``_resolve_lifecycle``: a plan whose lifetime or challenge has
lapsed is expired there and saved, and every save bumps the store
generation that ``record_fence`` holds. Measured at 61bdc5e3 on CI_HOUSE
with 14 lapsed plans, the first page came back partial with 7 of 20 rows
(18 self-saves, 13 rows dropped). The walk now counts the generation bumps
it caused and the end-of-walk check allows exactly those.

Fixture: ``tests.load_fixture.CI_HOUSE``, written by the current code
(provenance there). Offline; the synthetic Core only.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT),
]

from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from tests.load_fixture import (  # noqa: E402
    CI_HOUSE,
    HouseTemplate,
    lifted_time_budgets,
    release_shared_house_template,
    shared_house_template,
)

_TEMPLATE: HouseTemplate | None = None
AWAITING = "awaiting_approval"


def setUpModule() -> None:
    global _TEMPLATE
    logging.disable(logging.CRITICAL)
    _TEMPLATE = shared_house_template(CI_HOUSE)


def tearDownModule() -> None:
    release_shared_house_template(CI_HOUSE)
    logging.disable(logging.NOTSET)


class WalkSelfSaveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        if _TEMPLATE is None:
            self.skipTest("the house template was not built")
        self.scratch = tempfile.TemporaryDirectory(prefix="hamcp738-self-")
        self.budgets = lifted_time_budgets()
        self.budgets.__enter__()
        self.house = await _TEMPLATE.open_copy(Path(self.scratch.name) / "house")
        self.service = self.house.service
        self.repository = self.service.repository
        job = self.service.projection_rebuild_job()
        if job is not None:
            await job
        self.assertEqual(self.lapsed(), [])

    async def asyncTearDown(self) -> None:
        await self.service.aclose_projection_rebuild()
        self.house.close()
        self.budgets.__exit__(None, None, None)
        self.scratch.cleanup()

    def lapsed(self) -> list[str]:
        """Plans whose stored lifecycle is behind the clock (not saved yet)."""

        lapsed = []
        for plan_id in self.repository.navigation_plan_ids():
            plan = self.repository.get(plan_id)
            projected = self.service._project_effective_lifecycle(plan)
            if (
                projected.status != plan.status
                or projected.approval.state != plan.approval.state
            ):
                lapsed.append(plan_id)
        return lapsed

    def lapse_all(self) -> list[str]:
        """Past every open plan's 120-minute lifetime."""

        self.house.clock[0] += timedelta(hours=3)
        lapsed = self.lapsed()
        # 8 pending, 4 approved-unapplied, 2 pending large deletes, and the 2
        # interrupted applies, whose plans now stay open (HAMCP-797).
        self.assertEqual(len(lapsed), 16)
        return lapsed

    async def walk(self, status: str = "", limit: int = 20) -> list[dict]:
        pages, cursor = [], ""
        while True:
            page = await self.service.async_list_plans(
                status, limit, cursor=cursor
            )
            pages.append(page)
            if not page["has_more"]:
                return pages
            cursor = page["next_cursor"]

    def assert_complete(self, page: dict) -> None:
        self.assertEqual(page["projection_index"]["status"], "current")
        self.assertIs(page["partial"], False)
        self.assertNotIn("moved_candidates", page)

    async def test_the_walks_own_lapse_saves_keep_every_row(self) -> None:
        expected = self.repository.navigation_plan_ids()
        lapsed = self.lapse_all()
        on_page_one = set(expected[:20])
        self.assertTrue(set(lapsed) <= on_page_one)
        before = self.repository.generation
        pages = await self.walk()
        # The walk saved every lapse itself.
        self.assertGreaterEqual(self.repository.generation - before, 14)
        self.assertEqual(self.lapsed(), [])
        for plan_id in lapsed:
            self.assertEqual(self.repository.get(plan_id).status.value, "expired")
        for page in pages:
            self.assert_complete(page)
        self.assertEqual(pages[0]["returned"], 20)
        rows = [row["plan_id"] for page in pages for row in page["plans"]]
        self.assertEqual(rows, list(expected))
        statuses = {row["plan_id"]: row["status"] for row in pages[0]["plans"]}
        self.assertEqual({statuses[plan_id] for plan_id in lapsed}, {"expired"})

    def save_once_after_first_append(self, plan_id: str) -> list[str]:
        """Re-save ``plan_id`` from the loop, as another writer, at the
        yield after the walk's first row is appended."""

        loop = asyncio.get_running_loop()
        appended = []
        real = ChangeGovernanceService._fenced_plan_list_row
        repository = self.repository

        def fenced(service, row_plan_id, *args):
            row = yield from real(service, row_plan_id, *args)
            if not appended:
                appended.append(row_plan_id)
                loop.call_soon(
                    lambda: repository.save(repository.get(plan_id))
                )
            return row

        active = patch.object(
            ChangeGovernanceService, "_fenced_plan_list_row", fenced
        )
        active.start()
        self.addCleanup(active.stop)
        return appended

    async def test_an_external_save_mid_walk_still_marks_the_page_partial(
        self,
    ) -> None:
        candidates = self.repository.navigation_plan_ids()
        # Off the page: no row's own record changes, only the store.
        other = candidates[-1]
        lapsed = self.lapse_all()
        appended = self.save_once_after_first_append(other)
        before = self.repository.generation
        page = await self.service.async_list_plans("", 20)
        self.assertEqual(appended, [candidates[0]])
        # The walk's own saves and the one external save both happened.
        self.assertEqual(self.lapsed(), [])
        self.assertGreaterEqual(
            self.repository.generation - before, len(lapsed) + 1
        )
        self.assertNotIn(other, [row["plan_id"] for row in page["plans"]])
        self.assertEqual(page["projection_index"]["status"], "current")
        self.assertIs(page["partial"], True)
        self.assertGreater(page["moved_candidates"], 0)
        # Rows appended before the external save are dropped.
        self.assertLess(page["returned"], 20)
        # Nothing moves on the next walk.
        self.assert_complete(await self.service.async_list_plans("", 20))

    def lapse_older_half_of_awaiting(self) -> tuple[list[str], list[str]]:
        """Set the clock so the older half of the awaiting plans lapse."""

        awaiting = list(self.repository.navigation_plan_ids(status=AWAITING))
        expiry = {
            plan_id: datetime.fromisoformat(self.repository.get(plan_id).expires_at)
            for plan_id in awaiting
        }
        ordered = sorted(awaiting, key=lambda plan_id: expiry[plan_id])
        cut = len(ordered) // 2
        self.assertGreater(cut, 0)
        self.assertLess(expiry[ordered[cut - 1]], expiry[ordered[cut]])
        self.house.clock[0] = expiry[ordered[cut - 1]]
        lapsed = set(self.lapsed())
        self.assertEqual(lapsed, set(ordered[:cut]))
        kept = [plan_id for plan_id in awaiting if plan_id not in lapsed]
        return awaiting, kept

    async def test_a_status_filtered_page_keeps_its_rows_when_plans_lapse_out(
        self,
    ) -> None:
        awaiting, kept = self.lapse_older_half_of_awaiting()
        lapsed = len(awaiting) - len(kept)
        self.assertLessEqual(len(awaiting), 20)
        page = await self.service.async_list_plans(AWAITING, 20)
        # Every plan still awaiting approval is listed; none was dropped by
        # the walk's own saves.
        self.assertEqual([row["plan_id"] for row in page["plans"]], kept)
        # The lapsed plans left the filtered set during the walk: a real
        # change to the result set, so the page says partial and counts them.
        self.assertEqual(page["projection_index"]["status"], "current")
        self.assertIs(page["partial"], True)
        self.assertEqual(page["moved_candidates"], lapsed)
        self.assertEqual(self.lapsed(), [])
        # The next walk sees the settled set.
        again = await self.service.async_list_plans(AWAITING, 20)
        self.assert_complete(again)
        self.assertEqual([row["plan_id"] for row in again["plans"]], kept)

    async def test_a_paged_status_filtered_walk_lists_every_kept_plan(
        self,
    ) -> None:
        awaiting, kept = self.lapse_older_half_of_awaiting()
        lapsed = len(awaiting) - len(kept)
        pages = await self.walk(AWAITING, 2)
        rows = [row["plan_id"] for page in pages for row in page["plans"]]
        self.assertEqual(rows, kept)
        # Only a page that resolved a lapsed plan says partial; it counts the
        # plans that left the set, and its own rows are all there. A lapsed
        # plan yields no row, so that page reads on to the end of the set and
        # no cursor follows it.
        partial = [page for page in pages if page["partial"]]
        self.assertEqual(len(partial), 1)
        self.assertIs(partial[0], pages[-1])
        self.assertEqual(partial[0]["moved_candidates"], lapsed)
        self.assertFalse(partial[0]["has_more"])
        for page in pages[:-1]:
            self.assert_complete(page)
        self.assertEqual(self.lapsed(), [])


if __name__ == "__main__":
    unittest.main()
