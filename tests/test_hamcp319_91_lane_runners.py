"""HAMCP-319 section 5.1 case runners for the 91_only lane (offline).

Exercises ``scripts/exact_image_admission_91_runners.py`` and the lane job in
``.github/workflows/ci.yml`` without Docker, network or any live system:

* every listed case of each active configuration is produced by a workflow
  step conditioned on that configuration, exactly once, by a real runner;
* the job starts no ha-mcp container and names no ha-mcp image or address;
* the side_by_side lane, its beta.7 rollback stage and its persisted-data
  transitions are retired (HAMCP-437, HAMCP-405);
* a runner that does not execute, an unexecuted case and a dormant lane never
  produce a passing lane or an ACCEPTED gate.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import io
import json
import re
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
LANE_VERSION = "2.4.2-beta.27"
# A read that ha-mcp served before 2.21.0; a fixed name, no lane constant.
FORMER_READ = "ha_get_blueprint"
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


GATEWAY_CASE = ("91_only", "91_parity_read_gateway_acceptance")


def gateway_source(**overrides) -> dict:
    return {"result": "PASS", "dynamic_tool_count": 0, "engineering_tool_count": 116, **overrides}


def gateway_case(configuration: str = GATEWAY_CASE[0], name: str = GATEWAY_CASE[1], **overrides):
    arguments = dict(source=gateway_source(), engineering_version=LANE_VERSION,
                     container_image=runners.LANE_ENGINEERING_IMAGE, health=health())
    arguments.update(overrides)
    return runners.evaluate_gateway_case(configuration, name, **arguments)


def lane_row(configuration: str, state: str = "active", architecture: str = "amd64") -> dict:
    row = {"configuration": configuration, "architecture": architecture, "state": state,
           "runner": "ubuntu-24.04" if architecture == "amd64" else "ubuntu-24.04-arm"}
    if state == "dormant":
        row["dormant_reason"] = "synthetic dormant reason"
    return row


def passing_results(configuration: str) -> dict:
    results = {}
    for name in lanes.CASES[configuration]:
        observed = {}
        if name in governed91_evidence.governed.REQUIRED_OPERATIONS:
            observed = governed91_evidence.passing_observed(name)
        results[name] = lanes.case_result(name, "passed", observed=observed)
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
                self.assertEqual(sorted(produced), sorted(lanes.CASES[configuration]))

    def test_runner_steps_write_only_their_own_configuration_cases(self) -> None:
        for step in workflow_job()["steps"]:
            configurations = step_configurations(step)
            if len(configurations) != 1:
                continue
            (configuration,) = configurations
            for name in produced_cases(step, configuration):
                with self.subTest(step=step.get("name"), case=name):
                    self.assertIn(name, lanes.CASES[configuration])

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
        # Every container and network the lane can leave behind, and none that it no longer starts.
        for name in ("engineering-admission-91-strict", "label=io.hass-mcp.typed91", "label=io.hass-mcp.governed91"):
            self.assertIn(name, cleanup)
        started = {name for step in steps.values()
                   for name in re.findall(r"--name (\S+)", str(step.get("run", "")))}
        self.assertEqual(started, {"engineering-admission-91-strict"})
        self.assertEqual(set(re.findall(r"engineering-admission-91-\w+", cleanup)), started)

    def test_lane_runners_stay_on_reviewed_hosted_images_without_new_permissions(self) -> None:
        job = workflow_job()
        self.assertEqual(job["runs-on"], "${{ matrix.runner || 'ubuntu-24.04' }}")
        self.assertNotIn("permissions", job)
        self.assertNotIn("secrets.", WORKFLOW.read_text(encoding="utf-8").split(f"  {JOB}:", 1)[1]
                         .split("\n  exact-image-admission-manifest-gate:", 1)[0])


    def test_the_job_names_no_ha_mcp_image_address_or_peer(self) -> None:
        text = json.dumps(workflow_job())
        for gone in ("homeassistant-ai", "ha-mcp:", "abcdef12-ha-mcp", "18086", "synthetic-upstream-secret",
                     "UPSTREAM_DASHBOARD_MCP_URL", "upstream_dashboard_mcp_url", "--peers", "start-peer",
                     "health-case", "identity"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, text)


class EngineeringCommandTests(unittest.TestCase):
    def test_engineering_command_starts_the_lane_image_and_refuses_unlisted_inputs(self) -> None:
        base = dict(name="engineering-admission-x", image=runners.LANE_ENGINEERING_IMAGE, data_dir="/tmp/d",
                    mcp_port=18100, approval_port=18110)
        command = runners.engineering_command(**base)
        self.assertEqual(command[-1], runners.LANE_ENGINEERING_IMAGE)
        self.assertNotIn("UPSTREAM", " ".join(command))
        cases = {
            "engineering_image_not_allowed": dict(image="ghcr.io/jeter-1/hass-mcp-engineering-beta:2.4.2-beta.7"),
            "engineering_container_name_invalid": dict(name="other-container"),
            "engineering_port_out_of_range": dict(mcp_port=8099),
        }
        for category, changes in cases.items():
            with self.subTest(category=category):
                with self.assertRaisesRegex(lanes.LaneFailure, category):
                    runners.engineering_command(**{**base, **changes})


class RefusalTests(unittest.TestCase):
    """What the lane accepts as "that tool is gone" is what the real gateway answers, and nothing weaker."""

    @staticmethod
    def gateway_answer(name: str):
        from mcp.types import CallToolResult

        from tests.test_hamcp164_core_gate_fail_closed import RecordingCore, call, gateway_for, tool_result

        gateway, _app = gateway_for(RecordingCore())
        return CallToolResult.model_validate(tool_result(asyncio.run(call(gateway, name))))

    def test_the_real_gateway_refuses_a_former_read_and_a_name_it_never_had(self) -> None:
        for name, reason in ((FORMER_READ, "upstream_not_admitted"),
                             ("ha_mcp__ha_search", "upstream_not_admitted"),
                             ("ha_write_file", "core_requirement_unmapped"),
                             ("ha_call_service", "core_requirement_unmapped")):
            with self.subTest(name=name):
                answer = self.gateway_answer(name)
                self.assertTrue(runners.refused_undispatched(answer, name))
                self.assertEqual(runners.decoded_content(answer)["details"]["reason"], reason)

    def test_anything_weaker_is_not_a_refusal(self) -> None:
        name = FORMER_READ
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


class GatewayCaseTests(unittest.TestCase):
    def test_each_gateway_case_passes_on_its_observed_contract(self) -> None:
        for configuration, name in runners.GATEWAY_CASES:
            with self.subTest(case=name):
                self.assertEqual(gateway_case(configuration, name), ("passed", "", {
                    "dynamic_tool_count": 0, "engineering_tool_count": 116, "engineering_version": LANE_VERSION,
                    "engineering_image": runners.LANE_ENGINEERING_IMAGE}))

    def test_gateway_negatives(self) -> None:
        negatives = [
            ("acceptance_result_missing", dict(source=None)),
            ("acceptance_result_missing", dict(source=[])),
            ("acceptance_result_not_pass", dict(source=gateway_source(result="FAIL"))),
            ("acceptance_result_not_pass", dict(source={"dynamic_tool_count": 0})),
            ("engineering_image_not_case_image", dict(container_image=None)),
            ("engineering_image_not_case_image",
             dict(container_image="ghcr.io/jeter-1/hass-mcp-engineering-beta:2.4.2-beta.7")),
            ("health_missing", dict(health=None)),
            ("health_not_successful", dict(health={**health(), "success": False})),
            ("health_not_successful", dict(health={**health(), "success": 1})),
            ("health_reports_error", dict(health={**health(), "error": "X"})),
            ("health_reports_error", dict(health={**health(), "error_code": "x"})),
            ("health_reports_error", dict(health={**health(), "errors": ["x"]})),
            ("health_operation_unexpected", dict(health={**health(), "operation": "server_info"})),
            ("health_data_missing", dict(health={**health(), "data": None})),
            ("health_data_missing", dict(health=health(server=None))),
            ("engineering_version_mismatch", dict(health=health("2.4.2-beta.1"))),
            ("dynamic_tool_listed", dict(source=gateway_source(dynamic_tool_count=1))),
            ("dynamic_tool_listed", dict(source=gateway_source(dynamic_tool_count=None))),
            ("dynamic_tool_listed", dict(source=gateway_source(dynamic_tool_count=False))),
        ]
        for block in RETIRED_BLOCKS:
            for value in ({"status": "unavailable"}, {"status": "admitted_exact"},
                          {"status": "retired", "exposed_tools": []}, "retired", None):
                # health_problem itself needs a gateway block that is an object.
                reason = ("health_data_missing" if block == "upstream_read_gateway" and not isinstance(value, dict)
                          else f"health_{block}_not_retired")
                negatives.append((reason, dict(health=health(**{block: value}))))
        for reason, overrides in negatives:
            with self.subTest(reason=reason, overrides=overrides):
                self.assertEqual(gateway_case(**overrides)[:2], ("failed", reason))
        self.assertEqual(gateway_case("85_only", GATEWAY_CASE[1])[:2], ("failed", "gateway_case_unlisted"))
        self.assertEqual(gateway_case("91_only", "unlisted_case")[:2], ("failed", "gateway_case_unlisted"))


class NonExecutionTests(unittest.TestCase):
    def args(self, directory: str, **overrides) -> argparse.Namespace:
        values = dict(configuration="91_only", case="91_parity_read_gateway_acceptance",
                      source=str(Path(directory) / "missing.json"), engineering_endpoint="http://127.0.0.1:18100/x/mcp",
                      expected_engineering_version=LANE_VERSION,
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

    def test_gateway_runner_observation_error_writes_failed(self) -> None:
        async def session(*_args, **_kwargs):
            raise ConnectionRefusedError

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(runners, "container_image", return_value=runners.LANE_ENGINEERING_IMAGE), \
                redirect_stdout(io.StringIO()):
            source = Path(directory) / "source.json"
            source.write_text(json.dumps(gateway_source()), encoding="utf-8")
            args = self.args(directory, source=str(source))
            self.assertEqual(runners.command_gateway_case(args, session=session), 1)
            value = json.loads(Path(args.output).read_text())
        self.assertEqual((value["status"], value["reason"]), ("failed", "observation_failed: ConnectionRefusedError"))

    def test_gateway_runner_writes_passed_only_on_the_observed_health(self) -> None:
        async def session(*_args, **_kwargs):
            return health()

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(runners, "container_image", return_value=runners.LANE_ENGINEERING_IMAGE), \
                redirect_stdout(io.StringIO()):
            source = Path(directory) / "source.json"
            source.write_text(json.dumps(gateway_source()), encoding="utf-8")
            args = self.args(directory, source=str(source))
            self.assertEqual(runners.command_gateway_case(args, session=session), 0)
            value = json.loads(Path(args.output).read_text())
        self.assertEqual((value["case"], value["status"], value["reason"]), (GATEWAY_CASE[1], "passed", ""))

    def test_runner_never_writes_skipped(self) -> None:
        source = (ROOT / "scripts" / "exact_image_admission_91_runners.py").read_text(encoding="utf-8")
        self.assertNotIn('"skipped"', source)

    def test_unexecuted_case_fails_the_lane(self) -> None:
        for configuration in RUNNER_CONFIGURATIONS:
            for missing in lanes.CASES[configuration]:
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
            self.assertEqual(manifest["executed_count"], len(lanes.CASES[configuration]))

    def test_failed_or_skipped_case_fails_the_lane(self) -> None:
        for status in ("failed", "skipped"):
            results = passing_results("91_only")
            results["91_parity_read_gateway_acceptance"] = lanes.case_result(
                "91_parity_read_gateway_acceptance", status, reason="synthetic")
            with self.subTest(status=status):
                self.assertEqual(lanes.build_manifest(lane_row("91_only"), COMMIT, results)["result"], "FAIL")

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
                results = passing_results(row["configuration"])
                state_row = dict(row)
                if (row["configuration"], row["architecture"]) in override:
                    kind = override[(row["configuration"], row["architecture"])]
                    if kind == "dormant":
                        state_row = lane_row(row["configuration"], "dormant", row["architecture"])
                        results = {}
                    elif kind == "unexecuted":
                        results.pop(lanes.CASES[row["configuration"]][-1])
                values.append(lanes.build_manifest(state_row, COMMIT, results))
            return values

        acceptance, errors = lanes.verify_manifests(manifests({}), matrix, COMMIT)
        self.assertEqual(errors, [])
        for configuration in RUNNER_CONFIGURATIONS:
            self.assertEqual(acceptance[configuration], "ACCEPTED")
        for kind in ("dormant", "unexecuted"):
            for configuration in RUNNER_CONFIGURATIONS:
                with self.subTest(kind=kind, configuration=configuration):
                    acceptance, _ = lanes.verify_manifests(
                        manifests({(configuration, "arm64"): kind}), matrix, COMMIT)
                    self.assertNotEqual(acceptance[configuration], "ACCEPTED")
        for configuration in RUNNER_CONFIGURATIONS:
            dormant_rows = {(configuration, architecture): "dormant" for architecture in lanes.ARCHITECTURES}
            acceptance, _ = lanes.verify_manifests(manifests(dormant_rows), matrix, COMMIT)
            self.assertNotEqual(acceptance[configuration], "ACCEPTED")


if __name__ == "__main__":
    unittest.main()
