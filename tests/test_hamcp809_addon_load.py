"""HAMCP-809 (A2 LOAD RULE): ``ha_get_app`` over the house's add-ons.

The house fixture (``load_fixture.HOUSE``) holds 40 add-ons, 25 started; the
large house holds 200, 120 started. Each guard of the A2 note's load rule:

- inventory is one GET ``/addons`` with no per-add-on info read;
- stats read at most 32 started add-ons, at most 4 in flight, and name the
  rest in ``stats_withheld``;
- the large house pages at 100 with an exact ``next_offset``;
- ``include_options`` reads only the list, Engineering's own info and the one
  named add-on's info.

Every add-on, slug and value is synthetic.
"""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402

from tests.load_fixture import CI_HOUSE, HOUSE, LARGE_HOUSE_ADDONS, house_addons  # noqa: E402
from tests.test_hamcp809_addon_options_gateway import options_record  # noqa: E402
from tests.test_hamcp809_get_app_native import Supervisor, call, stats_body  # noqa: E402
from tests.test_hamcp809_get_app_options import InventorySupervisor  # noqa: E402
from tests.test_hamcp809_get_app_options import call as options_call  # noqa: E402


def setUpModule():
    # D124b: the native route's policy is out of 2.19; publish it again for
    # these pins of the dormant code (HAMCP-860).
    from tests.support.dormant_native_get_app import enable_dormant_native_get_app_for_module

    enable_dormant_native_get_app_for_module()


def peak_stats():
    """A stats reply that records the most stats reads in flight at once."""

    state = {"active": 0, "peak": 0}

    async def stats(_request):
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        state["active"] -= 1
        return 200, stats_body()

    return stats, state


class HouseCompositionTests(unittest.TestCase):
    def test_the_house_holds_forty_addons_twenty_five_started(self):
        for composition in (HOUSE, CI_HOUSE):
            with self.subTest(composition=composition):
                items = house_addons(composition)
                self.assertEqual((composition.addons, composition.started_addons), (40, 25))
                self.assertEqual(len(items), 40)
                self.assertEqual(sum(item["state"] == "started" for item in items), 25)
                self.assertEqual(len({item["slug"] for item in items}), 40)
        large = house_addons(LARGE_HOUSE_ADDONS)
        self.assertEqual(len(large), 200)
        self.assertEqual(sum(item["state"] == "started" for item in large), 120)

    def test_the_addons_add_no_plan_or_task(self):
        # The add-ons are Supervisor inventory only (test_hamcp738 pins the
        # plan and task counts).
        self.assertEqual(LARGE_HOUSE_ADDONS.plans, HOUSE.plans)
        self.assertEqual(LARGE_HOUSE_ADDONS.applies, HOUSE.applies)


class HouseInventoryTests(unittest.TestCase):
    def test_inventory_is_one_list_read(self):
        supervisor = Supervisor(house_addons())
        reply, _ = call({"limit": 100}, supervisor)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(supervisor.keys(), ["list"])
        data = reply["data"]
        self.assertEqual((data["total_count"], data["count"]), (40, 40))
        self.assertEqual(data["summary"]["running"], 25)
        self.assertEqual(data["summary"]["updates_available"], 8)
        self.assertIsNone(data["next_offset"])

    def test_stats_read_every_started_addon_four_at_a_time(self):
        stats, state = peak_stats()
        supervisor = Supervisor(house_addons(), stats=stats)
        reply, _ = call({"include_stats": True, "limit": 100}, supervisor)
        keys = supervisor.keys()
        self.assertEqual(keys.count("list"), 1)
        self.assertEqual(keys.count("stats"), 25)
        self.assertEqual(set(keys), {"list", "stats"})
        self.assertLessEqual(state["peak"], sa.STATS_CONCURRENCY)
        self.assertGreater(state["peak"], 1, "the stats reads run concurrently")
        self.assertEqual(reply["data"]["stats_withheld"], [])
        self.assertEqual(reply["metadata"]["completeness"], "complete")

    def test_options_read_only_the_list_and_two_info_reads(self):
        records = {}
        for item in house_addons():
            record = options_record(item["slug"])
            record["state"] = item["state"]
            records[item["slug"]] = record
        supervisor = InventorySupervisor(records)
        target = house_addons()[7]["slug"]
        _, data, _ = options_call({"slug": target, "include_options": True}, supervisor)
        self.assertTrue(data["success"], data)
        self.assertEqual(supervisor.routes, ["list", "self_info", "info"])
        self.assertEqual(supervisor.requests[-1].values, (target,))
        self.assertEqual([app["slug"] for app in data["data"]["apps"]], [target])


class LargeHouseTests(unittest.TestCase):
    def test_pages_at_one_hundred_with_an_exact_next_offset(self):
        items = house_addons(LARGE_HOUSE_ADDONS)
        offset, pages, seen = 0, [], []
        while offset is not None:
            supervisor = Supervisor(copy.deepcopy(items))
            reply, _ = call({"offset": offset, "limit": 100}, supervisor)
            self.assertEqual(supervisor.keys(), ["list"])
            data = reply["data"]
            pages.append((data["offset"], data["count"], data["next_offset"]))
            seen.extend(app["slug"] for app in data["apps"])
            offset = data["next_offset"]
        self.assertEqual(pages, [(0, 100, 100), (100, 100, None)])
        self.assertEqual(seen, [item["slug"] for item in items])

    def test_stats_are_capped_at_thirty_two_and_the_rest_named(self):
        stats, state = peak_stats()
        supervisor = Supervisor(house_addons(LARGE_HOUSE_ADDONS), stats=stats)
        reply, _ = call({"include_stats": True, "limit": 100}, supervisor)
        self.assertEqual(supervisor.keys().count("stats"), sa.STATS_STARTED_CAP)
        self.assertEqual(sa.STATS_STARTED_CAP, 32)
        self.assertLessEqual(state["peak"], sa.STATS_CONCURRENCY)
        self.assertEqual(sa.STATS_CONCURRENCY, 4)
        data = reply["data"]
        # The first page holds 100 add-ons, all started (indexes 0-99 < 120).
        self.assertEqual(
            data["stats_withheld"], [f"local_synthetic_{index:03d}" for index in range(32, 100)]
        )
        self.assertEqual(reply["metadata"]["completeness"], "partial")
        read = [request.values[0] for request in supervisor.requests if request.route_key == "stats"]
        self.assertEqual(read, [f"local_synthetic_{index:03d}" for index in range(32)])


if __name__ == "__main__":
    unittest.main()
