"""HAMCP-707 (D19 J14): a get_state_runs refusal names the closed parameter it concerns.

2.16 acceptance found every argument refusal was the bare ``invalid_arguments``,
so a caller could not tell which argument to fix. The refusal now carries
``parameter``: one of the tool's own argument names, or ``"arguments"`` for the
argument object itself. A caller's value, or an unknown key the caller sent,
never appears, and StateRunsTool.run passes on only that closed name.

Synthetic fixtures only; no Home Assistant is contacted.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.errors import ErrorCode  # noqa: E402
from ha_mcp_engineering.state_runs import contracts as c  # noqa: E402
from ha_mcp_engineering.tools import state_runs as tool_module  # noqa: E402
from tests import test_hamcp547_state_runs as s547  # noqa: E402

ENTITY, S, DAY, arg = s547.ENTITY, s547.S, s547.DAY, s547.arg
NOW_MS = s547.NOW_MS
NEEDLE = "synthetic-argument-needle"
BASE = {"entity_id": ENTITY, "start": arg(S), "end": arg(S + DAY), "match": {"states": ["on"]}}

# Each refusal and the one parameter it names.
CASES = (
    ("not a dict", [], "arguments"),
    ("unknown key", {**BASE, NEEDLE: 1}, "arguments"),
    ("missing end and start", {"entity_id": ENTITY, "match": {"states": ["on"]}}, "end"),
    ("missing match", {key: BASE[key] for key in ("entity_id", "start", "end")}, "match"),
    ("null counts as missing", {**BASE, "start": None}, "start"),
    ("entity_id", {**BASE, "entity_id": NEEDLE}, "entity_id"),
    ("source", {**BASE, "source": NEEDLE}, "source"),
    ("top", {**BASE, "top": NEEDLE}, "top"),
    ("top zero", {**BASE, "top": 0}, "top"),
    ("match key", {**BASE, "match": {NEEDLE: 1}}, "match"),
    ("match two kinds", {**BASE, "match": {"states": [NEEDLE], "below": 1}}, "match"),
    ("match states", {**BASE, "match": {"states": [NEEDLE, NEEDLE]}}, "match"),
    ("match threshold", {**BASE, "match": {"below": float("nan")}}, "match"),
    ("statistics states", {**BASE, "source": "statistics"}, "match"),
    ("history statistic", {**BASE, "statistic": "max"}, "statistic"),
    ("statistic", {**BASE, "source": "statistics", "match": {"below": 1}, "statistic": NEEDLE}, "statistic"),
    ("start text", {**BASE, "start": NEEDLE}, "start"),
    ("start before 1970", {**BASE, "start": "1969-12-31T00:00:00Z"}, "start"),
    ("end text", {**BASE, "end": NEEDLE}, "end"),
    ("end at start", {**BASE, "end": arg(S)}, "end"),
    ("end in the future", {**BASE, "end": "2027-11-28T00:00:00Z"}, "end"),
)


class ContractNamesTheParameter(unittest.TestCase):
    def test_each_refusal_names_its_parameter(self):
        for name, arguments, parameter in CASES:
            with self.subTest(name):
                with self.assertRaises(c.StateRunsError) as caught:
                    c.validate_arguments(arguments, now_ms=NOW_MS)
                self.assertEqual(caught.exception.details,
                                 {"reason": "invalid_arguments", "fallback_occurred": False,
                                  "parameter": parameter})
                self.assertNotIn(NEEDLE, json.dumps(caught.exception.details))

    def test_only_a_closed_name_is_kept(self):
        self.assertEqual(c.PARAMETERS, c.ALLOWED_ARGUMENTS | {"arguments"})
        for parameter in (NEEDLE, "extra", "", None, 1):
            with self.subTest(parameter=parameter):
                self.assertEqual(c.StateRunsError("invalid_arguments", parameter=parameter).details,
                                 {"reason": "invalid_arguments", "fallback_occurred": False})

    def test_other_reasons_never_carry_a_parameter(self):
        for reason in c.StateRunsError.REASONS - {"invalid_arguments"}:
            with self.subTest(reason):
                self.assertNotIn("parameter", c.StateRunsError(reason, parameter="start").details)


class ToolPassesOnlyTheClosedName(s547.Base):
    async def asyncSetUp(self):
        clock = patch.object(c.time, "time", return_value=NOW_MS / 1000)
        clock.start()
        self.addCleanup(clock.stop)

    async def test_the_boundary_refusal_names_the_parameter_and_reflects_nothing(self):
        with patch.object(tool_module, "make_readers", side_effect=AssertionError("dispatched past the boundary")):
            for name, arguments, parameter in CASES:
                if type(arguments) is not dict:
                    continue  # the SDK boundary takes only an argument object
                with self.subTest(name):
                    rendered = await tool_module.registered_tool().run(arguments)
                    response = json.loads(rendered)
                    self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value)
                    self.assertEqual(response["details"],
                                     {"reason": "invalid_arguments", "fallback_occurred": False,
                                      "parameter": parameter})
                    self.assertNotIn(NEEDLE, rendered)

    async def test_a_long_window_still_states_only_its_limit(self):
        response = json.loads(await tool_module.registered_tool().run(
            {**BASE, "end": arg(S + 93 * DAY)}))
        self.assertEqual(response["details"], {"reason": "window_too_large", "fallback_occurred": False,
                                               "max_days": c.MAX_DAYS["history"]})


if __name__ == "__main__":
    unittest.main()
