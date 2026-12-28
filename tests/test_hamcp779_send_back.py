"""HAMCP-779: a body that was read with a marker in it cannot be sent back.

A caller reads an object, changes another field and proposes the whole body.
Where a secret stood, the body now holds a marker; written, it would destroy
the text in the house. So each kind of object refuses it, twice: while the
object still holds the secret, and after the owner removed it. The older plan
for the object stays open and nothing is left behind. ``control_helper`` is in
``test_hamcp779_helper_marker``. Every value here is made up.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering import secret_set  # noqa: E402
from ha_mcp_engineering.errors import GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
from ha_mcp_engineering.models.responses import dump_json  # noqa: E402
from ha_mcp_engineering.sanitization import sanitize_untrusted_data  # noqa: E402
from ha_mcp_engineering.tools import compatibility, script_config  # noqa: E402
import hamcp779_finder_corpus as corpus  # noqa: E402
from hamcp779_stored_support import FINDS, holds  # noqa: E402
import test_hamcp541_parity_matrix as reads  # noqa: E402
import test_hamcp592_script_config as script_reads  # noqa: E402
from tests import hamcp071_fixtures as scenes  # noqa: E402
from tests import test_dev14_configuration_plans as dev14  # noqa: E402
from tests import test_hamcp191_batch3 as batch3  # noqa: E402
from tests import test_hamcp191_families as families  # noqa: E402
from tests import test_hamcp809_addon_options_gateway as options  # noqa: E402
from tests import test_hamcp809_addon_options_service as options_service  # noqa: E402

MARKER = "[REDACTED:token]"
LOOKS_LIKE_A_MARKER = "plan_contains_text_like_a_redaction_marker"


def screened(body):
    """A body as the read tools give it: screened, then the reply's own mask."""

    return json.loads(dump_json(sanitize_untrusted_data(body, known_secrets=corpus.KNOWN).value))


def file_bytes(root) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(Path(root).rglob("*")) if path.is_file()
    }


class SendBack:
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.addCleanup(secret_set.reset)
        secret_set.configure(corpus.KNOWN)

    def assert_marked(self, body, name: str) -> None:
        text = json.dumps(body)
        self.assertIn(MARKER, text)
        self.assertFalse(holds(text, name))

    async def assert_refused(self, call, name: str) -> dict:
        root = self.repository.root
        before = file_bytes(root)
        with self.assertRaises(GovernanceError) as raised:
            await call
        error = raised.exception
        self.assertFalse(holds(json.dumps(error.details, default=str) + str(error), name))
        self.assertEqual(file_bytes(root), before)
        return {"code": error.code.value, **error.details}


class ConfigurationTests(SendBack, dev14.ConfigurationPlanTestCase):
    """Automation, script and helper through the configuration plan."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.service.sensitive_values = corpus.KNOWN

    async def update(self, kind, target, body, **more):
        if kind == "helper":
            # The stored item names its id; a proposal does not.
            body = {key: value for key, value in body.items() if key != "id"}
        return await self.service.create_configuration_plan(
            title="Made-up title", description="Made-up change",
            operations=[{
                "operation_id": "made_up_update", "resource_type": kind, "action": "update",
                "target_id": target, "depends_on": [], "proposed_config": body, **more,
            }],
        )

    async def read(self, kind, body):
        """The body as its read tool shows it, without a hash of the hidden text."""

        if kind == "automation":
            reply, _ = await reads.native(
                lambda: compatibility.get_automation_config("apply_hvac_comfort"), core=body)
        elif kind == "script":
            reply, *_ = await script_reads.run(rest={script_reads.STORED: body})
        else:
            return screened(body)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["metadata"]["config_hash_unavailable_reason"], "redacted")
        return reply["data"]

    async def test_each_kind_of_object(self):
        objects = {
            "automation": ("apply_hvac_comfort", dev14.PROPOSED_AUTOMATION, "description", "mode", "queued"),
            "script": ("set_hvac_comfort", dev14.PROPOSED_SCRIPT, "description", "mode", "queued"),
            "helper": ("input_number.hvac_target", {**dev14.PROPOSED_HELPER, "id": "hvac_target"},
                             "name", "step", 2),
        }
        for kind, (target, base, field, other, value) in objects.items():
            clean = {**copy.deepcopy(base), field: "Made up"}
            key = ("input_number" if kind == "helper" else kind, target)
            more = {"helper_type": "input_number"} if kind == "helper" else {}
            self.gateway.configs[key] = copy.deepcopy(clean)
            prior = (await self.update(kind, target, {**clean, other: value}, **more))["plan_id"]
            for name, find in FINDS.items():
                with self.subTest(kind=kind, find=name):
                    self.gateway.configs[key] = {**copy.deepcopy(clean), field: "Made up " + find}
                    body = await self.read(kind, self.gateway.configs[key])
                    self.assert_marked(body, name)
                    body[other] = value
                    await self.assert_refused(self.update(kind, target, copy.deepcopy(body), **more), name)
                    self.gateway.configs[key] = copy.deepcopy(clean)
                    details = await self.assert_refused(self.update(kind, target, body, **more), name)
                    self.assertEqual(
                        (details["code"], details["reason"], details["resource_id"]),
                        ("configuration_validation_failed", LOOKS_LIKE_A_MARKER, target),
                    )
                    self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
            self.gateway.configs[key] = copy.deepcopy(clean)
            # The same change without a marker is planned.
            await self.update(kind, target, {**clean, other: value}, **more)
            self.assertEqual(self.repository.get(prior).status, PlanStatus.SUPERSEDED)
        self.assertFalse([call for call in self.gateway.calls if call[0] == "write"])


class AutomationPlanTests(SendBack, families._GovernanceHarness):
    """The older automation plan."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.service.sensitive_values = corpus.KNOWN

    async def test_the_body_is_refused(self):
        clean = copy.deepcopy(self.gateway.configs["fixture"])
        prior = (await self.create())["plan_id"]
        for name, find in FINDS.items():
            with self.subTest(find=name):
                body = screened({**clean, "description": "Made up " + find})
                self.assert_marked(body, name)
                for live in ("Made up " + find, clean.get("description", "")):
                    self.gateway.configs["fixture"] = {**copy.deepcopy(clean), "description": live}
                    details = await self.assert_refused(self.service.create_plan(
                        title="Made-up title", description="Made-up change",
                        operation="update_automation", automation_id="fixture",
                        proposed_config={**copy.deepcopy(body), "mode": "queued"},
                    ), name)
                    self.assertEqual((details["code"], details["reason"]),
                                     ("automation_validation_failed", LOOKS_LIKE_A_MARKER))
                self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
        self.assertEqual(self.gateway.writes, 0)


class DashboardTests(SendBack, batch3.DashboardArtifactOrderTests):
    async def test_a_card_is_refused(self):
        self.service.sensitive_values = corpus.KNOWN
        card = {"type": "markdown", "content": "Made up", "title": "Before"}
        views = [{"title": "Hall", "cards": [card]}]
        self.dashboard.configuration = {"title": "Before", "views": views}
        prior = (await self.create())["plan_id"]
        for name, find in FINDS.items():
            with self.subTest(find=name):
                body = screened({**card, "content": "Made up " + find})
                self.assert_marked(body, name)
                for live in ("Made up " + find, "Made up"):
                    views[0]["cards"][0]["content"] = live
                    details = await self.assert_refused(self.service.create_dashboard_update_plan(
                        title="Made-up title", description="Made-up change",
                        url_path="main-operations", expiration_minutes=30,
                        patch_operations=[{
                            "operation_id": "send_back", "operation": "replace",
                            "path": "/views/0/cards/0", "value": {**body, "title": "After"},
                        }],
                    ), name)
                    self.assertEqual(
                        (details["code"], details["reason"]),
                        ("configuration_validation_failed", "dashboard_contains_prohibited_sensitive_data"))
                self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
                self.assertEqual([path.stem for path in self.artifacts()], [prior])
        self.assertEqual(self.dashboard.write_count, 0)


class SceneTests(SendBack, scenes.SceneServiceTestCase):
    async def test_the_scene_is_refused(self):
        self.service.sensitive_values = corpus.KNOWN
        prior = (await self.create(config_id=scenes.LOUNGE, name="Lounge at night"))["plan_id"]
        clean = scenes.lounge_config()
        for name, find in FINDS.items():
            with self.subTest(find=name):
                held = copy.deepcopy(clean)
                held["entities"][scenes.LAMP]["friendly_name"] = "Made up " + find
                body = screened(held)
                self.assert_marked(body, name)
                for live in (held, clean):
                    self.scene_rest.set_external(scenes.LOUNGE, entities=copy.deepcopy(live["entities"]))
                    details = await self.assert_refused(self.create(
                        config_id=scenes.LOUNGE, name="Lounge at noon",
                        entities=copy.deepcopy(body["entities"]),
                    ), name)
                    refusal = (details["code"], details["reason"])
                    allowed = {("configuration_validation_failed", LOOKS_LIKE_A_MARKER)}
                    if live is held:
                        # The scene as it stands may already be refused.
                        allowed.add(("invalid_request", "scene_configuration_text_withheld"))
                    self.assertIn(refusal, allowed)
                self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
        self.assertEqual(self.writes(), [])


class AddonOptionTests(SendBack, options_service._ServiceHarness):
    """An option is shown and written only from a list the add-on publishes."""

    async def test_a_marker_is_no_option(self):
        for published in (False, True):
            self.supervisor = options.OptionsSupervisor()
            if published:
                # Even an add-on that publishes the marker as a choice.
                self.supervisor.addons[options.SLUG]["schema"][1]["options"].append(MARKER)
            service = await self.started(
                options_service.gateway(self.supervisor, process_instance_id="made-up-process"))
            with self.subTest(published=published):
                details = await self.assert_refused(service.create_addon_restart_plan(
                    addon_slug=options.SLUG, action="set_addon_options",
                    changes=[{"path": ["log_level"], "value": MARKER}],
                ), "github")
                self.assertEqual(details["code"], "operational_validation_failed")
                self.assertIs(details["provider_dispatch_occurred"], False)
                self.assertEqual(self.supervisor.posts, [])
                self.assertEqual(self.repository.list(), [])


def load_tests(loader, _tests, _pattern):
    """The cases of this file only: the older ones run in their own modules."""

    return unittest.TestSuite(
        case(name)
        for case in (ConfigurationTests, AutomationPlanTests, DashboardTests, SceneTests, AddonOptionTests)
        for name in sorted(vars(case)) if name.startswith("test_")
    )


if __name__ == "__main__":
    unittest.main()
