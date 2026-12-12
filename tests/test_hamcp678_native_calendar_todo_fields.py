"""HAMCP-678 + HAMCP-679 (release 2.17.0 unit B3): native calendar and to-do
reads return the Core facts the delegated reads return (D2, nothing lost).

Architect rulings, 2026-12-11 (consolidated step 1, section 6 and Q1):
``get_calendar_events`` returns each event's ``uid``, ``rrule``,
``recurrence_id`` and ``status`` as Core sends them (status is a bounded
string with Core's value; Engineering does not filter it), and Core's
``status`` key no longer marks the reply's ``calendar_events`` source
partial with ``field_drift`` (Q1: the fix is inside B3).
``get_todo_items`` and ``list_todo_lists`` return each item's ``uid`` and
``completed``; ``list_todo_lists`` returns the list ``state`` as an int open
count. Architect, 23:2x CST: Core's ``unknown`` or ``unavailable`` state is
null with the list's ``state_reason`` ``state_unknown`` or
``state_unavailable`` (not drift); any other non-count text is null and
``field_drift``.

Fixtures model Home Assistant Core 2026.12.2 replies:
- ``calendar/helper.py`` ``api_event_dict_factory`` keeps None values, so the
  REST events route always sends every ``CalendarEvent`` field, ``status``
  included (``calendar/const.py``: ``confirmed`` or ``tentative``, or null).
- ``todo/entity.py`` ``api_items_factory`` drops None values and sends
  ``completed`` as an ISO timestamp.
- ``TodoListEntity.state`` is the count of ``needs_action`` items.
Every value is synthetic; nothing is contacted.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import BUDGET, ID_SECRET, SECRET, Base  # noqa: E402
from tests.test_hamcp591_native_zones_todo import (  # noqa: E402
    STATES, TODO_ITEMS, TodoBase, item, state,
)
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, projections, service  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402

EVENT_UID = "synthetic-678-event-uid@example.invalid"
ITEM_UID = "synthetic-679-item-uid"
COMPLETED = "2026-12-09T10:15:00+00:00"
CALENDAR_EVENT_FIELDS = {"uid", "rrule", "recurrence_id", "status"}
TODO_ITEM_FIELDS = {"summary", "status", "due", "description", "uid", "completed"}


def core_event(**overrides):
    # Core 2026.12.2 ``CalendarEvent`` through ``api_event_dict_factory``:
    # every field is present, None included.
    event = {"start": {"dateTime": "2026-12-09T09:00:00-06:00"}, "end": {"dateTime": "2026-12-09T10:00:00-06:00"},
             "summary": "Synthetic meeting", "description": None, "location": None, "uid": EVENT_UID,
             "recurrence_id": None, "rrule": None, "status": None}
    event.update(overrides)
    return event


class CalendarBase(Base):
    ROUTE = ("/calendars/calendar.synthetic?start=2026-12-09T00%3A00%3A00Z"
             "&end=2026-12-10T00%3A00%3A00Z")

    def setUp(self):
        super().setUp()
        self.values[self.ROUTE] = [
            core_event(rrule="FREQ=WEEKLY;BYDAY=WE", status="confirmed"),
            core_event(start={"date": "2026-12-09"}, end={"date": "2026-12-10"}, summary="Synthetic all day",
                       uid=EVENT_UID + "-2", recurrence_id="20261209", status="tentative"),
            core_event(summary="Synthetic no status", uid=EVENT_UID + "-3"),
        ]

    async def run_list(self, **arguments):
        arguments.setdefault("entity_id", "calendar.synthetic")
        arguments.setdefault("start", "2026-12-09T00:00:00Z")
        arguments.setdefault("end", "2026-12-10T00:00:00Z")
        request = contracts.validate_list_arguments(arguments, contracts.CALENDAR_EVENTS)
        return await service.get_calendar_events(request, session_factory=self.factory,
                                                 known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                                 budget=BUDGET)


class CalendarEventFields(CalendarBase):
    async def test_a_core_2026_12_2_reply_is_complete_with_a_complete_source(self):
        # Q1: Core's ``status`` key is one of Core's event fields, not drift.
        # Before B3 the reply said complete but its source said partial
        # with field_drift on every non-empty Core 2026.12.2 reply.
        reply = await self.run_list()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        self.assertEqual([(source["source"], source["status"], source["partial"]) for source in reply["sources"]],
                         [("calendar_events", "complete", [])])

    async def test_each_event_returns_its_uid_rule_recurrence_id_and_status_as_core_sent_them(self):
        first, second, third = (await self.run_list())["events"]
        self.assertEqual({key: first[key] for key in CALENDAR_EVENT_FIELDS},
                         {"uid": EVENT_UID, "rrule": "FREQ=WEEKLY;BYDAY=WE", "recurrence_id": None,
                          "status": "confirmed"})
        self.assertEqual({key: second[key] for key in CALENDAR_EVENT_FIELDS},
                         {"uid": EVENT_UID + "-2", "rrule": None, "recurrence_id": "20261209",
                          "status": "tentative"})
        self.assertEqual({key: third[key] for key in CALENDAR_EVENT_FIELDS},
                         {"uid": EVENT_UID + "-3", "rrule": None, "recurrence_id": None, "status": None})

    async def test_the_existing_fields_are_kept(self):
        first, second, _ = (await self.run_list())["events"]
        self.assertEqual((first["summary"], first["start"], first["all_day"], first["recurring"]),
                         ("Synthetic meeting", "2026-12-09T09:00:00-06:00", False, True))
        self.assertEqual((second["start"], second["end"], second["all_day"], second["recurring"]),
                         ("2026-12-09", "2026-12-10", True, True))

    async def test_a_status_core_may_add_later_is_returned_unfiltered(self):
        # Ruling: Core's value; Engineering does not filter it.
        self.values[self.ROUTE][0]["status"] = "synthetic_future_status"
        reply = await self.run_list()
        self.assertEqual(reply["events"][0]["status"], "synthetic_future_status")
        self.assertEqual(reply["completeness"], "complete")

    async def test_a_long_status_or_rule_is_bounded_like_any_returned_text(self):
        long_text = "x" * (contracts.MAX_TEXT + 50)
        self.values[self.ROUTE][0].update(status=long_text, rrule=long_text)
        event = (await self.run_list())["events"][0]
        for key in ("status", "rrule"):
            with self.subTest(key=key):
                self.assertLess(len(event[key]), len(long_text))
                self.assertTrue(event[key].startswith("x" * 100))

    async def test_a_new_field_of_the_wrong_kind_is_withheld_and_named(self):
        for key, bad in (("uid", ["synthetic"]), ("rrule", 7), ("recurrence_id", {"a": 1}), ("status", 7)):
            with self.subTest(key=key):
                self.setUp()
                self.values[self.ROUTE][0][key] = bad
                reply = await self.run_list()
                self.assertIsNone(reply["events"][0][key])
                self.assertIn(key, reply["events"][0]["invalid_fields"])
                self.assertEqual(reply["completeness"], "partial")
                self.assertIn("field_drift", reply["partial_reasons"])

    async def test_a_key_outside_cores_event_fields_is_still_source_drift(self):
        # Drift is judged per row by the projection (``_source_reasons``);
        # an unknown key is named on the source and never returned.
        self.values[self.ROUTE][0]["synthetic_new_key"] = "synthetic"
        reply = await self.run_list()
        self.assertEqual([(source["status"], source["partial"]) for source in reply["sources"]],
                         [("partial", ["field_drift"])])
        self.assertNotIn("synthetic_new_key", json.dumps(reply))

    async def test_a_known_secret_in_a_uid_is_redacted(self):
        self.values[self.ROUTE][0]["uid"] = f"synthetic-{SECRET}-uid"
        self.assertNotIn(SECRET, json.dumps(await self.run_list()))

    async def test_only_the_one_events_route_is_sent_and_it_is_in_the_lease(self):
        await self.run_list()
        self.assertEqual(self.calls, [("rest", "GET", self.ROUTE)])
        contract = contracts.CALENDAR_EVENTS
        self.assertEqual(contract.reads, ("calendar_events",))
        self.assertEqual(set(STATIC_TOOL_CORE_REQUIREMENTS[contract.name]),
                         {core.READS[name].requirement for name in contract.reads})


class TodoItemFields(Base):
    def setUp(self):
        super().setUp()
        self.values[TODO_ITEMS] = {"items": [
            {"uid": ITEM_UID + "-1", "summary": "Synthetic one", "status": "needs_action", "due": "2026-12-24"},
            {"uid": ITEM_UID + "-2", "summary": "Synthetic two", "status": "completed", "completed": COMPLETED},
            {"summary": "Synthetic no uid", "status": "needs_action"},
        ]}

    async def run_list(self, **arguments):
        arguments.setdefault("entity_id", "todo.synthetic")
        request = contracts.validate_list_arguments(arguments, contracts.TODO_ITEMS)
        return await service.get_todo_items(request, session_factory=self.factory,
                                            known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                            budget=BUDGET)

    async def test_each_item_returns_its_uid_and_completed_time(self):
        reply = await self.run_list()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        self.assertEqual([(row["uid"], row["completed"]) for row in reply["items"]],
                         [(ITEM_UID + "-1", None), (ITEM_UID + "-2", COMPLETED), (None, None)])
        for row in reply["items"]:
            self.assertLessEqual(TODO_ITEM_FIELDS, set(row))

    async def test_the_item_id_is_unchanged(self):
        # The position-and-hash identity stays the cursor key.
        rows = (await self.run_list())["items"]
        self.assertEqual([row["item_id"][:5] for row in rows], ["00000", "00001", "00002"])

    async def test_a_new_field_of_the_wrong_kind_is_withheld_and_named(self):
        for key, bad in (("uid", 7), ("completed", ["2026"])):
            with self.subTest(key=key):
                self.setUp()
                self.values[TODO_ITEMS]["items"][0][key] = bad
                reply = await self.run_list()
                self.assertIsNone(reply["items"][0][key])
                self.assertIn(key, reply["items"][0]["invalid_fields"])
                self.assertEqual(reply["completeness"], "partial")

    async def test_a_known_secret_in_a_uid_is_redacted(self):
        self.values[TODO_ITEMS]["items"][0]["uid"] = f"synthetic-{SECRET}-uid"
        self.assertNotIn(SECRET, json.dumps(await self.run_list()))

    async def test_only_the_item_list_command_is_sent_and_it_is_in_the_lease(self):
        await self.run_list()
        self.assertEqual(self.calls, [("command", {"type": "todo/item/list", "entity_id": "todo.synthetic"})])
        contract = contracts.TODO_ITEMS
        self.assertEqual(set(STATIC_TOOL_CORE_REQUIREMENTS[contract.name]),
                         {core.READS[name].requirement for name in contract.reads})


class TodoListFields(TodoBase):
    def setUp(self):
        super().setUp()
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [
            item(uid=ITEM_UID + "-1"), item("completed", uid=ITEM_UID + "-2", completed=COMPLETED),
            {"summary": "Synthetic no uid", "status": "needs_action"}]}

    async def test_each_kept_item_returns_its_uid_and_completed_time(self):
        reply = await self.run_list()
        self.assertEqual(reply["completeness"], "complete")
        items = self.rows(reply)["todo.synthetic_chores"]["items"]
        self.assertEqual([(entry["uid"], entry["completed"]) for entry in items],
                         [(ITEM_UID + "-1", None), (ITEM_UID + "-2", COMPLETED), (None, None)])
        for entry in items:
            self.assertEqual(set(entry), TODO_ITEM_FIELDS)

    async def test_the_list_state_is_the_open_count_as_an_int(self):
        rows = self.rows(await self.run_list())
        self.assertEqual((rows["todo.synthetic_groceries"]["state"], rows["todo.synthetic_chores"]["state"]),
                         (2, 1))

    async def test_a_count_has_no_state_reason(self):
        rows = self.rows(await self.run_list())
        for row in rows.values():
            self.assertIsNone(row["state_reason"])
            self.assertNotIn("state", row["invalid_fields"])

    async def test_unknown_or_unavailable_is_null_with_its_own_reason_not_drift(self):
        # Architect, 2026-12-11 23:2x CST: Core's "unknown" (TodoListEntity.state
        # None) and "unavailable" are legitimate values, kept as a per-list reason
        # so the availability ha-mcp's raw string shows is not lost (D2).
        for core_state, reason in (("unknown", "state_unknown"), ("unavailable", "state_unavailable")):
            with self.subTest(state=core_state):
                self.setUp()
                self.values[STATES][0] = state("todo.synthetic_groceries", core_state,
                                               friendly_name="Synthetic groceries")
                reply = await self.run_list()
                row = self.rows(reply)["todo.synthetic_groceries"]
                self.assertEqual((row["state"], row["state_reason"]), (None, reason))
                self.assertNotIn("state", row["invalid_fields"])
                self.assertNotIn("field_drift", reply["partial_reasons"])
                self.assertEqual(reply["completeness"], "complete")

    async def test_a_state_that_is_not_a_count_is_withheld_and_named(self):
        for bad in ("synthetic", "-1", "1.5", "", "Unknown", " 2"):
            with self.subTest(bad=bad):
                self.setUp()
                self.values[STATES][0] = state("todo.synthetic_groceries", bad,
                                               friendly_name="Synthetic groceries")
                reply = await self.run_list()
                row = self.rows(reply)["todo.synthetic_groceries"]
                self.assertEqual((row["state"], row["state_reason"]), (None, None))
                self.assertIn("state", row["invalid_fields"])
                self.assertIn("field_drift", reply["partial_reasons"])

    def test_a_bad_state_is_still_named_when_the_attributes_are_withheld(self):
        for attributes in (core_reads.INVALID, "synthetic"):
            with self.subTest(attributes=attributes):
                fields, invalid = projections.project_todo_list({"state": "synthetic", "attributes": attributes})
                self.assertEqual(invalid, ["attributes", "state"])
                self.assertEqual((fields["state"], fields["state_reason"]), (None, None))
                fields, invalid = projections.project_todo_list({"state": "3", "attributes": attributes})
                self.assertEqual((invalid, fields["state"]), (["attributes"], 3))

    async def test_a_wrong_kind_uid_or_completed_is_withheld_and_named(self):
        self.values[TODO_ITEMS]["todo.synthetic_chores"]["items"][0].update(uid=7, completed=["2026"])
        row = self.rows(await self.run_list())["todo.synthetic_chores"]
        self.assertEqual((row["items"][0]["uid"], row["items"][0]["completed"]), (None, None))
        self.assertLessEqual({"items[0].uid", "items[0].completed"}, set(row["invalid_fields"]))

    def test_the_hand_counted_size_covers_the_new_fields(self):
        long_text = "任" * (contracts.MAX_TEXT + 10)
        fields = {"summary": "a", "status": "completed", "due": None, "description": None,
                  "uid": long_text, "completed": COMPLETED}
        shown = {key: (value[:contracts.MAX_TEXT] + core_reads._TODO_TRUNCATION_SUFFIX
                       if type(value) is str and len(value) > contracts.MAX_TEXT else value)
                 for key, value in fields.items()}
        self.assertEqual(core_reads._todo_entry_bytes(fields),
                         len(json.dumps(shown, separators=(",", ":"))) + 1)

    async def test_maximal_uids_keep_the_list_and_its_counts(self):
        text = "\U0001f600" * contracts.MAX_TEXT
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [
            item(summary=text, description=text, due="2026-12-24", uid=text, completed=COMPLETED)]
            * core_reads.TODO_ITEMS_KEPT}
        reply = await self.run_list()
        row = self.rows(reply)["todo.synthetic_chores"]
        self.assertNotIn("todo.synthetic_chores", reply.get("omitted_ids", []))
        self.assertEqual(row["item_counts"]["total"], core_reads.TODO_ITEMS_KEPT)
        self.assertLessEqual(len(json.dumps(reply)), BUDGET + 5_000)

    async def test_only_the_states_and_item_list_reads_are_sent_and_they_are_in_the_lease(self):
        await self.run_list()
        self.assertEqual(sorted({call[2] if call[0] == "rest" else call[1]["type"] for call in self.calls}),
                         sorted({STATES, TODO_ITEMS}))
        contract = contracts.TODO_LISTS
        self.assertEqual(set(STATIC_TOOL_CORE_REQUIREMENTS[contract.name]),
                         {core.READS[name].requirement for name in contract.reads})


class TrustProfileBump(unittest.TestCase):
    """J8 (D14, Josh "J8 yes"): the disclosed semantics changed, so the three
    trust profiles move (capabilities.py and native_reads/contracts.py
    together); the schema ids stay v1 (precedent: HAMCP-599)."""

    BUMPS = (
        (contracts.TODO_LISTS, "todo-list-read-v3", "todo-list-v1",
         ("description, uid and completed;", "open-item count state")),
        (contracts.TODO_ITEMS, "todo-item-list-read-v2", "todo-item-list-v1",
         ("description, uid and completed time",)),
        (contracts.CALENDAR_EVENTS, "calendar-event-list-read-v2", "calendar-event-list-v1",
         ("recurrence, uid, rrule, recurrence_id, status",)),
    )

    def test_the_profiles_move_and_the_text_names_the_new_fields(self):
        from ha_mcp_engineering import capabilities

        for contract, profile, schema, phrases in self.BUMPS:
            with self.subTest(contract.name):
                self.assertEqual((contract.profile, contract.schema), (profile, schema))
                [row] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == contract.name]
                self.assertEqual(row["trust_profile"], profile)
                text = row["required_semantics"] + " " + row["security_justification"]
                for phrase in phrases:
                    self.assertIn(phrase, text)
                for stale in ("never read out", "not read out", "never returned"):
                    self.assertNotIn(stale, text)

    def test_the_audit_paragraph_describes_the_returned_fields(self):
        """Cursor r1 HAMCP701-R1-01: TOOL_AUDIT.md's list_todo_lists paragraph
        matches the runtime; the 2.15 withholding is dated history only."""
        audit = (ROOT / "TOOL_AUDIT.md").read_text(encoding="utf-8")
        start = audit.index("`list_todo_lists` reads the `todo.*` rows")
        section = " ".join(audit[start:audit.index("\n\n", start)].split())
        self.assertNotIn("not read out", section)
        for phrase in (
            "the list `state`, Core's open-item count, as an int",
            "`state_reason` `state_unknown` or `state_unavailable`",
            "named `state` in `invalid_fields`, and gives `field_drift`",
            "since HAMCP-679 (2.17), Core's `uid` and `completed` time",
            "from 2.15 until 2.17 the item `uid` was withheld",
        ):
            self.assertIn(phrase, section)


if __name__ == "__main__":
    unittest.main()
