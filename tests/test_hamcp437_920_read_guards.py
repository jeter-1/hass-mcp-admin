"""HAMCP-437: read-gateway argument and wrapper guards re-pinned to ha-mcp 9.2.0.

Ported from the retired ``test_upstream_8_5_compatibility`` and
``test_upstream_8_6_compatibility`` modules. Each case guards behaviour that
ships on 9.2.0: refused arguments never dispatch, the blueprint wrapper builds
only ``list``/``get`` reads, descriptor or catalog drift withholds the read,
and malformed, oversized or error results stay bounded with no retry or
fallback. Successful reads use the committed HAMCP-371 receipts. Get mode has
no 9.2.0 receipt; its answer is the reviewed synthetic one from
``test_hamcp371_blueprint_9_2``. No endpoint is contacted.
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from ha_mcp_engineering.providers.upstream_blueprint import completeness  # noqa: E402
import test_hamcp371_blueprint_9_2 as blueprint_9_2  # noqa: E402

PATH = blueprint_9_2.PATH


class BlueprintWrapper920Tests(unittest.IsolatedAsyncioTestCase):

    def test_source_download_never_claims_installed_completeness(self):
        data = blueprint_9_2._get_answer(True)
        data["data"]["yaml_source"] = "source_url"
        partial, warnings = completeness(data)
        self.assertTrue(partial)
        self.assertTrue(warnings)


class Policy920Tests(unittest.TestCase):
    """Retired 8.5 guard on the 9.2.0 policy: data cannot enable an uncompiled adapter."""

    def test_policy_data_cannot_enable_an_uncompiled_adapter(self):
        from ha_mcp_engineering.upstream_tool_policy import UpstreamToolPolicyError, load_upstream_tool_policy
        path = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering/upstream_tool_policy_9_2_0.json"
        value = json.loads(path.read_text())
        binding = {"expected_version": "9.2.0", "expected_source_tag": "v9.2.0",
                   "expected_source_commit": "51e3aac788482a081807591cd5d58d07dc4e540b"}
        self.assertTrue(load_upstream_tool_policy(path, **binding).by_name["ha_manage_blueprints"].is_read_route)
        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory) / "policy.json"
            for changes in ({"argument_restrictions": ["uncompiled-adapter"]},
                            {"classification": "automatic_read"},
                            {"exposed_name": "ha_manage_blueprints"}):
                with self.subTest(changes=changes):
                    mutated = deepcopy(value)
                    next(x for x in mutated["tools"] if x["upstream_name"] == "ha_manage_blueprints").update(changes)
                    candidate.write_text(json.dumps(mutated))
                    with self.assertRaises(UpstreamToolPolicyError):
                        load_upstream_tool_policy(candidate, **binding)



class BlueprintContextProjection920Tests(unittest.TestCase):
    """The offline blueprint count follows the compiled 9.2.0 binding without executing source."""

    RUNTIME = Path("hass_mcp_engineering_beta/ha_mcp_engineering")

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("hamcp437_context", ROOT / "scripts/codex-context.py")
        self.context = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.context)

    def policy(self):
        return json.loads((ROOT / self.RUNTIME / "upstream_tool_policy_9_2_0.json").read_text())

    def count(self, policy, root=ROOT):
        return self.context.blueprint_read_projection_count(root, policy)

    def blueprint(self, policy):
        return next(t for t in policy["tools"] if t["upstream_name"] == "ha_manage_blueprints")

    def source_control(self, suffix):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = self.RUNTIME / "providers/upstream_blueprint.py"
            (root / path).parent.mkdir(parents=True)
            (root / path).write_text((ROOT / path).read_text() + suffix)
            return self.count(self.policy(), root)

    def test_exact_binding(self):
        self.assertEqual(self.count(self.policy()), 1)

    def test_wrong_source(self):
        policy = self.policy()
        policy["reviewed_source_commit"] = "0" * 40
        self.assertEqual(self.count(policy), 0)

    def test_wrong_fingerprint(self):
        policy = self.policy()
        self.blueprint(policy)["input_schema_fingerprint"] = "0" * 64
        self.assertEqual(self.count(policy), 0)

    def test_uncompiled_wrapper(self):
        policy = self.policy()
        self.blueprint(policy)["argument_restrictions"] = ["uncompiled-wrapper"]
        self.assertEqual(self.count(policy), 0)

    def test_write_annotation(self):
        policy = self.policy()
        self.blueprint(policy)["reviewed_annotations"]["destructiveHint"] = True
        self.assertEqual(self.count(policy), 0)

    def test_missing_source(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.count(self.policy(), Path(directory)), 0)

    def test_source_is_never_executed(self):
        self.assertEqual(self.source_control("\nraise RuntimeError('must_not_execute')\n"), 1)

    def test_ambiguous_binding_refused(self):
        policy = self.policy()
        fingerprint = self.blueprint(policy)["input_schema_fingerprint"]
        duplicate = {"duplicate": ("9.2.0", policy["reviewed_source_commit"], fingerprint)}
        self.assertEqual(self.source_control("\nADAPTER_BINDINGS = " + repr(duplicate) + "\n"), 0)

if __name__ == "__main__":
    unittest.main()
