"""HAMCP-643: flow-helper search rows come from the native ``config_entries``
Core read, and nothing in native search reaches ha-mcp for them.

Release 2.16.0 (build-reads block, Builder B). Synthetic values only; nothing
is contacted. The class tests pin what a row carries, what it cannot carry, and
every disclosure the search makes about a flow helper's options body, which
native search does not read (an options flow is a write-class Core call).
"""

from __future__ import annotations

from pathlib import Path
import sys
from types import MappingProxyType
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"

from ha_mcp_engineering.search import configs, core_contracts as c, flow_helpers  # noqa: E402
from ha_mcp_engineering.search.core_reads import INVALID, ReadResult  # noqa: E402
from ha_mcp_engineering.search.reply import Reasons  # noqa: E402

ENTRY_SECRET = "synthetic-643-entry-secret-needle"
OPTIONS_NEEDLE = "synthetic-643-options-needle"


def source(relative):
    return (PACKAGE / relative).read_text(encoding="utf-8")


def entry(domain="template", title="Synthetic helper", **extra):
    return {"domain": domain, "title": title, "state": "loaded", **extra}


def result(entries, *, status=c.COMPLETE, dropped=0):
    return ReadResult("config_entries", status, value=MappingProxyType(dict(entries)), dropped=dropped)


def rows(entries, query="synthetic", exact=False, **kwargs):
    reasons = Reasons()
    found = flow_helpers.search_rows(result(entries, **kwargs), query=query,
                                     exact_match=exact, reasons=reasons)
    return found, reasons.entries()


def codes(reasons):
    return {(r["reason"], r["search_type"], r["code"]): r["count"] for r in reasons}


def request(*types):
    return configs.ConfigRequest("synthetic", False, tuple(types), 10, 0)


class ProjectEntry(unittest.TestCase):
    def test_a_row_carries_only_the_admitted_keys_and_no_body(self):
        row = flow_helpers.project_entry(
            {"entry_id": "e1", "domain": "template", "title": "Synthetic helper",
             "options": {"state": OPTIONS_NEEDLE}, "data": {"token": ENTRY_SECRET}},
            query="synthetic")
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

    def test_the_options_body_is_never_matched(self):
        self.assertIsNone(flow_helpers.project_entry(
            {"entry_id": "e1", "domain": "template", "title": "Kitchen",
             "options": {"state": OPTIONS_NEEDLE}}, query=OPTIONS_NEEDLE))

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
    def test_rows_come_in_entry_id_order_with_the_body_not_read_count(self):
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
        self.assertEqual((found, reasons), ([], []))

    def test_a_read_that_did_not_finish_is_read_failed_with_a_null_count(self):
        for status in (c.UNAVAILABLE, "failed"):
            reasons = Reasons()
            found = flow_helpers.search_rows(
                ReadResult("config_entries", status, "inventory_bound_exceeded", value=None),
                query="synthetic", exact_match=False, reasons=reasons)
            self.assertEqual(found, [], status)
            self.assertEqual(codes(reasons.entries()),
                             {("not_searched", "helper", "read_failed"): None}, status)

    def test_a_non_mapping_value_is_read_failed(self):
        reasons = Reasons()
        found = flow_helpers.search_rows(
            ReadResult("config_entries", c.COMPLETE, value=["x"]),
            query="synthetic", exact_match=False, reasons=reasons)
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

    def test_the_engine_ignores_any_reader_it_is_given(self):
        # The reader plumbing (``subcalls.scan`` and the gateway's page reader)
        # stays as dead code until HAMCP-652 deletes the route; the engine
        # never calls it, so nothing in native search can use it.
        text = source("search/engine.py")
        self.assertNotIn("subcalls", text)
        self.assertNotIn("subcall_readers[", text)

    def test_the_application_wires_no_reader(self):
        self.assertIn("reader_factory=lambda: None", source("application.py"))

    def test_the_route_stays_internal_only_and_refuses_without_a_page_capture(self):
        # ``ha_search`` stays admitted until HAMCP-652; removing it from the
        # internal-only set would publish it as a public alias.
        from ha_mcp_engineering.ha_core_readmission import routes
        self.assertIn("ha_search", routes.INTERNAL_ONLY_DELEGATED_READ_TOOLS)
        self.assertIn("search_page is None", source("providers/upstream_read_gateway.py"))


if __name__ == "__main__":
    unittest.main()
