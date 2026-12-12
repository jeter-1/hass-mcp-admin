"""HAMCP-680 (release 2.17.0 unit B4): get_automation_config returns the
automation's full entity registry entry and its validation repair issues
(D2, nothing lost), and keeps the hash rule.

Architect rulings, 2026-12-11 (consolidated step 1, section 6):
- ``metadata.entity`` is Core's whole ``extended_dict`` for the automation,
  with ``options`` through the HAMCP-592 namespace filter
  (``compatibility._filtered_options``; the count withheld is
  ``options_withheld``). The existing guards stay: an over-long
  ``unique_id`` or a ``platform`` that is not a slug is null. A key Core
  2026.12.2 does not send is not served and is named
  (``entity_unknown_fields``).
- ``metadata.validation`` is each of the automation's validation issues
  from ``repairs/list_issues`` as the full sanitized issue: all twelve of
  Core's fields. ``learn_more_url`` is served too, null or a URL as Core
  sends it, through the same sanitizer (architect, 23:2x: the native
  repairs reads withhold it only to match ha-mcp's projection, not for
  security). The automation's ``<entity_id>_service_not_found_<service>``
  issues are not validation issues and stay out. ``[]`` when there is
  none; null with ``validation_unavailable`` when the read fails or its
  reply is malformed.
- The enrichment budget is KEPT (``MAX_ENRICHMENT_CHARS``): the larger entry
  drops with ``entity_over_budget`` and the reply says so. Validation is
  measured too and dropped last (``validation_over_budget``).
- The hash rule is unchanged: a redacted issue text never withholds the hash
  of a body the reply does not redact.

Leases (HAMCP-689): ``repairs/list_issues`` is an existing READS row
(``core.basic_websocket_read``) inside the enrichment's own nested lease
(``_ENRICHMENT_CAPABILITIES``); every command the tool sends is checked
against that lease and the tool's static row.

Fixtures model Home Assistant Core 2026.12.2:
- ``helpers/entity_registry.py`` ``RegistryEntry.extended_dict`` (393-441);
- ``components/automation/entity.py`` ``UnavailableAutomationEntity``
  (212-236): issue id ``<entity_id>_validation_<status>``, domain
  ``automation``, severity ``error``, not fixable, placeholders ``edit``,
  ``entity_id``, ``error`` and ``name``;
- ``components/repairs/websocket_api.py`` ``ws_list_issues`` (90-117, not
  admin only): active, not hidden issues, twelve fields each.
Every value is synthetic; nothing is contacted.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from test_hamcp541_parity_matrix import enrichment, frame_types, native  # noqa: E402
from test_hamcp582_automation_family import (  # noqa: E402
    BODY, ENTITY_ID, REGISTRY, CountingCore, by_entity_id, by_storage_id,
)

from ha_mcp_engineering import secret_paths  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

SECRET = "Synthetic680PathValueQx7"
# Core 2026.12.2 ``extended_dict`` for an automation entity.
FULL_ENTRY = {
    "area_id": "synthetic_area",
    "categories": {"automation": "synthetic_category"},
    "config_entry_id": None,
    "config_subentry_id": None,
    "created_at": 1765000000.25,
    "device_id": None,
    "disabled_by": None,
    "entity_category": None,
    "entity_id": ENTITY_ID,
    "hidden_by": None,
    "icon": "mdi:synthetic-gateway",
    "id": "synthetic680registryentryid00001",
    "labels": ["synthetic_label"],
    "modified_at": 1765086400.5,
    "name": "Synthetic gateway",
    "next_name_part": "area",
    "options": {"conversation": {"should_expose": True},
                "synthetic_integration": {"hash": "synthetic-withheld", "nested": {"a": 1}}},
    "original_name": "Gateway Fixture",
    "platform": "automation",
    "translation_key": None,
    "unique_id": "gateway_fixture",
    "aliases": ["Synthetic alias", None],
    "capabilities": None,
    "device_class": None,
    "original_device_class": None,
    "original_icon": None,
}
CORE_ENTRY_KEYS = frozenset(FULL_ENTRY)
SERVED_ENTRY = {**{key: value for key, value in FULL_ENTRY.items() if key != "options"},
                "options": {"conversation": {"should_expose": True}}, "options_withheld": 2}
ISSUE_KEYS = frozenset({
    "breaks_in_ha_version", "created", "dismissed_version", "ignored", "domain", "is_fixable",
    "issue_domain", "issue_id", "learn_more_url", "severity", "translation_key", "translation_placeholders",
})


def issue(status="failed_actions", entity_id=ENTITY_ID, **changes):
    """One ``repairs/list_issues`` row as Core 2026.12.2 sends it."""
    row = {
        "breaks_in_ha_version": None,
        "created": "2026-12-09T10:15:00+00:00",
        "dismissed_version": None,
        "ignored": False,
        "domain": "automation",
        "is_fixable": False,
        "issue_domain": None,
        "issue_id": f"{entity_id}_validation_{status}",
        "learn_more_url": None,
        "severity": "error",
        "translation_key": f"validation_{status}",
        "translation_placeholders": {
            "edit": "/config/automation/edit/gateway_fixture",
            "entity_id": entity_id,
            "error": "Synthetic validation error: unknown action 'synthetic.missing'",
            "name": "Gateway Fixture",
        },
    }
    row.update(changes)
    return row


OTHER_ISSUES = [
    # Another automation, a prefix that only looks like this one, another
    # domain with this id, and this automation's non-validation issue.
    issue(entity_id="automation.synthetic_other"),
    issue(entity_id=ENTITY_ID + "_two"),
    # An automation whose entity_id extends this one's issue prefix: its id
    # starts with ``<entity_id>_validation_`` but its status is not one word
    # (ha-mcp 9.2.0 automation_registry_details.py guards the same case).
    issue(entity_id=ENTITY_ID + "_validation_failed_actions"),
    issue(domain="synthetic_integration"),
    issue(issue_id=f"{ENTITY_ID}_service_not_found_synthetic.missing", translation_key="service_not_found"),
]


def frames(entry=FULL_ENTRY, issues=None, registry=None):
    found = enrichment(entry=entry, registry=registry)
    found["repairs/list_issues"] = {"issues": [issue()] + OTHER_ISSUES if issues is None else issues}
    return found


def served_issue(row):
    """The issue as served: every field Core sent, ``learn_more_url`` included."""
    return dict(row)


class EntityEntryTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_whole_core_entry_is_returned_with_options_filtered(self):
        reply, _ = await by_entity_id(frames=frames())
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["metadata"]["entity"], SERVED_ENTRY)
        self.assertEqual(reply["metadata"]["category"], "synthetic_category")
        self.assertNotIn("synthetic-withheld", json.dumps(reply))

    async def test_every_core_2026_12_2_key_is_served(self):
        reply, _ = await by_entity_id(frames=frames())
        self.assertEqual(set(reply["metadata"]["entity"]) - {"options_withheld"}, CORE_ENTRY_KEYS)

    async def test_the_storage_id_form_returns_the_same_entry(self):
        reply, _ = await by_storage_id(frames=frames(registry=REGISTRY))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["metadata"]["entity"], SERVED_ENTRY)

    async def test_the_existing_unique_id_and_platform_guards_stay(self):
        entry = dict(FULL_ENTRY, unique_id="u" * 300, platform="Not A Slug")
        reply, _ = await by_entity_id(frames=frames(entry=entry))
        self.assertEqual((reply["metadata"]["entity"]["unique_id"], reply["metadata"]["entity"]["platform"]),
                         (None, None))

    async def test_a_key_core_does_not_send_is_withheld_and_named(self):
        entry = dict(FULL_ENTRY, synthetic_future_key="synthetic-future-value")
        reply, _ = await by_entity_id(frames=frames(entry=entry))
        self.assertTrue(reply["success"], reply)
        self.assertNotIn("synthetic_future_key", reply["metadata"]["entity"])
        self.assertNotIn("synthetic-future-value", json.dumps(reply))
        self.assertIn("entity_unknown_fields", reply["metadata"]["enrichment_notes"])

    async def test_a_partial_core_entry_returns_what_core_sent(self):
        # An older Core without the 2026.12 keys: nothing is invented.
        entry = {key: FULL_ENTRY[key] for key in ("entity_id", "unique_id", "platform", "categories",
                                                  "aliases", "labels", "options")}
        reply, _ = await by_entity_id(frames=frames(entry=entry))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(set(reply["metadata"]["entity"]) - {"options_withheld"}, set(entry))
        self.assertNotIn("entity_unknown_fields", reply["metadata"]["enrichment_notes"])

    async def test_an_unusable_row_is_still_withheld_with_a_note(self):
        bad = frames()
        bad["config/entity_registry/get_entries"] = {ENTITY_ID: dict(FULL_ENTRY, labels="synthetic")}
        reply, _ = await by_entity_id(frames=bad)
        self.assertIsNone(reply["metadata"]["entity"])
        self.assertIn("entity_row_unavailable", reply["metadata"]["enrichment_notes"])
        # The validation read does not depend on the row.
        self.assertEqual(reply["metadata"]["validation"], [served_issue(issue())])


class ValidationTests(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        secret_paths.reset()

    async def test_only_this_automations_validation_issues_are_returned_whole(self):
        reply, _ = await by_entity_id(frames=frames())
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["metadata"]["validation"], [served_issue(issue())])
        self.assertEqual(set(reply["metadata"]["validation"][0]), ISSUE_KEYS)
        self.assertEqual(reply["metadata"]["enrichment_notes"], [])

    async def test_a_learn_more_url_is_served_when_core_sets_one(self):
        url = "https://www.example.invalid/synthetic-automation-help"
        reply, _ = await by_entity_id(frames=frames(issues=[issue(learn_more_url=url)]))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["metadata"]["validation"][0]["learn_more_url"], url)

    async def test_an_absent_learn_more_url_is_served_as_null(self):
        reply, _ = await by_entity_id(frames=frames(issues=[issue(learn_more_url=None)]))
        self.assertIn("learn_more_url", reply["metadata"]["validation"][0])
        self.assertIsNone(reply["metadata"]["validation"][0]["learn_more_url"])

    async def test_every_validation_status_and_an_ignored_issue_are_returned_in_id_order(self):
        rows = [issue("failed_triggers"), issue("failed_blueprint", ignored=True, dismissed_version="2026.12.2"),
                issue("failed_schema"), issue("failed_conditions"), issue("failed_actions")]
        reply, _ = await by_entity_id(frames=frames(issues=rows + OTHER_ISSUES))
        self.assertEqual([row["issue_id"] for row in reply["metadata"]["validation"]],
                         sorted(row["issue_id"] for row in rows))
        ignored = next(row for row in reply["metadata"]["validation"] if row["ignored"])
        self.assertEqual(ignored["dismissed_version"], "2026.12.2")

    async def test_no_issue_is_an_empty_list_not_null(self):
        reply, _ = await by_entity_id(frames=frames(issues=OTHER_ISSUES))
        self.assertEqual(reply["metadata"]["validation"], [])
        self.assertEqual(reply["metadata"]["enrichment_notes"], [])

    async def test_the_storage_id_form_uses_the_resolved_entity_id(self):
        reply, rest = await by_storage_id(frames=frames(registry=REGISTRY))
        self.assertEqual(reply["metadata"]["validation"], [served_issue(issue())])
        self.assertIn("repairs/list_issues", frame_types(rest))

    async def test_an_unresolved_storage_id_sends_no_issue_read(self):
        reply, rest = await by_storage_id(frames=frames(registry=[]))
        self.assertTrue(reply["success"], reply)
        self.assertIsNone(reply["metadata"]["validation"])
        self.assertNotIn("repairs/list_issues", frame_types(rest))
        self.assertIn("entity_not_resolved", reply["metadata"]["enrichment_notes"])

    async def test_a_failed_or_malformed_issue_read_is_null_and_named(self):
        async def fails(_payload):
            raise RuntimeError("synthetic failure")

        replies = {
            "raises": fails,
            "not_a_mapping": ["synthetic"],
            "no_issue_list": {"synthetic": []},
            "issue_list_not_a_list": {"issues": {"a": 1}},
            "row_not_a_mapping": {"issues": ["synthetic"]},
        }
        for name, value in replies.items():
            with self.subTest(reply=name):
                found = frames()
                found["repairs/list_issues"] = value
                reply, _ = await by_entity_id(frames=found)
                self.assertTrue(reply["success"], reply)
                self.assertEqual(reply["data"], BODY)
                self.assertIsNone(reply["metadata"]["validation"])
                self.assertIn("validation_unavailable", reply["metadata"]["enrichment_notes"])
                # The other enrichment is still served.
                self.assertEqual(reply["metadata"]["entity"], SERVED_ENTRY)

    async def test_a_matching_issue_of_the_wrong_shape_is_withheld_and_named(self):
        rows = [issue(translation_placeholders="synthetic"), issue("failed_schema", severity=7)]
        reply, _ = await by_entity_id(frames=frames(issues=rows))
        self.assertIsNone(reply["metadata"]["validation"])
        self.assertIn("validation_unavailable", reply["metadata"]["enrichment_notes"])

    async def test_each_field_of_the_wrong_kind_is_withheld_and_named(self):
        # One wrong-kind field at a time, so each field's own check is proved.
        cases = {
            "breaks_in_ha_version": 7, "created": None, "dismissed_version": 7, "ignored": "no",
            "is_fixable": "no", "issue_domain": 7, "learn_more_url": 7, "severity": 7,
            "translation_key": 7, "translation_placeholders": "synthetic",
        }
        placeholders = {"placeholder_value": {"name": 7}, "placeholder_key": {7: "name"}}
        rows = {name: issue(**{name: value}) for name, value in cases.items()}
        rows.update({name: issue(translation_placeholders=value) for name, value in placeholders.items()})
        for name, row in rows.items():
            with self.subTest(field=name):
                reply, _ = await by_entity_id(frames=frames(issues=[row] + OTHER_ISSUES))
                self.assertTrue(reply["success"], reply)
                self.assertIsNone(reply["metadata"]["validation"])
                self.assertIn("validation_unavailable", reply["metadata"]["enrichment_notes"])

    async def test_a_status_that_is_not_a_failure_is_not_a_validation_issue(self):
        # Core raises no issue for ``ok``; an id with another status is not
        # this automation's validation issue.
        rows = [issue("ok"), issue("synthetic_status")]
        reply, _ = await by_entity_id(frames=frames(issues=rows + OTHER_ISSUES))
        self.assertEqual(reply["metadata"]["validation"], [])
        self.assertEqual(reply["metadata"]["enrichment_notes"], [])

    async def test_a_key_core_does_not_send_is_not_served(self):
        reply, _ = await by_entity_id(frames=frames(issues=[issue(synthetic_extra=SECRET)]))
        self.assertEqual(reply["metadata"]["validation"], [served_issue(issue())])
        self.assertNotIn(SECRET, json.dumps(reply))

    async def test_the_issue_read_still_runs_when_the_related_read_fails(self):
        async def fails(_payload):
            raise RuntimeError("synthetic failure")

        found = frames()
        found["search/related"] = fails
        reply, rest = await by_entity_id(frames=found)
        self.assertTrue(reply["success"], reply)
        self.assertIn("repairs/list_issues", frame_types(rest))
        self.assertEqual(reply["metadata"]["validation"], [served_issue(issue())])
        self.assertIn("related_unavailable", reply["metadata"]["enrichment_notes"])

    async def test_not_admitted_sends_no_issue_read_and_serves_none(self):
        reply, rest = await by_entity_id(frames=frames(), lease=CountingCore(admit=False))
        self.assertTrue(reply["success"], reply)
        self.assertIsNone(reply["metadata"]["validation"])
        self.assertNotIn("repairs/list_issues", frame_types(rest))
        self.assertIn("enrichment_not_admitted", reply["metadata"]["enrichment_notes"])

    async def test_a_lease_lost_at_the_issue_read_serves_nothing_leased(self):
        # Each frame revalidates before it is sent and after its reply:
        # get_entries and search/related hold, repairs/list_issues' reply does not.
        reply, _ = await by_entity_id(frames=frames(), lease=CountingCore(revalidate=[True] * 5 + [False]))
        self.assertTrue(reply["success"], reply)
        for key in ("entity", "category", "related", "validation"):
            self.assertIsNone(reply["metadata"][key], key)
        self.assertIn("enrichment_not_admitted", reply["metadata"]["enrichment_notes"])
        # A refused issue reply is not read as a malformed one.
        self.assertNotIn("validation_unavailable", reply["metadata"]["enrichment_notes"])

    async def test_a_secret_in_the_error_text_is_redacted_and_the_hash_stays(self):
        secret_paths.configure(f"http://127.0.0.1:9680/{SECRET}/mcp")
        placeholders = dict(issue()["translation_placeholders"], error=f"calls /{SECRET}/mcp")
        reply, _ = await by_entity_id(frames=frames(issues=[issue(translation_placeholders=placeholders)]))
        self.assertTrue(reply["success"], reply)
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(len(reply["metadata"]["validation"]), 1)
        self.assertEqual(reply["metadata"]["config_hash"], "da82af80ccf890c5")
        self.assertIsNone(reply["metadata"]["config_hash_unavailable_reason"])

    async def test_a_secret_in_the_learn_more_url_is_redacted(self):
        secret_paths.configure(f"http://127.0.0.1:9680/{SECRET}/mcp")
        url = f"https://www.example.invalid/{SECRET}/mcp"
        reply, _ = await by_entity_id(frames=frames(issues=[issue(learn_more_url=url)]))
        self.assertTrue(reply["success"], reply)
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(len(reply["metadata"]["validation"]), 1)


class BudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_budget_is_kept(self):
        self.assertEqual(compatibility.MAX_ENRICHMENT_CHARS, 12_000)

    async def test_a_large_entry_drops_with_entity_over_budget_and_validation_stays(self):
        entry = dict(FULL_ENTRY, aliases=[f"Synthetic alias {'a' * 200} {n:03}" for n in range(60)])
        reply, _ = await by_entity_id(frames=frames(entry=entry))
        self.assertTrue(reply["success"], reply)
        notes = reply["metadata"]["enrichment_notes"]
        self.assertIn("entity_over_budget", notes)
        self.assertIsNone(reply["metadata"]["entity"])
        self.assertIsNone(reply["metadata"]["category"])
        self.assertEqual(reply["metadata"]["validation"], [served_issue(issue())])
        served = {key: reply["metadata"][key] for key in ("entity", "references", "related", "validation")}
        self.assertLessEqual(len(json.dumps(served)), compatibility.MAX_ENRICHMENT_CHARS)

    async def test_validation_is_dropped_last(self):
        entry = dict(FULL_ENTRY, aliases=[f"Synthetic alias {'a' * 200} {n:03}" for n in range(60)])
        rows = [issue(f"failed_synthetic_{n:03}", translation_placeholders=dict(
            issue()["translation_placeholders"], error="e" * 600)) for n in range(30)]
        reply, _ = await by_entity_id(frames=frames(entry=entry, issues=rows))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"], BODY)
        notes = reply["metadata"]["enrichment_notes"]
        self.assertEqual([note for note in notes if note.endswith("_over_budget")],
                         ["related_over_budget", "references_over_budget", "entity_over_budget",
                          "validation_over_budget"])
        self.assertIsNone(reply["metadata"]["validation"])
        served = {key: reply["metadata"][key] for key in ("entity", "references", "related", "validation")}
        self.assertLessEqual(len(json.dumps(served)), compatibility.MAX_ENRICHMENT_CHARS)


class LeaseTests(unittest.IsolatedAsyncioTestCase):
    ENRICHMENT_COMMANDS = {
        "config/entity_registry/list", "config/entity_registry/get_entries", "search/related",
        "repairs/list_issues",
    }
    # The tool's own reads, under its static lease row.
    OWN_COMMANDS = {"automation/config"}

    def _declared(self, command):
        rows = [read for read in core.READS.values()
                if read.transport == "websocket" and read.command == command]
        return {read.requirement for read in rows}

    async def test_every_command_sent_is_in_the_tools_lease_or_the_enrichment_lease(self):
        sent = set()
        for call in (lambda: by_entity_id(frames=frames()),
                     lambda: by_storage_id(frames=frames(registry=REGISTRY))):
            _, rest = await call()
            sent |= set(frame_types(rest))
        self.assertEqual(sent, self.ENRICHMENT_COMMANDS | self.OWN_COMMANDS)
        static = set(STATIC_TOOL_CORE_REQUIREMENTS["get_automation_config"])
        self.assertEqual(static, {"core.automation_configuration_read"})
        nested = set(compatibility._ENRICHMENT_CAPABILITIES)
        for command in sent - self.OWN_COMMANDS:
            with self.subTest(command=command):
                declared = self._declared(command)
                self.assertTrue(declared, f"{command} is not a READS row")
                self.assertTrue(declared & nested, f"{command} is outside the enrichment lease")

    async def test_the_issue_read_is_the_existing_non_admin_reads_row(self):
        read = core.READS["repair_issues"]
        self.assertEqual((read.transport, read.command, read.requirement),
                         ("websocket", "repairs/list_issues", core.BASIC_WEBSOCKET))
        self.assertIn(core.BASIC_WEBSOCKET, compatibility._ENRICHMENT_CAPABILITIES)

    async def test_a_command_outside_the_lease_fails_this_check(self):
        # The check above is not vacuous: an undeclared command is caught.
        self.assertFalse(self._declared("synthetic/undeclared_command"))
        self.assertFalse(self._declared("config/device_registry/list") & set(compatibility._ENRICHMENT_CAPABILITIES))

    async def test_one_issue_read_per_call(self):
        _, rest = await by_entity_id(frames=frames())
        self.assertEqual(frame_types(rest).count("repairs/list_issues"), 1)
        self.assertEqual(frame_types(rest), ["automation/config", "config/entity_registry/get_entries",
                                             "search/related", "repairs/list_issues"])


class DescriptionTests(unittest.TestCase):
    def test_the_description_names_the_new_fields_and_notes(self):
        text = " ".join(compatibility.get_automation_config.__doc__.split())
        for word in ("metadata.validation", "repairs", "validation_unavailable", "entity_unknown_fields",
                     "options_withheld", "validation_over_budget"):
            with self.subTest(word=word):
                self.assertIn(word, text)
        self.assertNotIn("(entity_id, unique_id, platform, categories)", text)

    def _bullet(self, path, start):
        text = (ROOT / path).read_text(encoding="utf-8")
        begin = text.index(start)
        end = text.find("\n- ", begin + 1)
        return " ".join(text[begin:end if end != -1 else None].split())

    def test_the_audit_and_security_notes_describe_the_entry_and_the_issue_read(self):
        audit = self._bullet("TOOL_AUDIT.md", "- **`get_automation_config` (HAMCP-680, 2.17).**")
        security = self._bullet("docs/SECURITY.md",
                                "- **Automation registry entry and validation issues (HAMCP-680, 2.17).**")
        for name, text in (("audit", audit), ("security", security)):
            for phrase in ("repairs/list_issues", "not admin-only", "core.basic_websocket_read",
                           "12,000-character"):
                with self.subTest(note=name, phrase=phrase):
                    self.assertIn(phrase, text)
        for phrase in ("entity_unknown_fields", "options_withheld", "validation_unavailable",
                       "validation_over_budget", "twelve issue fields"):
            with self.subTest(note="audit", phrase=phrase):
                self.assertIn(phrase, audit)
        self.assertIn("refused lease sends nothing", security)
        self.assertIn("No write path.", security)


if __name__ == "__main__":
    unittest.main()
