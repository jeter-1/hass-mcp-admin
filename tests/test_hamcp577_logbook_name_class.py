"""get_logbook's name filter keeps a line whose own name matches (HAMCP-577).

Before HAMCP-577 a name filter resolved current entities and sent them as
Core's ``entity`` parameter, so a logbook line with no entity (or whose entity
no longer matches) was dropped with nothing said, and zero current matches
refused. Now (Josh, Q18 a) the name mode reads the window without ``entity``
and keeps a line when its ``entity_id`` is a resolved current match OR its own
``name`` contains the needle (case-insensitive). Zero current matches read the
window and match by line name. A completeness note says the size caps apply to
the whole window before the filter.

The class check: every line shape (no entity, matched entity, unmatched entity,
non-string or missing name) against every match source, compared with an
oracle. Offline and synthetic.
"""
from datetime import timedelta
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from tests.test_logbook_bounds import (
    NOW, Clock, StatesClient, at, compatibility, logbook, state,
)
from ha_mcp_engineering.errors import ErrorCode, GovernanceError, InvalidRequestError

NEEDLE = " Synthetic Gizmo "
STATES = [state("light.synthetic_gizmo_lamp", friendly_name="Synthetic Gizmo lamp"),
          state("switch.synthetic_fan", friendly_name="SYNTHETIC GIZMO fan"),
          state("light.synthetic_other", friendly_name="Other")]
MATCHED = {"light.synthetic_gizmo_lamp", "switch.synthetic_fan"}


def line(index, **fields):
    return {"when": at(minutes=100 - index), "message": f"line {index:03}", **fields}


# Every row shape: (fields, kept by the name filter).
SHAPES = (
    ({"name": "Synthetic gizmo motion"}, True),                         # no entity, name matches
    ({"name": "synthetic GIZMO"}, True),                                # exact needle, other case
    ({"name": "Unrelated"}, False),                                      # no entity, no match
    ({"name": "Synthetic Gizmo Lamp", "entity_id": "light.synthetic_gizmo_lamp"}, True),
    ({"name": "Fan", "entity_id": "switch.synthetic_fan"}, True),       # entity match only
    ({"name": "Old synthetic gizmo name", "entity_id": "light.synthetic_other"}, True),  # line name only
    ({"name": "Other", "entity_id": "light.synthetic_other"}, False),
    ({"entity_id": "light.synthetic_other"}, False),                     # no name, unmatched entity
    ({"entity_id": "switch.synthetic_fan"}, True),                      # no name, matched entity
    ({}, False),                                                        # neither
    ({"name": None}, False),
    ({"name": ["synthetic gizmo"]}, False),
    ({"name": 7, "entity_id": "light.synthetic_gizmo_lamp"}, True),
    ({"name": "synthetic gizmo", "entity_id": 7}, True),
    ({"name": "synthetic", "entity_id": None}, False),                  # partial needle only
    # A non-string entity_id is not an entity match, even holding a matched id;
    # the line name still counts (Cursor r1 HAMCP577-R1-02).
    ({"name": "Synthetic gizmo motion", "entity_id": ["light.synthetic_gizmo_lamp"]}, True),
    ({"name": "Other", "entity_id": ["switch.synthetic_fan"]}, False),
    ({"name": "Other", "entity_id": {"id": "switch.synthetic_fan"}}, False),
)


def rows():
    return [line(i, **fields) for i, (fields, _) in enumerate(SHAPES)]


def entity_match(fields):
    return type(fields.get("entity_id")) is str and fields["entity_id"] in MATCHED


def kept(records):
    return [r for r, (_, keep) in zip(records, SHAPES) if keep]


class NameFilterCase(unittest.IsolatedAsyncioTestCase):
    async def read(self, client, response_limit=60000, **kwargs):
        reader = logbook.LogbookReader()
        arguments = {"hours": None, "entity_id": "", "response_limit": response_limit, **kwargs}
        with patch.object(logbook, "datetime", Clock):
            raw = await reader.read(client, **arguments)
        self.assertFalse(reader._active)
        return raw

    def logbook_query(self, client):
        logbook_calls = [call for call in client.calls if call[3]]
        self.assertEqual(len(logbook_calls), 1)
        split = urlsplit(logbook_calls[0][1])
        return unquote(split.path), parse_qs(split.query)


class NameFilterClassTests(NameFilterCase):
    async def test_every_line_shape_against_the_oracle(self):
        records = rows()
        for states, matched in ((STATES, sorted(MATCHED)), ([state("light.synthetic_other")], [])):
            client = StatesClient(states, records)
            result = json.loads(await self.read(client, name=NEEDLE))
            with self.subTest(matched=matched):
                expected = [r for r, (fields, keep) in zip(records, SHAPES)
                            if keep and (matched or not entity_match(fields)
                                         or "gizmo" in str(fields.get("name", "")).casefold())]
                self.assertEqual(result["entries"], expected)
                self.assertEqual((result["returned"], result["omitted"], result["truncated"]),
                                 (len(expected), 0, False))
                self.assertEqual(result["filter"], {
                    "kind": "name", "entity_ids": matched, "name": NEEDLE,
                    "match_basis": logbook.NAME_MATCH_BASIS, "matched_count": len(matched)})

    async def test_zero_current_matches_reads_and_matches_line_names(self):
        for states in ([], [state("light.synthetic_other")]):
            client = StatesClient(states, rows())
            result = json.loads(await self.read(client, name=NEEDLE))
            with self.subTest(states=states):
                self.assertEqual(len(client.calls), 2)
                self.assertFalse(client.calls[0][3])
                _, query = self.logbook_query(client)
                self.assertNotIn("entity", query)
                self.assertEqual([r["message"] for r in result["entries"]],
                                 [r["message"] for r in rows()
                                  if "synthetic gizmo" in str(r.get("name", "")).casefold()
                                  and isinstance(r.get("name"), str)])
                self.assertEqual(result["filter"]["matched_count"], 0)
                self.assertEqual(result["filter"]["entity_ids"], [])

    async def test_zero_lines_match_is_an_empty_complete_result(self):
        client = StatesClient([], [line(0, name="Unrelated"), line(1, entity_id="light.synthetic_other")])
        result = json.loads(await self.read(client, name=NEEDLE))
        self.assertEqual((result["entries"], result["truncated"], result["returned"], result["omitted"]),
                         ([], False, 0, 0))

    async def test_name_mode_never_sends_the_entity_parameter(self):
        for states in (STATES, [state(f"light.synthetic_gizmo_{i}") for i in range(10)], []):
            client = StatesClient(states, rows())
            await self.read(client, name=NEEDLE, start_time=at(hours=3))
            with self.subTest(count=len(states)):
                path, query = self.logbook_query(client)
                self.assertEqual(path, "/logbook/" + at(hours=3))
                self.assertEqual(query, {"end_time": [NOW.isoformat()]})

    async def test_casefold_and_strip_apply_to_line_names(self):
        records = [line(0, name="STRASSE widget"), line(1, name="straße widget"), line(2, name="Strase widget")]
        client = StatesClient([], records)
        result = json.loads(await self.read(client, name="  Straße "))
        self.assertEqual(result["entries"], records[:2])

    async def test_name_notes_and_basis(self):
        result = json.loads(await self.read(StatesClient(STATES, rows()), name=NEEDLE))
        self.assertEqual(result["completeness_notes"], [
            *logbook.BASE_NOTES, "name_resolved_from_current_states",
            "name_matches_line_names", "name_filter_bounds_apply_to_whole_window"])
        self.assertEqual(logbook.NAME_MATCH_BASIS,
                         "casefold_substring_of_current_entity_id_or_friendly_name_or_line_name")
        for kwargs in ({"entity_ids": ["light.synthetic_other"]}, {"start_time": at(hours=2)},
                       {"entity_id": "light.synthetic_other", "end_time": at(hours=1)}):
            result = json.loads(await self.read(StatesClient(STATES, rows()), **kwargs))
            with self.subTest(kwargs=kwargs):
                self.assertEqual(result["completeness_notes"], list(logbook.BASE_NOTES))
                self.assertIsNone(result["filter"]["match_basis"])


class OtherModesUnchangedTests(NameFilterCase):
    async def test_entity_modes_send_entity_and_pass_rows_through(self):
        # Core filters by entity; the reader adds no row filter outside name mode.
        records = rows()
        for kwargs, entity in (({"entity_ids": ["light.synthetic_other", "switch.synthetic_fan"]},
                                "light.synthetic_other,switch.synthetic_fan"),
                               ({"entity_id": "light.synthetic_other", "start_time": at(hours=2)},
                                "light.synthetic_other")):
            client = StatesClient(STATES, records)
            result = json.loads(await self.read(client, **kwargs))
            with self.subTest(kwargs=kwargs):
                _, query = self.logbook_query(client)
                self.assertEqual(query["entity"], [entity])
                self.assertEqual(result["entries"], records)
                self.assertEqual(len(client.calls), 1)

    async def test_unfiltered_window_passes_rows_through(self):
        records = rows()
        client = StatesClient(STATES, records)
        result = json.loads(await self.read(client, start_time=at(hours=2)))
        self.assertNotIn("entity", self.logbook_query(client)[1])
        self.assertEqual(result["entries"], records)

    async def test_too_many_and_over_bound_matches_still_refuse_before_logbook(self):
        cases = (([state(f"light.synthetic_gizmo_{i:02}") for i in range(11)], "name_matched_too_many", 11),
                 ([state("sensor.synthetic_gizmo_" + c + "x"*200) for c in "abc"],
                  "name_matches_exceed_filter_bound", 3))
        for states, reason, count in cases:
            client, reader = StatesClient(states, rows()), logbook.LogbookReader()
            with self.subTest(reason=reason), patch.object(logbook, "datetime", Clock), \
                    self.assertRaises(InvalidRequestError) as error:
                await reader.read(client, hours=None, entity_id="", response_limit=60000, name="synthetic_gizmo")
            self.assertEqual(len(client.calls), 1)
            self.assertFalse(reader._active)
            self.assertEqual((error.exception.details["reason"], error.exception.details["match_count"]),
                             (reason, count))


class NameFilterProjectionTests(NameFilterCase):
    async def test_truncation_counts_and_continuation_cover_kept_rows_only(self):
        # Unkept rows are large and earliest; they must not consume the budget,
        # count as omitted, or set the continuation start.
        start = NOW - timedelta(hours=6)
        records = []
        for i in range(400):
            when = (start + timedelta(seconds=30 + 60*i)).isoformat()
            if i % 2:
                records.append({"when": when, "name": "Synthetic gizmo motion", "message": f"{i:04}" + "x"*1024})
            else:
                records.append({"when": when, "name": "Unrelated", "message": f"{i:04}" + "y"*4096})
        client = StatesClient([], records)
        result = json.loads(await self.read(client, name=NEEDLE, start_time=start.isoformat()))
        keep = [r for r in records if r["name"] != "Unrelated"]
        self.assertTrue(result["truncated"])
        self.assertEqual(result["entries"], keep[:result["returned"]])
        self.assertEqual(result["returned"] + result["omitted"], len(keep))
        first_omitted = keep[result["returned"]]["when"]
        self.assertEqual(result["continuation"]["start_time"],
                         (logbook.record_when({"when": first_omitted}) - timedelta(microseconds=1)).isoformat())

    async def test_continuation_recovers_every_kept_row(self):
        start = NOW - timedelta(hours=6)
        records = [{"when": (start + timedelta(seconds=60*i + 30)).isoformat(),
                    "name": "Synthetic gizmo motion" if i % 3 else "Unrelated",
                    "message": f"{i:04}" + "x"*2048} for i in range(300)]

        class Core(StatesClient):
            async def request(self, method, path, body=None, raw=False, expected_statuses=frozenset(),
                              *, logbook_read=False):
                self.calls.append((method, path, raw, logbook_read))
                if not logbook_read:
                    return []
                split = urlsplit(path)
                low = logbook.record_when({"when": unquote(split.path).removeprefix("/logbook/")})
                high = logbook.record_when({"when": parse_qs(split.query)["end_time"][0]})
                return json.dumps([r for r in records if low < logbook.record_when(r) < high])

        seen, kwargs, reads = [], {"start_time": start.isoformat(), "name": NEEDLE}, 0
        while True:
            result = json.loads(await self.read(Core(), **kwargs))
            reads += 1
            seen.extend(entry["message"][:4] for entry in result["entries"])
            if not result["truncated"]:
                break
            kwargs = {"start_time": result["continuation"]["start_time"],
                      "end_time": result["continuation"]["end_time"], "name": NEEDLE}
            self.assertLess(reads, 50)
        self.assertGreater(reads, 1)
        self.assertEqual(sorted(set(seen)), [f"{i:04}" for i in range(300) if i % 3])

    async def test_matched_line_name_with_a_secret_is_redacted(self):
        client = StatesClient([], [line(0, name="synthetic-password gizmo")])
        raw = await self.read(client, name="password gizmo", secrets=("synthetic-password",))
        result = json.loads(raw)
        self.assertEqual(result["returned"], 1)
        self.assertNotIn("synthetic-password", raw)

    async def test_record_cap_applies_to_the_whole_window_before_the_filter(self):
        # Cursor r1 HAMCP577-R1-01: one matching row in a window over the cap
        # still refuses; filtering first would return it as a complete result.
        # Filler rows carry one field so the window stays under the 50,000-item cap.
        match = line(0, name="Synthetic gizmo motion")
        for total, refused in ((10001, True), (10000, False)):
            records = [{"when": at(minutes=30)}] * (total - 1) + [match]
            client = StatesClient([], records)
            with self.subTest(total=total):
                if refused:
                    with self.assertRaises(GovernanceError) as caught:
                        await self.read(client, name=NEEDLE)
                    self.assertEqual(caught.exception.code, ErrorCode.LOGBOOK_RESPONSE_LIMIT_EXCEEDED)
                    self.assertEqual((caught.exception.details["reason"], caught.exception.details["limit"]),
                                     ("record_count", logbook.MAX_RECORDS))
                    self.assertEqual(logbook.MAX_RECORDS, 10000)
                else:
                    result = json.loads(await self.read(client, name=NEEDLE))
                    self.assertEqual((result["entries"], result["returned"], result["omitted"],
                                      result["truncated"]), ([match], 1, 0, False))

    def test_project_window_without_a_row_filter_is_unchanged(self):
        from tests.test_logbook_bounds import window_context
        records = rows()
        result = json.loads(logbook.project_window(json.dumps(records), window_context(), 60000, ()))
        self.assertEqual(result["entries"], records)


class RegisteredNameTests(unittest.IsolatedAsyncioTestCase):
    async def call(self, client, **kwargs):
        with patch.object(compatibility, "REST_CLIENT", client), \
                patch.object(compatibility, "LOGBOOK", logbook.LogbookReader()):
            return json.loads(await compatibility.get_logbook(**kwargs))

    async def test_registered_zero_match_succeeds_with_line_name_rows(self):
        client = StatesClient([state("light.synthetic_other")], [line(0, name="Synthetic gizmo motion"),
                                                                line(1, name="Unrelated")])
        result = await self.call(client, name="synthetic gizmo")
        self.assertTrue(result["success"])
        self.assertEqual([e["name"] for e in result["data"]["entries"]], ["Synthetic gizmo motion"])
        self.assertEqual(result["data"]["filter"]["matched_count"], 0)
        self.assertEqual(len(client.calls), 2)

    async def test_registered_too_many_is_still_invalid_request(self):
        client = StatesClient([state(f"light.synthetic_gizmo_{i:02}") for i in range(11)])
        result = await self.call(client, name="synthetic_gizmo")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], ErrorCode.INVALID_REQUEST.value)
        self.assertEqual(len(client.calls), 1)

    def test_description_states_the_line_name_match(self):
        doc = " ".join(compatibility.get_logbook.__doc__.split())
        for part in ("whose own name contains it", "rows with no entity match too",
                     "more than 10 entity matches is refused", "before the name filter"):
            self.assertIn(part, doc)
        self.assertNotIn("0 or more than 10 matches is refused", doc)


if __name__ == "__main__":
    unittest.main()
