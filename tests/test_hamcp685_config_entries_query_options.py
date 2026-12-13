"""HAMCP-685 and HAMCP-669 (release 2.17.0, Builder C B8): ``list_config_entries``
``query`` and opt-in ``include_options``.

Plan D2 ("nothing lost") moves what the delegated ``ha_get_integration``
offered into the native list. Ruling 8b: ``query`` matches the domain and the
title only, as ha-mcp 9.2.0 ``_filter_by_query`` with its default
``exact_match`` (the stripped, lower-cased query is a substring of the
lower-cased domain or title; a blank query filters nothing). Ruling 8a:
an entry's stored options come back only with ``include_options``, through the
D29 stored-options reader on the read-only mount; ha-mcp turns options on
whenever a domain is named, this tool does not. No new Core command is sent:
the lease guard re-runs every test here. Everything is synthetic; no live Home
Assistant.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import BUDGET, ID_SECRET, SECRET, Base  # noqa: E402
from tests.test_hamcp676_core_lease_sends import LeaseGuard  # noqa: E402
from tests.test_hamcp676_native_helper_list_sources import (  # noqa: E402
    options_entry, stored_options,
)
from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import routes  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.native_reads.options_reader import WITHHELD  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402
from ha_mcp_engineering.tools import search as search_module  # noqa: E402

ENTRIES = "config_entries/get"
OPTION_NEEDLE = "synthetic-685-option-needle"
DATA_NEEDLE = "synthetic-685-data-needle"
UNIQUE_NEEDLE = "synthetic-685-unique-needle"
# Under ``data.host``, a key the shared sanitizer leaves alone, so a returned
# ``data`` object would show it (``data.token`` is redacted before any check).
DATA_HOST_NEEDLE = "synthetic-685-data-host-needle"
# Core's own ``options`` on the row (``config_entries`` keeps whole rows):
# never matched by ``query`` and never returned; only the reader's tree is.
LIVE_OPTION_NEEDLE = "synthetic-685-live-option-needle"
SUBENTRIES = "config_entries/subentries/list"


def entry(entry_id, domain, title, **extra):
    # A config entry as ``config_entries/get`` returns it (``json_fragment``), trimmed.
    row = {"entry_id": entry_id, "domain": domain, "title": title, "state": "loaded", "reason": None,
           "disabled_by": None, "source": "user", "data": {"token": DATA_NEEDLE, "host": DATA_HOST_NEEDLE}, "unique_id": UNIQUE_NEEDLE,
           "options": {"synthetic_live_option": LIVE_OPTION_NEEDLE}}
    row.update(extra)
    return row


class EntryBase(LeaseGuard, Base):
    TOOL = "list_config_entries"

    def setUp(self):
        super().setUp()
        self.values[ENTRIES] = [
            entry("01SYNTHA", "synthetic_weather", "Back Garden"),
            entry("01SYNTHB", "synthetic_mqtt", "Synthetic Broker"),
            entry("01SYNTHC", "synthetic_zwave", "Upstairs Weather Station"),
            entry("01SYNTHD", "synthetic_other", "Synthetic Other"),
        ]
        self.values["logger/log_info"] = []
        self.options_calls = 0
        self.options_result = stored_options(
            options_entry("01SYNTHA", "synthetic_weather",
                          {"interval": 30, "nested": {"synthetic_withheld": WITHHELD, "list": [OPTION_NEEDLE, WITHHELD]}},
                          redacted=2),
            options_entry("01SYNTHB", "synthetic_mqtt", None, omitted=True),
            options_entry("01SYNTHC", "synthetic_zwave", {"long": "x"}, truncated=True))
        self.options_reader = self.read_options

    def read_options(self):
        self.options_calls += 1
        if isinstance(self.options_result, Exception):
            raise self.options_result
        return self.options_result

    async def run_list(self, codec=None, **arguments):
        request = contracts.validate_list_arguments(arguments, contracts.CONFIG_ENTRIES)
        return await service.list_config_entries(request, session_factory=self.factory,
                                                 known_secrets=(SECRET, ID_SECRET), codec=codec or self.codec,
                                                 budget=BUDGET, options_reader=self.options_reader)

    @staticmethod
    def ids(reply):
        return [row["entry_id"] for row in reply["config_entries"]]

    def assertRefused(self, reason, error):
        self.assertIs(type(error.exception), GovernanceError)
        self.assertEqual(error.exception.details.get("reason"), reason)


class QueryTests(EntryBase):
    async def test_a_query_matches_the_title_case_insensitively(self):
        reply = await self.run_list(query="WEATHER")
        # "Upstairs Weather Station" by title, "synthetic_weather" by domain.
        self.assertEqual(self.ids(reply), ["01SYNTHA", "01SYNTHC"])
        self.assertEqual((reply["total"], reply["completeness"]), (2, "complete"))

    async def test_a_query_matches_the_domain(self):
        self.assertEqual(self.ids(await self.run_list(query="mqtt")), ["01SYNTHB"])

    async def test_a_query_matches_a_substring_inside_either_field(self):
        self.assertEqual(self.ids(await self.run_list(query="garden")), ["01SYNTHA"])
        self.assertEqual(self.ids(await self.run_list(query="thetic_z")), ["01SYNTHC"])

    async def test_a_query_matches_nothing_else(self):
        # Never the entry id, source, state, data, unique id or Core's live options.
        for query in ("01SYNTHA", "user", "loaded", DATA_NEEDLE, UNIQUE_NEEDLE, "token", DATA_HOST_NEEDLE,
                      LIVE_OPTION_NEEDLE, "synthetic_live_option"):
            with self.subTest(query=query):
                reply = await self.run_list(query=query)
                self.assertEqual((reply["total"], self.ids(reply)), (0, []))

    async def test_the_query_is_stripped_and_a_blank_query_filters_nothing(self):
        self.assertEqual(self.ids(await self.run_list(query="  broker  ")), ["01SYNTHB"])
        self.assertEqual(len(self.ids(await self.run_list(query="   "))), 4)

    async def test_a_title_that_is_not_text_is_matched_by_domain_only(self):
        self.values[ENTRIES][3]["title"] = 7
        self.assertEqual(self.ids(await self.run_list(query="synthetic_other")), ["01SYNTHD"])
        self.assertEqual(self.ids(await self.run_list(query="7")), [])
        # A drifted title is the INVALID sentinel; its text is never matched.
        self.assertEqual(self.ids(await self.run_list(query="invalid")), [])

    async def test_the_query_combines_with_the_other_filters(self):
        self.assertEqual(self.ids(await self.run_list(query="weather", domain="synthetic_zwave")), ["01SYNTHC"])
        self.assertEqual(self.ids(await self.run_list(query="weather", entry_id="01SYNTHA")), ["01SYNTHA"])
        self.assertEqual(self.ids(await self.run_list(query="weather", entry_id="01SYNTHB")), [])
        self.values[ENTRIES][2]["state"] = "setup_error"
        self.assertEqual(self.ids(await self.run_list(query="weather", state="setup_error")), ["01SYNTHC"])

    async def test_a_cursor_is_bound_to_its_query(self):
        first = await self.run_list(query="synthetic", limit=1)
        self.assertTrue(first["has_more"])
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(query="weather", limit=1, cursor=first["next_cursor"])
        self.assertRefused("query_mismatch", error)
        second = await self.run_list(query="synthetic", limit=1, cursor=first["next_cursor"])
        self.assertEqual(self.ids(second), ["01SYNTHB"])

    async def test_the_query_is_not_echoed(self):
        needle = "Synthetic-Query-Echo-Needle"
        self.assertNotIn(needle, repr(await self.run_list(query=needle)))

    def test_control_characters_and_overlong_queries_are_refused(self):
        for query in ("bad\nquery", "tab\there", "nul\x00", "del\x7f", "x" * 201, "", 7, True, ["weather"]):
            with self.subTest(query=query):
                with self.assertRaises(GovernanceError) as error:
                    contracts.validate_list_arguments({"query": query}, contracts.CONFIG_ENTRIES)
                self.assertRefused("invalid_arguments", error)
        self.assertEqual(contracts.validate_list_arguments({"query": "x" * 200}, contracts.CONFIG_ENTRIES)
                         .get("query"), "x" * 200)
        self.assertEqual(contracts.validate_list_arguments({"query": "Café ☃"}, contracts.CONFIG_ENTRIES)
                         .get("query"), "Café ☃")

    async def test_the_query_sends_no_other_command(self):
        await self.run_list(query="weather")
        self.assertEqual(sorted(self.dispatched()), [ENTRIES, "logger/log_info"])
        self.assertEqual(self.options_calls, 0)


class OptionsTests(EntryBase):
    async def test_options_are_read_only_when_asked(self):
        for arguments in ({}, {"domain": "synthetic_weather"}, {"include_options": False}):
            with self.subTest(arguments=arguments):
                reply = await self.run_list(**arguments)
                self.assertNotIn("options", reply["config_entries"][0])
                self.assertNotIn("options_status", reply["config_entries"][0])
                self.assertNotIn("stored_options", [record["source"] for record in reply["sources"]])
        self.assertEqual(self.options_calls, 0)

    async def test_an_entry_s_options_are_shown_with_withheld_nodes_null(self):
        # A withheld node (D29: a credential-like key or a known secret) is null.
        reply = await self.run_list(include_options=True)
        rows = {row["entry_id"]: row for row in reply["config_entries"]}
        self.assertEqual(self.options_calls, 1)
        self.assertEqual(rows["01SYNTHA"]["options"],
                         {"interval": 30, "nested": {"synthetic_withheld": None, "list": [OPTION_NEEDLE, None]}})
        self.assertEqual((rows["01SYNTHA"]["options_redacted"], rows["01SYNTHA"]["options_truncated"],
                          rows["01SYNTHA"]["options_status"]), (2, False, "read"))
        self.assertEqual((rows["01SYNTHB"]["options"], rows["01SYNTHB"]["options_status"]), (None, "omitted"))
        self.assertEqual((rows["01SYNTHC"]["options_truncated"], rows["01SYNTHC"]["options_status"]), (True, "read"))
        self.assertEqual((rows["01SYNTHD"]["options"], rows["01SYNTHD"]["options_status"]), (None, "not_stored"))
        self.assertEqual(reply["completeness"], "partial")
        self.assertTrue({"redacted_by_policy", "truncated_text"} <= set(reply["partial_reasons"]))
        record = next(record for record in reply["sources"] if record["source"] == "stored_options")
        self.assertEqual((record["status"], record["observed"]), (core.COMPLETE, 3))
        self.assertEqual(record["observed_at"], "2025-12-12T00:40:00Z")
        self.assertNotIn("options_unavailable", reply["partial_reasons"])

    async def test_data_and_unique_id_still_never_reach_the_reply(self):
        for arguments in ({}, {"include_options": True}):
            with self.subTest(arguments=arguments):
                reply = await self.run_list(**arguments)
                for row in reply["config_entries"]:
                    self.assertNotIn("data", row)
                    self.assertNotIn("unique_id", row)
                text = repr(reply)
                for needle in (DATA_NEEDLE, DATA_HOST_NEEDLE, UNIQUE_NEEDLE):
                    self.assertNotIn(needle, text)

    async def test_core_s_live_options_never_reach_the_reply(self):
        # Only the reader's screened tree is returned; Core's row ``options`` is not
        # shown, merged or used in its place, with or without the flag.
        for arguments in ({}, {"include_options": True}):
            with self.subTest(arguments=arguments):
                reply = await self.run_list(**arguments)
                self.assertNotIn(LIVE_OPTION_NEEDLE, repr(reply))
                self.assertNotIn("synthetic_live_option", repr(reply))
        rows = {row["entry_id"]: row for row in reply["config_entries"]}
        self.assertEqual(rows["01SYNTHA"]["options"],
                         {"interval": 30, "nested": {"synthetic_withheld": None, "list": [OPTION_NEEDLE, None]}})
        self.assertEqual(rows["01SYNTHC"]["options"], {"long": "x"})
        self.assertEqual((rows["01SYNTHB"]["options"], rows["01SYNTHD"]["options"]), (None, None))

    async def test_an_unreadable_options_file_is_partial_and_every_row_is_not_read(self):
        for result in (stored_options(status="failed", cause="storage_missing"), RuntimeError("synthetic"),
                       "not an OptionsRead", stored_options(mtime="synthetic")):
            with self.subTest(result=type(result).__name__):
                self.options_result = result
                reply = await self.run_list(include_options=True)
                self.assertEqual(reply["completeness"], "partial")
                self.assertIn("options_unavailable", reply["partial_reasons"])
                self.assertEqual({row["options_status"] for row in reply["config_entries"]}, {"not_read"})
                self.assertEqual({row["options"] for row in reply["config_entries"]}, {None})
                record = next(record for record in reply["sources"] if record["source"] == "stored_options")
                self.assertEqual(record["status"], "unavailable")
        self.assertEqual(self.options_calls, 4)

    async def test_without_a_reader_the_options_are_unavailable(self):
        self.options_reader = None
        reply = await self.run_list(include_options=True)
        self.assertIn("options_unavailable", reply["partial_reasons"])
        self.assertEqual({row["options_status"] for row in reply["config_entries"]}, {"not_read"})

    async def test_no_options_read_when_no_entry_is_listed(self):
        reply = await self.run_list(include_options=True, query="no-such-entry")
        self.assertEqual((reply["total"], reply["completeness"]), (0, "complete"))
        self.assertEqual(self.options_calls, 0)
        self.assertNotIn("options_unavailable", reply["partial_reasons"])

    async def test_options_and_query_and_cursor_compose(self):
        first = await self.run_list(include_options=True, query="weather", limit=1)
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(query="weather", limit=1, cursor=first["next_cursor"])
        self.assertRefused("query_mismatch", error)
        second = await self.run_list(include_options=True, query="weather", limit=1, cursor=first["next_cursor"])
        self.assertEqual(self.ids(second), ["01SYNTHC"])
        self.assertEqual(second["config_entries"][0]["options_truncated"], True)

    async def test_options_and_subentries_compose_on_one_entry(self):
        self.values[SUBENTRIES] = [{"subentry_id": "sub0001", "subentry_type": "synthetic_type",
                                    "title": "Synthetic sub", "unique_id": UNIQUE_NEEDLE}]
        reply = await self.run_list(include_options=True, include_subentries=True, entry_id="01SYNTHA")
        row = reply["config_entries"][0]
        self.assertEqual((row["subentry_count"], row["options_status"]), (1, "read"))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertNotIn(UNIQUE_NEEDLE, repr(reply))
        reply = await self.run_list(include_options=True, include_subentries=True, entry_id="01SYNTHD")
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        self.assertEqual(reply["config_entries"][0]["options_status"], "not_stored")

    def test_a_non_boolean_flag_is_refused(self):
        for value in ("true", 1, 0, [True]):
            with self.subTest(value=value):
                with self.assertRaises(GovernanceError) as error:
                    contracts.validate_list_arguments({"include_options": value}, contracts.CONFIG_ENTRIES)
                self.assertRefused("invalid_arguments", error)


class ToolTests(EntryBase):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)
        self.reader_secrets = []
        reader = patch.object(search_module, "read_entry_options", self.read_with_secrets)
        reader.start()
        self.addCleanup(reader.stop)

    def read_with_secrets(self, known_secrets):
        self.reader_secrets.append(tuple(known_secrets))
        return self.read_options()

    async def call(self, **arguments):
        return json.loads(await tool_module.registered_config_entries_tool().run(arguments))

    async def test_the_tool_passes_query_and_options_through(self):
        response = await self.call(query="weather", include_options=True)
        rows = response["data"]["config_entries"]
        self.assertEqual([row["entry_id"] for row in rows], ["01SYNTHA", "01SYNTHC"])
        self.assertEqual(rows[0]["options_status"], "read")
        self.assertEqual(self.reader_secrets, [(SECRET, ID_SECRET)])
        self.assertEqual(response["metadata"]["data_providers"], ["direct_ha_api", "mounted_configuration"])

    async def test_without_the_flag_the_tool_never_reads_options(self):
        response = await self.call(domain="synthetic_weather")
        self.assertNotIn("options", response["data"]["config_entries"][0])
        self.assertEqual(self.reader_secrets, [])

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "Synthetic-Argument-Needle"
        for arguments in ({"query": needle + "\n"}, {"query": "x" * 201}, {"query": ""}, {"query": 7},
                          {"include_options": needle}, {"include_options": "true"}):
            with self.subTest(arguments=list(arguments)):
                rendered = await tool_module.registered_config_entries_tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual((response["error_code"], response["details"]),
                                 (ErrorCode.INVALID_REQUEST.value, {"reason": "invalid_arguments"}))
                self.assertNotIn(needle, rendered)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.reader_secrets, [])

    def test_the_schema_and_description_name_the_new_arguments(self):
        tool = tool_module.registered_config_entries_tool()
        properties = tool.parameters["properties"]
        self.assertIn("query", properties)
        self.assertIn("include_options", properties)
        self.assertNotIn("data, options and unique_id are never", tool.description)
        self.assertIn("include_options adds each entry's options", tool.description)

    def test_the_argument_boundary_is_strict_and_published(self):
        # The search layer refuses these too; the published schema and the
        # argument model are the first boundary and stay closed on their own.
        tool = tool_module.registered_config_entries_tool()
        query = tool.parameters["properties"]["query"]["anyOf"][0]
        self.assertEqual((query["pattern"], query["minLength"], query["maxLength"]),
                         ("^[^\\x00-\\x1f\\x7f]+$", 1, 200))
        self.assertEqual(tool.parameters["properties"]["include_options"]["anyOf"][0],
                         {"type": "boolean"})
        model = tool.fn_metadata.arg_model
        self.assertIs(model.model_validate({"include_options": True}).include_options, True)
        self.assertEqual(model.model_validate({"query": "weather"}).query, "weather")
        for arguments in ({"include_options": "true"}, {"include_options": 1},
                          {"query": "x\n"}, {"query": "x\x7f"}, {"query": 7}):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValidationError):
                    model.model_validate(arguments)


class DeclarationTests(unittest.TestCase):
    def test_the_contract_declares_the_new_filters_and_reason(self):
        contract = contracts.CONFIG_ENTRIES
        self.assertEqual(contract.schema, "config-entry-list-v2")
        filters = {rule.name: rule for rule in contract.filters}
        self.assertFalse(filters["query"].required)
        self.assertTrue(filters["include_options"].boolean)
        self.assertIn("options_unavailable", contract.partial_reasons)
        # No new Core read: the stored options are a mounted file.
        self.assertEqual(contract.reads, ("config_entries", "log_levels", "config_entry_subentries"))

    def test_the_mount_and_the_provider_are_declared(self):
        self.assertEqual(routes.STATIC_TOOL_MOUNTED_SOURCES["list_config_entries"], ("config_files",))
        self.assertEqual(capabilities.capability_for_tool("list_config_entries")["data_providers"],
                         ["direct_ha_api", "mounted_configuration"])


if __name__ == "__main__":
    unittest.main()
