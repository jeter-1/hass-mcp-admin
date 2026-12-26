"""HAMCP-859 (S1a): the path ha-mcp generates by default is masked in outgoing
text, with no upstream URL configured.

``"/private_" + secrets.token_urlsafe(16)`` (ha-mcp 9.2.0,
``homeassistant-addon/start.py``) is recognized by its shape: 22 base64url
characters, the last one of ``AQgw``. This module pins

- each clause of the rule, both ways, and that names a person writes are kept;
- which functions of ``secret_paths`` know the shape and which keep to the
  exact configured value, so no verdict on a stored record changes;
- every exit: tool reply, error, approval page, process log, journal text, and
  that a Home Assistant notification carries no plan text;
- that text masked in a reply is refused when it is sent back in a write;
- a stored plan that holds a generated path through its whole life;
- the cost on hostile and large text.

Every token is synthetic and assembled here. No live Home Assistant.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
from pathlib import Path
import secrets
import string
import sys
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

import test_beta30_approval_notifications as beta30  # noqa: E402
import test_f3_runtime_integration as f3_support  # noqa: E402
import test_hamcp288_secret_path_containment as hamcp288  # noqa: E402
from test_dev14_configuration_plans import (  # noqa: E402
    PROPOSED_AUTOMATION,
    ConfigurationPlanTestCase,
)
from test_hamcp541_parity_matrix import native  # noqa: E402

from ha_mcp_engineering import sanitization as S  # noqa: E402
from ha_mcp_engineering import secret_paths as SP  # noqa: E402
from ha_mcp_engineering.approval_web import _render_review  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode  # noqa: E402
from ha_mcp_engineering.governance import GOVERNANCE  # noqa: E402
from ha_mcp_engineering.governance.service import ChangeGovernanceService  # noqa: E402
from ha_mcp_engineering.governance.storage import ChangePlanRepository  # noqa: E402
from ha_mcp_engineering.models.responses import (  # noqa: E402
    FailureResponse,
    dump_json,
    dump_json_with_truncation,
)
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools.governance import create_configuration_plan  # noqa: E402

M = SP.MARKER
PREFIX = "private" + "_"
# 22 characters, the last of ``AQgw``: the generated shape, not a real one.
TOKEN = "SYNTHfake" + "0Path1" + "Token9" + "w"
SECRET = PREFIX + TOKEN
PATH = "/" + SECRET
URL = "http://local-ha-mcp:9583" + PATH + "/mcp"
# No uppercase letter: about nine generated tokens in a million.
LOWER = PREFIX + "s1y2n3t4h5-fake-6p7a8" + "g"
OTHER_SECRET = PREFIX + "SYNTHother" + "0Path2" + "Piece" + "A"
NAMES = (
    "private_office_lamp_brightness", "private_dining_room_light_a", "private_guest_bathroom_fan_q",
    "private_garage_door_sensor_g", "private_upstairs_hall_window", "private_network_settings_page",
    "private_bedroom_2_lamp_3_sw", "private_office_lamp_2", "private_zone_1_zone_2_zone_3w",
    "private_abcdefghijklmnopqrstuw", "private_1234567890123456789012", "private_",
)
# The names that are exactly 22 characters after the prefix and end in a valid
# last character are the ones only the uppercase and digits clause keeps.
SHAPED_NAMES = tuple(PREFIX + name for name in (
    "downstairs_hall_window", "the_morning_light_show", "main_dining_room_tv_lg", "back_garden_path_lampg",
    "bedroom_2_ceiling_4_lg", "zone1_zone_two_lightsg"))


def out(value):
    """``value`` as a reply shows it."""

    return json.loads(dump_json({"value": value}))["value"]


class Unconfigured(unittest.TestCase):
    def setUp(self) -> None:
        SP.reset()
        self.addCleanup(SP.reset)


class RuleTests(Unconfigured):
    def test_the_generated_shape_is_what_the_rule_says(self):
        self.assertEqual(len(TOKEN), SP._SHAPE_LENGTH)
        for _ in range(500):
            token = secrets.token_urlsafe(16)
            self.assertEqual(len(token), SP._SHAPE_LENGTH)
            self.assertIn(token[-1], SP._SHAPE_LAST)
            if any(char.isupper() for char in token):
                self.assertEqual(out("/" + PREFIX + token), "/" + M)

    def test_a_whole_path_is_masked_wherever_it_stands(self):
        for text, expected in (
            (PATH, "/" + M),
            (SECRET, M),
            (URL, "http://local-ha-mcp:9583/" + M + "/mcp"),
            ("see " + SECRET + ", then restart", "see " + M + ", then restart"),
            ("key=" + SECRET + "&x=1", "key=" + M + "&x=1"),
            (f"{PATH}/mcp and /{OTHER_SECRET}/mcp", f"/{M}/mcp and /{M}/mcp"),
            ("/" + LOWER, "/" + M),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(out(text), expected)

    def test_every_spelling_is_masked(self):
        for name, text in hamcp288.encodings(SECRET).items():
            with self.subTest(form=name):
                shown = dump_json({"value": text})
                self.assertFalse(any(TOKEN in view for view in hamcp288.all_views(shown)))
                self.assertIn(M, shown)

    def test_each_clause_keeps_text_that_fails_it(self):
        for name, text in {
            "one_short": "x " + SECRET[:-2] + "w y",
            "one_long": "x " + PATH + "w y",
            "last_character": "x " + PATH[:-1] + "x y",
            "continued_by_dash": "x " + PATH + "- y",
            "no_uppercase_without_slash": "x " + LOWER + " y",
            "prefix_case": "x /Private_" + TOKEN + " y",
        }.items():
            with self.subTest(clause=name):
                self.assertEqual(out(text), text)

    def test_names_are_never_masked(self):
        for name in SHAPED_NAMES:
            self.assertEqual((len(name) - len(PREFIX), name[-1] in SP._SHAPE_LAST), (22, True), name)
        for name in NAMES + SHAPED_NAMES:
            for text in (name, "/" + name, "script." + name, "/lovelace/" + name, "turn on /" + name,
                         "/" + name + "...", name + "\nnext", "%2F" + name, "/api/states/light." + name + "/x"):
                with self.subTest(text=text):
                    self.assertEqual(out(text), text)
                    self.assertEqual(SP.mask_bytes(text.encode()), text.encode())
                    self.assertEqual(SP.redact_lines(text), text)

    def test_a_cut_path_is_masked_at_an_edge_and_only_there(self):
        for kept in range(1, len(TOKEN)):
            piece = "/" + PREFIX + TOKEN[:kept]
            masked = kept >= 12
            with self.subTest(kept=kept):
                for text, tail in ((piece, ""), (piece + "...", "..."), (piece + "\u2026", "\u2026"),
                                   (piece + "[truncated]", "[truncated]"), (piece + '"}\nnext', '"}\nnext'),
                                   (piece + "... more text", "... more text")):
                    self.assertEqual(out("at " + text), "at /" + (M if masked else PREFIX + TOKEN[:kept]) + tail)
                # Not at an edge, or without the slash, it is ordinary text.
                for text in ("at " + piece + " and more", "at " + piece[1:]):
                    self.assertEqual(out(text), text)

    def test_a_cut_lowercase_piece_needs_mixed_digits(self):
        self.assertEqual(out("at /" + LOWER[:-3]), "at /" + M)
        for name in ("private_office_lamp_2", "private_floor_1_lamp_2", "private_light_group_10x"):
            self.assertEqual(out("at /" + name), "at /" + name)


class FunctionGroupTests(Unconfigured):
    """Which functions know the shape. The exact ones feed the shared
    sanitizer and the checks of stored records."""

    TEXTS = (PATH, SECRET, URL, "/" + LOWER, "at /" + SECRET[:-4], quote(URL, safe=""))

    def test_the_exact_functions_do_not_know_the_shape(self):
        for text in self.TEXTS:
            with self.subTest(text=len(text)):
                self.assertEqual(SP.spans(text), [])
                self.assertEqual(SP.spans(text, per_line=True, cut_before=True, cut_after=True), [])
                self.assertFalse(SP.contains(text))
                self.assertEqual(SP.redact(text), text)
        self.assertEqual((SP.fragments(), SP.fragment_count()), ((), 0))

    def test_the_outgoing_functions_do(self):
        for text in self.TEXTS:
            with self.subTest(text=len(text)):
                self.assertNotEqual(SP.redact_tree(text), text)
                self.assertNotEqual(SP.redact_tree({text: 1}), {text: 1})
                self.assertNotEqual(SP.redact_tree([{"a": (text,)}]), [{"a": (text,)}])
                self.assertNotEqual(SP.redact_lines(text + "\n"), text + "\n")
        for text in (PATH, SECRET, URL, "/" + LOWER, quote(URL, safe="")):
            self.assertTrue(SP.contains_bytes(text.encode()))
            self.assertNotEqual(SP.mask_bytes(text.encode()), text.encode())
        self.assertTrue(SP.configured())

    def test_the_shared_sanitizer_and_the_stored_record_checks_are_unchanged(self):
        from ha_mcp_engineering.governance import resources

        value = {"description": "calls " + URL, "url": PATH}
        result = S.sanitize_untrusted_data(value, max_string=4096)
        self.assertEqual(result.value, value)
        self.assertFalse(result.redaction_applied)
        self.assertEqual(resources.persistence_safety_errors(value), [])
        self.assertEqual(resources.persistence_safety_errors(value, stored_plan=True), [])

    def test_the_configured_value_is_still_masked_beside_another_generated_one(self):
        SP.configure("http://local-ha-mcp:9583/" + "Synthetic-custom-859" + "/mcp")
        text = "a /Synthetic-custom-859/mcp b " + URL
        self.assertEqual(out(text), f"a /{M}/mcp b http://local-ha-mcp:9583/{M}/mcp")
        self.assertEqual(SP.redact(text), f"a /{M}/mcp b " + URL)

    def test_the_outgoing_functions_still_know_the_configured_value(self):
        # Whole, and cut at an edge where the caller says it cut the line.
        custom = "Synthetic-custom-859"
        SP.configure("http://local-ha-mcp:9583/" + custom + "/mcp")
        self.assertEqual(SP.redact_tree({"a": f"at /{custom} {PATH}"}), {"a": f"at /{M} /{M}"})
        self.assertEqual(SP.redact_tree(["at " + custom]), ["at " + M])
        self.assertEqual(SP.redact_lines(f"at {custom[:12]}\nnext\n"), f"at {M}\nnext\n")
        self.assertEqual(SP.redact_lines(custom[:12]), custom[:12])
        self.assertEqual(SP.redact_lines(custom[:12], cut_after=True), M)
        self.assertEqual(SP.redact_lines(custom[-12:], cut_before=True), M)
        self.assertEqual(SP.mask_bytes(f"/{custom} {PATH}".encode()),
                         ("/" + "*" * len(custom) + " /" + "*" * len(SECRET)).encode())

    def test_values_that_are_not_text_are_kept(self):
        class Shown:
            def __str__(self):
                return "at " + PATH

        shown = SP.redact_tree({"n": 1, "f": 1.5, "none": None, "flag": True, "o": Shown(), "p": SECRET})
        self.assertEqual({key: shown[key] for key in ("n", "f", "none", "flag")},
                         {"n": 1, "f": 1.5, "none": None, "flag": True})
        self.assertEqual((shown["o"], shown["p"]), ("at /" + M, M))

    def test_a_tree_without_the_prefix_is_returned_as_it_is(self):
        value = {"rows": [{"name": "synthetic", "n": index} for index in range(50)]}
        with patch.object(SP, "_redact_tree", side_effect=AssertionError("walked")):
            self.assertIs(SP.redact_tree(value), value)
        # A value the check cannot serialize is walked, not passed.
        odd = {("a", 1): PATH}
        self.assertEqual(list(SP.redact_tree(odd).values()), ["/" + M])


class ExitTests(Unconfigured):
    def test_a_reply_is_masked_before_the_size_bound(self):
        # Cut anywhere by the bound, no piece of the path is left.
        value = {"rows": [{"text": "at " + URL} for _ in range(200)]}
        whole = dump_json(value)
        self.assertNotIn(TOKEN, whole)
        for limit in range(900, 1100, 7):
            text, truncated = dump_json_with_truncation(value, limit)
            self.assertTrue(truncated)
            self.assertNotIn(TOKEN[:4], text)

    def test_the_replacement_is_the_marker_not_asterisks(self):
        self.assertEqual(SP.MARKER, "[REDACTED:token]")
        shown = dump_json({"url": URL, PATH: 1})
        self.assertEqual(shown.count(SP.MARKER), 2)
        self.assertNotIn("*", shown)

    def test_an_error_reply_is_masked(self):
        shown = FailureResponse("synthetic", "failed", ErrorCode.HA_API_ERROR.value, "failed for url " + URL,
                                {"provider_reason": {"message": "at " + PATH}}).to_json()
        self.assertNotIn(TOKEN, shown)
        self.assertEqual(shown.count(M), 2)

    def test_the_byte_guard_masks_the_whole_path_to_the_same_length(self):
        body = json.dumps({"text": "see " + URL}).encode()
        header, masked = hamcp288.guard_response(URL.encode(), body)
        for value in (header, masked):
            self.assertNotIn(TOKEN.encode(), value)
            self.assertIn(b"/" + b"*" * len(SECRET) + b"/mcp", value)
        json.loads(masked)
        plain = json.dumps({"names": ["/" + name for name in NAMES + SHAPED_NAMES]}).encode()
        self.assertEqual(hamcp288.guard_response(b"/x", plain), (b"/x", plain))

    def test_the_byte_guard_masks_every_spelling_and_whole_tokens_only(self):
        for name, text in hamcp288.encodings(PATH).items():
            with self.subTest(form=name):
                masked = SP.mask_bytes(text.encode())
                self.assertEqual(len(masked), len(text.encode()))
                self.assertFalse(any(TOKEN in view for view in hamcp288.all_views(masked.decode())))
        everything = "".join(f"%{ord(char):02x}" for char in PATH).encode()
        self.assertEqual(SP.mask_bytes(everything), everything[:3] + b"*" * (len(everything) - 3))
        for text in (PATH[:-1], PATH[:-1] + "x", "/" + PREFIX + TOKEN[:14], "/" + PREFIX + TOKEN[:13] + "A"):
            with self.subTest(kept=len(text)):
                self.assertEqual(SP.mask_bytes(text.encode()), text.encode())

    def test_the_process_log_is_masked_in_any_write_pattern(self):
        for pieces in ([f"at {URL}\n"], [f"at {URL[:40]}", URL[40:] + "\n"], list(f"at {URL}\n")):
            sink = io.StringIO()
            stream = SP.RedactingStream(sink)
            for piece in pieces:
                stream.write(piece)
            self.assertEqual(sink.getvalue(), f"at http://local-ha-mcp:9583/{M}/mcp\n")

    def test_bounding_a_long_log_line_never_splits_the_path(self):
        class Small(SP.RedactingStream):
            MAX_PENDING = 4096

        encoded = "".join(f"\\u{ord(char):04x}" for char in PATH)
        for target in (PATH, quote(PATH, safe=""), encoded):
            for shift in range(0, SP._SHAPE_WINDOW + len(target) + 4, 3):
                line = "x" * 4096 + " " + target + " " + "y" * shift
                sink = io.StringIO()
                stream = Small(sink)
                # Written up to every point behind the path, then the rest.
                stream.write(line)
                stream.write(" end\n")
                shown = sink.getvalue()
                self.assertFalse(any(TOKEN in view for view in hamcp288.all_views(shown)), shift)
                self.assertEqual(shown.count(M), 1, shift)
        # The bound falls inside the path: the held tail keeps it whole.
        for offset in range(len(PATH) + 1):
            line = "x" * 4090 + " " + PATH + " end\n"
            sink = io.StringIO()
            stream = Small(sink)
            stream.write(line[:4091 + offset])
            stream.write(line[4091 + offset:])
            self.assertEqual(sink.getvalue().count(M), 1, offset)
            self.assertNotIn(TOKEN[:8], sink.getvalue())


class JournalTextTests(hamcp288.IncidentLogTests):
    """An app log entry read back through ``get_incident_logs``."""

    def setUp(self) -> None:
        super().setUp()
        SP.reset()

    async def entry(self, text: str) -> tuple[list[str], str]:
        journal_reader, _planned = self.recording({b"after reboot": ("saw " + text).encode()})
        page = await self.read(self.service(journal_reader), sources=[self.OTHER])
        shown = dump_json(page)
        self.assertIn("Error: Connection refused", shown)
        return [entry["message"] for entry in page["entries"]], shown

    async def test_log_text_is_masked_in_the_final_reply(self):
        # The journal's own screen already withholds an entry with a whole
        # token of mixed case; it does not know a lowercase or a cut one.
        for text in (PATH, URL, quote(URL, safe="")):
            messages, shown = await self.entry(text)
            self.assertIn("[withheld:credential_text]", messages)
            self.assertNotIn(TOKEN, shown)
        for text in ("/" + LOWER, "/" + SECRET[:-6]):
            with self.subTest(length=len(text)):
                messages, shown = await self.entry(text)
                self.assertIn("saw " + text, messages)
                self.assertNotIn(text, shown)
                self.assertIn('"saw /' + M + '"', shown)
        messages, shown = await self.entry("/" + NAMES[0])
        self.assertIn('"saw /' + NAMES[0] + '"', shown)


# Only its own test runs from this module, not the ones it inherits.
for _name in dir(hamcp288.IncidentLogTests):
    if _name.startswith("test_") and _name not in vars(JournalTextTests):
        setattr(JournalTextTests, _name, None)


class AutomationConfigTests(unittest.IsolatedAsyncioTestCase):
    BODY = {"id": "gateway_fixture", "alias": "Gateway Fixture", "mode": "single",
            "triggers": [], "conditions": [], "actions": []}

    def setUp(self) -> None:
        SP.reset()
        self.addCleanup(SP.reset)

    async def test_a_body_with_the_shape_has_no_hash(self):
        for name, body in {
            "value": dict(self.BODY, description="calls " + URL),
            "nested": dict(self.BODY, actions=[{"action": "rest_command.synthetic", "data": {"path": PATH}}]),
            "key": dict(self.BODY, variables={PATH: 1}),
        }.items():
            with self.subTest(body=name):
                self.assertEqual(compatibility._automation_config_hash(body, "stored"), (None, "redacted"))
        named = dict(self.BODY, description="calls /" + NAMES[0])
        self.assertIsNotNone(compatibility._automation_config_hash(named, "stored")[0])


class PlanBase(ConfigurationPlanTestCase):
    async def asyncSetUp(self) -> None:
        SP.reset()
        self.addCleanup(SP.reset)
        await super().asyncSetUp()
        self.runtime = self.make_runtime(self.service)
        await self.runtime.recover_once("startup")

    def make_runtime(self, service):
        runtime = f3_support.F3RuntimeIntegration(
            service=service, storage_root=str(self.root / "plans"),
            configuration_gateway=f3_support._ExactFakeConfigurationGateway(self.gateway),
            backup_gateway=None, lifecycle_gateway=None,
            provider_identity_reader=f3_support._provider_identity, retention_days=90)
        service.f3_runtime = runtime
        return runtime

    @staticmethod
    def operations(description: str = "calls " + URL):
        return [{"operation_id": "update_comfort_automation", "resource_type": "automation", "action": "update",
                 "target_id": "apply_hvac_comfort", "depends_on": [],
                 "proposed_config": dict(copy.deepcopy(PROPOSED_AUTOMATION), description=description)}]

    async def create(self, description: str = "calls " + URL, title: str = "Synthetic HAMCP-859 plan"):
        return await self.service.create_configuration_plan(
            title=title, description="Synthetic stored plan", operations=self.operations(description))

    def writes(self) -> int:
        return sum(call[0] == "write" for call in self.gateway.calls)


class SentBackTests(PlanBase):
    async def send(self, description: str) -> dict:
        prior = GOVERNANCE.service
        GOVERNANCE.service = self.service
        try:
            return json.loads(await create_configuration_plan(
                title="Synthetic", description="Synthetic", operations=self.operations(description)))
        finally:
            GOVERNANCE.service = prior

    async def test_a_masked_config_sent_back_is_refused(self):
        body = dict(AutomationConfigTests.BODY, description="calls " + URL)
        read, _calls = await native(lambda: compatibility.get_automation_config("gateway_fixture"), core=body)
        shown = read["data"]["description"] if "data" in read else read["description"]
        self.assertEqual(shown, "calls http://local-ha-mcp:9583/" + M + "/mcp")
        reply = await self.send(shown)
        self.assertEqual(reply["error_code"], ErrorCode.CONFIGURATION_VALIDATION_FAILED.value)
        self.assertEqual((self.repository.list(), self.writes()), ([], 0))
        # The same request without the marker is a plan.
        self.assertNotIn("error_code", {key for key, value in (await self.send("calls nothing")).items() if value})
        self.assertEqual(len(self.repository.list()), 1)


class StoredPlanTests(PlanBase):
    """A plan that holds a generated path works as in 2.4.2-beta.25; only what
    is shown of it changes."""

    def stored(self, plan_id: str) -> str:
        return json.dumps(self.repository.get(plan_id).to_dict())

    async def test_its_whole_life(self):
        self.gateway.configs[("automation", "apply_hvac_comfort")]["description"] = "before " + PATH
        created = await self.create()
        plan_id, plan_hash = created["plan_id"], created["plan_hash"]
        self.assertIn(TOKEN, self.stored(plan_id))
        # Start again over the same store.
        self.service = ChangeGovernanceService(
            ChangePlanRepository(self.root / "plans"), self.gateway,
            AuditLogger(str(self.audit_path), "dev14-test-access-secret"), now=self.service.now)
        self.repository = self.service.repository
        self.runtime = self.make_runtime(self.service)
        await self.runtime.recover_once("startup")
        # Read, list and health serve it; every reply masks it.
        for view in (self.service.get_plan(plan_id), self.service.list_plans(), self.service.health_summary()):
            self.assertNotIn(TOKEN, dump_json(view))
        self.assertIn(plan_id, dump_json(self.service.list_plans()))
        self.assertIn(M, dump_json(self.service.get_plan(plan_id)))
        self.assertEqual(self.service.plan_hash(self.repository.get(plan_id)), plan_hash)
        # The approver's page is masked on its way out, and the plan applies.
        pending, review, _granted = await self.approve(created)
        page = _render_review("", review, "synthetic-csrf").encode()
        _header, shown = await asyncio.to_thread(hamcp288.guard_response, b"/x", page)
        self.assertNotIn(TOKEN.encode(), shown)
        self.assertTrue(pending["challenge_id"])
        applied = await self.service.apply(plan_id, plan_hash)
        self.assertEqual(applied["task_state"], "succeeded_verified")
        self.assertNotIn(TOKEN, dump_json(applied))
        # What was approved is what was written, never the marker.
        written = self.gateway.configs[("automation", "apply_hvac_comfort")]
        self.assertEqual(written["description"], "calls " + URL)
        # Its rollback restores the old text, also a generated path.
        rollback = await self.service.rollback_change(plan_id, plan_hash)
        self.assertEqual(rollback["status"], "rollback_plan_created")
        request = {"plan_id": rollback["rollback_plan_id"], "plan_hash": rollback["plan_hash"]}
        await self.approve(request)
        undone = await self.service.apply(request["plan_id"], request["plan_hash"])
        self.assertEqual(undone["task_state"], "succeeded_verified")
        self.assertEqual(self.gateway.configs[("automation", "apply_hvac_comfort")]["description"],
                         "before " + PATH)

    async def test_a_new_plan_beside_it(self):
        old = await self.create()
        new = await self.create("ordinary text")
        self.assertNotEqual(old["plan_id"], new["plan_id"])
        self.assertIn(TOKEN, self.stored(old["plan_id"]))
        await self.approve(new)
        applied = await self.service.apply(new["plan_id"], new["plan_hash"])
        self.assertEqual(applied["task_state"], "succeeded_verified")

    async def test_recovery_after_a_lost_response(self):
        created = await self.create()
        await self.approve(created)
        self.gateway.fail_after_write_target = ("automation", "apply_hvac_comfort")
        applied = await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual((applied["task_state"], self.writes()), ("succeeded_verified", 1))


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_notification_carries_no_plan_text(self):
        case = beta30.NotificationGovernanceTests()
        await case.asyncSetUp()
        self.addAsyncCleanup(case.asyncTearDown)
        SP.reset()
        proposed = dict(copy.deepcopy(beta30.CURRENT), description="calls " + URL)
        created = await case.service.create_plan(
            title="Synthetic " + PATH, description="Synthetic " + URL, operation="update_automation",
            automation_id="fixture", proposed_config=proposed)
        case.service.approve(created["plan_id"], created["plan_hash"])
        await case.notifications.process_next()
        [(_method, _path, body)] = case.rest.calls
        self.assertNotIn(TOKEN, json.dumps(body))
        self.assertNotIn("Synthetic", json.dumps(body))


class CostTests(Unconfigured):
    def timed(self, call) -> float:
        started = time.perf_counter()
        call()
        return time.perf_counter() - started

    def test_hostile_text_costs_one_pass(self):
        size = 200_000
        for name, unit in {
            "backslashes": "\\", "percents": "%", "encoded_percents": "%25", "slashes": "/",
            "escaped_slashes": "\\/", "prefixes": "/private_", "prefix_pieces": "privat",
            "long_token": "a", "cut_paths": "/" + SECRET[:-1] + " ", "encoded_p": "%2570",
            "decoration": "/" + SECRET[:-1] + "." * 20,
        }.items():
            text = "/" + PREFIX + (unit * (size // len(unit) + 1))[:size]
            for call in (SP._shape_spans, SP.redact_tree, SP.redact_lines,
                         lambda value: SP.mask_bytes(value.encode())):
                with self.subTest(text=name):
                    # Seconds would mean quadratic; one pass is milliseconds.
                    self.assertLess(self.timed(lambda: call(text)), 2.0)

    def test_ordinary_text_is_not_searched(self):
        with patch.object(SP, "_SHAPE", None):
            self.assertEqual(SP._shape_spans("ordinary text " * 1000), [])


# Building a module's application would configure the process-wide screens.
def tearDownModule():
    SP.reset()
    from ha_mcp_engineering import secret_set

    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
