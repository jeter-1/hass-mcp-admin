"""HAMCP-601 (D31(4), Q4): ``list_config_entries include_subentries``.

ha-mcp's ``ha_get_integration`` serves an entry's subentries; this is the
native twin: one ``config_entries/subentries/list`` read with only the
``entry_id`` (Core: admin only), ``subentry_id``, ``subentry_type`` and
``title`` per subentry, never ``data`` or ``unique_id``. A non-admin token
leaves ``subentries`` null with a named reason. Synthetic values only.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import BUDGET, ID_SECRET, SECRET, Base  # noqa: E402
from ha_mcp_engineering.errors import AuthorizationError, GovernanceError, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.governance import helper_options  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402

COMMAND = "config_entries/subentries/list"
ENTRY = "01SYNTHETICENTRYAAAAAAAAAA"
OTHER = "01SYNTHETICENTRYBBBBBBBBBB"
DATA_NEEDLE = "synthetic-subentry-data-needle"
UNIQUE_NEEDLE = "synthetic-subentry-unique-needle"
ENTRY_DATA_NEEDLE = "synthetic-entry-data-needle"
ENTRY_OPTIONS_NEEDLE = "synthetic-entry-options-needle"
ENTRY_UNIQUE_NEEDLE = "synthetic-entry-unique-needle"


def entry(entry_id, **extra):
    row = {"entry_id": entry_id, "domain": "synthetic_integration", "title": f"Synthetic {entry_id[-3:]}",
           "state": "loaded", "reason": None, "disabled_by": None, "source": "user"}
    row.update(extra)
    return row


def subentry(index, **extra):
    row = {"subentry_id": f"sub{index:04d}", "subentry_type": "synthetic_type", "title": f"Synthetic sub {index}",
           "unique_id": UNIQUE_NEEDLE}
    row.update(extra)
    return row


class Subentries(Base):
    def setUp(self):
        super().setUp()
        self.values["config_entries/get"] = [entry(ENTRY), entry(OTHER)]
        self.values["logger/log_info"] = []
        self.values[COMMAND] = [subentry(1), subentry(2)]

    async def run_list(self, **arguments):
        contract = contracts.CONFIG_ENTRIES
        request = contracts.validate_list_arguments(arguments, contract)
        return await service.list_config_entries(request, session_factory=self.factory,
                                                 known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                                 budget=BUDGET)

    def sent(self):
        return [call[1] for call in self.calls if call[0] != "rest" and call[1]["type"] == COMMAND]

    async def test_one_entrys_subentries_are_listed(self):
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        self.assertEqual((reply["total"], reply["completeness"]), (1, "complete"))
        row = reply["config_entries"][0]
        self.assertEqual((row["subentry_count"], row["subentries_truncated"]), (2, False))
        self.assertEqual(row["subentries"], [
            {"subentry_id": "sub0001", "subentry_type": "synthetic_type", "title": "Synthetic sub 1"},
            {"subentry_id": "sub0002", "subentry_type": "synthetic_type", "title": "Synthetic sub 2"}])
        self.assertEqual(self.sent(), [{"type": COMMAND, "entry_id": ENTRY}])

    async def test_subentry_data_and_unique_id_never_reach_the_reply(self):
        # Core's reply carries no ``data``; one that did is drift and is never echoed.
        self.values[COMMAND][0]["data"] = {"token": DATA_NEEDLE}
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        self.assertIn("field_drift", reply["partial_reasons"])
        text = json.dumps(reply)
        for needle in (DATA_NEEDLE, UNIQUE_NEEDLE, "unique_id"):
            self.assertNotIn(needle, text)

    async def test_plain_string_data_never_reaches_the_reply_from_a_subentry_or_its_entry(self):
        # Needles under non-secret-looking keys: only the projection's key list keeps them out,
        # not the secret scrubber (R1-01).
        self.values["config_entries/get"] = [
            entry(ENTRY, data={"note": ENTRY_DATA_NEEDLE}, options={"note": ENTRY_OPTIONS_NEEDLE},
                  unique_id=ENTRY_UNIQUE_NEEDLE)]
        self.values[COMMAND] = [subentry(1, data={"note": DATA_NEEDLE}), subentry(2)]
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        text = json.dumps(reply)
        for needle in (DATA_NEEDLE, UNIQUE_NEEDLE, ENTRY_DATA_NEEDLE, ENTRY_OPTIONS_NEEDLE, ENTRY_UNIQUE_NEEDLE):
            self.assertNotIn(needle, text)
        row = reply["config_entries"][0]
        for key in ("data", "options", "unique_id"):
            self.assertNotIn(key, row)
        for item in row["subentries"]:
            self.assertEqual(sorted(item), ["subentry_id", "subentry_type", "title"])

    async def test_the_default_listing_sends_no_subentries_command_and_adds_no_fields(self):
        reply = await self.run_list()
        self.assertEqual(self.sent(), [])
        for row in reply["config_entries"]:
            self.assertNotIn("subentries", row)
        reply = await self.run_list(entry_id=ENTRY)
        self.assertEqual((self.sent(), [row["entry_id"] for row in reply["config_entries"]]), ([], [ENTRY]))
        self.assertNotIn("subentries", reply["config_entries"][0])

    async def test_include_subentries_without_an_entry_id_is_refused_before_any_read(self):
        for arguments in ({"include_subentries": True}, {"domain": "synthetic_integration", "include_subentries": True}):
            with self.subTest(arguments=arguments), self.assertRaises(GovernanceError) as error:
                await self.run_list(**arguments)
            self.assertRefused("invalid_arguments", error)
        self.assertEqual(self.calls, [])

    async def test_include_subentries_false_is_the_default_listing(self):
        await self.run_list(entry_id=ENTRY, include_subentries=False)
        self.assertEqual(self.sent(), [])

    async def test_an_entry_id_outside_the_grammar_is_refused_before_any_dispatch(self):
        for bad in ("", "x" * 65, "bad id", "a/b", "../x", "id;drop"):
            with self.subTest(bad=bad), self.assertRaises(GovernanceError):
                await self.run_list(entry_id=bad, include_subentries=True)
        self.assertEqual(self.calls, [])

    async def test_an_entry_that_does_not_exist_sends_no_subentries_command(self):
        reply = await self.run_list(entry_id="01SYNTHETICMISSINGAAAAAAAA", include_subentries=True)
        self.assertEqual((reply["total"], self.sent()), (0, []))

    async def test_a_non_admin_token_degrades_to_null_with_a_named_reason(self):
        self.values[COMMAND] = AuthorizationError("forbidden")
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        self.assertEqual(reply["completeness"], "partial")
        self.assertIn("subentries_unavailable", reply["partial_reasons"])
        row = reply["config_entries"][0]
        self.assertEqual((row["subentry_count"], row["subentries"], row["subentries_truncated"]),
                         (None, None, None))
        self.assertEqual(row["state"], "loaded")

    async def test_a_command_failure_degrades_the_same_way(self):
        self.values[COMMAND] = HomeAssistantApiError("synthetic failure")
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        self.assertIn("subentries_unavailable", reply["partial_reasons"])
        self.assertIsNone(reply["config_entries"][0]["subentries"])

    async def test_a_reply_that_is_not_a_list_degrades(self):
        self.values[COMMAND] = {"subentries": []}
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        self.assertIn("subentries_unavailable", reply["partial_reasons"])

    async def test_an_empty_list_is_a_complete_empty_result(self):
        self.values[COMMAND] = []
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        row = reply["config_entries"][0]
        self.assertEqual((reply["completeness"], row["subentry_count"], row["subentries"]), ("complete", 0, []))

    async def test_malformed_rows_are_dropped_named_and_counted(self):
        self.values[COMMAND] = [subentry(1), "not a mapping", subentry(3, title=7), subentry(4, subentry_id=None),
                               subentry(5, subentry_type="t" * 65), subentry(6, title="t" * 257)]
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        row = reply["config_entries"][0]
        self.assertEqual(reply["completeness"], "partial")
        self.assertIn("field_drift", reply["partial_reasons"])
        self.assertEqual(row["subentry_count"], 6)
        self.assertIn("subentries", row["invalid_fields"])
        self.assertEqual([item["subentry_id"] for item in row["subentries"]], ["sub0001", "sub0003", "sub0005", "sub0006"])
        self.assertIsNone(row["subentries"][1]["title"])
        self.assertIsNone(row["subentries"][3]["title"])

    async def test_the_id_and_type_bounds_are_sixty_four_characters_exactly(self):
        # R1-02: a 64-character id or type is kept; a 65-character id drops the row, a 65-character
        # type becomes null and keeps the row.
        self.values[COMMAND] = [subentry(1, subentry_id="i" * 64, subentry_type="t" * 64),
                               subentry(2, subentry_id="i" * 65),
                               subentry(3, subentry_type="t" * 65)]
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        row = reply["config_entries"][0]
        self.assertEqual(row["subentry_count"], 3)
        self.assertEqual([item["subentry_id"] for item in row["subentries"]], ["i" * 64, "sub0003"])
        self.assertEqual([item["subentry_type"] for item in row["subentries"]], ["t" * 64, None])
        self.assertEqual(row["subentries"][1]["title"], "Synthetic sub 3")
        self.assertIn("subentries", row["invalid_fields"])
        self.assertNotIn("i" * 65, json.dumps(reply))

    async def test_a_key_outside_cores_four_is_drift(self):
        self.values[COMMAND] = [subentry(1, synthetic_extra="x")]
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        self.assertIn("field_drift", reply["partial_reasons"])
        self.assertNotIn("synthetic_extra", json.dumps(reply))

    async def test_more_than_the_cap_is_truncated_and_named(self):
        self.values[COMMAND] = [subentry(index) for index in range(contracts.MAX_SUBENTRIES + 5)]
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        row = reply["config_entries"][0]
        self.assertEqual((row["subentry_count"], len(row["subentries"]), row["subentries_truncated"]),
                         (contracts.MAX_SUBENTRIES + 5, contracts.MAX_SUBENTRIES, True))
        self.assertIn("member_list_truncated", reply["partial_reasons"])

    async def test_the_worst_case_row_fits_the_page_whole(self):
        long_text = {"subentry_id": "s" * 64, "subentry_type": "t" * 64, "title": "x" * 256}
        self.values[COMMAND] = [subentry(index, **long_text) for index in range(contracts.MAX_SUBENTRIES)]
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        row = reply["config_entries"][0]
        self.assertEqual((reply["returned"], len(row["subentries"]), row["subentries_truncated"]),
                         (1, contracts.MAX_SUBENTRIES, False))
        self.assertLess(len(json.dumps(reply, separators=(",", ":"))), BUDGET)
        self.assertNotIn("omitted_ids", reply)

    async def test_a_secret_in_a_subentry_title_is_withheld(self):
        self.values[COMMAND] = [subentry(1, title=f"label {SECRET}")]
        reply = await self.run_list(entry_id=ENTRY, include_subentries=True)
        self.assertNotIn(SECRET, json.dumps(reply))

    async def test_a_core_dispatch_refusal_is_a_closed_refusal(self):
        self.authorized = False
        with self.assertRaises(GovernanceError):
            await self.run_list(entry_id=ENTRY, include_subentries=True)


class Boundaries(unittest.TestCase):
    def test_the_entry_id_grammar_is_the_helper_options_one(self):
        self.assertEqual(core.CONFIG_ENTRY_ID.pattern, helper_options.ENTRY_ID_PATTERN.pattern)

    def test_the_payload_is_the_command_and_the_entry_id_only(self):
        self.assertEqual(core.config_entry_subentries_payload(ENTRY), {"type": COMMAND, "entry_id": ENTRY})
        for bad in ("", "a b", "x" * 65, None, 7):
            with self.subTest(bad=bad), self.assertRaises(Exception):
                core.config_entry_subentries_payload(bad)

    def test_the_read_is_declared_once_as_a_non_write_websocket_command(self):
        read = core.READS["config_entry_subentries"]
        self.assertEqual((read.transport, read.command, read.shape), ("websocket", COMMAND, "subentry_rows"))

    def test_only_the_list_config_entries_contract_may_use_the_read(self):
        users = [name for name, contract in vars(contracts).items()
                 if isinstance(contract, contracts.ListContract) and "config_entry_subentries" in contract.reads]
        self.assertEqual(users, ["CONFIG_ENTRIES"])

    def test_the_helper_options_family_still_never_sends_the_command(self):
        self.assertIn(COMMAND, helper_options.NEVER_SENT)


if __name__ == "__main__":
    unittest.main()
