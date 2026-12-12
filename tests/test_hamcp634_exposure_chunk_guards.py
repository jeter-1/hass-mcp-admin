"""HAMCP-634: the guards behind the bulk exposure read.

The payload, the per-id projection and the page read keep the one-entity
rules: an id is sent only when well formed and only once, never more than 50
to a request; a chunk reply is read id by id as a one-entity reply is; a
failed request costs only its own chunk. Synthetic ids and a fake Core only.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.search import core_contracts as c  # noqa: E402
from ha_mcp_engineering.search import core_reads as core  # noqa: E402
from tests import test_hamcp634_exposure_list_bulk_reads as bulk  # noqa: E402

IDS = tuple(f"light.synthetic_guard_{index:03d}" for index in range(60))


def entry(**options):
    return {"options": options}


class PayloadTests(unittest.TestCase):
    def test_a_chunk_of_fifty_is_sent_as_one_request(self):
        payload = c.exposure_entries_payload(IDS[:50])
        self.assertEqual(payload, {"type": "config/entity_registry/get_entries", "entity_ids": list(IDS[:50])})

    def test_the_chunk_size_is_fifty(self):
        self.assertEqual(c.EXPOSURE_CHUNK, 50)

    def test_refused_chunks(self):
        for label, chunk in (("empty", ()), ("fifty one", IDS[:51]), ("list", list(IDS[:2])),
                             ("duplicate", (IDS[0], IDS[0])), ("malformed", (IDS[0], "Bad Entity")),
                             ("not a string", (IDS[0], 7)), ("string", IDS[0])):
            with self.subTest(label):
                with self.assertRaises(c.CoreReadError):
                    c.exposure_entries_payload(chunk)

    def test_the_single_payload_is_unchanged(self):
        self.assertEqual(c.exposure_payload(IDS[0]),
                         {"type": "config/entity_registry/get_entries", "entity_ids": [IDS[0]]})


class ProjectionParityTests(unittest.TestCase):
    """A chunk reply gives each id what a one-entity reply gave it."""

    REPLIES = {
        "stored": entry(conversation={"should_expose": True}),
        "empty options": entry(),
        "invalid value": entry(conversation={"should_expose": "yes"}),
        "options not a mapping": {"options": "x"},
        "no options": {},
        "no entry": None,
        "entry not a mapping": ["x"],
    }

    def test_each_reply_kind_matches_the_one_entity_projection(self):
        for label, reply in self.REPLIES.items():
            with self.subTest(label):
                single = core.project_exposure(IDS[0], {IDS[0]: reply})
                chunk = core.project_exposure_chunk((IDS[0], IDS[1]), {IDS[0]: reply, IDS[1]: None})
                self.assertEqual(chunk[IDS[0]], single)

    def test_an_id_the_reply_lacks_is_unavailable_alone(self):
        chunk = core.project_exposure_chunk((IDS[0], IDS[1]), {IDS[0]: entry()})
        self.assertEqual(chunk[IDS[1]].status, core.c.UNAVAILABLE)
        self.assertEqual(chunk[IDS[0]].status, core.c.COMPLETE)

    def test_an_unasked_id_is_drift_for_every_id_and_is_not_returned(self):
        chunk = core.project_exposure_chunk((IDS[0], IDS[1]), {IDS[0]: entry(), IDS[1]: entry(), IDS[2]: entry()})
        self.assertEqual(set(chunk), {IDS[0], IDS[1]})
        self.assertTrue(all(result.partial == ("field_drift",) for result in chunk.values()))

    def test_an_unasked_entry_never_stands_in_for_an_asked_id(self):
        # HAMCP634-R1-01: the unasked id carries different stored values; each asked id
        # keeps the value of its own entry, as the one-entity projection reads it.
        own = {IDS[0]: entry(conversation={"should_expose": True}),
               IDS[1]: entry(**{"cloud.alexa": {"should_expose": False}})}
        unasked = entry(conversation={"should_expose": False},
                        **{"cloud.alexa": {"should_expose": True}, "cloud.google_assistant": {"should_expose": True}})
        chunk = core.project_exposure_chunk((IDS[0], IDS[1]), {**own, IDS[2]: unasked})
        self.assertEqual(set(chunk), {IDS[0], IDS[1]})
        for entity_id, reply in own.items():
            with self.subTest(entity_id):
                self.assertEqual(chunk[entity_id].value,
                                 core.project_exposure(entity_id, {entity_id: reply}).value)
                self.assertNotEqual(chunk[entity_id].value,
                                    core.project_exposure(IDS[2], {IDS[2]: unasked}).value)

    def test_a_reply_that_is_not_a_mapping_makes_every_id_unavailable(self):
        chunk = core.project_exposure_chunk((IDS[0], IDS[1]), ["x"])
        self.assertEqual({result.status for result in chunk.values()}, {core.c.UNAVAILABLE})


class PageTests(bulk.BulkBase):
    async def test_two_hundred_rows_cost_four_requests_of_fifty(self):
        self.set_states([bulk.state(bulk.object_id(i), friendly_name=f"S{i}") for i in range(200)])
        reply = await self.report(limit=200)
        self.assertEqual(sorted(len(request) for request in self.requests), [50, 50, 50, 50])
        # HAMCP-683: a row now carries its name, state and place, so a page of
        # 200 can reach the response size limit first; the rest is on the cursor.
        self.assertEqual(reply["total"], 200)
        if reply["returned"] < 200:
            self.assertEqual((reply["page_limit_reason"], reply["has_more"]), ("response_size_limit", True))

    async def test_one_failed_request_leaves_every_other_request_read(self):
        self.set_states([bulk.state(bulk.object_id(i), friendly_name=f"S{i}") for i in range(120)])
        victim = bulk.object_id(60)
        self.fail_request_with = victim
        reply = await self.report(limit=120)
        failed = next(request for request in self.requests if victim in request)
        self.assertEqual(len(self.requests), 3)
        rows = self.listed_rows(reply)
        for entity_id, row in rows.items():
            unreadable = row["exposed_to"] == {name: None for name in bulk.ASSISTANTS}
            if entity_id in failed:
                self.assertTrue(unreadable)
            else:
                index = int(entity_id.rsplit("_", 1)[1])
                self.assertEqual(row["exposed_to"], bulk.expected(index)[0])

    async def test_the_merged_source_still_counts_the_rows_read(self):
        reply = await self.page(limit=60)
        [source] = [item for item in reply["sources"] if item["source"] == "entity_exposure_entries"]
        self.assertEqual((source["status"], source["observed"]), (core.c.COMPLETE, 60))

    async def test_a_failed_request_marks_the_merged_source_unavailable(self):
        self.fail_request_with = bulk.object_id(0)
        reply = await self.page(limit=60)
        [source] = [item for item in reply["sources"] if item["source"] == "entity_exposure_entries"]
        self.assertEqual(source["status"], core.c.UNAVAILABLE)

    async def test_a_failed_request_keeps_its_own_reason_on_every_id(self):
        session = self.factory(("entity_exposure_entries",))
        ids = tuple(bulk.object_id(i) for i in range(3))
        self.fail_request_with = ids[0]
        outcomes = await session.exposure_entries(ids)
        self.assertEqual({(result.status, result.reason) for result in outcomes.values()},
                         {(core.c.UNAVAILABLE, "source_unavailable")})
        self.assertEqual([source["reason"] for source in session.sources], ["source_unavailable"] * 3)

    async def test_the_session_refuses_a_duplicate_even_across_two_requests(self):
        session = self.factory(("entity_exposure_entries",))
        ids = tuple(bulk.object_id(i) for i in range(50)) + (bulk.object_id(0),)
        with self.assertRaises(core.c.CoreReadError):
            await session.exposure_entries(ids)
        self.assertEqual(self.requests, [])

    async def test_the_session_refuses_a_malformed_id_and_an_undeclared_read(self):
        session = self.factory(("entity_exposure_entries",))
        for ids in (("Bad Entity",), (bulk.object_id(0), 7), "light.x", None):
            with self.subTest(ids=ids), self.assertRaises(core.c.CoreReadError):
                await session.exposure_entries(ids)
        with self.assertRaises(core.c.CoreReadError):
            await self.factory(("entity_registry_entries",)).exposure_entries((bulk.object_id(0),))
        self.assertEqual(self.requests, [])

    async def test_a_malformed_registry_id_is_never_sent(self):
        registry = self.values["config/entity_registry/list"]
        registry.append(bulk.registry_row("Bad Entity", "synthetic_light"))
        await self.page()
        self.assertNotIn("Bad Entity", [entity_id for request in self.requests for entity_id in request])


if __name__ == "__main__":
    unittest.main()
