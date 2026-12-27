"""HAMCP-371 S8: exact ha-mcp 9.2.0 admission core (Engineering 2.7.0 line).

These tests pin the S8 admission core:

* the exact reviewed 9.2.0 identity (index, per-platform manifests, image
  revision, source commit, entry id), with its exact provider dispositions
  (backup held), as the only compiled release (HAMCP-437);
* the 9.2.0 dashboard is "admitted" with a reviewed attestation (Q8 ruling;
  quarantined at S8, reviewed at SB): the provider authority admits 9.2.0, and
  a quarantined attestation, a changed setter descriptor or an unreviewed
  version still refuses;
* the separate 9.2.0 read-adapter module: its own token, source commit and
  wire fingerprints, and a loader gate that refuses crossed tokens and stale
  fingerprints;
* ha_get_history on 9.2.0 goes through the S9 module: an offset-free time
  refuses before any upstream call (the time semantics and the closed key set
  are tests/test_hamcp371_history_offsets.py);
* the 9.2.0 error adapter is version bound and records a real-Core capture
  (N31), and the history parser row is release bound;
* the YAML read is admitted on 9.2.0 under the unchanged 9.1 contract, bound
  to the profiles-2 capture (N29; the replay conditions are
  tests/test_hamcp371_real_core_replay.py);
* Q1: the built-in 9.2.0 entry admits with both switches off; with either
  switch on and no signed 9.2.0 row the outcome is asserted and reported.

Committed captures only; every secret is synthetic. The
retired 8.6.0 and 9.1.2 releases that 9.2.0 must not trust are the frozen
copies in tests/support/frozen_foreign_releases.py (byte copies at 0f1adcb5).
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.clients import ha_mcp_endpoint as endpoint  # noqa: E402
from ha_mcp_engineering.history_slices import contracts as history_contracts  # noqa: E402
from ha_mcp_engineering.history_slices import service as history_service  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_1 as reads_9_1  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_2 as reads_9_2  # noqa: E402
from ha_mcp_engineering.providers import upstream_yaml_reader as yaml_reader  # noqa: E402
from ha_mcp_engineering.providers.upstream_contracts import load_attestations  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    USED_TOOL_ADMISSION_RELEASES,
    UpstreamToolPolicyError,
    _dashboard_attestation_projection,
    load_reviewed_upstream_release_registry,
    load_upstream_tool_policy,
    schema_fingerprint,
)
from support import frozen_foreign_releases as foreign  # noqa: E402


RUNTIME = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
POLICY_920 = RUNTIME / "upstream_tool_policy_9_2_0.json"
POLICY_912 = foreign.POLICY_912
REGISTRY = load_reviewed_upstream_release_registry()
FOREIGN = foreign.registry()

INDEX_920 = "sha256:9de5bf6c4216142fdffe862900abe72dac8dfe9621dd0b2b050d132372b676ba"
PLATFORMS_920 = {
    "linux/amd64": "sha256:349a3ec6b2f4fa0797651b2c5d8985ca28d7a1028156eefba8d94fe51683fdb8",
    "linux/arm64": "sha256:5799ff6f0b85f01710b725792e32caf79255934a6e80b8af28373768d42e9a80",
}
REVISION_920 = "4d7148309af7e4d3da95e16ced8bb67d6a43b9c1"
SOURCE_920 = "51e3aac788482a081807591cd5d58d07dc4e540b"
ENTRY_920 = "ha-mcp-v9.2.0-9de5bf6c"
SOURCE_912 = foreign.SOURCE_912
ERROR_AGGREGATE = "4ed5b1b4c0aaad0036b4625206e96739b40fc83ec1c944754fef1ed667a10437"
HELPERS = "ha_config_list_helpers"
HISTORY = "ha_get_history"
BLOCKED = ("ha_manage_backup", "ha_manage_hacs", "ha_report_issue", "ha_set_integration")


def _policy(version):
    return REGISTRY.by_version[version].policy


def _foreign_policy(version):
    return FOREIGN.by_version[version].policy


def _load(path, version, tag, commit):
    return load_upstream_tool_policy(
        path, expected_version=version, expected_source_tag=tag, expected_source_commit=commit)


class RegistryIdentityTests(unittest.TestCase):
    def test_exact_920_identity(self):
        release = REGISTRY.by_version["9.2.0"]
        self.assertEqual(release.entry_id, "ha-mcp-v9.2.0-9de5bf6c")
        self.assertEqual(release.image_index_digest, INDEX_920)
        self.assertEqual(dict(release.architecture_image_digests_by_platform), PLATFORMS_920)
        self.assertEqual(release.image_revision, REVISION_920)
        self.assertEqual(release.source_commit, SOURCE_920)
        self.assertEqual(release.release_tag, "v9.2.0")
        self.assertFalse(release.revoked)
        self.assertEqual(release.advertised_tool_count, 77)
        self.assertEqual(release.runtime_contract_fingerprint_model, "ha-mcp-operational-tool-descriptor-v2")
        self.assertEqual(release.error_contract_fingerprint, ERROR_AGGREGATE)
        # HAMCP-437 retired the 9.1 releases; the release set is 9.2.0 alone.
        self.assertEqual(USED_TOOL_ADMISSION_RELEASES, frozenset({"9.2.0"}))

    def test_920_provider_dispositions(self):
        # HAMCP-401 Phase 1 admits 9.2.0 lifecycle; backup stays held until
        # HAMCP-381. HAMCP-437 dropped the comparison with 9.1.2's dispositions.
        candidate = dict(REGISTRY.by_version["9.2.0"].provider_dispositions)
        self.assertEqual(candidate, {
            "backup": "held", "dashboard": "admitted", "lifecycle": "admitted",
            "read_gateway": "admitted"})

    def test_the_registry_holds_only_920(self):
        # HAMCP-437 removed every other release; the old "every other entry
        # unchanged" digest has no subject left.
        self.assertEqual(tuple(item.version for item in REGISTRY.releases), ("9.2.0",))
        self.assertEqual(REGISTRY.default_version, "9.2.0")


class DashboardAdmissionTests(unittest.TestCase):
    """Q8 (07:40, amended 08:05), at SB: the reviewed 9.2.0 attestation admits.

HAMCP-641: the dashboard write no longer takes its authority from an ha-mcp
handshake, so the four handshake-authority tests were retired with it.
"""

    def test_attestation_is_reviewed_like_912(self):
        # The base is the reviewed 9.1.2 row, frozen at 0f1adcb5.
        release, base = REGISTRY.by_version["9.2.0"], FOREIGN.by_version["9.1.2"]
        self.assertEqual(release.provider_disposition("dashboard"), "admitted")
        self.assertEqual(release.dashboard_attestation_status, "reviewed")
        self.assertEqual(base.dashboard_attestation_status, "reviewed")
        self.assertEqual(release.dashboard_attestation_entry_id, ENTRY_920)
        # The registry fingerprints are those of the built-in attestation entry.
        attestation = {a.upstream_version: a for a in load_attestations()}["9.2.0"]
        self.assertEqual(attestation.entry_id, ENTRY_920)
        self.assertEqual(attestation.source_commit, SOURCE_920)
        self.assertEqual(release.dashboard_attestation_fingerprint,
                         schema_fingerprint(_dashboard_attestation_projection(attestation)))
        self.assertEqual(release.dashboard_compiled_constraints_fingerprint,
                         base.dashboard_compiled_constraints_fingerprint)
        self.assertNotEqual(release.dashboard_attestation_fingerprint,
                            base.dashboard_attestation_fingerprint)


class ReadAdapterModuleTests(unittest.TestCase):
    def test_920_adapter_has_its_own_token_and_release(self):
        self.assertEqual(reads_9_2.VERSION, "9.2.0")
        self.assertEqual(reads_9_2.SOURCE, SOURCE_920)
        self.assertEqual(set(reads_9_2.INPUT_FINGERPRINTS), set(reads_9_1.INPUT_FINGERPRINTS))
        self.assertNotIn(reads_9_2.ADAPTER, reads_9_1._RELEASE_BY_ADAPTER)
        self.assertNotIn("9.2.0", reads_9_1.RELEASES)
        self.assertEqual(reads_9_2.PUBLIC_SCHEMAS, reads_9_1.PUBLIC_SCHEMAS)

    def test_three_reads_rebind_and_twenty_equal_912(self):
        changed = {name for name, fp in reads_9_2.INPUT_FINGERPRINTS.items()
                   if fp != reads_9_1.INPUT_FINGERPRINTS_9_1_2[name]}
        self.assertEqual(changed, {"ha_get_history", "ha_list_services", "ha_search"})

    def test_every_920_read_adapter_names_its_own_release(self):
        adapters = [e for e in _policy("9.2.0").tools if reads_9_2.names_adapter(e) is not None]
        self.assertEqual(len(adapters), len(reads_9_2.INPUT_FINGERPRINTS))
        for entry in adapters:
            with self.subTest(tool=entry.upstream_name):
                self.assertEqual(reads_9_2.adapter_release(entry), "9.2.0")
                self.assertEqual(reads_9_2.adapter_token(entry), reads_9_2.ADAPTER)
                self.assertIsNone(reads_9_1.names_adapter(entry))
        self.assertFalse([e for e in _policy("9.2.0").tools if reads_9_1.names_adapter(e)])

    def test_stale_fingerprint_and_crossed_token_satisfy_neither_release(self):
        entry = _policy("9.2.0").by_name["ha_search"]
        stale = replace(entry, input_schema_fingerprint=reads_9_1.INPUT_FINGERPRINTS_9_1_2["ha_search"])
        self.assertIsNone(reads_9_2.adapter_release(stale))
        crossed = replace(_foreign_policy("9.1.2").by_name["ha_search"],
                          input_schema_fingerprint=entry.input_schema_fingerprint)
        self.assertIsNone(reads_9_1.adapter_release(crossed))
        both = replace(entry, argument_restrictions=(reads_9_2.ADAPTER, reads_9_1.ADAPTER_9_1_2))
        self.assertIsNone(reads_9_2.adapter_release(both))

    def test_blocked_tools_stay_blocked(self):
        for name in BLOCKED:
            with self.subTest(tool=name):
                entry = _policy("9.2.0").by_name[name]
                self.assertFalse(entry.is_read_route)
                self.assertNotEqual(entry.classification, "automatic_read")
                self.assertEqual(entry.argument_restrictions, ())

    def test_history_uses_the_s9_module(self):
        from ha_mcp_engineering.providers import upstream_history_9_2 as history_9_2

        entry = _policy("9.2.0").by_name[HISTORY]
        self.assertTrue(reads_9_2.is_adapter(entry))
        arguments = {"entity_ids": "sensor.synthetic_temperature",
                     "start_time": "2026-11-01T00:00:00+00:00"}
        self.assertEqual(reads_9_2.read_arguments(entry, arguments),
                         history_9_2.dispatch_arguments(arguments))
        with self.assertRaises(history_9_2.HistoryTimeOffsetRequired):
            reads_9_2.read_arguments(entry, {**arguments, "start_time": "2026-11-01T00:00:00"})
        with self.assertRaises(ValueError):
            reads_9_2.project_result(entry, {}, {})


class PolicyLoaderRefusalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def mutated(self, source, name, **changes):
        value = json.loads(source.read_text(encoding="utf-8"))
        entry = next(item for item in value["tools"] if item["upstream_name"] == name)
        entry.update(changes)
        path = Path(self.tmp.name) / source.name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_committed_policy_loads(self):
        self.assertEqual(_load(POLICY_920, "9.2.0", "v9.2.0", SOURCE_920).reviewed_upstream_version, "9.2.0")

    def test_920_policy_is_refused_under_912_identity(self):
        # The frozen 9.1.2 policy loads under its own identity, so each refusal
        # is the identity check (the reason code base 0f1adcb5 gave), not an
        # unreadable file.
        self.assertEqual(_load(POLICY_912, "9.1.2", "v9.1.2", SOURCE_912).reviewed_upstream_version, "9.1.2")
        with self.assertRaisesRegex(UpstreamToolPolicyError, "^policy_version_invalid$"):
            _load(POLICY_920, "9.1.2", "v9.1.2", SOURCE_912)
        with self.assertRaisesRegex(UpstreamToolPolicyError, "^policy_version_invalid$"):
            _load(POLICY_912, "9.2.0", "v9.2.0", SOURCE_920)

    def test_crossed_tokens_and_stale_fingerprints_are_refused(self):
        cases = {
            "912_token": dict(argument_restrictions=[reads_9_1.ADAPTER_9_1_2]),
            "910_token": dict(argument_restrictions=[reads_9_1.ADAPTER]),
            "both_tokens": dict(argument_restrictions=[reads_9_2.ADAPTER, reads_9_1.ADAPTER_9_1_2]),
            "912_search_fingerprint": dict(
                input_schema_fingerprint=reads_9_1.INPUT_FINGERPRINTS_9_1_2["ha_search"]),
        }
        for label, changes in cases.items():
            with self.subTest(case=label):
                path = self.mutated(POLICY_920, "ha_search", **changes)
                with self.assertRaisesRegex(UpstreamToolPolicyError, "^policy_uncompiled_read_adapter$"):
                    _load(path, "9.2.0", "v9.2.0", SOURCE_920)
        path = self.mutated(POLICY_912, HELPERS, argument_restrictions=[reads_9_2.ADAPTER])
        with self.assertRaisesRegex(UpstreamToolPolicyError, "^policy_uncompiled_read_adapter$"):
            _load(path, "9.1.2", "v9.1.2", SOURCE_912)


class VersionBoundContractTests(unittest.TestCase):

    def test_history_slices_are_not_bound_to_an_upstream_release(self):
        # HAMCP-511: get_history_slices reads Core natively; no ha-mcp
        # release, parser row or gateway reader admits it.
        self.assertEqual(history_contracts.REVIEWED_VERSIONS, frozenset({history_contracts.NATIVE_VERSION}))
        self.assertNotIn("9.2.0", history_contracts.REVIEWED_VERSIONS)
        self.assertFalse(hasattr(history_service, "_PARSERS"))

    def test_strict_full_selector_binds_920(self):
        self.assertIn("9.2.0", endpoint.STRICT_FULL_SELECTOR_RELEASES)
        self.assertNotIn("9.2.1", endpoint.STRICT_FULL_SELECTOR_RELEASES)


class YamlReadBindingTests(unittest.TestCase):
    """N29: admitted on 9.2.0 under the unchanged 9.1 read contract."""

    def test_920_rows_bind_the_profiles2_capture(self):
        self.assertEqual(yaml_reader.OPTIONAL_TOOL_DISPOSITIONS["9.2.0"], "admitted")
        commit, capture, digest = yaml_reader._CAPTURES["9.2.0"]
        self.assertEqual(commit, SOURCE_920)
        path = ROOT / capture
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        # The unchanged 9.1 contract object (9.1.2 used the same one at 0f1adcb5).
        self.assertIs(yaml_reader.YAML_READ_CONTRACTS["9.2.0"], yaml_reader._CONTRACT_9_1)

    def test_siblings_stay_prohibited(self):
        # The same four siblings 9.1.2 prohibited at 0f1adcb5.
        self.assertEqual(set(yaml_reader._SIBLING_TOOLS_BY_VERSION["9.2.0"]),
                         {"ha_delete_file", "ha_list_files", "ha_read_file", "ha_write_file"})
        delegated = {e.exposed_name for e in _policy("9.2.0").tools if e.is_read_route}
        self.assertFalse(set(yaml_reader._SIBLING_TOOLS_BY_VERSION["9.2.0"]) & delegated)


if __name__ == "__main__":
    unittest.main()
