"""HAMCP-748: whole-house integrity counts and paging well above two rows.

Architect ruling 2026-12-14 (Builder B note): E1a counts_only plus group_by
(at most 100 groups); E1b the finding_types and severities filters are the
per-type walk; E1c keep the 24,000-character compact page and slim the rows;
E1d continuation pages carry rows, cursor and counts only. LOAD rule: each
call renders its page a bounded number of times.

Every value is synthetic. The ids are long, like a real house's, so the page
weights are realistic; no house identifier appears.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
from ha_mcp_engineering.integrity import service as integrity_service  # noqa: E402
from ha_mcp_engineering.integrity.service import (  # noqa: E402
    COMPACT_PAGE_BUDGET_CHARS,
    OVER_COMPACT_PAGE_BUDGET,
    ConfigurationIntegrityAnalysisService,
)
from ha_mcp_engineering.tools import analysis  # noqa: E402

from tests import test_configuration_integrity_analysis as fixtures  # noqa: E402

RESPONSE_LIMIT = 60_000


def house_reference(i, j, *, state="on", target=None):
    value = fixtures.reference(
        target or f"sensor.synthetic_room_{i:04d}_multisensor_illuminance",
        source_id=f"{1700000000000 + i * 10 + j}",
        path=f"$.triggers[{j}].entity_id",
        source_state=state,
    )
    value["source_entity_id"] = f"automation.synthetic_room_{i:04d}_motion_lights_{j}"
    value["source_name"] = f"Synthetic room {i} motion lights {j}"
    return value


def house_bundle(*, missing=1_100, disabled=150, low=60, info=24, dynamic=60):
    """``missing + disabled + low + info + dynamic`` findings (1,394 by default)."""

    refs, states = [], {}
    for n in range(missing):
        refs.append(house_reference(n // 3, n % 3))
    for n in range(disabled):
        refs.append(house_reference(5_000 + n // 2, n % 2, state="off",
                                    target=f"sensor.synthetic_retired_{n:04d}_temperature"))
    for n in range(low):
        entity = f"sensor.synthetic_unknown_{n:04d}_battery_level"
        states[entity] = {"state": "unknown"}
        refs.append(house_reference(7_000 + n, 0, target=entity))
    for n in range(info):
        entity = f"sensor.synthetic_quiet_{n:04d}_signal_strength"
        states[entity] = {"state": "unknown"}
        refs.append(house_reference(8_000 + n, 0, state="off", target=entity))
    dynamics = [fixtures.dynamic(source_id=f"{1800000000000 + n}", path=f"$.actions[{n % 7}]")
                for n in range(dynamic)]
    return fixtures.bundle(references=refs, dynamics=dynamics, states=states)


def make_service(value=None):
    provider = fixtures.FakeProvider(value if value is not None else house_bundle())
    service = ConfigurationIntegrityAnalysisService(
        provider, clock=lambda: fixtures.ANALYSIS_TIME,
        cursor_key=b"synthetic-hamcp748-paging-key-00",
    )
    return service, provider


class Renders:
    """Counts the wrapper's page renders (one final screen per render)."""

    def __init__(self):
        self.count = 0
        self.original = analysis._final_screen

    def __call__(self, *args, **kwargs):
        self.count += 1
        return self.original(*args, **kwargs)


async def read(service, *, renders=None, **arguments):
    arguments = {"source_types": list(fixtures.SOURCE_TYPES), "include_orphan_candidates": False,
                 "detail_level": "compact", "limit": 100, "cursor": "", **arguments}
    renders = renders or Renders()
    with patch.object(analysis, "CONFIGURATION_INTEGRITY_ANALYSIS", SimpleNamespace(require=lambda: service)), \
            patch.object(analysis, "SETTINGS", SimpleNamespace(response_size_limit=RESPONSE_LIMIT, access_secret="")), \
            patch.object(analysis, "_final_screen", renders):
        raw = await analysis.configuration_integrity_analysis(**arguments)
    return raw, json.loads(raw)


async def walk(case, service, **arguments):
    """Every page of one walk, with its size and render count."""

    cursor, pages = "", []
    for _ in range(200):
        renders = Renders()
        raw, response = await read(service, cursor=cursor, renders=renders, **arguments)
        case.assertTrue(response["success"], response.get("error_code"))
        case.assertNotIn("response_completeness", response)
        pages.append(SimpleNamespace(raw=raw, data=response["data"], renders=renders.count,
                                     response=response))
        cursor = response["data"]["pagination"]["next_cursor"]
        if cursor is None:
            return pages
    case.fail("The walk did not terminate")


def expand(row, defaults):
    """A compact row with the page's declared defaults filled back in."""

    return {**defaults, **row}


class CountsOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_counts_only_returns_the_whole_analysis_totals_and_no_rows(self):
        service, provider = make_service()
        _raw, response = await read(service, counts_only=True)
        self.assertTrue(response["success"], response)
        data = response["data"]
        self.assertEqual(data["findings"], [])
        self.assertEqual(data["finding_count"], 1_394)
        self.assertEqual(sum(data["findings_by_type"].values()), 1_394)
        self.assertEqual(sum(data["findings_by_severity"].values()), 1_394)
        # The retired targets are missing from the registry too; "off" only
        # lowers their severity.
        self.assertEqual(data["findings_by_type"]["missing_entity_reference"], 1_250)
        self.assertEqual(data["findings_by_type"]["unresolved_dynamic_reference"], 60)
        # The first page's analysis sections are all present.
        for key in ("final_assessment", "source_coverage_matrix", "explicit_limitations",
                    "counter_semantics", "service_name_check", "bounded_sources"):
            with self.subTest(key=key):
                self.assertIn(key, data)
        self.assertEqual(len(provider.calls), 1)

    async def test_counts_only_equals_what_a_full_walk_delivers(self):
        service, _ = make_service()
        _raw, counts = await read(service, counts_only=True)
        service, _ = make_service()
        rows = [row for page in await walk(self, service) for row in page.data["findings"]]
        self.assertEqual(len(rows), counts["data"]["finding_count"])
        by_type = Counter(row["finding_type"] for row in rows)
        by_severity = Counter(row["severity"] for row in rows)
        for name, count in counts["data"]["findings_by_type"].items():
            self.assertEqual(by_type.get(name, 0), count, name)
        for name, count in counts["data"]["findings_by_severity"].items():
            self.assertEqual(by_severity.get(name, 0), count, name)

    async def test_counts_only_keeps_no_snapshot_and_says_how_to_read_rows(self):
        service, _ = make_service()
        _raw, response = await read(service, counts_only=True)
        pagination = response["data"]["pagination"]
        self.assertEqual(pagination["mode"], "counts_only")
        self.assertEqual(pagination["returned"], 0)
        self.assertEqual(pagination["total"], 1_394)
        self.assertIs(pagination["has_more"], False)
        self.assertIsNone(pagination["next_cursor"])
        self.assertEqual(pagination["how_to_walk"],
                         {"counts_only": False, "detail_level": "compact", "limit": 100,
                          "follow": "next_cursor"})
        self.assertEqual(len(service.pagination_snapshots._values), 0)
        self.assertNotIn("Findings were paginated; continue with the returned cursor.",
                         response["warnings"])

    async def test_counts_only_with_no_findings_names_no_walk(self):
        service, _ = make_service(fixtures.bundle())
        _raw, response = await read(service, counts_only=True)
        self.assertEqual(response["data"]["finding_count"], 0)
        self.assertIsNone(response["data"]["pagination"]["how_to_walk"])

    async def test_counts_only_with_a_cursor_is_refused_before_any_read(self):
        service, provider = make_service()
        _raw, first = await read(service, limit=5)
        cursor = first["data"]["pagination"]["next_cursor"]
        _raw, response = await read(service, counts_only=True, cursor=cursor)
        self.assertFalse(response["success"])
        self.assertEqual(response["error_code"], "invalid_request")
        self.assertEqual(response["details"]["field"], "counts_only")
        self.assertEqual(response["details"]["reason"], "first_page_only_when_cursor_absent")
        self.assertEqual(len(provider.calls), 1)

    async def test_group_by_without_counts_only_is_refused(self):
        service, provider = make_service()
        _raw, response = await read(service, group_by="target_entity")
        self.assertFalse(response["success"])
        self.assertEqual(response["error_code"], "invalid_request")
        self.assertEqual(response["details"]["field"], "group_by")
        self.assertEqual(response["details"]["reason"], "counts_only_required")
        self.assertEqual(provider.calls, [])

    async def test_an_unsupported_group_by_or_counts_only_value_is_refused(self):
        service, provider = make_service()
        for arguments in ({"counts_only": True, "group_by": "area"},
                          {"counts_only": "yes"}):
            with self.subTest(arguments=arguments):
                raw = await integrity_service_refusal(self, service, **arguments)
                self.assertEqual(raw["reason"], raw["expected"])
        self.assertEqual(provider.calls, [])

    async def test_counts_by_type_is_the_per_type_count(self):
        # E1b: counts mode with a finding_types filter answers one type.
        service, _ = make_service()
        _raw, response = await read(service, counts_only=True,
                                    finding_types=["unresolved_dynamic_reference"])
        self.assertEqual(response["data"]["finding_count"], 60)
        self.assertEqual(response["data"]["findings_by_type"]["missing_entity_reference"], 0)


async def integrity_service_refusal(case, service, **arguments):
    """The service's own refusal detail for an argument the tool schema would block."""

    from ha_mcp_engineering.errors import InvalidRequestError

    try:
        await service.analyze(source_types=list(fixtures.SOURCE_TYPES), finding_types=[],
                              include_orphan_candidates=False, detail_level="compact",
                              limit=100, cursor="", **arguments)
    except InvalidRequestError as exc:
        details = exc.details
        field = details["field"]
        case.assertIn(field, {"group_by", "counts_only"})
        expected = "unsupported_value" if field == "group_by" else "boolean_required"
        return {"reason": details["reason"], "expected": expected}
    case.fail("The service accepted an unsupported value")


class GroupByTests(unittest.IsolatedAsyncioTestCase):
    async def test_groups_by_target_entity_are_ranked_and_reconcile(self):
        service, _ = make_service()
        _raw, response = await read(service, counts_only=True, group_by="target_entity")
        grouping = response["data"]["groups"]
        self.assertEqual(grouping["group_by"], "target_entity")
        groups = grouping["by_target_entity"]
        self.assertLessEqual(len(groups), 100)
        counts = [group["finding_count"] for group in groups]
        self.assertEqual(counts, sorted(counts, reverse=True))
        # Three automations reference each missing room sensor.
        self.assertEqual(groups[0]["finding_count"], 3)
        self.assertEqual(groups[0]["source_object_count"], 3)
        self.assertEqual(grouping["returned_groups"] + grouping["omitted_groups"],
                         grouping["total_groups"])
        # Dynamic references have no target entity and are counted apart.
        self.assertEqual(grouping["ungrouped_finding_count"], 60)
        self.assertEqual(response["data"]["unique_target_entity_count"], grouping["total_groups"])

    async def test_groups_by_source_object_match_a_walk(self):
        service, _ = make_service()
        _raw, response = await read(service, counts_only=True, group_by="source_object")
        grouping = response["data"]["groups"]
        groups = grouping["by_source_object"]
        service, _ = make_service()
        rows = [row for page in await walk(self, service) for row in page.data["findings"]]
        tally = Counter((row.get("source_type"), row.get("source_id")) for row in rows
                        if row.get("source_type") and row.get("source_id"))
        for group in groups:
            self.assertEqual(group["finding_count"],
                             tally[(group["source_type"], group["source_id"])])
        self.assertEqual(grouping["total_groups"], len(tally))
        self.assertEqual(response["data"]["unique_source_object_count"], len(tally))

    async def test_group_count_is_bounded_at_one_hundred(self):
        # 2,050 distinct targets: the 2,000-finding cap applies, then 100 groups.
        refs = [house_reference(n, 0, target=f"sensor.synthetic_distinct_{n:05d}_power")
                for n in range(2_050)]
        service, _ = make_service(fixtures.bundle(references=refs))
        raw, response = await read(service, counts_only=True, group_by="target_entity",
                                   detail_level="standard")
        grouping = response["data"]["groups"]
        self.assertEqual(response["data"]["finding_count"], 2_000)
        self.assertEqual(grouping["returned_groups"], 100)
        self.assertEqual(len(grouping["by_target_entity"]), 100)
        self.assertEqual(grouping["total_groups"], 2_000)
        self.assertEqual(grouping["omitted_groups"], 1_900)
        self.assertLessEqual(len(raw), RESPONSE_LIMIT)

    async def test_groups_shrink_to_fit_the_compact_page_and_say_so(self):
        long = "x" * 180
        refs = [house_reference(n, 0, target=f"sensor.synthetic_{long}_{n:05d}")
                for n in range(400)]
        service, _ = make_service(fixtures.bundle(references=refs))
        raw, response = await read(service, counts_only=True, group_by="target_entity")
        self.assertTrue(response["success"], response)
        grouping = response["data"]["groups"]
        self.assertLess(grouping["returned_groups"], 100)
        self.assertGreater(grouping["returned_groups"], 0)
        self.assertEqual(grouping["omitted_groups"], 400 - grouping["returned_groups"])
        self.assertEqual(grouping["clamp_reason"], "compact_page_budget")
        self.assertLessEqual(len(raw), COMPACT_PAGE_BUDGET_CHARS)


class WholeHouseWalkTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_1394_finding_walk_takes_at_most_26_calls_under_the_bound(self):
        service, provider = make_service()
        pages = await walk(self, service)
        rows = [row for page in pages for row in page.data["findings"]]
        ids = [row["finding_id"] for row in rows]
        self.assertEqual(len(ids), 1_394)
        self.assertEqual(len(set(ids)), 1_394)
        # Ruling E1c target: about 25-30 calls for 1,394. Measured on this
        # fixture: 34 before HAMCP-748 (d5fe4b3b), 24 after.
        self.assertLessEqual(len(pages), 26)
        for page in pages:
            self.assertLessEqual(len(page.raw), COMPACT_PAGE_BUDGET_CHARS)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(len(service.pagination_snapshots._values), 0)

    async def test_a_2000_finding_walk_delivers_every_finding_once(self):
        service, _ = make_service(house_bundle(missing=2_100, disabled=0, low=0, info=0, dynamic=0))
        pages = await walk(self, service)
        ids = [row["finding_id"] for page in pages for row in page.data["findings"]]
        self.assertEqual(len(ids), 2_000)
        self.assertEqual(len(set(ids)), 2_000)
        self.assertEqual(pages[0].data["finding_count"], 2_000)
        # 48 before HAMCP-748 (d5fe4b3b), 35 after.
        self.assertLessEqual(len(pages), 36)

    async def test_each_call_renders_its_page_at_most_three_times(self):
        # LOAD: about 7 renders a page before HAMCP-748. A continuation page
        # needs two (the estimate and one more row); the first page one more.
        service, _ = make_service(house_bundle(missing=2_100, disabled=0, low=0, info=0, dynamic=0))
        pages = await walk(self, service)
        self.assertLessEqual(pages[0].renders, 3)
        for page in pages[1:]:
            self.assertLessEqual(page.renders, 2)

    async def test_every_detail_level_walk_is_complete(self):
        for level in ("summary", "standard", "evidence"):
            with self.subTest(level=level):
                service, _ = make_service(house_bundle(missing=300, disabled=40, low=10,
                                                       info=5, dynamic=5))
                pages = await walk(self, service, detail_level=level)
                ids = [row["finding_id"] for page in pages for row in page.data["findings"]]
                self.assertEqual(len(ids), 360)
                self.assertEqual(len(set(ids)), 360)
                for page in pages:
                    self.assertLessEqual(page.renders, 3)


CONTINUATION_KEYS = {
    "envelope", "analysis_timestamp", "final_assessment", "result_status",
    "finding_count", "findings_by_severity", "findings_by_source_type",
    "unique_source_object_count", "unique_target_entity_count",
    "unique_orphan_candidate_count", "unresolved_dynamic_reference_count",
    "manual_review_required", "severity_filter", "findings",
    "evidence_references", "compact_row_defaults", "pagination",
}
# The scalar totals and the review flag every page repeats (HAMCP-491, rc5).
CONTINUATION_TOTALS = (
    "final_assessment", "finding_count", "findings_by_severity", "findings_by_source_type",
    "unique_source_object_count", "unique_target_entity_count",
    "unique_orphan_candidate_count", "unresolved_dynamic_reference_count",
    "manual_review_required",
)


class ContinuationTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_continuation_page_carries_rows_cursor_and_counts_only(self):
        for level in ("compact", "standard"):
            with self.subTest(level=level):
                service, _ = make_service()
                _raw, first = await read(service, detail_level=level)
                _raw, second = await read(service, detail_level=level,
                                          cursor=first["data"]["pagination"]["next_cursor"])
                self.assertLessEqual(set(second["data"]), CONTINUATION_KEYS)
                self.assertEqual(second["data"]["envelope"], "continuation")
                self.assertEqual(set(integrity_service.CONTINUATION_KEYS) | {"envelope"},
                                 CONTINUATION_KEYS)
                for key in ("bounded_sources", "service_name_check", "findings_by_type",
                            "source_coverage_matrix", "explicit_limitations", "counter_semantics",
                            "dynamic_reference_summary", "index_and_cache_provenance",
                            "timing_details"):
                    self.assertNotIn(key, second["data"])
                    self.assertIn(key, first["data"])
                for key in CONTINUATION_TOTALS:
                    self.assertEqual(second["data"][key], first["data"][key], key)
                # No filter, so no disclosure on either page.
                self.assertNotIn("severity_filter", second["data"])

    async def test_a_standard_continuation_keeps_its_rows_evidence(self):
        service, _ = make_service()
        _raw, first = await read(service, detail_level="standard", limit=30)
        _raw, second = await read(service, detail_level="standard", limit=30,
                                  cursor=first["data"]["pagination"]["next_cursor"])
        cited = {ref for row in second["data"]["findings"] for ref in row["evidence_references"]}
        given = {item["reference_id"] for item in second["data"]["evidence_references"]}
        self.assertTrue(cited)
        self.assertLessEqual(cited, given)

    async def test_a_continuation_summary_keeps_the_assessment(self):
        service, _ = make_service()
        _raw, first = await read(service)
        _raw, second = await read(service, cursor=first["data"]["pagination"]["next_cursor"])
        self.assertEqual(first["data"]["final_assessment"], "review_required")
        self.assertEqual(second["data"]["final_assessment"], "review_required")
        self.assertEqual(second["summary"], first["summary"])

    async def test_the_continuation_warning_says_where_the_metadata_is(self):
        service, _ = make_service()
        _raw, first = await read(service)
        _raw, second = await read(service, cursor=first["data"]["pagination"]["next_cursor"])
        self.assertIn(integrity_service.CONTINUATION_WARNING, second["warnings"])
        for name in ("coverage", "limitations", "first page"):
            self.assertIn(name, integrity_service.CONTINUATION_WARNING)


class CompactRowTests(unittest.IsolatedAsyncioTestCase):
    async def test_compact_rows_omit_only_the_declared_defaults(self):
        service, _ = make_service()
        _raw, compact = await read(service, limit=100)
        defaults = compact["data"]["compact_row_defaults"]
        self.assertEqual(defaults, {"confidence": "exact", "disabled_classification": "not_disabled",
                                    "manual_review_required": True, "remediation_required": True})
        service, _ = make_service()
        _raw, standard = await read(service, detail_level="standard", limit=30)
        by_id = {row["finding_id"]: row for row in standard["data"]["findings"]}
        compared = 0
        for row in compact["data"]["findings"]:
            if row["finding_id"] not in by_id:
                continue
            full = expand(row, defaults)
            for key in defaults:
                if key in by_id[row["finding_id"]]:
                    self.assertEqual(full[key], by_id[row["finding_id"]][key], key)
            compared += 1
        self.assertGreater(compared, 10)

    async def test_a_non_default_value_is_kept_on_the_row(self):
        refs = [house_reference(n, 0, target=f"sensor.synthetic_disabled_{n:04d}_power")
                for n in range(5)]
        registry = {ref["target_entity_id"]: {"platform": "demo", "disabled_by": "user"}
                    for ref in refs}
        service, _ = make_service(fixtures.bundle(references=refs, registry=registry))
        _raw, response = await read(service)
        rows = response["data"]["findings"]
        self.assertEqual(len(rows), 5)
        for row in rows:
            self.assertEqual(row["disabled_classification"], "user_disabled")

    async def test_the_defaults_are_declared_on_every_compact_page(self):
        service, _ = make_service()
        pages = await walk(self, service)
        for page in pages:
            self.assertIn("compact_row_defaults", page.data)

    async def test_no_defaults_are_declared_off_the_compact_level(self):
        service, _ = make_service()
        _raw, response = await read(service, detail_level="standard", limit=30)
        self.assertNotIn("compact_row_defaults", response["data"])
        self.assertIn("confidence", response["data"]["findings"][0])

    async def test_the_path_count_appears_only_when_paths_are_cut(self):
        value = house_bundle(missing=3, disabled=0, low=0, info=0, dynamic=0)
        value.exact_references.extend(
            fixtures.reference("sensor.synthetic_many_paths", source_id="paths",
                               path=f"$.choose[{i}].conditions[0].entity_id")
            for i in range(5))
        service, _ = make_service(deepcopy(value))
        _raw, response = await read(service)
        for row in response["data"]["findings"]:
            if row.get("target_entity_id") == "sensor.synthetic_many_paths":
                self.assertEqual(row["configuration_path_count"], 5)
                self.assertEqual(len(row["configuration_paths"]), 3)
            else:
                self.assertNotIn("configuration_path_count", row)


class PageSearchTests(unittest.IsolatedAsyncioTestCase):
    """The estimate never changes which page is chosen: the largest that fits."""

    async def test_the_largest_fitting_page_is_found_for_any_verdict(self):
        for largest in (1, 2, 17, 63, 99, 100):
            with self.subTest(largest=largest):
                service, _ = make_service()
                probes, accepted = [], []

                def page_fits(output, largest=largest):
                    size = len(output.data["findings"])
                    probes.append(size)
                    if size <= largest:
                        accepted.append(size)
                    return size <= largest

                output = await service.analyze(
                    source_types=list(fixtures.SOURCE_TYPES), finding_types=[],
                    include_orphan_candidates=False, detail_level="compact", limit=100,
                    cursor="", page_fits=page_fits, page_budget_chars=20_000)
                self.assertEqual(len(output.data["findings"]), largest)
                pagination = output.data["pagination"]
                self.assertEqual(pagination["returned"], largest)
                if largest < 100:
                    self.assertIs(pagination["clamped"], True)
                    self.assertEqual(pagination["clamp_reason"], "response_size_limit")
                # The returned page is the last one the wrapper accepted (the
                # wrapper sends its last accepted render), and accepted sizes
                # only grow.
                self.assertEqual(accepted[-1], largest)
                self.assertEqual(accepted, sorted(accepted))
                # A gallop from the estimate and a bisection: logarithmic.
                self.assertLessEqual(len(probes), 16)

    async def test_a_page_cut_by_the_unpredicted_bound_names_that_bound(self):
        # Only the first probe fits, so the returned size was rendered before
        # any probe failed, under the predicted reason. The page returned must
        # name the bound that actually cut it and be the last one accepted.
        cases = (("compact", False, "response_size_limit"),
                 ("standard", OVER_COMPACT_PAGE_BUDGET, "compact_page_budget"))
        for detail_level, rejected, reason in cases:
            with self.subTest(detail_level=detail_level):
                service, _ = make_service()
                accepted = []

                def page_fits(output, rejected=rejected):
                    size = len(output.data["findings"])
                    if accepted and size > len(accepted[0].data["findings"]):
                        return rejected
                    accepted.append(output)
                    return True

                output = await service.analyze(
                    source_types=list(fixtures.SOURCE_TYPES), finding_types=[],
                    include_orphan_candidates=False, detail_level=detail_level,
                    limit=100, cursor="", page_fits=page_fits,
                    page_budget_chars=20_000)
                self.assertLess(len(output.data["findings"]), 100)
                self.assertEqual(output.data["pagination"]["clamp_reason"], reason)
                self.assertIs(accepted[-1], output)

    async def test_a_group_list_cut_by_the_unpredicted_bound_names_that_bound(self):
        service, _ = make_service()
        accepted = []

        def page_fits(output):
            size = len(output.data["groups"]["by_target_entity"])
            if accepted and size > len(accepted[0].data["groups"]["by_target_entity"]):
                return False
            accepted.append(output)
            return True

        output = await service.analyze(
            source_types=list(fixtures.SOURCE_TYPES), finding_types=[],
            include_orphan_candidates=False, detail_level="compact", limit=100,
            cursor="", counts_only=True, group_by="target_entity",
            page_fits=page_fits, page_budget_chars=20_000)
        grouping = output.data["groups"]
        self.assertLess(grouping["returned_groups"], 100)
        self.assertEqual(grouping["clamp_reason"], "response_size_limit")
        self.assertIs(accepted[-1], output)

    async def test_no_fitting_page_is_still_refused(self):
        service, _ = make_service()
        from ha_mcp_engineering.errors import GovernanceError

        with self.assertRaises(GovernanceError):
            await service.analyze(
                source_types=list(fixtures.SOURCE_TYPES), finding_types=[],
                include_orphan_candidates=False, detail_level="compact", limit=100,
                cursor="", page_fits=lambda output: False, page_budget_chars=20_000)


if __name__ == "__main__":
    unittest.main()
