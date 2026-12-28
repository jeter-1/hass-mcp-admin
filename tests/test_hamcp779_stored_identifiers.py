"""HAMCP-779 (S1): stores of release beta.25 whose identifiers, check results,
called scripts or failed plans only the new finder reads another way.

The stores were written by the release's own code, see
``tests/generate_hamcp779_stored_plans.py``. Every value is made up; no live
Home Assistant.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from generate_hamcp779_stored_plans import HELD, OPEN_ID, helper_house  # noqa: E402
from hamcp779_finder_corpus import KNOWN  # noqa: E402
import hamcp779_stored_support as support  # noqa: E402
from hamcp779_stored_support import FINDS, STORES, StoredCase, fields, files, holds  # noqa: E402
import hamcp285_fixtures  # noqa: E402

from ha_mcp_engineering import secret_set  # noqa: E402
from ha_mcp_engineering.errors import GovernanceError  # noqa: E402
from ha_mcp_engineering.governance import risk  # noqa: E402
from ha_mcp_engineering.models.responses import dump_json  # noqa: E402

HIDDEN = ("github", "sk", "late")
# A plan that holds a configured secret is refused, as in the release.
DECIDED = ("github", "sk", "plain")


class HeldStepTests(StoredCase):
    """Steps that still hold their target; operation id and target of each are
    the made-up identifier. ``late`` is a configured secret only now."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.open(STORES["held"])
        # Known to what is shown only: a service that knew it would refuse a
        # plan that holds it, as the release did.
        secret_set.configure((*KNOWN, HELD["late"]))
        self.items = {
            name: next(
                item for item in self.runtime.reconciliation_items()
                if item["plan_id"] == self.plans[name]["plan_id"]
            )
            for name in HELD
        }

    def nothing_shown(self, text: str) -> None:
        low = html.unescape(text).lower()
        for name in HIDDEN:
            self.assertNotIn(HELD[name].lower(), low, name)
        self.assertNotIn(OPEN_ID.lower(), low)

    async def get(self, path: str) -> str:
        async with self.panel() as client:
            answer = await client.get(path)
        self.assertEqual(answer.status_code, 200, answer.text[:600])
        self.nothing_shown(answer.text)
        return answer.text

    async def post(self, name: str, page: str, action: str, **changed: str):
        child = self.items[name]["child_id"]
        async with self.panel() as client:
            answer = await client.post(
                f"/f3/{child}/reconcile", data={**fields(page), "action": action, **changed}
            )
        self.nothing_shown(answer.text)
        return answer

    def lock(self, name: str):
        [row] = [
            row for row in self.runtime.locks.records()
            if row.key == "automation:" + HELD[name].lower()
        ]
        return row

    async def test_every_page_and_reply_hides_the_identifier(self):
        listed = await self.get("/f3")
        self.assertIn(HELD["plain"], listed)
        for name, item in self.items.items():
            with self.subTest(step=name):
                page = await self.get("/f3/" + item["child_id"])
                marker = f"automation:{HELD['plain']}" if name == "plain" else "automation:[REDACTED"
                self.assertIn(marker, html.unescape(page))
                self.assertEqual(
                    set(fields(page)), {"csrf", "record_generation", "prepared_hash", "action"}
                )
                self.assertTrue(self.lock(name).conflict_hold)
                task = self.service.get_execution_task(item["public_task_id"])
                shown = dump_json(task)
                self.nothing_shown(shown)
                self.nothing_shown(dump_json({f"automation:{HELD[name].lower()}": 1})
                                   if name != "plain" else shown)

    async def test_the_right_decision_works_and_a_wrong_one_does_not(self):
        for name in DECIDED:
            with self.subTest(step=name):
                path = "/f3/" + self.items[name]["child_id"]
                for wrong in (
                    {"record_generation": str(self.items[name]["record_generation"] - 1)},
                    {"record_generation": str(self.items[name]["record_generation"] + 1)},
                    {"prepared_hash": "0" * 64},
                ):
                    answer = await self.post(name, await self.get(path), "retain_hold", **wrong)
                    self.assertEqual(answer.status_code, 400)
                page = await self.get(path)
                before = self.lock(name)
                answer = await self.post(name, page, "retain_hold")
                self.assertEqual(answer.status_code, 200, answer.text[:900])
                self.assertEqual(self.lock(name).key, before.key)
                self.assertTrue(self.lock(name).conflict_hold)
                # The same form again.
                self.assertEqual((await self.post(name, page, "retain_hold")).status_code, 400)

    async def test_a_verified_step_gives_its_lock_back(self):
        for name in DECIDED:
            with self.subTest(step=name):
                path = "/f3/" + self.items[name]["child_id"]
                release = "release_hold_after_verified_resolution"
                # The house still holds the old text.
                answer = await self.post(name, await self.get(path), release)
                self.assertEqual(answer.status_code, 409)
                self.assertTrue(self.lock(name).conflict_hold)
                self.gateway.configs[("automation", HELD[name])]["description"] = "after"
                for action in ("rerun_verification", release):
                    answer = await self.post(name, await self.get(path), action)
                    self.assertEqual(answer.status_code, 200, answer.text[:900])
                self.assertEqual(
                    [row for row in self.runtime.locks.records()
                     if row.key.endswith(HELD[name].lower()) and row.conflict_hold], [],
                )
        self.assertEqual(self.writes(), [])

    async def test_an_open_plan_with_such_ids_is_approved_and_applied(self):
        created = self.plans["open"]
        page = await self.page(created)
        self.nothing_shown(page)
        answer = await self.press(created, page)
        self.assertEqual(answer.status_code, 200, answer.text[:600])
        self.nothing_shown(answer.text)
        done = await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(done["task_state"], "succeeded_verified")
        self.nothing_shown(dump_json(done))
        self.assertEqual(self.gateway.configs[("automation", OPEN_ID)]["description"], "after")
        self.assertIn(OPEN_ID, self.plan_file(created["plan_id"]).read_text("utf-8"))


class CalledScriptTests(StoredCase):
    """The called script, not the plan, holds the text."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.open(STORES["configuration"])

    async def test_the_plan_is_applied_as_before(self):
        for name in support.UNDONE:
            with self.subTest(find=name):
                created = self.plans["caller_" + name]
                page = await self.page(created)
                self.assertFalse(holds(page, name))
                self.assertEqual((await self.press(created, page)).status_code, 200)
                done = await self.service.apply(created["plan_id"], created["plan_hash"])
                self.assertEqual(done["task_state"], "succeeded_verified")
                self.assertFalse(holds(dump_json(done), name))
        self.assertEqual(len(self.writes()), len(support.UNDONE))

    async def test_a_changed_script_still_stops_it(self):
        for name in support.UNDONE:
            with self.subTest(find=name):
                created = self.plans["caller_" + name]
                self.assertEqual(
                    (await self.press(created, await self.page(created))).status_code, 200)
                self.gateway.configs[("script", "said_" + name)]["sequence"] = [{"delay": 2}]
                try:
                    done = await self.service.apply(created["plan_id"], created["plan_hash"])
                    self.assertNotEqual(done["task_state"], "succeeded_verified")
                    text = dump_json(done)
                except GovernanceError as error:
                    text = str(error) + json.dumps(error.details)
                self.assertFalse(holds(text, name))
        self.assertEqual(self.writes(), [])


class CheckResultTests(StoredCase):
    async def test_stored_evidence_stays_and_is_shown_masked(self):
        await self.open(STORES["checked"], start=False)
        before = files(self.store)
        for name, created in self.plans.items():
            with self.subTest(find=name):
                stored = self.repository.get(created["plan_id"])
                [text] = stored.failure_information["configuration_check"]["errors"]
                self.assertEqual(text, "Invalid config for made up: " + FINDS[name])
                reply = dump_json(self.service.get_plan(created["plan_id"]))
                self.assertFalse(holds(reply, name))
                self.assertIn("Invalid config for made up", reply)
                self.assertEqual(self.service.plan_hash(stored), created["plan_hash"])
                # Saved again, as any later event does.
                self.repository.save(stored)
                again = json.loads(self.plan_file(created["plan_id"]).read_text("utf-8"))
                self.assertEqual(
                    again["failure_information"], stored.to_dict()["failure_information"])
        self.assertEqual(set(files(self.store)), set(before))


class AcknowledgementTests(StoredCase):
    """A mark the release wrote on a plan that failed when it was made."""

    EVENT = "change_plan_validation_failed"
    ADMIN = "home_assistant_admin_ingress:made-up"

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.record = {
            "record_kind": "change_plan",
            "record_id": STORES["acknowledged"]["plans"]["failed"]["plan_id"],
        }

    def state(self) -> str:
        return self.view()["acknowledgement"]["state"]

    def view(self) -> dict:
        return self.service.inspect_governance_record(**self.record)

    async def test_it_stays_valid(self):
        await self.open(STORES["acknowledged"], start=False)
        view = self.view()
        old = STORES["acknowledged"]["view"]
        self.assertEqual(view["record_fingerprint"], old["record_fingerprint"])
        self.assertEqual(view["events"], old["events"])
        self.assertEqual(view["events"][0]["event"], self.EVENT)
        self.assertEqual(view["acknowledgement"]["state"], "acknowledged")

    async def test_it_goes_stale_when_the_record_changed(self):
        await self.open(STORES["acknowledged"], start=False)
        path = self.plan_file(self.record["record_id"])
        body = json.loads(path.read_text("utf-8"))
        body["events"].append(dict(body["events"][0], event="made_up_event"))
        path.write_text(json.dumps(body), encoding="utf-8")
        self.assertNotEqual(self.state(), "acknowledged")

    async def test_a_configured_value_like_the_event_makes_it_stale_once(self):
        spaced = self.EVENT.replace("_failed", " _failed")
        self.configure((*KNOWN, spaced))
        await self.open(STORES["acknowledged"], start=False)
        view = self.view()
        self.assertNotIn(self.EVENT, json.dumps(view))
        self.assertEqual(view["acknowledgement"]["state"], "stale")
        done = self.service.acknowledge_governance_record(
            **self.record, action="acknowledge", classification="historical_record",
            reason="Made-up reason", record_fingerprint=view["record_fingerprint"],
            principal=self.ADMIN,
        )
        self.assertEqual(done["status"], "acknowledged")
        self.assertEqual(self.state(), "acknowledged")
        self.serve()
        self.assertEqual(self.state(), "acknowledged")

    async def test_a_reason_that_only_the_new_finder_reads_is_refused(self):
        self.configure(KNOWN)
        await self.open(STORES["acknowledged"], start=False)
        view, before = self.view(), files(self.store)
        for find, text in FINDS.items():
            # A line break is refused earlier, for its shape.
            reason = "Made-up reason " + " ".join(text.split())
            with self.subTest(find=find):
                done = self.service.acknowledge_governance_record(
                    **self.record, action="acknowledge", classification="historical_record",
                    reason=reason, record_fingerprint=view["record_fingerprint"],
                    principal=self.ADMIN,
                )
                self.assertEqual(done["refusal_reason"], "reason_contains_sensitive_value", done)
                self.assertFalse(holds(json.dumps(done), find), done)
                self.assertEqual(files(self.store), before)
        self.assertEqual(self.view(), view)


class HelperPlanTests(helper_house(hamcp285_fixtures)):
    """The accepted limit: evidence that names a token-shaped automation is
    refused as stale before anything is sent; a new plan is needed."""

    async def outcome(self, name: str) -> dict:
        store = STORES["helper"][name]
        for path, text in store["files"].items():
            target = self.root / "plans" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self.install(automation_id=HELD[name])
        plan = store["plans"]["open"]
        await self.grant(plan)
        with patch.object(risk, "_PROCESS_WITHHELD_DIGEST_KEY", b"another process, made up key 32b"):
            return await self.apply(plan)

    async def test_an_ordinary_automation(self):
        done = await self.outcome("plain")
        self.assertTrue(done["provider_dispatch_occurred"], done)
        self.assertEqual(self.helper.dispatch_count, 1)

    async def test_a_token_shaped_automation(self):
        done = await self.outcome("github")
        self.assertEqual(done["task_state"], "failed_pre_dispatch", done)
        self.assertIn("dependency_risk_drift", self.child_codes(done["task_id"]))
        self.assertEqual(self.helper.dispatch_count, 0)
        self.assertNotIn(HELD["github"], dump_json(done))


if __name__ == "__main__":
    unittest.main()
