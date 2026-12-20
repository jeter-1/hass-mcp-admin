"""HAMCP-819 (AM5): a scoped direct dependency finding left out at a bound is disclosed.

``incident_correlation`` and ``handoff_generation`` cap the dependency index's
direct findings for a focus scope. Before HAMCP-819 four literal caps cut them
with no disclosure:

* the incident scoped selection (500), which feeds the relationship events and
  the integrity context;
* the incident relationship events (200);
* the incident integrity context's dynamic references (100);
* the handoff static dependency items (200).

Each cap is now a named constant. A finding it leaves out is counted and
disclosed in the same pattern as HAMCP-267 and HAMCP-508: a named
``*_limit_exceeded`` limitation, a count-bearing warning placed first so the
ten-warning bound keeps it, ``items_withheld`` and a partial row. The
dependency_index row is required, so its omission alone makes the result
partial; the configuration_integrity row is not required, so its omissions
alone do not. An omitted event or item also marks the timeline or the handoff
item list truncated. Omissions are limitations, never read failures. Below and
at each bound nothing changes.

The public row keeps ten warnings and counts the rest in ``warnings_omitted``,
so no provider cuts a row's warnings before that count (PR792-R1-M1).

The real index, the real services and a synthetic home are used; the direct
findings are synthetic ``DependencyFinding`` rows placed in the index snapshot.
Every value is synthetic. No live dependency is used.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.dependency.models import DependencyFinding, DynamicReference, SourceCoverageItem  # noqa: E402
from ha_mcp_engineering.handoff import provider as handoff_provider  # noqa: E402
from ha_mcp_engineering.incident import provider as incident_provider  # noqa: E402
from tests import test_hamcp267_reference_store_consumers as t267  # noqa: E402
from tests.test_hamcp227_global_sources import FakeReader, Home, registry_row  # noqa: E402


MISSING = "light.synthetic_819_missing"
PRESENT = "light.synthetic_819_present"
AUTOMATION = "synthetic_819_source"
DEPENDENCY_LIMIT = "dependency_index_scoped_finding_limit_exceeded"
INTEGRITY_LIMIT = "configuration_integrity_scoped_finding_limit_exceeded"
DYNAMIC_LIMIT = "configuration_integrity_dynamic_reference_limit_exceeded"
FINDING_LIMIT = "configuration_integrity_finding_limit_exceeded"
TIMELINE_WARNING = "Bounded normalized-event retention was reached."
ITEM_WARNING = "The bounded handoff item retention limit was reached."


def finding(index: int, target: str) -> DependencyFinding:
    return DependencyFinding(
        evidence_id=f"synthetic_819_ev_{index:04d}", target_entity_id=target,
        source_type="automation", source_id=f"synthetic_819_{index:04d}",
        source_entity_id=f"automation.synthetic_819_{index:04d}", source_name=f"Synthetic 819 {index}",
        relation="action_target", config_path=f"$.actions[0].target.entity_id[{index}]",
    )


def dynamic(index: int) -> DynamicReference:
    return DynamicReference(
        evidence_id=f"synthetic_819_dyn_{index:04d}", source_type="automation", source_id=AUTOMATION,
        config_path=f"$.actions[{index}].target.entity_id", warning="Synthetic dynamic entity selection.",
    )


class CapHarness(t267.Harness):
    async def setup_direct(self, count: int, target: str, *, dynamic_count: int = 0):
        extra_states, extra_registry = [], []
        if target == PRESENT:
            extra_states.append({"entity_id": target, "state": "on", "attributes": {}})
            extra_registry.append(registry_row(target))
        await self.setup_home(Home(scenes=False, extra_states=extra_states, extra_registry=extra_registry),
                              FakeReader({"lovelace": {"views": []}}))
        snapshot = self.index.snapshot
        self.assertFalse([item for item in snapshot.findings if item.target_entity_id == target])
        self.index.snapshot = replace(
            snapshot,
            findings=tuple(snapshot.findings) + tuple(finding(i, target) for i in range(count)),
            dynamic_references=tuple(snapshot.dynamic_references) + tuple(dynamic(i) for i in range(dynamic_count)),
        )

    def supported_sources_only(self):
        # Without the unsupported-source rows the index row is complete, so
        # the change under test is what makes it partial.
        snapshot = self.index.snapshot
        self.index.snapshot = replace(snapshot, coverage=tuple(
            row for row in snapshot.coverage if row.provider != "none"))

    def add_source_row(self, *, failed_items=0, warnings=0):
        # A synthetic supported source row whose own failures and warnings the
        # dependency_index row carries.
        row = SourceCoverageItem(
            "synthetic_819_source", "engineering", "synthetic_819_reader", "partial",
            failed_item_count=failed_items,
            warnings=[f"synthetic 819 source warning {index:02d}" for index in range(warnings)])
        self.index.snapshot = replace(self.index.snapshot, coverage=(*self.index.snapshot.coverage, row))

    def assert_row(self, row, limitation, omitted, available, bound):
        self.assertEqual(row["failed_items"], 0)
        self.assertIsNone(row["failure_category"])
        warnings = [item for item in row["warnings"] if item.startswith(f"{limitation}:")]
        if omitted:
            self.assertEqual(row["completeness"], "partial")
            self.assertIn(limitation, row["coverage_limitations"])
            self.assertGreaterEqual(row["items_withheld"], omitted)
            # First, so the ten-warning public bound never hides it.
            self.assertTrue(row["warnings"][0].startswith(f"{limitation}: {omitted} of {available} "),
                            row["warnings"])
            self.assertEqual(len(warnings), 1, row["warnings"])
            self.assertIn(f"; {available - omitted} kept.", warnings[0])
            # The warning names the bound that applies to this row.
            self.assertIn(f" withheld beyond the bounded {bound}; ", warnings[0])
        else:
            self.assertNotIn(limitation, row["coverage_limitations"])
            self.assertFalse(warnings, row["warnings"])

    async def incident_bundle(self, focus, *, dependency=True, integrity=True, automation_id=""):
        query = {**t267.INCIDENT_VALUES, "include_dependency_context": dependency,
                 "include_integrity_context": integrity, "include_reliability_context": False}
        bundle = await self.incident_service.provider.collect({
            **query, "focus_entity_id": focus, "automation_id": automation_id,
            "analysis_timestamp": "2026-12-20T12:00:00+00:00"})
        output = await self.incident_service.analyze(
            focus_entity_id=focus, automation_id=automation_id, **query)
        return bundle, output, t267.rows(output.data)


class ConstantTests(unittest.TestCase):
    def test_each_cap_is_a_named_constant_with_its_shipped_value(self):
        self.assertEqual(500, incident_provider.MAX_SCOPED_DEPENDENCY_FINDINGS)
        self.assertEqual(200, incident_provider.MAX_DEPENDENCY_RELATIONSHIP_EVENTS)
        self.assertEqual(100, incident_provider.MAX_INTEGRITY_DYNAMIC_REFERENCES)
        self.assertEqual(200, handoff_provider.MAX_HANDOFF_DEPENDENCY_FINDINGS)


class IncidentRelationshipEventCapTests(CapHarness):
    """The relationship-event bound (200) on the dependency_index row."""

    async def test_event_bound_199_200_201(self):
        for count in (199, 200, 201):
            with self.subTest(count=count):
                await self.setup_direct(count, PRESENT)
                bundle, output, matrix = await self.incident_bundle(PRESENT, integrity=False)
                events = [item for item in bundle.events if item.event_type == "dependency_relationship"]
                self.assertEqual(len(events), min(count, 200))
                omitted = max(0, count - 200)
                self.assert_row(matrix["dependency_index"], DEPENDENCY_LIMIT, omitted, count, 200)
                self.assertEqual(matrix["dependency_index"]["items_withheld"], omitted)
                self.assertEqual(bundle.timeline_truncated, bool(omitted))
                self.assertEqual(TIMELINE_WARNING in output.warnings, bool(omitted))
                if omitted:
                    self.assertEqual(output.data["result_status"], "partial")

    async def test_the_disclosure_survives_cursor_continuation(self):
        # A missing target gives one integrity hypothesis per reference, so pages exist.
        await self.setup_direct(201, MISSING)
        first = await self.incident(MISSING, limit=1)
        cursor = first.data["pagination"]["next_cursor"]
        self.assertTrue(cursor)
        page = await self.incident(MISSING, limit=1, cursor=cursor)
        self.assertEqual(page.data["result_status"], "partial")
        self.assert_row(t267.rows(page.data)["dependency_index"], DEPENDENCY_LIMIT, 1, 201, 200)


class IncidentSelectionCapTests(CapHarness):
    """The scoped selection bound (500) that feeds the integrity context."""

    async def test_selection_bound_499_500_501_present_target(self):
        for count in (499, 500, 501):
            with self.subTest(count=count):
                await self.setup_direct(count, PRESENT)
                bundle, output, matrix = await self.incident_bundle(PRESENT, dependency=False)
                not_assessed = max(0, count - 500)
                # Without dependency context, the index row discloses the selection bound.
                self.assert_row(matrix["dependency_index"], DEPENDENCY_LIMIT, not_assessed, count, 500)
                row = matrix["configuration_integrity"]
                self.assert_row(row, INTEGRITY_LIMIT, not_assessed, count, 500)
                self.assertEqual(row["completeness"], "partial" if not_assessed else "complete")
                self.assertEqual(bundle.integrity_findings, [])
                self.assertFalse(bundle.timeline_truncated)
                if not_assessed:
                    self.assertEqual(output.data["result_status"], "partial")

    async def test_selection_bound_499_500_501_missing_target(self):
        for count in (499, 500, 501):
            with self.subTest(count=count):
                await self.setup_direct(count, MISSING)
                bundle, _output, matrix = await self.incident_bundle(MISSING)
                # Only the selected (at most 500) references are classified.
                self.assertEqual(len(bundle.integrity_findings), 200)
                row = matrix["configuration_integrity"]
                self.assert_row(row, INTEGRITY_LIMIT, max(0, count - 500), count, 500)
                self.assertIn(FINDING_LIMIT, row["coverage_limitations"])
                self.assertTrue(any(item.startswith(f"integrity_finding_limit: {min(count, 500) - 200} ")
                                    for item in row["warnings"]), row["warnings"])
                # With dependency context the index row discloses the event bound.
                self.assert_row(matrix["dependency_index"], DEPENDENCY_LIMIT, count - 200, count, 200)
                self.assertTrue(bundle.timeline_truncated)


class IncidentOmissionAloneTests(CapHarness):
    """PR792-R1-H2: with only supported sources, the omission makes the row and result partial."""

    async def check(self, count, bound, *, dependency, integrity):
        await self.setup_direct(count, PRESENT)
        self.supported_sources_only()
        bundle, output, matrix = await self.incident_bundle(PRESENT, dependency=dependency, integrity=integrity)
        omitted = count > bound
        row = matrix["dependency_index"]
        self.assertEqual(row["completeness"], "partial" if omitted else "complete")
        self.assertEqual(row["items_withheld"], count - bound if omitted else 0)
        self.assertEqual(row["failed_items"], 0)
        self.assertEqual(output.data["result_status"], "partial" if omitted else "success")
        return bundle

    async def test_the_event_bound_alone(self):
        for count in (200, 201):
            with self.subTest(count=count):
                bundle = await self.check(count, 200, dependency=True, integrity=False)
                self.assertEqual(bundle.timeline_truncated, count > 200)

    async def test_the_selection_bound_alone(self):
        for count in (500, 501):
            with self.subTest(count=count):
                bundle = await self.check(count, 500, dependency=False, integrity=True)
                self.assertFalse(bundle.timeline_truncated)


class IncidentWarningCountTests(CapHarness):
    """PR792-R1-M1 class: the incident dependency_index row counts every withheld warning."""

    async def test_every_withheld_warning_is_counted(self):
        for count, source_warnings, omitted in ((0, 10, 0), (0, 12, 2), (201, 10, 1), (201, 12, 3)):
            with self.subTest(count=count, source_warnings=source_warnings):
                await self.setup_direct(count, PRESENT)
                self.supported_sources_only()
                self.add_source_row(warnings=source_warnings)
                _bundle, _output, matrix = await self.incident_bundle(PRESENT, integrity=False)
                row = matrix["dependency_index"]
                self.assertEqual(len(row["warnings"]), 10)
                self.assertEqual(row["warnings_omitted"], omitted)
                if count:
                    self.assertTrue(row["warnings"][0].startswith(f"{DEPENDENCY_LIMIT}: 1 of 201 "), row["warnings"])


class IncidentDynamicReferenceCapTests(CapHarness):
    """The integrity context's dynamic-reference bound (100)."""

    async def test_dynamic_bound_99_100_101(self):
        for count in (99, 100, 101):
            with self.subTest(count=count):
                await self.setup_direct(0, PRESENT, dynamic_count=count)
                bundle, _output, matrix = await self.incident_bundle(
                    PRESENT, dependency=False, automation_id=AUTOMATION)
                dynamic_findings = [item for item in bundle.integrity_findings
                                    if item.get("finding_type") == "unresolved_dynamic_reference"]
                self.assertEqual(len(dynamic_findings), min(count, 100))
                not_assessed = max(0, count - 100)
                row = matrix["configuration_integrity"]
                self.assert_row(row, DYNAMIC_LIMIT, not_assessed, count, 100)
                self.assertEqual(row["completeness"], "partial" if not_assessed else "complete")
                self.assertEqual(row["items_withheld"], not_assessed)
                self.assertNotIn(INTEGRITY_LIMIT, row["coverage_limitations"])


class HandoffStaticFindingCapTests(CapHarness):
    """The handoff static dependency item bound (200)."""

    async def check(self, count, *, incident_context):
        bundle = await self.handoff_service.provider._collect({
            **t267.HANDOFF_VALUES, "focus_entity_ids": [PRESENT], "include_incident_context": incident_context})
        output = await self.handoff([PRESENT], include_incident_context=incident_context)
        items = [item for item in bundle.items if item.title == "Static dependency relationship"]
        self.assertEqual(len(items), min(count, 200))
        omitted = max(0, count - 200)
        row = t267.rows(output.data)["dependency_index"]
        self.assert_row(row, DEPENDENCY_LIMIT, omitted, count, 200)
        self.assertEqual(row["items_withheld"], omitted)
        for item in items:
            self.assertEqual(DEPENDENCY_LIMIT in item.coverage_limitations, bool(omitted))
        self.assertEqual(bundle.item_truncated, bool(omitted))
        self.assertEqual(ITEM_WARNING in output.warnings, bool(omitted))
        if omitted:
            self.assertEqual(output.data["result_status"], "partial")

    async def test_static_bound_199_200_201(self):
        for count in (199, 200, 201):
            await self.setup_direct(count, PRESENT)
            for incident_context in (False, True):
                with self.subTest(count=count, incident_context=incident_context):
                    await self.check(count, incident_context=incident_context)

    async def test_the_omission_alone_makes_the_row_partial(self):
        # With only supported sources the row is complete up to the bound, so
        # the omission is what makes it partial.
        for count in (200, 201):
            with self.subTest(count=count):
                await self.setup_direct(count, PRESENT)
                self.supported_sources_only()
                output = await self.handoff([PRESENT], include_incident_context=False)
                row = t267.rows(output.data)["dependency_index"]
                self.assertEqual(row["completeness"], "partial" if count > 200 else "complete")
                self.assertEqual(row["failed_items"], 0)

    async def test_the_incident_rows_warnings_are_counted(self):
        # PR792-R1-M1 class: the handoff's incident_correlation row keeps ten
        # of the incident warnings and counts the rest.
        await self.setup_direct(0, PRESENT)
        provider = self.handoff_service.provider
        for total, omitted in ((10, 0), (15, 5)):
            with self.subTest(total=total):
                result = SimpleNamespace(data={}, partial=True,
                                         warnings=[f"synthetic 819 incident warning {index:02d}" for index in range(total)])
                with mock.patch.object(provider.incident, "analyze", mock.AsyncMock(return_value=result)):
                    output = await self.handoff([PRESENT], include_incident_context=True)
                row = t267.rows(output.data)["incident_correlation"]
                self.assertEqual(len(row["warnings"]), 10)
                self.assertEqual(row["warnings_omitted"], omitted)

    async def test_the_disclosure_survives_cursor_continuation(self):
        await self.setup_direct(201, PRESENT)
        first = await self.handoff([PRESENT], include_incident_context=False, limit=1)
        cursor = first.data["pagination"]["next_cursor"]
        self.assertTrue(cursor)
        page = await self.handoff([PRESENT], include_incident_context=False, limit=1, cursor=cursor)
        self.assertEqual(page.data["result_status"], "partial")
        self.assert_row(t267.rows(page.data)["dependency_index"], DEPENDENCY_LIMIT, 1, 201, 200)


if __name__ == "__main__":
    unittest.main()
