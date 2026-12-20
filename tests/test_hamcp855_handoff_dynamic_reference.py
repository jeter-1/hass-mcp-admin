"""HAMCP-855: a handoff keeps the open question for a dynamic entity selection.

Before HAMCP-855 the handoff keyed the "Unresolved dynamic entity selection"
item on ``dynamic.configuration_path``. ``DynamicReference`` has
``config_path``, so the first scoped dynamic reference raised. The broad
handler swallowed it: the open question and the rest of the loop were lost,
and the synthetic failed row it added was merged away beside the usable
dependency_index row, so only a metric recorded the failure.

Now each scoped dynamic reference is one open question, and a failure after
the dependency_index row is written is shown on that row: partial, a counted
failed item, ``item_read_failure``, a named limitation and a warning placed
first. A failure before the row keeps the failed row. Synthetic values only.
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

from ha_mcp_engineering.handoff import provider as handoff_provider  # noqa: E402
from ha_mcp_engineering.observability import METRICS  # noqa: E402
from tests import test_hamcp267_reference_store_consumers as t267  # noqa: E402
from tests import test_hamcp819_scoped_finding_caps as t819  # noqa: E402

TITLE = "Unresolved dynamic entity selection"


def broken_dynamic():
    # No config_path: building the item key raises after the row is written.
    return SimpleNamespace(evidence_id="synthetic_855_broken", source_type="automation",
                           source_id=t819.AUTOMATION)


class DynamicReferenceTests(t819.CapHarness):
    async def run_handoff(self, automation_ids, focus=(t819.PRESENT,)):
        values = {"focus_entity_ids": list(focus), "automation_ids": list(automation_ids),
                  "include_incident_context": False}
        with mock.patch.object(METRICS, "record_provider_result", wraps=METRICS.record_provider_result) as metric:
            bundle = await self.handoff_service.provider._collect({**t267.HANDOFF_VALUES, **values})
        output = await self.handoff(list(focus), automation_ids=list(automation_ids),
                                    include_incident_context=False)
        failed = [call for call in metric.call_args_list if call.args[:2] == ("engineering", "failed")]
        return bundle, t267.rows(output.data)["dependency_index"], output, failed

    def assert_no_failure(self, row, failed):
        self.assertEqual(row["failed_items"], 0)
        self.assertIsNone(row["failure_category"])
        self.assertNotIn(handoff_provider.DEPENDENCY_ITEM_FAILURE_ID, row["coverage_limitations"])
        self.assertNotIn(handoff_provider.DEPENDENCY_ITEM_FAILURE_WARNING, row["warnings"])
        self.assertEqual(failed, [])

    async def test_a_scoped_dynamic_reference_is_an_open_question(self):
        await self.setup_direct(0, t819.PRESENT, dynamic_count=1)
        self.supported_sources_only()
        bundle, row, _output, failed = await self.run_handoff([t819.AUTOMATION])
        self.assertEqual(row["completeness"], "complete")
        (item,) = [item for item in bundle.items if item.title == TITLE]
        self.assertEqual(item.section, "open_questions")
        self.assertEqual(tuple(item.automation_ids), (t819.AUTOMATION,))
        self.assertIn("dynamic_reference_target_unresolved", item.coverage_limitations)
        self.assert_no_failure(row, failed)

    async def test_each_scoped_dynamic_reference_is_its_own_question(self):
        # The key carries the configuration path, so two references in one
        # automation are two questions, not one.
        await self.setup_direct(0, t819.PRESENT, dynamic_count=3)
        bundle, row, _output, failed = await self.run_handoff([t819.AUTOMATION])
        self.assertEqual(len([item for item in bundle.items if item.title == TITLE]), 3)
        self.assert_no_failure(row, failed)

    async def test_an_unscoped_dynamic_reference_is_not_shown(self):
        await self.setup_direct(0, t819.PRESENT, dynamic_count=1)
        bundle, row, _output, failed = await self.run_handoff([])
        self.assertFalse([item for item in bundle.items if item.title == TITLE])
        self.assert_no_failure(row, failed)

    async def test_a_failure_after_the_row_is_shown_on_the_row(self):
        await self.setup_direct(1, t819.PRESENT)
        broken = SimpleNamespace(evidence_id="synthetic_855_broken", source_type="automation",
                                 source_id=t819.AUTOMATION)  # no config_path: the item key raises
        self.index.snapshot = replace(self.index.snapshot, dynamic_references=(broken,))
        self.supported_sources_only()
        bundle, row, output, failed = await self.run_handoff([t819.AUTOMATION])
        self.assertEqual(len(failed), 1)
        self.assertEqual(row["completeness"], "partial")
        self.assertEqual(row["failed_items"], 1)
        self.assertEqual(row["failure_category"], "item_read_failure")
        self.assertIn(handoff_provider.DEPENDENCY_ITEM_FAILURE_ID, row["coverage_limitations"])
        self.assertEqual(row["warnings"][0], handoff_provider.DEPENDENCY_ITEM_FAILURE_WARNING)
        self.assertEqual(output.data["result_status"], "partial")
        # Evidence read before the failure stays.
        self.assertEqual(len([item for item in bundle.items if item.title == "Static dependency relationship"]), 1)
        self.assertFalse([item for item in bundle.items if item.title == TITLE])

    async def test_the_failure_warning_goes_before_the_rows_own_warnings(self):
        # 201 findings give the row its own HAMCP-819 warning first; the
        # failure warning still goes first, so the ten-warning bound keeps it.
        await self.setup_direct(201, t819.PRESENT)
        broken = SimpleNamespace(evidence_id="synthetic_855_broken", source_type="automation",
                                 source_id=t819.AUTOMATION)
        self.index.snapshot = replace(self.index.snapshot, dynamic_references=(broken,))
        _bundle, row, _output, failed = await self.run_handoff([t819.AUTOMATION])
        self.assertEqual(len(failed), 1)
        self.assertEqual(row["warnings"][0], handoff_provider.DEPENDENCY_ITEM_FAILURE_WARNING)
        self.assertTrue(row["warnings"][1].startswith(f"{t819.DEPENDENCY_LIMIT}: 1 of 201 "), row["warnings"])
        self.assertEqual(row["failed_items"], 1)
        self.assertEqual(row["items_withheld"], 1)
        # The row's own limitations stay beside the failure's.
        self.assertIn(t819.DEPENDENCY_LIMIT, row["coverage_limitations"])
        self.assertIn(handoff_provider.DEPENDENCY_ITEM_FAILURE_ID, row["coverage_limitations"])

    async def test_the_failure_adds_to_the_rows_failed_items(self):
        await self.setup_direct(1, t819.PRESENT)
        self.add_source_row(failed_items=2)
        self.index.snapshot = replace(self.index.snapshot, dynamic_references=(broken_dynamic(),))
        _bundle, row, _output, failed = await self.run_handoff([t819.AUTOMATION])
        self.assertEqual(len(failed), 1)
        self.assertEqual(row["failed_items"], 3)
        self.assertEqual(row["failure_category"], "item_read_failure")

    async def test_every_withheld_warning_is_counted(self):
        # PR792-R1-M1: the public row keeps ten warnings and counts the rest;
        # the provider must not drop any before that count is taken.
        for count, broken, source_warnings, omitted in (
                (199, False, 10, 0), (199, False, 12, 2), (201, False, 10, 1), (201, True, 10, 2)):
            with self.subTest(count=count, broken=broken, source_warnings=source_warnings):
                await self.setup_direct(count, t819.PRESENT)
                self.supported_sources_only()
                self.add_source_row(warnings=source_warnings)
                if broken:
                    self.index.snapshot = replace(self.index.snapshot, dynamic_references=(broken_dynamic(),))
                _bundle, row, _output, failed = await self.run_handoff([t819.AUTOMATION])
                self.assertEqual(len(failed), int(broken))
                self.assertEqual(len(row["warnings"]), 10)
                self.assertEqual(row["warnings_omitted"], omitted)
                first = [handoff_provider.DEPENDENCY_ITEM_FAILURE_WARNING] if broken else []
                self.assertEqual(row["warnings"][:len(first)], first)
                if count > 200:
                    self.assertTrue(row["warnings"][len(first)].startswith(f"{t819.DEPENDENCY_LIMIT}: 1 of 201 "),
                                    row["warnings"])

    async def test_a_failure_before_the_row_keeps_the_failed_row(self):
        await self.setup_direct(0, t819.PRESENT, dynamic_count=1)
        with mock.patch.object(self.index, "get", side_effect=RuntimeError("synthetic 855")):
            _bundle, row, _output, failed = await self.run_handoff([t819.AUTOMATION])
        self.assertEqual(len(failed), 1)
        self.assertEqual(row["completeness"], "failed")
        self.assertEqual(row["failure_category"], "provider_upstream_error")
        self.assertNotIn(handoff_provider.DEPENDENCY_ITEM_FAILURE_ID, row["coverage_limitations"])


if __name__ == "__main__":
    unittest.main()
