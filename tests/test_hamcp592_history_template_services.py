"""HAMCP-592 A2, A3 and A9: get_history, render_template and list_services.

A2 (sheet B5: "extend get_history incl. statistics, and that counts as
parity"): any new argument selects a structured reply for 1-8 entities with
an explicit window, per-entity paging, order, closed ``fields``, local
timestamps next to Core's UTC ones and the zone in metadata. The statistics
source reads the recorder through the native get_statistics service, and is
refused before any read when that tool's policy is not the native route.
A call with only the 2.13 arguments is unchanged.

A3 ("REST + envelope"): render_template returns ``{success, result,
template}``; ``result`` is Core's rendered text, never parsed.

A9 ("paging, filters, detail_level"): list_services pages with limit (1-200,
default 50) and offset in place of the fixed 50 cap, filters by query, and
projects with detail_level, service_fields and fields. A page ends early
rather than exceed the response budget.

Synthetic Core fakes only; nothing is contacted.
"""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import secrets
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

import test_hamcp547_statistics_read as s547  # noqa: E402
from test_hamcp288_secret_path_containment import url  # noqa: E402
from test_hamcp592_parity_matrix import HISTORY_CORE  # noqa: E402

from ha_mcp_engineering import secret_paths  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.statistics_read import contracts as STATISTICS  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools import statistics_read as stats_tool  # noqa: E402

TEMPERATURE = "sensor.synthetic_temperature"
HUMIDITY = "sensor.synthetic_humidity"
ABSENT = "sensor.synthetic_absent"
CONFIG = {"/config": {"time_zone": "America/Chicago"}}
WINDOW = {"start_time": "2026-10-19T00:00:00Z", "end_time": "2026-10-19T12:00:00Z"}
STATS_WINDOW = {"start_time": "2026-11-20T00:00:00Z", "end_time": "2026-11-20T03:00:00Z"}


def state(entity_id, value, changed, updated=None, **attributes):
    return {"entity_id": entity_id, "state": value, "attributes": attributes,
            "last_changed": changed, "last_updated": updated or changed}


HUMIDITY_CORE = [
    state(HUMIDITY, "40", "2026-10-19T01:00:00+00:00"),
    state(HUMIDITY, "41", "2026-10-19T02:00:00+00:00"),
    state(HUMIDITY, "42", "2026-10-19T03:00:00+00:00"),
]


async def served(call, *, rest_map=None, reader=None):
    """A tool call with Core faked; returns the reply, the REST mock and the reader factory.

    REST serves the first ``rest_map`` value whose key prefixes the path; a
    path with no entry raises (the zone read then reports no zone). The
    statistics reader is the 547 recorder fake behind ``make_reader``.
    """
    async def read(method, path, *args, **kwargs):
        for prefix, value in (rest_map or {}).items():
            if str(path).startswith(prefix):
                if isinstance(value, BaseException):
                    raise value
                return deepcopy(value)
        raise AssertionError(f"unexpected REST read {path}")

    rest = AsyncMock(side_effect=read)
    ws = AsyncMock(side_effect=AssertionError("unexpected WebSocket read"))
    make_reader = patch.object(stats_tool, "make_reader",
                               side_effect=(lambda: reader) if reader is not None else
                               AssertionError("unexpected statistics read"))
    telemetry, token = begin_request("synthetic-hamcp592")
    telemetry.caller_id = "synthetic_authenticated_caller"
    telemetry.core_dispatch_authorizer = lambda: True
    try:
        with patch.object(compatibility, "rest", new=rest), \
                patch.object(compatibility, "ws_command", new=ws), make_reader as made:
            reply = json.loads(await call())
    finally:
        end_request(token)
    return reply, rest, made


def paths(rest):
    return [str(call.args[1]) for call in rest.await_args_list]


class Case(unittest.IsolatedAsyncioTestCase):

    def assert_refused(self, reply, field, reason):
        self.assertIs(reply.get("success"), False, reply)
        self.assertEqual((reply["error"], reply["error_code"]),
                         (GovernanceError.__name__, ErrorCode.VALIDATION_FAILURE.value))
        # HAMCP-707: a count refusal states its bound, so a reason may be the full details.
        expected = {"reason": reason} if isinstance(reason, str) else reason
        self.assertEqual(reply["details"], {"field": field, **expected})

    def assert_malformed(self, reply, category):
        self.assertIs(reply.get("success"), False, reply)
        # A structured reply names the error as get_entity's does (GovernanceError),
        # a plain one by its class; the code is the same.
        self.assertIn(reply["error"], (GovernanceError.__name__, HomeAssistantApiError.__name__))
        self.assertEqual(reply["error_code"], HomeAssistantApiError.code.value)
        self.assertEqual(reply["details"],
                         {"endpoint_category": category, "status": "malformed_response"})

    def limited(self, limit):
        settings = replace(compatibility.SETTINGS, response_size_limit=limit)
        patcher = patch.object(compatibility, "SETTINGS", settings)
        patcher.start()
        self.addCleanup(patcher.stop)


# ----- A2: the structured history read ----------------------------------------

class HistoryTests(Case):

    async def test_the_2_13_call_is_unchanged(self):
        reply, rest, made = await served(
            lambda: compatibility.get_history(TEMPERATURE, 12),
            rest_map={"/history/period/": HISTORY_CORE})
        # One read, no zone read, Core's list of lists returned as it was.
        self.assertEqual(len(paths(rest)), 1)
        self.assertIn("minimal_response", paths(rest)[0])
        self.assertIn("significant_changes_only=1", paths(rest)[0])
        self.assertEqual(reply["data"], HISTORY_CORE)
        made.assert_not_called()

    async def test_the_structured_reply(self):
        reply, rest, _ = await served(
            lambda: compatibility.get_history(TEMPERATURE, minimal=False, **WINDOW),
            rest_map={"/history/period/": HISTORY_CORE, **CONFIG})
        self.assertTrue(reply["success"], reply)
        history_path, config_path = paths(rest)
        self.assertTrue(history_path.startswith("/history/period/2026-10-19T00%3A00%3A00%2B00%3A00"))
        self.assertIn("end_time=2026-10-19T12%3A00%3A00%2B00%3A00", history_path)
        self.assertIn("filter_entity_id=sensor.synthetic_temperature", history_path)
        # significant_changes_only defaults to true even with minimal=False.
        self.assertIn("significant_changes_only=1", history_path)
        self.assertNotIn("minimal_response", history_path)
        self.assertEqual(config_path, "/config")
        period = {"start": "2026-10-19T00:00:00+00:00", "end": "2026-10-19T12:00:00+00:00"}
        first, second = HISTORY_CORE[0]
        self.assertEqual(reply["data"], {
            "source": "history",
            "entities": [{
                "entity_id": TEMPERATURE, "period": period,
                # Newest first by default; Core's per-row entity_id is dropped.
                "states": [
                    {"state": "21.5", "attributes": second["attributes"],
                     "last_changed": "2026-10-19T10:30:00+00:00",
                     "last_changed_local": "2026-10-19T05:30:00-05:00",
                     "last_updated": "2026-10-19T10:30:00+00:00",
                     "last_updated_local": "2026-10-19T05:30:00-05:00"},
                    {"state": "20.0", "attributes": first["attributes"],
                     "last_changed": "2026-10-19T00:00:00+00:00",
                     "last_changed_local": "2026-10-18T19:00:00-05:00",
                     "last_updated": "2026-10-19T06:00:00+00:00",
                     "last_updated_local": "2026-10-19T01:00:00-05:00"},
                ],
                "total_count": 2, "offset": 0, "limit": 100, "count": 2,
                "has_more": False, "next_offset": None,
            }],
            "period": period,
            "query_params": {"minimal_response": False, "significant_changes_only": True,
                             "limit": 100, "offset": 0, "order": "desc"},
        })
        self.assertEqual(reply["metadata"]["home_assistant_timezone"], "America/Chicago")
        self.assertEqual(reply["warnings"], [])

    async def test_several_entities_share_one_read_in_request_order(self):
        core = [HUMIDITY_CORE, HISTORY_CORE[0]]
        reply, rest, _ = await served(
            lambda: compatibility.get_history(
                entity_ids=[TEMPERATURE, ABSENT, HUMIDITY, TEMPERATURE], **WINDOW),
            rest_map={"/history/period/": core, **CONFIG})
        self.assertIn("filter_entity_id=sensor.synthetic_temperature%2Csensor.synthetic_absent"
                      "%2Csensor.synthetic_humidity", paths(rest)[0])
        # Minimal is the default: Core is asked for no attributes, and none are served.
        self.assertIn("minimal_response", paths(rest)[0])
        self.assertIn("no_attributes", paths(rest)[0])
        entities = reply["data"]["entities"]
        # Duplicates collapse; an entity with no rows is served empty.
        self.assertEqual([(entity["entity_id"], entity["total_count"]) for entity in entities],
                         [(TEMPERATURE, 2), (ABSENT, 0), (HUMIDITY, 3)])
        self.assertEqual(entities[1]["states"], [])
        self.assertFalse(any("attributes" in row for entity in entities for row in entity["states"]))

    async def test_paging_and_order_are_per_entity(self):
        reply, _, _ = await served(
            lambda: compatibility.get_history(
                entity_ids=[HUMIDITY], order="asc", limit=1, offset=1, **WINDOW),
            rest_map={"/history/period/": [HUMIDITY_CORE], **CONFIG})
        [entity] = reply["data"]["entities"]
        self.assertEqual([row["state"] for row in entity["states"]], ["41"])
        self.assertEqual({key: entity[key] for key in
                          ("total_count", "offset", "limit", "count", "has_more", "next_offset")},
                         {"total_count": 3, "offset": 1, "limit": 1, "count": 1,
                          "has_more": True, "next_offset": 2})
        last, _, _ = await served(
            lambda: compatibility.get_history(
                entity_ids=[HUMIDITY], order="asc", limit=1, offset=2, **WINDOW),
            rest_map={"/history/period/": [HUMIDITY_CORE], **CONFIG})
        [entity] = last["data"]["entities"]
        self.assertEqual(([row["state"] for row in entity["states"]], entity["has_more"],
                          entity["next_offset"]), (["42"], False, None))

    async def test_significant_changes_only_false_is_sent(self):
        _, rest, _ = await served(
            lambda: compatibility.get_history(TEMPERATURE, significant_changes_only=False, **WINDOW),
            rest_map={"/history/period/": HISTORY_CORE, **CONFIG})
        self.assertIn("significant_changes_only=0", paths(rest)[0])

    async def test_hours_sets_the_window_when_no_bounds_are_given(self):
        reply, rest, _ = await served(
            lambda: compatibility.get_history(TEMPERATURE, 6, limit=10),
            rest_map={"/history/period/": HISTORY_CORE, **CONFIG})
        period = reply["data"]["period"]
        from datetime import datetime
        span = datetime.fromisoformat(period["end"]) - datetime.fromisoformat(period["start"])
        self.assertEqual(span.total_seconds(), 6 * 3600)

    async def test_an_unknown_zone_serves_utc_only(self):
        reply, _, _ = await served(
            lambda: compatibility.get_history(TEMPERATURE, **WINDOW),
            rest_map={"/history/period/": HISTORY_CORE,
                      "/config": HomeAssistantApiError(details={"status": 500})})
        self.assertTrue(reply["success"], reply)
        self.assertIsNone(reply["metadata"]["home_assistant_timezone"])
        rows = reply["data"]["entities"][0]["states"]
        self.assertFalse(any(key.endswith("_local") for row in rows for key in row))

    async def test_fields_keep_the_named_top_level_keys(self):
        reply, _, _ = await served(
            lambda: compatibility.get_history(TEMPERATURE, fields=["entities"], **WINDOW),
            rest_map={"/history/period/": HISTORY_CORE, **CONFIG})
        self.assertEqual(set(reply["data"]), {"entities"})

    async def test_refusals_come_before_any_read(self):
        nine = [f"sensor.synthetic_{index}" for index in range(9)]
        long_ids = [f"sensor.synthetic_{'x' * 120}_{index}" for index in range(5)]
        call = compatibility.get_history
        for kwargs, field, reason in (
                ({"source": "recorder"}, "source", "not_a_source"),
                ({"entity_id": TEMPERATURE, "entity_ids": [HUMIDITY]},
                 "entity_ids", "exclusive_with_entity_id"),
                ({"entity_ids": TEMPERATURE}, "entity_ids", "not_a_list"),
                ({"entity_ids": []}, "entity_ids", {"reason": "count_out_of_range", "minimum": 1, "maximum": 8}),
                # The 8-id cap.
                ({"entity_ids": nine}, "entity_ids",
                 {"reason": "count_out_of_range", "minimum": 1, "maximum": 8, "hint": "Pass at most 8 per call; split a longer list across calls."}),
                ({"entity_id": "", "limit": 5}, "entity_id", {"reason": "count_out_of_range", "minimum": 1, "maximum": 8}),
                ({"entity_ids": ["Sensor.Bad"]}, "entity_ids", "not_an_entity_id"),
                ({"entity_id": "sensor.a,sensor.b", "limit": 5}, "entity_id", "not_an_entity_id"),
                ({"entity_ids": long_ids}, "entity_ids", "too_long"),
                ({"entity_id": TEMPERATURE, "limit": 0}, "limit", "out_of_range"),
                ({"entity_id": TEMPERATURE, "limit": 1001}, "limit", "out_of_range"),
                ({"entity_id": TEMPERATURE, "limit": True}, "limit", "out_of_range"),
                ({"entity_id": TEMPERATURE, "offset": -1}, "offset", "out_of_range"),
                ({"entity_id": TEMPERATURE, "order": "newest"}, "order", "not_an_order"),
                ({"entity_id": TEMPERATURE, "period": "hour"}, "period", "statistics_source_only"),
                ({"entity_id": TEMPERATURE, "statistic_types": ["mean"]},
                 "statistic_types", "statistics_source_only"),
                ({"entity_id": TEMPERATURE, "significant_changes_only": "yes"},
                 "significant_changes_only", "not_a_boolean"),
                ({"entity_id": TEMPERATURE, "fields": ["statistic_types"]}, "fields", "unknown_key"),
                ({"entity_id": TEMPERATURE, "fields": []}, "fields", {"reason": "count_out_of_range", "minimum": 1}),
                ({"entity_id": TEMPERATURE, "fields": "entities"}, "fields", "not_a_list"),
        ):
            with self.subTest(kwargs=kwargs):
                reply, rest, made = await served(lambda: call(**kwargs))
                self.assert_refused(reply, field, reason)
                self.assertEqual(rest.await_count, 0)
                made.assert_not_called()

    async def test_window_refusals_come_before_any_read(self):
        # The 168-hour cap, by hours and by bounds, and a malformed bound.
        for kwargs in ({"hours": 169, "limit": 5},
                       {"start_time": "2026-10-01T00:00:00Z", "end_time": "2026-10-08T00:00:01Z"},
                       {"start_time": "2026-10-19"},
                       {"start_time": "2026-10-19T12:00:00Z", "end_time": "2026-10-19T00:00:00Z"}):
            with self.subTest(kwargs=kwargs):
                reply, rest, _ = await served(lambda: compatibility.get_history(TEMPERATURE, **kwargs))
                self.assertIs(reply.get("success"), False, reply)
                self.assertEqual(reply["error_code"], ErrorCode.INVALID_REQUEST.value)
                self.assertEqual(rest.await_count, 0)

    async def test_exactly_168_hours_is_admitted(self):
        reply, _, _ = await served(
            lambda: compatibility.get_history(
                TEMPERATURE, start_time="2026-10-01T00:00:00Z", end_time="2026-10-08T00:00:00Z"),
            rest_map={"/history/period/": HISTORY_CORE, **CONFIG})
        self.assertTrue(reply["success"], reply)

    async def test_malformed_core_replies_fail(self):
        stranger = [state("sensor.synthetic_stranger", "1", "2026-10-19T01:00:00+00:00")]
        for core in ({"entity_id": TEMPERATURE}, [[]], [["row"]], [stranger],
                     [HISTORY_CORE[0], HISTORY_CORE[0]], [[{"state": "1"}]]):
            with self.subTest(core=core):
                reply, _, _ = await served(
                    lambda: compatibility.get_history(TEMPERATURE, **WINDOW),
                    rest_map={"/history/period/": core, **CONFIG})
                self.assert_malformed(reply, "history")

    async def test_an_oversize_page_keeps_whole_rows_and_says_where_to_continue(self):
        self.limited(20_000)
        bulky = [state(HUMIDITY, f"{index}", f"2026-10-19T0{index // 60}:{index % 60:02d}:00+00:00",
                       note="x" * 400) for index in range(120)]
        call = lambda offset: compatibility.get_history(  # noqa: E731
            HUMIDITY, minimal=False, order="asc", limit=1000, offset=offset, **WINDOW)
        reply, _, _ = await served(lambda: call(0),
                                   rest_map={"/history/period/": [bulky], **CONFIG})
        self.assertTrue(reply["success"], reply)
        [entity] = reply["data"]["entities"]
        self.assertTrue(0 < entity["count"] < 120)
        self.assertEqual((entity["has_more"], entity["next_offset"], entity["total_count"]),
                         (True, entity["count"], 120))
        self.assertEqual([row["state"] for row in entity["states"]],
                         [str(index) for index in range(entity["count"])])
        self.assertIn("continue each from its next_offset", " ".join(reply["warnings"]))
        self.assertNotIn("response_completeness", reply)
        self.assertLessEqual(len(json.dumps(reply["data"], separators=(",", ":"))),
                             20_000 - compatibility.HISTORY_ENVELOPE_RESERVE)
        # The continuation starts at the first row left out.
        following, _, _ = await served(lambda: call(entity["next_offset"]),
                                       rest_map={"/history/period/": [bulky], **CONFIG})
        self.assertEqual(following["data"]["entities"][0]["states"][0]["state"],
                         str(entity["count"]))

    async def test_a_trimmed_reply_fits_its_budget_at_every_size(self):
        # The row-cost estimate ignores the continuation keys a trim rewrites;
        # the final check must still bring every reply within the budget.
        reserve = compatibility.HISTORY_ENVELOPE_RESERVE

        def data():
            rows = [{"state": "s" * (index % 7), "last_changed": "2026-10-19T01:00:00+00:00"}
                    for index in range(40)]
            entity = {"entity_id": TEMPERATURE, "states": rows, "total_count": 40, "offset": 999_990,
                      "limit": 40, "count": 40, "has_more": False, "next_offset": None}
            return {"source": "history", "entities": [entity]}

        def size(value):
            return len(json.dumps(value, separators=(",", ":")))

        for budget in range(size(data()) - 600, size(data())):
            with self.subTest(budget=budget):
                self.limited(budget + reserve)
                trimmed = data()
                compatibility._fit_history(trimmed, "states", [])
                self.assertLessEqual(size(trimmed), budget)
                entity = trimmed["entities"][0]
                self.assertEqual((entity["has_more"], entity["next_offset"]),
                                 (True, 999_990 + entity["count"]))

    async def test_trimming_keeps_a_share_for_each_entity(self):
        self.limited(20_000)
        rows = {entity_id: [state(entity_id, f"{index}", "2026-10-19T01:00:00+00:00", note="y" * 400)
                            for index in range(60)] for entity_id in (TEMPERATURE, HUMIDITY)}
        reply, _, _ = await served(
            lambda: compatibility.get_history(entity_ids=[TEMPERATURE, HUMIDITY], minimal=False,
                                              **WINDOW),
            rest_map={"/history/period/": list(rows.values()), **CONFIG})
        counts = [entity["count"] for entity in reply["data"]["entities"]]
        self.assertTrue(all(count > 0 for count in counts), counts)
        self.assertLessEqual(abs(counts[0] - counts[1]), 1)

    async def test_the_secret_path_is_redacted_before_the_reply_is_sized(self):
        secret = "private_SYNTH592" + secrets.token_urlsafe(12)
        secret_paths.configure(url(secret))
        self.addCleanup(secret_paths.reset)
        row = state(TEMPERATURE, url(secret), "2026-10-19T01:00:00+00:00")
        reply, _, _ = await served(
            lambda: compatibility.get_history(TEMPERATURE, minimal=False, **WINDOW),
            rest_map={"/history/period/": [[row]], **CONFIG})
        self.assertTrue(reply["success"], reply)
        self.assertNotIn(secret, json.dumps(reply))
        self.assertIn(secret_paths.MARKER, reply["data"]["entities"][0]["states"][0]["state"])

    async def test_rows_are_sized_as_redacted(self):
        # Cursor r1 R1-01: a secret path of 8 characters grows into the
        # marker and a long one shrinks; either way the page is sized on
        # the redacted rows, so a budget that fits one form and not the
        # other decides the trim.
        self.addCleanup(secret_paths.reset)

        def data(secret):
            rows = [{"state": f"see {secret} here", "last_changed": "2026-10-19T01:00:00+00:00"}
                    for _ in range(20)]
            entity = {"entity_id": TEMPERATURE, "states": rows, "total_count": 20, "offset": 40,
                      "limit": 20, "count": 20, "has_more": False, "next_offset": None}
            return {"source": "history", "entities": [entity]}

        def size(value):
            return len(json.dumps(value, separators=(",", ":")))

        reserve = compatibility.HISTORY_ENVELOPE_RESERVE
        for secret, grows in (("s592" + secrets.token_hex(2), True),
                              ("private_SYNTH592" + secrets.token_hex(12), False)):
            with self.subTest(grows=grows):
                secret_paths.reset()
                secret_paths.configure(url(secret))
                raw = data(secret)
                redacted = deepcopy(raw)
                redacted["entities"][0]["states"] = [
                    secret_paths.redact_tree(row) for row in redacted["entities"][0]["states"]]
                self.assertEqual(size(redacted) > size(raw), grows)
                # The budget fits the raw rows when they grow, the redacted ones when they shrink.
                budget = min(size(raw), size(redacted))
                self.limited(budget + reserve)
                compatibility._fit_history(raw, "states", [])
                entity = raw["entities"][0]
                self.assertNotIn(secret, json.dumps(raw))
                self.assertLessEqual(size(raw), budget)
                if grows:
                    self.assertTrue(0 < entity["count"] < 20, entity["count"])
                    self.assertEqual((entity["has_more"], entity["next_offset"]),
                                     (True, 40 + entity["count"]))
                else:
                    self.assertEqual((entity["count"], entity["has_more"], entity["next_offset"]),
                                     (20, False, None))

    async def test_a_row_too_large_for_any_page_is_skipped_and_named(self):
        # Cursor r1 R1-02: the newest row is larger than the budget; the
        # smaller rows are kept and the continuation never repeats the offset.
        self.limited(12_000)
        core = [state(HUMIDITY, "40", "2026-10-19T01:00:00+00:00"),
                state(HUMIDITY, "41", "2026-10-19T02:00:00+00:00"),
                state(HUMIDITY, "42", "2026-10-19T03:00:00+00:00", note="z" * 20_000)]
        for order, states, omitted in (("desc", ["41", "40"], [0]), ("asc", ["40", "41"], [2])):
            with self.subTest(order=order):
                reply, _, _ = await served(
                    lambda: compatibility.get_history(HUMIDITY, minimal=False, order=order, **WINDOW),
                    rest_map={"/history/period/": [core], **CONFIG})
                self.assertTrue(reply["success"], reply)
                [entity] = reply["data"]["entities"]
                self.assertEqual([row["state"] for row in entity["states"]], states)
                self.assertEqual({key: entity[key] for key in (
                    "count", "total_count", "has_more", "next_offset", "omitted_offsets")},
                    {"count": 2, "total_count": 3, "has_more": False, "next_offset": None,
                     "omitted_offsets": omitted})
                self.assertIn("omitted_offsets", " ".join(reply["warnings"]))
        # Alone on its page, the row is skipped and the page still moves past it.
        alone, _, _ = await served(
            lambda: compatibility.get_history(HUMIDITY, minimal=False, limit=1, **WINDOW),
            rest_map={"/history/period/": [core], **CONFIG})
        [entity] = alone["data"]["entities"]
        self.assertEqual((entity["states"], entity["omitted_offsets"], entity["has_more"],
                          entity["next_offset"]), ([], [0], True, 1))

    async def test_a_trim_continues_past_a_skipped_row(self):
        # The skipped row is named only when it lies before next_offset; a
        # row past it is met again, and named, on the page that reaches it.
        self.limited(20_000)
        bulky = [state(HUMIDITY, f"{index}", f"2026-10-19T0{index // 60}:{index % 60:02d}:00+00:00",
                       note="x" * 400) for index in range(120)]
        bulky[0]["attributes"]["note"] = "w" * 30_000
        bulky[119]["attributes"]["note"] = "w" * 30_000
        reply, _, _ = await served(
            lambda: compatibility.get_history(HUMIDITY, minimal=False, order="asc", limit=1000,
                                              **WINDOW),
            rest_map={"/history/period/": [bulky], **CONFIG})
        [entity] = reply["data"]["entities"]
        self.assertEqual(entity["omitted_offsets"], [0])
        self.assertEqual(entity["states"][0]["state"], "1")
        self.assertEqual((entity["has_more"], entity["next_offset"]), (True, 1 + entity["count"]))
        self.assertLessEqual(len(json.dumps(reply["data"], separators=(",", ":"))),
                             20_000 - compatibility.HISTORY_ENVELOPE_RESERVE)

    async def test_every_row_size_near_the_budget_advances(self):
        # Each size of a first row near the budget either fits beside the
        # envelope after the trim rewrites the continuation keys (a long
        # next_offset where null stood), or is skipped and named; no size
        # fails or repeats the offset.
        budget, offset = 6_000, 10 ** 12
        self.limited(budget + compatibility.HISTORY_ENVELOPE_RESERVE)
        for pad in range(budget - 400, budget + 20):
            rows = [{"state": "x" * pad}, {"state": "1"}]
            data = {"source": "history", "entities": [{
                "entity_id": HUMIDITY, "states": rows, "total_count": offset + 2,
                "offset": offset, "limit": 2, "count": 2, "has_more": False,
                "next_offset": None}]}
            with self.subTest(pad=pad):
                compatibility._fit_history(data, "states", [])
                [entity] = data["entities"]
                self.assertLessEqual(len(json.dumps(data, separators=(",", ":"))), budget)
                self.assertTrue(entity["count"] or entity.get("omitted_offsets"), entity)
                if entity["has_more"]:
                    self.assertGreater(entity["next_offset"], offset)

    async def test_a_skipped_row_past_the_trim_is_named_on_the_page_that_reaches_it(self):
        # Cursor r2 R2-01: the page that stops before the oversized row
        # neither names it nor warns that it does.
        self.limited(20_000)
        rows = [state(HUMIDITY, f"{index}", f"2026-10-19T01:{index:02d}:00+00:00", note="x" * 600)
                for index in range(30)]
        rows[29]["attributes"]["note"] = "w" * 30_000
        first, _, _ = await served(
            lambda: compatibility.get_history(HUMIDITY, minimal=False, order="asc", **WINDOW),
            rest_map={"/history/period/": [rows], **CONFIG})
        [entity] = first["data"]["entities"]
        self.assertTrue(entity["has_more"], entity)
        self.assertLess(entity["next_offset"], 29)
        self.assertNotIn("omitted_offsets", entity)
        self.assertNotIn("omitted_offsets", " ".join(first["warnings"]))
        self.assertIn("next_offset", " ".join(first["warnings"]))
        position, pages = entity["next_offset"], 0
        while True:
            reply, _, _ = await served(
                lambda: compatibility.get_history(HUMIDITY, minimal=False, order="asc",
                                                  offset=position, **WINDOW),
                rest_map={"/history/period/": [rows], **CONFIG})
            [entity] = reply["data"]["entities"]
            pages += 1
            if not entity["has_more"]:
                break
            self.assertGreater(entity["next_offset"], position)
            position = entity["next_offset"]
        self.assertEqual(entity["omitted_offsets"], [29])
        self.assertIn("omitted_offsets", " ".join(reply["warnings"]))

    async def test_one_entitys_skipped_row_leaves_the_others_whole(self):
        self.limited(12_000)
        big = [state(TEMPERATURE, "20", "2026-10-19T01:00:00+00:00", note="z" * 20_000)]
        reply, _, _ = await served(
            lambda: compatibility.get_history(entity_ids=[TEMPERATURE, HUMIDITY], minimal=False,
                                              **WINDOW),
            rest_map={"/history/period/": [big, HUMIDITY_CORE], **CONFIG})
        first, second = reply["data"]["entities"]
        self.assertEqual((first["states"], first["omitted_offsets"], first["has_more"]),
                         ([], [0], False))
        self.assertEqual((second["count"], second["has_more"]), (3, False))
        self.assertNotIn("omitted_offsets", second)

    async def test_a_page_with_no_room_for_any_row_fails(self):
        # Nothing fits beside the envelope: a failure, never a page that
        # repeats its own offset.
        self.limited(compatibility.HISTORY_ENVELOPE_RESERVE + 120)
        reply, _, _ = await served(
            lambda: compatibility.get_history(HUMIDITY, minimal=False, **WINDOW),
            rest_map={"/history/period/": [HUMIDITY_CORE], **CONFIG})
        self.assertIs(reply["success"], False, reply)
        self.assertEqual(reply["details"],
                         {"feature": "get_history", "reason": "page_exceeds_response_limit"})


# ----- A2: the statistics source ----------------------------------------------

class StatisticsSourceTests(Case):

    def setUp(self):
        self.recorder = s547.SyntheticRecorder()
        self.reader = s547.native.StatisticsReader(self.recorder, s547.SyntheticCore(),
                                                   known_secrets=(s547.SECRET,))

    async def call(self, **kwargs):
        arguments = {"source": "statistics", **STATS_WINDOW, **kwargs}
        return await served(lambda: compatibility.get_history(**arguments),
                            rest_map=CONFIG, reader=self.reader)

    async def test_statistics_rows_per_id(self):
        reply, rest, _ = await self.call(entity_ids=[s547.TEMP, s547.ENERGY], period="hour")
        self.assertTrue(reply["success"], reply)
        # The recorder only; REST reads the zone alone.
        self.assertEqual(paths(rest), ["/config"])
        self.assertEqual({call["type"] for call in self.recorder.calls},
                         {STATISTICS.METADATA_COMMAND, STATISTICS.ROWS_COMMAND})
        data = reply["data"]
        # Unnamed types are every type, as the delegated reply names them.
        self.assertEqual((data["source"], data["period_type"], data["statistic_types"]),
                         ("statistics", "hour", list(STATISTICS.TYPES)))
        self.assertEqual(data["time_range"], {"start": "2026-11-20T00:00:00+00:00",
                                              "end": "2026-11-20T03:00:00+00:00"})
        self.assertEqual(data["query_params"], {"statistic_types": None, "limit": 100, "offset": 0})
        starts = [s547.ms(f"2026-11-20T0{hour}:00:00Z") for hour in range(3)]
        for entity, statistic_id, unit in zip(data["entities"], (s547.TEMP, s547.ENERGY),
                                              ("°C", "kWh")):
            entry = self.recorder.metadata[statistic_id]
            have = STATISTICS.available_types(entry["mean_type"], entry["has_sum"])
            self.assertEqual(entity["entity_id"], statistic_id)
            self.assertEqual((entity["period"], entity["unit_of_measurement"]), ("hour", unit))
            self.assertEqual(entity["statistics"], [
                {"start": float(start), **{name: s547.value_for(statistic_id, start, name)
                                           for name in have}} for start in starts])
            self.assertEqual((entity["total_count"], entity["count"], entity["has_more"]),
                             (3, 3, False))
        self.assertEqual(reply["metadata"]["completeness"], "complete")
        self.assertEqual(reply["metadata"]["home_assistant_timezone"], "America/Chicago")

    async def test_unnamed_types_name_every_type_and_rows_hold_their_own(self):
        reply, _, _ = await self.call(entity_id=s547.TEMP, period="hour")
        entry = self.recorder.metadata[s547.TEMP]
        held = set(STATISTICS.available_types(entry["mean_type"], entry["has_sum"]))
        self.assertLess(len(held), len(STATISTICS.TYPES))
        self.assertEqual(reply["data"]["statistic_types"], list(STATISTICS.TYPES))
        self.assertEqual({name for row in reply["data"]["entities"][0]["statistics"]
                          for name in row} - {"start"}, held)
        absent, _, _ = await self.call(entity_id=s547.MISSING, period="hour")
        self.assertEqual(absent["data"]["statistic_types"], list(STATISTICS.TYPES))

    async def test_named_types_and_paging(self):
        reply, _, _ = await self.call(entity_id=s547.TEMP, period="hour",
                                      statistic_types=["max", "mean"], limit=2, offset=1)
        data = reply["data"]
        self.assertEqual(data["statistic_types"], ["max", "mean"])
        self.assertEqual(data["query_params"], {"statistic_types": ["max", "mean"], "limit": 2,
                                                "offset": 1})
        [entity] = data["entities"]
        self.assertEqual([set(row) for row in entity["statistics"]], [{"start", "max", "mean"}] * 2)
        self.assertEqual((entity["total_count"], entity["count"], entity["has_more"],
                          entity["next_offset"]), (3, 2, False, None))
        first, _, _ = await self.call(entity_id=s547.TEMP, period="hour", limit=1)
        self.assertEqual((first["data"]["entities"][0]["has_more"],
                          first["data"]["entities"][0]["next_offset"]), (True, 1))

    async def test_the_whole_admitted_window_is_one_read_past_the_page_limit(self):
        # 168 hours of 5-minute rows (2016) is over the statistics page limit
        # (MAX_LIMIT) but within MAX_ROWS: one read, paged here.
        self.assertLess(STATISTICS.MAX_LIMIT, 2016)
        reply, _, _ = await self.call(entity_id=s547.TEMP, period="5minute", offset=2000,
                                      start_time="2026-11-01T00:00:00Z",
                                      end_time="2026-11-08T00:00:00Z")
        self.assertTrue(reply["success"], reply)
        [entity] = reply["data"]["entities"]
        self.assertEqual((entity["total_count"], entity["count"], entity["has_more"]),
                         (2016, 16, False))

    async def test_a_reply_the_read_cannot_trust_fails(self):
        from ha_mcp_engineering.statistics_read import service as stats_service
        real = stats_service.read

        def altered(change):
            async def read(*args, **kwargs):
                reply = await real(*args, **kwargs)
                change(reply)
                return reply
            return read

        for name, change in (
                ("continuation", lambda reply: reply.update(has_more=True)),
                ("another mode", lambda reply: reply.update(mode="inventory")),
                ("foreign series", lambda reply: reply["series"].append(
                    {**reply["series"][0], "statistic_id": s547.ENERGY})),
                ("repeated series", lambda reply: reply["series"].append(
                    dict(reply["series"][0])))):
            with self.subTest(name), patch.object(stats_service, "read", altered(change)):
                reply, _, _ = await self.call(entity_id=s547.TEMP, period="hour")
                self.assert_malformed(reply, "history")

    async def test_a_missing_id_is_partial_and_named(self):
        reply, _, _ = await self.call(entity_ids=[s547.TEMP, s547.MISSING], period="hour")
        self.assertTrue(reply["success"], reply)
        missing = reply["data"]["entities"][1]
        self.assertEqual((missing["entity_id"], missing["statistics"], missing["unit_of_measurement"]),
                         (s547.MISSING, [], None))
        self.assertEqual(reply["metadata"]["completeness"], "partial")
        self.assertIn(s547.MISSING, json.dumps(reply["metadata"]["partial_reasons"]))
        self.assertIn("Statistics are partial: see metadata.partial_reasons.", reply["warnings"])

    async def test_a_policy_other_than_native_is_refused_before_any_read(self):
        with patch.object(compatibility, "statistics_policy_allows_read", return_value=False):
            reply, rest, made = await self.call(entity_id=s547.TEMP, period="hour")
        self.assertIs(reply.get("success"), False, reply)
        self.assertEqual(reply["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual((self.recorder.calls, rest.await_count), ([], 0))
        made.assert_not_called()

    async def test_the_policy_is_checked_before_the_arguments(self):
        for kwargs in ({"entity_ids": [], "limit": 0},
                       {"entity_id": s547.TEMP, "entity_ids": [s547.TEMP]},
                       {"entity_ids": s547.TEMP},
                       {"entity_id": s547.TEMP, "period": "fortnight"}):
            with self.subTest(kwargs=kwargs), patch.object(
                    compatibility, "statistics_policy_allows_read", return_value=False):
                reply, _, _ = await self.call(**kwargs)
                self.assertEqual(reply["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)

    async def test_refusals_come_before_any_read(self):
        nine = [f"sensor.synthetic_{index}" for index in range(9)]
        for kwargs, field, reason in (
                # The 8-id cap.
                ({"entity_ids": nine}, "entity_ids",
                 {"reason": "count_out_of_range", "minimum": 1, "maximum": 8, "hint": "Pass at most 8 per call; split a longer list across calls."}),
                ({"entity_ids": ["not an id"]}, "entity_ids", "not_a_statistic_id"),
                ({"entity_id": s547.TEMP, "significant_changes_only": True},
                 "significant_changes_only", "history_source_only"),
                ({"entity_id": s547.TEMP, "order": "asc"}, "order", "history_source_only"),
                ({"entity_id": s547.TEMP, "minimal": False}, "minimal", "history_source_only"),
                ({"entity_id": s547.TEMP, "period": "fortnight"}, "period", "not_a_period"),
                ({"entity_id": s547.TEMP, "statistic_types": ["median"]},
                 "statistic_types", "unknown_key"),
                ({"entity_id": s547.TEMP, "statistic_types": []},
                 "statistic_types", {"reason": "count_out_of_range", "minimum": 1}),
                ({"entity_id": s547.TEMP, "fields": ["states"]}, "fields", "unknown_key"),
        ):
            with self.subTest(kwargs=kwargs):
                reply, rest, made = await self.call(**kwargs)
                self.assert_refused(reply, field, reason)
                self.assertEqual((self.recorder.calls, rest.await_count), ([], 0))
                made.assert_not_called()

    async def test_window_refusals_come_before_any_read(self):
        for kwargs in (
                # The 168-hour cap.
                {"start_time": "2026-11-01T00:00:00Z", "end_time": "2026-11-08T00:00:01Z"},
                # 8 ids of 5-minute rows over 168 hours plan more than MAX_ROWS.
                {"start_time": "2026-11-01T00:00:00Z", "end_time": "2026-11-08T00:00:00Z",
                 "period": "5minute"}):
            with self.subTest(kwargs=kwargs):
                reply, rest, made = await self.call(
                    entity_ids=[f"sensor.synthetic_{index}" for index in range(8)], **kwargs)
                self.assertIs(reply.get("success"), False, reply)
                self.assertEqual(reply["error_code"], ErrorCode.INVALID_REQUEST.value)
                self.assertEqual((self.recorder.calls, rest.await_count), ([], 0))
                made.assert_not_called()

    async def test_fields_apply_to_the_statistics_keys(self):
        reply, _, _ = await self.call(entity_id=s547.TEMP, period="hour",
                                      fields=["entities", "period_type"])
        self.assertEqual(set(reply["data"]), {"entities", "period_type"})

    async def test_the_route_requirements(self):
        base = static_tool_requirements("get_history", {"entity_id": TEMPERATURE})
        self.assertNotIn("core.basic_websocket_read", base)
        for arguments in ({"source": "statistics"}, {"source": "statistics", "entity_id": "x"}):
            self.assertEqual(static_tool_requirements("get_history", arguments),
                             (*base, "core.basic_websocket_read"))
        for arguments in ({"source": "history"}, {"source": ["statistics"]}, None):
            self.assertEqual(static_tool_requirements("get_history", arguments), base)


# ----- A3: render_template ----------------------------------------------------

class RenderTemplateTests(Case):

    async def test_the_rendered_text_is_returned_in_the_envelope_unparsed(self):
        for rendered in ("2", "[1, 2]", "  on\n", "{\"a\": 1}", ""):
            with self.subTest(rendered=rendered):
                listeners = {"all": False, "domains": [], "entities": ["sensor.synthetic"],
                             "time": False}
                ws = type("Ws", (), {"read_template_render": AsyncMock(
                    return_value={"result": rendered, "listeners": listeners})})()
                with patch.object(compatibility, "WEBSOCKET_CLIENT", new=ws):
                    reply, rest, _ = await served(lambda: compatibility.render_template("{{ x }}"),
                                                  rest_map={"/template": rendered})
                # HAMCP-646: the REST text stays unparsed; the listeners join it.
                self.assertEqual(reply["data"], {"success": True, "result": rendered,
                                                 "template": "{{ x }}", "listeners": listeners})
                self.assertEqual(rest.await_args_list[0].args[2], {"template": "{{ x }}"})
                self.assertIs(rest.await_args_list[0].kwargs["raw"], True)


# ----- A9: list_services ------------------------------------------------------

def services_core(count, *, domains=("light", "switch"), fields_size=0):
    """``count`` services spread over ``domains`` in Core's order."""
    per_domain = -(-count // len(domains))
    reply, made = [], 0
    for domain in domains:
        entries = {}
        for index in range(min(per_domain, count - made)):
            entries[f"service_{index}"] = {
                "name": f"Synthetic {domain} {index}", "description": f"Synthetic service {index}",
                "fields": {"value": {"description": "v" * fields_size}} if fields_size else {},
                "target": {"entity": [{"domain": [domain]}]},
            }
        made += len(entries)
        reply.append({"domain": domain, "services": entries})
    return reply


def service_ids(data):
    return [f"{item['domain']}.{name}" for item in data["domains"] for name in item["services"]]


class ListServicesTests(Case):

    async def call(self, core, **kwargs):
        return await served(lambda: compatibility.list_services(**kwargs),
                            rest_map={"/services": core})

    async def test_the_default_page_is_the_first_50(self):
        core = services_core(60)
        reply, _, _ = await self.call(core)
        data = reply["data"]
        self.assertEqual(service_ids(data), [f"light.service_{i}" for i in range(30)]
                         + [f"switch.service_{i}" for i in range(20)])
        self.assertEqual({key: data[key] for key in (
            "returned_service_count", "total_service_count", "maximum_service_count", "truncated",
            "limit", "offset", "has_more", "next_offset", "domain_filter", "query", "detail_level")},
            {"returned_service_count": 50, "total_service_count": 60, "maximum_service_count": 50,
             "truncated": True, "limit": 50, "offset": 0, "has_more": True, "next_offset": 50,
             "domain_filter": None, "query": None, "detail_level": "full"})
        # Full detail keeps Core's service entry as it is.
        self.assertEqual(data["domains"][0]["services"]["service_0"],
                         core[0]["services"]["service_0"])
        following, _, _ = await self.call(core, offset=50)
        self.assertEqual(service_ids(following["data"]),
                         [f"switch.service_{i}" for i in range(20, 30)])
        self.assertEqual((following["data"]["has_more"], following["data"]["next_offset"],
                          following["data"]["truncated"]), (False, None, False))

    async def test_the_maximum_limit_is_200(self):
        core = services_core(250)
        reply, _, _ = await self.call(core, limit=200)
        self.assertEqual(reply["data"]["returned_service_count"], 200)
        self.assertEqual(reply["data"]["next_offset"], 200)
        for limit in (0, 201, True, "50"):
            with self.subTest(limit=limit):
                refused, rest, _ = await self.call(core, limit=limit)
                self.assert_refused(refused, "limit", "out_of_range")
                self.assertEqual(rest.await_count, 0)

    async def test_a_reply_at_the_maximum_limit_fits_the_response_budget(self):
        # 200 services with modest field schemas fit whole.
        reply, _, _ = await self.call(services_core(200, fields_size=40), limit=200)
        self.assertEqual(reply["data"]["returned_service_count"], 200)
        self.assertNotIn("response_completeness", reply)
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))),
                             compatibility.SETTINGS.response_size_limit)
        # Larger schemas end the page early, whole services only, with a continuation.
        large, _, _ = await self.call(services_core(200, fields_size=600), limit=200)
        data = large["data"]
        self.assertNotIn("response_completeness", large)
        self.assertTrue(0 < data["returned_service_count"] < 200)
        self.assertEqual((data["has_more"], data["next_offset"], data["total_service_count"]),
                         (True, data["returned_service_count"], 200))
        self.assertLessEqual(len(json.dumps(data, separators=(",", ":"))),
                             compatibility.MAX_CHARS - compatibility.SERVICES_ENVELOPE_RESERVE)

    async def test_a_service_too_large_for_any_page_is_skipped_and_named(self):
        # Cursor r1 R1-02: the services after it stay reachable.
        self.limited(12_000)
        core = services_core(4)
        core[0]["services"]["service_0"]["fields"] = {"value": {"description": "v" * 20_000}}
        reply, _, _ = await self.call(core)
        data = reply["data"]
        self.assertEqual(service_ids(data), ["light.service_1", "switch.service_0", "switch.service_1"])
        self.assertEqual({key: data[key] for key in (
            "returned_service_count", "total_service_count", "has_more", "next_offset",
            "omitted_services")},
            {"returned_service_count": 3, "total_service_count": 4, "has_more": False,
             "next_offset": None, "omitted_services": ["light.service_0"]})
        # Named whatever fields asks for, and alone on its page it is still passed.
        named, _, _ = await self.call(core, limit=1, fields=["domains"])
        self.assertEqual(named["data"], {"domains": [], "omitted_services": ["light.service_0"]})
        alone, _, _ = await self.call(core, limit=1)
        self.assertEqual((alone["data"]["returned_service_count"], alone["data"]["has_more"],
                          alone["data"]["next_offset"]), (0, True, 1))

    async def test_a_skipped_service_past_the_trim_is_named_on_its_own_page(self):
        self.limited(20_000)
        core = services_core(200, fields_size=600)
        core[-1]["services"]["service_99"]["fields"] = {"value": {"description": "v" * 30_000}}
        reply, _, _ = await self.call(core, limit=200)
        data = reply["data"]
        self.assertTrue(data["has_more"], data)
        self.assertNotIn("omitted_services", data)
        last, _, _ = await self.call(core, limit=200, offset=199)
        self.assertEqual(last["data"]["omitted_services"], [f"{core[-1]['domain']}.service_99"])

    async def test_a_page_with_no_room_for_any_service_fails(self):
        self.limited(compatibility.SERVICES_ENVELOPE_RESERVE + 60)
        reply, _, _ = await self.call(services_core(4))
        self.assertIs(reply["success"], False, reply)
        self.assertEqual(reply["details"],
                         {"feature": "list_services", "reason": "page_exceeds_response_limit"})

    async def test_a_trimmed_page_continues_past_a_skipped_service(self):
        self.limited(20_000)
        core = services_core(200, fields_size=600)
        core[0]["services"]["service_0"]["fields"] = {"value": {"description": "v" * 30_000}}
        reply, _, _ = await self.call(core, limit=200)
        data = reply["data"]
        self.assertEqual(data["omitted_services"], ["light.service_0"])
        self.assertEqual(service_ids(data)[0], "light.service_1")
        self.assertEqual((data["has_more"], data["next_offset"]),
                         (True, 1 + data["returned_service_count"]))
        self.assertLessEqual(len(json.dumps(data, separators=(",", ":"))),
                             20_000 - compatibility.SERVICES_ENVELOPE_RESERVE)

    async def test_query_matches_the_id_name_or_description(self):
        core = services_core(4)
        core[1]["services"]["service_1"]["description"] = "Synthetic NEEDLE description"
        core[0]["services"]["service_0"]["name"] = "Needle name"
        reply, _, _ = await self.call(core, query="needle")
        self.assertEqual(service_ids(reply["data"]), ["light.service_0", "switch.service_1"])
        self.assertEqual(reply["data"]["total_service_count"], 2)
        by_id, _, _ = await self.call(core, query="SERVICE_1")
        self.assertEqual(service_ids(by_id["data"]), ["light.service_1", "switch.service_1"])

    async def test_domain_and_query_combine(self):
        reply, _, _ = await self.call(services_core(6), domain="switch", query="service_2")
        self.assertEqual(service_ids(reply["data"]), ["switch.service_2"])

    async def test_detail_level_and_projections(self):
        core = services_core(2)
        summary, _, _ = await self.call(core, detail_level="summary")
        self.assertEqual(summary["data"]["domains"][0]["services"]["service_0"],
                         {"name": "Synthetic light 0", "description": "Synthetic service 0"})
        self.assertEqual(summary["data"]["detail_level"], "summary")
        chosen, _, _ = await self.call(core, service_fields=["target"])
        self.assertEqual(chosen["data"]["domains"][0]["services"]["service_0"],
                         {"target": {"entity": [{"domain": ["light"]}]}})
        self.assertEqual(chosen["data"]["detail_level"], "custom")
        top, _, _ = await self.call(core, fields=["domains", "has_more"])
        self.assertEqual(set(top["data"]), {"domains", "has_more"})

    async def test_refusals_come_before_any_read(self):
        for kwargs, field, reason in (
                ({"domain": 3}, "domain", "invalid"),
                ({"query": ""}, "query", "invalid"),
                ({"query": "q" * 201}, "query", "invalid"),
                ({"detail_level": "brief"}, "detail_level", "not_a_detail_level"),
                ({"service_fields": ["translations"]}, "service_fields", "unknown_key"),
                ({"service_fields": []}, "service_fields", {"reason": "count_out_of_range", "minimum": 1}),
                ({"service_fields": ["name"], "detail_level": "full"},
                 "service_fields", "exclusive_with_detail_level"),
                ({"fields": ["services"]}, "fields", "unknown_key"),
                ({"fields": "domains"}, "fields", "not_a_list"),
                ({"offset": -1}, "offset", "out_of_range"),
                ({"offset": 1.5}, "offset", "out_of_range"),
        ):
            with self.subTest(kwargs=kwargs):
                reply, rest, _ = await self.call(services_core(2), **kwargs)
                self.assert_refused(reply, field, reason)
                self.assertEqual(rest.await_count, 0)

    async def test_a_malformed_core_reply_fails(self):
        for core in ({"light": {}}, [["light"]], [{"domain": "light", "services": ["turn_on"]}]):
            with self.subTest(core=core):
                reply, _, _ = await self.call(core)
                self.assert_malformed(reply, "services")


if __name__ == "__main__":
    unittest.main()
