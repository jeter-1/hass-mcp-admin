"""HAMCP-247: list_capabilities returns usable data within the response cap.

Live beta.44 returned success with ``/data`` omitted and an empty retrieval
list for the unfiltered call (96,902 chars) and ``status=delegated``
(91,274 chars): beta_native, provider_matrix and the gateway snapshot were
never narrowed by a filter, and the envelope's generic bound drops ``/data``
whole.  The tool now returns a bounded summary by default, narrows every
section by a filter, and returns one full section on request.

The catalog under test is the add-on's own (25 canonical + 91 beta-native =
116 tools). HAMCP-877 deleted the ha-mcp read gateway, so no dynamic tool and
no gateway detail exists any more: ``dynamic_upstream`` is always empty and
the ``upstream_read_gateway`` section only says "retired".  Every call shape is
rendered by the real tool and envelope, at that size and with every section
grown by half.  Nothing is sent anywhere.

A requested section too large for the response limit is served in pages of
its actual rows; every page request is followed to completion and the rows
are compared byte-for-byte with the filtered source (round-1 R1-M1).
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager, nullcontext
from dataclasses import replace
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.capabilities import (  # noqa: E402
    CATALOG_SECTIONS,
    build_capability_catalog,
    build_capability_view,
    ha_mcp_retired_status,
)
from ha_mcp_engineering.errors import InvalidRequestError  # noqa: E402
from ha_mcp_engineering.health import HEALTH  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402


LIMIT = compatibility.SETTINGS.response_size_limit
STATUSES = ("native", "transitional", "delegated", "deprecated", "beta_native")
CATEGORIES = (
    "foundation", "evidence", "verification", "observability", "discovery",
    "configuration", "execution",
)
# The extra categories the beta-native entries carry.
EXTRA_CATEGORIES = (
    "analysis", "execution_task", "governance", "governed_configuration",
    "governed_runtime_action", "operational_administration",
    "ordinary_runtime_action",
)
# The category the retired delegated reads carried: a filter that selects nothing.
RETIRED_CATEGORY = "upstream_read_gateway"
SHAPES = (
    {},
    *({"status": value} for value in STATUSES),
    *({"category": value} for value in (*CATEGORIES, *EXTRA_CATEGORIES, RETIRED_CATEGORY)),
    *({"detail_section": value} for value in CATALOG_SECTIONS),
    *(
        {"detail_section": section, "status": "delegated"}
        for section in CATALOG_SECTIONS
    ),
    *(
        {"detail_section": section, "category": "foundation"}
        for section in CATALOG_SECTIONS
    ),
)
# Keys every pre-HAMCP-247 catalog response carried.
LEGACY_KEYS = {
    "count", "filters", "tools", "planned", "beta_native", "core_admission",
    "dynamic_upstream", "upstream_read_gateway", "provider_matrix",
    "registered_count", "engineering_registered_count",
    "dynamic_upstream_count", "status_values",
}


def _grow_rows(rows, factor):
    """``rows`` extended to ``ceil(len * factor)`` with renamed copies."""

    rows = list(rows)
    extra = []
    for index in range(math.ceil(len(rows) * factor) - len(rows)):
        row = rows[index % len(rows)]
        suffix = f"_grown{index}"
        if isinstance(row, str):
            extra.append(row + suffix)
            continue
        copy = dict(row)
        copy["tool"] += suffix
        extra.append(copy)
    return rows + extra


def _compact(value):
    return json.dumps(value, separators=(",", ":"), default=str)


def _call(**arguments):
    return asyncio.run(compatibility.list_capabilities(**arguments))


def _call_at(limit, **arguments):
    """The public call with the supported response limit set to ``limit``."""

    settings = replace(compatibility.SETTINGS, response_size_limit=limit)
    with mock.patch.object(compatibility, "SETTINGS", settings):
        return _call(**arguments)


class _LiveShapedCatalog(unittest.TestCase):
    """The add-on's own catalog, with no Core admission configured."""

    def setUp(self):
        # HAMCP-248: Core admission is not evaluated here, whatever an
        # earlier module in the same shard left configured.
        governance = mock.patch.object(
            HEALTH, "governance", SimpleNamespace(service=None)
        )
        governance.start()
        self.addCleanup(governance.stop)

    @contextmanager
    def grown(self, factor=1.5):
        with mock.patch.multiple(
            capabilities,
            CAPABILITIES=tuple(_grow_rows(capabilities.CAPABILITIES, factor)),
            BETA_NATIVE_CAPABILITIES=tuple(
                _grow_rows(capabilities.BETA_NATIVE_CAPABILITIES, factor)
            ),
            CAPABILITY_PROVIDER_MATRIX=tuple(
                _grow_rows(capabilities.CAPABILITY_PROVIDER_MATRIX, factor)
            ),
        ):
            yield

    def assert_usable(self, text, arguments):
        self.assertLessEqual(len(text), LIMIT, arguments)
        result = json.loads(text)
        self.assertTrue(result["success"], arguments)
        self.assertNotIn("response_completeness", result, arguments)
        data = result["data"]
        self.assertIn(data["view"], {"summary", "filtered", "section"})
        if data["size_limit"]["omitted_sections"]:
            self.assertTrue(data["size_limit"]["retrieval"], arguments)
        return data

    def section(self, data, name):
        """``data[name]``, or the section fetched by its advertised request."""

        if name in data:
            return data[name]
        entry = data["sections"][name]
        self.assertEqual(entry["included"], "omitted_size_limit")
        self.assertIn(_request_of(entry), data["size_limit"]["retrieval"])
        fetched = self.assert_usable(_call(**entry["request"]), entry["request"])
        return self.section_rows(fetched, name)

    def section_rows(self, fetched, name):
        """The section a section view returned, its next pages followed."""

        included = fetched["sections"][name]["included"]
        if name not in PAGED_AT_GROWTH or included == "full":
            self.assertEqual(included, "full")
            return fetched[name]
        # HAMCP-668: only a section that may page at live size comes back in
        # pages of its rows; each next-page request is followed once and the
        # rows rejoined. Every page is a nonempty page of that section, the
        # first starts at row 0, and only the last has no next request.
        self.assertEqual(included, "paged")
        rows = []
        issued = set()
        data = fetched
        while True:
            self.assertEqual(data["sections"][name]["included"], "paged")
            value = data[name]
            self.assertIs(value["paged"], True)
            self.assertTrue(value["rows"], "empty page")
            self.assertEqual(value["page"]["offset"], len(rows))
            self.assertEqual(value["page"]["row_count"], len(value["rows"]))
            self.assertEqual(value["page"]["final"], not value["retrieval"])
            rows.extend(value["rows"])
            if not value["retrieval"]:
                return rows
            (request,) = value["retrieval"]
            key = json.dumps(request["arguments"], sort_keys=True)
            self.assertNotIn(key, issued, "repeated request")
            issued.add(key)
            data = self.assert_usable(
                _call(**request["arguments"]), request["arguments"]
            )


def _request_of(entry):
    return {"tool": "list_capabilities", "arguments": entry["request"]}


class LiveShapedFixtureTests(_LiveShapedCatalog):
    def test_the_fixture_reproduces_the_live_overflow(self):
        self.assertEqual(build_capability_catalog()["registered_count"], 116)  # 25 canonical + 91 beta-native; HAMCP-877: no delegated read
        for arguments in ({}, {"status": "delegated"}):
            catalog = build_capability_catalog(**arguments)
            # The established filter-less catalog alone exceeds the cap.
            if not arguments:
                self.assertGreater(
                    len(json.dumps({"data": catalog}, separators=(",", ":"))), LIMIT
                )


class SizeTests(_LiveShapedCatalog):
    def test_every_call_shape_returns_data_under_the_cap(self):
        for arguments in SHAPES:
            with self.subTest(**arguments):
                self.assert_usable(_call(**arguments), arguments)

    def test_every_call_shape_returns_data_under_the_cap_at_half_again_growth(self):
        with self.grown():
            self.assertEqual(build_capability_catalog()["registered_count"], 175)  # 38 canonical + 137 beta-native
            for arguments in SHAPES:
                with self.subTest(**arguments):
                    self.assert_usable(_call(**arguments), arguments)

    def test_at_live_size_every_documented_view_is_complete(self):
        for arguments in SHAPES:
            if arguments.get("status") == "beta_native":
                continue
            with self.subTest(**arguments):
                self.assert_view_complete(arguments)

    def test_a_paged_filtered_matrix_view_is_complete(self):
        # R768-02: the filtered matrix shapes above are empty today, so the
        # paged branch is reached here with every row padded to the bound.
        with _matrix_padded_to_the_bound():
            for arguments in (
                {"detail_section": "provider_matrix"},
                {"detail_section": "provider_matrix", "category": "evidence"},
            ):
                with self.subTest(**arguments):
                    data = self.assert_view_complete(arguments)
                    self.assertEqual(
                        data["sections"]["provider_matrix"]["included"], "paged"
                    )

    def assert_view_complete(self, arguments):
        data = self.assert_usable(_call(**arguments), arguments)
        if arguments in MATRIX_RETRIEVED_AT_LIVE_SIZE:
            self.assertEqual(
                data["size_limit"]["omitted_sections"], ["provider_matrix"]
            )
            self.assertTrue(self.section(data, "provider_matrix"))
            return data
        section = arguments.get("detail_section")
        if (
            section in PAGED_AT_GROWTH
            and data["sections"][section]["included"] == "paged"
        ):
            # HAMCP-668: the first page names the request for the rest, and
            # the rows are those of the view's own filters.
            self.assertEqual(data["size_limit"]["omitted_sections"], [section])
            filters = {k: v for k, v in arguments.items() if k != "detail_section"}
            self.assertEqual(
                self.section_rows(data, section),
                build_capability_catalog(**filters)[section],
            )
            return data
        self.assertEqual(data["size_limit"]["omitted_sections"], [])
        return data


class AmbientGovernanceTests(_LiveShapedCatalog):
    """HAMCP-198: an earlier module's governance service cannot leak in."""

    SNAPSHOT = {"status": "current", "generation": 1, "tools": {}}

    def ambient(self):
        service = mock.Mock(core_admission_snapshot=lambda: dict(self.SNAPSHOT))
        return mock.Mock(service=service)

    def test_the_tool_projects_a_configured_service_admission(self):
        # Positive control: the pin hides nothing the tool would report.
        with mock.patch.object(compatibility.HEALTH, "governance", self.ambient()):
            data = self.assert_usable(_call(), {})
        expected = build_capability_catalog(core_admission=dict(self.SNAPSHOT))
        self.assertEqual(data["core_admission"], expected["core_admission"])
        self.assertNotEqual(
            data["core_admission"], build_capability_catalog()["core_admission"]
        )

    def test_the_fixture_pins_and_restores_an_ambient_service(self):
        ambient = self.ambient()
        probe = SummaryTests("test_the_unfiltered_call_is_a_bounded_summary")
        with mock.patch.object(compatibility.HEALTH, "governance", ambient):
            probe.setUp()
            try:
                self.assertIsNone(compatibility.HEALTH.governance.service)
                probe.test_the_unfiltered_call_is_a_bounded_summary()
            finally:
                probe.doCleanups()
            self.assertIs(compatibility.HEALTH.governance, ambient)


class SummaryTests(_LiveShapedCatalog):
    def test_the_unfiltered_call_is_a_bounded_summary(self):
        data = self.assert_usable(_call(), {})
        catalog = build_capability_catalog()
        self.assertEqual(data["view"], "summary")
        self.assertEqual(data["tools"], catalog["tools"])
        for key in ("count", "registered_count", "engineering_registered_count",
                    "dynamic_upstream_count", "status_values", "planned",
                    "core_admission"):
            self.assertEqual(data[key], catalog[key], key)
        self.assertEqual(data["registered_count"], 116)  # HAMCP-877: no delegated read
        self.assertEqual(
            data["server"],
            {
                "id": capabilities.SERVER_ID,
                "name": capabilities.SERVER_NAME,
                "version": capabilities.SERVER_VERSION,
                "schema_version": capabilities.SCHEMA_VERSION,
                "build_sha": capabilities.BUILD_SHA,
            },
        )
        index = {item["tool"]: item for item in data["tool_index"]}
        self.assertEqual(len(index), 116)  # HAMCP-877: no delegated read
        expected = {}
        for item in (*catalog["tools"], *catalog["beta_native"]):
            expected[item["tool"]] = {
                "tool": item["tool"], "status": item["status"],
                "category": item["category"]}
        self.assertEqual(index, expected)
        for name in ("beta_native", "dynamic_upstream", "provider_matrix"):
            self.assertNotIn(name, data)
            self.assertEqual(data["sections"][name]["included"], "omitted")
            self.assertEqual(data["sections"][name]["item_count"], len(catalog[name]))
            self.assertEqual(data["sections"][name]["request"], {"detail_section": name})
        self.assertEqual(data["sections"]["tools"]["included"], "full")
        self.assertEqual(data["sections"]["upstream_read_gateway"]["included"], "summary")
        self.assertEqual(catalog["dynamic_upstream"], [])
        self.assertEqual(sorted(data["category_values"]),
                         sorted(set(CATEGORIES + EXTRA_CATEGORIES)))

    def test_the_summary_says_ha_mcp_is_retired(self):
        data = self.assert_usable(_call(), {})
        self.assertEqual(
            data["upstream_read_gateway"],
            {**ha_mcp_retired_status(), "detail_scope": "summary",
             "detail_total_counts": {}},
        )
        self.assertEqual(data["sections"]["upstream_read_gateway"]["item_count"], 0)


RETIRED_FILTERED = {**ha_mcp_retired_status(), "detail_scope": "selected_tools",
                    "detail_total_counts": {}}


class FilterSemanticsTests(_LiveShapedCatalog):
    def test_a_status_filter_narrows_every_section(self):
        full = build_capability_catalog()
        for status in STATUSES:
            with self.subTest(status=status):
                data = self.assert_usable(_call(status=status), {"status": status})
                self.assertEqual(data["view"], "filtered")
                data = {
                    **data,
                    **{name: self.section(data, name) for name in CATALOG_SECTIONS},
                }
                for name in ("tools", "beta_native", "dynamic_upstream"):
                    self.assertEqual(
                        data[name],
                        [item for item in build_capability_catalog()[name]
                         if item["status"] == status],
                    )
                selected = {
                    name
                    for item in (*data["tools"], *data["beta_native"])
                    for name in (item["tool"],)
                }
                self.assertEqual(
                    data["provider_matrix"],
                    [row for row in full["provider_matrix"] if row["tool"] in selected],
                )
                self.assertEqual(data["upstream_read_gateway"], RETIRED_FILTERED)

    def test_delegated_and_the_retired_category_select_nothing(self):
        for arguments in ({"status": "delegated"}, {"category": RETIRED_CATEGORY}):
            with self.subTest(**arguments):
                data = self.assert_usable(_call(**arguments), arguments)
                for name in ("tools", "beta_native", "dynamic_upstream",
                             "provider_matrix"):
                    self.assertEqual(data[name], [], name)
                self.assertEqual(data["upstream_read_gateway"], RETIRED_FILTERED)
                self.assertEqual(data["count"], 0)

    def test_category_matching_semantics_are_unchanged(self):
        for category in (*CATEGORIES, *EXTRA_CATEGORIES, RETIRED_CATEGORY,
                         "FOUNDATION ", "unknown"):
            with self.subTest(category=category):
                data = self.assert_usable(_call(category=category), {"category": category})
                expected = category.strip().lower()
                self.assertEqual(data["filters"]["category"], expected)
                for name, source in (
                    ("tools", capabilities.CAPABILITIES),
                    ("beta_native", capabilities.BETA_NATIVE_CAPABILITIES),
                    ("dynamic_upstream", ()),
                ):
                    self.assertEqual(
                        [item["tool"] for item in data[name]],
                        [item["tool"] for item in source
                         if item["category"] == expected],
                    )

    def test_filters_combine_as_a_conjunction(self):
        data = self.assert_usable(
            _call(status="beta_native", category="governance"),
            {"status": "beta_native", "category": "governance"},
        )
        self.assertTrue(data["beta_native"])
        self.assertEqual(
            [item["tool"] for item in data["beta_native"]],
            [item["tool"] for item in capabilities.BETA_NATIVE_CAPABILITIES
             if item["status"] == "beta_native" and item["category"] == "governance"],
        )
        self.assertEqual(data["tools"], [])
        self.assertEqual(data["dynamic_upstream"], [])

    def test_an_unknown_filter_value_is_an_empty_narrowing_not_an_error(self):
        data = self.assert_usable(_call(status="unknown"), {"status": "unknown"})
        for name in ("tools", "beta_native", "dynamic_upstream", "provider_matrix"):
            self.assertEqual(data[name], [])

    def test_filtered_responses_keep_the_established_shape(self):
        for arguments in ({"status": "native"}, {"status": "deprecated"},
                          {"status": "transitional"}, {"category": "foundation"}):
            with self.subTest(**arguments):
                data = self.assert_usable(_call(**arguments), arguments)
                self.assertLessEqual(LEGACY_KEYS, set(data))
                self.assertEqual(
                    data["tools"], build_capability_catalog(**arguments)["tools"]
                )
                self.assertEqual(
                    data["filters"],
                    {"status": arguments.get("status"),
                     "category": arguments.get("category"),
                     "detail_section": None},
                )

    def test_no_argument_catalog_builder_is_unchanged(self):
        catalog = build_capability_catalog()
        self.assertEqual(
            catalog["provider_matrix"],
            [dict(row) for row in capabilities.CAPABILITY_PROVIDER_MATRIX],
        )
        self.assertEqual(catalog["upstream_read_gateway"], ha_mcp_retired_status())
        self.assertEqual(catalog["dynamic_upstream"], [])
        self.assertEqual(catalog["dynamic_upstream_count"], 0)
        self.assertEqual(len(catalog["beta_native"]), 91)  # HAMCP-860: + native ha_get_app; HAMCP-621: + list_themes; HAMCP-644: + create_config_entry_reload_plan; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-501 W6: + native ha_search; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-690: - run_held_read_canary


class SectionSelectorTests(_LiveShapedCatalog):
    def test_each_section_is_returned_in_full(self):
        catalog = build_capability_catalog()
        for section in CATALOG_SECTIONS:
            with self.subTest(section=section):
                data = self.assert_usable(
                    _call(detail_section=section), {"detail_section": section}
                )
                self.assertEqual(data["view"], "section")
                self.assertEqual(self.section_rows(data, section), catalog[section])
                self.assertEqual(data["filters"]["detail_section"], section)
                for other in set(CATALOG_SECTIONS) - {section}:
                    self.assertNotIn(other, data)
                    self.assertEqual(data["sections"][other]["included"], "omitted")
                # HAMCP-668: a section that may page at live size is whole
                # once its pages are followed.
                self.assertIn(
                    data["sections"][section]["included"],
                    {"full", "paged"} if section in PAGED_AT_GROWTH else {"full"},
                )

    def test_filters_still_apply_to_the_section(self):
        for section in CATALOG_SECTIONS:
            for arguments in ({"status": "delegated"}, {"category": "foundation"},
                              {"status": "beta_native", "category": "evidence"}):
                with self.subTest(section=section, **arguments):
                    data = self.assert_usable(
                        _call(detail_section=section, **arguments),
                        {"detail_section": section, **arguments},
                    )
                    self.assertEqual(
                        self.section_rows(data, section),
                        build_capability_catalog(**arguments)[section],
                    )
                    self.assertEqual(
                        data["sections"][section]["request"],
                        {"detail_section": section, **arguments},
                    )

    def test_the_section_name_is_normalized(self):
        data = self.assert_usable(
            _call(detail_section=" Beta_Native "), {"detail_section": " Beta_Native "}
        )
        self.assertEqual(data["filters"]["detail_section"], "beta_native")
        self.assertEqual(len(data["beta_native"]), 91)  # HAMCP-860: + native ha_get_app; HAMCP-621: + list_themes; HAMCP-644: + create_config_entry_reload_plan; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-501 W6: + native ha_search; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-690: - run_held_read_canary

    def test_an_unknown_section_is_refused_clearly(self):
        for section in ("planned", "everything", "tool_index", "beta-native"):
            with self.subTest(section=section):
                result = json.loads(_call(detail_section=section))
                self.assertFalse(result["success"])
                self.assertEqual(result["error"], "InvalidRequestError")
                self.assertEqual(result["error_code"], "invalid_request")
                self.assertNotIn("data", result)
                details = result["details"]
                self.assertEqual(details["field"], "detail_section")
                self.assertEqual(details["reason"], "unknown_section")
                self.assertEqual(details["allowed"], list(CATALOG_SECTIONS))
                with self.assertRaises(InvalidRequestError):
                    build_capability_view(detail_section=section)

    def test_every_advertised_request_returns_its_section(self):
        for arguments in ({}, {"status": "delegated"}, {"category": "evidence"}):
            data = build_capability_view(**arguments)
            for section, entry in data["sections"].items():
                with self.subTest(section=section, **arguments):
                    view = self.assert_usable(
                        _call(**entry["request"]), entry["request"]
                    )
                    self.assertIn(
                        view["sections"][section]["included"],
                        {"full", "paged"} if section in PAGED_AT_GROWTH else {"full"},
                    )
                    # HAMCP-668 (R768-03): the request returns the section's
                    # rows, its pages followed.
                    self.assertEqual(
                        self.section_rows(view, section),
                        build_capability_catalog(**arguments)[section],
                    )


LIST_SECTIONS = ("tools", "beta_native", "dynamic_upstream", "provider_matrix")
# HAMCP-591: at 1.5x growth provider_matrix no longer fits one reply. Grown,
# the section rendered 55,787 of the 56,000-char budget with 41 rows (the
# 40 before HAMCP-591 plus list_scenes), 56,518 with 42 and 59,281 with the
# 44 it had then. At live size its 44 rows still fit one 46,026-char reply
# (asserted by test_at_live_size_a_section_paged_at_growth_fits_one_reply);
# with HAMCP-591 PR 4 its 49 rows fit one 51,092-char reply; with PR 5,
# 50 rows fit one reply of about 52,600 chars (52,557 and 52,591 measured
# in two checkouts; the count moves by a few characters between runs);
# with PR 6, 51 rows fit one reply of about 53,950 chars (53,946 measured);
# at growth it pages through detail_cursor.
# HAMCP-668 (2.19.0, A0): with 62 rows the matrix took 54,921 of the
# 56,000-char budget in one reply, about one row of headroom. The one-reply
# pin is gone: the matrix pages whenever it needs to, at live size too. What
# is pinned instead is an exact crawl at the default limit and a per-row
# bound. A row of at most MATRIX_ROW_MAX_CHARS always fits a page beside the
# response's fixed fields, at the default limit and at the 16,000-char test
# limit, so page_row_exceeds_response_limit stays unreachable. A matrix
# MATRIX_HEADROOM_ROWS rows longer, every added row at the bound, still
# crawls exactly at the default limit.
PAGED_AT_GROWTH = ("provider_matrix",)
MATRIX_ROW_MAX_CHARS = 4_000
MATRIX_HEADROOM_ROWS = 12
# HAMCP-645: the eight native reads it added (45 evidence tools) take the
# evidence-category view past one reply with its provider matrix. The reply
# omits the matrix and names the retrieval request that returns it whole.
MATRIX_RETRIEVED_AT_LIVE_SIZE = ({"category": "evidence"},)


class _Crawler:
    """Follows every retrieval request through the public callable."""

    def crawl(self, arguments, limit):
        """Every response from ``arguments`` on, each request followed once.

        Asserts what every response must hold: the cap, success with
        ``/data``, no envelope truncation, a request for each omission, a
        nonempty row list on every page, retrieval exactly on non-final
        pages, and no request repeated (so the crawl ends).
        """

        responses = []
        queue = [dict(arguments)]
        issued = set()
        while queue:
            current = queue.pop(0)
            key = json.dumps(current, sort_keys=True)
            self.assertNotIn(key, issued, "repeated request")
            issued.add(key)
            self.assertLess(len(issued), 500, "the crawl does not end")
            text = _call_at(limit, **current)
            self.assertLessEqual(len(text), limit, current)
            result = json.loads(text)
            self.assertTrue(result["success"], (current, result))
            self.assertNotIn("response_completeness", result, current)
            data = result["data"]
            size = data["size_limit"]
            self.assertEqual(bool(size["omitted_sections"]), bool(size["retrieval"]), current)
            for request in size["retrieval"]:
                self.assertEqual(request["tool"], "list_capabilities")
                self.assertTrue(request["arguments"], current)
            section = current.get("detail_section")
            value = data.get(section) if section else None
            if isinstance(value, dict) and value.get("paged"):
                self.assertTrue(value["rows"], "empty page")
                self.assertEqual(value["page"]["row_count"], len(value["rows"]))
                self.assertEqual(value["page"]["final"], not value["retrieval"])
                self.assertEqual(data["sections"][section]["included"], "paged")
            if isinstance(value, dict) and "detail_cursor" in json.dumps(
                size["retrieval"]
            ):
                for request in size["retrieval"]:
                    # A page request keeps the section and every filter.
                    self.assertEqual(
                        {k: v for k, v in request["arguments"].items()
                         if k != "detail_cursor"},
                        {k: v for k, v in current.items() if k != "detail_cursor"},
                    )
            responses.append((current, data))
            queue.extend(request["arguments"] for request in size["retrieval"])
        return responses

    def list_rows(self, responses, section):
        """The section's rows reassembled from one section crawl."""

        rows = []
        offsets = []
        for arguments, data in responses:
            if arguments.get("detail_section") != section:
                continue
            value = data[section]
            if isinstance(value, list):
                self.assertEqual(rows, [], "a full section after a page")
                return value
            self.assertTrue(value["paged"], value)
            # Each page starts where the previous one ended: no gap, no overlap.
            self.assertEqual(value["page"]["offset"], len(rows))
            offsets.append(value["page"]["offset"])
            rows.extend(value["rows"])
        self.assertEqual(len(offsets), len(set(offsets)))
        return rows

    def gateway_rows(self, responses):
        """The retired gateway block, which one response carries whole."""

        ((_arguments, data),) = responses
        return data["upstream_read_gateway"]

    def assert_same(self, recovered, source):
        # Byte-for-byte, in source order.
        self.assertEqual(json.dumps(recovered), json.dumps(source))


class GrowthSectionTests(_LiveShapedCatalog, _Crawler):
    def test_every_section_is_complete_at_half_again_growth(self):
        with self.grown():
            for section in CATALOG_SECTIONS:
                with self.subTest(section=section):
                    if section in PAGED_AT_GROWTH:
                        # Served in pages that reassemble the whole section.
                        responses = self.crawl({"detail_section": section}, LIMIT)
                        self.assertGreaterEqual(len(responses), 2)
                        rows = self.list_rows(responses, section)
                        self.assert_same(rows, build_capability_catalog()[section])
                        # And the same section as the tool renders it whole
                        # for this grown catalog, under a limit it fits.
                        whole = json.loads(_call_at(10**6, detail_section=section))["data"]
                        self.assertEqual(whole["sections"][section]["included"], "full")
                        self.assert_same(rows, whole[section])
                        continue
                    data = self.assert_usable(
                        _call(detail_section=section), {"detail_section": section}
                    )
                    self.assertEqual(data["size_limit"]["omitted_sections"], [])
                    self.assertEqual(
                        data[section], build_capability_catalog()[section]
                    )

    def test_at_live_size_a_section_paged_at_growth_crawls_exactly(self):
        # HAMCP-668: one reply or pages, the crawl at the default limit
        # recovers the catalog's rows exactly: in order, none missing, none
        # repeated.
        for section in PAGED_AT_GROWTH:
            with self.subTest(section=section):
                responses = self.crawl({"detail_section": section}, LIMIT)
                self.assertIn(
                    responses[0][1]["sections"][section]["included"],
                    {"full", "paged"},
                )
                rows = self.list_rows(responses, section)
                source = build_capability_catalog()[section]
                self.assert_same(rows, source)
                self.assertEqual(len({row["tool"] for row in rows}), len(source))


def _synthetic_matrix_rows(count, chars, prefix="synthetic_matrix_row"):
    """``count`` matrix rows, each exactly ``chars`` long when compact.

    Each copies the live matrix's largest row under a synthetic tool name and
    pads ``required_semantics`` to the size.
    """

    template = max(capabilities.CAPABILITY_PROVIDER_MATRIX, key=lambda r: len(_compact(r)))
    rows = []
    for index in range(count):
        row = {**template, "tool": f"{prefix}_{index}", "required_semantics": ""}
        row["required_semantics"] = "s" * (chars - len(_compact(row)))
        assert len(_compact(row)) == chars, (index, chars)
        rows.append(row)
    return tuple(rows)


@contextmanager
def _matrix_with(extra):
    with mock.patch.object(
        capabilities,
        "CAPABILITY_PROVIDER_MATRIX",
        capabilities.CAPABILITY_PROVIDER_MATRIX + tuple(extra),
    ):
        yield


@contextmanager
def _matrix_padded_to_the_bound():
    """Every live matrix row padded to ``MATRIX_ROW_MAX_CHARS``."""

    padded = []
    for row in capabilities.CAPABILITY_PROVIDER_MATRIX:
        row = {**row, "required_semantics": ""}
        row["required_semantics"] = "s" * (MATRIX_ROW_MAX_CHARS - len(_compact(row)))
        padded.append(row)
    with mock.patch.object(capabilities, "CAPABILITY_PROVIDER_MATRIX", tuple(padded)):
        yield


# HAMCP-668 (R768-05): the forced limit for the discovery matrix's paging
# tests. Its rows are padded to MATRIX_ROW_MAX_CHARS, so the tests hold for
# any legal row; the earlier 8,000 left a 4,000-char page budget that a row
# of about 1,816 chars already broke.
DISCOVERY_PAGING_LIMIT = 16_000


class MatrixPagingHeadroomTests(_LiveShapedCatalog, _Crawler):
    """HAMCP-668: the matrix pages at live size with a per-row bound."""

    def test_every_live_matrix_row_is_within_the_row_bound(self):
        rows = build_capability_catalog()["provider_matrix"]
        self.assertTrue(rows)
        for row in rows:
            with self.subTest(tool=row["tool"]):
                self.assertLessEqual(len(_compact(row)), MATRIX_ROW_MAX_CHARS)

    def test_a_row_at_the_bound_pages_at_the_default_and_test_limits(self):
        # R768-04: the row first rides a page that also names the next-page
        # request; the row last rides the final page.
        (bound,) = _synthetic_matrix_rows(1, MATRIX_ROW_MAX_CHARS)
        live = capabilities.CAPABILITY_PROVIDER_MATRIX
        for position, matrix in (("first", (bound, *live)), ("last", (*live, bound))):
            with mock.patch.object(capabilities, "CAPABILITY_PROVIDER_MATRIX", matrix):
                source = build_capability_catalog()["provider_matrix"]
                for limit in (LIMIT, 16_000):
                    with self.subTest(position=position, limit=limit):
                        responses = self.crawl(
                            {"detail_section": "provider_matrix"}, limit
                        )
                        for _, data in responses:
                            self.assertNotIn("omitted", data["provider_matrix"])
                        self.assert_same(
                            self.list_rows(responses, "provider_matrix"), source
                        )
                        (page,) = [
                            data["provider_matrix"]
                            for _, data in responses
                            if bound in data["provider_matrix"]["rows"]
                        ]
                        self.assertEqual(
                            page["page"]["final"], position == "last"
                        )

    def test_the_matrix_grown_past_one_reply_crawls_exactly_at_the_default_limit(self):
        live = len(capabilities.CAPABILITY_PROVIDER_MATRIX)
        extra = _synthetic_matrix_rows(MATRIX_HEADROOM_ROWS, MATRIX_ROW_MAX_CHARS)
        with _matrix_with(extra):
            source = build_capability_catalog()["provider_matrix"]
            self.assertEqual(len(source), live + MATRIX_HEADROOM_ROWS)
            responses = self.crawl({"detail_section": "provider_matrix"}, LIMIT)
            # It no longer fits one reply, so this is the paged path.
            self.assertGreaterEqual(len(responses), 2)
            self.assertEqual(responses[0][1]["sections"]["provider_matrix"]["included"], "paged")
            rows = self.list_rows(responses, "provider_matrix")
            self.assert_same(rows, source)
            self.assertEqual(rows[-len(extra):], list(extra))
            # The summary's advertised request leads to the same rows.
            summary = self.assert_usable(_call(), {})
            request = summary["sections"]["provider_matrix"]["request"]
            self.assert_same(
                self.list_rows(self.crawl(request, LIMIT), "provider_matrix"), source
            )

    def test_a_filtered_view_recovers_its_paged_matrix_through_its_request(self):
        # Every live row padded to the bound: the evidence view omits its
        # matrix, and the request it names returns the rows in pages.
        arguments = {"category": "evidence"}
        with _matrix_padded_to_the_bound():
            source = build_capability_catalog(**arguments)["provider_matrix"]
            data = self.assert_usable(_call(**arguments), arguments)
            self.assertIn("provider_matrix", data["size_limit"]["omitted_sections"])
            request = data["sections"]["provider_matrix"]["request"]
            first = self.assert_usable(_call(**request), request)
            self.assertEqual(first["sections"]["provider_matrix"]["included"], "paged")
            self.assert_same(self.section(data, "provider_matrix"), source)


class SizeLimitTests(_LiveShapedCatalog, _Crawler):
    """Reachable size-limit paths, forced with a small response limit."""

    def test_following_retrieval_recovers_every_section_under_a_small_limit(self):
        # Each limit is below the summary and the largest sections.
        for factor, limit in ((1.0, 16_000), (1.5, 18_000), (1.0, 12_000)):
            with self.subTest(factor=factor, limit=limit), self.grown(factor):
                catalog = build_capability_catalog()
                summary = self.crawl({}, limit)
                self.assertTrue(summary[0][1]["size_limit"]["omitted_sections"])
                for section in CATALOG_SECTIONS:
                    responses = self.crawl(
                        summary[0][1]["sections"][section]["request"], limit
                    )
                    recovered = (
                        self.gateway_rows(responses)
                        if section == "upstream_read_gateway"
                        else self.list_rows(responses, section)
                    )
                    self.assert_same(recovered, catalog[section])

    def test_every_filtered_section_crawl_recovers_its_rows(self):
        catalog = build_capability_view(response_limit=10**6)
        for status in ("", *STATUSES):
            for category in ("", RETIRED_CATEGORY, "evidence", "discovery"):
                filters = {k: v for k, v in (("status", status), ("category", category)) if v}
                source = build_capability_catalog(**filters)
                for section in CATALOG_SECTIONS:
                    with self.subTest(section=section, **filters):
                        responses = self.crawl(
                            {"detail_section": section, **filters}, 12_000
                        )
                        recovered = (
                            self.gateway_rows(responses)
                            if section == "upstream_read_gateway"
                            else self.list_rows(responses, section)
                        )
                        self.assert_same(recovered, source[section])
        self.assertTrue(catalog["category_values"])

    def test_an_oversize_section_is_paged_in_catalog_order(self):
        data = build_capability_view(detail_section="beta_native", response_limit=20_000)
        record = data["beta_native"]
        self.assertIs(record["paged"], True)
        self.assertEqual(record["item_count"], 91)  # HAMCP-860: + native ha_get_app; HAMCP-621: + list_themes; HAMCP-644: + create_config_entry_reload_plan; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-501 W6: + native ha_search; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-690: - run_held_read_canary
        self.assertEqual(record["page"]["offset"], 0)
        self.assertIs(record["page"]["final"], False)
        count = record["page"]["row_count"]
        self.assertGreaterEqual(count, 1)
        self.assertEqual(record["page"]["next_offset"], count)
        self.assertEqual(record["rows"], build_capability_catalog()["beta_native"][:count])
        [request] = record["retrieval"]
        arguments = dict(request["arguments"])
        self.assertTrue(arguments.pop("detail_cursor").startswith("lc1."))
        self.assertEqual(arguments, {"detail_section": "beta_native"})
        self.assertEqual(data["size_limit"]["retrieval"], record["retrieval"])
        self.assertEqual(data["size_limit"]["omitted_sections"], ["beta_native"])
        self.assertEqual(data["sections"]["beta_native"]["included"], "paged")
        for key in ("omitted", "item_names", "unpartitioned_items",
                    "retrieval_unavailable_reason"):
            self.assertNotIn(key, record)

    def test_the_largest_page_that_fits_is_served(self):
        # One more row than served would not fit; the page is not short.
        for arguments, limit in (
            ({"detail_section": "beta_native"}, 20_000),
            ({"detail_section": "provider_matrix", "category": "discovery"},
             DISCOVERY_PAGING_LIMIT),
        ):
            with self.subTest(**arguments), (
                _matrix_padded_to_the_bound()
                if arguments["detail_section"] == "provider_matrix"
                else nullcontext()
            ):
                data = build_capability_view(**arguments, response_limit=limit)
                section = arguments["detail_section"]
                record = data[section]
                count = record["page"]["row_count"]
                source = build_capability_catalog(
                    **{k: v for k, v in arguments.items() if k != "detail_section"}
                )[section]
                self.assertLess(count, len(source))
                longer = json.loads(json.dumps(data))
                longer[section]["rows"] = source[: count + 1]
                longer[section]["page"]["row_count"] = count + 1
                longer[section]["page"]["next_offset"] = count + 1
                self.assertGreater(
                    len(_compact({"data": longer})),
                    limit - capabilities.CATALOG_ENVELOPE_RESERVE_CHARS,
                )

    def test_a_category_filtered_oversize_section_pages_with_its_filters(self):
        with _matrix_padded_to_the_bound():
            responses = self.crawl(
                {"detail_section": "provider_matrix", "category": "discovery"},
                DISCOVERY_PAGING_LIMIT,
            )
            self.assertGreater(len(responses), 1)
            self.assert_same(
                self.list_rows(responses, "provider_matrix"),
                build_capability_catalog(category="discovery")["provider_matrix"],
            )

    def test_an_oversized_terminal_class_is_paged_at_the_real_cap(self):
        # R1-M1 at 60k: a class with both filters set, larger than the whole
        # response. The analysis rows are grown for it.
        with self.grown(60.0):
            filters = {"status": "beta_native", "category": "analysis"}
            source = build_capability_catalog(**filters)["beta_native"]
            self.assertEqual(len(source), 480)
            self.assertGreater(len(_compact(source)), LIMIT)
            responses = self.crawl({"detail_section": "beta_native", **filters}, LIMIT)
            self.assertGreaterEqual(len(responses), 3)
            self.assert_same(self.list_rows(responses, "beta_native"), source)

    def test_the_tool_never_reaches_the_envelope_truncation(self):
        small = replace(compatibility.SETTINGS, response_size_limit=24_000)
        with mock.patch.object(compatibility, "SETTINGS", small):
            for arguments in SHAPES:
                with self.subTest(**arguments):
                    text = _call(**arguments)
                    self.assertLessEqual(len(text), 24_000)
                    result = json.loads(text)
                    self.assertTrue(result["success"])
                    self.assertNotIn("response_completeness", result)
                    data = result["data"]
                    if data["size_limit"]["omitted_sections"]:
                        self.assertTrue(data["size_limit"]["retrieval"])

    def test_a_limit_too_small_for_one_row_says_so(self):
        # Below the default-size scope: the floor is stated, never a loop.
        data = build_capability_view(detail_section="beta_native", response_limit=6_000)
        record = data["beta_native"]
        self.assertEqual(record["reason"], "page_row_exceeds_response_limit")
        self.assertEqual(record["retrieval"], [])
        self.assertEqual(record["item_count"], 91)  # HAMCP-860: + native ha_get_app; HAMCP-621: + list_themes; HAMCP-644: + create_config_entry_reload_plan; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-501 W6: + native ha_search; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-690: - run_held_read_canary
        self.assertEqual(data["sections"]["beta_native"]["included"], "omitted_size_limit")


class SizeGuardTests(_LiveShapedCatalog):
    """The size guard's order, stopping point and statements, at limits
    derived from the measured sizes so each case hits one transition."""

    RESERVE = capabilities.CATALOG_ENVELOPE_RESERVE_CHARS

    def limit_dropping(self, arguments, *names):
        """A limit at which ``names`` together, and no fewer, must go."""

        full = build_capability_view(**arguments, response_limit=10**6)
        dropped = sum(len(_compact(full[name])) for name in names)
        last = len(_compact(full[names[-1]]))
        return len(_compact({"data": full})) + self.RESERVE - dropped + last // 2

    def test_the_largest_secondary_section_goes_first_and_only_as_needed(self):
        arguments = {"status": "transitional"}  # HAMCP-897: delegated has no matrix row
        limit = self.limit_dropping(arguments, "provider_matrix")
        data = build_capability_view(**arguments, response_limit=limit)
        self.assertEqual(data["size_limit"]["omitted_sections"], ["provider_matrix"])
        self.assertNotIn("provider_matrix", data)
        for name in ("upstream_read_gateway", "dynamic_upstream", "beta_native", "tools"):
            self.assertIn(name, data)
        entry = data["sections"]["provider_matrix"]
        self.assertEqual(entry["included"], "omitted_size_limit")
        self.assertEqual(data["size_limit"]["retrieval"], [_request_of(entry)])
        self.assertLessEqual(len(_compact({"data": data})), limit - self.RESERVE)

    def test_dropping_the_tool_index_names_every_list_it_carries(self):
        limit = self.limit_dropping({}, "upstream_read_gateway", "tool_index")
        data = build_capability_view(response_limit=limit)
        self.assertEqual(
            data["size_limit"]["omitted_sections"],
            ["upstream_read_gateway", "tool_index"],
        )
        self.assertIn("tools", data)
        self.assertEqual(
            data["size_limit"]["retrieval"],
            [_request_of(data["sections"][name]) for name in (
                "upstream_read_gateway", "tools", "beta_native", "dynamic_upstream")],
        )
        self.assertEqual(
            data["sections"]["upstream_read_gateway"]["included"], "omitted_size_limit"
        )

    def test_an_oversize_section_counts_its_size_statement_at_every_limit(self):
        # Stepping through each limit where the section's record changes shape
        # finds any limit at which part of the response was left unsized.
        # Each range starts above the smallest record the section can return.
        for arguments, limits in (
            ({"detail_section": "upstream_read_gateway"}, range(5_550, 5_900, 11)),
            ({"detail_section": "provider_matrix", "category": "discovery"},
             range(7_000, 12_000, 11)),
            ({"detail_section": "beta_native"}, range(10_000, 40_000, 23)),
        ):
            with self.subTest(**arguments):
                for limit in limits:
                    data = build_capability_view(**arguments, response_limit=limit)
                    self.assertLessEqual(
                        len(_compact({"data": data})), limit - self.RESERVE, limit
                    )


M1_FILTERS = {"status": "beta_native", "category": "governance"}
M1_ARGUMENTS = {"detail_section": "beta_native", **M1_FILTERS}
# The 9 governance rows page between 6,500 and 8,500 chars.
M1_LIMIT = 8_000


class ReviewReproductionTests(_LiveShapedCatalog, _Crawler):
    """Round-1 R1-M1, through the real callable and envelope."""

    def test_r1_m1_a_terminal_class_is_crawled_to_completion(self):
        source = build_capability_catalog(**M1_FILTERS)["beta_native"]
        self.assertEqual(len(source), 9)
        responses = self.crawl(M1_ARGUMENTS, M1_LIMIT)
        self.assertGreater(len(responses), 1)
        recovered = self.list_rows(responses, "beta_native")
        self.assert_same(recovered, source)
        names = [row["tool"] for row in recovered]
        self.assertEqual(len(names), len(set(names)))
        last = responses[-1][1]["beta_native"]
        self.assertIs(last["page"]["final"], True)
        self.assertEqual(last["retrieval"], [])
        self.assertEqual(responses[-1][1]["size_limit"]["retrieval"], [])

    def test_nominal_sections_are_complete_at_the_real_cap(self):
        for arguments in (M1_ARGUMENTS, {"detail_section": "upstream_read_gateway"}):
            with self.subTest(**arguments):
                data = self.assert_usable(_call(**arguments), arguments)
                self.assertEqual(data["sections"][arguments["detail_section"]]["included"], "full")
                self.assertEqual(data["size_limit"]["retrieval"], [])


class CursorTests(_LiveShapedCatalog, _Crawler):
    """A cursor is honored only for the catalog, section and filters it was
    issued for; anything else is refused and the crawl restarts."""

    def first_cursor(self, arguments=M1_ARGUMENTS, limit=M1_LIMIT):
        data = json.loads(_call_at(limit, **arguments))["data"]
        [request] = data["size_limit"]["retrieval"]
        return request["arguments"]

    def refusal(self, reason, cause, limit=M1_LIMIT, **arguments):
        result = json.loads(_call_at(limit, **arguments))
        self.assertFalse(result["success"], arguments)
        self.assertEqual(result["error_code"], "invalid_request")
        self.assertNotIn("data", result)
        details = result["details"]
        self.assertEqual(details["field"], "detail_cursor")
        self.assertEqual(details["reason"], reason)
        if cause is not None:
            self.assertEqual(details["cause"], cause)
        return details

    def assert_restart_works(self, details, limit=M1_LIMIT):
        restart = details["restart"]
        self.assertEqual(restart["tool"], "list_capabilities")
        self.assertNotIn("detail_cursor", restart["arguments"])
        self.assertTrue(json.loads(_call_at(limit, **restart["arguments"]))["success"])

    def test_a_cursor_from_a_changed_catalog_is_stale(self):
        arguments = self.first_cursor()
        changes = (
            ("BETA_NATIVE_CAPABILITIES", capabilities.BETA_NATIVE_CAPABILITIES[:-1]),
            ("CAPABILITIES", capabilities.CAPABILITIES[:-1]),
            ("CAPABILITY_PROVIDER_MATRIX", capabilities.CAPABILITY_PROVIDER_MATRIX[:-1]),
        )
        for name, value in changes:
            with self.subTest(changed=name), mock.patch.object(capabilities, name, value):
                details = self.refusal("stale_cursor", "catalog_changed", **arguments)
                self.assertEqual(
                    details["restart"]["arguments"],
                    {k: v for k, v in arguments.items() if k != "detail_cursor"},
                )
                self.assert_restart_works(details)
        # A changed Core admission projection changes the catalog too.
        with self.assertRaises(InvalidRequestError) as raised:
            build_capability_view(
                **arguments, response_limit=M1_LIMIT,
                core_admission={"status": "current", "generation": 99, "tools": {}},
            )
        self.assertEqual(raised.exception.details["reason"], "stale_cursor")
        # Unchanged, the same cursor still serves its page.
        self.assertTrue(json.loads(_call_at(M1_LIMIT, **arguments))["success"])

    def test_a_cursor_with_different_filters_is_refused(self):
        arguments = self.first_cursor()
        cursor = arguments["detail_cursor"]
        for filters in ({"status": "beta_native"}, {"category": "governance"},
                        {"status": "native", "category": "governance"}, {}):
            with self.subTest(**filters):
                details = self.refusal(
                    "invalid_cursor", "filter_mismatch",
                    detail_section="beta_native", detail_cursor=cursor, **filters,
                )
                self.assert_restart_works(details)

    def test_a_cursor_for_another_section_is_refused(self):
        arguments = self.first_cursor()
        for section in ("dynamic_upstream", "upstream_read_gateway", "tools"):
            with self.subTest(section=section):
                self.refusal(
                    "invalid_cursor", "section_mismatch",
                    **{**arguments, "detail_section": section},
                )

    def test_a_malformed_cursor_is_refused(self):
        cursor = self.first_cursor()["detail_cursor"]
        body, digest = cursor[len("lc1."):].split(".")
        flipped = ("B" if body[5] == "A" else "A")
        valid = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))

        def encoded(state):
            return capabilities._encode_cursor(state)

        malformed = {
            "garbage": "not-a-cursor",
            "prefix_only": "lc1.",
            "wrong_prefix": "lc2." + cursor[4:],
            "body_changed": f"lc1.{body[:5]}{flipped}{body[6:]}.{digest}",
            "digest_changed": f"lc1.{body}.{'0' * len(digest)}",
            "extra_part": cursor + ".x",
            "not_base64": "lc1.***.abc",
            "overlong": "lc1." + "A" * 3_000,
            # Correctly signed, so only the length bound refuses it.
            "overlong_signed": encoded({**valid, "ca": "x" * 3_000}),
            "missing_key": encoded({k: v for k, v in valid.items() if k != "o"}),
            "extra_key": encoded({**valid, "x": 1}),
            "negative_offset": encoded({**valid, "o": -1}),
            "string_offset": encoded({**valid, "o": "1"}),
            "boolean_offset": encoded({**valid, "o": True}),
            "unknown_section": encoded({**valid, "s": "planned"}),
            # HAMCP-877: no section has fields to page any more, and the
            # retired gateway block has no rows: no cursor may name them.
            "a_field": encoded({**valid, "f": "blocked_tools"}),
            "the_retired_gateway": encoded({**valid, "s": "upstream_read_gateway"}),
            "a_gateway_field": encoded(
                {**valid, "s": "upstream_read_gateway", "f": "blocked_tools"}
            ),
            "not_an_object": capabilities._encode_cursor([1, 2]),
        }
        for label, value in malformed.items():
            with self.subTest(label=label):
                details = self.refusal(
                    "invalid_cursor", "malformed",
                    **{**M1_ARGUMENTS, "detail_cursor": value},
                )
                self.assert_restart_works(details)

    def test_a_forged_position_past_the_end_is_refused(self):
        cursor = self.first_cursor()["detail_cursor"]
        state = json.loads(base64.urlsafe_b64decode(cursor[4:].split(".")[0] + "=="))
        for offset in (29, 10_000):
            with self.subTest(offset=offset):
                self.refusal(
                    "invalid_cursor", "position_out_of_range",
                    **{**M1_ARGUMENTS,
                       "detail_cursor": capabilities._encode_cursor({**state, "o": offset})},
                )

    def test_a_cursor_requires_a_detail_section(self):
        cursor = self.first_cursor()["detail_cursor"]
        for arguments in ({}, {"status": "beta_native"}, M1_FILTERS):
            with self.subTest(**arguments):
                details = self.refusal(
                    "cursor_requires_detail_section", None,
                    detail_cursor=cursor, **arguments,
                )
                self.assertNotIn("restart", details)
        with self.assertRaises(InvalidRequestError):
            build_capability_view(detail_cursor="anything")

    def test_an_unknown_section_is_refused_before_the_cursor(self):
        result = json.loads(_call(detail_section="everything", detail_cursor="x"))
        self.assertEqual(result["details"]["reason"], "unknown_section")

    def test_an_empty_cursor_is_the_first_page(self):
        for cursor in ("", "   "):
            with self.subTest(cursor=cursor):
                self.assertEqual(
                    json.loads(_call_at(M1_LIMIT, **M1_ARGUMENTS, detail_cursor=cursor))["data"]["beta_native"]["page"]["offset"],
                    0,
                )

    def test_a_cursor_names_its_section_field_filters_position_and_catalog(self):
        cursor = self.first_cursor()["detail_cursor"]
        state = json.loads(base64.urlsafe_b64decode(cursor[4:].split(".")[0] + "=="))
        self.assertEqual(
            {k: state[k] for k in ("s", "f", "st", "ca")},
            {"s": "beta_native", "f": None, "st": "beta_native", "ca": "governance"},
        )
        self.assertGreater(state["o"], 0)
        self.assertEqual(state["fp"], capabilities._catalog_fingerprint(None))


if __name__ == "__main__":
    unittest.main()
