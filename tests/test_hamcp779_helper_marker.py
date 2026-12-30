"""HAMCP-779: ``control_helper`` does not write a hidden text back.

An ``input_text`` value that a client read from a reply can be a redaction
marker. Sent back, it would replace the real text in Home Assistant. The check
runs only for a request without a saved record. The harness, targets and values
are the synthetic ones of ``test_typed_helper_value``.
"""

import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering.helper_value import service as helper_service  # noqa: E402
from ha_mcp_engineering.helper_value.contracts import HelperRefusal, digest  # noqa: E402
from ha_mcp_engineering.helper_value.service import HELPER_VALUE_OPERATIONS  # noqa: E402
from ha_mcp_engineering.tools.governance import get_execution_task  # noqa: E402
from ha_mcp_engineering.tools.helper import control_helper  # noqa: E402
from tests import test_typed_helper_value as older  # noqa: E402

TEXT = "input_text.synthetic"
CHOICE = "input_select.synthetic"
CATEGORY = "helper_value_is_redaction_marker"
MARKERS = (
    "[REDACTED:token]",
    "door [REDACTED:password] code",
    "[redacted:token]",
    "%5BREDACTED:token%5D",
    "[TRUNCATED]",
)
ORDINARY = ("********", "redacted", "[note] back at 7", "")


class HelperMarkerTests(older.HelperTests):
    """Only the cases of this file: the older ones run in their own module."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.transport.states[TEXT]["attributes"] = {
            "min": 0, "max": 100, "pattern": None, "mode": "text"}

    def files(self) -> dict[str, bytes]:
        root = Path(self.tmp.name)
        return {str(path.relative_to(root)): path.read_bytes()
                for path in sorted(root.rglob("*")) if path.is_file()}

    async def before_the_check(self, request):
        """The call as beta.25 answers it: that code has no such check."""

        with patch.object(helper_service, "marker_like_text", return_value=False):
            return await self.call(request)

    async def test_a_marker_is_refused_before_anything_is_saved_or_sent(self) -> None:
        for value in MARKERS:
            with self.subTest(value=value):
                before = self.files()
                request = self.request(TEXT, "set_value", value)
                with self.assertRaisesRegex(HelperRefusal, CATEGORY):
                    await self.call(request)
                self.assertEqual(self.dispatches(), [])
                self.assertFalse([name for name, data in self.files().items()
                                  if request.task_id in name or request.task_id.encode() in data])
                self.assertEqual({name for name in self.files() if name.endswith(".json")},
                                 {name for name in before if name.endswith(".json")})
                self.assertEqual(self.transport.states[TEXT]["state"], "abc")
                self.settled()

    async def test_the_tool_answers_with_the_reason_and_no_task(self) -> None:
        request = self.request(TEXT, "set_value", MARKERS[0])
        self.telemetry.ordinary_helper_value_binding = digest(request.model_dump())
        with patch.object(HELPER_VALUE_OPERATIONS, "service", self.service):
            reply = json.dumps(json.loads(await control_helper(**request.model_dump())))
        self.assertIn(CATEGORY, reply)
        self.assertNotIn(request.task_id, reply)
        self.assertEqual(self.transport.writes, 0)

    async def test_the_refused_operation_id_works_with_a_real_value(self) -> None:
        request = self.request(TEXT, "set_value", MARKERS[0])
        with self.assertRaisesRegex(HelperRefusal, CATEGORY):
            await self.call(request)
        await self.assert_verified(request.model_copy(update={"value": "back at 7"}), "back at 7")

    async def test_ordinary_text_is_written(self) -> None:
        for value in ORDINARY:
            with self.subTest(value=value):
                await self.assert_verified(self.request(TEXT, "set_value", value), value)

    async def test_the_live_value_sent_again_stays_no_change(self) -> None:
        self.transport.states[TEXT]["state"] = MARKERS[0]
        result = await self.call_ok(self.request(TEXT, "set_value", MARKERS[0]))
        self.assertEqual(result["status"], "no_change")
        self.assertEqual(self.dispatches(), [])

    async def test_a_live_option_that_reads_like_a_marker_is_selected(self) -> None:
        self.transport.states[CHOICE]["attributes"]["options"].append(MARKERS[0])
        await self.assert_verified(self.request(CHOICE, "select_option", MARKERS[0]), MARKERS[0])

    async def test_a_marker_that_is_no_live_option_is_refused_as_before(self) -> None:
        with self.assertRaises(HelperRefusal) as refusal:
            await self.call(self.request(CHOICE, "select_option", MARKERS[0]))
        self.assertNotIn(CATEGORY, str(refusal.exception))
        self.assertEqual(self.dispatches(), [])

    async def test_a_saved_request_keeps_its_answer(self) -> None:
        # Written before the upgrade: read again, asked again, after a restart.
        request = self.request(TEXT, "set_value", MARKERS[0])
        first = await self.before_the_check(request)
        self.assertEqual(first["status"], "succeeded_verified")
        await self.service.close()
        self.service = self.make_service()
        again = await self.call_ok(request)
        self.assertEqual(again["status"], "succeeded_verified")
        with patch.object(HELPER_VALUE_OPERATIONS, "service", self.service):
            self.assertIn("succeeded_verified", await get_execution_task(request.task_id))
        self.assertEqual(self.transport.writes, 1)

    async def test_an_open_request_is_still_reconciled(self) -> None:
        self.transport.mode = "ack_only"
        request = self.request(TEXT, "set_value", MARKERS[0])
        first = await self.before_the_check(request)
        self.assertEqual((first["terminal"], first["status"]), (False, "changed_unverified"))
        await self.service.close()
        self.service = self.make_service()
        self.assertEqual((await self.call_ok(request))["status"], "changed_unverified")
        self.transport.states[TEXT].update(state=MARKERS[0], last_updated="synthetic-revision-2")
        self.clock.advance(121)  # the claim of the closed service ends
        final = await self.service.reconcile(request.task_id)
        self.assertEqual(final["status"], "succeeded_verified", final)
        self.assertEqual(self.transport.writes, 1)


for _name in [name for name in dir(older.HelperTests) if name.startswith("test_")]:
    setattr(HelperMarkerTests, _name, None)
del _name
