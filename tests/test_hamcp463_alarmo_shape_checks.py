"""HAMCP-463: Alarmo reads bind to reply shapes, not to one Alarmo release.

Synthetic fixtures only. Any Alarmo version whose replies match the closed
shapes is read; the observed manifest version is reported, never enforced. A
top-level shape mismatch refuses only that read (the identity reads still
refuse the inspection); a field mismatch stays a partial gap.
"""

import ast
import copy
import json
from pathlib import Path
import unittest

from test_integration_inspection_contract import TARGET, fixture, setup_service
from ha_mcp_engineering.integration_inspection import contracts as c
from ha_mcp_engineering.integration_inspection.models import Inspection, InspectionError
from ha_mcp_engineering.request_context import end_request


PACKAGE = Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta/ha_mcp_engineering/integration_inspection"
SHAPE_REFERENCE_COMMIT = "169e134f4b70d87aae36ba54a72a398ecc960afd"
SECRET = "SYNTHETIC_VERSION_SECRET_463"
IDENTITY_READS = ("manifest", "config_entries", "alarm_entities")
DATA_READS = ("areas", "sensors", "general", "sensor_groups", "entity_registry")


def wrong_top_level(kind):
    # Every read has one closed top-level type; give it the other container.
    return {"unexpected": True} if kind in ("config_entries", "alarm_entities") else ["unexpected"]


class AlarmoShapeCheckTests(unittest.IsolatedAsyncioTestCase):
    async def inspect(self, raw, **kwargs):
        service, client, _, _, token = setup_service(raw, **kwargs)
        self.addCleanup(end_request, token)
        report = await service.inspect(alarm_entity_id=TARGET, limit=50)
        Inspection.model_validate(report)
        return report, client

    def sources(self, report):
        return {source["source_id"]: source for source in report["sources"]}

    async def test_any_matching_version_is_read_and_reported_as_observed(self):
        hashes = set()
        for version in ("1.10.19", "1.10.20", "1.11.0", "1.11.0b1", "1.11.0-beta.2", "2.0.0", "99.0.0", "2026.12.0"):
            with self.subTest(version=version):
                raw = fixture()
                raw["manifest"]["version"] = version
                report, client = await self.inspect(raw)
                compatibility = report["compatibility"]
                self.assertEqual(report["assessment"], "complete")
                self.assertEqual(len(client.calls), 9)
                self.assertEqual(compatibility["observed_manifest_version"], version)
                self.assertEqual(compatibility["source_binding"], "reply_shape_checks")
                # The commit names the source the shapes were reviewed against.
                self.assertEqual(compatibility["reviewed_alarmo_source_commit"], SHAPE_REFERENCE_COMMIT)
                self.assertEqual(report["freshness"]["manifest_bracket"], "match")
                hashes.add(compatibility["adapter_contract_sha256"])
        self.assertEqual(len(hashes), 1)

    async def test_unrecognized_or_withheld_version_is_reported_closed_and_still_read(self):
        cases = {
            "not-a-version": "complete",
            "v1.11.0": "complete",
            "1.11.0+local": "partial",
            "9" * 200: "partial",
            "": "partial",
            None: "partial",
            123: "partial",
            SECRET: "partial",
            "missing": "partial",
        }
        for version, assessment in cases.items():
            with self.subTest(version=version):
                raw = fixture()
                if version == "missing":
                    del raw["manifest"]["version"]
                else:
                    raw["manifest"]["version"] = version
                report, client = await self.inspect(raw, known_secrets=(SECRET,))
                self.assertEqual(report["compatibility"]["observed_manifest_version"], "unrecognized")
                self.assertEqual(report["compatibility"]["source_binding"], "reply_shape_checks")
                self.assertEqual(report["assessment"], assessment)
                self.assertEqual(len(client.calls), 9)
                self.assertTrue(any(r["kind"] == "sensor" for r in report["records"]))
                self.assertNotIn(SECRET, json.dumps(report))

    async def test_newer_alarmo_with_extra_fields_everywhere_reads_complete(self):
        raw = fixture()
        raw["manifest"]["version"] = "1.12.0"
        raw["manifest"]["synthetic_new_field"] = "x"
        raw["general"]["synthetic_new_option"] = True
        for row in (*raw["config_entries"], *raw["alarm_entities"]):
            row["synthetic_new_field"] = 1
        for name in ("areas", "sensors", "sensor_groups"):
            for row in raw[name].values():
                row["synthetic_new_field"] = {"nested": [1, 2]}
        report, _ = await self.inspect(raw)
        self.assertEqual(report["assessment"], "complete")
        self.assertNotIn("synthetic_new_field", json.dumps(report))

    async def test_top_level_mismatch_refuses_only_that_data_read(self):
        for kind in DATA_READS:
            with self.subTest(kind=kind):
                raw = fixture()
                raw[kind] = wrong_top_level(kind)
                report, client = await self.inspect(raw)
                sources = self.sources(report)
                self.assertEqual(len(client.calls), 9)
                self.assertEqual(report["assessment"], "partial")
                self.assertEqual(sources[kind]["status"], "unavailable")
                self.assertEqual(sources[kind]["reason"], "malformed_response")
                self.assertIsNone(sources[kind]["projection_sha256"])
                for other, source in sources.items():
                    if other != kind:
                        self.assertNotEqual(source["status"], "unavailable", other)
                self.assertFalse(any(e["source_id"] == kind for e in report["evidence_entries"]))

    async def test_top_level_mismatch_on_an_identity_read_refuses_the_inspection(self):
        for kind in IDENTITY_READS:
            with self.subTest(kind=kind):
                raw = fixture()
                raw[kind] = wrong_top_level(kind)
                service, client, _, _, token = setup_service(raw)
                self.addCleanup(end_request, token)
                with self.assertRaises(InspectionError) as found:
                    await service.inspect(alarm_entity_id=TARGET)
                self.assertEqual(found.exception.reason, "integration_identity_unverified")
                self.assertEqual(client.calls[-1][0].value, kind)
                self.assertEqual(service.snapshots, {})

    async def test_field_mismatch_stays_a_partial_gap_in_that_read(self):
        raw = fixture()
        sensor = sorted(raw["sensors"])[0]
        raw["sensors"][sensor]["type"] = "synthetic_new_sensor_type"
        area = sorted(raw["areas"])[0]
        raw["areas"][area]["modes"]["armed_synthetic_new_mode"] = {"enabled": True}
        report, _ = await self.inspect(raw)
        sources = self.sources(report)
        self.assertEqual(report["assessment"], "partial")
        self.assertEqual(sources["sensors"]["status"], "partial")
        self.assertEqual(sources["areas"]["status"], "partial")
        reasons = {(g["source_id"], g["reason"]) for g in report["gaps"]}
        self.assertIn(("sensors", "invalid_field"), reasons)
        self.assertIn(("areas", "unknown_mode"), reasons)
        records = {r["configured_entity_id"]: r for r in report["records"] if r["kind"] == "sensor"}
        if sensor in records:
            self.assertEqual(records[sensor]["type"]["status"], "unsupported")
            self.assertEqual(records[sensor]["enabled"]["status"], "observed")
        modes = [r for r in report["records"] if r["kind"] == "mode" and r["area"]["id"] == area]
        self.assertTrue(modes and all(r["enabled"]["status"] == "observed" for r in modes))

    def test_adapter_contract_hash_carries_no_alarmo_release(self):
        self.assertEqual(c.ADAPTER_CONTRACT_SHA256, c.digest(c.ADAPTER_CONTRACT))
        self.assertTrue({"version", "source"}.isdisjoint(c.ADAPTER_CONTRACT))
        self.assertEqual(c.ADAPTER_CONTRACT["version_gate"], "none")
        self.assertEqual(c.ADAPTER_CONTRACT["source_binding"], "reply_shape_checks")
        self.assertNotIn(SHAPE_REFERENCE_COMMIT, json.dumps(c.ADAPTER_CONTRACT))

    def test_class_sweep_no_runtime_comparison_against_an_alarmo_version(self):
        for path in sorted(PACKAGE.glob("*.py")):
            source = path.read_text()
            with self.subTest(module=path.name):
                self.assertNotIn("1.10.19", source)
                self.assertNotIn("ALARMO_VERSION", source)
                if path.name != "models.py":  # the Literal stays for older audit records
                    self.assertNotIn("integration_version_unsupported", source)
                for node in ast.walk(ast.parse(source)):
                    if isinstance(node, ast.Compare):
                        self.assertNotIn("'version'", ast.unparse(node), (path.name, node.lineno))


if __name__ == "__main__":
    unittest.main()
