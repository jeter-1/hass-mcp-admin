"""HAMCP-607 (D5, smaller form): the dependency analysis exits bound a value and use the configured secret.

HAMCP-592 Q-M put the five body-derived exits of ``entity_dependency_analysis``
behind the strict sanitizer. Two residuals remained, named in #626:

* a body-derived value of any length left the exit unchanged when the
  sanitizer found nothing to change (the per-value bound);
* the configured provider secret was not passed to that sanitizer, so a secret
  the rules do not recognise was only withheld later, by marker, by the
  whole-reply screen.

Now an exit value over ``MAX_EXIT_VALUE_BYTES`` (512), or one that contains a
configured known secret, is replaced whole by its digest, as the sanitizer-
changed value already was. A value of any ordinary length up to the bound is
unchanged. Digests keep drift detection, so the five exits are pinned for a
stored and a loaded script, and the tool-level reply is pinned as well.

Synthetic values only; none is a credential.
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
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import analysis  # noqa: E402
from ha_mcp_engineering.dependency.service import (  # noqa: E402
    EntityDependencyAnalysisService,
    MAX_EXIT_VALUE_BYTES,
    _exit_text,
)

from tests.hamcp209_fixtures import read_blueprint  # noqa: E402
from tests.hamcp212_fixtures import SyntheticScriptHome, script  # noqa: E402
from tests.test_hamcp212_loaded_script_config import BLUEPRINT_READER, SECRET, provider_for  # noqa: E402

TARGET = "light.synthetic_kitchen"
DIGEST = re.compile(r"^sha256:[0-9a-f]{32}$")
# The configured secret sits inside a key; no sanitizer rule recognises it.
SECRET_KEY = "key_" + SECRET
# Over the bound, ordinary characters only, so no sanitizer rule changes it.
LONG_KEY = "synthetic_long_key_" * 40
# Longer than the 124-byte maximum seen on a real house and under the bound.
MID_KEY = "synthetic_mid_key_" * 10


def _callee(key: str) -> dict:
    return {"alias": "Synthetic 607 callee", "sequence": [
        {"action": "light.turn_on", "data": {key: {"entity_id": TARGET}}},
        {"action": "light.turn_on", "data": {key: "{{ states(synthetic_dynamic) }}"}},
    ]}


CALLER = {"alias": "Synthetic 607 caller", "sequence": [{"action": "script.synthetic_607_callee"}]}


def _raw(key: str):
    findings, dynamic = extract_document(
        source_type="script", source_id="synthetic_607_callee", config=_callee(key),
        source_entity_id="script.synthetic_607_callee", secret=SECRET,
    )
    (reference,) = [item for item in findings if item.target_entity_id == TARGET]
    (template,) = dynamic
    return reference.config_path, template.config_path


class ExitTextUnitTests(unittest.TestCase):
    def test_the_bound_is_512_bytes(self):
        self.assertEqual(MAX_EXIT_VALUE_BYTES, 512)

    def test_ordinary_values_are_unchanged_up_to_the_bound(self):
        for value in ("$.sequence[0].action", "$.sequence[0].data." + MID_KEY, "a" * MAX_EXIT_VALUE_BYTES):
            with self.subTest(length=len(value)):
                self.assertEqual(_exit_text(value), value)
                self.assertEqual(_exit_text(value, (SECRET,)), value)

    def test_a_value_over_the_bound_is_its_digest(self):
        for value in ("a" * (MAX_EXIT_VALUE_BYTES + 1), "$.sequence[0].data." + LONG_KEY):
            with self.subTest(length=len(value)):
                self.assertEqual(_exit_text(value), _evidence_digest(value))
                self.assertRegex(_exit_text(value), DIGEST)

    def test_the_bound_counts_bytes_not_characters(self):
        value = "é" * (MAX_EXIT_VALUE_BYTES // 2 + 1)
        self.assertLessEqual(len(value), MAX_EXIT_VALUE_BYTES)
        self.assertEqual(_exit_text(value), _evidence_digest(value))

    def test_a_configured_secret_makes_the_value_its_digest(self):
        value = "$.sequence[0].data." + SECRET_KEY
        self.assertEqual(_exit_text(value), value)  # no rule recognises it: the gap
        self.assertEqual(_exit_text(value, (SECRET,)), _evidence_digest(value))
        self.assertNotIn(SECRET, _exit_text(value, (SECRET,)))

    def test_an_empty_secret_is_ignored(self):
        self.assertEqual(_exit_text("$.sequence[0].action", ("",)), "$.sequence[0].action")

    def test_a_value_the_sanitizer_changes_is_still_its_digest(self):
        value = "$.sequence[0].data.Bearer " + "A" * 32
        self.assertEqual(_exit_text(value), _evidence_digest(value))


class _ExitBound:
    """Shared tests; ``SOURCE`` selects the stored or loaded script read."""

    SOURCE = ""

    async def analyze(self, key, detail_level):
        scripts = [script("synthetic_607_callee", _callee(key)), script("synthetic_607_caller", CALLER)]
        provider, _ = provider_for(SyntheticScriptHome([], scripts), batch=self.SOURCE == "loaded")
        index = DependencyIndex(provider)
        with patch(BLUEPRINT_READER, side_effect=read_blueprint):
            await index.get(refresh=True)
            output = await EntityDependencyAnalysisService(index).analyze(
                entity_id=TARGET, detail_level=detail_level, include_indirect=True,
            )
        self.assertEqual(output.data["target"]["entity_id"], TARGET)
        return output

    def finding(self, output, source_id):
        (item,) = [item for item in output.data["findings"] if item["source_id"] == source_id]
        return item

    async def check_exits(self, key, *, forbidden):
        reference_path, template_path = _raw(key)
        digest = _evidence_digest(reference_path)
        for detail_level in ("summary", "standard", "evidence"):
            with self.subTest(detail_level=detail_level):
                output = await self.analyze(key, detail_level)
                item = self.finding(output, "synthetic_607_callee")
                path_key = "configuration_path" if detail_level == "summary" else "config_path"
                self.assertEqual(item[path_key], digest)
                self.assertEqual(self.finding(output, "synthetic_607_caller")[path_key], "$.sequence[0].action")
                text = json.dumps(output.data, default=str) + json.dumps(list(output.warnings), default=str)
                self.assertNotIn(forbidden, text)
                if detail_level == "evidence":
                    evidence = {row["source_id"]: row for row in output.data["script_call_graph"]["path_evidence"]}
                    self.assertEqual(evidence["synthetic_607_callee"]["config_path"], digest)
                    warnings = [w for w in output.warnings if "Source: script/synthetic_607_callee" in w]
                    self.assertEqual(len(warnings), 1, output.warnings)
                    self.assertTrue(warnings[0].endswith(f", path {_evidence_digest(template_path)}."), warnings[0])

    async def test_an_over_long_path_is_a_digest_at_every_exit(self):
        await self.check_exits(LONG_KEY, forbidden=LONG_KEY)

    async def test_a_path_with_the_configured_secret_is_a_digest_at_every_exit(self):
        await self.check_exits(SECRET_KEY, forbidden=SECRET)

    async def test_a_path_under_the_bound_stays_exact(self):
        reference_path, _ = _raw(MID_KEY)
        self.assertGreater(len(reference_path.encode()), 124)
        output = await self.analyze(MID_KEY, "evidence")
        self.assertEqual(self.finding(output, "synthetic_607_callee")["config_path"], reference_path)


class StoredScriptExitBoundTests(_ExitBound, unittest.IsolatedAsyncioTestCase):
    SOURCE = "stored"

    async def test_a_blueprint_input_with_the_configured_secret_or_over_the_bound_is_a_digest(self):
        # A script that names a blueprint is read from the stored body on both builds.
        for key, forbidden in ((SECRET_KEY, SECRET), (LONG_KEY, LONG_KEY)):
            with self.subTest(forbidden=forbidden[:12]):
                body = {"alias": "Synthetic 607 blueprint", "use_blueprint": {
                    "path": "synthetic/qm_blueprint.yaml", "input": {key: TARGET}}}
                findings, _ = extract_document(
                    source_type="script", source_id="synthetic_607_blueprint", config=body,
                    source_entity_id="script.synthetic_607_blueprint", secret=SECRET,
                )
                (raw,) = [item for item in findings if item.target_entity_id == TARGET]
                self.assertEqual(raw.blueprint_input, key)
                provider, _ = provider_for(
                    SyntheticScriptHome([], [script("synthetic_607_blueprint", body)]), batch=False)
                index = DependencyIndex(provider)
                with patch(BLUEPRINT_READER, side_effect=read_blueprint):
                    await index.get(refresh=True)
                    output = await EntityDependencyAnalysisService(index).analyze(
                        entity_id=TARGET, detail_level="evidence")
                (item,) = [i for i in output.data["findings"] if i["source_id"] == "synthetic_607_blueprint"]
                self.assertEqual(item["blueprint_input"], _evidence_digest(key))
                self.assertEqual(item["config_path"], _evidence_digest(raw.config_path))
                self.assertNotIn(forbidden, json.dumps(output.data, default=str))


class ToolReplyTests(unittest.IsolatedAsyncioTestCase):
    """The tool reply keeps the exit's digest; the final screen never has to withhold it."""

    def setUp(self):
        self.telemetry, self.token = begin_request()

    def tearDown(self):
        end_request(self.token)

    async def reply(self, key):
        scripts = [script("synthetic_607_callee", _callee(key)), script("synthetic_607_caller", CALLER)]
        provider, _ = provider_for(SyntheticScriptHome([], scripts), batch=True)
        index = DependencyIndex(provider)
        with patch(BLUEPRINT_READER, side_effect=read_blueprint):
            await index.get(refresh=True)
            with patch.object(analysis.DEPENDENCY_ANALYSIS, "require",
                              return_value=EntityDependencyAnalysisService(index)):
                return await analysis.entity_dependency_analysis(
                    entity_id=TARGET, detail_level="evidence", include_indirect=True)

    async def test_the_reply_carries_the_digest_and_no_withheld_marker(self):
        for key, forbidden in ((SECRET_KEY, SECRET), (LONG_KEY, LONG_KEY)):
            with self.subTest(forbidden=forbidden[:12]):
                reply = await self.reply(key)
                self.assertNotIn(forbidden, reply)
                data = json.loads(reply)
                self.assertTrue(data["success"], reply)
                reference_path, _ = _raw(key)
                (item,) = [i for i in data["data"]["findings"] if i["source_id"] == "synthetic_607_callee"]
                self.assertEqual(item["config_path"], _evidence_digest(reference_path))
                self.assertEqual(self.telemetry.completeness, "complete"
                                 if data["data"]["overview"]["coverage_complete"] else "partial")


class LoadedScriptExitBoundTests(_ExitBound, unittest.IsolatedAsyncioTestCase):
    SOURCE = "loaded"


if __name__ == "__main__":
    unittest.main()
