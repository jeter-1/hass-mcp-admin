"""HAMCP-319 section 5.1 case runners for the 91_only lane (offline).

Exercises ``scripts/exact_image_admission_91_runners.py`` and the lane job in
``.github/workflows/ci.yml`` without Docker, network or any live system:

* every listed case of each active configuration is produced by a workflow
  step conditioned on that configuration, exactly once, by a real runner;
* the 9.1 positive endpoint is the full ``/synthetic-upstream-secret/mcp``
  path followed by ``/catalog/full`` and the short form is refused;
* the side_by_side lane, its beta.7 rollback stage and its persisted-data
  transitions are retired (HAMCP-437, HAMCP-405);
* a runner that does not execute, a wrong endpoint form, and a dormant or
  identity-only lane never produce a passing lane or an ACCEPTED gate.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
if str(ROOT / "tests") not in sys.path:
    sys.path.append(str(ROOT / "tests"))
from support import governed91_evidence  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lanes = _load("exact_image_admission_lanes")
runners = _load("exact_image_admission_91_runners")
typed = _load("exact_image_admission_91_typed")

WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
JOB = "exact-image-admission-lanes"
RUNNER_CONFIGURATIONS = ("91_only",)
STRICT = "http://abcdef12-ha-mcp:18086/synthetic-upstream-secret/mcp/catalog/full"
SHORT_STRICT = "http://abcdef12-ha-mcp:18086/synthetic-upstream-secret/catalog/full"
LEGACY = "http://abcdef12-ha-mcp:18086/synthetic-upstream-secret/mcp"
PEER_STRICT = "http://127.0.0.1:18086/synthetic-upstream-secret/mcp/catalog/full"
PEER_LEGACY = "http://127.0.0.1:18086/synthetic-upstream-secret/mcp"
LANE_VERSION = "2.4.2-beta.26"
PROTOCOL = "2025-03-26"
COMMIT = "a" * 40


def workflow_job() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][JOB]


def step_configurations(step: dict) -> set[str]:
    condition = str(step.get("if", ""))
    if "matrix.state == 'active'" not in condition:
        return set()
    equal = re.findall(r"matrix\.configuration == '([0-9a-z_]+)'", condition)
    unequal = re.findall(r"matrix\.configuration != '([0-9a-z_]+)'", condition)
    configurations = set(equal) if equal else set(lanes.CASES)
    return configurations - set(unequal)


def produced_cases(step: dict, configuration: str) -> list[str]:
    text = str(step.get("run", ""))
    produced = re.findall(r"admission-cases/([0-9a-z_]+)\.json", text)
    if "exact_image_admission_lanes.py identity" in text:
        produced += [f"image_identity_{role}" for role in lanes.ROLES[configuration]]
    if "exact_image_admission_91_typed.py" in text:
        produced.append(typed.CASE)
    if "exact_image_admission_91_governed.py" in text:
        produced += list(governed91_evidence.governed.CASES_BY_CONFIGURATION.get(configuration, ()))
    return produced


RETIRED_BLOCKS = {name: {"status": "retired"} for name in
                  ("upstream_dashboard", "upstream_read_gateway", "delegated_tools")}


def health(version: str = LANE_VERSION, **blocks) -> dict:
    return {"success": True, "operation": "get_server_health",
            "data": {"server": {"version": version}, **json.loads(json.dumps(RETIRED_BLOCKS)), **blocks}}


# The reviewed 9.2.0 capture,
# and the five optional filesystem descriptors as the 9.2.0 image advertises
# them with the toggle enabled (HAMCP-371 S8 standalone fs-on capture).
REVIEWED_91 = runners.load_reviewed_91_capture()
OPTIONAL_91 = [tool for tool in json.loads((ROOT / "docs" / "evidence" / "hamcp371" / "s8" / "profiles-2"
                                            / "out" / "standalone-9.2.0-fs-on" / "capture.json")
                                           .read_text(encoding="utf-8"))["tools"]
               if tool["name"] in runners.OPTIONAL_NAMES]
def peer_tools_91() -> list:
    return json.loads(json.dumps(REVIEWED_91[:40] + OPTIONAL_91 + REVIEWED_91[40:]))


def refused_probe() -> dict:
    return {"mcp_is_error": True, "refused_undispatched": True}


FIXTURE = {"rest_reads": 10, "websocket_reads": 4, "http_mutations": 0, "websocket_mutations": 0}


def health_case(expect: str, **overrides):
    configuration, name = runners.EXPECTATIONS[expect]
    arguments = dict(
        configured_url=STRICT if lanes.case_form(configuration, name) == "strict_full" else LEGACY,
        engineering_version=LANE_VERSION, container_image=runners.LANE_ENGINEERING_IMAGE,
        tool_names=sorted(runners.NATIVE_OWNERS), probe=refused_probe(), fixture_before=dict(FIXTURE),
        fixture_after=dict(FIXTURE), health_before=health(), health_after=health(),
        peer_requests=0, peer_control=3,
    )
    if expect == "admitted_strict_91":
        arguments.update(peer_tools=peer_tools_91(), reviewed_tools=REVIEWED_91)
    arguments.update(overrides)
    return runners.evaluate_health_case(expect, **arguments)


def gateway_source(version: str, optional: str, **overrides) -> dict:
    return {"result": "PASS", "upstream_version": version, "dynamic_tool_count": 0,
            "observed_catalog_fingerprint": "f" * 64, "optional_exposed_tools": [],
            "observed_optional_tools": list(runners.OPTIONAL_NAMES) if optional == "on_wire" else [],
            "peer_requests_during_engineering": 0, "peer_request_control": 5, **overrides}


def gateway_case(configuration: str, name: str, **overrides):
    version, optional = runners.GATEWAY_CASES[(configuration, name)]
    form = lanes.case_form(configuration, name)
    arguments = dict(
        source=gateway_source(version, optional),
        configured_url=STRICT if form == "strict_full" else LEGACY,
        upstream_endpoint=PEER_STRICT if form == "strict_full" else PEER_LEGACY,
        engineering_version=LANE_VERSION, container_image=runners.LANE_ENGINEERING_IMAGE,
        health=health(),
    )
    arguments.update(overrides)
    return runners.evaluate_gateway_case(configuration, name, **arguments)


PEER_VERSIONS = {"candidate": "9.2.0"}


def synthetic_peer(role: str) -> dict:
    seed = "b" if role == "baseline" else "c"
    return {"upstream_version": PEER_VERSIONS[role], "image_index_digest": "sha256:" + seed * 64,
            "architecture_image_digests": {"linux/amd64": "sha256:" + seed + "1" * 63,
                                           "linux/arm64": "sha256:" + seed + "2" * 63}}


def lane_row(configuration: str, state: str = "active", architecture: str = "amd64") -> dict:
    row = {"configuration": configuration, "architecture": architecture, "state": state,
           "runner": "ubuntu-24.04" if architecture == "amd64" else "ubuntu-24.04-arm",
           "peers": {role: synthetic_peer(role) for role in lanes.ROLES[configuration]}}
    if state == "dormant":
        row["dormant_reason"] = "synthetic dormant reason"
    return row


def passing_results(configuration: str, architecture: str = "amd64") -> dict:
    results = {}
    for case in lanes.CASES[configuration]:
        observed = {"negotiated_protocol": lanes.EXPECTED_PROTOCOL}
        if case.name.startswith("image_identity_"):
            role = case.name.removeprefix("image_identity_")
            peer = synthetic_peer(role)
            observed = {"role": role, "version": peer["upstream_version"], "image_digest": peer["image_index_digest"],
                        "manifest_digest": peer["architecture_image_digests"]["linux/" + architecture],
                        "config_digest": "sha256:" + "e" * 64}
        if case.name in governed91_evidence.governed.REQUIRED_OPERATIONS:
            observed = governed91_evidence.passing_observed(case.name)
        results[case.name] = lanes.case_result(case.name, "passed", form=case.endpoint_form, observed=observed)
    return results


class WorkflowCaseCoverageTests(unittest.TestCase):
    def test_every_listed_case_has_exactly_one_runner_step_per_configuration(self) -> None:
        job = workflow_job()
        for configuration in RUNNER_CONFIGURATIONS:
            produced: list[str] = []
            for step in job["steps"]:
                if configuration in step_configurations(step):
                    produced += produced_cases(step, configuration)
            with self.subTest(configuration=configuration):
                self.assertEqual(sorted(produced), sorted(lanes.case_names(configuration)))

    def test_runner_steps_write_only_their_own_configuration_cases(self) -> None:
        for step in workflow_job()["steps"]:
            configurations = step_configurations(step)
            if len(configurations) != 1:
                continue
            (configuration,) = configurations
            for name in produced_cases(step, configuration):
                with self.subTest(step=step.get("name"), case=name):
                    self.assertIn(name, lanes.case_names(configuration))

    def test_no_placeholder_or_skip_path_remains_for_active_lanes(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("Active lane without an established case runner", text)
        for step in workflow_job()["steps"]:
            with self.subTest(step=step.get("name")):
                self.assertNotIn("continue-on-error", step)
                self.assertNotIn("--status skipped", str(step.get("run", "")))

    def test_manifest_and_cleanup_always_run_and_gate_job_is_unchanged_in_shape(self) -> None:
        steps = {step.get("name"): step for step in workflow_job()["steps"]}
        self.assertEqual(steps["Write section 5.1 acceptance manifest"]["if"], "always()")
        cleanup = steps["Remove disposable exact-image admission environment"]["run"]
        for container in ("engineering-admission-91-strict", "engineering-admission-91-legacy",
                          "engineering-admission-91-fs", "exact-admission-upstream"):
            self.assertIn(container, cleanup)
        self.assertIn("label=io.hass-mcp.typed91", cleanup)

    def test_lane_runners_stay_on_reviewed_hosted_images_without_new_permissions(self) -> None:
        job = workflow_job()
        self.assertEqual(job["runs-on"], "${{ matrix.runner || 'ubuntu-24.04' }}")
        self.assertNotIn("permissions", job)
        self.assertNotIn("secrets.", WORKFLOW.read_text(encoding="utf-8").split(f"  {JOB}:", 1)[1]
                         .split("\n  exact-image-admission-manifest-gate:", 1)[0])


class StrictFullEndpointTests(unittest.TestCase):
    def test_workflow_values_use_the_full_secret_path_followed_by_catalog_full(self) -> None:
        env = workflow_job()["env"]
        self.assertEqual(env["STRICT_FULL_UPSTREAM_URL"], STRICT)
        self.assertEqual(env["PEER_STRICT_FULL_URL"], PEER_STRICT)
        self.assertEqual(env["LEGACY_UPSTREAM_URL"], LEGACY)
        self.assertEqual(env["PEER_LEGACY_URL"], PEER_LEGACY)

    def test_short_catalog_full_form_appears_nowhere_in_the_lane_workflow(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("synthetic-upstream-secret/catalog/full", text)

    def test_endpoint_problem_accepts_only_the_exact_lane_values(self) -> None:
        self.assertIsNone(runners.endpoint_problem(STRICT, "strict_full"))
        self.assertIsNone(runners.endpoint_problem(PEER_STRICT, "strict_full"))
        self.assertIsNone(runners.endpoint_problem(LEGACY, "legacy"))
        self.assertEqual(runners.endpoint_problem(SHORT_STRICT, "strict_full"), "endpoint_path_not_lane_value")
        self.assertEqual(runners.endpoint_problem(STRICT, "legacy"), "endpoint_form_mismatch")
        self.assertEqual(runners.endpoint_problem(LEGACY, "strict_full"), "endpoint_form_mismatch")
        self.assertEqual(runners.endpoint_problem(STRICT + "?x=1", "strict_full"), "endpoint_not_canonical")
        self.assertEqual(runners.endpoint_problem(STRICT.replace("mcp/", "mc%70/"), "strict_full"),
                         "endpoint_not_canonical")
        self.assertEqual(runners.endpoint_problem("https://abcdef12-ha-mcp:18086/synthetic-upstream-secret/mcp",
                                                  "legacy"), "endpoint_not_loopback_peer")
        self.assertEqual(runners.endpoint_problem("http://example.com:18086/synthetic-upstream-secret/mcp",
                                                  "legacy"), "endpoint_not_loopback_peer")

    def test_strict_cases_with_the_short_form_fail(self) -> None:
        status, reason, _ = health_case("admitted_strict_91", configured_url=SHORT_STRICT)
        self.assertEqual((status, reason), ("failed", "endpoint_path_not_lane_value"))
        status, reason, _ = gateway_case("91_only", "91_parity_read_gateway_acceptance",
                                         configured_url=SHORT_STRICT)
        self.assertEqual((status, reason), ("failed", "endpoint_path_not_lane_value"))
        status, reason, _ = gateway_case("91_only", "91_parity_read_gateway_acceptance",
                                         upstream_endpoint="http://127.0.0.1:18086/synthetic-upstream-secret/catalog/full")
        self.assertEqual((status, reason), ("failed", "endpoint_path_not_lane_value"))

    def test_wrong_endpoint_form_for_the_case_fails(self) -> None:
        status, reason, _ = health_case("admitted_strict_91", configured_url=LEGACY)
        self.assertEqual((status, reason), ("failed", "endpoint_form_mismatch"))
        status, reason, _ = gateway_case("91_only", "91_parity_read_gateway_acceptance",
                                         configured_url=LEGACY, upstream_endpoint=PEER_LEGACY)
        self.assertEqual((status, reason), ("failed", "endpoint_form_mismatch"))

    def test_engineering_command_refuses_the_short_form_and_unlisted_inputs(self) -> None:
        base = dict(name="engineering-admission-x", image=runners.LANE_ENGINEERING_IMAGE, data_dir="/tmp/d",
                    mcp_port=18100, approval_port=18110)
        command = runners.engineering_command(upstream_url=STRICT, **base)
        self.assertIn(f"UPSTREAM_DASHBOARD_MCP_URL={STRICT}", command)
        self.assertEqual(command[-1], runners.LANE_ENGINEERING_IMAGE)
        cases = {
            "engineering_upstream_url_not_lane_value": dict(upstream_url=SHORT_STRICT),
            "engineering_image_not_allowed": dict(upstream_url=STRICT, image="ghcr.io/jeter-1/hass-mcp-engineering-beta:2.4.2-beta.7"),
            "engineering_container_name_invalid": dict(upstream_url=STRICT, name="other-container"),
            "engineering_port_out_of_range": dict(upstream_url=STRICT, mcp_port=8099),
        }
        for category, changes in cases.items():
            with self.subTest(category=category):
                arguments = {**base, **changes}
                with self.assertRaisesRegex(lanes.LaneFailure, category):
                    runners.engineering_command(**arguments)


class PeerCommandTests(unittest.TestCase):
    def row(self, version: str = "9.2.0") -> dict:
        digest = "sha256:" + "d" * 64
        return {"upstream_image": f"ghcr.io/homeassistant-ai/ha-mcp@{digest}", "image_index_digest": digest,
                "upstream_version": version}

    def test_candidate_peer_carries_the_contract_app_options_and_toggle(self) -> None:
        enabled = runners.peer_command(self.row(), "candidate", filesystem="enabled")
        disabled = runners.peer_command(self.row(), "candidate", filesystem="disabled")
        for option in ("ENABLE_TOOL_SEARCH=true", "ENABLE_BETA_FEATURES=true", "READ_ONLY_MODE=false",
                       f"MCP_SECRET_PATH={runners.PEER_SECRET_PATH}", "MCP_HOST=127.0.0.1"):
            self.assertIn(option, enabled)
        self.assertIn("HAMCP_ENABLE_FILESYSTEM_TOOLS=true", enabled)
        self.assertIn("HAMCP_ENABLE_FILESYSTEM_TOOLS=false", disabled)
        self.assertEqual(enabled[-2], self.row()["upstream_image"])

    def test_peer_must_be_digest_pinned_from_the_reviewed_row(self) -> None:
        row = self.row()
        row["upstream_image"] = "ghcr.io/homeassistant-ai/ha-mcp:9.2.0"
        with self.assertRaisesRegex(lanes.LaneFailure, "peer_row_not_digest_pinned"):
            runners.peer_command(row, "candidate", filesystem="enabled")
        with self.assertRaisesRegex(lanes.LaneFailure, "peer_row_version_unexpected"):
            runners.peer_command(self.row("8.5.0"), "candidate", filesystem="enabled")
        # HAMCP-437: the 8.5.0 baseline peer retired with the 85_only and side_by_side lanes.
        with self.assertRaisesRegex(lanes.LaneFailure, "peer_role_unexpected"):
            runners.peer_command(self.row(), "baseline", filesystem="disabled")

    def test_workflow_starts_peers_only_from_the_lane_row(self) -> None:
        for step in workflow_job()["steps"]:
            text = str(step.get("run", ""))
            if "start-peer" in text:
                with self.subTest(step=step.get("name")):
                    self.assertIn('--peers "$LANE_PEERS"', text)
                    self.assertNotRegex(text, r"ghcr\.io/homeassistant-ai")


class HealthCaseTests(unittest.TestCase):
    def test_each_expectation_passes_on_its_observed_contract(self) -> None:
        for expect in runners.EXPECTATIONS:
            with self.subTest(expect=expect):
                self.assertEqual(health_case(expect)[:2], ("passed", ""))

    def test_the_strict_case_records_the_peer_catalog_and_the_silent_peer(self) -> None:
        _, _, observed = health_case("admitted_strict_91")
        self.assertEqual(observed["peer_catalog"]["advertised"], 82)
        self.assertEqual(observed["peer_catalog"]["reviewed_exact"], 77)
        self.assertEqual(observed["peer_catalog"]["optional_on_wire"], sorted(runners.OPTIONAL_NAMES))
        self.assertEqual((observed["peer_requests"], observed["peer_control"]), (0, 3))
        # The manifest accepts one protocol for the lane; Engineering negotiates none here.
        self.assertNotIn("negotiated_protocol", observed)

    def test_each_expectation_fails_on_any_sign_of_ha_mcp(self) -> None:
        native = sorted(runners.NATIVE_OWNERS)
        negatives = [
            ("delegated_alias_listed", dict(tool_names=[*native, "ha_mcp__ha_get_state"])),
            ("delegated_read_listed", dict(tool_names=[*native, "ha_get_blueprint"])),
            ("native_owner_not_listed", dict(tool_names=[])),
            ("tool_names_unreadable", dict(tool_names=None)),
            ("probe_not_observed", dict(probe=None)),
            ("delegated_read_not_refused", dict(probe={"mcp_is_error": False, "refused_undispatched": False})),
            ("delegated_read_not_refused", dict(probe={"mcp_is_error": True, "refused_undispatched": False})),
            ("fixture_not_observed", dict(fixture_before=None)),
            ("fixture_not_observed", dict(fixture_after=None)),
            ("fixture_mutation_observed", dict(fixture_after={**FIXTURE, "websocket_mutations": 1})),
            ("fixture_mutation_observed", dict(fixture_after={**FIXTURE, "http_mutations": 1})),
            ("peer_request_from_engineering", dict(peer_requests=1)),
            ("peer_request_from_engineering", dict(peer_requests=-1)),
            ("peer_requests_not_observed", dict(peer_requests=None)),
            ("peer_requests_not_observed", dict(peer_requests=False)),
            ("peer_log_control_missing", dict(peer_control=0)),
            ("peer_log_control_missing", dict(peer_control=None)),
            ("peer_log_control_missing", dict(peer_control=True)),
            ("health_missing", dict(health_before=None)),
            ("health_not_successful", dict(health_after={**health(), "success": False})),
            ("engineering_version_mismatch", dict(health_after=health("2.4.2-beta.1"))),
        ]
        for name in native:
            negatives.append(("native_owner_not_listed", dict(tool_names=[n for n in native if n != name])))
        for block in RETIRED_BLOCKS:
            for value in ({"status": "unavailable"}, {"status": "retired", "exposed_tools": []}, "retired", None):
                for when in ("health_before", "health_after"):
                    # health_problem itself needs a gateway block that is an object.
                    reason = ("health_data_missing" if block == "upstream_read_gateway" and not isinstance(value, dict)
                              else f"health_{block}_not_retired")
                    negatives.append((reason, {when: health(**{block: value})}))
        for expect in runners.EXPECTATIONS:
            for reason, overrides in negatives:
                with self.subTest(expect=expect, reason=reason, overrides=overrides):
                    self.assertEqual(health_case(expect, **overrides)[:2], ("failed", reason))

    def test_the_native_owners_are_real(self) -> None:
        # The real server, in memory: the lane's constants cannot drift from it.
        engineering = str(ROOT / "hass_mcp_engineering_beta")
        if engineering not in sys.path:
            sys.path.insert(0, engineering)
        from ha_mcp_engineering.tools import ENGINEERING_STATIC_TOOL_NAMES
        from ha_mcp_engineering.tools.compatibility import mcp as server
        from mcp.shared.memory import create_connected_server_and_client_session

        async def listed():
            async with create_connected_server_and_client_session(server._mcp_server) as session:
                return [tool.name for tool in (await session.list_tools()).tools]

        names = asyncio.run(listed())
        self.assertIsNone(runners.listed_names_problem(names))
        self.assertEqual(set(names), set(ENGINEERING_STATIC_TOOL_NAMES))


class RefusalTests(unittest.TestCase):
    """What the lane accepts as "that tool is gone" is what the real gateway answers, and nothing weaker."""

    @staticmethod
    def gateway_answer(name: str):
        from mcp.types import CallToolResult

        from tests.test_hamcp164_core_gate_fail_closed import RecordingCore, call, gateway_for, tool_result

        gateway, _app = gateway_for(RecordingCore())
        return CallToolResult.model_validate(tool_result(asyncio.run(call(gateway, name))))

    def test_the_real_gateway_refuses_a_former_read_and_a_name_it_never_had(self) -> None:
        for name, reason in ((runners.PROBE_TOOL, "upstream_not_admitted"),
                             ("ha_mcp__ha_search", "upstream_not_admitted"),
                             ("ha_write_file", "core_requirement_unmapped"),
                             ("ha_call_service", "core_requirement_unmapped")):
            with self.subTest(name=name):
                answer = self.gateway_answer(name)
                self.assertTrue(runners.refused_undispatched(answer, name))
                self.assertEqual(runners.decoded_content(answer)["details"]["reason"], reason)
        self.assertEqual(runners.probe_evidence(self.gateway_answer(runners.PROBE_TOOL)), refused_probe())

    def test_anything_weaker_is_not_a_refusal(self) -> None:
        name = runners.PROBE_TOOL
        good = runners.decoded_content(self.gateway_answer(name))

        def answer(value, is_error=True):
            text = value if isinstance(value, str) else json.dumps(value)
            return SimpleNamespace(isError=is_error, content=[SimpleNamespace(text=text)])

        self.assertTrue(runners.refused_undispatched(answer(good), name))
        weaker = [answer(good, False), answer(good, None), answer(f"Unknown tool: {name}"), answer("[]"), None,
                  answer({**good, "success": True}), answer({**good, "success": None}),
                  answer({**good, "operation": "ha_get_state"}), answer({**good, "details": None}),
                  answer({**good, "error": "CoreRequirementUnmapped"}), answer({**good, "error": ["x"]}),
                  # Delegated reads admitted: the opposite of retired.
                  answer({**good, "error": "DelegatedToolNotAdmitted",
                          "details": {**good["details"], "reason": "delegated_tool_not_admitted"}}),
                  answer({**good, "details": {**good["details"], "reason": "core_authority_missing"}})]
        for key, nothing in runners.NOTHING_SENT.items():
            for other in (True, 1, None, 0 if nothing is False else False):
                weaker.append(answer({**good, "details": {**good["details"], key: other}}))
            weaker.append(answer({**good, "details": {k: v for k, v in good["details"].items() if k != key}}))
        for index, value in enumerate(weaker):
            with self.subTest(index=index):
                self.assertFalse(runners.refused_undispatched(value, name))
                self.assertFalse(runners.probe_evidence(value)["refused_undispatched"])


class GatewayCaseTests(unittest.TestCase):
    def test_each_gateway_case_passes_on_its_observed_contract(self) -> None:
        for configuration, name in runners.GATEWAY_CASES:
            with self.subTest(case=name):
                status, reason, observed = gateway_case(configuration, name)
                self.assertEqual((status, reason), ("passed", ""))
                self.assertEqual(observed["peer_requests_during_engineering"], 0)

    def test_gateway_negatives(self) -> None:
        name = ("91_only", "91_parity_read_gateway_acceptance")
        self.assertEqual(gateway_case(*name, source=None)[:2], ("failed", "acceptance_result_missing"))
        self.assertEqual(gateway_case(*name, source={**gateway_source("9.2.0", "on_wire"), "result": "FAIL"})[:2],
                         ("failed", "acceptance_result_not_pass"))
        self.assertEqual(gateway_case(*name, health=None)[:2], ("failed", "health_missing"))
        self.assertEqual(gateway_case(*name, source=gateway_source("9.2.0", "absent"))[:2],
                         ("failed", "filesystem_tools_not_on_wire"))
        self.assertEqual(gateway_case("91_only", "91_filesystem_disabled_variant",
                                      source=gateway_source("9.2.0", "on_wire"))[:2],
                         ("failed", "filesystem_disabled_tools_on_wire"))
        source = gateway_source("9.2.0", "on_wire")
        for reason, change in (
            ("delegated_read_exposed", dict(optional_exposed_tools=[runners.YAML_READER])),
            ("delegated_read_exposed", dict(dynamic_tool_count=1)),
            ("delegated_read_exposed", dict(dynamic_tool_count=None)),
            ("optional_accounting_missing", dict(observed_optional_tools=None)),
            ("optional_accounting_missing", dict(optional_exposed_tools=None)),
            ("acceptance_version_mismatch", dict(upstream_version="8.5.0")),
            ("peer_request_from_engineering", dict(peer_requests_during_engineering=1)),
            ("peer_requests_not_observed", dict(peer_requests_during_engineering=None)),
            ("peer_log_control_missing", dict(peer_request_control=0)),
            ("peer_log_control_missing", dict(peer_request_control=None)),
        ):
            with self.subTest(reason=reason, change=change):
                self.assertEqual(gateway_case(*name, source={**source, **change})[:2], ("failed", reason))
        for block in RETIRED_BLOCKS:
            with self.subTest(block=block):
                self.assertEqual(gateway_case(*name, health=health(**{block: {"status": "admitted_exact"}}))[:2],
                                 ("failed", f"health_{block}_not_retired"))
        status, reason, _ = runners.evaluate_gateway_case(
            "85_only", "unlisted_case", source={}, configured_url=LEGACY, upstream_endpoint=PEER_LEGACY,
            engineering_version=LANE_VERSION, container_image=None, health=None)
        self.assertEqual((status, reason), ("failed", "gateway_case_unlisted"))


class NonExecutionTests(unittest.TestCase):
    def args(self, directory: str, **overrides) -> argparse.Namespace:
        values = dict(configuration="91_only", case="91_parity_read_gateway_acceptance",
                      source=str(Path(directory) / "missing.json"), engineering_endpoint="http://127.0.0.1:18100/x/mcp",
                      configured_url=STRICT, upstream_endpoint=PEER_STRICT, expected_engineering_version=LANE_VERSION,
                      engineering_container="engineering-admission-91-strict",
                      output=str(Path(directory) / "case.json"))
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_gateway_runner_without_an_acceptance_result_writes_failed_and_never_calls_engineering(self) -> None:
        def session(*_args, **_kwargs):
            raise AssertionError("no acceptance result: Engineering must not be consulted")

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(runners, "container_image", return_value=runners.LANE_ENGINEERING_IMAGE), \
                redirect_stdout(io.StringIO()):
            args = self.args(directory)
            self.assertEqual(runners.command_gateway_case(args, session=session), 1)
            value = json.loads(Path(args.output).read_text())
        self.assertEqual((value["status"], value["reason"]), ("failed", "acceptance_result_missing"))
        self.assertEqual(value["endpoint_form"], "strict_full")

    def test_health_runner_observation_error_writes_failed(self) -> None:
        async def session(*_args, **_kwargs):
            raise ConnectionRefusedError

        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()):
            output = Path(directory) / "case.json"
            args = argparse.Namespace(
                configuration="91_only", case="91_strict_admission_positive", expect="admitted_strict_91",
                engineering_endpoint="http://127.0.0.1:18100/x/mcp", configured_url=STRICT,
                expected_engineering_version=LANE_VERSION, engineering_container="engineering-admission-91-strict",
                fixture_stats_url=None, peer_container=None, mark=None, wait_seconds=0,
                upstream_endpoint=PEER_STRICT, output=str(output))
            self.assertEqual(runners.command_health_case(args, session=session), 1)
            value = json.loads(output.read_text())
        self.assertEqual(value["status"], "failed")
        self.assertTrue(value["reason"].startswith("observation_failed"))

    def test_runner_never_writes_skipped(self) -> None:
        source = (ROOT / "scripts" / "exact_image_admission_91_runners.py").read_text(encoding="utf-8")
        self.assertNotIn('"skipped"', source)

    def test_unexecuted_case_fails_the_lane(self) -> None:
        for configuration in RUNNER_CONFIGURATIONS:
            for missing in lanes.case_names(configuration):
                results = passing_results(configuration)
                del results[missing]
                with self.subTest(configuration=configuration, missing=missing):
                    manifest = lanes.build_manifest(lane_row(configuration), COMMIT, results)
                    self.assertEqual(manifest["result"], "FAIL")
                    statuses = {case["name"]: case["status"] for case in manifest["cases"]}
                    self.assertEqual(statuses[missing], "not_executed")

    def test_complete_passing_results_pass_the_lane(self) -> None:
        for configuration in RUNNER_CONFIGURATIONS:
            manifest = lanes.build_manifest(lane_row(configuration), COMMIT, passing_results(configuration))
            self.assertEqual(manifest["result"], "PASS")
            self.assertEqual(manifest["executed_count"], len(lanes.case_names(configuration)))

    def test_failed_or_skipped_case_fails_the_lane(self) -> None:
        for status in ("failed", "skipped"):
            results = passing_results("91_only")
            results["91_parity_read_gateway_acceptance"] = lanes.case_result(
                "91_parity_read_gateway_acceptance", status, form="strict_full", reason="synthetic")
            with self.subTest(status=status):
                self.assertEqual(lanes.build_manifest(lane_row("91_only"), COMMIT, results)["result"], "FAIL")

    def test_wrong_endpoint_form_in_a_case_result_is_refused(self) -> None:
        results = passing_results("91_only")
        results["91_strict_admission_positive"] = lanes.case_result(
            "91_strict_admission_positive", "passed", form="legacy", observed={"negotiated_protocol": PROTOCOL})
        with self.assertRaisesRegex(lanes.LaneFailure, "manifest_case_form_mismatch"):
            lanes.build_manifest(lane_row("91_only"), COMMIT, results)

    def test_identity_only_lane_is_never_a_pass(self) -> None:
        for configuration in RUNNER_CONFIGURATIONS:
            results = {name: value for name, value in passing_results(configuration).items()
                       if name.startswith("image_identity_")}
            with self.subTest(configuration=configuration):
                manifest = lanes.build_manifest(lane_row(configuration), COMMIT, results)
                self.assertEqual(manifest["result"], "FAIL")

    def test_dormant_lane_is_not_executed_and_never_accepted(self) -> None:
        for configuration in RUNNER_CONFIGURATIONS:
            manifest = lanes.build_manifest(lane_row(configuration, "dormant"), COMMIT, {})
            self.assertEqual(manifest["result"], "NOT_EXECUTED")
            with self.assertRaisesRegex(lanes.LaneFailure, "manifest_dormant_lane_has_case_results"):
                lanes.build_manifest(lane_row(configuration, "dormant"), COMMIT, passing_results(configuration))

    def test_gate_accepts_a_configuration_only_when_both_architectures_pass(self) -> None:
        rows = [lane_row(configuration, architecture=architecture)
                for configuration in lanes.CASES for architecture in lanes.ARCHITECTURES]
        matrix = {"include": rows}

        def manifests(override):
            values = []
            for row in rows:
                results = passing_results(row["configuration"], row["architecture"])
                state_row = dict(row)
                if (row["configuration"], row["architecture"]) in override:
                    kind = override[(row["configuration"], row["architecture"])]
                    if kind == "dormant":
                        state_row = lane_row(row["configuration"], "dormant", row["architecture"])
                        results = {}
                    elif kind == "identity_only":
                        results = {k: v for k, v in results.items() if k.startswith("image_identity_")}
                    elif kind == "unexecuted":
                        results.pop(lanes.case_names(row["configuration"])[-1])
                values.append(lanes.build_manifest(state_row, COMMIT, results))
            return values

        acceptance, errors = lanes.verify_manifests(manifests({}), matrix, COMMIT)
        self.assertEqual(errors, [])
        for configuration in RUNNER_CONFIGURATIONS:
            self.assertEqual(acceptance[configuration], "ACCEPTED")
        for kind in ("dormant", "identity_only", "unexecuted"):
            for configuration in RUNNER_CONFIGURATIONS:
                with self.subTest(kind=kind, configuration=configuration):
                    acceptance, _ = lanes.verify_manifests(
                        manifests({(configuration, "arm64"): kind}), matrix, COMMIT)
                    self.assertNotEqual(acceptance[configuration], "ACCEPTED")
        for configuration in RUNNER_CONFIGURATIONS:
            dormant_rows = {(configuration, architecture): "dormant" for architecture in lanes.ARCHITECTURES}
            acceptance, _ = lanes.verify_manifests(manifests(dormant_rows), matrix, COMMIT)
            self.assertNotEqual(acceptance[configuration], "ACCEPTED")


class StrictCatalogExactnessTests(unittest.TestCase):
    """Josh, 2026-11-07 (ruling 3): every tool exact on every field, exact set, no duplicates."""

    def strict(self, peer=None):
        return health_case("admitted_strict_91", peer_tools=peer if peer is not None else peer_tools_91())[:2]

    def test_reviewed_capture_is_the_exact_9_1_contract(self) -> None:
        self.assertEqual(len(REVIEWED_91), 77)
        self.assertEqual(sorted(tool["name"] for tool in OPTIONAL_91), sorted(runners.OPTIONAL_NAMES))
        self.assertEqual(self.strict(), ("passed", ""))

    def test_every_descriptor_field_of_every_reviewed_tool_is_compared(self) -> None:
        # Not only the automatic-read routes: a write tool, a physical action,
        # and the held canary tool are compared field by field too.
        for name in ("ha_get_state", "ha_restart", "ha_config_set_automation", "ha_get_operation_status"):
            index = next(i for i, tool in enumerate(peer_tools_91()) if tool["name"] == name)
            for field in runners.DESCRIPTOR_FIELDS[1:]:
                with self.subTest(name=name, field=field):
                    peer = peer_tools_91()
                    if field not in peer[index]:
                        continue
                    peer[index][field] = {"changed": True} if isinstance(peer[index][field], dict) else "changed"
                    self.assertEqual(self.strict(peer), ("failed", f"peer_catalog_{field.strip('_')}_mismatch"))

    def test_nested_and_type_level_differences_are_mismatches(self) -> None:
        peer = peer_tools_91()
        tool = next(tool for tool in peer if tool["name"] == "ha_restart")
        tool["annotations"]["destructiveHint"] = 1 if tool["annotations"].get("destructiveHint") is True else True
        self.assertEqual(self.strict(peer), ("failed", "peer_catalog_annotations_mismatch"))
        peer = peer_tools_91()
        tool = next(tool for tool in peer if tool["name"] == "ha_get_state")
        tool["inputSchema"].setdefault("properties", {})["extra"] = {"type": "string"}
        self.assertEqual(self.strict(peer), ("failed", "peer_catalog_inputSchema_mismatch"))
        peer = peer_tools_91()
        tool = next(tool for tool in peer if tool["name"] == "ha_get_state")
        tool["description"] += " "
        self.assertEqual(self.strict(peer), ("failed", "peer_catalog_description_mismatch"))

    def test_added_or_removed_descriptor_keys_are_mismatches(self) -> None:
        peer = peer_tools_91()
        peer[0]["icons"] = []
        self.assertEqual(self.strict(peer), ("failed", "peer_catalog_descriptor_keys_mismatch"))
        peer = peer_tools_91()
        tool = next(tool for tool in peer if "outputSchema" in tool and tool["name"] in
                    {item["name"] for item in REVIEWED_91})
        del tool["outputSchema"]
        self.assertEqual(self.strict(peer), ("failed", "peer_catalog_descriptor_keys_mismatch"))

    def test_set_must_equal_reviewed_plus_exactly_the_optional_tools(self) -> None:
        peer = [tool for tool in peer_tools_91() if tool["name"] != "ha_restart"]
        self.assertEqual(self.strict(peer), ("failed", "peer_catalog_missing_reviewed_tool"))
        peer = peer_tools_91()
        next(tool for tool in peer if tool["name"] == "ha_get_state")["name"] = "ha_get_state_v2"
        self.assertEqual(self.strict(peer), ("failed", "peer_catalog_missing_reviewed_tool"))
        peer = peer_tools_91() + [{**OPTIONAL_91[0], "name": "ha_unreviewed_tool"}]
        self.assertEqual(self.strict(peer), ("failed", "peer_catalog_extra_tool"))
        peer = [tool for tool in peer_tools_91() if tool["name"] != "ha_write_file"]
        self.assertEqual(self.strict(peer), ("failed", "peer_catalog_optional_tool_missing"))
        peer = [tool for tool in peer_tools_91() if tool["name"] not in runners.OPTIONAL_NAMES]
        self.assertEqual(self.strict(peer), ("failed", "peer_catalog_optional_tool_missing"))

    def test_duplicates_fail(self) -> None:
        for name in ("ha_get_state", "ha_restart", runners.YAML_READER, "ha_delete_file"):
            with self.subTest(name=name):
                peer = peer_tools_91()
                peer.append(json.loads(json.dumps(next(tool for tool in peer if tool["name"] == name))))
                self.assertEqual(self.strict(peer), ("failed", "peer_catalog_duplicate_tool"))

    def test_wire_order_is_not_bound(self) -> None:
        # D1 (#407 correction round): the comparison is an order-insensitive
        # exact set; the optional tools may sit anywhere in the wire order.
        peer = peer_tools_91()
        moved = [tool for tool in peer if tool["name"] in runners.OPTIONAL_NAMES]
        peer = [tool for tool in peer if tool["name"] not in runners.OPTIONAL_NAMES] + moved
        self.assertEqual(self.strict(peer), ("passed", ""))

    def test_unreadable_or_unobserved_catalog_fails(self) -> None:
        self.assertEqual(health_case("admitted_strict_91", peer_tools=None)[:2], ("failed", "peer_catalog_unobserved"))
        self.assertEqual(health_case("admitted_strict_91", reviewed_tools=None)[:2],
                         ("failed", "reviewed_capture_missing"))
        self.assertEqual(self.strict([{"name": 1}]), ("failed", "peer_catalog_unreadable"))
        self.assertEqual(self.strict({"tools": []}), ("failed", "peer_catalog_unreadable"))

    def test_load_reviewed_capture_fails_closed(self) -> None:
        capture = json.loads(runners.REVIEWED_91_CAPTURE.read_text(encoding="utf-8"))
        bad = {
            "reviewed_capture_not_91": {**capture, "server_version": "8.5.0"},
            "reviewed_capture_unreadable": {**capture, "tool_count": 76},
            "reviewed_capture_invalid": {**capture, "tools": capture["tools"] + [capture["tools"][0]],
                                         "tool_count": 78},
        }
        with tempfile.TemporaryDirectory() as directory:
            for category, value in bad.items():
                with self.subTest(category=category):
                    path = Path(directory) / "capture.json"
                    path.write_text(json.dumps(value))
                    with self.assertRaisesRegex(runners.LaneFailure, category):
                        runners.load_reviewed_91_capture(path)

    def test_workflow_marks_the_peer_log_before_the_legacy_container_starts(self) -> None:
        steps = [step.get("run", "") for step in workflow_job()["steps"]]
        run = next(run for run in steps if "--expect catalog_mode_unadmitted_at_startup" in run)
        text = "\n".join(steps)
        self.assertIn("--peer-container exact-admission-upstream", run)
        self.assertRegex(run, r"--mark \S+")
        self.assertLess(text.index(" mark "), text.index("--name engineering-admission-91-legacy"))

    def test_workflow_lists_the_strict_peer_with_the_filesystem_tools_enabled(self) -> None:
        steps = workflow_job()["steps"]
        step = next(step for step in steps if "--expect admitted_strict_91" in step.get("run", ""))
        self.assertIn('--upstream-endpoint "$PEER_STRICT_FULL_URL"', step["run"])
        index = steps.index(step)
        peers = [s.get("run", "") for s in steps[:index + 1] if "start-peer" in s.get("run", "")
                 and "91_only" in str(s.get("if", ""))]
        self.assertTrue(peers and "--filesystem enabled" in peers[-1])
        self.assertEqual([s for s in steps if "--upstream-endpoint" in s.get("run", "")
                          and "health-case" in s.get("run", "")], [step])


class StrictCatalogOrderInsensitiveTests(unittest.TestCase):
    """D1: the catalog is an exact, order-insensitive set; fingerprints are diagnostic, never a gate."""

    def strict(self, peer):
        return health_case("admitted_strict_91", peer_tools=peer)

    def test_reordered_identical_catalog_passes(self) -> None:
        peer = peer_tools_91()
        peer[0], peer[1] = peer[1], peer[0]
        self.assertEqual(sorted(peer, key=lambda tool: tool["name"]),
                         sorted(peer_tools_91(), key=lambda tool: tool["name"]))
        self.assertEqual(self.strict(peer)[:2], ("passed", ""))
        self.assertEqual(self.strict(list(reversed(peer_tools_91())))[:2], ("passed", ""))

    def test_reordering_does_not_hide_missing_extra_duplicate_or_drift(self) -> None:
        base = list(reversed(peer_tools_91()))
        cases = {
            "peer_catalog_missing_reviewed_tool": [tool for tool in base if tool["name"] != "ha_restart"],
            "peer_catalog_extra_tool": base + [{**OPTIONAL_91[0], "name": "ha_unreviewed_tool"}],
            "peer_catalog_duplicate_tool": base + [json.loads(json.dumps(base[3]))],
            "peer_catalog_optional_tool_missing": [tool for tool in base if tool["name"] != "ha_write_file"],
        }
        drift = json.loads(json.dumps(base))
        next(tool for tool in drift if tool["name"] == "ha_get_state")["description"] += " changed"
        cases["peer_catalog_description_mismatch"] = drift
        keys = json.loads(json.dumps(base))
        next(tool for tool in keys if tool["name"] == "ha_get_state")["icons"] = []
        cases["peer_catalog_descriptor_keys_mismatch"] = keys
        for reason, peer in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(self.strict(peer)[:2], ("failed", reason))

    def test_the_wire_fingerprint_is_recorded_not_gated(self) -> None:
        peer = list(reversed(peer_tools_91()))
        status, reason, observed = self.strict(peer)
        self.assertEqual((status, reason), ("passed", ""))
        self.assertEqual(observed["peer_catalog"]["wire_fingerprint"], runners.canonical_fingerprint({"tools": peer}))


PEER_LINE = 'INFO:     127.0.0.1:40000 - "POST /synthetic-upstream-secret/mcp HTTP/1.1" 200 OK\n'


class HealthRunnerWindowTests(unittest.TestCase):
    """The runner counts the peer's own log from before Engineering started, and proves the log is read."""

    def run_case(self, expect="admitted_strict_91", *, engineering=0, listing=3, mark=None, started=True, **overrides):
        configuration, name = runners.EXPECTATIONS[expect]
        strict = lanes.case_form(configuration, name) == "strict_full"
        self.calls = calls = []
        log = {"lines": 0}

        async def session(_endpoint, *, probe):
            calls.append("probe" if probe else "health")
            log["lines"] += engineering
            return health(), sorted(runners.NATIVE_OWNERS), refused_probe() if probe else None

        async def catalog(endpoint):
            calls.append(("catalog", endpoint))
            log["lines"] += listing
            return peer_tools_91()

        def docker(command, **_kwargs):
            calls.append(tuple(command[1:]))
            if command[1] == "inspect":
                text = "2026-01-02T03:04:05.123456789Z\n" if started else "unknown\n"
            else:
                # Without --since the log also holds what came before the window.
                text = PEER_LINE * (log["lines"] + (0 if "--since" in command else 7))
            return subprocess.CompletedProcess(command, 0, text, "")

        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()):
            output = Path(directory) / "case.json"
            if mark is not None:
                (Path(directory) / "mark.json").write_text(json.dumps(mark))
            values = dict(configuration=configuration, case=name, expect=expect,
                          engineering_endpoint="http://127.0.0.1:18100/x/mcp",
                          configured_url=STRICT if strict else LEGACY,
                          expected_engineering_version=LANE_VERSION,
                          engineering_container="engineering-admission-91-strict",
                          fixture_stats_url="http://127.0.0.1:18123/stats", peer_container=None,
                          mark=str(Path(directory) / "mark.json") if mark is not None else None, wait_seconds=0,
                          upstream_endpoint=PEER_STRICT if strict else None, output=str(output))
            values.update(overrides)
            with mock.patch.object(runners, "container_image", return_value=runners.LANE_ENGINEERING_IMAGE), \
                    mock.patch.object(runners, "http_json", return_value={}), \
                    mock.patch.object(runners, "fixture_totals", side_effect=lambda _value: dict(FIXTURE)), \
                    mock.patch.object(runners.subprocess, "run", side_effect=docker):
                code = runners.command_health_case(argparse.Namespace(**values), session=session, catalog=catalog)
            value = json.loads(output.read_text())
        self.assertEqual(code, 0 if value["status"] == "passed" else 1)
        return value["status"], value.get("reason", "")

    def test_the_strict_window_opens_at_the_container_start_and_the_peer_is_listed_after_it(self) -> None:
        self.assertEqual(self.run_case(), ("passed", ""))
        since = ("logs", "--since", "2026-01-02T03:04:05.123456789Z", "exact-admission-upstream")
        self.assertEqual([call for call in self.calls if call != "health"][-4:],
                         ["probe", since, ("catalog", PEER_STRICT), since])

    def test_a_request_from_engineering_or_a_log_that_shows_nothing_fails_the_strict_case(self) -> None:
        self.assertEqual(self.run_case(engineering=1), ("failed", "peer_request_from_engineering"))
        self.assertEqual(self.run_case(listing=0), ("failed", "peer_log_control_missing"))
        self.assertEqual(self.run_case(started=False), ("failed", "engineering_start_time_unreadable"))

    def test_the_legacy_window_opens_at_the_mark(self) -> None:
        legacy = "catalog_mode_unadmitted_at_startup"
        mark = {"fixture": dict(FIXTURE), "peer_requests": 7}
        container = dict(peer_container="exact-admission-upstream")
        self.assertEqual(self.run_case(legacy, mark=mark, **container), ("passed", ""))
        self.assertFalse([call for call in self.calls if call[0] in ("catalog", "inspect")])
        self.assertEqual(self.run_case(legacy, mark=mark, engineering=1, **container),
                         ("failed", "peer_request_from_engineering"))
        self.assertEqual(self.run_case(legacy, mark={"fixture": dict(FIXTURE)}, **container),
                         ("failed", "peer_log_control_missing"))
        self.assertEqual(self.run_case(legacy, mark={"peer_requests": 7}, **container),
                         ("failed", "fixture_not_observed"))
        # The peer restarted without its log: a count below the mark is not silence.
        self.assertEqual(self.run_case(legacy, mark={**mark, "peer_requests": 9}, **container),
                         ("failed", "peer_request_from_engineering"))
        self.assertEqual(self.run_case(legacy, mark=mark, upstream_endpoint=PEER_STRICT, **container),
                         ("failed", "peer_catalog_outside_strict_admission"))

    def test_the_strict_case_lists_only_the_exact_lane_peer(self) -> None:
        for endpoint, reason in ((None, "peer_endpoint_missing"), (PEER_LEGACY, "endpoint_form_mismatch"),
                                 (STRICT.replace("abcdef12-ha-mcp", "example.com"), "endpoint_not_loopback_peer")):
            with self.subTest(reason=reason):
                self.assertEqual(self.run_case(upstream_endpoint=endpoint), ("failed", reason))
                self.assertFalse([call for call in self.calls if call[0] == "catalog"])

    def test_the_runner_waits_a_bounded_quiet_time_inside_the_window(self) -> None:
        with mock.patch.object(runners.time, "sleep") as sleep:
            self.assertEqual(self.run_case(wait_seconds=90.0), ("passed", ""))
        sleep.assert_called_once_with(runners.QUIET_SECONDS)
        self.assertGreaterEqual(runners.QUIET_SECONDS, 10)


if __name__ == "__main__":
    unittest.main()
