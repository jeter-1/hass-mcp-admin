"""HAMCP-779 (S1): a plan that release beta.25 stored with a text only the
finder knows keeps its whole life; nothing that is shown of it holds the text.

The stores were written by the release's own code, see
``tests/generate_hamcp779_stored_plans.py``. Every value is made up; no live
Home Assistant.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

import hamcp779_stored_support as support  # noqa: E402
from hamcp779_stored_support import FINDS, STORES, UNDONE, StoredCase, files, holds  # noqa: E402

from ha_mcp_engineering.errors import GovernanceError  # noqa: E402
from ha_mcp_engineering.models.responses import dump_json  # noqa: E402


class FixtureTests(unittest.TestCase):
    def test_it_is_the_file_the_release_wrote(self):
        self.assertEqual(support.fixture_sha256(), support.SHA256)

    def test_every_new_find_is_really_in_its_plan(self):
        store = STORES["configuration"]
        for name, text in FINDS.items():
            for kind in ("open_", "ended_"):
                plan = store["plans"][kind + name]["plan_id"]
                with self.subTest(find=name, plan=kind):
                    self.assertIn(text, json.dumps(json.loads(store["files"][plan + ".json"]),
                                                   ensure_ascii=False).replace("\\n", "\n").replace("\\t", "\t"))
            self.assertIn(name, STORES["dashboard"])
        for name in UNDONE:
            self.assertIn("undo_" + name, store["plans"])


class ConfigurationPlanTests(StoredCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.open(STORES["configuration"])

    def hidden(self, output: str) -> None:
        for name in FINDS:
            self.assertFalse(holds(output, name), name)

    async def test_start_and_every_read_leave_the_store_alone(self):
        before = {
            name: text.encode() for name, text in STORES["configuration"]["files"].items()
        }
        self.assertEqual(
            {name: body for name, body in files(self.store).items() if name in before}, before
        )
        added = files(self.store)
        for created in self.plans.values():
            reply = self.service.get_plan(created["plan_id"])
            self.assertEqual(reply["plan_hash"], created["plan_hash"])
            self.assertEqual(
                self.service.plan_hash(self.repository.get(created["plan_id"])), created["plan_hash"]
            )
            self.hidden(dump_json(reply))
            self.hidden(json.dumps(reply, ensure_ascii=False))
        seen, cursor = set(), ""
        for _page in range(len(self.plans)):
            listed = self.service.list_plans(limit=20, cursor=cursor)
            self.hidden(dump_json(listed))
            seen |= {item["plan_id"] for item in listed["plans"]}
            cursor = listed.get("next_cursor") or ""
            if not cursor:
                break
        self.assertLessEqual({plan["plan_id"] for plan in self.plans.values()}, seen)
        self.hidden(dump_json(self.service.health_summary()))
        self.assertEqual(files(self.store), added)
        self.assertEqual(self.writes(), [])
        self.assertFalse([name for name in added if "quarantine" in name])

    async def test_an_open_plan_is_approved_on_its_page_and_applied(self):
        for name, text in FINDS.items():
            with self.subTest(find=name):
                created = self.plans["open_" + name]
                page = await self.page(created)
                self.hidden(page)
                self.assertIn("REDACTED", page)
                answer = await self.press(created, page)
                self.assertEqual(answer.status_code, 200, answer.text[:600])
                self.hidden(answer.text)
                done = await self.service.apply(created["plan_id"], created["plan_hash"])
                self.assertEqual(done["task_state"], "succeeded_verified")
                self.hidden(dump_json(done))
                # What was approved is what was written.
                body = self.gateway.configs[("automation", "open_" + name)]
                self.assertEqual(body["description"], "calls " + text)
                stored = self.plan_file(created["plan_id"]).read_text("utf-8")
                self.assertNotIn("REDACTED", stored)
                self.assertEqual(
                    self.service.plan_hash(self.repository.get(created["plan_id"])),
                    created["plan_hash"],
                )
        self.assertEqual(len(self.writes()), len(FINDS))

    async def test_a_change_in_the_house_still_stops_the_dispatch(self):
        for name in FINDS:
            with self.subTest(find=name):
                created = self.plans["open_" + name]
                await self.press(created, await self.page(created))
                self.gateway.configs[("automation", "open_" + name)]["alias"] = "Changed since"
                done = await self.service.apply(created["plan_id"], created["plan_hash"])
                text = dump_json(done)
                self.assertEqual(done["task_state"], "failed_pre_dispatch")
                self.assertIn('"stale_target_state"', text)
                self.hidden(text)
        self.assertEqual(self.writes(), [])

    async def test_a_lost_answer_is_recovered(self):
        for name, text in FINDS.items():
            with self.subTest(find=name):
                target = ("automation", "open_" + name)
                created = self.plans["open_" + name]
                await self.press(created, await self.page(created))
                self.gateway.fail_after_write_target = target
                done = await self.service.apply(created["plan_id"], created["plan_hash"])
                self.assertEqual(done["task_state"], "succeeded_verified")
                self.assertEqual(self.gateway.configs[target]["description"], "calls " + text)
        self.assertEqual(len(self.writes()), len(FINDS))

    async def test_an_undo_is_refused_and_changes_nothing(self):
        for name in FINDS:
            with self.subTest(find=name):
                created = self.plans["ended_" + name]
                before = files(self.store)
                with self.assertRaises(GovernanceError) as refused:
                    await self.service.rollback_change(created["plan_id"], created["plan_hash"])
                self.assertEqual(
                    refused.exception.details,
                    {"validation_errors": ["The proposal contains prohibited sensitive data."]},
                )
                self.hidden(str(refused.exception) + json.dumps(refused.exception.details))
                self.assertEqual(files(self.store), before)
        self.assertEqual(self.writes(), [])

    async def test_a_stored_undo_is_returned_approved_and_applied(self):
        for name in UNDONE:
            with self.subTest(find=name):
                source, undo = self.plans["undone_" + name], self.plans["undo_" + name]
                reply = await self.service.rollback_change(source["plan_id"], source["plan_hash"])
                self.assertEqual(
                    (reply["rollback_plan_id"], reply["plan_hash"]),
                    (undo["plan_id"], undo["plan_hash"]),
                )
                self.hidden(dump_json(reply))
                page = await self.page(undo)
                self.hidden(page)
                self.assertEqual((await self.press(undo, page)).status_code, 200)
                done = await self.service.apply(undo["plan_id"], undo["plan_hash"])
                self.assertEqual(done["task_state"], "succeeded_verified")
                body = self.gateway.configs[("automation", "undone_" + name)]
                self.assertEqual(body["description"], "before " + FINDS[name])

    async def test_a_new_plan_beside_them(self):
        before = files(self.store)
        self.gateway.configs[("automation", "plain")] = {
            "id": "plain", "alias": "Made-up plain", "description": "one", "mode": "single",
            "triggers": [], "conditions": [], "actions": [{"delay": 1}],
        }
        created = await self.service.create_configuration_plan(
            title="Made-up", description="Made-up", operations=[{
                "operation_id": "one", "resource_type": "automation", "action": "update",
                "target_id": "plain", "depends_on": [],
                "proposed_config": dict(
                    self.gateway.configs[("automation", "plain")], description="two"
                ),
            }],
        )
        self.assertEqual((await self.press(created, await self.page(created))).status_code, 200)
        done = await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(done["task_state"], "succeeded_verified")
        after = files(self.store)
        for plan in self.plans.values():
            name = plan["plan_id"] + ".json"
            self.assertEqual(after[name], before[name])


class OtherPlanTests(StoredCase):
    """The two older creators: approval possible, hash kept, nothing shown."""

    async def each(self, family: str) -> None:
        for name, store in STORES[family].items():
            with self.subTest(find=name):
                await self.open(store, self.root / f"{family}_{name}", start=False)
                created = self.plans["open"]
                before = files(self.store)
                for reply in (
                    self.service.get_plan(created["plan_id"]), self.service.list_plans(),
                    self.service.health_summary(),
                ):
                    self.assertFalse(holds(dump_json(reply), name))
                self.assertEqual(files(self.store), before)
                self.assertEqual(
                    self.service.plan_hash(self.repository.get(created["plan_id"])),
                    created["plan_hash"],
                )
                page = await self.page(created)
                self.assertFalse(holds(page, name))
                self.assertIn("REDACTED", page)
                answer = await self.press(created, page)
                self.assertEqual(answer.status_code, 200, answer.text[:600])
                self.assertFalse(holds(answer.text, name))
                stored = self.repository.get(created["plan_id"])
                self.assertEqual(stored.status, "approved")
                self.assertEqual(self.service.plan_hash(stored), created["plan_hash"])
                self.assertNotIn(b"REDACTED", self.plan_file(created["plan_id"]).read_bytes())

    async def test_the_older_automation_plan(self):
        await self.each("automation_v1")

    async def test_a_dashboard_plan(self):
        await self.each("dashboard")


if __name__ == "__main__":
    unittest.main()
