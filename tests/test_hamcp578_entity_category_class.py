"""list_entity_registry rows carry entity_category (HAMCP-578).

Josh (Q18 b, option 1): each list_entity_registry row adds the registry
entry's ``entity_category`` as Core sends it, and both tool descriptions say
so: list_entity_registry names the field and get_entity, which reads
``/states`` (no entity_category there), points callers to
list_entity_registry. get_entity's output and reads are unchanged.

Pinned Core's ``config/entity_registry/list`` rows carry ``entity_category``
(the read gateway's registry contract,
search/core_contracts.py ROW_FIELDS["entity_registry"], lists it as an
optional string). Checked against source only, not a live Core.

The class check: every value shape (missing, null, config, diagnostic, an
unknown future string) against an oracle of the whole row. Offline and
synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

ROW_KEYS = ("entity_id", "name", "platform", "device_id", "area_id", "disabled_by", "hidden_by",
            "entity_category")
MISSING = object()
CATEGORIES = (MISSING, None, "config", "diagnostic", "synthetic_future_category")


def entry(index, category):
    row = {"entity_id": f"sensor.synthetic_{index:02}", "name": None, "original_name": f"Synthetic {index}",
           "platform": "synthetic", "device_id": f"dev{index}", "area_id": None, "disabled_by": None,
           "hidden_by": "user" if index % 2 else None, "unique_id": f"u{index}", "labels": []}
    if category is not MISSING:
        row["entity_category"] = category
    return row


def oracle(row):
    return {"entity_id": row["entity_id"], "name": row.get("name") or row.get("original_name"),
            "platform": row["platform"], "device_id": row["device_id"], "area_id": row["area_id"],
            "disabled_by": row["disabled_by"], "hidden_by": row["hidden_by"],
            "entity_category": row.get("entity_category")}


async def list_registry(rows, **kwargs):
    command = AsyncMock(return_value=rows)
    with patch.object(compatibility, "ws_command", new=command):
        payload = json.loads(await compatibility.list_entity_registry(**kwargs))
    command.assert_awaited_once_with({"type": "config/entity_registry/list"})
    return payload


class EntityCategoryRowTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_category_shape_against_the_oracle(self):
        rows = [entry(index, category) for index, category in enumerate(CATEGORIES)]
        payload = await list_registry(rows)
        self.assertTrue(payload["success"])
        entities = payload["data"]["entities"]
        self.assertEqual(entities, [oracle(row) for row in rows])
        for entity in entities:
            self.assertEqual(tuple(entity), ROW_KEYS)

    async def test_category_is_copied_not_inferred(self):
        payload = await list_registry([entry(0, "config"), entry(1, MISSING)])
        categories = [row["entity_category"] for row in payload["data"]["entities"]]
        self.assertEqual(categories, ["config", None])

    async def test_query_does_not_match_on_category(self):
        payload = await list_registry([entry(0, "diagnostic"), entry(1, None)], query="diagnostic")
        self.assertEqual(payload["data"]["entities"], [])
        self.assertEqual(payload["data"]["total"], 0)

    async def test_query_match_keeps_the_category(self):
        payload = await list_registry([entry(0, "diagnostic"), entry(1, None)], query="synthetic_00")
        self.assertEqual([row["entity_category"] for row in payload["data"]["entities"]], ["diagnostic"])

    async def test_cursor_walk_keeps_the_category_on_every_page(self):
        rows = [entry(index, CATEGORIES[index % len(CATEGORIES)]) for index in range(7)]
        seen, cursor = [], ""
        for _ in range(7):
            data = (await list_registry(rows, limit=3, cursor=cursor))["data"]
            seen.extend(data["entities"])
            if not data.get("has_more"):
                break
            cursor = data["next_cursor"]
        self.assertEqual(seen, [oracle(row) for row in rows])


class GetEntityUnchangedTests(unittest.IsolatedAsyncioTestCase):
    async def test_get_entity_reads_no_registry(self):
        # HAMCP-541 Q19(a) adds one GET /config for the zone; still no registry read.
        state = {"entity_id": "sensor.synthetic_00", "state": "1", "attributes": {"friendly_name": "Synthetic 0"}}
        rest = AsyncMock(side_effect=[state, {"time_zone": "UTC"}])
        command = AsyncMock(side_effect=AssertionError("no registry read"))
        with patch.object(compatibility, "rest", new=rest), patch.object(compatibility, "ws_command", new=command):
            payload = json.loads(await compatibility.get_entity("sensor.synthetic_00"))
        self.assertEqual([str(call.args[1]) for call in rest.await_args_list], ["/states/sensor.synthetic_00", "/config"])
        command.assert_not_awaited()
        self.assertEqual(payload["data"], state)
        self.assertNotIn("entity_category", payload["data"])


class DescriptionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tools = {tool.name: tool.description for tool in await get_registered_server().list_tools()}

    async def test_list_entity_registry_names_the_field(self):
        description = " ".join(self.tools["list_entity_registry"].split())
        self.assertIn("Each row also has entity_category as Core sends it: null, config or diagnostic.",
                      description)

    async def test_get_entity_points_to_list_entity_registry(self):
        description = " ".join(self.tools["get_entity"].split())
        self.assertTrue(description.startswith("Get full current state and all attributes for one entity."))
        self.assertIn("The state has no entity_category; list_entity_registry returns it.", description)


if __name__ == "__main__":
    unittest.main()
