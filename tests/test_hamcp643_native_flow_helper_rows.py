"""HAMCP-643: flow-helper search rows come from the native ``config_entries``
Core read, and nothing in native search reaches ha-mcp for them.

Release 2.16.0 (build-reads block, Builder B). Synthetic values only; nothing
is contacted. The class tests pin what a row carries, what it cannot carry, and
every disclosure the search makes about a flow helper's options body, which
native search reads only from the screened stored options (D29 method A,
``native_reads.options_reader``) and never through an options flow.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import threading
from types import MappingProxyType
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"

from ha_mcp_engineering.native_reads.options_reader import (  # noqa: E402
    WITHHELD, OptionsRead, StoredOptions)
from ha_mcp_engineering.search import configs, core_contracts as c, engine, flow_helpers  # noqa: E402
from ha_mcp_engineering.search.core_reads import INVALID, ReadResult  # noqa: E402
from ha_mcp_engineering.search.reply import Reasons  # noqa: E402

ENTRY_SECRET = "synthetic-643-entry-secret-needle"
# Digit-free on purpose: a fuzzy query with a digit token is the numeric-query guard.
OPTIONS_NEEDLE = "synthetic-options-needle-alpha"


def source(relative):
    return (PACKAGE / relative).read_text(encoding="utf-8")


def entry(domain="template", title="Synthetic helper", **extra):
    return {"domain": domain, "title": title, "state": "loaded", **extra}


def result(entries, *, status=c.COMPLETE, dropped=0):
    return ReadResult("config_entries", status, value=MappingProxyType(dict(entries)), dropped=dropped)


def stored(entry_id="a", domain="template", options=None, *, omitted=False, truncated=False):
    return StoredOptions(entry_id, domain, False, False, None if omitted else (options or {}),
                         omitted, truncated, 0)


def options_read(*items, status="read"):
    return OptionsRead(status, None if status == "read" else "storage_unreadable", 5, 0.0,
                       "synthetic", MappingProxyType({i.entry_id: i for i in items}), 0)


def rows(entries, query="synthetic", exact=False, options=None, **kwargs):
    reasons = Reasons()
    found = flow_helpers.search_rows(result(entries, **kwargs), options, query=query,
                                     exact_match=exact, reasons=reasons)
    return found, reasons.entries()


def codes(reasons):
    """The reasons other than the fixed scope disclosure, which every helper
    search carries (``ScopeDisclosure`` pins it)."""

    found = {(r["reason"], r["search_type"], r["code"]): r["count"] for r in reasons}
    found.pop(flow_helpers.SCOPE_DISCLOSURE, None)
    return found


def request(*types):
    return configs.ConfigRequest("synthetic", False, tuple(types), 10, 0)


class ProjectEntry(unittest.TestCase):
    def test_a_row_carries_only_the_admitted_keys_and_no_body(self):
        row = flow_helpers.project_entry(
            {"entry_id": "e1", "domain": "template", "title": "Synthetic helper",
             "options": {"state": OPTIONS_NEEDLE}, "data": {"token": ENTRY_SECRET}},
            stored("e1", options={"state": OPTIONS_NEEDLE, "note": "synthetic"}), query="synthetic")
        self.assertEqual(set(row), {"entry_id", "helper_type", "name", "score", "match_in_name",
                                    "match_in_config", "match_in_references"})
        self.assertEqual((row["entry_id"], row["helper_type"], row["name"]),
                         ("e1", "template", "Synthetic helper"))
        self.assertNotIn(OPTIONS_NEEDLE, repr(row))
        self.assertNotIn(ENTRY_SECRET, repr(row))

    def test_a_row_matches_by_name_only(self):
        row = flow_helpers.project_entry(
            {"entry_id": "e1", "domain": "group", "title": "Synthetic"}, query="synthetic")
        self.assertIs(row["match_in_name"], True)
        self.assertIs(row["match_in_config"], False)
        self.assertIs(row["match_in_references"], False)
        self.assertIsInstance(row["score"], (int, float))

    def test_a_query_that_misses_the_title_gives_no_row(self):
        self.assertIsNone(flow_helpers.project_entry(
            {"entry_id": "e1", "domain": "template", "title": "Kitchen"}, query="garage"))

    def test_a_screened_options_value_matches_and_the_row_says_so(self):
        row = flow_helpers.project_entry(
            {"entry_id": "e1", "domain": "template", "title": "Kitchen"},
            stored("e1", options={"state": OPTIONS_NEEDLE}), query=OPTIONS_NEEDLE)
        self.assertIsNotNone(row)
        self.assertIs(row["match_in_config"], True)
        self.assertIs(row["match_in_name"], False)
        self.assertNotIn(OPTIONS_NEEDLE, repr(row))

    def test_the_options_body_is_never_matched_without_an_options_read(self):
        self.assertIsNone(flow_helpers.project_entry(
            {"entry_id": "e1", "domain": "template", "title": "Kitchen",
             "options": {"state": OPTIONS_NEEDLE}}, query=OPTIONS_NEEDLE))

    def test_a_withheld_value_never_matches_and_its_sentinel_text_is_not_searchable(self):
        # The screen replaced the secret with ``WITHHELD``; neither the secret
        # (gone) nor the sentinel's own text may match.
        options = stored("e1", options={"api_key": WITHHELD, "mode": "synthetic-visible"})
        for query in ("withheld", "WITHHELD"):
            self.assertIsNone(flow_helpers.project_entry(
                {"entry_id": "e1", "domain": "template", "title": "Kitchen"}, options,
                query=query), query)
        row = flow_helpers.project_entry(
            {"entry_id": "e1", "domain": "template", "title": "Kitchen"}, options,
            query="synthetic-visible")
        self.assertIs(row["match_in_config"], True)

    def test_omitted_or_other_domain_options_never_match(self):
        entry_ = {"entry_id": "e1", "domain": "template", "title": "Kitchen"}
        for options in (stored("e1", options={"s": OPTIONS_NEEDLE}, omitted=True),
                        stored("e1", "group", {"s": OPTIONS_NEEDLE})):
            self.assertIsNone(flow_helpers.project_entry(entry_, options, query=OPTIONS_NEEDLE))

    def test_a_withheld_node_inside_a_list_never_matches(self):
        options = stored("e1", options={"keys": [WITHHELD, "synthetic-visible"]})
        item = {"entry_id": "e1", "domain": "template", "title": "Kitchen"}
        self.assertIsNone(flow_helpers.project_entry(item, options, query="withheld"))
        self.assertIs(flow_helpers.project_entry(
            item, options, query="synthetic-visible")["match_in_config"], True)

    def test_an_omitted_entry_never_matches_even_if_it_carries_a_tree(self):
        # Defence in depth: ``omitted`` alone refuses the options, whatever the tree holds.
        options = StoredOptions("e1", "template", False, False, {"s": OPTIONS_NEEDLE}, True, False, 0)
        self.assertIsNone(flow_helpers.project_entry(
            {"entry_id": "e1", "domain": "template", "title": "Kitchen"}, options,
            query=OPTIONS_NEEDLE))

    def test_exact_mode_does_not_fuzzy_match_the_options(self):
        item = {"entry_id": "e1", "domain": "template", "title": "Kitchen"}
        options = stored("e1", options={"mode": "abcdefgh"})
        self.assertIs(flow_helpers.project_entry(
            item, options, query="abcdefgx")["match_in_config"], True)
        self.assertIsNone(flow_helpers.project_entry(
            item, options, query="abcdefgx", exact_match=True))

    def test_exact_match_is_a_substring_and_fuzzy_is_not_required(self):
        item = {"entry_id": "e1", "domain": "template", "title": "Synthetic helper"}
        self.assertEqual(flow_helpers.project_entry(item, query="synthetic", exact_match=True)["score"], 100)
        # A separator-normalized form matches only in fuzzy mode.
        self.assertIsNone(flow_helpers.project_entry(item, query="synthetic_helper", exact_match=True))
        self.assertEqual(flow_helpers.project_entry(item, query="synthetic_helper")["score"], 100)

    def test_a_title_that_is_not_a_string_gives_no_row_even_when_it_would_match(self):
        # ``name_tier`` scores a list or bytes title as a match, so the type
        # gate in ``project_entry`` is what keeps a non-string ``name`` out.
        for title, query in ((["synthetic"], "synthetic"), (b"synthetic", "synthetic"),
                             ({"synthetic": 1}, "synthetic"), (5, "")):
            self.assertIsNone(flow_helpers.project_entry(
                {"entry_id": "e1", "domain": "template", "title": title}, query=query), title)

    def test_a_domain_outside_the_flow_helper_set_is_ignored(self):
        for domain in ("hue", "mqtt", "input_boolean", "esphome"):
            self.assertIsNone(flow_helpers.project_entry(
                {"entry_id": "e1", "domain": domain, "title": "Synthetic"}, query="synthetic"), domain)

    def test_every_flow_helper_domain_projects(self):
        self.assertEqual(len(flow_helpers.FLOW_HELPER_DOMAINS), 17)
        for domain in sorted(flow_helpers.FLOW_HELPER_DOMAINS):
            row = flow_helpers.project_entry(
                {"entry_id": "e1", "domain": domain, "title": "Synthetic"}, query="synthetic")
            self.assertEqual(row["helper_type"], domain)

    def test_unusable_fields_give_no_row(self):
        for bad in ({"entry_id": "", "domain": "template", "title": "Synthetic"},
                    {"entry_id": 1, "domain": "template", "title": "Synthetic"},
                    {"entry_id": "e1", "domain": 1, "title": "Synthetic"},
                    {"entry_id": "e1", "domain": "template", "title": ""},
                    {"entry_id": "e1", "domain": "template", "title": None},
                    {"entry_id": "e1", "domain": "template"}, None, "e1", []):
            self.assertIsNone(flow_helpers.project_entry(bad, query="synthetic"), bad)


class SearchRows(unittest.TestCase):
    def test_without_an_options_read_every_helper_entry_is_body_not_read(self):
        found, reasons = rows({"b": entry(title="Synthetic b"), "a": entry("group", "Synthetic a"),
                               "z": entry("hue", "Synthetic hue")})
        self.assertEqual([r["entry_id"] for r, _ in found], ["a", "b"])
        self.assertEqual([body for _, body in found], [False, False])
        self.assertEqual(codes(reasons), {("not_searched", "helper", "body_not_read"): 2})

    def test_every_flow_helper_entry_is_counted_not_only_the_matches(self):
        found, reasons = rows({"a": entry(title="Synthetic"), "b": entry(title="Other")})
        self.assertEqual(len(found), 1)
        self.assertEqual(codes(reasons)[("not_searched", "helper", "body_not_read")], 2)

    def test_no_flow_helper_entry_discloses_nothing(self):
        found, reasons = rows({"a": entry("hue", "Synthetic")})
        self.assertEqual((found, codes(reasons)), ([], {}))

    def test_an_options_match_is_a_row_with_the_body_read_and_no_disclosure(self):
        found, reasons = rows({"a": entry(title="Kitchen")}, query=OPTIONS_NEEDLE,
                              options=options_read(stored("a", options={"x": OPTIONS_NEEDLE})))
        self.assertEqual([(r["entry_id"], r["match_in_config"], body) for r, body in found],
                         [("a", True, True)])
        self.assertEqual(codes(reasons), {})
        self.assertNotIn(OPTIONS_NEEDLE, repr(found))

    def test_a_withheld_option_value_is_not_a_match(self):
        found, reasons = rows({"a": entry(title="Kitchen")}, query="secret-ish",
                              options=options_read(stored("a", options={"password": WITHHELD})))
        self.assertEqual(found, [])
        self.assertEqual(codes(reasons), {})

    def test_an_entry_without_usable_options_is_counted_body_not_read_per_entry(self):
        found, reasons = rows(
            {"a": entry(title="Synthetic a"), "b": entry(title="Synthetic b"),
             "c": entry(title="Synthetic c"), "d": entry("group", "Synthetic d"),
             "e": entry(title="Synthetic e")},
            options=options_read(stored("a"), stored("b", omitted=True),
                                 stored("c", truncated=True), stored("d", "template")))
        self.assertEqual(len(found), 5)
        # a is read; b omitted, c truncated, d domain mismatch, e missing.
        self.assertEqual(codes(reasons), {("not_searched", "helper", "body_not_read"): 4})
        self.assertEqual({r["entry_id"]: body for r, body in found},
                         {"a": True, "b": False, "c": False, "d": False, "e": False})

    def test_an_unusable_options_tree_is_never_scored_for_a_match(self):
        # Cursor r1 HAMCP643-R1-02: the title misses the query, so a match could
        # only come from the options tree. A truncated tree and one stored for
        # another domain are counted body_not_read and are not scored.
        for name, item in (("truncated", stored("a", options={"x": OPTIONS_NEEDLE}, truncated=True)),
                           ("other domain", stored("a", "group", options={"x": OPTIONS_NEEDLE}))):
            with self.subTest(name):
                found, reasons = rows({"a": entry(title="Kitchen")}, query=OPTIONS_NEEDLE,
                                      options=options_read(item))
                self.assertEqual(found, [])
                self.assertEqual(codes(reasons), {("not_searched", "helper", "body_not_read"): 1})
        # A title match under a truncated tree keeps its row with no config match.
        found, _ = rows({"a": entry(title="Synthetic helper")}, query="synthetic",
                        options=options_read(stored("a", options={"x": "synthetic"}, truncated=True)))
        self.assertEqual([(r["match_in_name"], r["match_in_config"], body) for r, body in found],
                         [(True, False, False)])

    def test_a_failed_options_read_keeps_name_rows_and_is_body_source_failed(self):
        found, reasons = rows({"a": entry(title="Synthetic")},
                              options=options_read(status="failed"))
        self.assertEqual([(r["entry_id"], body) for r, body in found], [("a", False)])
        self.assertEqual(codes(reasons), {("not_searched", "helper", "body_source_failed"): None})

    def test_a_failed_options_read_never_matches_on_options(self):
        # Even a (hypothetical) populated failed read is not consulted.
        failed = OptionsRead("failed", "storage_unreadable", None, None, None,
                             MappingProxyType({"a": stored("a", options={"x": OPTIONS_NEEDLE})}), 0)
        found, _ = rows({"a": entry(title="Kitchen")}, query=OPTIONS_NEEDLE, options=failed)
        self.assertEqual(found, [])

    def test_a_populated_failed_read_never_marks_a_title_match_as_body_read(self):
        # A name match under a failed read has no options body behind it, even
        # when the (hypothetical) failed read carries the entry's options.
        failed = OptionsRead("failed", "storage_unreadable", None, None, None,
                             MappingProxyType({"a": stored("a", options={"x": "synthetic"})}), 0)
        found, reasons = rows({"a": entry(title="Synthetic helper")}, options=failed)
        self.assertEqual([(r["entry_id"], r["match_in_config"], body) for r, body in found],
                         [("a", False, False)])
        self.assertEqual(codes(reasons), {("not_searched", "helper", "body_source_failed"): None})

    def test_exact_mode_does_not_match_options_by_token(self):
        # In fuzzy mode a query token equal to an options token scores 100; exact
        # mode needs the whole query as a substring of a key or value.
        item = {"entry_id": "e1", "domain": "template", "title": "Kitchen"}
        options = stored("e1", options={"mode": "needleword"})
        self.assertIs(flow_helpers.project_entry(
            item, options, query="alphaword needleword")["match_in_config"], True)
        self.assertIsNone(flow_helpers.project_entry(
            item, options, query="alphaword needleword", exact_match=True))
        self.assertIs(flow_helpers.project_entry(
            item, options, query="needleword", exact_match=True)["match_in_config"], True)

    def test_a_read_that_did_not_finish_is_read_failed_with_a_null_count(self):
        for status in (c.UNAVAILABLE, "failed"):
            reasons = Reasons()
            found = flow_helpers.search_rows(
                ReadResult("config_entries", status, "inventory_bound_exceeded", value=None),
                None, query="synthetic", exact_match=False, reasons=reasons)
            self.assertEqual(found, [], status)
            self.assertEqual(codes(reasons.entries()),
                             {("not_searched", "helper", "read_failed"): None}, status)

    def test_an_unfinished_read_is_read_failed_even_when_it_carries_a_mapping(self):
        reasons = Reasons()
        found = flow_helpers.search_rows(
            ReadResult("config_entries", c.UNAVAILABLE, "inventory_bound_exceeded",
                       value=MappingProxyType({"a": entry(title="Synthetic")})),
            None, query="synthetic", exact_match=False, reasons=reasons)
        self.assertEqual(found, [])
        self.assertEqual(codes(reasons.entries()), {("not_searched", "helper", "read_failed"): None})

    def test_a_non_mapping_value_is_read_failed(self):
        reasons = Reasons()
        found = flow_helpers.search_rows(
            ReadResult("config_entries", c.COMPLETE, value=["x"]),
            None, query="synthetic", exact_match=False, reasons=reasons)
        self.assertEqual(found, [])
        self.assertIn(("not_searched", "helper", "read_failed"), codes(reasons.entries()))

    def test_dropped_rows_are_counted_read_failed(self):
        found, reasons = rows({"a": entry(title="Synthetic")}, status=c.PARTIAL, dropped=3)
        self.assertEqual(len(found), 1)
        self.assertEqual(codes(reasons)[("not_searched", "helper", "read_failed")], 3)

    def test_an_unreadable_domain_or_title_is_counted_read_failed(self):
        found, reasons = rows({
            "a": {"domain": INVALID, "title": "Synthetic", "state": "loaded"},
            "b": entry("template", INVALID),
            "c": entry("template", ""),
            "d": entry(title="Synthetic ok"),
        })
        self.assertEqual([r["entry_id"] for r, _ in found], ["d"])
        counts = codes(reasons)
        self.assertEqual(counts[("not_searched", "helper", "read_failed")], 3)
        # b, c and d are flow helpers by domain; a is not known to be one.
        self.assertEqual(counts[("not_searched", "helper", "body_not_read")], 3)

    def test_a_row_never_carries_the_entry_body_even_when_the_read_value_does(self):
        found, _ = rows({"a": entry(title="Synthetic", options={"x": OPTIONS_NEEDLE},
                                    data={"t": ENTRY_SECRET})})
        self.assertNotIn(OPTIONS_NEEDLE, repr(found))
        self.assertNotIn(ENTRY_SECRET, repr(found))


class ScopeDisclosure(unittest.TestCase):
    """A flow helper of an integration outside the 17 domains is not searched, and
    the reply says so every time it asks for helpers (HAMCP-643 check (a))."""

    EXPECTED = {("not_searched", "helper", "helper_domain_scope"): None}

    def scope(self, reasons):
        return {(r["reason"], r["search_type"], r["code"]): r["count"] for r in reasons
                if (r["reason"], r["search_type"], r["code"]) == flow_helpers.SCOPE_DISCLOSURE}

    def test_every_helper_search_carries_it_with_a_null_count(self):
        cases = (
            ("no helper entries", {}, {}),
            ("only other domains", {"z": entry("hue", "Synthetic")}, {}),
            ("a matching helper", {"a": entry(title="Synthetic")}, {}),
            ("a numeric query", {"a": entry(title="Synthetic")}, {"query": "2468"}),
            ("options read", {"a": entry(title="Kitchen")},
             {"query": OPTIONS_NEEDLE, "options": options_read(stored("a", options={"x": OPTIONS_NEEDLE}))}),
            ("failed options read", {"a": entry(title="Synthetic")},
             {"options": options_read(status="failed")}),
            ("config_entries read failed", {}, {"status": c.UNAVAILABLE}),
        )
        for label, entries, kwargs in cases:
            with self.subTest(label):
                _, reasons = rows(entries, **kwargs)
                self.assertEqual(self.scope(reasons), self.EXPECTED)

    def test_it_is_not_the_name_of_a_domain_or_a_count(self):
        _, reasons = rows({"a": entry(title="Synthetic")})
        entry_ = [r for r in reasons if r["code"] == "helper_domain_scope"]
        self.assertEqual(entry_, [{"reason": "not_searched", "search_type": "helper",
                                   "count": None, "code": "helper_domain_scope"}])

    def test_a_search_that_does_not_ask_for_helpers_has_none(self):
        text = source("search/configs.py")
        self.assertEqual(text.count("flow_helpers.search_rows"), 1)
        guard = text[:text.index("flow_helpers.search_rows")].rsplit("\n", 6)
        self.assertTrue(any('if "helper" in types:' in line for line in guard))


class NumericQueryGuard(unittest.TestCase):
    """The retired route's A'+ trigger (``subcalls.body_match_unsafe``): a query
    that could confirm a numeric secret matches the name tier only, and the
    bucket says so with ``body_numeric_query`` (HAMCP-501 W6 F1). Architect
    ruling under HAMCP-643 (relayed, not Josh's words)."""

    NUMERIC = (("2468", False), ("2468", True), ("10:00", False), ("10:00", True),
               ("unlock 10", False), ("-1.5e3", True))

    def entries(self):
        return {"a": entry(title="Kitchen")}

    def test_a_numeric_options_value_is_not_matched_and_the_bucket_says_so(self):
        for query, exact in self.NUMERIC:
            with self.subTest(query=query, exact=exact):
                found, reasons = rows(
                    self.entries(), query=query, exact=exact,
                    options=options_read(stored("a", options={"threshold": 2468, "label": "10:00 unlock"})))
                self.assertEqual(found, [])
                self.assertEqual(codes(reasons), {("not_searched", "helper", "body_numeric_query"): None})

    def test_a_label_inside_the_options_is_a_body_match_and_is_dropped(self):
        # "10:00 unlock" is stored option text, not the entry's title: it fell on the
        # body side of the old route, so the numeric query drops it.
        found, _ = rows(self.entries(), query="10:00",
                        options=options_read(stored("a", options={"label": "10:00 unlock"})))
        self.assertEqual(found, [])

    def test_a_numeric_title_still_matches_by_name_and_reads_no_body(self):
        for query, exact in (("2468", False), ("2468", True), ("10:00", False)):
            with self.subTest(query=query, exact=exact):
                title = "Heater 2468" if query == "2468" else "Timer 10:00 unlock"
                title = title if not exact else "2468"
                found, reasons = rows(
                    {"a": entry(title=title)}, query=query, exact=exact,
                    options=options_read(stored("a", options={"threshold": 2468})))
                self.assertEqual([(r["entry_id"], r["match_in_name"], r["match_in_config"], body)
                                  for r, body in found], [("a", True, False, False)])
                self.assertEqual(codes(reasons), {("not_searched", "helper", "body_numeric_query"): None})

    def test_exact_mode_keeps_the_exact_name_tier_under_a_numeric_query(self):
        # A separator-normalised match is a fuzzy-mode match only.
        found, _ = rows({"a": entry(title="Heater 24 68")}, query="24-68", exact=True)
        self.assertEqual(found, [])
        found, _ = rows({"a": entry(title="Heater 24 68")}, query="24-68", exact=False)
        self.assertEqual([r["entry_id"] for r, _ in found], ["a"])
        found, _ = rows({"a": entry(title="Heater 2468")}, query="2468", exact=True)
        self.assertEqual([r["entry_id"] for r, _ in found], ["a"])

    def test_a_numeric_query_never_marks_a_row_with_the_options_value(self):
        found, _ = rows({"a": entry(title="Heater 2468")}, query="2468",
                        options=options_read(stored("a", options={"threshold": 2468})))
        self.assertNotIn("threshold", repr(found))
        self.assertTrue(all(row["match_in_config"] is False for row, _ in found))

    def test_an_exact_query_with_a_word_is_not_numeric_and_matches_options(self):
        # Exact mode needs every character to be a number's; one digit token is
        # only unsafe in fuzzy mode (the old route's rule).
        found, reasons = rows(
            self.entries(), query="unlock 10", exact=True,
            options=options_read(stored("a", options={"label": "unlock 10"})))
        self.assertEqual([(r["entry_id"], r["match_in_config"]) for r, _ in found], [("a", True)])
        self.assertEqual(codes(reasons), {})

    def test_a_numeric_query_does_not_count_body_not_read(self):
        _, reasons = rows(self.entries(), query="2468",
                          options=options_read(stored("a", omitted=True)))
        self.assertEqual(codes(reasons), {("not_searched", "helper", "body_numeric_query"): None})

    def test_a_numeric_query_with_a_failed_options_read_discloses_both(self):
        _, reasons = rows(self.entries(), query="2468", options=options_read(status="failed"))
        self.assertEqual(codes(reasons), {("not_searched", "helper", "body_numeric_query"): None,
                                          ("not_searched", "helper", "body_source_failed"): None})

    def test_a_numeric_query_with_a_failed_config_entries_read_still_says_so(self):
        found, reasons = rows({}, query="2468", status=c.UNAVAILABLE)
        self.assertEqual(found, [])
        self.assertEqual(codes(reasons), {("not_searched", "helper", "body_numeric_query"): None,
                                          ("not_searched", "helper", "read_failed"): None})


class WithheldNames(unittest.TestCase):
    def test_the_withheld_name_is_the_one_row_25_names(self):
        self.assertEqual(flow_helpers.WITHHELD_NAMES, frozenset({"options_withheld"}))


class ReadOptions(unittest.TestCase):
    def test_the_blocking_reader_runs_off_the_event_loop_thread(self):
        seen = []

        def reader():
            seen.append(threading.get_ident())
            return options_read()

        async def call():
            loop_thread = threading.get_ident()
            return loop_thread, await engine._read_options(reader)

        loop_thread, read = asyncio.run(call())
        self.assertEqual(read.status, "read")
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0], loop_thread)


class Wiring(unittest.TestCase):
    def test_the_core_read_is_declared(self):
        self.assertIn("config_entries", c.READS)

    def test_a_helper_search_reads_config_entries(self):
        self.assertIn("config_entries", configs.reads_for(request("helper")))

    def test_a_search_without_helpers_does_not_read_config_entries(self):
        self.assertNotIn("config_entries", configs.reads_for(request("automation")))

    def test_the_helper_bucket_is_fed_by_the_native_rows(self):
        text = source("search/configs.py")
        self.assertIn("flow_helpers.search_rows", text)
        self.assertNotIn("subcall", text.lower())


class NoDelegatedDispatch(unittest.TestCase):
    """Negative reachability: no native search path reaches the ha-mcp route."""

    def test_the_search_package_builds_no_page_reader(self):
        for name in ("search/configs.py", "search/engine.py", "search/flow_helpers.py", "application.py"):
            text = source(name)
            self.assertNotIn("search_subcall_reader", text, name)
            self.assertNotIn("SearchSubcallReader", text, name)
            self.assertNotIn("subcalls.scan", text, name)

    def test_the_engine_and_tool_carry_no_sub_call_reader_slot(self):
        # D26: the sub-call plumbing is deleted. The gateway's page reader stays
        # as dead code until HAMCP-652 deletes the route; native search has no
        # parameter or slot through which it could be reached. The reply's
        # ``subcall_route`` key remains only as a constant (next test).
        for name in ("search/engine.py", "tools/search.py", "application.py"):
            text = source(name)
            self.assertNotIn("subcall_readers", text, name)
        self.assertNotIn("reader_factory", source("tools/search.py"))
        self.assertNotIn("reader_factory", source("search/engine.py"))
        self.assertNotIn("subcall_route", source("search/engine.py"))
        self.assertNotIn("subcall_route", source("application.py"))

    def test_the_subcall_route_key_is_a_constant_not_admitted(self):
        # The orchestrator/architect ruling: keep the public reply byte-identical
        # to today's no-sub-call value. Exactly one assignment, a literal.
        text = source("tools/search.py")
        self.assertEqual(text.count("subcall_route"), 1)
        self.assertEqual(text.count('metadata["subcall_route"] = "not_admitted"'), 1)
        self.assertNotIn('"admitted"', text.replace('"not_admitted"', ""))

    def test_the_exact_image_acceptance_script_requires_the_not_admitted_route(self):
        # The acceptance script's native ha_search check must demand exactly
        # ``not_admitted`` (the constant above), not merely "anything but admitted".
        text = (ROOT / "scripts" / "exact_image_read_gateway_acceptance.py").read_text(encoding="utf-8")
        self.assertEqual(text.count('metadata.get("subcall_route") == "not_admitted"'), 1)
        self.assertNotIn('metadata.get("subcall_route") !=', text)

    def test_the_runtime_binds_its_secrets_into_the_options_reader(self):
        # D37: ``tools/search.py`` hands the engine ``read_entry_options`` with
        # the runtime's known secrets bound; nothing else about the read is
        # configurable from the tool.
        from unittest.mock import patch
        from ha_mcp_engineering.tools import search as search_tool
        runtime = search_tool.SearchRuntime()
        runtime.known_secrets = ("synthetic-secret",)
        sentinel = object()
        with patch.object(search_tool, "read_entry_options", return_value=sentinel) as read:
            self.assertIs(runtime.options_reader()(), sentinel)
        read.assert_called_once_with(("synthetic-secret",))
        self.assertIn("options_reader=runtime.options_reader()", source("tools/search.py"))

    def test_the_route_stays_internal_only_and_refuses_without_a_page_capture(self):
        # ``ha_search`` stays admitted until HAMCP-652; removing it from the
        # internal-only set would publish it as a public alias.
        from ha_mcp_engineering.ha_core_readmission import routes
        self.assertIn("ha_search", routes.INTERNAL_ONLY_DELEGATED_READ_TOOLS)
        self.assertIn("search_page is None", source("providers/upstream_read_gateway.py"))


if __name__ == "__main__":
    unittest.main()
