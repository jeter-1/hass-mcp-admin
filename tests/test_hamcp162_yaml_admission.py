"""HAMCP-162: optional reviewed-tool admission for ``ha_config_get_yaml``.

Design ``docs/HAMCP_162_YAML_READER_DESIGN.md`` §8.1 groups 10 and 12: R4
descriptor binding and unchanged stock invariants. The 8.x catalogs are the D1 captures
(``docs/evidence/hamcp162``). For 9.2.0 (HAMCP-437), "A" is the exact
filesystem-on capture the reader binds (``y._CAPTURES``, 82 tools) and "OFF"
is the reviewed stock 77-tool catalog; single-version cases run on 9.2.0.

HAMCP-652 (H2): the read gateway is deleted, and with it the cases that built
one. What stays covers the bindings, the dispositions and the documents.

No live Home Assistant and no real credential.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from ha_mcp_engineering.providers import upstream_yaml_reader as y  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    EXACT_RUNTIME_TOOL_ORDER_FINGERPRINTS,
    RELEASE_REGISTRY_PATH,
    UpstreamToolPolicyError,
    load_reviewed_upstream_release_registry,
    runtime_contract_fingerprint,
    schema_fingerprint,
    validate_reviewed_release_catalog,
)

EVIDENCE = ROOT / "docs/evidence/hamcp162"
VERSIONS = ("9.2.0",)  # HAMCP-437 I2a retired the 8.4.3 and 8.5.0 rows
PRIMARY = "9.2.0"  # HAMCP-437: the version single-version cases run on
TOOL = y.TOOL_NAME
# The 9.2.0 S8 profiles-2 SHA256SUMS: both captures of the exact
# filesystem-on catalog; one is committed (as capture.json) with the
# observation that records the wire order.
S8 = ROOT / "docs/evidence/hamcp371/s8/profiles-2"
S8_SUMS = S8 / "SHA256SUMS"
S8_CAPTURES = ("out/standalone-9.2.0-fs-on/capture-1.json", "out/standalone-9.2.0-fs-on/capture-2.json")
S8_OBSERVATION = "out/standalone-9.2.0-fs-on/observation.json"


def captured(version, label="A"):
    if version == "9.2.0":
        from support import ha_mcp_920_receipts, ha_mcp_captures

        if label == "A":
            # capture.json lists the tools sorted; order them as the
            # SHA256SUMS-pinned observation saw them on the wire.
            tools = {t["name"]: t for t in ha_mcp_920_receipts.yaml_catalog(version)}
            raw = (S8 / S8_OBSERVATION).read_bytes()
            if f"{sha256(raw).hexdigest()}  {S8_OBSERVATION}" not in S8_SUMS.read_text().splitlines():
                raise AssertionError(f"observation hash drift: {S8_OBSERVATION}")
            order = json.loads(raw)["tool_names_in_wire_order"]
            if sorted(order) != sorted(tools):
                raise AssertionError("observation and capture name different tools")
            return [tools[name] for name in order]
        if label == "OFF":
            return ha_mcp_captures.capture(version)["tools"]
        raise KeyError((version, label))
    return json.loads((EVIDENCE / f"captures/catalog-{version}-{label}.json").read_text())["tools"]


def stock_catalog(version):
    """The capture with the component off: the stock 78/77 tools."""

    return captured(version, "OFF")




class Harness(unittest.IsolatedAsyncioTestCase):
    """Loads the compiled release registry."""

    def setUp(self):
        self.compiled = load_reviewed_upstream_release_registry()


# ---------------------------------------------------------------------------
# HAMCP-198 R1-M1: complete-name reviewed-tool accounting.


def _named(tools, name):
    return next(item for item in tools if item.get("name") == name)


# ---------------------------------------------------------------------------
# Group 10: admission and descriptor binding (R4).


class AdmissionTests(Harness):

    def test_read_gateway_held_and_every_unbound_version_withhold(self):
        for version in VERSIONS:
            release = self.compiled.by_version[version]
            held = replace(release, provider_dispositions=tuple(
                (surface, "held" if surface == "read_gateway" else value)
                for surface, value in release.provider_dispositions))
            self.assertEqual(y.withheld_reason(release, signed_selection=False), None)
            self.assertEqual(y.withheld_reason(held, signed_selection=False), "optional_disposition_held")
            self.assertEqual(y.evaluate_optional(captured(version), held).status, "held")
            self.assertEqual(y.withheld_reason(release, signed_selection=True), "optional_signed_selection")
        self.assertEqual(y.withheld_reason(None, signed_selection=False), "optional_binding_absent")
        # HAMCP-437 I2a: the shipped registry holds only 9.2.0 (admitted,
        # HAMCP-371 N29); an unlisted version stays held
        # (test_an_unlisted_version_is_never_default_admitted).
        self.assertEqual({release.version for release in self.compiled.releases}, set(VERSIONS))
        with patch.dict(y.OPTIONAL_TOOL_BINDINGS):
            del y.OPTIONAL_TOOL_BINDINGS[(PRIMARY, TOOL)]
            self.assertEqual(y.withheld_reason(self.compiled.by_version[PRIMARY], signed_selection=False),
                             "optional_binding_absent")

    def test_load_assertions_fail_closed(self):
        registry = self.compiled
        y.validate_bindings_against_registry(registry)
        binding = y.OPTIONAL_TOOL_BINDINGS[(PRIMARY, TOOL)]
        cases = (
            ("optional_disposition_versions_mismatch",
             {"dispositions": {k: v for k, v in y.OPTIONAL_TOOL_DISPOSITIONS.items() if k != PRIMARY}}),
            ("optional_disposition_versions_mismatch",
             {"dispositions": {**y.OPTIONAL_TOOL_DISPOSITIONS, "9.9.9": "held"}}),
            ("optional_disposition_invalid",
             {"dispositions": {**y.OPTIONAL_TOOL_DISPOSITIONS, PRIMARY: "default"}}),
            ("optional_binding_version_unknown",
             {"bindings": {("9.9.9", TOOL): replace(binding, version="9.9.9")}}),
            ("optional_binding_version_unknown",
             {"bindings": {("8.4.3", TOOL): binding}}),
            ("optional_binding_model_mismatch",
             {"bindings": {(PRIMARY, TOOL): replace(
                 binding, runtime_contract_fingerprint_model="ha-mcp-operational-tool-descriptor-v1")}}),
            ("optional_binding_model_invalid",
             {"bindings": {(PRIMARY, TOOL): replace(binding, binding_model="synthetic-model")}}),
            ("optional_admitted_binding_absent",
             {"removed_bindings": ((PRIMARY, TOOL),)}),
        )
        for code, change in cases:
            with self.subTest(code=code, change=sorted(change)):
                with self.patched_tables(**change):
                    with self.assertRaisesRegex(y.OptionalBindingError, f"^{code}$"):
                        y.validate_bindings_against_registry(registry)
                    # The shipped registry load is the assertion point.
                    with self.assertRaisesRegex(UpstreamToolPolicyError, f"^{code}$"):
                        load_reviewed_upstream_release_registry(RELEASE_REGISTRY_PATH)

    @contextmanager
    def patched_tables(self, dispositions=None, bindings=None, removed_bindings=()):
        with patch.dict(y.OPTIONAL_TOOL_DISPOSITIONS, clear=dispositions is not None), \
                patch.dict(y.OPTIONAL_TOOL_BINDINGS):
            if dispositions is not None:
                y.OPTIONAL_TOOL_DISPOSITIONS.update(dispositions)
            if bindings is not None:
                y.OPTIONAL_TOOL_BINDINGS.update(bindings)
            for key in removed_bindings:
                del y.OPTIONAL_TOOL_BINDINGS[key]
            yield

    def test_an_unlisted_version_is_never_default_admitted(self):
        # HAMCP-184 rule: a version missing from the disposition table is
        # held, even with an otherwise matching binding for it.
        release = replace(self.compiled.by_version[PRIMARY], version="9.9.9")
        binding = y.OPTIONAL_TOOL_BINDINGS[(PRIMARY, TOOL)]
        with self.patched_tables(bindings={("9.9.9", TOOL): binding}):
            self.assertNotIn("9.9.9", y.OPTIONAL_TOOL_DISPOSITIONS)
            self.assertEqual(y.withheld_reason(release, signed_selection=False),
                             "optional_disposition_held")
            self.assertEqual(y.evaluate_optional(captured(PRIMARY), release).status, "held")

    def test_every_registry_version_has_an_explicit_disposition(self):
        self.assertEqual(set(y.OPTIONAL_TOOL_DISPOSITIONS), {r.version for r in self.compiled.releases})
        # HAMCP-437 I2a: the 9.1.x rows and the 8.6.0 hold are retired.
        self.assertEqual(y.OPTIONAL_TOOL_DISPOSITIONS, {version: "admitted" for version in VERSIONS})

    def test_captures_are_pinned_with_provenance(self):
        for version in VERSIONS:
            for tool in y.optional_names(version):
                binding = y.OPTIONAL_TOOL_BINDINGS[(version, tool)]
                with self.subTest(version=version, tool=tool):
                    raw = (ROOT / binding.capture_resource).read_bytes()
                    self.assertEqual(sha256(raw).hexdigest(), binding.capture_sha256)
                    self.assertEqual(binding.source_commit, self.compiled.by_version[version].source_commit)
                    capture = json.loads(raw)
                    self.assertEqual(capture["server_version"] if version == "9.2.0"
                                     else capture["initialize_result"]["serverInfo"]["version"], version)
                    observed = next(t for t in json.loads(raw)["tools"] if t["name"] == tool)
                    self.assertEqual(runtime_contract_fingerprint(observed, model=binding.runtime_contract_fingerprint_model),
                                     binding.runtime_contract_fingerprint)
                    self.assertEqual(binding.binding_model, y.BINDING_MODEL)
                    self.assertEqual(binding.adapter_token is not None, tool == TOOL)
                    self.assertEqual(binding.classification,
                                     "mixed_or_requires_wrapper" if tool == TOOL else "prohibited")
        manifest = (EVIDENCE / "MANIFEST.sha256").read_text()
        sums = S8_SUMS.read_text().splitlines()
        for version in VERSIONS:
            digest = y.OPTIONAL_TOOL_BINDINGS[(version, TOOL)].capture_sha256
            if version == "9.2.0":
                self.assertIn(f"{digest}  {S8_CAPTURES[0]}", sums)
            else:
                self.assertIn(f"{digest}  ./captures/catalog-{version}-A.json", manifest)

# ---------------------------------------------------------------------------
# Group 12: invariants unchanged.


class InvariantTests(Harness):
    def test_order_fingerprints_cover_only_stock_names(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                stock_order = [t["name"] for t in stock_catalog(version)]
                exact_order = [t["name"] for t in captured(version) if t["name"] not in y.optional_names(version)]
                self.assertEqual(exact_order, stock_order)
                self.assertEqual(schema_fingerprint(stock_order), EXACT_RUNTIME_TOOL_ORDER_FINGERPRINTS[version])
                self.assertNotEqual(schema_fingerprint([t["name"] for t in captured(version)]),
                                    EXACT_RUNTIME_TOOL_ORDER_FINGERPRINTS[version])

    def test_policy_and_registry_documents_hold_no_optional_name(self):
        registry_text = RELEASE_REGISTRY_PATH.read_text()
        for name in y.ALL_OPTIONAL_NAMES:
            self.assertNotIn(name, registry_text)
        for release in self.compiled.releases:
            with self.subTest(version=release.version):
                raw = (ROOT / release.policy_resource).read_bytes() if (ROOT / release.policy_resource).exists() \
                    else (RELEASE_REGISTRY_PATH.parent / release.policy_resource).read_bytes()
                self.assertEqual("sha256:" + sha256(raw).hexdigest(), release.policy_sha256)
                self.assertFalse(set(y.ALL_OPTIONAL_NAMES) & set(release.policy.by_name))
                for name in y.ALL_OPTIONAL_NAMES:
                    self.assertNotIn(name.encode(), raw)

    def test_whole_catalog_validator_still_refuses_the_exact_catalog(self):
        for version in VERSIONS:
            release = self.compiled.by_version[version]
            for tools, valid, extra in ((stock_catalog(version), True, 0),
                                        (captured(version), False, len(y.optional_names(version)))):
                with self.subTest(version=version, count=len(tools)):
                    result = validate_reviewed_release_catalog(
                        release, observed_server_name="ha-mcp", observed_upstream_version=version,
                        observed_protocol_version="2025-03-26", tools=tools)
                    self.assertEqual(result.valid, valid)
                    self.assertEqual(result.additional_tool_count, extra)


if __name__ == "__main__":
    unittest.main()
