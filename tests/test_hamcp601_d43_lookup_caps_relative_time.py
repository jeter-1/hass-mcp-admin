"""HAMCP-601 (D43): the 100-id lookup cap and relative history times.

D43 (Josh, "Q-AE all") raises ``MAX_ENTITY_LOOKUP_IDS`` from 50 to 100 and
accepts ha-mcp 9.2.0's relative time grammar, ``^(\\d+)(min|[hdwm])$`` on the
lowercased, stripped input (``min`` = minutes, ``m`` = 30 days), for the
history read's ``start_time`` and ``end_time`` only. The per-call history caps
(8 ids, 168 hours) are disclosed, not raised, and the logbook keeps ISO-only.

Synthetic values only; nothing is contacted.
"""

from datetime import datetime, timedelta, timezone
import ast
import inspect
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from test_hamcp592_parity_matrix import native  # noqa: E402

from ha_mcp_engineering.clients import logbook  # noqa: E402
from ha_mcp_engineering.errors import InvalidRequestError  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
GET_ENTRIES = "config/entity_registry/get_entries"


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


def options(**changes):
    base = {"entity_ids": None, "start_time": None, "end_time": None,
            "significant_changes_only": None, "limit": None, "offset": None, "order": None,
            "fields": None, "source": None, "period": None, "statistic_types": None}
    base.update(changes)
    return base


def request(**changes):
    with patch.object(compatibility, "datetime", FixedClock):
        return compatibility._history_request("light.synthetic_lamp", 24, True, options(**changes))


def window(**changes):
    result = request(**changes)["window"]
    return result["start"], result["end"]


class RelativeTimeTests(unittest.TestCase):

    def test_each_unit_counts_back_from_one_now(self):
        for text, delta in (("30min", timedelta(minutes=30)), ("24h", timedelta(hours=24)),
                            ("7d", timedelta(days=7)), ("1h", timedelta(hours=1))):
            with self.subTest(start_time=text):
                self.assertEqual(window(start_time=text), (NOW - delta, NOW))

    def test_input_is_stripped_and_lowercased(self):
        for text in ("24H", " 24h ", "\t24h\n"):
            with self.subTest(start_time=text):
                self.assertEqual(window(start_time=text), (NOW - timedelta(hours=24), NOW))
        self.assertEqual(window(start_time="30MIN")[0], NOW - timedelta(minutes=30))

    def test_a_relative_end_time_counts_back_from_the_same_now(self):
        start, end = window(start_time="2w", end_time="1w")
        self.assertEqual((start, end), (NOW - timedelta(weeks=2), NOW - timedelta(weeks=1)))
        start, end = window(start_time="25h", end_time="1h")
        self.assertEqual((start, end), (NOW - timedelta(hours=25), NOW - timedelta(hours=1)))

    def test_start_relative_with_an_iso_end_and_the_reverse(self):
        end = NOW - timedelta(hours=2)
        self.assertEqual(window(start_time="3h", end_time=end.isoformat()),
                         (NOW - timedelta(hours=3), end))
        start = NOW - timedelta(hours=5)
        self.assertEqual(window(start_time=start.isoformat(), end_time="1h"),
                         (start, NOW - timedelta(hours=1)))

    def test_iso_times_still_work(self):
        self.assertEqual(window(start_time="2026-12-08T10:00:00Z", end_time="2026-12-08T11:00:00Z"),
                         (NOW - timedelta(hours=2), NOW - timedelta(hours=1)))

    def test_a_month_is_thirty_days_and_the_window_refuses_it_with_the_recipe(self):
        for text in ("1m", "2w", "8d", "169h"):
            with self.subTest(start_time=text):
                with self.assertRaises(InvalidRequestError) as caught:
                    request(start_time=text)
                message = str(caught.exception)
                self.assertIn("168 hours", message)
                self.assertIn("end_time", message)
                self.assertIn("split", message.lower())

    def test_a_month_relative_end_with_a_matching_start_is_a_legal_window(self):
        start, end = window(start_time="1m", end_time="23d")
        self.assertEqual((start, end), (NOW - timedelta(days=30), NOW - timedelta(days=23)))

    def test_a_malformed_relative_time_is_refused_with_the_grammar_hint(self):
        for text in ("5x", "-1h", "h", "24", "1.5h", "24hh", "1 h", "٢٤h", "1h2", ""):
            for field in ("start_time", "end_time"):
                with self.subTest(field=field, value=text):
                    with self.assertRaises(InvalidRequestError) as caught:
                        request(**{field: text}) if field == "start_time" else request(
                            start_time="3h", end_time=text)
                    message = str(caught.exception)
                    self.assertIn("ISO", message)
                    self.assertIn("'30min', '24h', '7d', '2w', '1m' (= 30 days)", message)

    def test_a_non_string_is_refused_and_a_huge_count_does_not_crash(self):
        for value in (24, 24.0, True, ["24h"]):
            with self.subTest(value=value):
                with self.assertRaises(InvalidRequestError):
                    request(start_time=value)
        for text in ("999999999w", "999999999d", "999999999m", "9" * 40 + "h"):
            with self.subTest(start_time=text):
                with self.assertRaises(InvalidRequestError):
                    request(start_time=text)

    def test_a_relative_start_not_before_the_end_is_refused(self):
        with self.assertRaises(InvalidRequestError) as caught:
            request(start_time="1h", end_time="2h")
        self.assertIn("before", str(caught.exception))

    def test_the_statistics_source_shares_the_parser(self):
        with patch.object(compatibility, "statistics_policy_allows_read", return_value=True), \
                patch.object(compatibility, "datetime", FixedClock):
            result = compatibility._history_request(
                "sensor.synthetic_energy", 24, True, options(source="statistics", start_time="24h"))
        self.assertEqual(result["window"]["start"], NOW - timedelta(hours=24))

    def test_the_parser_is_called_only_from_the_history_request(self):
        tree = ast.parse(inspect.getsource(compatibility))
        callers = set()
        for function in ast.walk(tree):
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for node in ast.walk(function):
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                            and node.func.id == "_relative_time"):
                        callers.add(function.name)
        self.assertEqual(callers - {"_relative_time"}, {"_history_window"})
        windows = set()
        for function in ast.walk(tree):
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for node in ast.walk(function):
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                            and node.func.id == "_history_window"):
                        windows.add(function.name)
        self.assertEqual(windows, {"_history_request"})


class LogbookStaysIsoOnlyTests(unittest.TestCase):

    def test_the_logbook_window_refuses_a_relative_time_unchanged(self):
        for field in ("start_time", "end_time"):
            for text in ("24h", "30min", "1m"):
                with self.subTest(field=field, value=text):
                    kwargs = {"start_time": None, "end_time": None, field: text}
                    with self.assertRaises(InvalidRequestError) as caught:
                        logbook.resolve_window(NOW, 12, kwargs["start_time"], kwargs["end_time"])
                    message = str(caught.exception)
                    self.assertIn("ISO-8601", message)
                    self.assertNotIn("30min", message)

    def test_the_logbook_module_has_no_relative_parser(self):
        source = inspect.getsource(logbook)
        self.assertNotIn("_relative_time", source)
        self.assertNotIn("RELATIVE_TIME", source)


class HundredIdCapTests(unittest.IsolatedAsyncioTestCase):

    def test_the_constant_is_one_hundred(self):
        self.assertEqual(compatibility.MAX_ENTITY_LOOKUP_IDS, 100)

    def test_the_history_per_call_cap_is_still_eight(self):
        self.assertEqual(compatibility.HISTORY_MAX_ENTITIES, 8)
        ids = [f"light.synthetic_{n}" for n in range(9)]
        with patch.object(compatibility, "datetime", FixedClock):
            kept = compatibility._history_request("", 24, True, options(entity_ids=ids[:8]))
            self.assertEqual(len(kept["ids"]), 8)
            with self.assertRaises(Exception) as caught:
                compatibility._history_request("", 24, True, options(entity_ids=ids))
        # HAMCP-707: the refusal names the bound and the split.
        self.assertEqual(caught.exception.details,
                         {"field": "entity_ids", "reason": "count_out_of_range", "minimum": 1,
                          "maximum": 8, "hint": "Pass at most 8 per call; split a longer list across calls."})

    async def test_registry_lookup_accepts_one_hundred_ids_in_one_frame(self):
        ids = [f"light.synthetic_{n}" for n in range(100)]
        reply, _, ws = await native(
            lambda: compatibility.list_entity_registry(entity_ids=ids),
            ws_map={GET_ENTRIES: {entity_id: None for entity_id in ids}})
        frames = [call.args[0] for call in ws.await_args_list if call.args[0]["type"] == GET_ENTRIES]
        self.assertEqual([len(frame["entity_ids"]) for frame in frames], [100])
        self.assertEqual(len(reply["data"]["errors"]), 100)

    async def test_registry_lookup_refuses_one_hundred_and_one_before_any_read(self):
        ids = [f"light.synthetic_{n}" for n in range(101)]
        reply, rest, ws = await native(
            lambda: compatibility.list_entity_registry(entity_ids=ids), ws_map={})
        self.assertIs(reply["success"], False)
        self.assertEqual(reply["details"], {"field": "entity_ids", "reason": "count_out_of_range", "minimum": 1,
                                            "maximum": 100, "hint": "Pass at most 100 per call; split a longer list across calls."})
        self.assertEqual((rest.await_count, ws.await_count), (0, 0))

    async def test_get_entity_reads_one_hundred_ids_and_refuses_one_hundred_and_one(self):
        state = {"entity_id": "light.synthetic_lamp", "state": "on", "attributes": {},
                 "last_changed": "2026-12-08T11:00:00+00:00",
                 "last_updated": "2026-12-08T11:00:00+00:00"}
        ids = [f"light.synthetic_{n}" for n in range(100)]
        rest_map = {"/states/": {**state}, "/config": {"time_zone": "UTC"}}
        reply, rest, _ = await native(lambda: compatibility.get_entity(ids), rest_map=rest_map)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"]["count"], 100)
        over = [f"light.synthetic_{n}" for n in range(101)]
        reply, rest, _ = await native(lambda: compatibility.get_entity(over), rest_map=rest_map)
        self.assertFalse(reply["success"])
        self.assertEqual(reply["details"]["reason"], "count_out_of_range")
        rest.assert_not_awaited()

    async def test_entries_are_chunked_at_the_cap(self):
        ids = [f"light.synthetic_{n}" for n in range(compatibility.MAX_ENTITY_LOOKUP_IDS * 2 + 1)]
        seen = []

        async def command(message, *args, **kwargs):
            seen.append(list(message["entity_ids"]))
            return {entity_id: None for entity_id in message["entity_ids"]}

        with patch.object(compatibility, "ws_command", side_effect=command):
            entries = await compatibility._entity_entries(ids)
        self.assertEqual([len(chunk) for chunk in seen], [100, 100, 1])
        self.assertEqual([entity_id for chunk in seen for entity_id in chunk], ids)
        self.assertEqual(set(entries), set(ids))

    @staticmethod
    def _json_list(count):
        return "[" + ",".join(f'"light.synthetic_{n}"' for n in range(count)) + "]"

    def test_a_json_string_list_of_one_hundred_is_accepted_and_one_hundred_and_one_refused(self):
        ids = compatibility._requested_entity_ids(self._json_list(100))
        self.assertEqual(len(ids), 100)
        with self.assertRaises(Exception) as string_caught:
            compatibility._requested_entity_ids(self._json_list(101))
        with self.assertRaises(Exception) as list_caught:
            compatibility._requested_entity_ids([f"light.synthetic_{n}" for n in range(101)])
        self.assertEqual(string_caught.exception.details, list_caught.exception.details)
        self.assertEqual(str(string_caught.exception), str(list_caught.exception))
        self.assertEqual(string_caught.exception.details,
                         {"field": "entity_id", "reason": "count_out_of_range", "minimum": 1, "maximum": 100,
                          "hint": "Pass at most 100 per call; split a longer list across calls."})

    async def test_get_entity_accepts_a_json_string_of_one_hundred_ids(self):
        state = {"entity_id": "light.synthetic_lamp", "state": "on", "attributes": {},
                 "last_changed": "2026-12-08T11:00:00+00:00",
                 "last_updated": "2026-12-08T11:00:00+00:00"}
        rest_map = {"/states/": {**state}, "/config": {"time_zone": "UTC"}}
        reply, _, _ = await native(
            lambda: compatibility.get_entity(self._json_list(100)), rest_map=rest_map)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"]["count"], 100)
        reply, rest, _ = await native(
            lambda: compatibility.get_entity(self._json_list(101)), rest_map=rest_map)
        self.assertFalse(reply["success"])
        self.assertEqual(reply["details"], {"field": "entity_id", "reason": "count_out_of_range", "minimum": 1,
                                            "maximum": 100, "hint": "Pass at most 100 per call; split a longer list across calls."})
        rest.assert_not_awaited()

    async def test_the_other_lookup_paths_take_no_string_encoded_list(self):
        # list_entity_registry and get_history accept only a real list for
        # entity_ids; a JSON string is refused as not_a_list, so they have no
        # string-length cap to align.
        text = self._json_list(100)
        reply, rest, ws = await native(
            lambda: compatibility.list_entity_registry(entity_ids=text), ws_map={})
        self.assertEqual(reply["details"], {"field": "entity_ids", "reason": "not_a_list"})
        self.assertEqual((rest.await_count, ws.await_count), (0, 0))
        with self.assertRaises(Exception) as caught:
            compatibility._history_request("", 24, True, options(entity_ids=text))
        self.assertEqual(caught.exception.details,
                         {"field": "entity_ids", "reason": "not_a_list"})

    def test_a_non_lookup_string_list_caller_still_caps_at_sixty_four(self):
        self.assertEqual(compatibility.MAX_STATE_KEYS, 64)
        for field in ("fields", "attribute_keys"):
            for count, ok in ((64, True), (65, False)):
                with self.subTest(field=field, count=count):
                    text = "[" + ",".join(f'"key_{n}"' for n in range(count)) + "]"
                    if ok:
                        self.assertEqual(len(compatibility._string_list(text, field)), 64)
                    else:
                        with self.assertRaises(Exception) as caught:
                            compatibility._string_list(text, field)
                        self.assertEqual(caught.exception.details,
                                         {"field": field, "reason": "count_out_of_range", "minimum": 0, "maximum": 64,
                                          "hint": "Pass at most 64 per call; split a longer list across calls."})

    def test_the_default_cap_of_the_shared_helper_is_unchanged(self):
        self.assertEqual(inspect.signature(compatibility._string_list).parameters["max_items"].default,
                         compatibility.MAX_STATE_KEYS)


class DocumentedCaps(unittest.TestCase):
    """HAMCP601-R1-01: the matrix and the design note say what the code now does."""

    def row(self, tool):
        found = []

        def walk(value):
            if isinstance(value, dict):
                if value.get("tool") == tool and "detail" in value:
                    found.append(value["detail"])
                for item in value.values():
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)
        walk(json.loads((ROOT / "docs" / "read_coverage_matrix.json").read_text(encoding="utf-8")))
        self.assertEqual(len(found), 1, tool)
        return found[0]

    def test_the_registry_lookup_row_names_the_hundred_id_cap_not_fifty(self):
        detail = self.row("list_entity_registry")
        self.assertIn("entity_ids (1-100", detail)
        self.assertNotIn("1-50", detail)
        text = (ROOT / "docs" / "READ_COVERAGE_MATRIX.md").read_text(encoding="utf-8")
        line = next(l for l in text.splitlines() if l.startswith("| `list_entity_registry` |"))
        self.assertIn("entity_ids (1-100", line)
        self.assertNotIn("1-50", line)

    def test_the_history_row_names_the_relative_time_forms(self):
        detail = self.row("get_history")
        self.assertIn("relative form", detail)
        self.assertIn("24h", detail)
        text = (ROOT / "docs" / "READ_COVERAGE_MATRIX.md").read_text(encoding="utf-8")
        line = next(l for l in text.splitlines() if l.startswith("| `get_history` |"))
        self.assertIn("relative form", line)

    def test_the_visibility_design_note_names_the_hundred_id_registry_lookup(self):
        text = (ROOT / "docs" / "HAMCP_530_NATIVE_VISIBILITY_POLICY_DESIGN_NOTE.md").read_text(encoding="utf-8")
        self.assertIn("1-100 `entity_ids`", text)
        self.assertNotIn("1-50 `entity_ids`", text)


if __name__ == "__main__":
    unittest.main()
