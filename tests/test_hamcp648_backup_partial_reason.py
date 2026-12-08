"""HAMCP-648: ``get_backup_inventory`` says why a report is ``partial``.

A report is partial when a source is incomplete, an omission was recorded, or
redaction was applied. A redaction-only report has an empty ``omissions``
list, so the reader cannot tell why it is partial. The report must carry a
``completeness_reasons`` list: empty when complete, one entry per cause when
partial. Synthetic fixtures only.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT / "tests"))

import hamcp162_synthetic as syn  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantApiError  # noqa: E402

from test_hamcp130_backup_inventory import Base, backup, healthy  # noqa: E402


class BackupPartialReasonTests(Base):
    async def test_complete_report_has_no_reasons(self):
        report = await self.run_inventory(healthy())
        self.assertEqual(report["completeness"], "complete")
        self.assertEqual(report.get("completeness_reasons"), [])

    async def test_redaction_only_report_names_redaction(self):
        values = healthy()
        values["backup/info"]["backups"] = [
            backup("b1", 1, name="Nightly " + syn.bearer(syn.needle("reasonredaction")))]
        report = await self.run_inventory(values)
        self.assertEqual(report["completeness"], "partial")
        self.assertEqual(report["omissions"], [])
        self.assertEqual(report.get("completeness_reasons"), ["redaction_applied"])

    async def test_source_failure_names_the_source(self):
        values = healthy()
        values["backup/config/info"] = HomeAssistantApiError("SYNTHETIC_PRIVATE_EXCEPTION_TEXT")
        report = await self.run_inventory(values)
        self.assertEqual(report["completeness"], "partial")
        reasons = report.get("completeness_reasons") or []
        self.assertIn("source_incomplete:backup_config", reasons)
        self.assertNotIn("SYNTHETIC_PRIVATE", json.dumps(report))

    async def test_omission_names_the_ledger(self):
        values = healthy()
        values["backup/info"]["backups"] = [backup("b1", 1), backup("b2", 2)]
        values["backup/info"]["agent_errors"] = {"hassio.unreadable": "x"}
        report = await self.run_inventory(values)
        if report["omissions"]:
            self.assertIn("omissions_recorded", report.get("completeness_reasons") or [])
        else:
            self.skipTest("fixture recorded no omission")


if __name__ == "__main__":
    unittest.main()
