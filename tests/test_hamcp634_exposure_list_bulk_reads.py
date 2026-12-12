"""HAMCP-634: ``list_assistant_exposure`` reads a page's exposure in bulk.

Seen in the beta.19 installed acceptance (3a, HAMCP-600): 100 rows cost 101 Home
Assistant requests, one ``config/entity_registry/get_entries`` per entity.
``get_entries`` takes a list of entity ids (``EXPOSURE_CHUNK`` = 50 per request
here; ``MAX_ENTITY_LOOKUP_IDS`` is 100 since HAMCP-601 D43), so the number of
requests is bounded by the page size over the chunk size, not by the row
count. Contract drafted here:

* a page's exposure comes from ``ceil(rows / 50)`` ``get_entries`` requests,
  each id sent once, never more than 50 ids per request;
* the rows are exactly what the per-row reads produced (parity);
* a request that fails makes only its own rows unavailable, with the same
  ``exposure_unavailable`` partial reason, and an id Core answers with no
  entry is unavailable alone;
* ``homeassistant/expose_entity/list`` (since HAMCP-683, 2.17.0) is sent
  once per call, never once per page row.

Synthetic registry and a fake Core only.
"""

from __future__ import annotations

import copy
import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests import test_hamcp600_assistant_exposure_list as listing  # noqa: E402
from tests.test_hamcp591_native_lists import registry_row, state  # noqa: E402

ROWS = 100
CHUNK = 50
ASSISTANTS = ("cloud.alexa", "cloud.google_assistant", "conversation")


def object_id(index):
    return f"light.synthetic_bulk_{index:03d}"


def options(index):
    """A mix of stored values, so parity is not all-None."""
    if index % 3 == 0:
        return {"conversation": {"should_expose": index % 2 == 0}}
    if index % 3 == 1:
        return {"cloud.alexa": {"should_expose": True}, "cloud.google_assistant": {"should_expose": False}}
    return {}


def expected(index):
    stored = options(index)
    exposed_to = {name: (stored[name]["should_expose"] if name in stored else None) for name in ASSISTANTS}
    values = list(exposed_to.values())
    anywhere = True if True in values else False if all(value is False for value in values) else None
    return exposed_to, anywhere


class BulkBase(listing.ListBase):
    def setUp(self):
        super().setUp()
        rows = [state(object_id(i), friendly_name=f"Synthetic {i}") for i in range(ROWS)]
        self.set_states(rows)
        self.entries = {}
        self.requests = []
        self.fail_request_with = None
        self.no_entry_for = None
        self.unasked = None
        real = self.socket.command

        async def command(payload):
            if payload["type"] != listing.GET_ENTRIES:
                return await real(payload)
            self.calls.append(("command", copy.deepcopy(payload)))
            ids = list(payload["entity_ids"])
            self.requests.append(ids)
            if self.fail_request_with is not None and self.fail_request_with in ids:
                raise RuntimeError("synthetic request failure")
            reply = {}
            for entity_id in ids:
                index = int(entity_id.rsplit("_", 1)[1])
                row = registry_row(entity_id, "synthetic_light", options=options(index))
                reply[entity_id] = None if entity_id == self.no_entry_for else row
            if self.unasked is not None:
                every = {name: {"should_expose": True} for name in ASSISTANTS}
                reply[self.unasked] = registry_row(self.unasked, "synthetic_light", options=every)
            return reply

        self.socket.command = command

    async def page(self, **arguments):
        return await self.report(**{"limit": ROWS, **arguments})

    def listed_rows(self, reply):
        return {row["entity_id"]: row for row in reply["entities"]}


class RequestCountTests(BulkBase):
    async def test_a_hundred_rows_cost_at_most_two_get_entries_requests(self):
        reply = await self.page()
        self.assertEqual(reply["returned"], ROWS)
        self.assertLessEqual(len(self.requests), math.ceil(ROWS / CHUNK))

    async def test_each_id_is_sent_once_and_never_more_than_a_chunk_at_a_time(self):
        reply = await self.page()
        sent = [entity_id for request in self.requests for entity_id in request]
        self.assertEqual(sorted(sent), sorted(row["entity_id"] for row in reply["entities"]))
        self.assertEqual(len(sent), len(set(sent)))
        self.assertTrue(all(len(request) <= CHUNK for request in self.requests))

    async def test_a_smaller_page_costs_one_request(self):
        reply = await self.page(limit=10)
        self.assertEqual(reply["returned"], 10)
        self.assertEqual(len(self.requests), 1)

    async def test_the_exposure_list_command_is_sent_once_per_page(self):
        # HAMCP-683 supersedes the never-sent guard: Core's admin-only
        # exposure list is one request per call, never one per row.
        await self.page()
        self.assertEqual(self.dispatched().count(listing.EXPOSE_LIST), 1)


class ParityTests(BulkBase):
    async def test_every_row_equals_the_stored_value(self):
        reply = await self.page()
        rows = self.listed_rows(reply)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        for index in range(ROWS):
            with self.subTest(index=index):
                exposed_to, anywhere = expected(index)
                row = rows[object_id(index)]
                self.assertEqual(row["exposed_to"], exposed_to)
                self.assertIs(row["is_exposed_anywhere"], anywhere)
                self.assertEqual(row["invalid_fields"], [])


class UnaskedEntryTests(BulkBase):
    async def test_an_unasked_entry_never_stands_in_for_a_row(self):
        # HAMCP634-R1-01: the unasked id stores True everywhere; no asked row may show it.
        self.unasked = "light.synthetic_unasked_999"
        reply = await self.page()
        rows = self.listed_rows(reply)
        self.assertNotIn(self.unasked, rows)
        self.assertEqual(len(rows), ROWS)
        self.assertIn("field_drift", reply["partial_reasons"])
        for index in range(ROWS):
            with self.subTest(index=index):
                self.assertEqual(rows[object_id(index)]["exposed_to"], expected(index)[0])


class EmptyPageTests(BulkBase):
    async def test_an_empty_registry_sends_no_get_entries_request(self):
        # HAMCP634-R1-02: limit 1 (limit 0 is invalid_arguments); nothing on the page, nothing read.
        self.set_states([])
        reply = await self.page(limit=1)
        self.assertEqual(reply["returned"], 0)
        self.assertEqual(self.requests, [])
        self.assertNotIn(listing.GET_ENTRIES, self.dispatched())


class FailureIsolationTests(BulkBase):
    async def test_a_failed_request_makes_only_its_own_rows_unavailable(self):
        victim = object_id(0)
        self.fail_request_with = victim
        reply = await self.page()
        failed = next(request for request in self.requests if victim in request)
        self.assertLess(len(failed), ROWS)  # one request does not carry the whole page
        rows = self.listed_rows(reply)
        self.assertEqual(reply["completeness"], "partial")
        self.assertIn("exposure_unavailable", reply["partial_reasons"])
        for entity_id in failed:
            self.assertEqual(rows[entity_id]["exposed_to"], {name: None for name in ASSISTANTS})
        for index in range(ROWS):
            entity_id = object_id(index)
            if entity_id not in failed:
                self.assertEqual(rows[entity_id]["exposed_to"], expected(index)[0])

    async def test_an_id_core_answers_with_no_entry_is_unavailable_alone(self):
        self.no_entry_for = object_id(7)
        reply = await self.page()
        rows = self.listed_rows(reply)
        self.assertIn("exposure_unavailable", reply["partial_reasons"])
        self.assertEqual(rows[object_id(7)]["exposed_to"], {name: None for name in ASSISTANTS})
        self.assertEqual(rows[object_id(8)]["exposed_to"], expected(8)[0])


if __name__ == "__main__":
    unittest.main()
