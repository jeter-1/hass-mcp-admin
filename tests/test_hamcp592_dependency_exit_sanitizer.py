"""HAMCP-592 Q-M: ``entity_dependency_analysis`` sanitizes body-derived paths at its exit.

Josh's Q-M decision ("QM 2"): the configuration path and the blueprint input
name, both built from the keys of a script body, leave the analysis through the
strict sanitizer, and a value it would change is replaced whole by its digest.
This is a class fix for stored scripts (the native stored read, Q-I/Q-L) and
loaded scripts (``script/config``), which exposed the same value before.

The five exit sites, each pinned below for a stored and a loaded script:

1. ``findings[].config_path`` (``detail_level`` ``standard``/``evidence``);
2. ``findings[].configuration_path`` (``detail_level`` ``summary``);
3. ``findings[].blueprint_input``;
4. ``script_call_graph.path_evidence[].config_path``;
5. the dynamic-reference warning's ``path`` text.

Items 4 and 5 are the architect's scope note under QM 2. Each test also proves
the entity reference survives and that an ordinary path is unchanged.

A script body that names its blueprint is never taken from the loaded read:
``script_sources`` falls back to the stored read (``blueprint_instance``). So
site 3 is reached through the stored body on both builds, and the loaded build's
test pins that fallback.

Synthetic values only; the token-shaped key is assembled at run time.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.dependency.extraction import extract_document  # noqa: E402
from ha_mcp_engineering.dependency.index import DependencyIndex  # noqa: E402
from ha_mcp_engineering.dependency.models import _evidence_digest  # noqa: E402
from ha_mcp_engineering.dependency.service import EntityDependencyAnalysisService  # noqa: E402

from tests.hamcp209_fixtures import read_blueprint  # noqa: E402
from tests.hamcp212_fixtures import SyntheticScriptHome, script  # noqa: E402
from tests.test_hamcp212_loaded_script_config import BLUEPRINT_READER, provider_for  # noqa: E402

TOKEN_BODY = "A" * 32
TOKEN = "Bearer " + TOKEN_BODY
TARGET = "light.synthetic_kitchen"
DIGEST = re.compile(r"^sha256:[0-9a-f]{32}$")

CALLEE = {"alias": "Synthetic QM callee", "sequence": [
    {"action": "light.turn_on", "data": {TOKEN: {"entity_id": TARGET}}},
    {"action": "light.turn_on", "data": {TOKEN: "{{ states(synthetic_dynamic) }}"}},
]}
CALLER = {"alias": "Synthetic QM caller", "sequence": [
    {"action": "script.synthetic_qm_callee"},
]}
BLUEPRINT = {"alias": "Synthetic QM blueprint", "use_blueprint": {
    "path": "synthetic/qm_blueprint.yaml", "input": {TOKEN: TARGET},
}}


def _raw(body: dict, source_id: str):
    findings, dynamic = extract_document(
        source_type="script", source_id=source_id, config=body,
        source_entity_id=f"script.{source_id}", secret="synthetic-secret",
    )
    return findings, dynamic


class _ExitSanitizer:
    """Shared tests; ``SOURCE`` selects the stored or loaded script read."""

    SOURCE = ""

    def home(self, scripts):
        return SyntheticScriptHome([], scripts)

    async def analyze(self, scripts, detail_level, *, counts):
        provider, _ = provider_for(self.home(scripts), batch=self.SOURCE == "loaded")
        index = DependencyIndex(provider)
        with patch(BLUEPRINT_READER, side_effect=read_blueprint):
            snapshot, _, _ = await index.get(refresh=True)
            self.assertEqual(snapshot.build_profile["script_config_source_counts"], counts)
            output = await EntityDependencyAnalysisService(index).analyze(
                entity_id=TARGET, detail_level=detail_level, include_indirect=True,
            )
        text = json.dumps(output.data, default=str) + json.dumps(list(output.warnings), default=str)
        self.assertNotIn(TOKEN_BODY, text)
        self.assertNotIn(TOKEN, text)
        self.assertEqual(output.data["target"]["entity_id"], TARGET)
        return output

    def call_graph(self):
        return [script("synthetic_qm_callee", CALLEE), script("synthetic_qm_caller", CALLER)]

    def graph_counts(self):
        return ({"loaded_websocket": 2, "stored_native": 0} if self.SOURCE == "loaded"
                else {"loaded_websocket": 0, "stored_native": 2})

    def raw_paths(self):
        findings, dynamic = _raw(CALLEE, "synthetic_qm_callee")
        (reference,) = [item for item in findings if item.target_entity_id == TARGET]
        (template,) = dynamic
        self.assertIn(TOKEN, reference.config_path)
        self.assertIn(TOKEN, template.config_path)
        return reference.config_path, template.config_path

    def finding(self, output, source_id):
        (item,) = [item for item in output.data["findings"] if item["source_id"] == source_id]
        # Summary findings do not repeat the target; the analysis is for TARGET.
        self.assertEqual(item.get("target_entity_id", TARGET), TARGET)
        return item

    async def test_summary_configuration_path_is_a_digest(self):
        reference_path, _ = self.raw_paths()
        output = await self.analyze(self.call_graph(), "summary", counts=self.graph_counts())
        item = self.finding(output, "synthetic_qm_callee")
        self.assertTrue(item["direct"])
        self.assertEqual(item["configuration_path"], _evidence_digest(reference_path))
        self.assertRegex(item["configuration_path"], DIGEST)
        # An ordinary path is unchanged.
        self.assertEqual(self.finding(output, "synthetic_qm_caller")["configuration_path"], "$.sequence[0].action")

    async def test_evidence_config_path_is_a_digest(self):
        reference_path, _ = self.raw_paths()
        for detail_level in ("standard", "evidence"):
            with self.subTest(detail_level=detail_level):
                output = await self.analyze(self.call_graph(), detail_level, counts=self.graph_counts())
                item = self.finding(output, "synthetic_qm_callee")
                self.assertEqual(item["config_path"], _evidence_digest(reference_path))
                self.assertEqual(self.finding(output, "synthetic_qm_caller")["config_path"], "$.sequence[0].action")

    async def test_path_evidence_config_path_is_a_digest(self):
        reference_path, _ = self.raw_paths()
        output = await self.analyze(self.call_graph(), "evidence", counts=self.graph_counts())
        evidence = {item["source_id"]: item for item in output.data["script_call_graph"]["path_evidence"]}
        self.assertEqual(evidence["synthetic_qm_callee"]["target_entity_id"], TARGET)
        self.assertEqual(evidence["synthetic_qm_callee"]["config_path"], _evidence_digest(reference_path))
        self.assertEqual(evidence["synthetic_qm_caller"]["config_path"], "$.sequence[0].action")

    async def test_dynamic_reference_warning_names_the_path_by_digest(self):
        _, template_path = self.raw_paths()
        output = await self.analyze(self.call_graph(), "evidence", counts=self.graph_counts())
        warnings = [text for text in output.warnings if "Source: script/synthetic_qm_callee" in text]
        self.assertEqual(len(warnings), 1, output.warnings)
        self.assertTrue(warnings[0].endswith(f", path {_evidence_digest(template_path)}."), warnings[0])

    async def test_blueprint_input_and_its_path_are_digests(self):
        findings, _ = _raw(BLUEPRINT, "synthetic_qm_blueprint")
        (raw,) = [item for item in findings if item.target_entity_id == TARGET]
        self.assertEqual(raw.blueprint_input, TOKEN)
        scripts = [script("synthetic_qm_blueprint", BLUEPRINT)]
        counts = {"loaded_websocket": 0, "stored_native": 1}
        for detail_level in ("summary", "evidence"):
            with self.subTest(detail_level=detail_level):
                output = await self.analyze(scripts, detail_level, counts=counts)
                item = self.finding(output, "synthetic_qm_blueprint")
                path_key = "configuration_path" if detail_level == "summary" else "config_path"
                self.assertEqual(item[path_key], _evidence_digest(raw.config_path))
                if detail_level != "summary":
                    self.assertEqual(item["blueprint_input"], _evidence_digest(TOKEN))


class StoredScriptExitTests(_ExitSanitizer, unittest.IsolatedAsyncioTestCase):
    SOURCE = "stored"


class LoadedScriptExitTests(_ExitSanitizer, unittest.IsolatedAsyncioTestCase):
    SOURCE = "loaded"


if __name__ == "__main__":
    unittest.main()
