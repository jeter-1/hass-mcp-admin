"""get_logbook name_only keeps the lines with no entity_id (HAMCP-751, C2a).

name_only=true is an opt-in windowed filter: a line is kept when its
entity_id is not a string (absent, null or another type). With name, the
line's own name must also contain the needle (casefold substring, like the
HAMCP-577 line-name match). It never reads /states and never sends Core's
entity parameter. It cannot be combined with entity_id or entity_ids; a
non-bool is refused before any read. name_only alone selects the windowed
mode (hours back from now); name_only=false alone keeps the legacy list mode.
Matched lines still go through the same sanitizer and projection.
"""
from datetime import timedelta
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import ValidationError

from tests.test_logbook_bounds import (
    NOW, Clock, StatesClient, at, compatibility, logbook, state,
)
from tests.test_hamcp751_logbook_continuation import Core, SplitCase, spread
from ha_mcp_engineering.errors import ErrorCode, InvalidRequestError
from ha_mcp_engineering.tools import registered_tools

NEEDLE = " Synthetic Gizmo "
SECRET = "synthetic-known-secret-751n"


def line(index, **fields):
    return {"when": at(minutes=100 - index), "message": f"line {index:03}", **fields}


# Every row shape: (fields, kept by name_only, kept by name_only with NEEDLE).
SHAPES = (
    ({"name": "Synthetic gizmo motion"}, True, True),
    ({"name": "synthetic GIZMO"}, True, True),
    ({"name": "Unrelated"}, True, False),
    ({}, True, False),
    ({"name": None}, True, False),
    ({"name": ["synthetic gizmo"]}, True, False),
    ({"name": 7}, True, False),
    ({"name": "Synthetic gizmo motion", "entity_id": None}, True, True),
    ({"name": "Synthetic gizmo motion", "entity_id": 7}, True, True),
    ({"name": "Synthetic gizmo motion", "entity_id": ["light.synthetic_gizmo"]}, True, True),
    ({"name": "Synthetic gizmo motion", "entity_id": {"id": "light.synthetic_gizmo"}}, True, True),
    ({"name": "Synthetic gizmo lamp", "entity_id": "light.synthetic_gizmo"}, False, False),
    ({"entity_id": "light.synthetic_other"}, False, False),
    ({"name": "Synthetic gizmo", "entity_id": ""}, False, False),  # a string, even empty
    ({"name": "synthetic", "entity_id": None}, True, False),       # partial needle only
)


def rows():
    return [line(index, **fields) for index, (fields, _, _) in enumerate(SHAPES)]


def kept(records, column):
    return [record for record, shape in zip(records, SHAPES) if shape[column]]


class NameOnlyCase(unittest.IsolatedAsyncioTestCase):
    async def read(self, client, response_limit=60000, **kwargs):
        reader = logbook.LogbookReader()
        arguments = {"hours": None, "entity_id": "", "response_limit": response_limit, **kwargs}
        with patch.object(logbook, "datetime", Clock):
            raw = await reader.read(client, **arguments)
        self.assertFalse(reader._active)
        return raw

    async def refuse(self, **kwargs):
        client, reader = StatesClient([state("light.synthetic")], rows()), logbook.LogbookReader()
        arguments = {"hours": None, "entity_id": "", "response_limit": 60000, **kwargs}
        with patch.object(logbook, "datetime", Clock), \
                self.assertRaises(InvalidRequestError) as caught:
            await reader.read(client, **arguments)
        self.assertEqual(client.calls, [])
        self.assertFalse(reader._active)
        return caught.exception


class NameOnlySelectionTests(NameOnlyCase):
    async def test_every_line_shape_against_the_oracle(self):
        records = rows()
        for kwargs, column in (({}, 1), ({"name": NEEDLE}, 2)):
            with self.subTest(kwargs=kwargs):
                result = json.loads(await self.read(StatesClient([], records), name_only=True,
                                                    start_time=at(hours=3), **kwargs))
                self.assertEqual(result["entries"], kept(records, column))
                self.assertEqual(result["returned"], len(kept(records, column)))
                self.assertFalse(result["truncated"])

    async def test_no_states_read_and_no_entity_parameter(self):
        for kwargs in ({}, {"name": NEEDLE}):
            client = StatesClient([state("light.synthetic_gizmo", friendly_name="Synthetic Gizmo")],
                                  rows())
            await self.read(client, name_only=True, start_time=at(hours=3), **kwargs)
            with self.subTest(kwargs=kwargs):
                self.assertEqual(len(client.calls), 1)
                method, path, raw, logbook_read = client.calls[0]
                self.assertEqual((method, raw, logbook_read), ("GET", True, True))
                split = urlsplit(str(path))
                self.assertTrue(unquote(split.path).startswith("/logbook/"))
                self.assertNotIn("entity", parse_qs(split.query))

    async def test_filter_echo_and_notes(self):
        result = json.loads(await self.read(StatesClient([], rows()), name_only=True,
                                            start_time=at(hours=3)))
        self.assertEqual(result["filter"], {"kind": "name_only", "entity_ids": [], "name": None,
                                            "match_basis": logbook.NAME_ONLY_BASIS,
                                            "matched_count": None})
        self.assertEqual(result["completeness_notes"], [*logbook.BASE_NOTES, *logbook.NAME_ONLY_NOTES])
        result = json.loads(await self.read(StatesClient([], rows()), name_only=True, name=NEEDLE,
                                            start_time=at(hours=3)))
        self.assertEqual(result["filter"], {"kind": "name_only", "entity_ids": [], "name": NEEDLE,
                                            "match_basis": logbook.NAME_ONLY_NAME_BASIS,
                                            "matched_count": None})
        self.assertEqual(logbook.NAME_ONLY_BASIS, "line_has_no_entity_id")
        self.assertEqual(logbook.NAME_ONLY_NAME_BASIS,
                         "line_has_no_entity_id_and_casefold_substring_of_line_name")
        self.assertEqual(logbook.NAME_ONLY_NOTES, ("name_only_lines_have_no_entity_id",
                                                   "name_filter_bounds_apply_to_whole_window"))

    async def test_name_only_alone_is_windowed_hours_back_from_now(self):
        result = json.loads(await self.read(StatesClient([], rows()), hours=3, name_only=True))
        self.assertEqual(result["effective_interval"]["start"], (NOW - timedelta(hours=3)).isoformat())
        self.assertEqual(result["effective_interval"]["end"], NOW.isoformat())
        self.assertEqual(result["filter"]["kind"], "name_only")

    async def test_name_only_false_alone_stays_legacy(self):
        records = rows()
        client = StatesClient([], records)
        result = json.loads(await self.read(client, hours=3, name_only=False))
        self.assertIsInstance(result, list)
        self.assertEqual(len(result), len(records))

    async def test_other_modes_ignore_the_flag_when_false(self):
        records = rows()
        result = json.loads(await self.read(StatesClient([], records), start_time=at(hours=3),
                                            name_only=False))
        self.assertEqual(result["entries"], records)
        self.assertEqual(result["filter"]["kind"], "none")


class NameOnlyRefusalTests(NameOnlyCase):
    async def test_combined_with_an_entity_filter_is_refused(self):
        for kwargs in ({"entity_id": "light.synthetic"}, {"entity_ids": ["light.synthetic"]},
                       {"entity_ids": []}, {"entity_id": "light.synthetic", "start_time": at(hours=1)}):
            with self.subTest(kwargs=kwargs):
                error = await self.refuse(name_only=True, **kwargs)
                self.assertEqual(error.code, ErrorCode.INVALID_REQUEST)

    async def test_a_non_bool_is_refused(self):
        for value in (1, 0, "true", "false", None, [], {}, 1.0):
            with self.subTest(value=value):
                await self.refuse(name_only=value, start_time=at(hours=1))
        for value in (1, "true"):
            with self.subTest(legacy=value):
                await self.refuse(name_only=value, hours=3)

    async def test_a_bad_name_is_refused(self):
        for name in ("", "   ", "x" * 101, 7, ["gizmo"]):
            with self.subTest(name=name):
                await self.refuse(name_only=True, name=name, start_time=at(hours=1))

    async def test_window_refusals_still_apply(self):
        for kwargs in ({"start_time": NOW.isoformat()}, {"start_time": at(hours=200)},
                       {"hours": 169}, {"hours": 0}):
            with self.subTest(kwargs=kwargs):
                await self.refuse(name_only=True, **kwargs)


class NameOnlySafetyTests(NameOnlyCase):
    async def test_secrets_in_rows_and_the_echoed_name_are_redacted(self):
        records = [line(0, name=f"{SECRET} gizmo", message=f"saw {SECRET}"),
                   line(1, name="plain gizmo", context_user_id=SECRET)]
        raw = await self.read(StatesClient([], records), name_only=True, name=f"{SECRET} gizmo",
                              start_time=at(hours=3), secrets=(SECRET,))
        result = json.loads(raw)
        self.assertEqual(result["returned"], 1)
        self.assertNotIn(SECRET, raw)
        raw = await self.read(StatesClient([], records), name_only=True, start_time=at(hours=3),
                              secrets=(SECRET,))
        self.assertEqual(json.loads(raw)["returned"], 2)
        self.assertNotIn(SECRET, raw)

    async def test_the_record_cap_applies_before_the_name_only_filter(self):
        # Filler rows carry an entity, so the filter would leave one; the whole
        # body is still bounded first (the HAMCP-577 rule).
        filler = {"when": at(minutes=30), "entity_id": "light.synthetic"}
        records = [filler] * logbook.MAX_RECORDS + [line(0, name="gizmo")]
        client = StatesClient([], records)
        from ha_mcp_engineering.errors import GovernanceError
        with self.assertRaises(GovernanceError) as caught:
            await self.read(client, name_only=True, start_time=at(hours=3))
        self.assertEqual(caught.exception.code, ErrorCode.LOGBOOK_RESPONSE_LIMIT_EXCEEDED)


class NameOnlySplitTests(SplitCase):
    async def test_name_only_walks_a_split_window_and_keeps_every_name_only_line(self):
        base = spread(60)
        rows_ = [dict(r, entity_id="light.synthetic") if i % 3 else dict(r, name="gizmo")
                 for i, r in enumerate(base)]
        seen, gets, arguments = [], [], {"name_only": True}
        for _ in range(40):
            client = Core(rows_, cap=10)
            result = await self.read(client, **arguments)
            gets.append(len(client.calls))
            self.assertEqual(result["filter"]["kind"], "name_only")
            seen.extend(entry["message"] for entry in result["entries"])
            for _, _, entity in client.windows:
                self.assertIsNone(entity)
            if result["continuation"] is None:
                break
            arguments = {"name_only": True, "start_time": result["continuation"]["start_time"],
                         "end_time": result["continuation"]["end_time"]}
        else:
            self.fail("continuations did not converge")
        self.assertGreater(max(gets), 1)
        self.assertEqual(seen, [r["message"] for i, r in enumerate(base) if i % 3 == 0])


class RegisteredNameOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def call(self, client, **kwargs):
        with patch.object(compatibility, "REST_CLIENT", client), \
                patch.object(compatibility, "LOGBOOK", logbook.LogbookReader()):
            return json.loads(await compatibility.get_logbook(**kwargs))

    async def test_the_tool_passes_name_only_through(self):
        records = rows()
        client = StatesClient([], records)
        result = await self.call(client, hours=3, name_only=True)
        self.assertTrue(result["success"])
        self.assertEqual(result["data"]["filter"]["kind"], "name_only")
        self.assertEqual(result["data"]["entries"], kept(records, 1))
        self.assertEqual(len(client.calls), 1)

    async def test_the_tool_refuses_a_combination(self):
        client = StatesClient([], rows())
        result = await self.call(client, name_only=True, entity_id="light.synthetic")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], ErrorCode.INVALID_REQUEST.value)
        self.assertEqual(client.calls, [])

    def test_the_tool_schema_is_a_strict_optional_bool(self):
        tool = registered_tools(compatibility.mcp)["get_logbook"]
        self.assertEqual(tool.parameters["properties"]["name_only"],
                         {"default": False, "title": "Name Only", "type": "boolean"})
        self.assertNotIn("name_only", tool.parameters.get("required", []))
        model = tool.fn_metadata.arg_model
        self.assertIs(model.model_validate({"name_only": True}).name_only, True)
        self.assertIs(model.model_validate({}).name_only, False)
        for value in ("true", 1, 0, None):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    model.model_validate({"name_only": value})

    def test_the_description_states_name_only_and_the_split(self):
        doc = " ".join(compatibility.get_logbook.__doc__.split())
        for part in ("name_only=true keeps only lines with no entity_id",
                     "cannot be combined with entity_id or entity_ids",
                     "smaller sub-windows", "window_split"):
            self.assertIn(part, doc)


if __name__ == "__main__":
    unittest.main()
