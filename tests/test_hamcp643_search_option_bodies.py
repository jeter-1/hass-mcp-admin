"""HAMCP-643 part (b): ``ha_search`` flow-helper option bodies, end to end over
the real stored-options reader.

Release 2.16.0 (Builder D, the hardening layer over the native flow-helper
rows). The unit tests of ``flow_helpers`` feed it hand-built ``StoredOptions``;
these tests run the whole path instead: a synthetic
``.storage/core.config_entries`` on a temporary mount, the real
``options_reader.read_entry_options`` with the search runtime's secrets bound,
and ``engine.search`` over the synthetic Core transport. They pin two things
the unit tests cannot:

* a value the reader withholds (a denied key, a known secret, a cap-cut string,
  an entry omitted for size) never matches a query and is never echoed, in any
  field of the reply; and
* the stored file is read once per helper search (never per entry, never for a
  search without helpers).

Everything is synthetic and offline. The reader's disclosed key-name limits
(HAMCP-643 D64: digit-joined keys such as ``password1`` and a denied word under
five encoding layers are not withheld) are NOT asserted either way here.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.native_reads import options_reader as reader  # noqa: E402
from tests.test_hamcp481_native_search_engine import World, reasons_of  # noqa: E402
from tests.test_hamcp643_options_reader import entry, envelope, prose  # noqa: E402

NEEDLE = "synthetic-643b-visible-needle"
DENIED_KEY_VALUE = "synthetic-643b-denied-key-value"
# Neutral text: no denied word, so only the known-secret screen can withhold it.
KNOWN_SECRET = "zq-643b-known-xyzzy-value"
DATA_VALUE = "synthetic-643b-entry-data-value"
CUT_TAIL = "synthetic-643b-beyond-the-cap-needle"
OMITTED_VALUE = "synthetic-643b-omitted-entry-needle"
DENIED_KEYS = ("api_key", "password", "token")
NUMBER = "7391642"  # a stored numeric option; a query of this text must never confirm it


def core_entry(entry_id, domain="template", title="Synthetic"):
    return {"entry_id": entry_id, "domain": domain, "title": title, "state": "loaded"}


class StoredFileWorld(World):
    """``World`` whose options reader is the real one over a temporary mount."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory(prefix="hamcp643b-")
        self.addCleanup(tmp.cleanup)
        self.mount = Path(tmp.name)
        patcher = patch.object(reader, "_BASES", ((os.fspath(self.mount), "mount_config"),))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.secrets = (KNOWN_SECRET,)
        self.reader_calls: list = []
        self.reader_threads: list = []
        self.options_reader = self.counted_read

    def counted_read(self):
        self.reader_calls.append(1)
        self.reader_threads.append(threading.get_ident())
        return reader.read_entry_options(self.secrets)

    def store(self, *items):
        """Write the stored file; each item is ``(entry_id, domain, options)``
        or a ready entry dict."""

        entries = [item if isinstance(item, dict) else entry(item[0], item[1], options=item[2])
                   for item in items]
        storage = self.mount / ".storage"
        storage.mkdir(exist_ok=True)
        (storage / "core.config_entries").write_bytes(json.dumps(envelope(entries)).encode())

    def set_entries(self, *entries):
        self.values["config_entries/get"] = list(entries)

    def helpers(self, result):
        return [row for row in result["helpers"] if "entry_id" in row]

    async def search_helpers(self, query, *, exact=True, **extra):
        return await self.go(query=query, search_types=["helper"], exact_match=exact, **extra)

    def assert_not_echoed(self, result, *values):
        # The reply repeats the caller's own query; every other field must not carry the value.
        text = json.dumps({key: item for key, item in result.items() if key != "query"},
                          ensure_ascii=True)
        for value in values:
            self.assertNotIn(value, text, value)


class MatchesAreScreenedValuesOnly(StoredFileWorld):
    async def test_a_visible_stored_option_matches_and_is_not_echoed(self):
        self.set_entries(core_entry("t1", title="Alpha"), core_entry("t2", title="Beta"))
        self.store(("t1", "template", {"state": NEEDLE}), ("t2", "template", {"state": "other"}))
        result = await self.search_helpers(NEEDLE)
        rows = self.helpers(result)
        self.assertEqual([(r["entry_id"], r["match_in_config"], r["match_in_name"]) for r in rows],
                         [("t1", True, False)])
        self.assertEqual(reasons_of(result), {})
        self.assert_not_echoed(result, NEEDLE)

    async def test_a_value_under_a_withheld_key_never_matches_and_is_not_echoed(self):
        self.set_entries(core_entry("t1", title="Alpha"))
        self.store(("t1", "template", {key: f"{DENIED_KEY_VALUE}-{key}" for key in DENIED_KEYS}
                    | {"mode": NEEDLE}))
        for key in DENIED_KEYS:
            result = await self.search_helpers(f"{DENIED_KEY_VALUE}-{key}")
            self.assertEqual(self.helpers(result), [], key)
            self.assert_not_echoed(result, DENIED_KEY_VALUE)
        # The visible sibling of the withheld keys is still found.
        found = await self.search_helpers(NEEDLE)
        self.assertEqual([r["entry_id"] for r in self.helpers(found)], ["t1"])
        self.assert_not_echoed(found, DENIED_KEY_VALUE, NEEDLE)

    async def test_a_value_equal_to_a_known_secret_never_matches_under_any_key(self):
        self.set_entries(core_entry("t1", title="Alpha"), core_entry("t2", title="Beta"))
        self.store(("t1", "template", {"label": KNOWN_SECRET}),
                   ("t2", "template", {"nested": {"deeper": [KNOWN_SECRET]}}))
        for query in (KNOWN_SECRET, KNOWN_SECRET[:24]):
            result = await self.search_helpers(query)
            self.assertEqual(self.helpers(result), [], query)
            self.assert_not_echoed(result, KNOWN_SECRET)

    async def test_the_same_value_is_found_when_it_is_not_a_known_secret(self):
        # Control for the test above: only the known-secret screen hides this value.
        self.set_entries(core_entry("t1", title="Alpha"))
        self.store(("t1", "template", {"label": KNOWN_SECRET}))
        self.secrets = ()
        result = await self.search_helpers(KNOWN_SECRET)
        self.assertEqual([r["entry_id"] for r in self.helpers(result)], ["t1"])

    async def test_the_withheld_sentinel_text_is_not_searchable(self):
        self.set_entries(core_entry("t1", title="Alpha"))
        self.store(("t1", "template", {"password": DENIED_KEY_VALUE}))
        for query in ("withheld", "WITHHELD", "Withheld"):
            result = await self.search_helpers(query, exact=False)
            self.assertEqual(self.helpers(result), [], query)

    async def test_the_entry_data_never_matches_or_echoes(self):
        self.set_entries(core_entry("t1", title="Alpha"))
        self.store(entry("t1", "template", options={"state": "plain"},
                         data={"host": DATA_VALUE, "mode": DATA_VALUE}, title=DATA_VALUE,
                         unique_id=DATA_VALUE))
        result = await self.search_helpers(DATA_VALUE)
        self.assertEqual(self.helpers(result), [])
        self.assert_not_echoed(result, DATA_VALUE)

    async def test_a_string_cut_by_the_cap_is_never_matched_beyond_the_cut(self):
        self.set_entries(core_entry("t1", title="Alpha"))
        self.store(("t1", "template",
                    {"note": prose(reader.MAX_STRING + 200) + CUT_TAIL, "mode": NEEDLE}))
        result = await self.search_helpers(CUT_TAIL)
        self.assertEqual(self.helpers(result), [])
        self.assert_not_echoed(result, CUT_TAIL)
        found = await self.search_helpers("alpha")
        row = self.helpers(found)[0]
        self.assertEqual((row["entry_id"], row["match_in_config"]), ("t1", False))
        self.assert_not_echoed(found, CUT_TAIL)
        # A cut tree is not a read body: the entry is disclosed, not silently searched.
        self.assertEqual(reasons_of(found), {("not_searched", "helper", "body_not_read"): 1})

    async def test_a_cut_tree_is_not_scored_even_for_its_visible_options(self):
        # Only a usable (uncut) tree is scored: the option kept before the cut
        # does not match either, and the entry is disclosed (Cursor r1 R1-02 on #682).
        self.set_entries(core_entry("t1", title="Alpha"), core_entry("t2", title="Beta"))
        self.store(("t1", "template",
                    {"note": prose(reader.MAX_STRING + 200) + CUT_TAIL, "mode": NEEDLE}),
                   ("t2", "template", {"mode": NEEDLE}))
        result = await self.search_helpers(NEEDLE)
        self.assertEqual([r["entry_id"] for r in self.helpers(result)], ["t2"])
        self.assertEqual(reasons_of(result), {("not_searched", "helper", "body_not_read"): 1})

    async def test_an_entry_omitted_for_size_never_matches_and_is_disclosed(self):
        self.set_entries(core_entry("t1", title="Alpha"), core_entry("t2", title="Beta"))
        big = {f"key{index}": prose(900, f"{OMITTED_VALUE} ") for index in range(60)}
        self.store(("t1", "template", big), ("t2", "template", {"mode": NEEDLE}))
        result = await self.search_helpers(OMITTED_VALUE)
        self.assertEqual(self.helpers(result), [])
        self.assert_not_echoed(result, OMITTED_VALUE)
        named = await self.search_helpers("alpha")
        self.assertEqual([(r["entry_id"], r["match_in_config"]) for r in self.helpers(named)],
                         [("t1", False)])
        self.assertEqual(reasons_of(named), {("not_searched", "helper", "body_not_read"): 1})
        self.assert_not_echoed(named, OMITTED_VALUE)
        # The unaffected entry is still searched.
        other = await self.search_helpers(NEEDLE)
        self.assertEqual([r["entry_id"] for r in self.helpers(other)], ["t2"])

    async def test_an_entry_missing_from_the_file_is_name_only_and_disclosed(self):
        self.set_entries(core_entry("t1", title="Alpha"), core_entry("t9", title="Alpha nine"))
        self.store(("t1", "template", {"mode": NEEDLE}))
        result = await self.search_helpers("alpha")
        self.assertEqual({r["entry_id"]: r["match_in_config"] for r in self.helpers(result)},
                         {"t1": False, "t9": False})
        self.assertEqual(reasons_of(result), {("not_searched", "helper", "body_not_read"): 1})

    async def test_a_domain_the_file_disagrees_on_is_not_matched(self):
        self.set_entries(core_entry("t1", "template", "Alpha"))
        self.store(("t1", "group", {"mode": NEEDLE}))
        result = await self.search_helpers(NEEDLE)
        self.assertEqual(self.helpers(result), [])


class FailedReadsStayNameOnly(StoredFileWorld):
    async def test_every_failed_read_cause_keeps_name_rows_and_never_matches(self):
        self.set_entries(core_entry("t1", title="Alpha"))
        # No file at all.
        result = await self.search_helpers("alpha")
        self.assertEqual(reasons_of(result), {("not_searched", "helper", "body_source_failed"): None})
        self.assertEqual([(r["entry_id"], r["match_in_config"]) for r in self.helpers(result)],
                         [("t1", False)])
        # Unparseable, a storage version below the supported minor, and a wrong shape.
        storage = self.mount / ".storage"
        storage.mkdir(exist_ok=True)
        stored = [entry("t1", "template", options={"mode": NEEDLE})]
        for raw in (b"{not json", json.dumps(envelope(stored, minor=1)).encode(), b"[]"):
            (storage / "core.config_entries").write_bytes(raw)
            for query in ("alpha", NEEDLE):
                result = await self.search_helpers(query)
                self.assertEqual(reasons_of(result),
                                 {("not_searched", "helper", "body_source_failed"): None})
                self.assertTrue(all(r["match_in_config"] is False for r in self.helpers(result)))
                self.assert_not_echoed(result, NEEDLE)
            self.assertEqual(self.helpers(await self.search_helpers(NEEDLE)), [])

    async def test_a_reader_that_raises_is_a_failed_read_without_leaking_the_error(self):
        self.set_entries(core_entry("t1", title="Alpha"))

        def boom():
            self.reader_calls.append(1)
            raise RuntimeError("synthetic-643b-reader-failure")

        self.options_reader = boom
        result = await self.search_helpers("alpha")
        self.assertEqual(reasons_of(result), {("not_searched", "helper", "body_source_failed"): None})
        self.assert_not_echoed(result, "synthetic-643b-reader-failure")


class NumericQueriesNeverConfirmStoredOptions(StoredFileWorld):
    """A numeric (or, fuzzy, digit-token) query could confirm an unscrubbed
    numeric secret by matching a stored number, so no option text is matched;
    the bucket says so with ``body_numeric_query`` (HAMCP-501 W6 F1)."""

    NUMERIC_CODE = ("not_searched", "helper", "body_numeric_query")

    def seed(self):
        self.set_entries(core_entry("t1", title="Alpha"), core_entry("t2", title="Beta"))
        self.store(("t1", "template", {"offset": int(NUMBER), "label": f"v{NUMBER}"}),
                   ("t2", "template", {"mode": NEEDLE}))

    async def test_an_exact_numeric_query_never_matches_a_stored_number_and_is_disclosed(self):
        self.seed()
        result = await self.search_helpers(NUMBER)
        self.assertEqual(self.helpers(result), [])
        self.assertEqual(reasons_of(result), {self.NUMERIC_CODE: None})
        self.assertTrue(result["partial"])
        self.assert_not_echoed(result, NUMBER)

    async def test_a_fuzzy_query_with_a_digit_token_never_matches_a_stored_number(self):
        self.seed()
        result = await self.search_helpers(f"offset {NUMBER}", exact=False)
        self.assertEqual(self.helpers(result), [])
        self.assertEqual(reasons_of(result), {self.NUMERIC_CODE: None})
        self.assert_not_echoed(result, f"v{NUMBER}", NUMBER)

    async def test_a_numeric_query_still_matches_a_name_and_counts_no_unread_bodies(self):
        self.set_entries(core_entry("t1", title=f"Pump {NUMBER}"))
        self.store(("t1", "template", {"offset": int(NUMBER)}))
        result = await self.search_helpers(NUMBER, exact=False)
        rows = self.helpers(result)
        self.assertEqual([(r["entry_id"], r["match_in_name"], r["match_in_config"]) for r in rows],
                         [("t1", True, False)])
        # Options were never matched, so no body_not_read is counted for them.
        self.assertEqual(reasons_of(result), {self.NUMERIC_CODE: None})

    async def test_a_non_numeric_query_over_the_same_entries_still_reads_options(self):
        # Control: the guard is the numeric query's, not a general loss of option matching.
        self.seed()
        result = await self.search_helpers(NEEDLE)
        self.assertEqual([r["entry_id"] for r in self.helpers(result)], ["t2"])
        self.assertEqual(reasons_of(result), {})


class FieldsWithheldCountsAKeptFlowRow(StoredFileWorld):
    async def test_a_kept_flow_row_counts_options_withheld_once(self):
        self.set_entries(core_entry("t1", title="Alpha"), core_entry("t2", title="Alpha two"))
        self.store(("t1", "template", {"mode": NEEDLE}), ("t2", "template", {"mode": NEEDLE}))
        kept = await self.search_helpers(NEEDLE)
        self.assertEqual(len(self.helpers(kept)), 2)
        self.assertEqual(kept["fields_withheld"], 1)  # a name, not a row count
        none = await self.search_helpers("synthetic-643b-no-such-text")
        self.assertEqual((self.helpers(none), none["fields_withheld"]), ([], 0))


class TheStoredFileIsReadOncePerHelperSearch(StoredFileWorld):
    def many(self, count):
        ids = [f"t{index}" for index in range(count)]
        self.set_entries(*(core_entry(entry_id, title=f"Alpha {entry_id}") for entry_id in ids))
        self.store(*((entry_id, "template", {"mode": NEEDLE}) for entry_id in ids))
        return ids

    async def test_one_read_for_any_number_of_entries_and_matches(self):
        ids = self.many(12)
        result = await self.search_helpers(NEEDLE, limit=50)
        self.assertEqual(sorted(r["entry_id"] for r in self.helpers(result)), sorted(ids))
        self.assertEqual(len(self.reader_calls), 1)

    async def test_a_name_match_over_many_entries_is_still_one_read(self):
        self.many(12)
        await self.search_helpers("alpha")
        self.assertEqual(len(self.reader_calls), 1)

    async def test_paging_one_call_does_not_read_again_but_each_call_reads_once(self):
        self.many(12)
        await self.search_helpers(NEEDLE, limit=5, offset=0)
        self.assertEqual(len(self.reader_calls), 1)
        await self.search_helpers(NEEDLE, limit=5, offset=5)
        self.assertEqual(len(self.reader_calls), 2)

    async def test_a_search_without_helpers_never_reads_the_file(self):
        self.many(3)
        await self.go(query="alpha", search_types=["automation"])
        await self.go(query="alpha", search_types=["script", "scene"])
        self.assertEqual(self.reader_calls, [])

    async def test_the_default_search_types_read_once(self):
        self.many(3)
        await self.go(query="alpha")
        # Exactly one: a default search asks for helpers, so it must still read options.
        self.assertEqual(len(self.reader_calls), 1)

    async def test_the_read_runs_off_the_event_loop_thread(self):
        self.many(1)
        main = threading.get_ident()
        await self.search_helpers(NEEDLE)
        self.assertEqual(len(self.reader_threads), 1)
        self.assertNotEqual(self.reader_threads[0], main)


class TheSearchRuntimeBindsItsSecretsIntoTheRead(StoredFileWorld):
    async def test_the_tool_runtime_reader_withholds_a_known_secret_value(self):
        from ha_mcp_engineering.tools import search as search_tool

        runtime = search_tool.SearchRuntime()
        runtime.known_secrets = (KNOWN_SECRET,)
        self.store(("t1", "template", {"label": KNOWN_SECRET, "mode": NEEDLE}))
        read = runtime.options_reader()()
        stored = read.entries["t1"]
        self.assertEqual(stored.redacted, 1)
        self.assertIs(stored.options["label"], reader.WITHHELD)
        self.assertEqual(stored.options["mode"], NEEDLE)
        self.assertNotIn(KNOWN_SECRET, repr(read))
